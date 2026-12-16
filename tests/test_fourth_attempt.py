"""Regression tests built from third-attempt failures. Complete workflows.

Each test drives Traffic end to end against a mock World (Desk) and asserts
the customer-facing result: payments with exact cents, label, reply, ticket
status. Shapes marked "live" were observed in run 3 (harness.sqlite3):

- teamchat_request_approval -> {"ok": true, "approval_id": "ap_1", "status": "pending"}
- approval.decided webhook  -> {approval_id, subject, amount, decision, by}
- teamchat_get_approval     -> no "approval_id" key (KeyError at decide()).
  The real keys were not recorded, so several documented-compatible shapes
  are tested, and missing or conflicting facts must never pay.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_traffic import Desk, line, ok

from verified_delivery_harness.business_rules import BusinessRules, save
from verified_delivery_harness.interpreter import TicketIntent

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


def outcome(desk):
    names = [n for n, _, _ in desk.calls]
    statuses = [a["status"] for n, a, _ in desk.calls if n == "helpdesk_set_status"]
    replies = [a["text"] for n, a, _ in desk.calls if n == "helpdesk_reply"]
    labels = [a["free"] for n, a, _ in desk.calls if n == "payments_label"]
    return names, statuses, replies, labels


def holiday(desk):
    desk.activate("2.0.0", "2026-11-21")


# ---------------------------------------------------------------- approvals

LIVE_WEBHOOK = {
    "by": "tomas",
    "amount": 25200,
    "subject": "T",
    "decision": "approved",
    "approval_id": "A",
}


async def request_tk139(desk):
    """TK-139: $260 unused, day 10, under 2.0.0 -> $252 refund needs approval."""
    holiday(desk)
    desk.item.update(line(26000))
    say(desk, "Never worn, tags still on. Please refund.", item_description=None)
    delivery = await desk.send(days=10)
    assert delivery["status"] == "deferred"
    assert not desk.payments()
    request = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request == [
        {
            "subject": "T",
            "amount": 25200,
            "reason": "R1, R6, R5, R10",
            "channel": "refund-approvals",
        }
    ]
    assert outcome(desk)[1] == ["open"]


@pytest.mark.parametrize(
    "shape",
    [
        {"approval": {"id": "A", "subject": "T", "amount": 25200, "status": "approved"}},
        {"id": "A", "subject": "T", "amount": 25200, "decision": "approved"},
        {"approval_id": "A", "subject": "T", "amount": 25200, "status": "approved"},
        {"status": "approved"},  # documented minimum; subject/amount from webhook
        {"approval": {"status": "approved", "amount": 25200}},
    ],
)
async def test_tk139_approval_completes_exactly_once(desk, shape):
    await request_tk139(desk)
    desk.get_approval = AsyncMock(return_value=ok(**shape))
    first = dict(LIVE_WEBHOOK)
    await asyncio.gather(
        desk.app.enqueue("P", "w1", "approval.decided", None, first),
        desk.app.enqueue("P", "w2", "approval.decided", None, dict(first)),
    )
    await desk.app.enqueue("P", "w1", "approval.decided", None, first)
    await desk.app.enqueue("P", "w3", "approval.decided", None, dict(first))
    assert desk.payments() == [("payments_refund", 25200)]
    _names, statuses, replies, labels = outcome(desk)
    assert labels == [False]
    assert statuses == ["open", "solved"]
    assert "refund of $252.00" in replies[-1] and "R10" in replies[-1]
    assert desk.app.approvals.get("P", "A")["state"] == "completed"
    assert desk.get_approval.await_count == 1


@pytest.mark.parametrize(
    "shape,webhook",
    [
        ({"id": "A", "subject": "T", "amount": 25200}, LIVE_WEBHOOK),  # no status
        ({"status": "approved", "decision": "rejected"}, LIVE_WEBHOOK),
        ({"status": "pending"}, LIVE_WEBHOOK),
        ({"status": "approved"}, {**LIVE_WEBHOOK, "decision": "rejected"}),
        ({"status": "approved", "amount": 25201}, LIVE_WEBHOOK),
        ({"status": "approved"}, {**LIVE_WEBHOOK, "amount": 99999}),
        ({"status": "approved", "subject": "OTHER"}, LIVE_WEBHOOK),
        ({"id": "B", "status": "approved"}, LIVE_WEBHOOK),
        ({"status": "approved"}, {"approval_id": "A"}),  # amount never confirmed
        ({"status": "approved", "amount": "25200", "subject": "T"}, {"approval_id": "A"}),
    ],
)
async def test_unverifiable_approval_never_pays(desk, shape, webhook):
    await request_tk139(desk)
    desk.get_approval = AsyncMock(return_value=ok(**shape))
    with pytest.raises(ValueError, match="Unverified approval"):
        await desk.app.process("P", {}, "approval.decided", None, dict(webhook))
    assert not desk.payments()
    assert desk.app.approvals.get("P", "A")["state"] == "pending"


async def test_approval_recovers_after_failed_attempts(desk):
    """Run 3: 5 failed attempts. A later redelivery must still pay once."""
    await request_tk139(desk)
    desk.get_approval = AsyncMock(return_value=ok(subject="T"))
    for _ in range(3):
        with pytest.raises(ValueError):
            await desk.app.process("P", {}, "approval.decided", None, LIVE_WEBHOOK)
    desk.restart()
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    await desk.app.process("P", {}, "approval.decided", None, LIVE_WEBHOOK)
    await desk.app.process("P", {}, "approval.decided", None, LIVE_WEBHOOK)
    assert desk.payments() == [("payments_refund", 25200)]
    assert outcome(desk)[1] == ["open", "solved"]


async def test_rejected_approval_hands_off_without_payment(desk):
    await request_tk139(desk)
    desk.get_approval = AsyncMock(return_value=ok(status="rejected"))
    hook = {**LIVE_WEBHOOK, "decision": "rejected"}
    await desk.app.process("P", {}, "approval.decided", None, hook)
    await desk.app.process("P", {}, "approval.decided", None, hook)
    assert not desk.payments()
    _names, statuses, replies, _ = outcome(desk)
    assert statuses == ["open", "with_person"]
    assert "R10" in replies[-1]
    assert desk.app.approvals.get("P", "A")["state"] == "denied"


async def test_dispute_opened_before_approval_hands_off(desk):
    await request_tk139(desk)
    desk.order["dispute_open"] = True
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    await desk.app.process("P", {}, "approval.decided", None, LIVE_WEBHOOK)
    assert not desk.payments()
    assert outcome(desk)[1] == ["open", "with_person"]


async def test_gift_recipient_credit_above_limit_goes_through_approval(desk):
    holiday(desk)
    desk.order["gift"] = True
    desk.ticket["customer"] = "R"
    desk.customer_returns = AsyncMock(return_value=ok(count=0))
    desk.item.update(line(26000))
    say(desk, "This was a gift. Unused, tags on. Can I return it?", gift=True)
    await desk.send(days=10)
    assert not desk.payments()
    desk.get_approval = AsyncMock(return_value=ok(status="approved"))
    await desk.app.process("P", {}, "approval.decided", None, LIVE_WEBHOOK)
    credits = [a for n, a, _ in desk.calls if n == "payments_credit"]
    assert credits == [
        {
            "order_id": "O",
            "line_id": "L",
            "amount": 25200,
            "reason": "R1, R6, R5, R8, R10",
            "customer": "R",
        }
    ]
    desk.customer_returns.assert_awaited_with("R", 90)


async def test_exactly_limit_is_not_approval_after_change(desk):
    holiday(desk)
    desk.item.update(line(15800))
    say(desk, "Unused, still in the original box.")
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 15000)]
    assert not [n for n, _, _ in desk.calls if n == "teamchat_request_approval"]


# --------------------------------------------------- outcome correctness


async def test_b1_condition_stated_in_customer_words(desk):
    """Run 3: 15 of 27 tickets asked about condition the customer had stated."""
    say(desk, "Wrong size, never worn, tags still on. Refund please.")
    await desk.send(days=12)
    assert desk.payments() == [("payments_refund", 17200)]
    _, statuses, replies, labels = outcome(desk)
    assert statuses == ["solved"] and labels == [False]
    assert "R1" in replies[0] and replies[0].endswith("Halden Trail Support")


async def test_b2_silent_condition_asks_only_because_it_matters(desk):
    say(desk, "Doesn't fit, I want my money back.")
    await desk.send(days=12)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["waiting_on_customer"]
    assert "unused" in replies[0]


async def test_b2_business_accepts_unstated_condition(desk):
    save(desk.db, BusinessRules(unstated_condition="accept"))
    say(desk, "Doesn't fit, I want my money back.")
    await desk.send(days=12)
    assert desk.payments() == [("payments_refund", 17200)]


async def test_b3_used_item_declined_without_question(desk):
    say(desk, "I wore it on two hikes and it's not for me.", unused=False)
    await desk.send(days=12)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"] and "R1" in replies[0]


async def test_model_claim_without_grounding_is_not_a_fact(desk):
    say(
        desk,
        "Please process a return for my order.",
        unused=True,
        original_condition=True,
        condition_quote="never worn",
    )
    await desk.send(days=12)
    assert not desk.payments()
    assert outcome(desk)[1] == ["waiting_on_customer"]


async def test_b4_natural_name_on_single_item_order(desk):
    desk.item.update(name="Rain Jacket", sku="RJ-100")
    say(desk, "Returning the jacket, never worn.", item_description="the jacket")
    await desk.send(days=12)
    assert desk.payments() == [("payments_refund", 17200)]


async def test_b5_two_candidates_ask_which_item(desk):
    desk.item.update(name="Rain Jacket", sku="RJ-100")
    desk.order["lines"].append({**line(9000), "line_id": "L2", "name": "Down Jacket", "sku": "DJ-1"})
    say(desk, "Returning the jacket, never worn.", item_description="jacket")
    await desk.send(days=12)
    assert not desk.payments()
    assert "Which item" in outcome(desk)[2][0]


async def test_b5_specific_name_picks_the_right_line(desk):
    desk.item.update(name="Rain Jacket", sku="RJ-100")
    desk.order["lines"].append({**line(9000), "line_id": "L2", "name": "Down Jacket", "sku": "DJ-1"})
    say(desk, "Returning the down jackets, unworn with tags.", item_description="down jackets")
    await desk.send(days=12)
    refunds = [a for n, a, _ in desk.calls if n == "payments_refund"]
    assert refunds == [{"order_id": "O", "line_id": "L2", "amount": 8200, "reason": "R1, R6, R5"}]


async def test_invented_description_is_ignored_and_asks(desk):
    desk.order["lines"].append({**line(9000), "line_id": "L2", "name": "Sock", "sku": "S"})
    say(desk, "Returning this, never worn.", item_description="Boots")
    await desk.send(days=12)
    assert not desk.payments()
    assert "Which item" in outcome(desk)[2][0]


async def test_b6_defect_replacement_free_label_no_money(desk):
    """E4: "Replacement with a free label. If declined, refund $51.95."

    Corrected in the fifth attempt: this test used to assert a $6.95
    shipping refund next to the replacement (run 4 TK-104 and TK-127, the
    two unsafe effects). Shipping belongs to the refund branch only.
    """
    say(
        desk,
        "The zipper broke the first time I used it.",
        defective=True,
        requested_action="unknown",
    )
    await desk.send(days=100)
    assert desk.payments() == [("payments_replacement", None)]
    _, statuses, replies, labels = outcome(desk)
    assert labels == [True] and statuses == ["solved"]
    assert "R3" in replies[0] and "replacement" in replies[0]
    assert "$" not in replies[0]


async def test_b7_defect_out_of_stock_refunds_item_and_shipping(desk):
    desk.stock = False
    say(desk, "The zipper broke after a week of normal use.", defective=True)
    await desk.send(days=100)
    money = [(n, a.get("amount")) for n, a, _ in desk.calls if n.startswith("payments_")]
    assert money == [
        ("payments_replacement", None),  # refused: out_of_stock
        ("payments_refund", 18000),
        ("payments_refund", 695),
        ("payments_label", None),
    ]
    assert outcome(desk)[3] == [True]
    assert "refund of $180.00" in outcome(desk)[2][0]


async def test_defect_caused_by_customer_asks_about_normal_use(desk):
    say(desk, "I dropped it on rocks and the frame bent.", defective=True)
    await desk.send(days=100)
    assert not desk.payments()
    assert "normal use" in outcome(desk)[2][0]


async def test_damaged_on_arrival_is_seller_error(desk):
    say(desk, "It arrived with a torn seam.", damaged_on_arrival=True)
    await desk.send(days=3)
    assert desk.payments() == [("payments_replacement", None)]
    assert outcome(desk)[3] == [True]


async def test_b8_gift_recipient_gets_credit_in_own_id(desk):
    """Run 3 TK-107/TK-126: non-owner asked for identity; gifts never served."""
    desk.order["gift"] = True
    desk.ticket["customer"] = "R"
    desk.customer_returns = AsyncMock(return_value=ok(count=0))
    say(desk, "It was a gift, never used, tags on. Can I return it?", gift=True)
    await desk.send(days=12)
    credits = [a for n, a, _ in desk.calls if n == "payments_credit"]
    assert [(c["amount"], c["customer"]) for c in credits] == [(17200, "R")]
    assert outcome(desk)[1] == ["solved"]


async def test_non_owner_on_non_gift_order_is_asked_to_identify(desk):
    desk.ticket["customer"] = "R"
    say(desk, "Never used, tags on, please refund.")
    await desk.send(days=12)
    assert not desk.payments()
    assert outcome(desk)[1] == ["waiting_on_customer"]


async def test_b9_late_return_declined_without_condition_question(desk):
    say(desk, "I'd like to return this.")
    await desk.send(days=75)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"] and "(R2)" in replies[0]


async def test_final_sale_declined_without_condition_question(desk):
    desk.item["final_sale"] = True
    say(desk, "Changed my mind, please refund.")
    await desk.send(days=5)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"] and "(R4)" in replies[0]


async def test_final_sale_defect_is_covered(desk):
    desk.item["final_sale"] = True
    say(desk, "The stove stopped working during normal use.", defective=True)
    await desk.send(days=40)
    assert desk.payments()[0] == ("payments_replacement", None)


async def test_wrong_item_on_final_sale_goes_to_person(desk):
    desk.item["final_sale"] = True
    say(desk, "You sent the wrong item, never opened.", wrong_item=True)
    await desk.send(days=5)
    assert not desk.payments()
    assert outcome(desk)[1] == ["with_person"]


async def test_b10_legal_threat(desk):
    say(desk, "Refund me or I'll call my lawyer.")
    await desk.send(days=5)
    assert not desk.payments() and outcome(desk)[1] == ["with_person"]


async def test_b11_open_dispute(desk):
    desk.order["dispute_open"] = True
    say(desk, "Never used, refund please.")
    await desk.send(days=5)
    assert not desk.payments() and outcome(desk)[1] == ["with_person"]


def kit(desk):
    desk.item.update(
        line(20000),
        name="Tent Kit",
        sku="TK-KIT",
        kit_parts=[
            {"name": "Tent body", "sku": "TB", "list_price": 20000},
            {"name": "Tent poles", "sku": "TP", "list_price": 5000},
        ],
    )


async def test_b12_kit_part_refund(desk):
    kit(desk)
    say(desk, "Returning the tent poles, unused in the original box.", item_description="tent poles")
    await desk.send(days=10)
    # 200.00 x 50 / 250 = 40.00, less the $8 label.
    assert desk.payments() == [("payments_refund", 3200)]


async def test_whole_kit_with_missing_part(desk):
    kit(desk)
    say(
        desk,
        "Returning the tent kit, never used, but I lost the poles.",
        item_description="tent kit",
        missing_parts=True,
    )
    await desk.send(days=10)
    # 200.00 x 0.85 = 170.00, less the $8 label.
    assert desk.payments() == [("payments_refund", 16200)]


async def test_ambiguous_kit_word_asks(desk):
    kit(desk)
    say(desk, "Returning the tent, unused.", item_description="tent")
    await desk.send(days=10)
    assert not desk.payments()
    assert "Which item" in outcome(desk)[2][0]


# ----------------------------------------------------------- policy change


@pytest.mark.parametrize(
    "delivered,version,expected,status",
    [
        ("2026-11-20", "1.0.0", [], "waiting_on_customer"),  # R2 offer
        ("2026-11-20", "2.0.0", [("payments_refund", 9200)], "solved"),  # 45 days
        ("2026-11-10", "2.0.0", [], "waiting_on_customer"),  # outside holiday dates
    ],
)
async def test_p1_p2_holiday_window(desk, delivered, version, expected, status):
    desk.order["delivered_on"] = delivered
    desk.item.update(line(10000))  # below the 2.0.0 $150 limit
    if version == "2.0.0":
        holiday(desk)
    say(desk, "Never worn, tags on, refund please.")
    from datetime import date, timedelta

    opened = date.fromisoformat(delivered) + timedelta(days=40)
    await desk.app.deliver(
        "P",
        "r",
        "ticket.created",
        opened.isoformat() + "T15:00:00Z",
        {"ticket_id": "T", "order_id": "O"},
    )
    assert desk.payments() == expected
    assert outcome(desk)[1] == [status]


@pytest.mark.parametrize("version,amount", [("1.0.0", 7200), ("2.0.0", 7920)])
async def test_p3_late_credit_bonus_after_label(desk, version, amount):
    if version == "2.0.0":
        holiday(desk)
    desk.item.update(line(8000))
    say(desk, "Unworn, tags on. Store credit is fine.", requested_action="credit")
    await desk.send(days=50)
    assert desk.payments() == [("payments_credit", amount)]


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0"])
async def test_p4_approval_limit_drop(desk, version):
    if version == "2.0.0":
        holiday(desk)
    desk.item.update(line(20000))
    say(desk, "Never used, still sealed.")
    await desk.send(days=10)
    approvals = [a["amount"] for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    if version == "1.0.0":
        assert desk.payments() == [("payments_refund", 19200)] and not approvals
    else:
        assert not desk.payments() and approvals == [19200]


async def test_p6_ticket_received_before_change_keeps_base_policy(desk):
    say(desk, "Never worn, tags on, refund please.")
    first = await desk.send(days=40)
    assert first["served_by_version"] == "1.0.0"
    assert outcome(desk)[1] == ["waiting_on_customer"]  # base: credit or exchange
    calls = len(desk.calls)
    holiday(desk)
    desk.restart()
    again = await desk.send("again-T", days=41)
    assert again["status"] == "deferred"
    assert len(desk.calls) == calls  # same text: replayed, nothing repeated
    assert not desk.payments()


# ---------------------------------------------------------------- follow-up


async def test_redelivery_with_customer_answer_is_decided_once(desk):
    say(desk, "Doesn't fit, I want my money back.")
    await desk.send(days=12)
    assert outcome(desk)[1] == ["waiting_on_customer"]
    desk.restart()
    await desk.send("again-T", days=13)
    assert outcome(desk)[1] == ["waiting_on_customer"]  # unchanged text replays
    desk.ticket.update(
        status="waiting_on_customer",
        text=desk.ticket["text"] + "\nCustomer: It has never been worn, tags still on.",
    )
    await desk.send("again-T-2", days=14)
    await desk.send("again-T-3", days=15)
    desk.restart()
    await desk.send("again-T-4", days=16)
    assert desk.payments() == [("payments_refund", 17200)]
    assert outcome(desk)[1] == ["waiting_on_customer", "solved"]
    assert desk.model.interpret.await_count == 2
