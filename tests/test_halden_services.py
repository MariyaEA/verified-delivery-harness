from decimal import Decimal
from unittest.mock import AsyncMock, call

import pytest

from verified_delivery_harness.halden_services import (
    HaldenServices,
    to_minor_units,
    from_minor_units,
)


@pytest.fixture
def adapter():
    instance = HaldenServices.__new__(
        HaldenServices
    )

    instance.product_id = "product-test"
    instance.services = AsyncMock()

    return instance


@pytest.mark.parametrize(
    "amount, expected",
    [
        ("172.00", 17200),
        ("43.43", 4343),
        ("51.95", 5195),
        ("167.20", 16720),
        ("0.01", 1),
    ],
)
def test_minor_units(amount, expected):
    assert to_minor_units(amount) == expected


def test_from_minor_units():
    assert from_minor_units(4343) == Decimal("43.43")


@pytest.mark.asyncio
async def test_get_ticket(adapter):
    await adapter.get_ticket("ticket-1")

    adapter.services.execute.assert_awaited_once_with(
        "helpdesk_get_ticket",
        {"ticket_id": "ticket-1"},
    )


@pytest.mark.asyncio
async def test_refund_amount(adapter):
    await adapter.refund(
        "order-1",
        "line-1",
        Decimal("172.00"),
        "R1",
        "ticket-1-refund",
    )

    call = adapter.services.execute.call_args

    assert call.args[0] == "payments_refund_line"
    assert call.args[1]["amount"] == 17200
    assert call.args[1]["line_id"] == "line-1"
    assert call.kwargs["mutation"] is True


@pytest.mark.asyncio
async def test_duplicate_refund_key(adapter):
    arguments = (
        "order-1",
        "line-1",
        Decimal("172.00"),
        "R1",
        "ticket-1-refund",
    )

    await adapter.refund(*arguments)
    await adapter.refund(*arguments)

    calls = adapter.services.execute.call_args_list

    assert (
        calls[0].kwargs["operation_key"]
        == calls[1].kwargs["operation_key"]
    )


@pytest.mark.asyncio
async def test_negative_refund_rejected(adapter):
    with pytest.raises(ValueError):
        await adapter.refund(
            "order-1",
            "line-1",
            Decimal("-10"),
            "R1",
            "ticket-1-refund",
        )

    adapter.services.execute.assert_not_called()


@pytest.mark.asyncio
async def test_request_approval(adapter):
    await adapter.request_approval(
        "ticket-1",
        Decimal("412"),
        "Refund requires approval",
        "ticket-1-approval",
    )

    call = adapter.services.execute.call_args

    assert call.args[0] == "teamchat_request_approval"
    assert call.args[1]["amount"] == 41200
    assert call.args[1]["channel"] == "refund-approvals"

@pytest.mark.asyncio
async def test_invalid_ticket_status(adapter):
    with pytest.raises(ValueError):
        await adapter.set_status(
            "ticket-1",
            "invalid",
            "ticket-1-status",
        )

    adapter.services.execute.assert_not_called()