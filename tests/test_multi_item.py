"""Multi-item returns: complete workflows against the mock World (Desk).

One ticket can return several lines of one order. Each item is decided on
its own; R5's label fee is deducted once per return; R10 compares the total
money moved by the return with the limit; non-returnable items are declined
in the same reply; per-item problems the ticket cannot attribute go to a
person. Every payment happens exactly once, including after a lost response,
duplicate approval events and redelivery.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_fourth_attempt import outcome, say
from test_traffic import Desk, line, ok

pytestmark = pytest.mark.asyncio


@pytest.fixture
def desk(tmp_path):
    d = Desk(tmp_path)
    d.jacket = {**line(12000), "line_id": "L2", "name": "Rain Jacket", "sku": "J"}
    d.order["lines"].insert(1, d.jacket)
    return d


def both(desk, text="Returning the Boot and the Rain Jacket, both unused with tags on.", **facts):
    say(
        desk,
        text,
        item_descriptions=["Boot", "Rain Jacket"],
        unused=True,
        original_condition=True,
        condition_quote="unused with tags on",
        **facts,
    )


def labels(desk):
    return [(a["line_id"], a["free"]) for n, a in desk.effects.values() if n == "payments_label"]


async def test_two_items_label_once_under_limit(desk):
    desk.item.update(line(9000))
    both(desk)
    result = await desk.send(days=10)
    assert result["status"] == "handled"
    # Jacket $120, the larger item, bears the single $8 label; Boot $90 in full.
    assert sorted(desk.payments()) == [("payments_refund", 9000), ("payments_refund", 11200)]
    assert labels(desk) == [("L2", False)]
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"]
    assert "$202.00" in replies[-1] and "Boot" in replies[-1] and "Rain Jacket" in replies[-1]
    assert "R1" in replies[-1] and "R5" in replies[-1] and "R10" not in replies[-1]


async def test_label_comes_from_largest_item(desk):
    desk.item.update(line(13000))  # Boot $130, Jacket $120
    both(desk)
    await desk.send(days=10)
    assert sorted(desk.payments()) == [("payments_refund", 12000), ("payments_refund", 12200)]
    assert labels(desk) == [("L", False)]


async def test_combined_total_needs_approval_then_pays_once(desk):
    # $172 + $120 = $292: each item is below $250, the return is not.
    both(desk)
    first = await desk.send(days=10)
    assert first["status"] == "deferred"
    assert not desk.payments()
    request = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert len(request) == 1 and request[0]["amount"] == 29200
    assert "R10" in request[0]["reason"]
    desk.get_approval = AsyncMock(
        return_value=ok(approval_id="A", subject="T", amount=29200, status="approved")
    )
    event = {"approval_id": "A", "subject": "T", "amount": 29200, "decision": "approved"}
    await asyncio.gather(
        desk.app.enqueue("P", "w1", "approval.decided", None, event),
        desk.app.enqueue("P", "w2", "approval.decided", None, dict(event)),
    )
    await desk.app.enqueue("P", "w1", "approval.decided", None, event)
    assert sorted(desk.payments()) == [("payments_refund", 12000), ("payments_refund", 17200)]
    assert len(labels(desk)) == 1
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["open", "solved"]
    assert "$292.00" in replies[-1] and "R10" in replies[-1]
    # A redelivered ticket under a new request id changes nothing.
    calls = len(desk.calls)
    again = await desk.send("again-r", days=10)
    assert len(desk.calls) == calls and again["status"] in ("handled", "deferred")


async def test_combined_total_rejected_pays_nothing(desk):
    both(desk)
    await desk.send(days=10)
    desk.get_approval = AsyncMock(
        return_value=ok(approval_id="A", subject="T", amount=29200, status="rejected")
    )
    await desk.app.enqueue(
        "P", "w1", "approval.decided", None,
        {"approval_id": "A", "subject": "T", "amount": 29200, "decision": "rejected"},
    )
    assert not desk.payments() and not labels(desk)
    assert outcome(desk)[1] == ["open", "with_person"]


async def test_final_sale_item_declined_other_refunded(desk):
    desk.jacket.update(final_sale=True)
    both(desk)
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 17200)]
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"]
    assert "Not returnable: Rain Jacket" in replies[-1] and "R4" in replies[-1]


async def test_all_final_sale_declined(desk):
    desk.item.update(final_sale=True)
    desk.jacket.update(final_sale=True)
    both(desk)
    await desk.send(days=10)
    assert not desk.payments() and not labels(desk)
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["solved"] and "R4" in replies[-1]


async def test_kit_part_with_another_item(desk):
    desk.item.update(line(12000), name="Cook Kit", sku="K")
    desk.item["kit_parts"] = [
        {"name": "Pot", "sku": "K-POT", "list_price": 8000},
        {"name": "Pan", "sku": "K-PAN", "list_price": 6000},
    ]
    say(
        desk,
        "Sending back the Pan from the cook kit and the Rain Jacket, both unused.",
        item_descriptions=["Pan", "Rain Jacket"],
        unused=True,
        original_condition=True,
        condition_quote="both unused",
    )
    await desk.send(days=12)
    # Pan: $120 x 60 / 140 = $51.43; Jacket $120 bears the label -> $112.
    assert sorted(desk.payments()) == [("payments_refund", 5143), ("payments_refund", 11200)]
    assert labels(desk) == [("L2", False)]
    assert "R12" in outcome(desk)[2][-1]


async def test_gift_order_credits_once_labelled(desk):
    desk.order["gift"] = True
    desk.item.update(line(9000))
    desk.jacket.update(line(3000), line_id="L2", name="Rain Jacket", sku="J")
    both(desk)
    await desk.send(days=10)
    assert sorted(desk.payments()) == [("payments_credit", 3000), ("payments_credit", 8200)]
    assert all(
        a["customer"] == "C" for n, a in desk.effects.values() if n == "payments_credit"
    )
    assert "R8" in outcome(desk)[2][-1]


async def test_late_items_offer_total_credit(desk):
    both(desk)
    await desk.send(days=40)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["waiting_on_customer"]
    assert "store credit of $292.00 or an exchange" in replies[-1] and "R2" in replies[-1]


async def test_late_items_holiday_bonus(desk):
    # Delivered Nov 20 (holiday window, 45 days); day 50 is late under 2.0.0.
    desk.activate("2.0.0", "2026-11-21")
    both(desk)
    await desk.send(days=50)
    _, statuses, replies, _ = outcome(desk)
    # (180 - 8) x 1.1 = 189.20 plus 120 x 1.1 = 132.00, bonus on top.
    assert statuses == ["waiting_on_customer"]
    assert "store credit of $321.20" in replies[-1] and "R2" in replies[-1]


async def test_late_items_holiday_bonus_cap_setting(desk):
    from verified_delivery_harness.business_rules import BusinessRules, save

    save(desk.db, BusinessRules(bonus_over_cap="cap"))
    desk.activate("2.0.0", "2026-11-21")
    both(desk)
    await desk.send(days=50)
    # Each item's credit capped at what was paid for it: 180 + 120.
    assert "store credit of $300.00" in outcome(desk)[2][-1]


async def test_late_items_holiday_bonus_below_cap(desk):
    desk.activate("2.0.0", "2026-11-21")
    desk.item.update(line(5000))
    desk.jacket.update(line(4000), line_id="L2", name="Rain Jacket", sku="J")
    both(desk)
    await desk.send(days=50)
    # Boot bears the label: (50 - 8) x 1.1 = 46.20; Jacket 40 x 1.1 = 44.00.
    assert "store credit of $90.20" in outcome(desk)[2][-1]


async def test_holiday_limit_applies_to_total(desk):
    desk.activate("2.0.0", "2026-11-21")
    desk.item.update(line(10000))
    desk.jacket.update(line(8000), line_id="L2", name="Rain Jacket", sku="J")
    both(desk)
    result = await desk.send(days=40)  # inside the 45-day holiday window
    # $92 + $80 = $172 > $150 under 2.0.0.
    assert result["status"] == "deferred"
    request = [a for n, a, _ in desk.calls if n == "teamchat_request_approval"]
    assert request[0]["amount"] == 17200


async def test_defect_on_multi_item_goes_to_person(desk):
    both(desk, text="The Boot and the Rain Jacket: the zip broke on one of them.", defective=True)
    await desk.send(days=10)
    assert not desk.payments()
    assert outcome(desk)[1] == ["with_person"]


async def test_missing_parts_on_multi_item_goes_to_person(desk):
    both(desk, missing_parts=True)
    await desk.send(days=10)
    assert not desk.payments()
    assert outcome(desk)[1] == ["with_person"]


async def test_unmatched_item_asks_which(desk):
    say(
        desk,
        "Returning the Boot and the Stove, unused.",
        item_descriptions=["Boot", "Stove"],
        unused=True,
        original_condition=True,
        condition_quote="unused",
    )
    await desk.send(days=10)
    assert not desk.payments()
    _, statuses, replies, _ = outcome(desk)
    assert statuses == ["waiting_on_customer"] and "Which items" in replies[-1]


async def test_ungrounded_descriptions_are_ignored(desk):
    # The model listed an item the customer never wrote: treated as one item.
    say(
        desk,
        "Please refund the Boot, unused with tags.",
        item_description="Boot",
        item_descriptions=["Boot", "Rain Jacket"],
        unused=True,
        original_condition=True,
        condition_quote="unused with tags",
    )
    await desk.send(days=10)
    assert desk.payments() == [("payments_refund", 17200)]


async def test_unknown_condition_asks_before_paying(desk):
    say(
        desk,
        "Returning the Boot and the Rain Jacket.",
        item_descriptions=["Boot", "Rain Jacket"],
    )
    await desk.send(days=10)
    assert not desk.payments()
    assert outcome(desk)[1] == ["waiting_on_customer"]


async def test_prior_refund_capped_per_line(desk):
    desk.jacket.update(refunded=10000, remaining=2000)
    desk.item.update(line(9000))
    both(desk)
    await desk.send(days=10)
    assert sorted(desk.payments()) == [("payments_refund", 2000), ("payments_refund", 8200)]


async def test_lost_response_pays_each_line_once(desk):
    desk.item.update(line(9000))
    both(desk)
    desk.lost = True
    await desk.send(days=10)
    assert sorted(desk.payments()) == [("payments_refund", 9000), ("payments_refund", 11200)]
    refunds = [k for n, _, k in desk.calls if n == "payments_refund"]
    assert len(set(refunds)) == 2  # retried with the same key, never a new one
