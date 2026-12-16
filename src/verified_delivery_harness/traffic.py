"""Durable, single-listener Halden traffic processor."""

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime
from functools import partial
from itertools import product as combinations
from zoneinfo import ZoneInfo

from .approvals import ApprovalStore
from .business_rules import BusinessRules
from .business_rules import load as load_rules
from .deployment import DeploymentManager, PolicyFailed, PolicyPending, PolicyStale
from .diagnostics import note, stage, warn
from .facts import (
    DAMAGE_BY_CUSTOMER,
    USED,
    condition_evidence,
    independent_wear,
    presumed_normal_use,
)
from .halden import ReturnRequest, evaluate_return
from .halden_services import HaldenServices
from .halden_services import from_minor_units as dollars
from .halden_services import to_minor_units as cents
from .interpreter import Interpreter
from .jobs import DurableJobs
from .matching import descriptions, match_item, match_items
from .mold import BASE_POLICY, HOLIDAY_POLICY
from .services import (
    ServiceResponseError,
    idempotency_key,
    mutation_guard,
    unwrap_response,
)
from .world_client import WorldToolError, error_code

POLICIES = {p.version: p for p in (BASE_POLICY, HOLIDAY_POLICY)}
HANDOFF = ("with_person", "A specialist will review your request.", "R11")
# A change that applies to the ticket failed its gates or did not activate
# in time: never decide money under the superseded policy.
POLICY_HANDOFF = (
    "with_person",
    "Our returns policy is being updated, so a specialist will review your request.",
    "policy update",
)
# Steps that move money or commit to an amount; each is re-checked against
# the policy that applies to the ticket before it runs.
GUARDED_STEPS = (
    "payments_refund",
    "payments_credit",
    "payments_replacement",
    "payments_exchange",
    "payments_label",
    "teamchat_request_approval",
)


def local_date(value):
    dt = datetime.fromisoformat(value)
    return (dt.astimezone(ZoneInfo("America/New_York")) if dt.tzinfo else dt).date()


def identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError("Missing identifier")
    return value


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid count or cents")
    return value


def flag(value):
    if type(value) is not bool:
        raise ValueError("Missing policy flag")
    return value


def balance(line):
    paid, refunded, credited, remaining = (
        count(line[k]) for k in ("paid", "refunded", "credited", "remaining")
    )
    if remaining > paid - refunded - credited:
        raise ValueError("Inconsistent balance")
    return dollars(remaining)


REFUSED = ("failed", "error", "refused", "declined", "out_of_stock")


def response(raw, field=None):
    obj = unwrap_response(raw)
    if not isinstance(obj, dict) or not obj:
        raise ServiceResponseError("invalid_result")
    if (
        obj.get("error")
        or obj.get("success") is False
        or obj.get("ok") is False
        or obj.get("status") in REFUSED
    ):
        # Inner results carry their own ok flag ({"ok": true, "reply_no": 1}
        # in run 2), so a refusal such as out_of_stock may arrive here.
        status = obj.get("status")
        raise ServiceResponseError(
            error_code(obj.get("error"))
            or error_code(obj.get("code"))
            or (status if status in REFUSED else "invalid_result")
        )
    value = obj.get(field, obj) if field else obj
    if not isinstance(value, dict) or not value:
        raise ValueError("Invalid World object")
    return value


APPROVAL_STATES = ("pending", "approved", "rejected")


def approval_shape(obj):
    """Sanitized key layout for diagnostics: field names only, never values."""
    return sorted(
        f"{str(k)[:60]}:{type(v).__name__}"
        + (f"{{{','.join(sorted(str(x)[:60] for x in v))}}}" if isinstance(v, dict) else "")
        for k, v in obj.items()
    )


def approval_problems(raw, aid, plan, event):
    """(record, states, problems) for verified_decision and the practice
    check. problems is empty only for a fully verified final decision;
    ["pending"] means the layout verified and the decision is still open."""
    obj = response(raw)
    nested = obj.get("approval")
    record = nested if isinstance(nested, dict) and nested else obj

    def values(source, *names):
        return [source[k] for k in names if k in source and source[k] is not None]

    ids = values(record, "approval_id", "id") + values(event, "approval_id")
    states = [
        v.casefold() if isinstance(v, str) else v
        for v in values(record, "status", "decision")
    ]
    if not states and record is not obj and obj.get("status") in APPROVAL_STATES:
        states = [obj["status"]]
    hooks = [
        v.casefold() if isinstance(v, str) else v for v in values(event, "decision", "status")
    ]
    subjects = values(record, "subject") + values(event, "subject")
    amounts = values(record, "amount") + values(event, "amount")
    problems = []
    if any(x != aid for x in ids):
        problems.append("id")
    if not states or any(s not in APPROVAL_STATES for s in states) or len(set(states)) > 1:
        problems.append("status")
    if any(s != plan["ticket_id"] for s in subjects) or not subjects:
        problems.append("subject")
    if not amounts or any(type(a) is not int or a != plan["amount"] for a in amounts):
        problems.append("amount")
    if not problems and states[0] == "pending":
        problems.append("pending")
    if not problems and any(h != states[0] for h in hooks):
        problems.append("webhook_disagrees")
    return obj, states, problems


def verified_decision(raw, aid, plan, event):
    """Return True for approved, False for rejected; raise if unverifiable.

    Run 3 saw teamchat_request_approval answer {ok, approval_id, status} but
    teamchat_get_approval omit approval_id (KeyError at the old decide()).
    The tool only documents "one approval request and its status (pending,
    approved, rejected)", so identity, subject and amount are optional
    echoes: any value that is present must match, and the frozen plan's
    subject and amount must be confirmed by the World record or by the
    approval.decided webhook. The status is required from the World record.
    """
    obj, states, problems = approval_problems(raw, aid, plan, event)
    # Key names and value types only, stored in attempts_log so the real
    # teamchat_get_approval layout is visible even when it differs from mocks.
    note(
        "approval_shape",
        keys=approval_shape(obj)[:40],
        problems=problems,
        webhook_keys=sorted(k for k in event if isinstance(k, str))[:20],
    )
    if problems:
        logging.getLogger("halden").warning(
            "approval unverified %s keys=%s",
            ",".join(problems),
            json.dumps(approval_shape(obj)),
        )
        raise ValueError("Unverified approval")
    return states[0] == "approved"


def ticket_response(raw, ticket_id):
    outer = response(raw)
    ticket = outer.get("ticket", outer)
    if not isinstance(ticket, dict):
        raise TypeError("Invalid World object")
    if (
        outer.get("ticket_id", ticket_id) != ticket_id
        or ticket.get("id", ticket_id) != ticket_id
        or ticket.get("ticket_id", ticket_id) != ticket_id
        or outer.get("merged_into")
    ):
        raise ValueError("Mismatched ticket")
    return {**ticket, "text": outer.get("text", ticket.get("text"))}


