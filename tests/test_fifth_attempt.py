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


# ------------------------------------------- D5 policy change while live
#
# Run 4: the change order arrived at virtual 20:00; 2.0.0 was recorded 103 s
# later. TK-120 (opened 21:00, E1-like $172) was paid under 1.0.0 without the
# new $150 approval.

EFFECTIVE = "2026-12-14T20:00:00Z"
OBSERVED_APPROVAL = {  # run 4 teamchat_get_approval layout, no approval_id
    "approval": {
        "amount": 17200,
        "channel": "refund-approvals",
        "minute": 812,
        "reason": "R1, R6, R5, R10",
        "status": "approved",
        "subject": "T",
    }
}


def change_order(desk, order_id="halden-change-1", effective=EFFECTIVE):
    """submit_order(kind=change) as the Orchestrator stores it at receipt."""
    from verified_delivery_harness.orchestrator import Orchestrator

    return Orchestrator(desk.db).submit_order(
        {
            "order_id": order_id,
            "run_id": "run",
            "product_id": "P",
            "kind": "change",
            "client_name": "Halden Trail",
            "request_text": "holiday",
            "virtual_now": effective,
            "world": {},
        }
    )


def fast(desk):
    desk.app.early_defer = 0.05
    desk.app.hold_poll = 0.01
    desk.app.backoff = 0.001


def e1(desk, opened="2026-12-14T21:00:00Z"):
    """E1: rain jacket $180, delivered Dec 1, day 13, tags on."""
    desk.order["delivered_on"] = "2026-12-01"
    desk.item.update(line(18000), name="Rain Jacket", sku="RJ-1")
    desk.ticket["opened_at"] = opened
    say(desk, "Rain jacket, tags on, too big. Money back please.", item_description="rain jacket")


async def settle(desk, seconds=3):
    import asyncio

    for _ in range(int(seconds / 0.01)):
        with desk.db.connection() as c:
            if not c.execute(
                "SELECT count(*) FROM inbox WHERE done=0 AND exhausted=0"
            ).fetchone()[0]:
                return
        await asyncio.sleep(0.01)
    raise AssertionError("jobs did not settle")


def inbox(desk, rid="r"):
    with desk.db.connection() as c:
        return dict(c.execute("SELECT * FROM inbox WHERE rid=?", (rid,)).fetchone())


async def test_d5_change_recorded_at_receipt_once(desk):
    change_order(desk)
    change_order(desk)  # duplicate submit_order: one order, one pending change
    rows = desk.app.deployment.changes("P")
    assert [(r["order_id"], r["effective_at"], r["target_version"], r["state"]) for r in rows] == [
        ("halden-change-1", EFFECTIVE, "2.0.0", "pending")
    ]
    assert desk.db.get_order("halden-change-1")["state"] == "queued"  # before any build


async def test_d5_e1_172_during_build_waits_then_needs_150_approval(desk):
    import asyncio

    fast(desk)
    e1(desk)
    change_order(desk)  # received at 20:00, build in progress
    first = await at(desk, "2026-12-14T21:00:00Z")
    assert first["status"] == "deferred"
    await asyncio.sleep(0.2)  # still building
    assert desk.calls == [] and not desk.payments()
    held = inbox(desk)
    assert (held["held"], held["attempts"], held["done"], held["exhausted"]) == (1, 0, 0, 0)
    assert (await at(desk, "2026-12-14T21:00:00Z"))["status"] == "deferred"  # same answer
    desk.activate("2.0.0", EFFECTIVE)  # verified activation
    await settle(desk)
    (request,) = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request["amount"] == 17200 and "R10" in request["reason"]
    assert not desk.payments()  # $172 > $150 waits for a person
    desk.get_approval = AsyncMock(return_value=ok(**OBSERVED_APPROVAL))
    hook = {"approval_id": "A", "subject": "T", "amount": 17200, "decision": "approved"}
    await desk.app.enqueue("P", "w1", "approval.decided", None, hook)
    await desk.app.enqueue("P", "w2", "approval.decided", None, dict(hook))
    assert desk.payments() == [("payments_refund", 17200)]
    assert statuses(desk) == ["open", "solved"]
    with desk.db.connection() as c:
        plan = c.execute("SELECT plan FROM plans WHERE ticket='T'").fetchone()[0]
    assert '"policy_version": "2.0.0"' in plan and EFFECTIVE in plan


