"""Pre-acceptance integration check against Phase 1 practice services.

Read-only by default. World mutations need --execute and
--i-approve-practice-mutations. Before any call, and again immediately before
every mutation and every reset, the World view must show the documented
Phase 1 representation: run not ended, phase.id "order", phase.clock "frozen",
deadline not passed, phase.principals ["factory"], phase.instances ["practice"].

Uses only the order's factory_token through the existing WorldClient. The
app_token (Phase 2 live services) is compared for distinctness and discarded.
Never calls mark_build_complete or report_change_live, never advances the
clock and never starts a run. Records start from operator-supplied practice
ticket or order IDs and expand only through documented customer lookups.
Every financial case starts from a verified practice_reset. Prints and stores
sanitized structures only.
"""

import argparse
import asyncio
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from dotenv import load_dotenv

from verified_delivery_harness.attempt import database, directory
from verified_delivery_harness.halden_services import HaldenServices
from verified_delivery_harness.services import WorldServices
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.traffic import (
    Traffic,
    approval_problems,
    balance,
    count,
    flag,
    history_count,
    identifier,
    kit_parts,
    order_lines,
    response,
    ticket_response,
)
from verified_delivery_harness.world_client import WorldClient

READS = {
    "view",
    "helpdesk_get_ticket",
    "helpdesk_customer_returns",
    "payments_get_order",
    "payments_find_orders",
    "teamchat_get_approval",
}
MUTATIONS = {
    "payments_refund",
    "payments_credit",
    "payments_label",
    "payments_replacement",
    "teamchat_request_approval",
}
RESET = "practice_reset"
PRACTICE = "practice"
CHANNEL = "refund-approvals"
APPROVAL_CENTS = 25001
MAX_ORDERS = 10
TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")
VISIBLE = {"status", "code", "error", "tool", "channel", "id", "clock", "kind",
           "phase", "type", "principals", "instances"}
WEBHOOK = (
    "approval.decided and refund.settled are signed webhooks to a deployed app "
    "in Phase 2. This script cannot receive them and never advances the clock: "
    "the approval decision webhook and decide() remain unverified live."
)


class Blocked(RuntimeError):
    """Fail closed. Raised before any unconfirmed or disallowed World call."""

    def __init__(self, reason):
        super().__init__("Practice verification blocked. " + reason)


def require_practice(view):
    """The documented Phase 1 view: frozen order phase on the practice copy."""
    data = view.get("data") if isinstance(view, dict) and view.get("ok") is True else None
    run = data.get("run") if isinstance(data, dict) else None
    phase = run.get("phase") if isinstance(run, dict) else None
    if not (
        isinstance(phase, dict)
        and run.get("ended") is False
        and phase.get("id") == "order"
        and phase.get("clock") == "frozen"
        and phase.get("deadline_passed") is False
        and phase.get("principals") == ["factory"]
        and phase.get("instances") == [PRACTICE]
    ):
        raise Blocked("World view does not confirm the frozen practice order phase")
    return data


class Guard:
    """Allowlist every World call. Reconfirm practice before each change."""

    def __init__(self, inner):
        self.inner = inner
        self.armed = False
        self.mutations = 0
        self.confirmations = 0
        self.keys = []

    async def list_tools(self):
        return await self.inner.list_tools()

    async def confirm(self):
        data = require_practice(await self.inner.call_tool("view", {}))
        self.confirmations += 1
        return data

    async def call_tool(self, name, arguments=None):
        arguments = dict(arguments or {})
        if name in MUTATIONS or name == RESET:
            if not self.armed:
                raise Blocked(f"{name} needs explicitly approved practice mode")
            await self.confirm()
            if name in MUTATIONS:
                self.mutations += 1
                self.keys.append((name, arguments.get("idempotency_key")))
        elif name not in READS:
            raise Blocked(f"{name} is not on the verification allowlist")
        return await self.inner.call_tool(name, arguments)


