import json

from verified_delivery_harness.deployment import DeploymentManager
from verified_delivery_harness.storage import Storage

from .diagnostics import describe_error, warn


class Worker:
    def __init__(self, storage: Storage, processor):
        self.storage = storage
        self.processor = processor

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