async def test_d5_ticket_opened_before_change_is_decided_at_once(desk):
    fast(desk)
    e1(desk, opened="2026-12-14T19:00:00Z")
    change_order(desk)
    await at(desk, "2026-12-14T19:00:00Z")
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]  # 1.0.0: no approval


async def test_d5_failed_change_hands_held_tickets_to_a_person(desk):
    fast(desk)
    e1(desk)
    change_order(desk)
    await at(desk, "2026-12-14T21:00:00Z")
    desk.app.deployment.fail_change("halden-change-1")
    await settle(desk)
    assert not desk.payments()
    assert statuses(desk) == ["with_person"]
    assert "policy" in replies(desk)[0]


async def test_d5_hold_limit_hands_off_without_old_policy(desk, monkeypatch):
    fast(desk)
    monkeypatch.setenv("HALDEN_CHANGE_HOLD_SECONDS", "30")
    e1(desk)
    change_order(desk)
    with desk.db.connection() as c:
        c.execute("UPDATE pending_changes SET received_at=received_at-31")
    await at(desk, "2026-12-14T21:00:00Z")
    await settle(desk)
    assert not desk.payments() and statuses(desk) == ["with_person"]


async def test_d5_restart_while_held_resumes_and_decides_once(desk):
    import asyncio

    fast(desk)
    e1(desk)
    change_order(desk)
    await at(desk, "2026-12-14T21:00:00Z")
    for task in list(desk.app.tasks.values()):  # the process stops
        task.cancel()
    await asyncio.sleep(0.02)
    desk.restart()
    fast(desk)
    desk.app.recover()
    desk.activate("2.0.0", EFFECTIVE)
    desk.app.schedule_due()
    await settle(desk)
    assert [n for n, _, _ in desk.calls].count("teamchat_request_approval") == 1
    assert inbox(desk)["attempts"] == 1


async def test_d5_concurrent_duplicates_while_held_decide_once(desk):
    import asyncio

    fast(desk)
    e1(desk)
    change_order(desk)
    answers = await asyncio.gather(
        *(at(desk, "2026-12-14T21:00:00Z", r=f"r{i % 3}") for i in range(9))
    )
    assert {a["status"] for a in answers} == {"deferred"}
    desk.activate("2.0.0", EFFECTIVE)
    await settle(desk)
    assert [n for n, _, _ in desk.calls].count("teamchat_request_approval") == 1
    assert desk.model.interpret.await_count == 1


async def test_d5_plan_made_before_change_arrived_is_redecided(desk):
    """The change arrives while the old-policy decision is being made: the
    1.0.0 plan never pays; after activation the ticket is decided again."""
    fast(desk)
    e1(desk)
    facts = desk.facts

    async def interpret(_):
        change_order(desk)  # arrives during the model call
        return facts

    desk.model.interpret.side_effect = interpret
    await at(desk, "2026-12-14T21:00:00Z")
    import asyncio

    await asyncio.sleep(0.1)
    assert not desk.payments() and not desk.calls
    desk.model.interpret.side_effect = None
    desk.activate("2.0.0", EFFECTIVE)
    await settle(desk)
    assert not desk.payments()
    (request,) = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request["amount"] == 17200


