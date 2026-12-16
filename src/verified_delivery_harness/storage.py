import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

# The pipeline builds every change order as this version (pipeline.py).
CHANGE_VERSION = "2.0.0"


class Storage:
    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row

        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self):
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")

            conn.executescript("""
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'queued',
                    stage TEXT NOT NULL DEFAULT 'queued',
                    note TEXT NOT NULL DEFAULT '',
                    release_json TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                );

                -- A change order is recorded here in the same transaction as
                -- its order row, at receipt, before any interview or build.
                -- Tickets opened at or after effective_at wait until the
                -- change is active (or has failed) instead of being decided
                -- under the superseded policy (run 4: TK-120 paid $172
                -- without approval during the 103 s build).
                CREATE TABLE IF NOT EXISTS pending_changes (
                    order_id TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL,
                    effective_at TEXT NOT NULL,
                    target_version TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    received_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deliveries (
                    product_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (product_id, request_id)
                );
            """)

    def create_order(self, order: dict):
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                INSERT INTO orders (
                    order_id, run_id, product_id,
                    kind, request_json
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO NOTHING
                """,
                (
                    order["order_id"],
                    order["run_id"],
                    order["product_id"],
                    order["kind"],
                    json.dumps(order),
                ),
            )
            created = cursor.rowcount == 1
            if (
                created
                and order.get("kind") == "change"
                and isinstance(order.get("virtual_now"), str)
                and order["virtual_now"]
            ):
                now = time.time()
                conn.execute(
                    """INSERT OR IGNORE INTO pending_changes
                    (order_id, product_id, effective_at, target_version,
                     state, received_at, updated_at)
                    VALUES (?, ?, ?, ?, 'pending', ?, ?)""",
                    (
                        order["order_id"],
                        order["product_id"],
                        order["virtual_now"],
                        CHANGE_VERSION,
                        now,
                        now,
                    ),
                )

            return created

    def get_order(self, order_id: str):
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()

            return dict(row) if row else None

    def update_order(
        self,
        order_id: str,
        state: str,
        stage: str,
        note: str = "",
        release: dict | None = None,
    ):
        with self.connection() as conn:
            cursor = conn.execute(
                """
                UPDATE orders
                SET state = ?,
                    stage = ?,
                    note = ?,
                    release_json = COALESCE(?, release_json),
                    updated_at = CURRENT_TIMESTAMP
                WHERE order_id = ?
                """,
                (
                    state,
                    stage,
                    note,
                    json.dumps(release) if release is not None else None,
                    order_id,
                ),
            )

            return cursor.rowcount == 1

    def save_delivery(
        self,
        product_id: str,
        request_id: str,
        response: dict,
    ):
        with self.connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO deliveries (
                    product_id, request_id, response_json
                )
                VALUES (?, ?, ?)
                ON CONFLICT(product_id, request_id)
                DO NOTHING
                """,
                (
                    product_id,
                    request_id,
                    json.dumps(response),
                ),
            )

            return cursor.rowcount == 1

    def get_delivery(
        self,
        product_id: str,
        request_id: str,
    ):
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT response_json FROM deliveries
                WHERE product_id = ? AND request_id = ?
                """,
                (product_id, request_id),
            ).fetchone()

            return json.loads(row["response_json"]) if row else None

    def original(self, product=None, run=None):
        with self.connection() as c:
            rows = c.execute(
                """SELECT * FROM orders WHERE kind='new_product'
                AND order_id NOT LIKE 'check-%' AND order_id NOT LIKE 'local-order-%'
                AND (? IS NULL OR product_id=?) AND (? IS NULL OR run_id=?)""",
                (product, product, run, run),
            ).fetchall()
        if len(rows) > 1:
            raise ValueError("Ambiguous run")
        return dict(rows[0]) if rows else None
