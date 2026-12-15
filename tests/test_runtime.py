from unittest.mock import AsyncMock

import pytest

from verified_delivery_harness.runtime import Runtime
from verified_delivery_harness.storage import Storage


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    storage = Storage(
        str(tmp_path / "test.sqlite3")
    )

    instance = Runtime(storage)

    instance.worker.process_order = AsyncMock(
        return_value=True
    )

    return instance


@pytest.mark.asyncio
async def test_schedule_real_order(runtime):
    runtime.schedule("real-order-1")

    task = runtime.tasks["real-order-1"]

    await task

    runtime.worker.process_order.assert_awaited_once_with(
        "real-order-1"
    )


@pytest.mark.asyncio
async def test_ignore_contract_order(runtime):
    runtime.schedule("check-order_id")

    assert runtime.tasks == {}

    runtime.worker.process_order.assert_not_called()


@pytest.mark.asyncio
async def test_ignore_local_order(runtime):
    runtime.schedule("local-order-test")

    assert runtime.tasks == {}


@pytest.mark.asyncio
async def test_duplicate_schedule(runtime):
    runtime.schedule("real-order-1")
    runtime.schedule("real-order-1")

    await runtime.tasks["real-order-1"]

    runtime.worker.process_order.assert_awaited_once()