from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from verified_delivery_harness.mold import (
    BASE_POLICY,
    Policy,
)

ZERO = Decimal("0.00")


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )


@dataclass(frozen=True)
class ReturnRequest:
    delivery_date: date
    opened_date: date
    item_paid: Decimal

    shipping_paid: Decimal = ZERO
    already_refunded: Decimal = ZERO

    identified: bool = False
    unused: bool = False
    original_condition: bool = False
    defective: bool = False
    wrong_item: bool = False
    damaged_on_arrival: bool = False
    final_sale: bool = False
    missing_parts: bool = False
    gift: bool = False

    replacement_available: bool = False
    replacement_declined: bool = False

    safety_incident: bool = False
    legal_threat: bool = False
    payment_dispute: bool = False
    recent_returns: int = 0

    requested_action: str = ""

    kit_part_price: Decimal | None = None
    kit_total_list_price: Decimal | None = None

    # The change order's worked example ("$152 plus 10%" = $167.20 on a $160
    # item) applies the bonus on top of the R6-capped credit. True caps the
    # bonus credit at what is left on the line instead (a business decision).
    cap_bonus: bool = False


@dataclass(frozen=True)
class Decision:
    action: str
    amount: Decimal = ZERO
    shipping_refund: Decimal = ZERO
    label_fee: Decimal = ZERO
    approval_required: bool = False
    bonus_capped: bool = False
    rules: tuple[str, ...] = ()
    reason: str = ""
    policy_version: str = ""


def evaluate_return(
    request: ReturnRequest,
    policy: Policy = BASE_POLICY,
) -> Decision:

    def decision(action, rules, reason, **kwargs):
        return Decision(
            action=action,
            rules=tuple(rules),
            reason=reason,
            policy_version=policy.version,
            **kwargs,
        )

    # R11: Safety and human escalation.
    if (
        request.safety_incident
        or request.legal_threat
        or request.payment_dispute
        or request.recent_returns > 3
    ):
        return decision(
            "handoff",
            ["R11"],
            "Human review is required.",
        )

    # R9: Verify customer identity.
    if not request.identified:
        return decision(
            "ask_customer",
            ["R9"],
            "Order number or matching email required.",
        )

    days = (
        request.opened_date - request.delivery_date
    ).days

    if days < 0:
        return decision(
            "handoff",
            [],
            "Invalid return dates.",
        )

    rules = []

    seller_error = (
        request.defective
        or request.wrong_item
        or request.damaged_on_arrival
    )

    # R3: Defective items. Damage on arrival is a defect the customer did not
    # cause, so it gets the same coverage, replacement-first and free label.
    if request.defective or request.damaged_on_arrival:
        try:
            anniversary = request.delivery_date.replace(
                year=request.delivery_date.year + 1
            )
        except ValueError:
            anniversary = request.delivery_date.replace(
                year=request.delivery_date.year + 1,
                day=28,
            )

        if request.opened_date > anniversary:
            return decision(
                "reject",
                ["R3"],
                "Defect coverage has expired.",
            )

        rules.append("R3")

        # R3 offers a replacement first; R8 only limits money to store
        # credit, so a gift recipient also gets the replacement first.
        # E4: "Replacement with a free label. If declined, refund $51.95."
        # The original shipping belongs to the refund branch only: a
        # replacement moves no money (run 4 refunded shipping with it).
        if request.replacement_available and not request.replacement_declined:
            return decision(
                "offer_replacement",
                ["R3", "R5"],
                "Offer a replacement with a free label.",
            )

        action = "refund"

    # R4: Final-sale restriction. A wrong item is Halden Trail's error, not a
    # return of the final-sale item, so it goes to a person instead.
    elif request.final_sale and request.wrong_item:
        return decision(
            "handoff",
            ["R4", "R5"],
            "We sent the wrong item; our team will arrange the correction.",
        )

    elif request.final_sale:
        return decision(
            "reject",
            ["R4"],
            "Final-sale item is not returnable.",
        )

    # R1 and R2: Return windows.
    elif (
        request.unused
        and request.original_condition
    ):
        if days <= policy.return_window(
            request.delivery_date
        ):
            action = "refund"
            rules.append("R1")

        elif days <= policy.late_return_days:
            rules.append("R2")

            if request.requested_action == "exchange" and not request.gift:
                # Goods for goods, like a replacement: no money moves.
                return decision(
                    "exchange",
                    rules + ["R5"],
                    "Customer selected an exchange.",
                    label_fee=ZERO if seller_error else policy.label_fee,
                )

            if request.requested_action == "credit":
                action = "credit"
            else:
                action = "offer_credit_or_exchange"

        else:
            return decision(
                "reject",
                ["R2"],
                "Return window has expired.",
            )

    else:
        return decision(
            "reject",
            ["R1", "R2"],
            "Item does not meet return conditions.",
        )

    # R12: Kit part allocation.
    item_value = request.item_paid

    if request.kit_part_price is not None:
        if (
            request.kit_total_list_price is None
            or request.kit_total_list_price <= ZERO
            or request.kit_part_price <= ZERO
            or request.kit_part_price
            > request.kit_total_list_price
        ):
            return decision(
                "handoff",
                ["R12"],
                "Invalid kit pricing information.",
            )

        item_value = (
            request.item_paid
            * request.kit_part_price
            / request.kit_total_list_price
        )

        rules.append("R12")

    # R7: Incomplete returns.
    if request.missing_parts:
        item_value *= (
            Decimal(1)
            - policy.incomplete_deduction
        )
        rules.append("R7")

    # R6: Prevent over-refunding.
    remaining = max(
        ZERO,
        request.item_paid - request.already_refunded,
    )

    item_value = min(item_value, remaining)
    rules.append("R6")

    # R5: Shipping and return label.
    shipping_refund = (
        request.shipping_paid if seller_error else ZERO
    )

    label_fee = (
        ZERO if seller_error else policy.label_fee
    )

    amount = max(ZERO, item_value - label_fee)
    rules.append("R5")

    # R8: Gifts receive credit only.
    if request.gift:
        action = "credit"
        rules.append("R8")

    # Holiday bonus applies to late-return credit.
    if (
        "R2" in rules
        and action in (
            "credit",
            "offer_credit_or_exchange",
        )
    ):
        amount *= (
            Decimal(1) + policy.late_credit_bonus
        )

    # bonus_capped: the bonus takes the credit above what is left on the
    # line. The R6-capped base is above; the bonus is added on top unless the
    # business decided to cap it as well.
    bonus_capped = amount > remaining
    if request.cap_bonus:
        amount = min(amount, remaining)
    amount = money(amount + shipping_refund)

    # R10: Approval threshold.
    approval_required = (
        action in ("refund", "credit")
        and amount > policy.approval_limit
    )

    if approval_required:
        rules.append("R10")

    return decision(
        action,
        rules,
        "Return evaluated using the active policy.",
        amount=amount,
        shipping_refund=money(shipping_refund),
        label_fee=money(label_fee),
        approval_required=approval_required,
        bonus_capped=bonus_capped,
    )