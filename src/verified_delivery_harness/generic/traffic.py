"""Generic delivery processing for products built from a mold.

Reuses DurableJobs (durable inbox, leases, attempts, backoff, restart
recovery, deadline-bounded answers). Differences from the Halden desk:

* Any event kind a rule or the approval flow handles is accepted; there is
  no assumption that a delivery is a customer ticket. Unknown kinds are
  rejected at once, without side effects.
* The product's own engine is loaded from the release checkout of the
  version that applies (by event time, with holds while a change that
  applies is pending), and the answer records that version.
* Scheduled work is derived from the virtual clock seen on deliveries:
  each due slot becomes an inbox job whose request ID is the slot identity
  (``slot:<rule>:<time>``), so it runs once however often the clock is seen.
* Transient World errors retry with backoff (outages up to ``outage_attempts``
  in total); permanent errors stop at once and answer deferred for review.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import anyio
import httpx
import httpx2
from jsonschema import ValidationError
from mcp.shared.exceptions import MCPError

from ..deployment import DeploymentManager, PolicyPending
from ..diagnostics import stage, warn
from ..evidence import record_event
from ..jobs import DurableJobs
from ..services import ServiceResponseError, WorldServices
from ..traffic import early_defer_seconds
from ..world_client import WorldClient, WorldToolError
from . import loader

CLOCK_KINDS = {"clock.tick", "schedule.tick", "time.tick", "scheduler.tick"}
_served = contextvars.ContextVar("served_version", default=None)


class PortError(Exception):
    def __init__(self, code):
        super().__init__(f"World call failed: {code}")
        self.code = code


class GenericPermanent(Exception):
    def __init__(self, code):
        super().__init__(f"Permanent: {code}")
        self.code = code


class GenericTransient(Exception):
    def __init__(self, code):
        super().__init__(f"Transient: {code}")
        self.code = code


class ServicesPort:
    """The product's view of the World: app token only, schema-validated."""

    def __init__(self, services: WorldServices):
        self.services = services

    async def _call(self, tool, args, key=None):
        try:
            return await self.services.execute(tool, args, mutation=key is not None, operation_key=key)
        except ServiceResponseError as exc:
            raise PortError(exc.code) from None
        except WorldToolError as exc:
            raise PortError(exc.code or "temporarily_unavailable") from None
        except ValidationError:
            raise PortError("invalid_arguments") from None
        except ValueError:
            raise PortError("undocumented_tool") from None
        except (httpx.HTTPError, httpx2.HTTPError, MCPError, ExceptionGroup, anyio.EndOfStream,
                anyio.ClosedResourceError, anyio.BrokenResourceError, TimeoutError, ConnectionError):
            raise PortError("temporarily_unavailable") from None

    async def read(self, tool, args):
        return await self._call(tool, args)

    async def write(self, tool, args, key):
        return await self._call(tool, args, key)


