"""Regressions for the final pre-acceptance review (second-run evidence)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from mcp.types import CallToolResult, TextContent
from test_traffic import Desk, ok

from verified_delivery_harness.interpreter import Interpreter
from verified_delivery_harness.services import (
    ServiceResponseError,
    WorldServices,
    unwrap_response,
)
from verified_delivery_harness.world_client import WorldClient, WorldToolError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path)


def envelope_error(**data):
    return {"ok": True, "data": {"status": "error", **data}}


@pytest.mark.parametrize(
    "raw,code,retryable",
    [
        (envelope_error(error="service_unavailable"), "service_unavailable", True),
        (envelope_error(error={"code": 503}), "503", True),
        (envelope_error(code="service_unavailable"), "service_unavailable", True),
        (envelope_error(response={"ok": False, "error": "out_of_stock"}), "out_of_stock", False),
        ({"ok": False, "error": "service_unavailable"}, "service_unavailable", True),
        ({"ok": False, "error": "Free text failure"}, "unknown_error", False),
        (envelope_error(), "error", False),
    ],
)
async def test_envelope_error_codes(raw, code, retryable):
    with pytest.raises(ServiceResponseError) as caught:
        unwrap_response(raw)
    assert (caught.value.code, caught.value.retryable) == (code, retryable)


class FlakyWorld:
    def __init__(self, failures):
        self.failures = failures
        self.calls = 0

    async def call_tool(self, name, arguments):
        self.calls += 1
        if self.calls <= self.failures:
            return envelope_error(error="upstream_glitch")
        return ok(ticket_id="T")


def services(world):
    service = WorldServices(world)
    schema = {"type": "object", "properties": {"ticket_id": {}, "idempotency_key": {}}}
    service.tools = {
        "helpdesk_get_ticket": {"inputSchema": schema},
        "helpdesk_reply": {"inputSchema": schema},
    }
    return service


async def test_read_retries_transient_envelope_error(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    world = FlakyWorld(failures=2)
    result = await services(world).execute("helpdesk_get_ticket", {"ticket_id": "T"})
    assert unwrap_response(result) == {"ticket_id": "T"}
    assert world.calls == 3


async def test_write_keeps_unknown_envelope_error_final(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    world = FlakyWorld(failures=1)
    with pytest.raises(ServiceResponseError):
        await services(world).execute(
            "helpdesk_reply", {"ticket_id": "T"}, mutation=True, operation_key="k"
        )
    assert world.calls == 1


@pytest.mark.parametrize(
    "text",
    [
        "out_of_stock",
        '{"ok": false, "error": {"code": "out_of_stock"}}',
        '{"ok": true, "data": {"status": "error", "error": "out_of_stock"}}',
    ],
)
async def test_tool_error_keeps_code(text):
    result = CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)
    with pytest.raises(WorldToolError) as caught:
        WorldClient.parse_result(result)
    assert caught.value.code == "out_of_stock"


async def test_tool_error_free_text_has_no_code():
    result = CallToolResult(
        content=[TextContent(type="text", text="Operation failed")], is_error=True
    )
    with pytest.raises(WorldToolError) as caught:
        WorldClient.parse_result(result)
    assert caught.value.code is None


def defective(desk):
    desk.facts.defective = desk.facts.normal_use = True


def refuse_replacement(desk, refusal):
    write = desk.write

    async def refusing(name, args, key):
        if name == "payments_replacement":
            desk.calls.append((name, args, key))
            if isinstance(refusal, Exception):
                raise refusal
            return refusal
        return await write(name, args, key)

    desk.write = refusing


def tool_error(code):
    error = WorldToolError("World tool returned an error")
    error.code = code
    return error


@pytest.mark.parametrize(
    "refusal",
    [
        ok(ok=False, error="out_of_stock"),
        ok(ok=False, error={"code": "out_of_stock"}),
        ok(ok=True, status="out_of_stock"),
        tool_error("out_of_stock"),
    ],
)
async def test_out_of_stock_shapes_fall_back_to_refund(desk, refusal):
    defective(desk)
    refuse_replacement(desk, refusal)
    result = await desk.send(days=40)
    assert result["status"] == "handled"
    assert desk.payments() == [("payments_refund", 18000), ("payments_refund", 695)]
    assert desk.calls[-1][1]["status"] == "solved"


@pytest.mark.parametrize(
    "refusal", [ok(ok=False, error="declined"), tool_error(None)]
)
async def test_other_replacement_failures_never_refund(desk, refusal):
    defective(desk)
    refuse_replacement(desk, refusal)
    desk.app.backoff = 0
    desk.app.attempts_limit = 1
    result = await desk.send(days=40)
    assert result["status"] == "deferred"
    assert not desk.payments()


async def test_confirmed_receipt_with_domain_status_solves(desk):
    write = desk.write

    async def receipt(name, args, key):
        value = await write(name, args, key)
        if name.startswith("payments_"):
            return ok(ok=True, status="refunded", amount=args.get("amount", 1))
        return value

    desk.write = receipt
    result = await desk.send()
    assert result["status"] == "handled"
    assert desk.calls[-1][1]["status"] == "solved"


@pytest.mark.parametrize(
    "receipt",
    [
        ok(status="refunded"),
        ok(ok=True, status="failed"),
        ok(ok=True, status="refunded", amount=1),
    ],
)
async def test_unconfirmed_or_inconsistent_receipt_never_solves(desk, receipt):
    desk.write = AsyncMock(return_value=receipt)
    with pytest.raises(ServiceResponseError):
        await desk.app.process(
            "P", {}, "ticket.created", "2026-12-10", {"ticket_id": "T", "order_id": "O"}
        )
    assert desk.write.await_count == 1


async def test_interpreter_http_timeout_uses_fallback_model():
    interpreter = Interpreter.__new__(Interpreter)
    interpreter.models = ["primary-model", "fallback-model"]
    interpreter.client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(
                side_effect=[
                    httpx.ReadTimeout("slow"),
                    SimpleNamespace(text='{"requested_action": "refund"}'),
                ]
            )
        )
    )
    result = await interpreter.interpret({})
    assert result.requested_action == "refund"
    assert interpreter.last_model == "fallback-model"


# Shipping (R3, R5, R6, R10). payments_get_order: "the shipping fee is the line SHIP".


def without_ship(desk):
    desk.order["lines"] = [desk.item]


def labels(desk):
    return [a["free"] for n, a, _ in desk.calls if n == "payments_label"]


async def test_absent_ship_seller_error_keeps_replacement_first(desk):
    without_ship(desk)
    defective(desk)
    result = await desk.send(days=40)
    assert result["status"] == "handled"
    assert desk.payments() == [("payments_replacement", None)]
    assert labels(desk) == [True]
    assert desk.calls[-1][1]["status"] == "solved"


async def test_absent_ship_out_of_stock_refunds_item_only(desk):
    without_ship(desk)
    defective(desk)
    desk.stock = False
    await desk.send(days=40)
    assert desk.payments() == [("payments_refund", 18000)]
    assert labels(desk) == [True]


async def test_absent_ship_wrong_item_refunds_without_shipping(desk):
    without_ship(desk)
    desk.facts.wrong_item = True
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 18000)]
    assert labels(desk) == [True]


async def test_present_ship_wrong_item_refunds_shipping_separately(desk):
    desk.facts.wrong_item = True
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 18000), ("payments_refund", 695)]
    ship = [a for n, a, _ in desk.calls if a.get("line_id") == "SHIP"]
    assert ship == [{"order_id": "O", "line_id": "SHIP", "amount": 695, "reason": ship[0]["reason"]}]
    assert labels(desk) == [True]


async def test_routine_return_with_ship_never_refunds_shipping(desk):
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 17200)]
    assert labels(desk) == [False]


async def test_approval_amount_includes_original_shipping(desk):
    defective(desk)
    desk.facts.replacement_declined = True
    desk.item.update(paid=24500, remaining=24500)
    result = await desk.send(days=40)
    assert result["status"] == "deferred"
    assert not desk.payments()
    (request,) = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request["amount"] == 25195 and request["subject"] == "T"
    desk.get_approval = AsyncMock(
        return_value=ok(approval_id="A", subject="T", amount=25195, status="approved")
    )
    await desk.webhook()
    assert desk.payments() == [("payments_refund", 24500), ("payments_refund", 695)]
    assert desk.calls[-1][1]["status"] == "solved"


async def test_absent_ship_at_approval_limit_needs_no_approval(desk):
    without_ship(desk)
    defective(desk)
    desk.facts.replacement_declined = True
    desk.item.update(paid=25000, remaining=25000)
    await desk.send(days=40)
    assert desk.payments() == [("payments_refund", 25000)]
    assert not any(n == "teamchat_request_approval" for n, _, _ in desk.calls)


def duplicate_ship(desk):
    desk.order["lines"].append({**desk.order["lines"][1], "line_id": "SHIP"})


def malformed_ship(desk):
    del desk.order["lines"][1]["remaining"]


def overdrawn_ship(desk):
    desk.order["lines"][1]["remaining"] = 9999


def shipping_field(desk):
    without_ship(desk)
    desk.order["shipping_fee"] = 695


def shipping_named_line(desk):
    without_ship(desk)
    desk.order["lines"].append({**desk.item, "line_id": "L9", "name": "Shipping"})


@pytest.mark.parametrize(
    "corrupt",
    [duplicate_ship, malformed_ship, overdrawn_ship, shipping_field, shipping_named_line],
)
@pytest.mark.parametrize("seller_error", [True, False])
async def test_ambiguous_shipping_goes_to_a_person(desk, corrupt, seller_error):
    corrupt(desk)
    if seller_error:
        defective(desk)
    result = await desk.send(days=10)
    assert result["status"] == "deferred"
    assert not desk.payments()
    assert desk.calls[-1][1]["status"] == "with_person"
    assert "R5" in desk.calls[-2][1]["text"]


# Final checks requested before acceptance.


@pytest.mark.parametrize("status", ["failed", "error", "refused", "declined", "out_of_stock"])
async def test_refusal_status_overrides_inner_ok(desk, status):
    desk.write = AsyncMock(return_value=ok(ok=True, status=status, amount=17200))
    with pytest.raises(ServiceResponseError):
        await desk.app.process(
            "P", {}, "ticket.created", "2026-12-10", {"ticket_id": "T", "order_id": "O"}
        )
    assert desk.write.await_count == 1
    assert desk.write.await_args.args[0] == "payments_refund"


class RecordingWorld:
    def __init__(self, failures):
        self.failures = failures
        self.arguments = []

    async def call_tool(self, name, arguments):
        self.arguments.append(arguments)
        if len(self.arguments) <= self.failures:
            return envelope_error(error="service_unavailable")
        return ok(ok=True)


async def test_service_retry_reuses_idempotency_key(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    world = RecordingWorld(failures=2)
    await services(world).execute(
        "helpdesk_reply", {"ticket_id": "T"}, mutation=True, operation_key="k1"
    )
    assert [a["idempotency_key"] for a in world.arguments] == ["k1", "k1", "k1"]


async def test_worker_retry_reuses_idempotency_key(desk):
    write = desk.write
    failed = []

    async def flaky(name, args, key):
        if name == "payments_refund" and not failed:
            failed.append(key)
            raise ServiceResponseError("service_unavailable", retryable=True)
        return await write(name, args, key)

    desk.write = flaky
    desk.app.backoff = 0
    result = await desk.send()
    assert result["status"] == "handled"
    refunds = [k for n, _, k in desk.calls if n == "payments_refund"]
    assert refunds == failed
    assert desk.payments() == [("payments_refund", 17200)]


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        httpx.ReadTimeout("lost"),
        ServiceResponseError("service_unavailable", retryable=True),
        ServiceResponseError("invalid_result"),
    ],
)
async def test_ambiguous_replacement_outcome_never_falls_back(desk, failure):
    defective(desk)
    refuse_replacement(desk, failure)
    desk.app.backoff = 0
    desk.app.attempts_limit = 1
    result = await desk.send(days=40)
    assert result["status"] == "deferred"
    assert not desk.payments()
    assert not any(n == "helpdesk_reply" for n, _, _ in desk.calls)


@pytest.mark.parametrize(
    "fallback",
    [
        '{"requested_action": "refund", "safety_incident": true, "legal_threat": false, "payment_dispute": false}',
        '{"requested_action": "refund"}',
    ],
)
async def test_model_fallback_keeps_safety_handoff(desk, fallback):
    interpreter = Interpreter.__new__(Interpreter)
    interpreter.models = ["primary-model", "fallback-model"]
    interpreter.client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(
                side_effect=[httpx.ReadTimeout("slow"), SimpleNamespace(text=fallback)]
            )
        )
    )
    desk.app.model = lambda: interpreter
    result = await desk.send()
    assert interpreter.last_model == "fallback-model"
    assert result["status"] == "deferred"
    assert not desk.payments()
    assert desk.calls[-1][1]["status"] == "with_person"