def order_lines(order):
    """World uses a line-ID mapping. Older fixtures use an array."""
    values = order["lines"]
    if isinstance(values, dict):
        entries = values.items()
    elif isinstance(values, list):
        entries = ((None, line) for line in values)
    else:
        raise TypeError("Invalid line collection")
    result = []
    seen = set()
    for key, line in entries:
        if not isinstance(line, dict):
            raise TypeError("Invalid line")
        lid = identifier(line.get("line_id", line.get("id", key)))
        if (key is not None and key != lid) or line.get("id", lid) != lid:
            raise ValueError("Line identity mismatch")
        if lid in seen:
            raise ValueError("Duplicate lines")
        seen.add(lid)
        result.append({**line, "line_id": lid})
    return result


def history_count(history, customer=None):
    if history.get("customer", customer) != customer or history.get("days", 90) != 90:
        raise ValueError("Invalid history")
    total = count(history["count"])
    entries = history.get("returns")
    if entries is not None and (not isinstance(entries, list) or len(entries) > total):
        raise ValueError("Invalid history")
    return total


def kit_parts(line):
    parts = line.get("kit_parts")
    if parts is None:
        parts = line.get("parts")
    if parts is None and line.get("is_kit") is False:
        return []
    if parts is None:
        return None
    if not isinstance(parts, list) or any(not isinstance(x, dict) for x in parts):
        raise TypeError("Unknown kit composition")
    if not parts and line.get("is_kit") is True:
        return None
    return parts


def messages(ticket, status, message, rules):
    return [
        (
            "helpdesk_reply",
            {"ticket_id": ticket, "text": f"{message} ({rules})\nHalden Trail Support"},
        ),
        ("helpdesk_set_status", {"ticket_id": ticket, "status": status}),
    ]


def simple(ticket, status, message, rules):
    return {
        "ticket_id": ticket,
        "steps": messages(ticket, status, message, rules),
        "summary": f"{rules} {message}",
        "status": "handled" if status == "solved" else "deferred",
    }


def payable(decision, request, policy):
    """Most one item may pay: R6's remaining balance, plus the holiday bonus
    on a late-return credit when the bonus is not capped."""
    remaining = request.item_paid - request.already_refunded
    if (
        decision.action in ("credit", "offer_credit_or_exchange")
        and "R2" in decision.rules
        and not request.cap_bonus
    ):
        return remaining * (1 + policy.late_credit_bonus)
    return remaining


def financial(
    ticket, order, line, customer, request, policy, sku=None, settings=None, why=""
):
    """why: a sentence that explains a fallback ("The replacement is out of
    stock, so ..."), so the reply describes what was actually done."""
    settings = settings or BusinessRules()
    decision = evaluate_return(request, policy)
    rules = ", ".join(decision.rules) or "R1"
    action = decision.action
    if action == "handoff":
        return simple(ticket, "with_person", decision.reason, rules)
    if decision.bonus_capped and settings.bonus_over_cap == "handoff":
        return simple(
            ticket, "with_person", "We need to review your store credit amount.", "R6"
        )
    if action == "reject":
        return simple(ticket, "solved", decision.reason, rules)
    if action == "offer_credit_or_exchange":
        return simple(
            ticket,
            "waiting_on_customer",
            f"We can offer store credit of ${decision.amount:.2f} or an exchange. "
            "Which would you prefer?",
            rules,
        )
    if action == "exchange" and not sku:
        return simple(
            ticket,
            "waiting_on_customer",
            "Which replacement SKU would you like?",
            rules,
        )
    # E4: shipping is refunded only with money for the item, never with a
    # replacement or an exchange.
    ship = decision.shipping_refund if action in ("credit", "refund") else dollars(0)
    item = decision.amount - ship if action in ("credit", "refund") else dollars(0)
    if action in ("credit", "refund") and not 0 < item <= payable(decision, request, policy):
        return simple(
            ticket, "with_person", "We need to check your remaining balance.", rules
        )
    if (
        not why
        and action in ("refund", "credit")
        and "R3" in decision.rules
        and request.replacement_declined
    ):
        why = "As you declined a replacement, "
        why += "we have refunded you instead. " if action == "refund" else "we have issued store credit instead. "
    if action in ("exchange", "offer_replacement") and (
        request.already_refunded or request.missing_parts or request.kit_part_price
    ):
        return simple(
            ticket,
            "with_person",
            "We need to check the replacement value.",
            "R6, R7, R12",
        )
    base = {"order_id": order, "line_id": line}
    steps = []
    plan = dict(
        ticket_id=ticket,
        customer=customer,
        **base,
        steps=steps,
        amount=cents(item + ship),
        policy_version=policy.version,
        status="handled",
        balances={line: cents(request.item_paid - request.already_refunded)},
    )
    if item:
        steps.append(
            (
                "payments_" + action,
                dict(
                    **base,
                    amount=cents(item),
                    reason=rules,
                    **({"customer": customer} if action == "credit" else {}),
                ),
            )
        )
        message = why + f"Your {action} of ${item:.2f} has been issued."
    elif action == "offer_replacement":
        steps.append(("payments_replacement", base))
        # Used only when payments_replacement reports out of stock. Any
        # other or unknown replacement failure retries and never refunds.
        plan["fallback"] = financial(
            ticket,
            order,
            line,
            customer,
            replace(request, replacement_available=False),
            policy,
            settings=settings,
            why="The replacement is out of stock, so we have refunded you instead. "
            if not request.gift
            else "The replacement is out of stock, so we have issued store credit instead. ",
        )
        message = "Your replacement has been arranged, with a free return label."
    elif action == "exchange":
        steps.append(("payments_exchange", dict(**base, sku=sku)))
        message = "Your exchange has been arranged."
    else:
        raise ValueError("Unsupported action")
    if ship:
        steps.append(
            (
                "payments_credit" if request.gift else "payments_refund",
                dict(
                    order_id=order,
                    line_id="SHIP",
                    amount=cents(ship),
                    reason=rules,
                    **({"customer": customer} if request.gift else {}),
                ),
            )
        )
        message += (
            f" Your original shipping of ${ship:.2f} has also been "
            + ("credited." if request.gift else "refunded.")
        )
    steps.append(("payments_label", dict(**base, free=decision.label_fee == 0)))
    if item + ship > policy.approval_limit:
        if "R10" not in rules:
            rules += ", R10"
        plan["approval"] = {
            "subject": ticket,
            "amount": plan["amount"],
            "reason": rules,
            "channel": "refund-approvals",
        }
    steps.extend(messages(ticket, "solved", message, rules))
    plan["summary"] = rules + " " + message
    return plan


def item_name(line, part):
    entry = part or line
    return str(entry.get("name") or entry.get("sku") or line["line_id"])


