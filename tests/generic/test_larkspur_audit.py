"""Pre-attempt-five audit (Larkspur tool schemas, discovered evidence):
stricter per-rule thresholds and approver channels, approvals for actions that
move no money, and day windows counted in the business time zone."""
import asyncio
import json
from pathlib import Path

from verified_delivery_harness.generic import realism
from verified_delivery_harness.productkit import spec
from verified_delivery_harness.productkit.engine import Engine, SqliteStore
from verified_delivery_harness.productkit.expr import days_between
from verified_delivery_harness.productkit.fakeworld import FakeWorld

CAT = json.loads((Path(__file__).parents[1] / "fixtures/larkspur_catalog.json").read_text())
OFFICE = ("Office customers (customer ids starting office-) are mine: any refund or change on an office order "
          "needs my approval in #office-orders first.")
ACCOUNTS = "Refunds of €300.00 or more need my approval in #accounts before money moves."


def ev(quote, ref):
    return [{"source": "interview", "ref": ref, "quote": quote}]


BASE = {
    "version": "1.0.0", "product_id": "p", "client_name": "Larkspur Pantry",
    "requirements": [{"id": "REQ-1", "text": OFFICE, "evidence": ev(OFFICE, "interview:tomas")}],
    "decisions": [
        {"id": "approval_threshold", "topic": "approval", "kind": "approval_threshold_cents", "value": 29999,
         "default": False, "evidence": ev(ACCOUNTS, "interview:aoife")},
        {"id": "approval_channel", "topic": "approval", "kind": "channel", "value": "accounts", "default": False,
         "evidence": ev(ACCOUNTS, "interview:aoife")}],
    "defaults": [],
    "approvals": {"request_tool": "teamchat_request_approval", "read_tool": "teamchat_get_approval",
                  "request_args": {"channel": "=d.approval_channel", "amount": "=amount", "reason": "approval needed",
                                   "subject": "=subject"}},
}
READS = [{"name": "ticket", "tool": "helpdesk_get_ticket", "args": {"ticket_id": "=event.ticket_id"}},
         {"name": "order", "tool": "orders_get", "args": {"order_id": "=reads.ticket.order_id"}}]
OFFICE_WHEN = "find(lower(reads.order.customer), '^office-') != null"


def refund_rule(threshold, **kw):
    return {"id": "office-refund", "title": "Office refund", "requirement_ids": ["REQ-1"],
            "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "'refund:' + event.ticket_id",
            "reads": READS, "when": OFFICE_WHEN, "amount": "reads.order.meal_price_cents",
            "approval_threshold": threshold,
            "steps": [{"tool": "payments_refund", "args": {"order_id": "=reads.ticket.order_id", "amount": "=amount",
                                                          "reason": "missing"}, "money": True, "amount_arg": "amount"}],
            **kw}


def change_rule(**kw):
    return {"id": "office-skip", "title": "Office skip needs approval", "requirement_ids": ["REQ-1"],
            "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "'skip:' + event.ticket_id",
            "reads": READS, "when": OFFICE_WHEN, "approval_threshold": "0",
            "approval_args": {"channel": "office-orders"},
            "steps": [{"tool": "subscription_skip", "args": {"subscription_id": "=reads.order.subscription_id",
                                                            "week": "2026-W02"}}], **kw}


def mold(*rules):
    return spec.Mold.model_validate({**BASE, "rules": list(rules)})


def threshold_errors(m):
    return [e for e in spec.validate(m, CAT) if "threshold" in e or "approval" in e]


FIXTURE = {"helpdesk_get_ticket": {"T-1": {"order_id": "O-1"}},
           "orders_get": {"O-1": {"customer": "office-7", "meal_price_cents": 1200, "subscription_id": "S-1"}}}


def run(m, tmp_path, status=None):
    world = FakeWorld(FIXTURE, approval_status=status, flow=m.approvals)
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(tmp_path / "s.sqlite3")

    async def interp(_f, _t):
        return {}

    async def go():
        engine = Engine(m, world, store, interp)
        result, _ = await engine.handle("ticket.created", {"ticket_id": "T-1"}, "2026-01-01T00:00:00Z")
        if result == "deferred" and status in ("approved", "rejected"):
            for aid in [a["approval_id"] for a in store.approvals() if a["status"] == "pending"]:
                result, _ = await engine.handle(m.approvals.decided_event, {"approval_id": aid}, None)
        return result

    return asyncio.run(go()), world


def test_stricter_threshold_allowed_looser_refused():
    assert threshold_errors(mold(refund_rule("0"))) == []
    assert threshold_errors(mold(refund_rule("d.approval_threshold"))) == []
    assert threshold_errors(mold(refund_rule("50000")))  # looser than discovered: refused
    assert threshold_errors(mold(refund_rule("reads.order.meal_price_cents")))  # not a fixed stricter value


def test_office_refund_below_global_threshold_waits_for_office_approval(tmp_path):
    m = mold(refund_rule("0", approval_args={"channel": "office-orders"}))
    status, world = run(m, tmp_path)
    tools = [(t, a) for t, a in world.effects()]
    assert status == "deferred"
    assert [a["channel"] for t, a in tools if t == "teamchat_request_approval"] == ["office-orders"]
    assert all(t != "payments_refund" for t, _ in tools)


def test_change_needing_approval_never_runs_unapproved(tmp_path):
    m = mold(change_rule())
    assert threshold_errors(m) == []
    status, world = run(m, tmp_path / "pending")
    assert status == "deferred" and all(t != "subscription_skip" for t, _ in world.effects())
    status, world = run(m, tmp_path / "rejected", "rejected")
    assert all(t != "subscription_skip" for t, _ in world.effects())
    status, world = run(m, tmp_path / "approved", "approved")
    assert [t for t, _ in world.effects()].count("subscription_skip") == 1


def test_approval_args_are_checked():
    bad = mold(change_rule(approval_args={"channel": "office-orders", "priority": "high"}))
    assert any("approval_args may only override" in e for e in spec.validate(bad, CAT))
    unverified = mold(change_rule(approval_args={"channel": "ops-room"}))
    assert any("approval channel is unverified" in e for e in realism.plan_findings(unverified))


def test_day_window_counts_business_days():
    tz = "Europe/Dublin"
    # Delivered 00:30 local on 2 July (23:30 UTC on 1 July); claim on 9 July local: day 7, inside the window.
    assert days_between("2026-07-01T23:30:00Z", "2026-07-09T06:00:00Z", tz) == 7
    assert days_between("2026-07-01T23:30:00Z", "2026-07-09T06:00:00Z") == 8  # UTC dates, unchanged default
    # Exact boundary and the first instant after it, in local time.
    assert days_between("2026-03-02T10:00:00Z", "2026-03-09T23:59:00Z", tz) == 7
    assert days_between("2026-03-02T10:00:00Z", "2026-03-10T00:00:00Z", tz) == 8
    # Across the spring daylight-saving change (29 March 2026 in Ireland).
    assert days_between("2026-03-27T23:30:00Z", "2026-04-03T22:59:00Z", tz) == 7
    assert days_between("2026-03-27T23:30:00Z", "2026-04-03T23:00:00Z", tz) == 8
