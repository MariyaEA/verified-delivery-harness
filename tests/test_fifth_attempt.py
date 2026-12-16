"""Regression tests for the fourth-attempt audit (AUDIT-fourth-attempt.md).

Complete workflows against the mock World (Desk) with synthetic orders. Each
section names the audit defect it covers. Amounts come from the brief's
worked examples (E3, E4, E7, E9) and the change order's worked example; no
ticket IDs or hidden expectations are used.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from test_traffic import Desk, line, ok

from verified_delivery_harness.halden import ReturnRequest, evaluate_return
from verified_delivery_harness.interpreter import TicketIntent
from verified_delivery_harness.mold import BASE_POLICY, HOLIDAY_POLICY
from verified_delivery_harness.world_client import WorldToolError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path)


def say(desk, text, **facts):
    """Customer text plus what the model extracted (None = model was silent)."""
    desk.ticket["text"] = text
    base = {
        "safety_incident": False,
        "legal_threat": False,
        "payment_dispute": False,
        "defective": False,
        "wrong_item": False,
        "damaged_on_arrival": False,
        "missing_parts": False,
        "unused": None,
        "original_condition": None,
        "requested_action": "refund",
    }
    desk.facts = TicketIntent(**{**base, **facts})
    desk.model.interpret.return_value = desk.facts


def money(desk):
    """Every payment call in order, including refused ones, with amounts."""
    return [
        (n, a.get("line_id"), a.get("amount"))
        for n, a, _ in desk.calls
        if n.startswith("payments_") and n != "payments_label"
    ]


def labels(desk):
    return [a["free"] for n, a, _ in desk.calls if n == "payments_label"]


def statuses(desk):
    return [a["status"] for n, a, _ in desk.calls if n == "helpdesk_set_status"]


def replies(desk):
    return [a["text"] for n, a, _ in desk.calls if n == "helpdesk_reply"]


def at(desk, opened, r="r", ticket="T"):
    return desk.app.deliver(
        "P", r, "ticket.created", opened, {"ticket_id": ticket, "order_id": "O"}
    )


def tool_error(code):
    error = WorldToolError("World tool returned an error")
    error.code = code
    return error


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


# ------------------------------------------------- D1 replacement, shipping


def e4(desk):
    """E4: headlamp $45 plus $6.95 shipping, delivered Dec 10, ticket Dec 11,
    arrived cracked."""
    desk.order["delivered_on"] = "2026-12-10"
    desk.item.update(line(4500), name="Headlamp", sku="HL-1")
    say(
        desk,
        "My headlamp arrived cracked.",
        damaged_on_arrival=True,
        item_description="headlamp",
        requested_action="unknown",
    )


async def test_d1_engine_replacement_moves_no_money():
    request = ReturnRequest(
        delivery_date=date(2026, 12, 10),
        opened_date=date(2026, 12, 11),
        item_paid=Decimal("45.00"),
        shipping_paid=Decimal("6.95"),
        identified=True,
        damaged_on_arrival=True,
        replacement_available=True,
    )
    for policy in (BASE_POLICY, HOLIDAY_POLICY):
        offered = evaluate_return(request, policy)
        assert offered.action == "offer_replacement"
        assert offered.shipping_refund == 0 and offered.amount == 0
        declined = evaluate_return(
            ReturnRequest(**{**request.__dict__, "replacement_declined": True}), policy
        )
        assert (declined.action, declined.amount) == ("refund", Decimal("51.95"))
        assert declined.label_fee == 0


async def test_d1_e4_replacement_in_stock_free_label_no_money(desk):
    e4(desk)
    result = await at(desk, "2026-12-11T15:00:00Z")
    assert result["status"] == "handled"
    assert money(desk) == [("payments_replacement", "L", None)]
    assert not any(a.get("line_id") == "SHIP" for _, a, _ in desk.calls)
    assert labels(desk) == [True]
    assert statuses(desk) == ["solved"]
    (reply,) = replies(desk)
    assert "replacement has been arranged" in reply and "free return label" in reply
    assert "$" not in reply and "R3" in reply


async def test_d1_e4_out_of_stock_refunds_item_and_shipping_once(desk):
    e4(desk)
    desk.stock = False
    await at(desk, "2026-12-11T15:00:00Z")
    await at(desk, "2026-12-11T15:00:00Z", r="again")  # duplicate delivery
    assert money(desk) == [
        ("payments_replacement", "L", None),  # refused: out_of_stock
        ("payments_refund", "L", 4500),
        ("payments_refund", "SHIP", 695),
    ]
    assert sum(a for *_, a in money(desk) if a) == 5195  # E4: $51.95
    assert labels(desk) == [True] and statuses(desk) == ["solved"]
    (reply,) = replies(desk)
    assert "out of stock" in reply and "$45.00" in reply and "$6.95" in reply


async def test_d1_e4_declined_replacement_refunds_without_trying(desk):
    e4(desk)
    say(
        desk,
        "My headlamp arrived cracked. I don't want a replacement, refund me.",
        damaged_on_arrival=True,
        replacement_declined=True,
        item_description="headlamp",
    )
    await at(desk, "2026-12-11T15:00:00Z")
    assert money(desk) == [
        ("payments_refund", "L", 4500),
        ("payments_refund", "SHIP", 695),
    ]
    (reply,) = replies(desk)
    assert "declined a replacement" in reply and "refunded" in reply


@pytest.mark.parametrize(
    "failure",
    [TimeoutError(), tool_error(None), ok(ok=False, error="declined")],
)
async def test_d1_e4_unknown_replacement_failure_never_refunds(desk, failure):
    e4(desk)
    refuse_replacement(desk, failure)
    desk.app.backoff = 0
    desk.app.attempts_limit = 1
    result = await at(desk, "2026-12-11T15:00:00Z")
    assert result["status"] == "deferred"
    assert money(desk) == [("payments_replacement", "L", None)]
    assert not replies(desk)


async def test_d1_gift_order_defect_gets_replacement_without_credit(desk):
    e4(desk)
    desk.order["gift"] = True
    await at(desk, "2026-12-11T15:00:00Z")
    assert money(desk) == [("payments_replacement", "L", None)]


async def test_d1_wrong_item_exchange_moves_no_money(desk):
    desk.facts.requested_action = "exchange"
    desk.facts.wrong_item = True
    desk.facts.exchange_sku = "C2"
    desk.ticket["text"] += " wrong one sent, exchange for C2"
    desk.order["lines"].append({**line(), "sku": "C2", "line_id": "X", "name": "Shoe"})
    await desk.send(days=44)
    assert money(desk) == [("payments_exchange", "L", None)]


# ------------------------------------------------------------- D2 gifts (E7)


def e7(desk, text="This fleece was a gift. Can I get cash back for it?", **facts):
    """E7: fleece, $90, bought as a gift; the recipient asks for cash back
    on day 10. No condition is stated."""
    desk.order["gift"] = True
    desk.ticket["customer"] = "R"
    desk.customer_returns = AsyncMock(return_value=ok(count=0))
    desk.item.update(line(9000), name="Fleece", sku="FL-1")
    say(desk, text, gift=True, item_description="fleece", **facts)


async def test_d2_e7_gift_recipient_gets_82_credit_without_question(desk):
    e7(desk)
    result = await desk.send(days=10)
    assert result["status"] == "handled"
    credits = [a for n, a, _ in desk.calls if n == "payments_credit"]
    assert credits == [
        {
            "order_id": "O",
            "line_id": "L",
            "amount": 8200,
            "reason": "R1, R6, R5, R8",
            "customer": "R",
        }
    ]
    assert not [n for n, _, _ in desk.calls if n == "payments_refund"]
    assert labels(desk) == [False] and statuses(desk) == ["solved"]
    assert "credit of $82.00" in replies(desk)[0]
    desk.customer_returns.assert_awaited_with("R", 90)


@pytest.mark.parametrize(
    "text,facts",
    [
        ("It was a gift but I wore it twice and it's not for me.", {}),
        ("It was a gift. It has a stain on the sleeve now.", {}),
        ("It was a gift. Can I get cash back?", {"unused": False}),
        ("It was a gift. Can I get cash back?", {"original_condition": False}),
    ],
)
async def test_d2_gift_with_wear_or_model_false_is_never_paid(desk, text, facts):
    e7(desk, text, **facts)
    await desk.send(days=10)
    assert not money(desk)


async def test_d2_silent_gift_outside_full_refund_window_still_asks(desk):
    e7(desk)
    await desk.send(days=40)  # R2 window: not the documented example
    assert not money(desk)
    assert statuses(desk) == ["waiting_on_customer"]


async def test_d2_silent_non_gift_still_asks(desk):
    say(desk, "Doesn't fit, I want my money back.")
    await desk.send(days=10)
    assert not money(desk) and statuses(desk) == ["waiting_on_customer"]


async def test_d2_silent_gift_above_limit_still_needs_approval(desk):
    e7(desk)
    desk.item.update(line(30000))
    result = await desk.send(days=10)
    assert result["status"] == "deferred" and not money(desk)
    (request,) = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request["amount"] == 29200


async def test_d2_silent_gift_final_sale_still_declined(desk):
    e7(desk)
    desk.item["final_sale"] = True
    await desk.send(days=10)
    assert not money(desk) and "(R4)" in replies(desk)[0]


async def test_d2_silent_gift_found_by_email_still_verifies_identity(desk):
    e7(desk, "This fleece was a gift, order email buyer@example.invalid, cash back?")
    desk.ticket.pop("order_id", None)
    desk.find_orders = AsyncMock(return_value=ok(order_ids=["O"]))
    await desk.app.deliver("P", "r", "ticket.created", "2026-11-30T15:00:00Z", {"ticket_id": "T"})
    assert not money(desk) and statuses(desk) == ["waiting_on_customer"]


# ------------------------------------------------------ D3 missing parts (R7)


async def test_d3_missing_part_alone_is_r7_deduction(desk):
    desk.item.update(line(10000), name="Daypack", sku="DP-1")
    say(
        desk,
        "Returning the daypack, never used, but it's missing the rain cover.",
        item_description="daypack",
        unused=True,
        original_condition=False,  # the run-4 model reading
        missing_parts=True,
    )
    await desk.send(days=9)
    # $100 x 0.85 = $85, less the $8 label.
    assert money(desk) == [("payments_refund", "L", 7700)]
    assert "R7" in replies(desk)[0] and statuses(desk) == ["solved"]


@pytest.mark.parametrize(
    "text",
    [
        "Returning the daypack, never used, but it's missing the rain cover and the strap is torn.",
        "Returning the daypack, never used, missing the rain cover, and it got scratched.",
        "Returning the daypack. I wore it twice and it's missing the rain cover.",
    ],
)
async def test_d3_missing_part_with_damage_is_not_refunded(desk, text):
    desk.item.update(line(10000), name="Daypack", sku="DP-1")
    say(
        desk,
        text,
        item_description="daypack",
        unused=True,
        original_condition=False,
        missing_parts=True,
    )
    await desk.send(days=9)
    assert not money(desk)


async def test_d3_model_missing_parts_without_words_keeps_its_false(desk):
    desk.item.update(line(10000), name="Daypack", sku="DP-1")
    say(
        desk,
        "Returning the daypack, never used.",
        item_description="daypack",
        unused=True,
        original_condition=False,
        missing_parts=True,
    )
    await desk.send(days=9)
    assert not money(desk)


async def test_d3_missing_part_negated_damage_is_still_r7(desk):
    desk.item.update(line(10000), name="Daypack", sku="DP-1")
    say(
        desk,
        "Returning the daypack, never used and not damaged, but I lost the rain cover.",
        item_description="daypack",
        unused=True,
        original_condition=False,
        missing_parts=True,
    )
    await desk.send(days=9)
    assert money(desk) == [("payments_refund", "L", 7700)]


async def test_d3_prompt_no_longer_maps_missing_parts_to_original_false():
    from verified_delivery_harness.interpreter import SYSTEM_PROMPT

    assert "false when they report damage or missing parts" not in SYSTEM_PROMPT
    assert "Missing\nparts alone do not make original_condition false" in SYSTEM_PROMPT


# ------------------------------------------------------- D4 kit parts (E9)


def cook_kit(desk, pot="Pot", pan="Pan"):
    """E9: cook kit, $120 (pot list $80, pan list $60)."""
    desk.item.update(
        line(12000),
        name="Cook Kit",
        sku="CK-1",
        kit_parts=[
            {"name": pot, "sku": "CK-POT", "list_price": 8000},
            {"name": pan, "sku": "CK-PAN", "list_price": 6000},
        ],
    )


async def test_d4_e9_part_named_with_its_kit_is_the_part(desk):
    cook_kit(desk)
    say(
        desk,
        "Returning the unused pan from my cook kit.",
        item_description="the pan from my cook kit",
        unused=True,
    )
    await desk.send(days=12)
    # E9: $120 x 60 / 140 = $51.43, less $8.
    assert money(desk) == [("payments_refund", "L", 4343)]
    assert "R12" in replies(desk)[0]


async def test_d4_returned_part_wins_over_kept_part(desk):
    cook_kit(desk)
    say(
        desk,
        "Sending back the pan from the cook kit, unused. Keeping the pot.",
        item_description=None,
        unused=True,
    )
    await desk.send(days=12)
    assert money(desk) == [("payments_refund", "L", 4343)]


async def test_d4_part_named_by_its_own_word_never_refunds_the_kit(desk):
    """Latent run-4 case: part names share the kit's word ("Cook Pan")."""
    cook_kit(desk, pot="Cook Pot", pan="Cook Pan")
    say(
        desk,
        "Sending back the unused pan from the cook kit.",
        item_description=None,
        unused=True,
    )
    await desk.send(days=12)
    assert money(desk) == [("payments_refund", "L", 4343)]
    assert not any(a == 11200 for *_, a in money(desk))


