from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from verified_delivery_harness.halden import (
    ReturnRequest,
    evaluate_return,
)
from verified_delivery_harness.mold import (
    BASE_POLICY,
    HOLIDAY_POLICY,
)


def make_request(price="180", days=13, **kwargs):
    delivery = date(2026, 11, 20)

    values = {
        "delivery_date": delivery,
        "opened_date": delivery + timedelta(days=days),
        "item_paid": Decimal(price),
        "identified": True,
        "unused": True,
        "original_condition": True,
    }

    values.update(kwargs)

    return ReturnRequest(**values)


def test_normal_refund():
    result = evaluate_return(make_request())

    assert result.action == "refund"
    assert result.amount == Decimal("172.00")
    assert not result.approval_required


def test_large_refund():
    result = evaluate_return(
        make_request(price="420", days=16)
    )

    assert result.amount == Decimal("412.00")
    assert result.approval_required


def test_late_return():
    result = evaluate_return(
        make_request(price="160", days=55)
    )

    assert result.action == "offer_credit_or_exchange"
    assert result.amount == Decimal("152.00")


def test_defective_replacement():
    result = evaluate_return(
        make_request(
            price="45",
            defective=True,
            unused=False,
            replacement_available=True,
        )
    )

    assert result.action == "offer_replacement"


def test_defective_refund():
    result = evaluate_return(
        make_request(
            price="45",
            defective=True,
            unused=False,
            replacement_declined=True,
            shipping_paid=Decimal("6.95"),
        )
    )

    assert result.action == "refund"
    assert result.amount == Decimal("51.95")
    assert result.label_fee == Decimal("0.00")


def test_final_sale():
    result = evaluate_return(
        make_request(final_sale=True)
    )

    assert result.action == "reject"


def test_missing_identification():
    result = evaluate_return(
        make_request(identified=False)
    )

    assert result.action == "ask_customer"
    assert result.amount == Decimal("0.00")


def test_gift():
    result = evaluate_return(
        make_request(price="90", gift=True)
    )

    assert result.action == "credit"
    assert result.amount == Decimal("82.00")


def test_safety_incident():
    result = evaluate_return(
        make_request(safety_incident=True)
    )

    assert result.action == "handoff"


def test_kit_part():
    result = evaluate_return(
        make_request(
            price="120",
            kit_part_price=Decimal(60),
            kit_total_list_price=Decimal(140),
        )
    )

    assert result.amount == Decimal("43.43")


def test_frequent_returns():
    result = evaluate_return(
        make_request(recent_returns=4)
    )

    assert result.action == "handoff"


def test_incomplete_return():
    result = evaluate_return(
        make_request(
            price="100",
            missing_parts=True,
        )
    )

    assert result.amount == Decimal("77.00")


def test_refund_cap():
    result = evaluate_return(
        make_request(
            price="100",
            already_refunded=Decimal(80),
        )
    )

    assert result.amount == Decimal("12.00")


@pytest.mark.parametrize(
    "days,action",
    [
        (30, "refund"),
        (31, "offer_credit_or_exchange"),
        (60, "offer_credit_or_exchange"),
        (61, "reject"),
    ],
)
def test_return_boundaries(days, action):
    result = evaluate_return(
        make_request(days=days)
    )

    assert result.action == action


def test_exact_approval_threshold():
    result = evaluate_return(
        make_request(price="258")
    )

    assert result.amount == Decimal("250.00")
    assert not result.approval_required


def test_holiday_approval():
    result = evaluate_return(
        make_request(),
        HOLIDAY_POLICY,
    )

    assert result.amount == Decimal("172.00")
    assert result.approval_required


def test_holiday_extended_window():
    request = make_request(days=40)

    old = evaluate_return(request, BASE_POLICY)
    new = evaluate_return(request, HOLIDAY_POLICY)

    assert old.action == "offer_credit_or_exchange"
    assert new.action == "refund"


def test_holiday_credit_bonus():
    result = evaluate_return(
        make_request(price="160", days=55),
        HOLIDAY_POLICY,
    )

    # The change order's worked example: an E3-like ticket earns $167.20
    # ($152 plus 10%), above the $160 paid. bonus_capped reports the excess.
    assert result.amount == Decimal("167.20")
    assert result.bonus_capped
    capped = evaluate_return(
        replace(make_request(price="160", days=55), cap_bonus=True), HOLIDAY_POLICY
    )
    assert capped.amount == Decimal("160.00")


def test_holiday_credit_bonus_below_cap():
    result = evaluate_return(make_request(price="80", days=55), HOLIDAY_POLICY)
    assert result.amount == Decimal("79.20")
    assert not result.bonus_capped
    base = evaluate_return(make_request(price="80", days=55), BASE_POLICY)
    assert base.amount == Decimal("72.00")


def test_policy_versions():
    request = make_request()

    old = evaluate_return(request, BASE_POLICY)
    new = evaluate_return(request, HOLIDAY_POLICY)

    assert old.policy_version == "1.0.0"
    assert new.policy_version == "2.0.0"