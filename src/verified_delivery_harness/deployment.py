import json
import os
import time
from datetime import UTC, datetime

from verified_delivery_harness.storage import Storage


class PolicyPending(Exception):
    """A change order applies to this ticket and is not active yet.

    The job is held (deferred) without consuming a retry attempt and
    resumes when the change is activated or fails. opened_at lets the job
    loop re-check the hold without calling World again.
    """

    def __init__(self, opened_at):
        super().__init__("Policy change pending")
        self.opened_at = opened_at


class PolicyStale(Exception):
    """A saved plan was decided under a policy that no longer applies to
    its ticket (decided before the change order arrived)."""


class PolicyFailed(Exception):
    """A change order that applies to this ticket failed verification or
    did not activate within the hold limit."""


def parse_time(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00") if isinstance(value, str) else value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def hold_limit():
    """Seconds a ticket may wait for a pending change before it goes to a
    person. Run 4's change build took 103 s; the default leaves a margin."""
    try:
        return max(30.0, float(os.getenv("HALDEN_CHANGE_HOLD_SECONDS", "600")))
    except ValueError:
        return 600.0


class DeploymentManager:
    def __init__(self, storage: Storage):
        self.storage = storage

        with self.storage.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS releases (
                    product_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    release_json TEXT NOT NULL,
                    activated_at TEXT NOT NULL,
                    PRIMARY KEY (product_id, version)
                );

                CREATE TABLE IF NOT EXISTS active_releases (
                    product_id TEXT PRIMARY KEY,
                    version TEXT NOT NULL
                );
            """)

    def activate(
        self,
        release: dict,
        activated_at: str | None = None,
        change_order_id: str | None = None,
    ):
        required = (
            "product_id",
            "version",
            "repo_url",
            "commit_sha",
        )

        for field in required:
            if not release.get(field):
                raise ValueError(
                    f"Missing release field: {field}"
                )

        activated_at = (
            activated_at
            or datetime.now(UTC).isoformat()
        )

        with self.storage.connection() as conn:
            conn.execute(
                """
                INSERT INTO releases (
                    product_id,
                    version,
                    release_json,
                    activated_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(product_id, version)
                DO NOTHING
                """,
                (
                    release["product_id"],
                    release["version"],
                    json.dumps(release),
                    activated_at,
                ),
            )

            existing = conn.execute(
                """
                SELECT release_json FROM releases
                WHERE product_id = ? AND version = ?
                """,
                (
                    release["product_id"],
                    release["version"],
                ),
            ).fetchone()

            if json.loads(
                existing["release_json"]
            ) != release:
                raise ValueError(
                    "Release version cannot be overwritten"
                )

            # The change is active only now, after every gate passed: held
            # tickets resume at once and select this release.
            conn.execute(
                """UPDATE pending_changes SET state='active', updated_at=?
                WHERE product_id=? AND state!='active'
                AND (target_version=? OR order_id=?)""",
                (time.time(), release["product_id"], release["version"], change_order_id),
            )
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inbox'"
            ).fetchone():
                columns = {r["name"] for r in conn.execute("PRAGMA table_info(inbox)")}
                if "held" in columns:
                    conn.execute(
                        "UPDATE inbox SET next_retry=0 WHERE product=? AND held=1 AND done=0",
                        (release["product_id"],),
                    )

            conn.execute(
                """
                INSERT INTO active_releases (
                    product_id, version
                )
                VALUES (?, ?)
                ON CONFLICT(product_id)
                DO UPDATE SET version = excluded.version
                """,
                (
                    release["product_id"],
                    release["version"],
                ),
            )

    def active_release(self, product_id: str):
        with self.storage.connection() as conn:
            row = conn.execute(
                """
                SELECT r.release_json
                FROM releases r
                JOIN active_releases a
                  ON r.product_id = a.product_id
                 AND r.version = a.version
                WHERE r.product_id = ?
                """,
                (product_id,),
            ).fetchone()

            if row is None:
                return None

            return json.loads(row["release_json"])

    def get_release(
        self,
        product_id: str,
        version: str,
    ):
        with self.storage.connection() as conn:
            row = conn.execute(
                """
                SELECT release_json FROM releases
                WHERE product_id = ? AND version = ?
                """,
                (product_id, version),
            ).fetchone()

            return (
                json.loads(row["release_json"])
               if row else None
            )
    
    def release_for_ticket(
        self,
        product_id,
        opened_at,
    ):
        from datetime import datetime

        def parse(value):
            dt = datetime.fromisoformat(
                value
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)

            return dt

        with self.storage.connection() as conn:
            rows = conn.execute("""
                SELECT release_json, activated_at
                FROM releases
                WHERE product_id = ?
            """, (product_id,)).fetchall()

        eligible = [
            row for row in rows
            if parse(row["activated_at"])
            <= parse(opened_at)
        ]

        if not eligible:
            return None

        selected = max(
            eligible,
            key=lambda row: parse(
                row["activated_at"]
            ),
        )

        return json.loads(
            selected["release_json"]
        )

    def fail_change(self, order_id):
        """A change that did not pass its gates: tickets held for it go to
        a person instead of being decided under the superseded policy."""
        with self.storage.connection() as conn:
            conn.execute(
                """UPDATE pending_changes SET state='failed', updated_at=?
                WHERE order_id=? AND state='pending'""",
                (time.time(), order_id),
            )
            held = conn.execute(
                "SELECT 1 FROM pragma_table_info('inbox') WHERE name='held'"
            ).fetchone()
            if held:
                conn.execute("UPDATE inbox SET next_retry=0 WHERE held=1 AND done=0")

    def changes(self, product_id):
        with self.storage.connection() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM pending_changes WHERE product_id=?", (product_id,)
                )
            ]

    def policy_for(self, product_id, opened_at, now=None):
        """(state, release, effective_at) for a ticket opened at opened_at.

        state is "pending" when a change that applies to the ticket (its
        effective time is at or before the opening) is not active yet,
        "failed" when such a change failed or exceeded the hold limit, and
        otherwise "release" with the release in force when it opened.
        Tickets opened before a change are never held by it.
        """
        opened = parse_time(opened_at)
        now = time.time() if now is None else now
        state = None
        for change in self.changes(product_id):
            if parse_time(change["effective_at"]) > opened or change["state"] == "active":
                continue
            if change["state"] == "pending" and now - change["received_at"] <= hold_limit():
                state = "pending"
            elif state is None:
                state = "failed"
        if state:
            return state, None, None
        with self.storage.connection() as conn:
            rows = conn.execute(
                "SELECT release_json, activated_at FROM releases WHERE product_id=?",
                (product_id,),
            ).fetchall()
        eligible = [r for r in rows if parse_time(r["activated_at"]) <= opened]
        if not eligible:
            return "release", None, None
        row = max(eligible, key=lambda r: parse_time(r["activated_at"]))
        return "release", json.loads(row["release_json"]), row["activated_at"]