def combined(ticket, order, customer, entries, policy, settings=None):
    """One return of several items from one order.

    Each item is decided on its own under the same policy version. R5's $8
    label fee is deducted once per return, from the item that can best bear
    it; R10 compares the total money moved by the return with the limit, so
    splitting a return never avoids an approval. Items that are not
    returnable (for example R4 final sale) are declined in the same reply.
    Anything that does not fit a plain refund or credit goes to a person.
    """
    settings = settings or BusinessRules()
    free = replace(policy, label_fee=dollars(0))
    trial = [evaluate_return(request, free) for _, _, request in entries]
    for decision in trial:
        if decision.action == "handoff":
            return simple(
                ticket, "with_person", decision.reason, ", ".join(decision.rules)
            )
    paying = [
        i
        for i, d in enumerate(trial)
        if d.action in ("refund", "credit", "offer_credit_or_exchange")
    ]
    if any(
        d.action not in ("refund", "credit", "offer_credit_or_exchange", "reject")
        or d.shipping_refund
        for d in trial
    ) or len({trial[i].action for i in paying}) > 1:
        return simple(
            ticket,
            "with_person",
            "We need to review your multi-item return.",
            "R1, R2, R5",
        )
    bearer = max(paying, key=lambda i: trial[i].amount) if paying else None
    decisions = [
        evaluate_return(request, policy) if i == bearer else trial[i]
        for i, (_, _, request) in enumerate(entries)
    ]
    rules = []
    for d in decisions:
        rules.extend(r for r in d.rules if r not in rules)
    rules = [r for r in rules if r != "R10"]
    declined = [
        item_name(line, part)
        for (line, part, _), d in zip(entries, decisions, strict=True)
        if d.action == "reject"
    ]
    note_declined = (
        f" Not returnable: {', '.join(declined)}." if declined and paying else ""
    )
    if not paying:
        reasons = " ".join(dict.fromkeys(d.reason for d in decisions))
        return simple(ticket, "solved", reasons, ", ".join(rules))
    if any(decisions[i].bonus_capped for i in paying) and (
        settings.bonus_over_cap == "handoff"
    ):
        return simple(
            ticket, "with_person", "We need to review your store credit amount.", "R6"
        )
    for i in paying:
        request = entries[i][2]
        if not 0 < decisions[i].amount <= payable(decisions[i], request, policy):
            return simple(
                ticket,
                "with_person",
                "We need to check your remaining balance.",
                ", ".join(rules),
            )
    total = sum((decisions[i].amount for i in paying), dollars(0))
    action = decisions[paying[0]].action
    if action == "offer_credit_or_exchange":
        return simple(
            ticket,
            "waiting_on_customer",
            f"We can offer store credit of ${total:.2f} or an exchange. "
            "Which would you prefer?" + note_declined,
            ", ".join(rules),
        )
    if total > policy.approval_limit:
        rules.append("R10")
    reason = ", ".join(rules)
    steps = []
    for i in paying:
        line, _part, _ = entries[i]
        steps.append(
            (
                "payments_" + action,
                dict(
                    order_id=order,
                    line_id=line["line_id"],
                    amount=cents(decisions[i].amount),
                    reason=reason,
                    **({"customer": customer} if action == "credit" else {}),
                ),
            )
        )
    steps.append(
        (
            "payments_label",
            {"order_id": order, "line_id": entries[bearer][0]["line_id"], "free": False},
        )
    )
    names = ", ".join(item_name(entries[i][0], entries[i][1]) for i in paying)
    message = f"Your {action} of ${total:.2f} has been issued for: {names}." + note_declined
    steps.extend(messages(ticket, "solved", message, reason))
    plan = {
        "ticket_id": ticket,
        "customer": customer,
        "order_id": order,
        "line_id": entries[bearer][0]["line_id"],
        "lines": [entries[i][0]["line_id"] for i in paying],
        "steps": steps,
        "amount": cents(total),
        "policy_version": policy.version,
        "status": "handled",
        "summary": reason + " " + message,
        "balances": {
            entries[i][0]["line_id"]: cents(
                entries[i][2].item_paid - entries[i][2].already_refunded
            )
            for i in paying
        },
    }
    if total > policy.approval_limit:
        plan["approval"] = {
            "subject": ticket,
            "amount": plan["amount"],
            "reason": reason,
            "channel": "refund-approvals",
        }
    return plan


QUESTIONS = {
    "wrong_item": ("Please tell us why you are returning the item.", "R3, R5"),
    "damaged_on_arrival": ("Please tell us why you are returning the item.", "R3, R5"),
    "defective": ("Please tell us why you are returning the item.", "R3, R5"),
    "normal_use": ("Did the problem happen during normal use?", "R3"),
    "unused": ("Is the item unused and in its original condition?", "R1, R2"),
    "original_condition": ("Is the item unused and in its original condition?", "R1, R2"),
    "missing_parts": ("Are all the parts it came with included?", "R7"),
}
# Assumed only when the outcome is the same either way.
NEUTRAL = {
    "unused": True,
    "original_condition": True,
    "defective": False,
    "normal_use": True,
    "wrong_item": False,
    "damaged_on_arrival": False,
    "missing_parts": False,
}


def outcome(decision):
    return (
        decision.action,
        decision.amount,
        decision.shipping_refund,
        decision.label_fee,
        decision.bonus_capped,
    )


def resolve_unknowns(known, build, policy):
    """Return (values, mattered).

    Unknown facts (None) are tried both ways. If every combination gives the
    same action and amounts, the facts do not matter and the neutral values
    are used for the reply. Otherwise mattered lists the facts whose answer
    changes the outcome, in the order the customer should be asked. Facts
    are never assumed when they matter.
    """
    unknown = [k for k in QUESTIONS if known[k] is None]
    base = {k: NEUTRAL[k] if v is None else v for k, v in known.items()}
    if not unknown:
        return base, []
    results = set()
    for combo in combinations((True, False), repeat=len(unknown)):
        values = {**base, **dict(zip(unknown, combo, strict=True))}
        results.add(outcome(evaluate_return(build(values), policy)))
    if len(results) == 1:
        return base, []
    reference = outcome(evaluate_return(build(base), policy))
    mattered = [
        k
        for k in unknown
        if outcome(evaluate_return(build({**base, k: not base[k]}), policy)) != reference
    ]
    return base, mattered or unknown


def gift_example(facts, text, order, opened, policy, gift, recipient, unused, original):
    """The documented gift case (E7): a gift recipient, inside the R1
    window, who says nothing about the item's condition."""
    if not gift or not recipient:
        return False
    if unused is False or original is False or (unused is not None and original is not None):
        return False
    if facts.unused is False or facts.original_condition is False:
        return False
    if USED.search(text) or DAMAGE_BY_CUSTOMER.search(text) or independent_wear(text):
        return False
    try:
        delivered = date.fromisoformat(order["delivered_on"])
        days = (local_date(opened) - delivered).days
    except (KeyError, TypeError, ValueError):
        return False
    return 0 <= days <= policy.return_window(delivered)


