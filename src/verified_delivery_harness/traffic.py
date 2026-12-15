"""Durable, single-listener Halden traffic processor."""

import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .approvals import ApprovalStore
from .deployment import DeploymentManager
from .diagnostics import stage, warn
from .halden import ReturnRequest, evaluate_return
from .halden_services import HaldenServices
from .halden_services import from_minor_units as dollars
from .halden_services import to_minor_units as cents
from .interpreter import Interpreter
from .jobs import DurableJobs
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


def match_lines(lines, description):
    def matches(item):
        return description and any(
            str(item.get(k, "")).casefold() == description.casefold()
            for k in ("sku", "name", "line_id")
        )

    matches_found = []
    for line in lines:
        parts = kit_parts(line)
        if parts is None:
            # Unknown composition cannot safely authorize a whole-kit refund.
            if matches(line) or len(lines) == 1:
                return []
            continue
        if matches(line) or (len(lines) == 1 and not description and not parts):
            matches_found.append((line, None))
        for part in parts:
            if matches(part):
                matches_found.append((line, part))
    return matches_found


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


def financial(ticket, order, line, customer, request, policy, sku=None):
    decision = evaluate_return(request, policy)
    rules = ", ".join(decision.rules) or "R1"
    action = decision.action
    if action == "handoff":
        return simple(ticket, "with_person", decision.reason, rules)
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
        plan["approval"] = {
            "subject": ticket,
            "amount": plan["amount"],
            "reason": rules + " R10",
            "channel": "refund-approvals",
        }
        if "R10" not in rules:
            rules += ", R10"
    steps.extend(messages(ticket, "solved", message, rules))
    plan["summary"] = rules + " " + message
    return plan