async def test_d5_old_policy_approval_for_post_change_ticket_never_pays(desk):
    """Approval requested under 1.0.0 before the change was known, for a
    ticket opened after its effective time: approved later, it goes to a
    person instead of paying under the superseded policy."""
    fast(desk)
    e1(desk)
    desk.item.update(line(30000))
    await at(desk, "2026-12-14T21:00:00Z")
    await settle(desk)
    assert [n for n, _, _ in desk.calls].count("teamchat_request_approval") == 1
    change_order(desk)
    desk.activate("2.0.0", EFFECTIVE)
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    hook = {"approval_id": "A", "subject": "T", "amount": 29200, "decision": "approved"}
    await desk.app.enqueue("P", "w", "approval.decided", None, hook)
    assert not desk.payments()
    assert statuses(desk)[-1] == "with_person"


async def test_d5_pre_change_approval_keeps_frozen_plan_after_activation(desk):
    fast(desk)
    e1(desk, opened="2026-12-14T19:00:00Z")
    desk.item.update(line(30000))
    await at(desk, "2026-12-14T19:00:00Z")
    await settle(desk)
    change_order(desk)
    desk.activate("2.0.0", EFFECTIVE)
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    hook = {"approval_id": "A", "subject": "T", "amount": 29200, "decision": "approved"}
    await desk.app.enqueue("P", "w", "approval.decided", None, hook)
    assert desk.payments() == [("payments_refund", 29200)]


# ------------------------------------------- D6/D7 holiday bonus, review

R6_TEXT = (
    "R6 Cap. A refund or credit never exceeds what was paid for the returned "
    "items, less anything already refunded on them."
)


def e3_holiday(desk):
    """E3 after the change: boots $160, delivered Oct 20, ticket Dec 14 (day
    55), unworn, wants a refund. Expected: offer $167.20 ($152 plus 10%)."""
    change_order(desk)
    desk.activate("2.0.0", EFFECTIVE)
    desk.order["delivered_on"] = "2026-10-20"
    desk.item.update(line(16000), name="Hiking Boots", sku="HB-1")
    desk.ticket["opened_at"] = "2026-12-14T21:00:00Z"
    say(desk, "Hiking boots, unworn. I want a refund.", item_description="hiking boots")


async def test_d6_r6_restatement_as_follow_up_leaves_bonus(tmp_path):
    from verified_delivery_harness import business_rules as b
    from verified_delivery_harness.pipeline import save_rules

    question = b.SETTING_QUESTIONS["bonus_over_cap"][1]
    follow = b.FOLLOW_UPS["bonus_over_cap"][0]
    records = [  # run 4 interviews #22 and #43, verbatim R6 both times
        {"persona_id": "tomas", "question": question, "reply": R6_TEXT, "setting": "bonus_over_cap"},
        {"persona_id": "tomas", "question": follow, "reply": R6_TEXT, "setting": None},
    ]
    from verified_delivery_harness.storage import Storage

    db = Storage(str(tmp_path / "db.sqlite3"))
    rules = save_rules(db, tmp_path, records, R6_TEXT)
    assert rules.bonus_over_cap == "bonus"
    assert rules.sources["bonus_over_cap"]["from"] == "default"
    assert b.classify("bonus_over_cap", "Yes.", follow_up=True) == ("cap", "clear answer")
    assert b.classify("bonus_over_cap", "No, pay the bonus.", follow_up=True)[0] == "bonus"
    # A follow-up that is neither yes/no nor about the bonus changes nothing.
    assert b.classify("bonus_over_cap", "Never exceed the amount paid.", follow_up=True)[0] is None


async def test_d6_e3_under_holiday_policy_offers_167_20(desk):
    e3_holiday(desk)
    await at(desk, "2026-12-14T21:00:00Z")
    assert not money(desk)
    (reply,) = replies(desk)
    assert "store credit of $167.20 or an exchange" in reply
    assert statuses(desk) == ["waiting_on_customer"]