class GenericTraffic(DurableJobs):
    attempts_limit = 5
    outage_attempts = 20

    def __init__(self, db, connect=None, interpreter=None):
        self.db = db
        self.deployment = DeploymentManager(db)
        self.connect = connect or self.application
        self.interpreter = interpreter
        self.tasks = {}
        self.limit = asyncio.Semaphore(6)
        self.early_defer = early_defer_seconds()
        self.products = {}
        self.catalogs = {}
        self.catalog_lock = asyncio.Lock()
        with db.connection() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS inbox(product TEXT, rid TEXT, body TEXT, done INTEGER DEFAULT 0, failure TEXT, PRIMARY KEY(product,rid));
            CREATE TABLE IF NOT EXISTS gx_releases(product TEXT, version TEXT, path TEXT, digest TEXT, PRIMARY KEY(product, version));
            CREATE TABLE IF NOT EXISTS gx_clock(product TEXT PRIMARY KEY, last_now TEXT);
            -- The first answer to a request is final for the Factory; the
            -- decision that follows a deferred answer, and the version that
            -- made it, are recorded here.
            CREATE TABLE IF NOT EXISTS gx_outcomes(product TEXT, rid TEXT, status TEXT, summary TEXT,
                version TEXT, decided_at REAL, PRIMARY KEY(product, rid));
            """)
        self.migrate()
        from ..productkit.engine import SqliteStore

        SqliteStore(db.db_path)  # create px_* tables once

    # ----- releases ------------------------------------------------------
    def register(self, product, version, path, digest):
        with self.db.connection() as c:
            c.execute("INSERT OR IGNORE INTO gx_releases VALUES(?,?,?,?)", (product, version, str(path), digest))
            row = c.execute("SELECT path, digest FROM gx_releases WHERE product=? AND version=?",
                            (product, version)).fetchone()
        if (row["path"], row["digest"]) != (str(path), digest):
            raise ValueError("Release registration cannot be overwritten")

    def is_generic(self, product):
        with self.db.connection() as c:
            return c.execute("SELECT 1 FROM gx_releases WHERE product=?", (product,)).fetchone() is not None

    def product(self, p, version):
        key = (p, version)
        if key not in self.products:
            with self.db.connection() as c:
                row = c.execute("SELECT path, digest FROM gx_releases WHERE product=? AND version=?",
                                (p, version)).fetchone()
            if not row:
                raise GenericPermanent("unknown_release")
            loaded = loader.load(row["path"], f"r{version.replace('.', '_')}")
            if loaded.digest != row["digest"]:
                raise GenericPermanent("release_digest_mismatch")
            self.products[key] = loaded
        return self.products[key]

    def store(self, product):
        return product.engine.SqliteStore(self.db.db_path)

    # ----- World connection ----------------------------------------------
    @asynccontextmanager
    async def application(self, product, world):
        client = WorldClient(mcp_url=world["mcp_url"], token=world["app_token"])
        services = WorldServices(client)
        key = (product, world["mcp_url"], hashlib.sha256(world["app_token"].encode()).digest())
        with stage("session_total"):
            async with client.batch():
                async with self.catalog_lock:
                    if key not in self.catalogs:
                        await services.initialize()
                        self.catalogs[key] = services.tools
                    services.tools = self.catalogs[key]
                yield ServicesPort(services)

    # ----- delivery --------------------------------------------------------
    def save(self, p, r, v, status, summary, stage="decided"):
        """Store the answer (first one wins) and the latest outcome."""
        self.db.save_delivery(p, r, {"request_id": r, "status": status, "summary": summary[:2000],
                                     "served_by_version": v})
        saved = self.db.get_delivery(p, r)
        if stage == "decided":
            with self.db.connection() as c:
                c.execute("INSERT OR REPLACE INTO gx_outcomes VALUES(?,?,?,?,?,?)",
                          (p, r, status, summary[:200], v, time.time()))
        try:
            record_event("deliveries", {"product_id": p, "request_id": r, "stage": stage,
                                        "status": status if stage == "decided" else saved["status"],
                                        "served_by_version": v if stage == "decided" else saved["served_by_version"]})
        except Exception as exc:  # noqa: BLE001 - evidence never blocks a reply
            warn("evidence", exc)
        return saved

    def outcome(self, p, r):
        with self.db.connection() as c:
            row = c.execute("SELECT status, summary, version FROM gx_outcomes WHERE product=? AND rid=?",
                            (p, r)).fetchone()
        return dict(row) if row else None

    def enqueue(self, product, rid, kind, now, payload):
        with self.db.connection() as c:
            c.execute(
                """INSERT OR IGNORE INTO inbox(product,rid,body,version)
                VALUES(?,?,?,(SELECT version FROM active_releases WHERE product_id=?))""",
                (product, rid, json.dumps([kind, now, payload]), product),
            )
        key = (product, rid)
        if key not in self.tasks:
            task = asyncio.create_task(self.run(*key))
            self.tasks[key] = task

            def finished(done):
                self.tasks.pop(key, None)
                if not done.cancelled() and (error := done.exception()) is not None:
                    warn("job", error)

            task.add_done_callback(finished)
        return self.tasks[key]

    def handles(self, p, kind):
        with self.db.connection() as c:
            versions = [r[0] for r in c.execute("SELECT version FROM gx_releases WHERE product=?", (p,))]
        return any(self.product(p, v).engine.Engine(self.product(p, v).mold, None, None).handles(kind)
                   for v in versions)

    async def deliver(self, product_id, request_id, kind, virtual_now, payload, timeout=110, received=None):
        received = time.monotonic() if received is None else received
        p, r = product_id, request_id
        if prior := self.db.get_delivery(p, r):
            return prior
        active = self.deployment.active_release(p)
        if not active:
            return self.save(p, r, "", "rejected", "No deployed handler", stage="answer")
        self.tick(p, virtual_now)
        if kind in CLOCK_KINDS and not self.handles(p, kind):
            return self.save(p, r, active["version"], "handled", "Clock advanced", stage="answer")
        if not isinstance(payload, dict) or not self.handles(p, kind):
            return self.save(p, r, active["version"], "rejected", "No handler for this event", stage="answer")
        task = self.enqueue(p, r, kind, virtual_now, payload)
        wait = min(timeout, self.early_defer) - (time.monotonic() - received)
        try:
            return await asyncio.wait_for(asyncio.shield(task), max(0.0, wait))
        except TimeoutError:
            return self.save(p, r, active["version"], "deferred", "Queued for processing", stage="answer")

    def tick(self, p, now):
        """Enqueue every schedule slot due between the last seen virtual
        time and now. Slot request IDs make each slot run once."""
        if not isinstance(now, str) or not now:
            return []
        active = self.deployment.active_release(p)
        if not active:
            return []
        product = self.product(p, active["version"])
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT last_now FROM gx_clock WHERE product=?", (p,)).fetchone()
            last = row[0] if row else None
            try:
                newer = last is None or product.engine.parse_time(now) > product.engine.parse_time(last)
            except ValueError:
                return []
            if newer:
                c.execute("INSERT OR REPLACE INTO gx_clock VALUES(?,?)", (p, now))
        if not newer:
            return []
        queued = []
        for rule in product.mold.rules:
            for slot in product.engine.due_slots(rule, last, now):
                rid = f"slot:{rule.id}:{slot}"
                queued.append(rid)
                self.enqueue(p, rid, "slot", slot, {"rule": rule.id, "slot": slot, "version": active["version"]})
        return queued

    # ----- processing ---------------------------------------------------------
    async def process(self, p, world, kind, now, data, version=None):
        store = None
        if kind == "slot":
            version = data["version"]
        else:
            active = self.deployment.active_release(p)
            product = self.product(p, active["version"])
            mold = product.mold
            if mold.approvals and kind == mold.approvals.decided_event:
                record = self.store(product).approval(approval_id=data.get("approval_id"))
                if record is None:
                    return "rejected", "Unknown approval"
                version = record["version"]  # decided under the version that asked
            else:
                event_time = now or datetime.now(UTC).isoformat()
                state, release, _ = self.deployment.policy_for(p, event_time)
                if state == "pending":
                    raise PolicyPending(event_time)
                if state == "failed":
                    return "deferred", "A policy update did not activate. Review required."
                version = (release or active)["version"]
        product = self.product(p, version)
        store = self.store(product)
        _served.set(version)
        async with self.connect(p, world) as port:
            engine = product.engine.Engine(product.mold, port, store, self.interpreter, version)
            try:
                if kind == "slot":
                    return await engine.run_schedule(data["rule"], data["slot"])
                return await engine.handle(kind, data, now)
            except product.engine.TransientError as exc:
                raise GenericTransient(exc.code) from None
            except product.engine.PermanentError as exc:
                raise GenericPermanent(exc.code) from None

    def is_outage(self, exc, attempt, job):
        return isinstance(exc, GenericTransient) and attempt < self.outage_attempts

    def permanent_reason(self, exc):
        if isinstance(exc, GenericPermanent):
            return f"Cannot complete ({exc.code}). Review required."[:200]
        return super().permanent_reason(exc)

    def served_version(self, p, kind, data):
        return _served.get()
