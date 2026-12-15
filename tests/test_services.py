import pytest

from jsonschema import ValidationError

from verified_delivery_harness.services import (
    WorldServices,
    idempotency_key,
)


class FakeWorld:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return [{
            "name": "payments_refund",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "idempotency_key": {
                        "type": "string"
                    },
                },
                "required": [
                    "amount",
                    "idempotency_key",
                ],
                "additionalProperties": False,
            },
        }]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))

        return {"success": True}


def test_stable_idempotency_key():
    first = idempotency_key(
        "product-1", "ticket-1", "refund"
    )

    second = idempotency_key(
        "product-1", "ticket-1", "refund"
    )

    assert first == second


def test_different_actions():
    assert idempotency_key(
        "product-1", "ticket-1", "refund"
    ) != idempotency_key(
        "product-1", "ticket-1", "credit"
    )


@pytest.mark.asyncio
async def test_service_discovery():
    services = WorldServices(FakeWorld())

    await services.initialize()

    assert "payments_refund" in services.tools


@pytest.mark.asyncio
async def test_valid_mutation():
    world = FakeWorld()
    services = WorldServices(world)

    await services.initialize()

    result = await services.execute(
        "payments_refund",
        {"amount": 172},
        mutation=True,
        operation_key="refund-001",
    )

    assert result["success"]
    assert world.calls[0][1][
        "idempotency_key"
    ] == "refund-001"


@pytest.mark.asyncio
async def test_mutation_without_key():
    services = WorldServices(FakeWorld())

    await services.initialize()

    with pytest.raises(ValueError):
        await services.execute(
            "payments_refund",
            {"amount": 172},
            mutation=True,
        )


@pytest.mark.asyncio
async def test_invalid_arguments():
    world = FakeWorld()
    services = WorldServices(world)

    await services.initialize()

    with pytest.raises(ValidationError):
        await services.execute(
            "payments_refund",
            {"amount": "invalid"},
            mutation=True,
            operation_key="refund-001",
        )

    assert world.calls == []