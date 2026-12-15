from unittest.mock import AsyncMock

import pytest

from verified_delivery_harness.services import ServiceResponseError, WorldServices


@pytest.mark.asyncio
async def test_retry():
    client = AsyncMock()
    service = WorldServices(client)
    service.tools = {
        "payments_refund": {"inputSchema": {"properties": {"idempotency_key": {}}}}
    }
    client.call_tool.side_effect = [
        {"ok": False, "error": {"code": 503}},
        {"ok": False, "error": {"code": "exceeds_remaining"}},
    ]
    with pytest.raises(ServiceResponseError, match="exceeds_remaining"):
        await service.execute("payments_refund", {"amount": 100}, True, "stable")
    a, b = client.call_tool.await_args_list
    assert a == b
    assert a.args[1] == {"idempotency_key": "stable", "amount": 100}