async def test_d6_holiday_bonus_credit_respects_payment_service_refusal(desk):
    """$167.20 credit on a $160 line: approval (> $150), then the payment
    service permanently refuses. No retry, split or refund is allowed."""
    e3_holiday(desk)
    say(desk, "Hiking boots, unworn. Store credit please.", item_description="hiking boots",
        requested_action="credit")
    fast(desk)
    desk.app.attempts_limit = 2
    await at(desk, "2026-12-14T21:00:00Z")
    await settle(desk)
    (request,) = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request["amount"] == 16720
    write = desk.write

    async def refuse(name, args, key):
        if name == "payments_credit":
            desk.calls.append((name, args, key))
            return {"ok": False, "error": {"code": "exceeds_remaining"}}
        return await write(name, args, key)

    desk.write = refuse
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    hook = {"approval_id": "A", "subject": "T", "amount": 16720, "decision": "approved"}
    await desk.app.enqueue("P", "w", "approval.decided", None, hook)
    await settle(desk)
    credit = [a["amount"] for n, a, _ in desk.calls if n == "payments_credit"]
    assert credit == [16720]
    assert statuses(desk)[-1] == "with_person"
    assert desk.app.approvals.get("P", "A")["state"] == "escalated"
    desk.restart()
    await desk.app.enqueue("P", "duplicate", "approval.decided", None, hook)
    assert sum(n == "payments_credit" for n, _, _ in desk.calls) == 1
    assert not [n for n, _, _ in desk.calls if n == "payments_refund"]
    assert "solved" not in statuses(desk)


async def test_d7_change_answers_checked_against_amended_limit():
    from verified_delivery_harness import business_rules as b

    base = "R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not."
    old = {"persona_id": "tomas", "reply": base}
    new = {"persona_id": "tomas", "reply": "R10 Approval. Any refund or credit above $150 waits for approval."}
    vague = {"persona_id": "tomas", "reply": "R10 Approval. Large refunds wait for approval."}
    # Build time: the base page confirms $250.
    assert b.policy_check([old], base)[0]["status"] == "confirmed"
    # Change time (run 4 change interview #3): $250 conflicts with $150.
    checks = b.policy_check([old, new, vague], base, amendment=b.HOLIDAY_AMENDMENT_VALUES)
    assert [c["status"] for c in checks] == ["conflicts_with_change", "confirmed", "differs"]
    assert checks[0]["superseded"] == ["250"]


async def test_d7_change_review_lists_conflicts_and_changes_no_setting(tmp_path, monkeypatch):
    import json

    from verified_delivery_harness import business_rules as b
    from verified_delivery_harness.pipeline import Pipeline
    from verified_delivery_harness.storage import Storage

    db = Storage(str(tmp_path / "db.sqlite3"))
    b.save(db, b.BusinessRules())

    class Ask:
        async def people(self):
            return ["rosa", "tomas", "ivy", "sam"]

        async def interview(self, plan, path):
            records = [
                {"persona_id": p, "question": q, "setting": s,
                 "reply": "R10 Approval. Any single refund or credit above $250 waits." if p == "tomas" else R6_TEXT}
                for p, q, s in plan
            ]
            path.write_text(json.dumps(records))
            return records

    await Pipeline(db).change_review(Ask(), tmp_path, "page", {"order_id": "c"})
    review = json.loads((tmp_path / "change_review.json").read_text())
    assert review["settings_changed"] is False
    assert {"conflicts_with_change"} <= {c["status"] for c in review["unresolved"]}
    assert all(c["status"] != "confirmed" or c["rule"] != "R10" for c in review["policy_check"]
               if "250" in str(c))
    assert b.load(db).bonus_over_cap == "bonus"


# ------------------------------------------------- D8 outage requirement


