
import pytest

from verified_delivery_harness.orchestrator import Orchestrator
from verified_delivery_harness.storage import Storage


@pytest.fixture
def orchestrator(tmp_path):
    storage = Storage(str(tmp_path / "test.sqlite3"))
    return Orchestrator(storage)


@pytest.fixture
def order():
    return {
        "order_id": "order-001",
        "run_id": "run-001",
        "kind": "new_product",
        "client_name": "Local test client",
        "request_text": "Build a refund application",
    }


def test_submit_order(orchestrator, order):
    result = orchestrator.submit_order(order)

    assert result.accepted is True
    assert result.product_id.startswith("product-")


def test_duplicate_order(orchestrator, order):
    first = orchestrator.submit_order(order.copy())
    second = orchestrator.submit_order(order.copy())

    assert first.product_id == second.product_id
    assert second.message == "Order already accepted"


def test_order_status(orchestrator, order):
    orchestrator.submit_order(order)

    result = orchestrator.order_status("order-001")

    assert result.state == "queued"
    assert result.release is None


def test_unknown_order(orchestrator):
    result = orchestrator.order_status("unknown")

    assert result.state == "failed"


def test_change_requires_product_id(orchestrator, order):
    order["kind"] = "change"

    result = orchestrator.submit_order(order)

    assert result.accepted is False


def test_change_preserves_product_id(orchestrator, order):
    original = orchestrator.submit_order(order.copy())

    order["order_id"] = "order-002"
    order["kind"] = "change"
    order["product_id"] = original.product_id

    result = orchestrator.submit_order(order)

    assert result.accepted is True
    assert result.product_id == original.product_id
