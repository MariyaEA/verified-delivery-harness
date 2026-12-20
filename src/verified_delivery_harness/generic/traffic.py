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
from datetime import UTC, datetime, timedelta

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
from .models import delivery_context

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


class MoneyHeldPort:
    """The verified release serves a ticket whose change failed its gates,
    but money never moves under the superseded policy: a money write is
    refused (the delivery goes to review); every other effect proceeds."""

    def __init__(self, port, money_tools, error):
        self.port, self.money_tools, self.error = port, money_tools, error

    async def read(self, tool, args):
        return await self.port.read(tool, args)

    async def write(self, tool, args, key):
        if tool in self.money_tools:
            raise self.error("money_held:change_not_active")
        return await self.port.write(tool, args, key)

    def __getattr__(self, name):
        return getattr(self.port, name)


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
        self.ledger = None  # set by the pipeline: one "delivery" ledger row per finished request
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
            CREATE TABLE IF NOT EXISTS gx_target(product TEXT PRIMARY KEY, target TEXT);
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
        return self.dispatch(product, rid)

    def dispatch(self, product, rid):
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

    def schedule_due(self):
        with self.db.connection() as c:
            targets = c.execute("SELECT product,target FROM gx_target").fetchall()
        for product, target in targets:
            self.tick(product, target)
        super().schedule_due()

    def tick(self, p, now):
        """One atomic page per delivery or scheduler pass. Keep the target until drained."""
        active = self.deployment.active_release(p)
        if not active or not isinstance(now, str):
            return []
        parse = self.product(p, active["version"]).engine.parse_time
        try:
            end = parse(now).astimezone(UTC)
        except ValueError:
            return []
        queued = []
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            target = c.execute("SELECT target FROM gx_target WHERE product=?", (p,)).fetchone()
            if target:
                end = max(end, parse(target[0]))
            row = c.execute("SELECT last_now FROM gx_clock WHERE product=?", (p,)).fetchone()
            start = parse(row[0]) if row else end - timedelta(minutes=1)
            if start >= end:
                return []
            # Split at release boundaries. A pending change may introduce slots
            # that the old product cannot enumerate, so retain that interval.
            changes = c.execute("SELECT effective_at FROM pending_changes WHERE product_id=? AND state='pending'",
                                (p,)).fetchall()
            pending = min((parse(r[0]) for r in changes), default=None)
            releases = sorted((parse(r[0]), r[1]) for r in c.execute(
                "SELECT activated_at,version FROM releases WHERE product_id=?", (p,)))
            version = next((v for t, v in reversed(releases) if t <= start), releases[0][1])
            boundary = next((t for t, _ in releases[1:] if start < t <= end), None)
            stop = boundary - timedelta(microseconds=1) if boundary else end
            if boundary and stop <= start:
                version = next(v for t, v in releases if t == boundary)
                following = next((t for t, _ in releases if boundary < t <= end), None)
                stop = following - timedelta(microseconds=1) if following else end
            product = self.product(p, version)
            slots = sorted((slot, rule.id) for rule in product.mold.rules
                           for slot in product.engine.due_slots(rule, start.isoformat(), stop.isoformat(), limit=49))
            if len(slots) > 48:
                stop = parse(slots[47][0])
            for slot, rule_id in slots:
                if parse(slot) > stop:
                    break
                rid = f"slot:{rule_id}:{slot}"
                body = ["slot", slot, {"rule": rule_id, "slot": slot, "version": version}]
                if c.execute("INSERT OR IGNORE INTO inbox(product,rid,body,version) VALUES(?,?,?,?)",
                             (p, rid, json.dumps(body), version)).rowcount:
                    queued.append(rid)
            if pending and pending <= stop:
                stop = max(start, pending - timedelta(microseconds=1))
            c.execute("INSERT OR REPLACE INTO gx_clock VALUES(?,?)", (p, stop.isoformat()))
            if stop < end:
                c.execute("INSERT OR REPLACE INTO gx_target VALUES(?,?)", (p, end.isoformat()))
            else:
                c.execute("DELETE FROM gx_target WHERE product=?", (p,))
        for rid in queued:
            self.dispatch(p, rid)
        return queued

    # ----- processing ---------------------------------------------------------
    async def run(self, p, r):
        # Attribute runtime model calls to this delivery (product, request id).
        token = delivery_context.set((p, r, None))
        started, t0 = datetime.now(UTC), time.perf_counter()
        try:
            result = await super().run(p, r)
        finally:
            served = delivery_context.get()
            delivery_context.reset(token)
        self.record_delivery(p, r, result, started, t0, served[2] if served else None)
        return result

    def record_delivery(self, p, r, result, started, t0, version):
        """Processing latency and outcome for one request. Model cost for the
        request is in the runtime rows noted ``delivery:<id>``; none is
        estimated here."""
        if self.ledger is None:
            return
        try:
            response = result if isinstance(result, dict) else json.loads(result or "{}")
        except (TypeError, ValueError):
            response = {}
        with self.db.connection() as c:
            job = c.execute("SELECT attempts FROM inbox WHERE product=? AND rid=?", (p, r)).fetchone()
        self.ledger.record(
            stage="delivery", provider="harness", product_id=p, started_at=started.isoformat(),
            ended_at=datetime.now(UTC).isoformat(), duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            outcome=response.get("status"), version=response.get("served_by_version") or version,
            note=f"delivery:{r}; attempts {job['attempts'] if job else 'unknown'}"[:300],
        )

    async def process(self, p, world, kind, now, data, version=None):
        store = None
        held_money = False
        if kind == "slot":
            state, release, _ = self.deployment.policy_for(p, now)
            if state == "pending":
                raise PolicyPending(now)
            if state == "failed":
                # The replacement never passed its gates: the verified release
                # keeps serving (attributed to its own version), money held.
                release = self.deployment.active_release(p)
                held_money = True
            version = release["version"] if release else data["version"]
            if version != data["version"]:
                selected = self.product(p, version)
                rule = next((r for r in selected.mold.rules if r.id == data["rule"]), None)
                if rule is None or not selected.engine.due_slots(rule, None, now):
                    return "handled", "Slot superseded by policy change"
        else:
            active = self.deployment.active_release(p)
            product = self.product(p, active["version"])
            mold = product.mold
            if mold.approvals and kind == mold.approvals.decided_event:
                aid = data.get(mold.approvals.read_id_arg)
                if not isinstance(aid, str):
                    aid = data.get("approval_id")
                if not isinstance(aid, str) or not aid:
                    return "rejected", "Invalid approval ID"
                record = self.store(product).approval(approval_id=aid)
                if record is None:
                    return "rejected", "Unknown approval"
                version = record["version"]  # decided under the version that asked
            else:
                event_time = now or datetime.now(UTC).isoformat()
                state, release, _ = self.deployment.policy_for(p, event_time)
                if state == "pending":
                    raise PolicyPending(event_time)
                if state == "failed":
                    # A change that failed its gates never replaces the
                    # verified release; that release serves, under its own
                    # version, instead of every later ticket going to review.
                    # Money is held (MoneyHeldPort): the superseded policy
                    # may have paid where the new one requires approval.
                    release = active
                    held_money = True
                version = (release or active)["version"]
        product = self.product(p, version)
        store = self.store(product)
        _served.set(version)
        if (current := delivery_context.get()) and current[0] == p:
            delivery_context.set((p, current[1], version))
        async with self.connect(p, world) as port:
            if held_money:
                money = {st.tool for r in product.mold.rules for g in ("steps", "otherwise", "handoff", "on_rejected")
                         for st in getattr(r, g) or [] if st.money}
                port = MoneyHeldPort(port, money, product.engine.PermanentError)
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