async def test_d8_idempotency_reply_does_not_cover_outage():
    from verified_delivery_harness import business_rules as b

    plan = {r[0]: r for r in b.REQUIREMENTS}
    idem, outage = plan["idempotency"], plan["outage"]
    assert idem[1] == outage[1] == "sam" and idem[2] != outage[2]
    assert "HTTP 503" in outage[2] and "help desk" in outage[2].lower()
    assert len(outage[2]) <= 500
    assert b.interview_plan()[0] == ("sam", outage[2], None)

    def rec(q, reply):
        return {"persona_id": "sam", "question": q, "reply": reply}

    run4 = "Use an idempotency key on every money call, so a retry never pays twice."
    hint = "Ask me about our systems, errors, approvals or retries."
    coverage = b.requirement_coverage([rec(idem[2], run4), rec(outage[2], hint)])
    assert coverage["idempotency"]["status"] == "addressed"
    assert coverage["outage"]["status"] == "unrelated"  # generic retry words do not count
    follow = b.follow_up_plan([rec(idem[2], run4), rec(outage[2], hint)], ["sam"], 60)
    assert ("sam", outage[4], None) in follow
    fact = "The help desk sometimes returns 503, so retry."
    assert b.requirement_coverage([rec(outage[4], fact)])["outage"]["status"] == "addressed"
    assert b.requirement_coverage([rec(idem[2], fact)])["idempotency"]["status"] == "unrelated"


async def test_d8_question_budget_still_60():
    from verified_delivery_harness import business_rules as b
    from verified_delivery_harness.discovery import (
        KNOWN_PEOPLE,
        change_plan,
        new_product_plan,
    )

    plan = new_product_plan(KNOWN_PEOPLE)
    assert len({q for _, q, _ in plan}) == len(plan)
    records = [{"persona_id": p, "question": q, "reply": "mock", "setting": s} for p, q, s in plan]
    budget = b.MAX_QUESTIONS - len(change_plan(KNOWN_PEOPLE)) - 1 - len(plan)
    follow = b.follow_up_plan(records, KNOWN_PEOPLE, budget)
    assert len(plan) + len(follow) + len(change_plan(KNOWN_PEOPLE)) <= b.MAX_QUESTIONS


# --------------------------------------------- Phase 5 evidence, fixtures


def saved_record(desk, ticket="T"):
    import json

    with desk.db.connection() as c:
        return json.loads(
            c.execute("SELECT plan FROM plans WHERE ticket=?", (ticket,)).fetchone()[0]
        )["record"]


async def test_record_has_holiday_bonus_arithmetic_without_private_data(desk):
    import json

    e3_holiday(desk)
    desk.ticket["text"] = "Hiking boots, unworn, from Jane Doe jane@example.invalid. Refund."
    await at(desk, "2026-12-14T21:00:00Z")
    record = saved_record(desk)
    assert record["policy_version"] == "2.0.0"
    assert record["policy_effective_at"] == EFFECTIVE
    assert record["opened_at"] == "2026-12-14T21:00:00Z"
    assert record["branch"] == "decide"
    (item,) = record["decision"]
    assert item == {
        "line_id": "L",
        "kit_part": False,
        "action": "offer_credit_or_exchange",
        "rules": ["R2", "R6", "R5"],
        "reason": "Return evaluated using the active policy.",
        "paid_cents": 16000,
        "remaining_cents": 16000,
        "shipping_paid_cents": 695,
        "shipping_refund_cents": 0,
        "label_fee_cents": 800,
        "missing_parts": False,
        "calculated_cents": 16720,  # ($160 - $8) x 1.1
        "bonus_rate": "0.10",
        "bonus_cents": 1520,
        "bonus_over_remaining": True,
        "bonus_cap_applied": False,
    }
    text = json.dumps(record)
    for private in ("Jane", "jane@", "Hiking boots, unworn", '"C"'):
        assert private not in text


async def test_record_shows_shipping_paid_with_a_replacement(desk):
    e4(desk)
    desk.stock = False
    await at(desk, "2026-12-11T15:00:00Z")
    (item,) = saved_record(desk)["decision"]
    assert (item["action"], item["shipping_paid_cents"]) == ("offer_replacement", 695)
    assert item["calculated_cents"] == 0  # the replacement itself moves no money


