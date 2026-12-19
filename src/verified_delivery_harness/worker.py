import asyncio
import json
import os
import time
from datetime import datetime

from verified_delivery_harness.deployment import DeploymentManager
from verified_delivery_harness.storage import Storage

from .diagnostics import describe_error, is_transient, warn


class Worker:
    def __init__(self, storage: Storage, processor, sleep=asyncio.sleep):
        self.storage = storage
        self.processor = processor
        self.sleep = sleep
        self.max_retries = int(os.getenv("HARNESS_ORDER_RETRIES", "6"))
        self.retry_base = float(os.getenv("HARNESS_ORDER_RETRY_BASE_S", "20"))

    def retries(self, order_id, bump=False):
        """Durable count of transient retries for an order (survives restart)."""
        with self.storage.connection() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS order_retries(order_id TEXT PRIMARY KEY, attempts INTEGER)")
            if bump:
                conn.execute("INSERT INTO order_retries VALUES(?,1) ON CONFLICT(order_id) "
                             "DO UPDATE SET attempts=attempts+1", (order_id,))
            row = conn.execute("SELECT attempts FROM order_retries WHERE order_id=?", (order_id,)).fetchone()
            return row[0] if row else 0

    def retry_delay(self, order, exc):
        """Seconds to wait before retrying, or None when the failure is
        permanent, the retry budget is spent, or the order's World
        credentials expire before the retry could run."""
        if not is_transient(exc):
            return None
        oid = order["order_id"]
        if self.retries(oid) >= self.max_retries:
            return None
        delay = min(300.0, self.retry_base * 2 ** self.retries(oid))
        expires = (order.get("world") or {}).get("expires_at")
        if isinstance(expires, str):
            try:
                end = datetime.fromisoformat(expires).timestamp()
            except ValueError:
                end = None
            if end is not None and time.time() + delay + 60 >= end:
                return None
        self.retries(oid, bump=True)
        return delay

    def claim_order(self, order_id: str):
        with self.storage.connection() as conn:
            cursor = conn.execute(
                """
                UPDATE orders
                SET state = 'discovering',
                    stage = 'discovery',
                    updated_at = CURRENT_TIMESTAMP
                WHERE order_id = ?
                AND state = 'queued'
                """,
                (order_id,),
            )

            if cursor.rowcount != 1:
                return None

            row = conn.execute(
                """
                SELECT request_json FROM orders
                WHERE order_id = ?
                """,
                (order_id,),
            ).fetchone()

            return json.loads(row["request_json"])

    async def process_order(self, order_id: str):
        order = self.claim_order(order_id)

        if order is None:
            return False

        try:
            await self.processor(order)
            return True

        except Exception as exc:  # noqa: BLE001 - isolate individual jobs and redact errors
            delay = self.retry_delay(order, exc)
            if delay is not None:
                # A transient World or network failure: the order goes back to
                # the queue durably and runs again after a bounded backoff.
                # Saved discovery answers and the ledger are reused; nothing
                # is reset. A change keeps holding its tickets meanwhile.
                stage = self.storage.get_order(order_id)["stage"]
                warn(stage, exc)
                error = describe_error(exc)
                self.storage.update_order(
                    order_id, state="queued", stage=stage,
                    note=f"retry {self.retries(order_id)} after transient {error['type']}",
                )
                if self.sleep is not None:
                    await self.sleep(delay)
                    return await self.process_order(order_id)
                return False
            if order.get("kind") == "change":
                # Tickets held for this change go to a person; they are
                # never decided under the superseded policy.
                DeploymentManager(self.storage).fail_change(order_id)
            stage = self.storage.get_order(order_id)["stage"]
            warn(stage, exc)
            error = describe_error(exc)
            self.storage.update_order(
                order_id,
                state="failed",
                stage=stage,
                note=f"{error['type']} {error['message']}",
            )

            return False