@pytest.mark.parametrize(
    "text",
    [
        "Returning the pot and the pan from my cook kit, both unused.",
        "I'm keeping the pot, never used any of it.",
        "Returning the pan but keeping the pan lid, unused.",
    ],
)
async def test_d4_genuine_kit_ambiguity_asks(desk, text):
    cook_kit(desk)
    say(desk, text, item_description=None, unused=True)
    await desk.send(days=12)
    assert not money(desk)
    assert statuses(desk) == ["waiting_on_customer"]
    assert "Which item" in replies(desk)[0]


async def test_d4_whole_kit_with_lost_part_takes_r7(desk):
    cook_kit(desk)
    say(
        desk,
        "Returning the cook kit, never used, but I lost the pan.",
        item_description="cook kit",
        unused=True,
        missing_parts=False,  # the model missed it; the text names it
    )
    await desk.send(days=12)
    # $120 x 0.85 = $102, less $8.
    assert money(desk) == [("payments_refund", "L", 9400)]
    assert "R7" in replies(desk)[0]


async def test_d4_whole_kit_named_alone_is_the_kit(desk):
    cook_kit(desk)
    say(desk, "Returning the cook kit, never used.", item_description="cook kit", unused=True)
    await desk.send(days=12)
    assert money(desk) == [("payments_refund", "L", 11200)]


