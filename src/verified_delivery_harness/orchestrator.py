
import json
import uuid

from verified_delivery_harness.contracts import (
    OrderStatusResponse,
    SubmitOrderResponse,
)
from verified_delivery_harness.storage import Storage


class Orchestrator:
    def __init__(self, storage: Storage):
        self.storage = storage

    def submit_order(self, order: dict) -> SubmitOrderResponse:
        order_id = order["order_id"]

        existing = self.storage.get_order(order_id)

        if existing:
            return SubmitOrderResponse(
                accepted=True,
                product_id=existing["product_id"],
                message="Order already accepted",
            )

        if order["kind"] == "change":
            if not order.get("product_id"):
                return SubmitOrderResponse(
                    accepted=False,
                    product_id="",
                    message="Change order requires product_id",
                )
        else:
            order["product_id"] = (
                f"product-{uuid.uuid4().hex[:16]}"
            )

        created = self.storage.create_order(order)

        saved = self.storage.get_order(order_id)

        return SubmitOrderResponse(
            accepted=True,
            product_id=saved["product_id"],
            message=(
                "Order queued"
                if created
                else "Order already accepted"
            ),
        )

    def order_status(
        self, order_id: str
    ) -> OrderStatusResponse:
        order = self.storage.get_order(order_id)

        if not order:
            return OrderStatusResponse(
                state="failed",
                stage="lookup",
                note="Order not found",
            )

        release = (
            json.loads(order["release_json"])
            if order["release_json"]
            else None
        )

        return OrderStatusResponse(
            state=order["state"],
            stage=order["stage"],
            note=order["note"],
            release=release,
        )
