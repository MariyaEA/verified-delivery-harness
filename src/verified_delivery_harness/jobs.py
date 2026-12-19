"""Single Relay scheduler. SQLite owns attempts, due times and terminal state."""

import asyncio
import json
import time

from jsonschema import ValidationError

from .deployment import PolicyPending
from .diagnostics import capture, note, stage, warn
from .world_client import WorldToolError


class DurableJobs:
    attempts_limit = 5
    attempt_timeout = 85
    backoff = 1.0
    # How often a job held for a pending policy change re-checks it. The
    # check reads SQLite only; activation also wakes held jobs at once.
    hold_poll = 1.0

    def migrate(self):
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            columns = {r["name"] for r in c.execute("PRAGMA table_info(inbox)")}
            if "version" not in columns:
                c.execute("ALTER TABLE inbox ADD COLUMN version TEXT")
            for col in ("attempts", "next_retry", "lease_until", "exhausted"):
                if col not in columns:
                    c.execute(
                        f"ALTER TABLE inbox ADD COLUMN {col} {'REAL' if col in ('next_retry', 'lease_until') else 'INTEGER'} NOT NULL DEFAULT 0"
                    )
            # held: waiting for a policy change that applies to the ticket;
            # held_opened: its opening time, so the hold is re-checked from
            # SQLite without calling World again.
            if "held" not in columns:
                c.execute("ALTER TABLE inbox ADD COLUMN held INTEGER NOT NULL DEFAULT 0")
            if "held_opened" not in columns:
                c.execute("ALTER TABLE inbox ADD COLUMN held_opened TEXT")
            c.execute("""CREATE TABLE IF NOT EXISTS attempts_log(
                product TEXT,rid TEXT,attempt INTEGER,started REAL,events TEXT,
                PRIMARY KEY(product,rid,attempt))""")

    def recover(self):
        # Only after acquiring the exclusive Relay lock. A killed final
        # attempt is interrupted, not known to have exhausted its retries.
        with self.db.connection() as c:
            c.execute("""UPDATE inbox SET lease_until=0,attempts=max(0,attempts-1)
                WHERE done=0 AND lease_until>0""")
        self.schedule_due()

    def schedule_due(self):
        now = time.time()
        with self.db.connection() as c:
            rows = c.execute(
                """SELECT product,rid,body FROM inbox WHERE done=0
                AND exhausted=0 AND next_retry<=? AND lease_until<=?""",
                (now, now),
            ).fetchall()
        for p, r, body in rows:
            if (p, r) not in self.tasks and self.owns(p):
                self.enqueue(p, r, *json.loads(body))

    async def scheduler(self):
        while True:
            self.schedule_due()
            await asyncio.sleep(2)

    async def run(self, p, r):
        key = (p, r)
        while True:
            with self.db.connection() as c:
                job = c.execute(
                    "SELECT * FROM inbox WHERE product=? AND rid=?", key
                ).fetchone()
            if job["done"] or job["exhausted"]:
                return self.db.get_delivery(p, r)
            delay = max(job["next_retry"], job["lease_until"]) - time.time()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            if (
                job["held"]
                and job["held_opened"]
                and self.deployment.policy_for(p, job["held_opened"])[0] == "pending"
            ):
                await asyncio.sleep(self.hold_poll)
                continue
            async with self.limit:
                started = time.time()
                with self.db.connection() as c:
                    claim = c.execute(
                        """UPDATE inbox SET attempts=attempts+1,lease_until=?
                       WHERE product=? AND rid=? AND done=0 AND exhausted=0
                       AND lease_until<=? AND next_retry<=? RETURNING attempts""",
                        (started + self.attempt_timeout + 30, p, r, started, started),
                    ).fetchone()
                if not claim:
                    continue
                attempt = claim[0]
                version = ""
                error = None
                permanent = None
                outage = False
                held = None
                with capture() as events:
                    try:
                        with stage("route"):
                            kind, now, data = json.loads(job["body"])
                            order = self.db.original(product=p)
                            world = json.loads(order["request_json"])["world"]
                            version = (
                                job["version"]
                                or self.deployment.active_release(p)["version"]
                            )
                        with stage("processing"):
                            async with asyncio.timeout(self.attempt_timeout):
                                status, summary = await self.process(
                                    p, world, kind, now, data, version
                                )
                        # The version that decided, not the one active at
                        # receipt: a held ticket is decided under the change.
                        version = self.served_version(p, kind, data) or version
                        result = self.save(p, r, version, status, summary)
                    except PolicyPending as hold:
                        held = hold.opened_at
                        note("policy_hold", opened_at=str(held)[:40])
                    except asyncio.CancelledError:
                        with self.db.connection() as c:
                            c.execute(
                                "UPDATE inbox SET lease_until=0,attempts=attempts-1 WHERE product=? AND rid=?",
                                key,
                            )
                        raise
                    except Exception as exc:  # noqa: BLE001 - per-attempt isolation
                        error = type(exc).__name__
                        outage = self.is_outage(exc, attempt, job)
                        permanent = self.permanent_reason(exc)
                        warn("processing", exc)
                    finally:
                        with self.db.connection() as c:
                            c.execute(
                                "INSERT OR REPLACE INTO attempts_log VALUES(?,?,?,?,?)",
                                (p, r, attempt, started, json.dumps(events)),
                            )
                if held is not None:
                    # Not a failure: the attempt is given back and the job
                    # waits, durably, for the change to activate or fail.
                    with self.db.connection() as c:
                        c.execute(
                            """UPDATE inbox SET attempts=max(0,attempts-1),lease_until=0,
                            next_retry=?,held=1,held_opened=? WHERE product=? AND rid=?""",
                            (time.time() + self.hold_poll, held, p, r),
                        )
                    continue
                terminal = error is not None and (
                    permanent is not None or (attempt >= self.attempts_limit and not outage)
                )
                due = (
                    time.time() + min(30, self.backoff * 2 ** min(attempt - 1, 16))
                    if error and not terminal
                    else 0
                )
                if terminal:
                    result = self.save(
                        p,
                        r,
                        version,
                        "deferred",
                        permanent or "Retry budget exhausted. Review required.",
                    )
                with self.db.connection() as c:
                    c.execute(
                        """UPDATE inbox SET done=?,failure=?,exhausted=?,next_retry=?,lease_until=0,
                        held=0 WHERE product=? AND rid=?""",
                        (error is None, error, terminal, due, p, r),
                    )
                if not error or terminal:
                    return result

    def owns(self, product):
        """Whether this processor runs the product's inbox jobs."""
        return True

    def is_outage(self, exc, attempt, job):
        """Acknowledged work stays due across a documented temporary
        outage, even after the usual five tries."""
        return isinstance(exc, WorldToolError) and exc.code == "503"

    def permanent_reason(self, exc):
        """A failure retrying cannot fix: answer deferred for review now."""
        if isinstance(exc, ValidationError):
            return "Invalid World arguments. Review required."
        if isinstance(exc, KeyError) and exc.args in (
            ("paid",),
            ("refunded",),
            ("credited",),
            ("remaining",),
        ):
            return "Invalid financial data. Review required."
        return None

    def served_version(self, p, kind, data):
        """Policy version of the saved decision, if any."""
        return