def shape(value, key=""):
    """Field names and types. Values only for short codes and phase fields."""
    if isinstance(value, dict):
        return {
            ("<key>" if "@" in str(k) else str(k)): shape(v, str(k))
            for k, v in list(value.items())[:50]
        }
    if isinstance(value, list):
        return {"list": len(value), "item": shape(value[0], key)} if value else {"list": 0}
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return "<int>"
    if isinstance(value, float):
        return "<float>"
    if isinstance(value, str):
        return value if key in VISIBLE and TOKEN.fullmatch(value) else "<str>"
    return "<" + type(value).__name__ + ">"


def outcome(exc):
    return {"error": type(exc).__name__, "code": getattr(exc, "code", None)}


def load_order():
    load_dotenv()
    if directory().joinpath("acceptance-response.json").exists():
        raise Blocked("Acceptance already started for this attempt")
    path = database().resolve()
    if not path.exists():
        raise Blocked("No attempt database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=ON")
        rows = c.execute(
            """SELECT order_id,state,request_json FROM orders WHERE kind='new_product'
            AND order_id NOT LIKE 'check-%' AND order_id NOT LIKE 'local-order-%'"""
        ).fetchall()
    if len(rows) != 1:
        raise Blocked("Expected exactly one real order")
    if rows[0]["state"] == "live":
        raise Blocked("Order already live")
    world = json.loads(rows[0]["request_json"])["world"]
    url, factory = world.get("mcp_url"), world.get("factory_token")
    if not url or not factory or factory == world.get("app_token"):
        raise Blocked("Distinct factory credential unavailable")
    return rows[0]["order_id"], url, factory


def check(report, name, fn):
    try:
        value = fn()
        report["parsers"].setdefault(name, "accepted")
        return value
    except Exception as exc:  # noqa: BLE001 - record parser rejection only
        report["parsers"][name] = outcome(exc)
        return None


async def read(services, report, name, arguments):
    try:
        raw = await services.execute(name, arguments)
    except Blocked:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded, never rendered
        report["reads"].append({name: outcome(exc)})
        return None
    report["shapes"].setdefault(name, shape(raw))
    return raw


async def discover(services, tickets_in, orders_in, report):
    """Operator-supplied IDs, expanded through documented customer lookups."""
    tickets, orders, pending = {}, {}, list(dict.fromkeys(orders_in))
    for tid in dict.fromkeys(tickets_in):
        raw = await read(services, report, "helpdesk_get_ticket", {"ticket_id": tid})
        ticket = raw and check(
            report, "ticket_response", lambda raw=raw, tid=tid: ticket_response(raw, tid)
        )
        if ticket:
            tickets[tid] = ticket
            if isinstance(ticket.get("order_id"), str) and ticket["order_id"]:
                pending.append(ticket["order_id"])
    customers = set()
    while pending and len(orders) < MAX_ORDERS:
        oid = pending.pop(0)
        if oid in orders:
            continue
        raw = await read(services, report, "payments_get_order", {"order_id": oid})
        order = raw and check(report, "order_response", lambda raw=raw: response(raw, "order"))
        if not order:
            continue
        orders[oid] = order
        check(report, "order_lines", lambda order=order: order_lines(order))
        check(report, "line_balances", lambda order=order: [balance(x) for x in order_lines(order)])
        check(report, "kit_parts", lambda order=order: [kit_parts(x) for x in order_lines(order)])
        check(report, "order_flags",
              lambda order=order: (flag(order["gift"]), flag(order["dispute_open"])))
        check(report, "delivered_on", lambda order=order: date.fromisoformat(order["delivered_on"]))
        customer = order.get("customer")
        if not isinstance(customer, str) or customer in customers:
            continue
        customers.add(customer)
        raw = await read(services, report, "helpdesk_customer_returns",
                         {"customer": customer, "days": 90})
        if raw:
            check(report, "history_count",
                  lambda raw=raw, c=customer: history_count(response(raw), c))
        raw = await read(services, report, "payments_find_orders", {"query": customer})
        found = raw and check(report, "find_orders", lambda raw=raw: response(raw))
        ids = found.get("order_ids", found.get("orders")) if found else None
        if found and not isinstance(ids, list):
            report["parsers"]["find_orders"] = {"error": "NoOrderList", "code": None}
        pending.extend(x for x in ids or [] if isinstance(x, str))
    report["discovered"] = {"tickets": len(tickets), "orders": len(orders)}
    return tickets, orders