async def test_d4_part_of_partly_refunded_kit_goes_to_a_person(desk):
    cook_kit(desk)
    desk.item.update(refunded=4343, remaining=12000 - 4343)
    say(desk, "Returning the unused pot from my cook kit.", item_description=None, unused=True)
    await desk.send(days=12)
    assert not money(desk) and statuses(desk) == ["with_person"]


async def test_d4_part_on_multi_line_order_with_same_word_asks(desk):
    cook_kit(desk)
    desk.order["lines"].append({**line(3000), "line_id": "L2", "name": "Pan", "sku": "PAN-1"})
    say(desk, "Returning the unused pan.", item_description="pan", unused=True)
    await desk.send(days=12)
    assert not money(desk) and statuses(desk) == ["waiting_on_customer"]


# ------------------------------------------------- TK-121 counterfactuals
#
# Run 4 recorded for TK-121: unused stated, original stated, defective and
# normal_use unknown, decided (stale) under 1.0.0, branch ask.defective. The
# ticket text was not stored. These tests ask whether the correct (2.0.0)
# policy would have made the unknown defect flag irrelevant, without
# assuming what the text said.

TK121_KNOWN = {
    "unused": True,
    "original_condition": True,
    "defective": None,
    "normal_use": None,
    "wrong_item": False,
    "damaged_on_arrival": False,
    "missing_parts": False,
}