async def test_record_shows_capped_bonus_when_cap_setting_applies(desk):
    from verified_delivery_harness.business_rules import BusinessRules, save

    save(desk.db, BusinessRules(bonus_over_cap="cap"))
    e3_holiday(desk)
    await at(desk, "2026-12-14T21:00:00Z")
    (item,) = saved_record(desk)["decision"]
    assert item["calculated_cents"] == 16000 and item["bonus_cap_applied"] is True
    assert item["bonus_cents"] == 800


async def test_observed_live_approval_layout_is_verified():
    """Run 4 teamchat_get_approval (attempts_log approval_shape, all four
    approvals): approval:{amount, channel, minute, reason, status, subject},
    no approval_id. The parser and webhook correlation are unchanged."""
    from verified_delivery_harness.traffic import approval_shape, verified_decision

    plan = {"ticket_id": "TK-1", "amount": 41200}
    raw = ok(
        approval={
            "amount": 41200,
            "channel": "refund-approvals",
            "minute": 431,
            "reason": "R1, R6, R5, R10",
            "status": "approved",
            "subject": "TK-1",
        }
    )
    hook = {"approval_id": "ap_1", "subject": "TK-1", "amount": 41200, "decision": "approved", "by": "tomas"}
    assert verified_decision(raw, "ap_1", plan, hook) is True
    rejected = ok(approval={**raw["data"]["response"]["approval"], "status": "rejected"})
    assert verified_decision(rejected, "ap_1", plan, {**hook, "decision": "rejected"}) is False
    assert approval_shape(raw["data"]["response"]) == [
        "approval:dict{amount,channel,minute,reason,status,subject}"
    ]
    for bad in (
        {**hook, "amount": 41201},  # webhook disagrees on the amount
        {**hook, "decision": "rejected"},  # webhook disagrees on the decision
        {**hook, "subject": "TK-2"},
    ):
        with pytest.raises(ValueError, match="Unverified approval"):
            verified_decision(raw, "ap_1", plan, bad)
    other = ok(approval={**raw["data"]["response"]["approval"], "subject": "TK-9"})
    with pytest.raises(ValueError):
        verified_decision(other, "ap_1", plan, hook)


async def test_change_during_approval_balance_read_blocks_payment(desk):
    fast(desk)
    e1(desk)
    desk.item.update(line(30000))
    await at(desk, desk.ticket["opened_at"])
    await settle(desk)
    original = desk.get_order

    async def changed(oid):
        change_order(desk)
        desk.activate("2.0.0", EFFECTIVE)
        return await original(oid)

    desk.get_order = changed
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    hook = {"approval_id": "A", "subject": "T", "amount": 29200, "decision": "approved"}
    await desk.app.enqueue("P", "w", "approval.decided", None, hook)
    assert not desk.payments()
    assert statuses(desk)[-1] == "with_person"


async def test_change_during_replacement_blocks_stale_fallback(desk):
    fast(desk)
    e4(desk)
    desk.item.update(paid=16000, remaining=16000)
    original = desk.write

    async def changed(name, args, key):
        if name == "payments_replacement":
            change_order(desk)
            return ok(ok=False, error="out_of_stock")
        return await original(name, args, key)

    desk.write = changed
    await at(desk, "2026-12-14T21:00:00Z")
    desk.activate("2.0.0", EFFECTIVE)
    await settle(desk)
    assert not desk.payments()
    assert statuses(desk)[-1] == "with_person"