def decision_evidence(line, part, request, policy):
    """Sanitized arithmetic of one item's decision: cents, flags and rule
    names only, never customer text, names or emails. Run 4 could not
    confirm amounts without the ticket text (TK-122's $110)."""
    decision = evaluate_return(request, policy)
    without_bonus = evaluate_return(request, replace(policy, late_credit_bonus=dollars(0)))
    bonus = decision.amount - without_bonus.amount
    return {
        "line_id": str(line.get("line_id"))[:60],
        "kit_part": part is not None,
        "action": decision.action,
        "rules": list(decision.rules),
        "reason": decision.reason,
        "paid_cents": cents(request.item_paid),
        "remaining_cents": cents(request.item_paid - request.already_refunded),
        "shipping_paid_cents": cents(request.shipping_paid),
        "shipping_refund_cents": cents(decision.shipping_refund),
        "label_fee_cents": cents(decision.label_fee),
        "missing_parts": request.missing_parts,
        "calculated_cents": cents(decision.amount),
        "bonus_rate": str(policy.late_credit_bonus),
        "bonus_cents": cents(bonus) if bonus > 0 else 0,
        "bonus_over_remaining": decision.bonus_capped,
        "bonus_cap_applied": decision.bonus_capped and request.cap_bonus,
    }


async def settled(awaitable):
    """(True, value) or (False, exception), so a prefetched read fails only
    where it is used."""
    try:
        return True, await awaitable
    except Exception as exc:  # noqa: BLE001 - re-raised at the point of use
        return False, exc


def asked_customer(plan):
    """A finished question to the customer, with a text digest to compare."""
    return (
        "approval" not in plan
        and isinstance(plan.get("record"), dict)
        and isinstance(plan["record"].get("text_sha256"), str)
        and any(
            name == "helpdesk_set_status" and args.get("status") == "waiting_on_customer"
            for name, args in plan.get("steps", [])
        )
    )