def target(tickets, orders):
    for oid, order in orders.items():
        try:
            if flag(order["dispute_open"]):
                continue
            customer = identifier(order["customer"])
            for line in order_lines(order):
                if (
                    line["line_id"] != "SHIP"
                    and count(line["remaining"]) >= 1
                    and not kit_parts(line)
                ):
                    ticket = next(
                        (t for t, v in tickets.items() if v.get("order_id") == oid), None
                    )
                    return ticket, oid, line["line_id"], customer
        except Exception:  # noqa: BLE001, S112 - unsuitable practice record
            continue
    return None


def balances(order):
    return {
        x["line_id"]: {k: count(x[k]) for k in ("paid", "refunded", "credited", "remaining")}
        for x in order_lines(order)
    }


async def state(services, ticket, oid, customer):
    """Every observable record a test can touch: order, ticket, return history."""
    order = response(await services.execute("payments_get_order", {"order_id": oid}), "order")
    observed = {"order": order}
    if ticket:
        observed["ticket"] = ticket_response(
            await services.execute("helpdesk_get_ticket", {"ticket_id": ticket}), ticket
        )
    observed["history"] = response(
        await services.execute("helpdesk_customer_returns", {"customer": customer, "days": 90})
    )
    return observed


def differences(before, after):
    """Names of changed fields only: record, order field and line IDs."""
    changed = []
    for record in sorted(before.keys() | after.keys()):
        a, b = before.get(record), after.get(record)
        if a == b:
            continue
        if not (isinstance(a, dict) and isinstance(b, dict)):
            changed.append(record)
            continue
        for k in sorted(a.keys() | b.keys()):
            if a.get(k) == b.get(k):
                continue
            if k == "lines" and isinstance(a.get(k), dict) and isinstance(b.get(k), dict):
                changed += [
                    f"{record}.lines.{lid}"
                    for lid in sorted(a[k].keys() | b[k].keys())
                    if a[k].get(lid) != b[k].get(lid)
                ]
            else:
                changed.append(f"{record}.{k}")
    return changed


async def reset(guard, services, records, baseline, report, label):
    """practice_reset, then require every observable record to match baseline."""
    raw = await guard.call_tool(RESET, {"instance": PRACTICE})
    report.setdefault("reset_shape", shape(raw))
    if not isinstance(raw, dict) or raw.get("ok") is not True:
        raise Blocked("practice_reset was refused")
    current = await state(services, *records)
    left = differences(baseline, current) if baseline is not None else []
    report["resets"].append({"after": label, "restored": not left, "differences": left})
    if left:
        raise Blocked("practice_reset did not restore " + ", ".join(left))
    return current


class Recording:
    """HaldenServices.write with the raw envelope retained for inspection."""

    def __init__(self, inner):
        self.inner = inner
        self.raw = []

    async def write(self, name, args, operation):
        try:
            raw = await self.inner.write(name, args, operation)
        except Exception as exc:
            self.raw.append(outcome(exc))
            raise
        self.raw.append(raw)
        return raw


def cases(ticket, oid, lid, customer):
    return [
        ("payments_refund",
         {"order_id": oid, "line_id": lid, "amount": 1, "reason": "Practice verification R1"},
         {"refunded": 1, "remaining": -1}),
        ("payments_credit",
         {"order_id": oid, "line_id": lid, "amount": 1, "customer": customer,
          "reason": "Practice verification R2"},
         {"credited": 1, "remaining": -1}),
        ("payments_label", {"order_id": oid, "line_id": lid, "free": False}, None),
        ("payments_replacement", {"order_id": oid, "line_id": lid}, None),
        ("teamchat_request_approval",
         {"subject": ticket or oid, "amount": APPROVAL_CENTS,
          "reason": "Practice verification R10", "channel": CHANNEL},
         {}),
    ]


