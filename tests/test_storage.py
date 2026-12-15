
import pytest

from verified_delivery_harness.storage import Storage


@pytest.fixture
def storage(tmp_path):
    return Storage(str(tmp_path / "test.sqlite3"))


@pytest.fixture
def order():
    return {
        "order_id": "order-001",
        "run_id": "run-001",
        "product_id": "product-001",
        "kind": "new_product",
        "request_text": "Build a refund application",
    }


def test_create_order(storage, order):
    assert storage.create_order(order) is True

    saved = storage.get_order("order-001")

    assert saved["state"] == "queued"
    assert saved["product_id"] == "product-001"


def test_duplicate_order(storage, order):
    assert storage.create_order(order) is True
    assert storage.create_order(order) is False


def test_unknown_order(storage):
    assert storage.get_order("unknown") is None


def test_update_order(storage, order):
    storage.create_order(order)

    assert storage.update_order(
        "order-001",
        state="building",
        stage="implement",
        note="Building application",
    )

    saved = storage.get_order("order-001")

    assert saved["state"] == "building"
    assert saved["stage"] == "implement"


def test_order_survives_restart(storage, order):
    storage.create_order(order)

    restarted = Storage(storage.db_path)

    assert restarted.get_order("order-001") is not None


def test_save_delivery(storage):
    response = {
        "request_id": "request-001",
        "status": "handled",
        "served_by_version": "1.0.0",
        "summary": "Ticket processed",
    }

    assert storage.save_delivery(
        "product-001", "request-001", response
    )

    assert storage.get_delivery(
        "product-001", "request-001"
    ) == response


def test_duplicate_delivery_preserves_first_response(storage):
    storage.save_delivery(
        "product-001",
        "request-001",
        {"status": "handled"},
    )

    assert not storage.save_delivery(
        "product-001",
        "request-001",
        {"status": "rejected"},
    )

    assert storage.get_delivery(
        "product-001", "request-001"
    ) == {"status": "handled"}
