"""Isolated Factory contract responses. No World client, runtime or job queue."""

import sqlite3
import uuid
from contextlib import closing

from .attempt import directory, reserved_order
from .contracts import OrderStatusResponse, SubmitOrderResponse


def run_category(value):
    if not isinstance(value, str) or not value:
        return "absent"
    if value == "check-run_id":
        return "fixture"
    if value.startswith("check-"):
        return "check"
    if value.startswith("local-run-"):
        return "local"
    return "other"


def is_check(order):
    """Markers select an inert reply only. They confer no authority."""
    oid = order.get("order_id")
    run = order.get("run_id")
    if not reserved_order(oid) or not isinstance(run, str) or not run:
        return False
    if oid.startswith("local-order-"):
        return (
            bool(oid.removeprefix("local-order-"))
            and run == "local-run-" + oid.removeprefix("local-order-")
            and order.get("client_name") == "Local Test Client"
        )
    if not oid.startswith("check-"):
        return False
    # Match the check-<field> convention independently of Relay routing.
    # No marker authenticates a live order.
    if oid == "check-order_id" and run == "check-run_id":
        return True
    client = order.get("client_name") == "check-client_name"
    request = order.get("request_text") == "check-request_text"
    return (client and request) or (run.startswith("check-") and (client or request))


def submit_check(order):
    if not is_check(order) or order["kind"] not in ("new_product", "change"):
        raise ValueError("Invalid contract submission")
    kind = order["kind"]
    product = (
        order.get("product_id")
        if kind == "change"
        else "check-product-" + uuid.uuid4().hex[:16]
    )
    if not isinstance(product, str) or not product:
        return SubmitOrderResponse(
            accepted=False, product_id="", message="Change order requires product_id"
        )
    # Do not persist the supplied World config, request, or either run ID.
    # The checker may reuse one placeholder order ID across both tool cases.
    with closing(sqlite3.connect(directory() / "checks.sqlite3")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS checks (
            order_id TEXT, kind TEXT, product TEXT NOT NULL, PRIMARY KEY(order_id,kind))""")
        key = (order["order_id"], kind)
        db.execute("INSERT OR IGNORE INTO checks VALUES(?,?,?)", (*key, product))
        saved = db.execute(
            "SELECT product FROM checks WHERE order_id=? AND kind=?", key
        ).fetchone()[0]
    return SubmitOrderResponse(
        accepted=True, product_id=saved, message="Order accepted"
    )


def check_status(order_id):
    path = directory() / "checks.sqlite3"
    if path.exists():
        with closing(sqlite3.connect(path)) as db:
            if db.execute(
                "SELECT 1 FROM checks WHERE order_id=?", (order_id,)
            ).fetchone():
                return OrderStatusResponse(state="queued", stage="queued", note="")
    return OrderStatusResponse(state="failed", stage="lookup", note="Order not found")