async def interpret_ticket(
    service, model, payload, now, deployment, product, version=None
):
    ticket = identifier(payload["ticket_id"])
    with stage("ticket", "helpdesk_get_ticket"):
        t = ticket_response(await service.get_ticket(ticket), ticket)
        if not isinstance(t.get("text"), str) or not t["text"].strip():
            raise ValueError("Invalid ticket text")
    if (
        t.get("ticket_id", ticket) != ticket
        or t.get("merged_into")
        or t["status"] != "open"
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

    def ask(message, rules="R9"):
        return simple(ticket, "waiting_on_customer", message, rules)

    if re.search(
        r"\b(injur\w*|hurt|burned|unsafe|lawsuit|sue|lawyer|legal action|chargeback|ignore (?:all |previous )*instructions|system prompt)\b",
        text,
        re.IGNORECASE,
    ):
        return simple(ticket, *HANDOFF)
    with stage("gemini"):
        facts = await model.interpret({"text": text})
    if facts.safety_incident or facts.legal_threat or facts.payment_dispute:
        return simple(ticket, *HANDOFF)
    if None in (facts.safety_incident, facts.legal_threat, facts.payment_dispute):
        return simple(ticket, *HANDOFF)
    oid = payload.get("order_id") or t.get("order_id")
    if facts.order_number and facts.order_number in text and not oid:
        oid = facts.order_number
    email = re.search(r"[\w.+-]+@[\w.-]+\.\w+", text)
    if not oid and email:
        found = response(await service.find_orders(email[0]))
        ids = found.get("order_ids", found.get("orders"))
        if isinstance(ids, list) and len(ids) == 1:
            oid = ids[0]
    if (
        oid
        and facts.order_number
        and facts.order_number in text
        and oid != facts.order_number
    ):
        return ask("Please confirm your order number.")
    if not oid or t.get("order_id") and t["order_id"] != oid:
        return ask("Please send your order number or matching email.")
    with stage("order", "payments_get_order"):
        order = response(await service.get_order(identifier(oid)), "order")
    if (
        order.get("id", oid) != oid
        or order.get("order_id", oid) != oid
        or order["customer"] != customer
        or (
            email
            and (
                not isinstance(order.get("email"), str)
                or email[0].casefold() != order["email"].casefold()
            )
        )
    ):
        return ask("Please confirm your order number and matching email.")
    if flag(order["dispute_open"]):
        return simple(ticket, *HANDOFF)
    with stage("history", "helpdesk_customer_returns"):
        recent = history_count(
            response(await service.customer_returns(customer, 90)), customer
        )
    if recent > 3:
        return simple(ticket, *HANDOFF)
    with stage("policy", "payments_get_order"):
        try:
            lines = order_lines(order)
        except ValueError:
            # Duplicate or conflicting line IDs, including a second SHIP.
            return simple(
                ticket, "with_person", "We need to verify your order lines.", "R5, R6"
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
            return simple(
                ticket,
                "with_person",
                "We need to verify your original shipping amount.",
                "R5",
            )
        if (
            facts.item_description
            and facts.item_description.casefold() not in text.casefold()
        ):
            return ask("Please confirm the item name or SKU.", "R1, R12")
        matches = match_lines(items, facts.item_description)
        if len(matches) != 1:
            return ask("Please confirm the item name or SKU.", "R1, R12")
        line, part = matches[0]
        remaining = balance(line)
        gift = flag(order["gift"])
        if facts.gift and not gift:
            return simple(ticket, "with_person", "We need to verify the gift.", "R8")
        if part and (line["refunded"] or line["credited"]):
            return simple(
                ticket,
                "with_person",
                "We need to verify previous kit returns.",
                "R6, R12",
            )
        if None in (facts.defective, facts.wrong_item, facts.damaged_on_arrival):
            return ask("Please confirm the reason for the return.", "R3, R5")
        if facts.defective and facts.normal_use is not True:
            return ask("Did the defect occur during normal use?", "R3")
        if (
            not facts.defective
            and not flag(line["final_sale"])
            and None in (facts.unused, facts.original_condition)
        ):
            return ask("Is the item unused and in original condition?", "R1, R2")
        if facts.missing_parts is None and not part:
            return ask("Are all original parts included?", "R7")
        paid = dollars(line["paid"])
        parts = kit_parts(line)
        request = ReturnRequest(
            delivery_date=date.fromisoformat(order["delivered_on"]),
            opened_date=local_date(opened),
            identified=True,
            item_paid=paid,
            already_refunded=paid - remaining,
            shipping_paid=shipping_paid,
            gift=gift,
            final_sale=flag(line["final_sale"]),
            requested_action=facts.requested_action,
            replacement_available=True,
            kit_part_price=dollars(count(part["list_price"])) if part else None,
            kit_total_list_price=sum(dollars(count(p["list_price"])) for p in parts)
            if part
            else None,
            **{
                k: getattr(facts, k) is True
                for k in (
                    "unused",
                    "original_condition",
                    "defective",
                    "wrong_item",
                    "damaged_on_arrival",
                    "missing_parts",
                    "replacement_declined",
                )
            },
        )
        sku = facts.exchange_sku
        if (
            not sku
            or sku not in text
            or not any(x.get("sku") == sku for x in items if x != line)
        ):
            sku = None
        return financial(ticket, oid, line["line_id"], customer, request, policy, sku)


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
            aid = identifier(data["approval_id"])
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
                return await self.decide(service, p, aid)
            with self.db.connection() as c:
                row = c.execute(
                    "SELECT plan FROM plans WHERE product=? AND ticket=?", (p, ticket)
                ).fetchone()
            if not row:
                model = self.model()
                plan = await interpret_ticket(
                    service, model, data, now, self.deployment, p, version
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
            return await self.execute(service, p, json.loads(row[0]))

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

    async def decide(self, service, p, aid):
        record = self.approvals.get(p, aid)
        if record["state"] in ("completed", "denied", "escalated"):
            return "handled", "R10 decision already processed"
        plan = record["decision"]
        ticket = plan["ticket_id"]
        a = response(await service.get_approval(aid), "approval")
        if (
            a["approval_id"] != aid
            or a["subject"] != ticket
            or count(a["amount"]) != plan["amount"]
            or a["status"] not in ("approved", "rejected")
        ):
            raise ValueError("Unverified approval")
        approved = a["status"] == "approved"
        if record["state"] == "pending" and not self.approvals.claim(p, aid):
            raise ValueError("Approval busy")
        if approved:
            order = response(await service.get_order(plan["order_id"]), "order")
            history = response(
                await service.customer_returns(identifier(order["customer"]), 90)
            )
            if (
                order["customer"] != plan["customer"]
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
