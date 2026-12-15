import json
from datetime import datetime, timezone

from verified_delivery_harness.storage import Storage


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
            or datetime.now(timezone.utc).isoformat()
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
        from datetime import datetime, timezone

        def parse(value):
            dt = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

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