async def run_case(guard, services, halden, records, baseline, index, case, wait, tmp):
    name, args, expected = case
    subject = records[0] or records[1]
    entry = {"tool": name}
    values = []
    for label in ("first", "repeat"):
        # A fresh local effect store forces a real repeat with the same key.
        traffic = Traffic(Storage(str(Path(tmp) / f"{index}-{label}.sqlite3")))
        recorder = Recording(halden)
        try:
            values.append(await traffic.effect(
                recorder, halden.product_id, subject, "practice", index, name, args
            ))
            entry[label] = "accepted"
        except Blocked:
            raise
        except Exception as exc:  # noqa: BLE001 - recorded per case
            values.append(None)
            entry[label] = outcome(exc)
        raw = recorder.raw[-1] if recorder.raw else None
        entry[label + "_shape"] = shape(raw)
        if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
            entry[label + "_replayed"] = raw["data"].get("replayed")
    keys = [k for n, k in guard.keys if n == name]
    entry["same_idempotency_key"] = len(keys) >= 2 and len(set(keys)) == 1
    entry["same_parsed_result"] = values[0] == values[1]
    after = await state(services, *records)
    entry["changed_fields"] = differences(baseline, after)
    before_lines, after_lines = balances(baseline["order"]), balances(after["order"])
    change = {
        lid: {k: v - before_lines[lid][k] for k, v in fields.items() if v != before_lines[lid][k]}
        for lid, fields in after_lines.items()
        if lid in before_lines and fields != before_lines[lid]
    }
    entry["balance_change"] = change
    if expected is not None:
        entry["single_effect"] = change == ({args["line_id"]: expected} if expected else {})
    aid = None
    if name == "teamchat_request_approval" and values[0]:
        aid = await approval(services, values[0], subject, wait, entry)
    return entry, aid


async def approval(services, value, subject, wait, entry):
    """Verify the request receipt and the fields decide() relies on."""
    try:
        aid = identifier(value.get("approval", value)["approval_id"])
        entry["approval_id_parser"] = "accepted"
    except Exception as exc:  # noqa: BLE001
        entry["approval_id_parser"] = outcome(exc)
        return None
    deadline = time.monotonic() + wait
    statuses = []
    while True:
        raw = await services.execute("teamchat_get_approval", {"approval_id": aid})
        entry.setdefault("get_approval_shape", shape(raw))
        try:
            # The production parser itself, without a webhook: problems []
            # or ["pending"] mean decide() would accept this layout.
            _, states, problems = approval_problems(
                raw, aid, {"ticket_id": subject, "amount": APPROVAL_CENTS}, {}
            )
            entry["production_parser_problems"] = problems
            state = states[0] if states else "<none>"
            statuses.append(state if TOKEN.fullmatch(str(state)) else "<str>")
        except Exception as exc:  # noqa: BLE001
            entry["production_parser_problems"] = [outcome(exc)]
            break
        if statuses[-1] != "pending" or time.monotonic() >= deadline:
            break
        await asyncio.sleep(5)
    entry["approval_statuses"] = list(dict.fromkeys(statuses))
    entry["decision_webhook"] = "unverified"
    return aid


