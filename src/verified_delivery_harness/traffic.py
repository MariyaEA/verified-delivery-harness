"""Durable, single-listener Halden traffic processor."""

import asyncio
import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime
from itertools import product as combinations
from zoneinfo import ZoneInfo

from .approvals import ApprovalStore
from .business_rules import BusinessRules
from .business_rules import load as load_rules
from .deployment import DeploymentManager
from .diagnostics import note, stage, warn
from .facts import USED, condition_evidence, presumed_normal_use
from .halden import ReturnRequest, evaluate_return
from .halden_services import HaldenServices
from .halden_services import from_minor_units as dollars
from .halden_services import to_minor_units as cents
from .interpreter import Interpreter
from .jobs import DurableJobs
from .matching import match_item
from .mold import BASE_POLICY, HOLIDAY_POLICY
from .services import ServiceResponseError, idempotency_key, unwrap_response
from .world_client import WorldToolError, error_code

POLICIES = {p.version: p for p in (BASE_POLICY, HOLIDAY_POLICY)}
HANDOFF = ("with_person", "A specialist will review your request.", "R11")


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


def financial(ticket, order, line, customer, request, policy, sku=None, settings=None):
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
            "Would you prefer store credit or an exchange?",
            rules,
        )
    if (
        action in ("offer_replacement", "exchange")
        and decision.shipping_refund > policy.approval_limit
    ):
        return simple(
            ticket, "with_person", "We need to review the shipping amount.", "R5, R10"
        )
    if action == "exchange" and not sku:
        return simple(
            ticket,
            "waiting_on_customer",
            "Which replacement SKU would you like?",
            rules,
        )
    ship = decision.shipping_refund
    item = decision.amount - ship if action in ("credit", "refund") else dollars(0)
    if (
        action in ("credit", "refund")
        and not 0 < item <= request.item_paid - request.already_refunded
    ):
        return simple(
            ticket, "with_person", "We need to check your remaining balance.", rules
        )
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
        message = f"Your {action} of ${item:.2f} has been issued."
    elif action == "offer_replacement":
        steps.append(("payments_replacement", base))
        plan["fallback"] = financial(
            ticket,
            order,
            line,
            customer,
            replace(request, replacement_available=False),
            policy,
            settings=settings,
        )
        message = "Your replacement has been arranged."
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
        message += f" Shipping of ${ship:.2f} is included separately."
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
):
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
    opened = t.get("opened_at") or t.get("created_at") or now
    release = deployment.release_for_ticket(product, opened)
    # The receipt version is an upper bound, even if activation occurs
    # during a slow read or between attempts. Older opening dates still win.
    if release is None:
        raise ValueError("No applicable release")
    policy = (
        BASE_POLICY if version == BASE_POLICY.version else POLICIES[release["version"]]
    )
    text = t["text"]
    customer = identifier(t["customer"])
    # Privacy: no ticket text, names or emails; only a digest and the branch.
    record = {
        "policy_version": policy.version,
        "text_sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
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
    with stage("gemini"):
        facts = await model.interpret({"text": text})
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
        order = response(await service.get_order(identifier(oid)), "order")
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
            response(await service.customer_returns(customer, 90)), customer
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
        matches, method = match_item(items, facts.item_description, text, kit_parts)
        record.update(match=method, candidates=len(matches), lines=len(items))
        if len(matches) != 1:
            return ask(
                "Which item would you like to return? Please give its name or SKU.",
                "R1, R12",
                "ask.item",
            )
        line, part = matches[0]
        remaining = balance(line)
        if facts.gift and not gift:
            return handoff("We need to verify the gift.", "R8", "handoff.gift_flag")
        if part and (line["refunded"] or line["credited"]):
            return handoff(
                "We need to verify previous kit returns.",
                "R6, R12",
                "handoff.kit_history",
            )
        paid = dollars(line["paid"])
        parts = kit_parts(line)
        final_sale = flag(line["final_sale"])
        unused, original = condition_evidence(facts, text, rules)
        if rules.unstated_condition == "accept" and not USED.search(text):
            unused = True if unused is None else unused
            original = True if original is None else original
        normal_use = presumed_normal_use(facts, text, rules)
        requested = facts.requested_action
        if rules.late_return_default == "credit" and requested in ("refund", "unknown"):
            requested = "credit"
        known = {
            "unused": unused,
            "original_condition": original,
            "defective": facts.defective,
            "normal_use": normal_use if facts.defective is not False else True,
            "wrong_item": facts.wrong_item,
            "damaged_on_arrival": facts.damaged_on_arrival,
            "missing_parts": False if part else facts.missing_parts,
        }
        record["evidence"] = {
            k: "stated" if v is True else "contradicted" if v is False else "unknown"
            for k, v in known.items()
        }

        def build(values):
            return ReturnRequest(
                delivery_date=date.fromisoformat(order["delivered_on"]),
                opened_date=local_date(opened),
                identified=True,
                item_paid=paid,
                already_refunded=paid - remaining,
                shipping_paid=shipping_paid,
                gift=gift,
                final_sale=final_sale,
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
            )

        resolved, missing = resolve_unknowns(known, build, policy)
        record["unknown_mattered"] = missing
        if missing:
            message, rules_text = QUESTIONS[missing[0]]
            return ask(message, rules_text, "ask." + missing[0])
        request = build(resolved)
        record["days"] = (request.opened_date - request.delivery_date).days
        record["window"] = policy.return_window(request.delivery_date)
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
        plan["order_customer"] = owner
        return finish(plan, "decide")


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
        self, product_id, request_id, kind, virtual_now, payload, timeout=110
    ):
        p, r = product_id, request_id
        prior = self.db.get_delivery(p, r)
        if prior:
            return prior
        active = self.deployment.active_release(p)
        if not active or kind != "ticket.created":
            return self.save(p, r, "", "rejected", "No deployed handler")
        task = self.enqueue(p, r, kind, virtual_now, payload)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout)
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
            with self.db.connection() as c:
                row = c.execute(
                    "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
                ).fetchone()
            if row and asked_customer(json.loads(row[0])):
                row = await self.follow_up(service, p, ticket, row, data, now, version)
            if not row:
                model = self.model()
                plan = await interpret_ticket(
                    service,
                    model,
                    data,
                    now,
                    self.deployment,
                    p,
                    version,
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

    async def effect(self, service, p, ticket, phase, index, name, args):
        operation = json.dumps([ticket, phase, index])
        key = idempotency_key(p, operation, name)
        encoded = json.dumps([name, args], sort_keys=True)
        with self.db.connection() as c:
            c.execute(
                "INSERT OR IGNORE INTO effects(key,args) VALUES(?,?)", (key, encoded)
            )
            original, result = c.execute(
                "SELECT args,result FROM effects WHERE key=?", (key,)
            ).fetchone()
        if original != encoded:
            raise ValueError("Conflicting effect")
        if result:
            return json.loads(result)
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
            if exc.code != "out_of_stock" or name not in (
                "payments_replacement",
                "payments_exchange",
            ):
                raise
            value = {"unavailable": True}
        with self.db.connection() as c:
            c.execute(
                "UPDATE effects SET result=? WHERE key=?", (json.dumps(value), key)
            )
        return value

    async def execute(self, service, p, plan, phase="return"):
        ticket = plan["ticket_id"]
        if "approval" in plan and phase != "approved":
            value = await self.effect(
                service,
                p,
                ticket,
                "request",
                0,
                "teamchat_request_approval",
                plan["approval"],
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
            result = await self.effect(service, p, ticket, phase, i, name, args)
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
                if balance(line) < dollars(args["amount"]):
                    raise ValueError("Balance changed during approval")
            result = await self.execute(service, p, plan, "approved")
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