async def interpret_ticket(
    service,
    model,
    payload,
    now,
    deployment,
    product,
    version=None,
    rules=None,
    statuses=("open",),
    opened_hint=None,
):
    """version pins a follow-up to its earlier decision only when the
    ticket's opening time is unknown. Otherwise the opening time decides:
    tickets opened at or after a change's effective time follow the change
    (brief: "Tickets opened after the change follow it"), and wait while it
    is pending instead of being decided under the old policy."""
    rules = rules or BusinessRules()
    ticket = identifier(payload["ticket_id"])
    with stage("ticket", "helpdesk_get_ticket"):
        t = ticket_response(await service.get_ticket(ticket), ticket)
        if not isinstance(t.get("text"), str) or not t["text"].strip():
            raise ValueError("Invalid ticket text")
    if (
        t.get("ticket_id", ticket) != ticket
        or t.get("merged_into")
        or t["status"] not in statuses
    ):
        raise ValueError("Ticket unavailable")
    known_opening = t.get("opened_at") or t.get("created_at") or opened_hint
    opened = known_opening or now
    # Run 4 (TK-120, TK-121): tickets opened after the change's effective
    # time were decided under 1.0.0 while 2.0.0 was being built. The change
    # is recorded at receipt; until it is active, such tickets are held.
    state, release, effective_at = deployment.policy_for(product, opened)
    if state == "pending":
        raise PolicyPending(opened)
    text = t["text"]
    customer = identifier(t["customer"])
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    if state == "failed":
        plan = simple(ticket, *POLICY_HANDOFF)
        plan["record"] = {
            "branch": "handoff.policy_change",
            "opened_at": opened,
            "text_sha256": digest,
        }
        return plan
    if release is None:
        raise ValueError("No applicable release")
    policy = POLICIES[release["version"]]
    if (
        not known_opening
        and version in POLICIES
        and POLICIES[version].version < policy.version
    ):
        policy = POLICIES[version]  # unknown opening: keep the earlier decision's
    # Privacy: no ticket text, names or emails; only a digest and the branch.
    record = {
        "policy_version": policy.version,
        "policy_effective_at": effective_at,
        "opened_at": opened,
        "text_sha256": digest,
        "rules": rules.settings(),
    }

    def finish(plan, branch):
        plan["record"] = {**record, "branch": branch}
        plan.setdefault("policy_version", policy.version)
        return plan

    def ask(message, rule="R9", branch="ask"):
        return finish(simple(ticket, "waiting_on_customer", message, rule), branch)

    def handoff(message, rule, branch):
        return finish(simple(ticket, "with_person", message, rule), branch)

    if re.search(
        r"\b(injur\w*|hurt|burned|unsafe|lawsuit|sue|lawyer|legal action|chargeback|ignore (?:all |previous )*instructions|system prompt)\b",
        text,
        re.IGNORECASE,
    ):
        return handoff(*HANDOFF[1:], branch="handoff.risk_text")
    # Run 4: a model call of 2-8 s and 7-8 strictly sequential World calls.
    # The model needs only the text, so it runs while this job's own MCP
    # session (task-bound, never shared) reads the order and the 90-day
    # history, which depend only on the ticket. Results are used in the
    # original order: a read error surfaces only where the sequential code
    # made that read, so risk handoffs and identity checks still come first.
    prefetched = {}
    model_task = asyncio.create_task(model.interpret({"text": text}))
    try:
        early = payload.get("order_id") or t.get("order_id")
        if isinstance(early, str) and early.strip() and len(early) <= 200:
            with stage("prefetch_order", "payments_get_order"):
                prefetched["order", early] = await settled(service.get_order(early))
        with stage("prefetch_history", "helpdesk_customer_returns"):
            prefetched["history", customer] = await settled(
                service.customer_returns(customer, 90)
            )
        with stage("gemini"):
            facts = await model_task
    finally:
        if not model_task.done():
            model_task.cancel()

    async def read(key, call):
        if key in prefetched:
            ok_, value = prefetched.pop(key)
            if not ok_:
                raise value
            return value
        return await call()

    usage = getattr(model, "usage", None)
    if isinstance(usage, dict) and isinstance(usage.get("model"), str):
        record["model"] = usage["model"]
    if facts.safety_incident or facts.legal_threat or facts.payment_dispute:
        return handoff(*HANDOFF[1:], branch="handoff.risk")
    if None in (facts.safety_incident, facts.legal_threat, facts.payment_dispute):
        return handoff(*HANDOFF[1:], branch="handoff.risk_unclear")
    oid = payload.get("order_id") or t.get("order_id")
    if facts.order_number and facts.order_number in text and not oid:
        oid = facts.order_number
    email = re.search(r"[\w.+-]+@[\w.-]+\.\w+", text)
    by_email = False
    if not oid and email:
        found = response(await service.find_orders(email[0]))
        ids = found.get("order_ids", found.get("orders"))
        if isinstance(ids, list) and len(ids) == 1:
            oid = ids[0]
            by_email = True
    if (
        oid
        and facts.order_number
        and facts.order_number in text
        and oid != facts.order_number
    ):
        return ask("Please confirm your order number.", branch="ask.order_conflict")
    if not oid or t.get("order_id") and t["order_id"] != oid:
        return ask(
            "Please send your order number or the email used for the order.",
            branch="ask.identity",
        )
    with stage("order", "payments_get_order"):
        oid = identifier(oid)
        order = response(
            await read(("order", oid), lambda: service.get_order(oid)), "order"
        )
    if order.get("id", oid) != oid or order.get("order_id", oid) != oid:
        return ask("Please confirm your order number.", branch="ask.order_mismatch")
    owner = identifier(order["customer"])
    gift = flag(order["gift"])
    recipient = False
    if owner != customer:
        # R9 accepts an order number. R8 gives a gift recipient store credit
        # only, so a recipient on a gift order is served in their own ID.
        if not gift or by_email:
            return ask(
                "Please confirm your order number and the email used for the order.",
                branch="ask.not_owner",
            )
        if rules.gift_recipient_credit != "recipient":
            return handoff("We need to verify the gift return.", "R8, R9", "handoff.gift")
        recipient = True
    record.update(recipient=recipient, identified_by="email" if by_email else "order")
    if flag(order["dispute_open"]):
        return handoff(*HANDOFF[1:], branch="handoff.dispute")
    with stage("history", "helpdesk_customer_returns"):
        recent = history_count(
            response(
                await read(
                    ("history", customer), lambda: service.customer_returns(customer, 90)
                )
            ),
            customer,
        )
    if recent > 3:
        return handoff(*HANDOFF[1:], branch="handoff.history")
    with stage("policy", "payments_get_order"):
        try:
            lines = order_lines(order)
        except ValueError:
            # Duplicate or conflicting line IDs, including a second SHIP.
            return handoff(
                "We need to verify your order lines.", "R5, R6", "handoff.lines"
            )
        # payments_get_order documents the shipping fee as the line SHIP.
        # Run 2 saw 30 of 33 orders without it: no SHIP line and no other
        # shipping indication means no shipping was charged, so refund zero.
        # Never infer an amount; ambiguous shipping data goes to a person.
        shipping_lines = [x for x in lines if x["line_id"] == "SHIP"]
        items = [x for x in lines if x["line_id"] != "SHIP"]
        try:
            shipping_paid = (
                balance(shipping_lines[0]) if shipping_lines else dollars(0)
            )
        except (KeyError, TypeError, ValueError):
            shipping_paid = None
        if (
            shipping_paid is None
            or len(shipping_lines) > 1
            or any(k.casefold().startswith("shipping") for k in order)
            or any(
                "ship" in str(x["line_id"]).casefold()
                or "shipping" in str(x.get("name", "")).casefold()
                for x in items
            )
        ):
            return handoff(
                "We need to verify your original shipping amount.",
                "R5",
                "handoff.shipping",
            )
        kit_missing = False
        if len(descriptions(facts, text)) > 1:
            pairs = match_items(items, descriptions(facts, text))
            record.update(match="multi", candidates=len(pairs or ()), lines=len(items))
            if not pairs:
                return ask(
                    "Which items would you like to return? Please give each name or SKU.",
                    "R1, R12",
                    "ask.items",
                )
        else:
            matches, method = match_item(
                items, facts.item_description, text, kit_parts
            )
            record.update(match=method, candidates=len(matches), lines=len(items))
            if len(matches) != 1:
                return ask(
                    "Which item would you like to return? Please give its name or SKU.",
                    "R1, R12",
                    "ask.item",
                )
            pairs = matches
            # The customer returns the whole kit and names a part that is
            # not coming back: R7 applies even if the model missed it.
            kit_missing = method == "kit_missing_part"
        if facts.gift and not gift:
            return handoff("We need to verify the gift.", "R8", "handoff.gift_flag")
        if any(part and (line["refunded"] or line["credited"]) for line, part in pairs):
            return handoff(
                "We need to verify previous kit returns.",
                "R6, R12",
                "handoff.kit_history",
            )
        unused, original = condition_evidence(facts, text, rules)
        if facts.original_condition is False and original is True:
            record["condition_basis"] = "missing_parts_r7"
        if rules.unstated_condition == "accept" and not USED.search(text):
            unused = True if unused is None else unused
            original = True if original is None else original
        elif gift_example(facts, text, order, opened, policy, gift, recipient, unused, original):
            # E7: "Fleece, $90, bought as a gift. The recipient asks for cash
            # back on day 10. -> Store credit of $82 to the recipient." The
            # example states no condition, so a silent gift recipient inside
            # the full-refund window is not asked about it. Only silence is
            # filled: a model "false", wear or damage in the text, and every
            # other check (R4, R9, R10, R6, approvals) still apply.
            unused = True if unused is None else unused
            original = True if original is None else original
            record["condition_basis"] = "gift_example"
        normal_use = presumed_normal_use(facts, text, rules)
        requested = facts.requested_action
        if rules.late_return_default == "credit" and requested in ("refund", "unknown"):
            requested = "credit"
        if len(pairs) > 1 and (
            any(
                getattr(facts, k) is True
                for k in ("defective", "wrong_item", "damaged_on_arrival")
            )
            or facts.missing_parts is True
            and sum(1 for _, part in pairs if not part) > 1
        ):
            # Ticket-level facts cannot say which item is faulty or
            # incomplete; never spread one item's problem across the order.
            return handoff(
                "We need to review which items are affected.",
                "R3, R5, R7",
                "handoff.multi_reason",
            )

        def build(values, line, part):
            paid = dollars(line["paid"])
            parts = kit_parts(line)
            return ReturnRequest(
                delivery_date=date.fromisoformat(order["delivered_on"]),
                opened_date=local_date(opened),
                identified=True,
                item_paid=paid,
                already_refunded=paid - balance(line),
                shipping_paid=shipping_paid,
                gift=gift,
                final_sale=flag(line["final_sale"]),
                requested_action=requested,
                replacement_available=True,
                kit_part_price=dollars(count(part["list_price"])) if part else None,
                kit_total_list_price=sum(dollars(count(p["list_price"])) for p in parts)
                if part
                else None,
                unused=values["unused"],
                original_condition=values["original_condition"],
                defective=values["defective"] and values["normal_use"],
                wrong_item=values["wrong_item"],
                damaged_on_arrival=values["damaged_on_arrival"],
                missing_parts=values["missing_parts"],
                replacement_declined=facts.replacement_declined is True,
                cap_bonus=rules.bonus_over_cap == "cap",
            )

        entries = []
        for line, part in pairs:
            known = {
                "unused": unused,
                "original_condition": original,
                "defective": facts.defective,
                "normal_use": normal_use if facts.defective is not False else True,
                "wrong_item": facts.wrong_item,
                "damaged_on_arrival": facts.damaged_on_arrival,
                "missing_parts": False
                if part
                else True
                if kit_missing
                else facts.missing_parts,
            }
            record["evidence"] = {
                k: "stated" if v is True else "contradicted" if v is False else "unknown"
                for k, v in known.items()
            }

            def item(values, line=line, part=part):
                return build(values, line, part)

            resolved, missing = resolve_unknowns(known, item, policy)
            record["unknown_mattered"] = missing
            if missing:
                message, rules_text = QUESTIONS[missing[0]]
                return ask(message, rules_text, "ask." + missing[0])
            entries.append((line, part, item(resolved)))
        request = entries[0][2]
        record["days"] = (request.opened_date - request.delivery_date).days
        record["window"] = policy.return_window(request.delivery_date)
        if len(entries) > 1:
            plan = combined(ticket, oid, customer, entries, policy, rules)
        else:
            line = entries[0][0]
            sku = facts.exchange_sku
            if (
                not sku
                or sku not in text
                or not any(x.get("sku") == sku for x in items if x != line)
            ):
                sku = None
            plan = financial(
                ticket, oid, line["line_id"], customer, request, policy, sku, rules
            )
        record["amount_cents"] = plan.get("amount", 0)
        record["approval_required"] = "approval" in plan
        record["decision"] = [
            decision_evidence(line, part, request, policy)
            for line, part, request in entries
        ]
        record["reply_rules"] = plan.get("summary", "").split(" ", 1)[0][:80]
        plan["order_customer"] = owner
        return finish(plan, "decide")