async def verify(guard, order_id, args):
    report = {
        "order_id": order_id,
        "started_at": datetime.now(UTC).isoformat(),
        "mode": "execute" if args.execute else "read_only",
        "shapes": {}, "parsers": {}, "reads": [], "mutations": [], "resets": [],
        "limitations": [WEBHOOK],
    }
    data = await guard.confirm()
    report["practice_confirmed"] = True
    tools = {t["name"]: t for t in await guard.list_tools()}
    report["missing_factory_tools"] = sorted((READS | MUTATIONS | {RESET}) - tools.keys())
    report["view_actions"] = shape(data.get("actions"))
    services = WorldServices(guard)
    services.tools = tools
    tickets, orders = await discover(services, args.ticket, args.order, report)
    chosen = target(tickets, orders)
    report["suitable_record"] = chosen is not None
    if chosen is None:
        report["limitations"].append(
            "No undisputed, non-kit practice order line with a remaining balance was "
            "found from the supplied IDs through documented lookups."
        )
    if not args.execute:
        return report
    if report["missing_factory_tools"]:
        raise Blocked("Factory catalog lacks " + ", ".join(report["missing_factory_tools"]))
    if not args.approved:
        raise Blocked("Mutations need --i-approve-practice-mutations")
    if chosen is None:
        raise Blocked("No suitable practice record")
    ticket, oid, lid, customer = chosen
    records = (ticket, oid, customer)
    halden = HaldenServices.__new__(HaldenServices)
    halden.product_id = "practice-verification-" + secrets.token_hex(8)
    halden.services = services
    guard.armed = True
    baseline = None
    dirty = False  # a mutation may have run since the last verified reset
    approvals = []
    try:
        # Start from the pristine copy; every case is followed by a verified reset.
        baseline = await reset(guard, services, records, None, report, "start")
        line = balances(baseline["order"]).get(lid)
        if not line or line["remaining"] < 1:
            raise Blocked("Selected line is not eligible after reset")
        with tempfile.TemporaryDirectory() as tmp:
            for index, case in enumerate(cases(ticket, oid, lid, customer)):
                dirty = True
                entry, aid = await run_case(
                    guard, services, halden, records, baseline, index, case,
                    args.approval_wait, tmp,
                )
                report["mutations"].append(entry)
                if aid:
                    approvals.append(aid)
                await reset(guard, services, records, baseline, report, case[0])
                dirty = False
        for aid in approvals:
            raw = await read(services, report, "teamchat_get_approval", {"approval_id": aid})
            report["approval_after_reset"] = "present" if raw else "absent"
    except Exception:
        if dirty:
            try:  # best effort; still reconfirms practice first
                await reset(guard, services, records, baseline, report, "failure")
            except Exception as exc:  # noqa: BLE001
                report["resets"].append(
                    {"after": "failure", "restored": False, "differences": [outcome(exc)]}
                )
        raise
    finally:
        guard.armed = False
    return report


def save(report):
    path = directory() / f"practice-verification-{int(time.time())}.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(report, f, indent=2)
    return path


def summary(report):
    print("mode", report["mode"], "practice confirmed", report["practice_confirmed"])
    print("discovered", report.get("discovered"), "suitable record", report.get("suitable_record"))
    for name, result in report["parsers"].items():
        print("parser", name, result)
    for m in report["mutations"]:
        print("mutation", m["tool"], m["first"], "repeat", m["repeat"],
              "same key", m["same_idempotency_key"], "single effect", m.get("single_effect"),
              "replayed", m.get("repeat_replayed"), "changed", m["changed_fields"])
    for r in report["resets"]:
        print("reset after", r["after"], "restored", r["restored"])
    for note in report["limitations"]:
        print("limitation", note)


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", action="append", default=[],
                        help="Practice ticket ID to start from (repeatable)")
    parser.add_argument("--order", action="append", default=[],
                        help="Practice order ID to start from (repeatable)")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--i-approve-practice-mutations", dest="approved", action="store_true")
    parser.add_argument("--approval-wait", type=int, default=0,
                        help="Seconds to poll a pending approval (default 0: clock is frozen)")
    return parser.parse_args(argv)


async def main(args):
    if not (args.ticket or args.order):
        raise Blocked("Supply at least one --ticket or --order practice ID")
    order_id, url, factory = load_order()
    client = WorldClient(mcp_url=url, token=factory)
    async with client.batch():
        report = await verify(Guard(client), order_id, args)
    path = save(report)
    summary(report)
    print("sanitized report", path)


if __name__ == "__main__":
    try:
        asyncio.run(main(arguments()))
    except Blocked as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - never render payloads or credentials
        raise SystemExit("Practice verification failed " + type(exc).__name__) from None