def counterfactual(delivered, days, paid="100.00", ship="0.00"):
    from datetime import timedelta

    def build(values):
        return ReturnRequest(
            delivery_date=delivered,
            opened_date=delivered + timedelta(days=days),
            item_paid=Decimal(paid),
            shipping_paid=Decimal(ship),
            identified=True,
            unused=values["unused"],
            original_condition=values["original_condition"],
            defective=values["defective"] and values["normal_use"],
            wrong_item=values["wrong_item"],
            damaged_on_arrival=values["damaged_on_arrival"],
            missing_parts=values["missing_parts"],
            replacement_available=True,
            requested_action="refund",
        )

    return build


@pytest.mark.parametrize("delivered", [date(2026, 12, 1), date(2026, 11, 1)])
@pytest.mark.parametrize("days", [0, 13, 35, 50, 70, 300])
@pytest.mark.parametrize("paid,ship", [("100.00", "0.00"), ("180.00", "6.95")])
async def test_tk121_defect_flag_still_matters_under_holiday_policy(
    delivered, days, paid, ship
):
    from verified_delivery_harness.traffic import resolve_unknowns

    build = counterfactual(delivered, days, paid, ship)
    for policy in (BASE_POLICY, HOLIDAY_POLICY):
        _, mattered = resolve_unknowns(dict(TK121_KNOWN), build, policy)
        assert "defective" in mattered, (policy.version, delivered, days)


async def test_tk121_defect_flag_irrelevant_only_after_coverage_ends():
    from verified_delivery_harness.traffic import resolve_unknowns

    build = counterfactual(date(2026, 12, 1), 400)
    for policy in (BASE_POLICY, HOLIDAY_POLICY):
        assert resolve_unknowns(dict(TK121_KNOWN), build, policy)[1] == []


async def test_tk121_policy_version_changes_the_outcome_once_defect_is_known():
    """With the defect answered "no", the version decides the result: a
    holiday delivery on day 35 is a $92 refund under 2.0.0 and a credit or
    exchange offer under 1.0.0. So the stale version (D5) mattered for
    TK-121's eventual outcome, but not for whether to ask."""
    build = counterfactual(date(2026, 11, 20), 35)
    known = {**TK121_KNOWN, "defective": False, "normal_use": True}
    base = evaluate_return(build(known), BASE_POLICY)
    holiday = evaluate_return(build(known), HOLIDAY_POLICY)
    assert base.action == "offer_credit_or_exchange"
    assert (holiday.action, holiday.amount) == ("refund", Decimal("92.00"))