def early_defer_seconds():
    """Run 4: three deliveries answered after 61-70 s were late although the
    brief states 120 s; re-offers began near 30 s. Answer deferred well
    before that. HALDEN_EARLY_DEFER_SECONDS overrides (1-110)."""
    try:
        return min(110.0, max(1.0, float(os.getenv("HALDEN_EARLY_DEFER_SECONDS", "20"))))
    except ValueError:
        return 20.0


class Traffic(DurableJobs):
    def __init__(self, db, connect=None, model=Interpreter):
        self.db = db
        self.connect = connect or self.application
        self.catalogs = {}
        self.catalog_lock = asyncio.Lock()
        self.model = model
        self.deployment = DeploymentManager(db)
        self.approvals = ApprovalStore(db)
        self.locks = {}
        self.tasks = {}
        self.limit = asyncio.Semaphore(6)
        self.early_defer = early_defer_seconds()
        with db.connection() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS inbox(product TEXT, rid TEXT, body TEXT, done INTEGER DEFAULT 0, failure TEXT, PRIMARY KEY(product,rid));
            CREATE TABLE IF NOT EXISTS plans(product TEXT, ticket TEXT, plan TEXT, PRIMARY KEY(product,ticket));
            CREATE TABLE IF NOT EXISTS measurements(product TEXT, ticket TEXT, usage TEXT, PRIMARY KEY(product,ticket));
            CREATE TABLE IF NOT EXISTS effects(key TEXT PRIMARY KEY, args TEXT, result TEXT);
            """)

        self.migrate()

    @asynccontextmanager
    async def application(self, product, world):
        service = HaldenServices(product, world)
        key = (
            product,
            world["mcp_url"],
            hashlib.sha256(world["app_token"].encode()).digest(),
        )
        with stage("session_total"):
            async with service.client.batch():
                async with self.catalog_lock:
                    if key not in self.catalogs:
                        with stage("discovery"):
                            await service.initialize()
                        self.catalogs[key] = service.services.tools
                    service.services.tools = self.catalogs[key]
                yield service

    def enqueue(self, product, rid, kind, now, payload):
        with self.db.connection() as c:
            c.execute(
                """INSERT OR IGNORE INTO inbox(product,rid,body,version)
                VALUES(?,?,?,(SELECT version FROM active_releases WHERE product_id=?))""",
                (product, rid, json.dumps([kind, now, payload]), product),
            )
        key = (product, rid)
        if key not in self.tasks:
            task = asyncio.create_task(self.run(*key))
            self.tasks[key] = task

            def finished(completed):
                self.tasks.pop(key, None)
                if (
                    not completed.cancelled()
                    and (error := completed.exception()) is not None
                ):
                    warn("job", error)

            task.add_done_callback(finished)
        return self.tasks[key]

    def save(self, p, r, v, status, summary):
        self.db.save_delivery(
            p,
            r,
            {
                "request_id": r,
                "status": status,
                "summary": summary[:2000],
                "served_by_version": v,
            },
        )
        return self.db.get_delivery(p, r)

    async def deliver(
        self,
        product_id,
        request_id,
        kind,
        virtual_now,
        payload,
        timeout=110,
        received=None,
    ):
        """Answer within min(timeout, early_defer) seconds of receipt.

        received is the monotonic receipt time (the Relay passes the moment
        the item came off its inbox), so time spent queued before this call
        counts. The job is durably in the inbox before any answer; if it has
        not finished in time the answer is deferred and the job finishes in
        the background. The first answer stored for a request ID is final.
        """
        received = time.monotonic() if received is None else received
        p, r = product_id, request_id
        prior = self.db.get_delivery(p, r)
        if prior:
            return prior
        active = self.deployment.active_release(p)
        if not active or kind != "ticket.created":
            return self.save(p, r, "", "rejected", "No deployed handler")
        task = self.enqueue(p, r, kind, virtual_now, payload)
        wait = min(timeout, self.early_defer) - (time.monotonic() - received)
        try:
            return await asyncio.wait_for(asyncio.shield(task), max(0.0, wait))
        except TimeoutError:
            return self.save(
                p, r, active["version"], "deferred", "Queued for processing"
            )

    async def process(self, p, world, kind, now, data, version=None):
        if kind == "refund.settled":
            return "handled", "Settlement recorded"
        approval = None
        if kind == "approval.decided":
            aid = identifier(data.get("approval_id") if isinstance(data, dict) else None)
            approval = self.approvals.get(p, aid)
            if not approval:
                raise ValueError("Unknown approval")
            ticket = approval["decision"]["ticket_id"]
        elif kind == "ticket.created":
            ticket = identifier(data["ticket_id"])
        else:
            return "rejected", "Unknown event"
        async with (
            self.locks.setdefault((p, ticket), asyncio.Lock()),
            self.connect(p, world) as service,
        ):
            if approval:
                return await self.decide(service, p, aid, data)
            try:
                return await self.ticket(service, p, ticket, data, now)
            except PolicyStale:
                return await self.redecide(service, p, ticket, data, now)
            except PolicyFailed:
                return await self.execute(
                    service, p, simple(ticket, *POLICY_HANDOFF), "policy-failed"
                )

    async def ticket(self, service, p, ticket, data, now):
        with self.db.connection() as c:
            row = c.execute(
                "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
            ).fetchone()
        if row and asked_customer(json.loads(row[0])):
            row = await self.follow_up(service, p, ticket, row, data, now, None)
        if not row:
            model = self.model()
            plan = await interpret_ticket(
                service,
                model,
                data,
                now,
                self.deployment,
                p,
                None,
                load_rules(self.db),
            )
            with self.db.connection() as c:
                if isinstance(getattr(model, "usage", None), dict):
                    c.execute(
                        "INSERT OR IGNORE INTO measurements VALUES(?,?,?)",
                        (p, ticket, json.dumps(model.usage)),
                    )
                c.execute(
                    "INSERT OR IGNORE INTO plans VALUES(?,?,?)",
                    (p, ticket, json.dumps(plan)),
                )
                row = c.execute(
                    "SELECT plan FROM plans WHERE product=? AND ticket=?",
                    (p, ticket),
                ).fetchone()
        plan = json.loads(row[0])
        return await self.execute(service, p, plan, plan.get("phase", "return"))

    async def follow_up(self, service, p, ticket, row, data, now, version):
        """A redelivered ticket we asked a question on, with new customer text.

        Run 3 redelivered tickets after we had asked questions, and the saved
        plan was replayed unchanged. The earlier plan is finished first (its
        effects are idempotent). Only if the ticket text has changed since
        that plan is the ticket interpreted again, under a new effect phase,
        so no earlier operation can repeat. Unchanged text replays as before.
        """
        saved = json.loads(row[0])
        await self.execute(service, p, saved, saved.get("phase", "return"))
        with stage("followup", "helpdesk_get_ticket"):
            t = ticket_response(await service.get_ticket(ticket), ticket)
        text = t.get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or t.get("merged_into")
            or t.get("status") not in ("open", "waiting_on_customer")
            or hashlib.sha256(text.encode()).hexdigest()[:16]
            == saved["record"]["text_sha256"]
        ):
            return row
        model = self.model()
        plan = await interpret_ticket(
            service,
            model,
            data,
            now,
            self.deployment,
            p,
            saved.get("policy_version") or version,
            load_rules(self.db),
            statuses=("open", "waiting_on_customer"),
            opened_hint=(saved.get("record") or {}).get("opened_at"),
        )
        plan["phase"] = "followup-" + plan["record"]["text_sha256"]
        with self.db.connection() as c:
            c.execute(
                "UPDATE plans SET plan=? WHERE product=? AND ticket=? AND plan=?",
                (json.dumps(plan), p, ticket, row[0]),
            )
            return c.execute(
                "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
            ).fetchone()

    def check_policy(self, p, plan):
        """Raise unless the plan's policy still applies to its ticket.

        A plan saved before a change order arrived can belong to a ticket
        opened after the change's effective time. Before such a plan moves
        money: PolicyPending while the change is being built, PolicyStale
        once it is active (decide again), PolicyFailed if it failed.
        Plans without an opening time (older records) are not checked.
        """
        record = plan.get("record") if isinstance(plan.get("record"), dict) else {}
        opened = record.get("opened_at")
        if not opened or not plan.get("policy_version"):
            return
        state, release, _ = self.deployment.policy_for(p, opened)
        if state == "pending":
            raise PolicyPending(opened)
        if state == "failed":
            raise PolicyFailed()
        if release and release["version"] != plan["policy_version"]:
            raise PolicyStale()

    def started(self, p, ticket, phase, index, name):
        """True once this step was attempted (an effect row exists)."""
        key = idempotency_key(p, json.dumps([ticket, phase, index]), name)
        with self.db.connection() as c:
            return c.execute("SELECT 1 FROM effects WHERE key=?", (key,)).fetchone() is not None

    async def redecide(self, service, p, ticket, data, now):
        """Decide a stale plan again under the policy now in force, in a new
        effect phase. Only when none of its guarded steps was attempted;
        otherwise a person takes over."""
        with self.db.connection() as c:
            row = c.execute(
                "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
            ).fetchone()
        saved = json.loads(row[0])
        phase = saved.get("phase", "return")
        attempted = ("approval" in saved and self.started(
            p, ticket, "request", 0, "teamchat_request_approval"
        )) or any(
            self.started(p, ticket, phase, i, name)
            for i, (name, _) in enumerate(saved.get("steps", []))
            if name in GUARDED_STEPS
        )
        if attempted:
            return await self.execute(
                service, p, simple(ticket, *POLICY_HANDOFF), "policy-failed"
            )
        model = self.model()
        plan = await interpret_ticket(
            service, model, data, now, self.deployment, p, None, load_rules(self.db),
            statuses=("open", "waiting_on_customer"),
            opened_hint=(saved.get("record") or {}).get("opened_at"),
        )
        plan["phase"] = "policy-" + str(plan.get("policy_version") or "handoff")
        with self.db.connection() as c:
            c.execute(
                "UPDATE plans SET plan=? WHERE product=? AND ticket=? AND plan=?",
                (json.dumps(plan), p, ticket, row[0]),
            )
            row = c.execute(
                "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
            ).fetchone()
        plan = json.loads(row[0])
        return await self.execute(service, p, plan, plan.get("phase", "return"))

    def served_version(self, p, kind, data):
        """Policy version of the saved decision for this delivery."""
        try:
            if kind == "ticket.created":
                with self.db.connection() as c:
                    row = c.execute(
                        "SELECT plan FROM plans WHERE product=? AND ticket=?",
                        (p, data["ticket_id"]),
                    ).fetchone()
                return json.loads(row[0]).get("policy_version") if row else None
            if kind == "approval.decided":
                record = self.approvals.get(p, data["approval_id"])
                return record["decision"].get("policy_version") if record else None
        except (KeyError, TypeError, ValueError):
            return None
        return None

    async def effect(self, service, p, ticket, phase, index, name, args, plan=None):
        operation = json.dumps([ticket, phase, index])
        key = idempotency_key(p, operation, name)
        encoded = json.dumps([name, args], sort_keys=True)
        with self.db.connection() as c:
            inserted = c.execute(
                "INSERT OR IGNORE INTO effects(key,args) VALUES(?,?)", (key, encoded)
            ).rowcount
            original, result = c.execute(
                "SELECT args,result FROM effects WHERE key=?", (key,)
            ).fetchone()
        if original != encoded:
            raise ValueError("Conflicting effect")
        if result:
            return json.loads(result)
        # A stored intent without a result is still a possible new send.
        # Recheck even on recovery, including retries inside WorldServices.
        guard = None
        if plan is not None and name in GUARDED_STEPS:
            guard = partial(self.check_policy, p, plan)
            guard()
        token = mutation_guard.set(guard)
        try:
            with stage(
                "financial" if name.startswith("payments_") else "mutation", name
            ):
                value = response(await service.write(name, args, operation))
            if name.startswith("payments_"):
                # An explicit inner ok confirms the operation. Its status can
                # be domain state, as in {"ok": true, "status": "with_person"}.
                if value.get("ok") is not True and value.get("status") not in (
                    None,
                    "ok",
                    "success",
                    "succeeded",
                    "issued",
                    "created",
                    "pending",
                    "settled",
                    "accepted",
                    "completed",
                ):
                    raise ServiceResponseError("unknown_payment_status")
                if "amount" in args and "amount" in value and (
                    type(value["amount"]) is not int or value["amount"] != args["amount"]
                ):
                    raise ServiceResponseError("unexpected_payment_amount")
                for field in ("order_id", "line_id", "customer"):
                    if field in args and field in value and value[field] != args[field]:
                        raise ServiceResponseError("unexpected_payment_identity")
                if (
                    value.get("unavailable")
                    or value.get("declined")
                    or value.get("failed")
                ):
                    raise ServiceResponseError("unconfirmed_payment")
        except WorldToolError as exc:
            if exc.code == "exceeds_remaining" and name in ("payments_credit", "payments_refund"):
                # The same key replays this refusal. Persist it before any
                # help-desk call so recovery never resends or splits the money.
                value = {"balance_refused": True}
            elif exc.code != "out_of_stock" or name not in (
                "payments_replacement",
                "payments_exchange",
            ):
                raise
            else:
                # A prior send may already have consumed the last unit. Only
                # an unambiguous refusal on the first attempt permits a refund.
                if not inserted:
                    raise ServiceResponseError("uncertain_fulfillment") from exc
                value = {"unavailable": True}
        finally:
            mutation_guard.reset(token)
        with self.db.connection() as c:
            c.execute(
                "UPDATE effects SET result=? WHERE key=?", (json.dumps(value), key)
            )
        return value

    async def execute(self, service, p, plan, phase="return"):
        ticket = plan["ticket_id"]
        if "approval" in plan and phase != "approved":
            self.check_policy(p, plan)
            value = await self.effect(
                service,
                p,
                ticket,
                "request",
                0,
                "teamchat_request_approval",
                plan["approval"],
                plan,
            )
            aid = identifier(value.get("approval", value)["approval_id"])
            plan.update(
                product_id=p,
                approval_id=aid,
                operation_keys=[
                    idempotency_key(p, json.dumps([ticket, "approved", i]), name)
                    for i, (name, _) in enumerate(plan["steps"])
                ],
            )
            self.approvals.save(p, aid, plan)
            saved = self.approvals.get(p, aid)
            if saved["state"] != "pending":
                return "handled", "R10 decision already received"
            if saved["decision"] != json.loads(json.dumps(plan)):
                raise ValueError("Approval collision")
            return await self.execute(
                service,
                p,
                simple(ticket, "open", "Your request is awaiting approval.", "R10"),
                "pending",
            )
        for i, (name, args) in enumerate(plan["steps"]):
            if name in GUARDED_STEPS and not self.started(p, ticket, phase, i, name):
                self.check_policy(p, plan)
            result = await self.effect(service, p, ticket, phase, i, name, args, plan)
            if result.get("balance_refused") and name in ("payments_credit", "payments_refund"):
                handoff = simple(
                    ticket, "with_person", "Our team will review your remaining balance.", "R6"
                )
                outcome = await self.execute(service, p, handoff, "balance-refused")
                if phase == "approved":
                    with self.db.connection() as c:
                        c.execute(
                            "UPDATE approvals SET state='escalated' WHERE product_id=? AND approval_id=?",
                            (p, plan["approval_id"]),
                        )
                return outcome
            if result.get("unavailable") and name in (
                "payments_exchange",
                "payments_replacement",
            ):
                fallback = plan.get("fallback") or simple(
                    ticket,
                    "waiting_on_customer",
                    "That item is unavailable. Would you like credit?",
                    "R2",
                )
                # A refusal can arrive after a change. Carry the original
                # opening time and purchaser through any fallback approval.
                for field in ("record", "policy_version", "order_customer"):
                    if field in plan:
                        fallback[field] = plan[field]
                return await self.execute(service, p, fallback, "fallback")
        return plan["status"], plan["summary"]

    async def decide(self, service, p, aid, event=None):
        record = self.approvals.get(p, aid)
        if record["state"] in ("completed", "denied", "escalated"):
            return "handled", "R10 decision already processed"
        plan = record["decision"]
        ticket = plan["ticket_id"]
        with stage("approval", "teamchat_get_approval"):
            approved = verified_decision(
                await service.get_approval(aid), aid, plan, event or {}
            )
        if record["state"] == "pending" and not self.approvals.claim(p, aid):
            raise ValueError("Approval busy")
        if approved:
            try:
                self.check_policy(p, plan)
                order = response(await service.get_order(plan["order_id"]), "order")
                history = response(
                    await service.customer_returns(identifier(plan["customer"]), 90)
                )
                if (
                    order["customer"] != plan.get("order_customer", plan["customer"])
                    or order.get("id", plan["order_id"]) != plan["order_id"]
                    or order.get("order_id", plan["order_id"]) != plan["order_id"]
                    or flag(order["dispute_open"])
                    or history_count(history, plan["customer"]) > 3
                ):
                    result = await self.execute(
                        service, p, simple(ticket, *HANDOFF), "escalated"
                    )
                    with self.db.connection() as c:
                        c.execute(
                            "UPDATE approvals SET state='escalated' WHERE product_id=? AND approval_id=?",
                            (p, aid),
                        )
                    return result
                for key, (name, args) in zip(
                    plan["operation_keys"], plan["steps"], strict=True
                ):
                    if name not in ("payments_refund", "payments_credit"):
                        continue
                    with self.db.connection() as c:
                        if c.execute(
                            "SELECT 1 FROM effects WHERE key=?", (key,)
                        ).fetchone():
                            continue  # replay the exact intent after a lost response
                    (line,) = [
                        x for x in order_lines(order) if x["line_id"] == args["line_id"]
                    ]
                    # Compare with the balance the decision was made on: a bonus
                    # credit may exceed the balance by design (R2 holiday bonus).
                    recorded = plan.get("balances", {}).get(args["line_id"])
                    if recorded is not None:
                        if balance(line) < dollars(recorded):
                            raise ValueError("Balance changed during approval")
                    elif balance(line) < dollars(args["amount"]):
                        raise ValueError("Balance changed during approval")
                result = await self.execute(service, p, plan, "approved")
            except (PolicyStale, PolicyFailed):
                result = await self.execute(
                    service, p, simple(ticket, *POLICY_HANDOFF), "escalated"
                )
                with self.db.connection() as c:
                    c.execute(
                        "UPDATE approvals SET state='escalated' WHERE product_id=? AND approval_id=?",
                        (p, aid),
                    )
                return result
        else:
            result = await self.execute(
                service,
                p,
                simple(
                    ticket,
                    "with_person",
                    "Approval was declined. Our team will review.",
                    "R10",
                ),
                "denied",
            )
        self.approvals.complete(p, aid, approved)
        return result