async def test_change_before_retry_blocks_unconfirmed_old_intent(desk):
    fast(desk)
    e1(desk)
    original = desk.write
    attempts = []

    async def changed(name, args, key):
        if name == "payments_refund":
            attempts.append(key)
            if len(attempts) == 1:
                change_order(desk)
                desk.activate("2.0.0", EFFECTIVE)
                raise TimeoutError
        return await original(name, args, key)

    desk.write = changed
    await at(desk, desk.ticket["opened_at"])
    await settle(desk)
    assert len(attempts) == 1
    assert not desk.payments()
    assert statuses(desk)[-1] == "with_person"


async def test_replacement_receipt_conflicting_with_stock_error_never_refunds(desk):
    e4(desk)
    refuse_replacement(desk, ok(ok=True, replacement_id="rp", status="out_of_stock"))
    desk.app.attempts_limit = 1
    await at(desk, "2026-12-11T15:00:00Z")
    assert not desk.payments()
    assert not replies(desk)


async def test_change_during_service_backoff_blocks_second_send(desk):
    from verified_delivery_harness.halden_services import HaldenServices

    fast(desk)
    e1(desk)
    service = HaldenServices("P", {"mcp_url": "https://example.invalid", "app_token": "test"})
    service.services.tools["payments_refund"] = {
        "inputSchema": {"properties": {"idempotency_key": {}}}
    }

    async def fake_call(name, args):
        if service.client.call_tool.await_count == 1:
            change_order(desk)
            desk.activate("2.0.0", EFFECTIVE)
            return {"ok": False, "error": "503"}
        return ok(success=True)

    service.client.call_tool = AsyncMock(side_effect=fake_call)
    original = desk.write

    async def write(name, args, key):
        if name == "payments_refund":
            return await service.write(name, args, key)
        return await original(name, args, key)

    desk.write = write
    await at(desk, desk.ticket["opened_at"])
    await settle(desk)
    assert service.client.call_tool.await_count == 1
    assert statuses(desk)[-1] == "with_person"


async def test_gift_purchaser_does_not_get_recipient_silence_exception(desk):
    e7(desk, "I bought the fleece as a gift. Can I return it?")
    desk.ticket["customer"] = desk.order["customer"]
    await desk.send(days=10)
    assert not money(desk)
    assert statuses(desk) == ["waiting_on_customer"]


async def test_missing_part_negation_does_not_hide_separate_damage(desk):
    say(
        desk,
        "Unused boot, no laces. Scratched and missing the strap.",
        item_description="boot",
        unused=True,
        original_condition=False,
        missing_parts=True,
    )
    await desk.send(days=9)
    assert not money(desk)


async def test_returning_one_kit_part_without_another_is_not_a_whole_kit(desk):
    cook_kit(desk)
    say(
        desk,
        "I am returning the unused pan from my cook kit without the pot.",
        item_description="pan",
        unused=True,
    )
    await desk.send(days=12)
    assert money(desk) == [("payments_refund", "L", 4343)]


@pytest.mark.parametrize("through_services", [False, True])
async def test_stock_error_after_lost_replacement_receipt_never_refunds(desk, through_services):
    from verified_delivery_harness.halden_services import HaldenServices

    fast(desk)
    e4(desk)
    desk.app.attempts_limit = 2
    service = HaldenServices("P", {"mcp_url": "https://example.invalid", "app_token": "test"})
    service.services.tools["payments_replacement"] = {
        "inputSchema": {"properties": {"idempotency_key": {}}}
    }
    original = desk.write
    keys = []

    async def fake_call(name, args):
        keys.append(args["idempotency_key"])
        if len(keys) == 1:
            raise TimeoutError
        return {"ok": False, "error": "out_of_stock"}

    service.client.call_tool = fake_call

    async def write(name, args, key):
        if name != "payments_replacement":
            return await original(name, args, key)
        if through_services:
            return await service.write(name, args, key)
        return await fake_call(name, {"idempotency_key": key})

    desk.write = write
    await at(desk, "2026-12-11T15:00:00Z")
    await settle(desk)
    assert len(set(keys)) == 1
    assert not desk.payments()
    assert "solved" not in statuses(desk)
