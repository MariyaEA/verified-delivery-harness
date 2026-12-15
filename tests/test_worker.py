import pytest

from verified_delivery_harness.storage import Storage
from verified_delivery_harness.worker import Worker


@pytest.fixture
def storage(tmp_path):
    db = Storage(str(tmp_path / "test.sqlite3"))

    db.create_order({
        "order_id": "order-1",
        "run_id": "run-1",
        "product_id": "product-1",
        "kind": "new_product",
        "request_text": "Build a return application",
    })

    return db


def test_claim_order_once(storage):
    worker = Worker(storage, None)

    first = worker.claim_order("order-1")
    second = worker.claim_order("order-1")

    assert first is not None
    assert second is None


def test_claim_updates_state(storage):
    worker = Worker(storage, None)

    worker.claim_order("order-1")

    order = storage.get_order("order-1")

    assert order["state"] == "discovering"


@pytest.mark.asyncio
async def test_process_order(storage):
    processed = []

    async def processor(order):
        processed.append(order["order_id"])

    worker = Worker(storage, processor)

    assert await worker.process_order("order-1")
    assert not await worker.process_order("order-1")

    assert processed == ["order-1"]


@pytest.mark.asyncio
async def test_failed_order(storage):
    async def processor(order):
        raise RuntimeError("Build failed")

    worker = Worker(storage, processor)

    assert not await worker.process_order("order-1")

    order = storage.get_order("order-1")

    assert order["state"] == "failed"