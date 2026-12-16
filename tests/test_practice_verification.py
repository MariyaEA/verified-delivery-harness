"""Offline checks for scripts/verify_practice.py. The World is an in-memory fake."""

import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/verify_practice.py"
if not SCRIPT.exists():
    # Operator-only tool; generated product repositories do not include it.
    pytest.skip("practice verification script not present", allow_module_level=True)
SPEC = importlib.util.spec_from_file_location("verify_practice", SCRIPT)
vp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vp)

pytestmark = pytest.mark.asyncio


def ok(**values):
    return {"ok": True, "data": {"status": "ok", "replayed": False, "response": values}}


def missing():
    return {"ok": True, "data": {"status": "error", "error": "not_found"}}


LINE = {"sku": "S", "name": "Jacket", "paid": 18000, "list_price": 18000,
        "final_sale": False, "parts": [], "refunded": 0, "credited": 0, "remaining": 18000}
PRISTINE = {
    "order": {
        "id": "HO-1", "customer": "C-1", "email": "c@example.invalid",
        "delivered_on": "2026-12-01", "gift": False, "dispute_open": False,
        "lines": {"L1": LINE, "SHIP": {**LINE, "paid": 695, "list_price": 695,
                                       "remaining": 695}},
    },
    "ticket": {"ticket_id": "TK-1", "customer": "C-1", "order_id": "HO-1",
               "status": "open", "text": "Return my jacket", "reply_count": 0,
               "merged_into": None},
    "returns": 0,
    "approvals": {},
}


def documented_view():
    """Shape of the captured Phase 1 view (verified-delivery-harness/data/discovery)."""
    return {
        "ok": True,
        "data": {
            "run": {
                "ended": False,
                "phase": {"id": "order", "clock": "frozen", "terminal": False,
                          "deadline_passed": False, "principals": ["factory"],
                          "instances": ["practice"]},
            },
            "evidence": [],
            "actions": [],
            "scenario": {"instruction_md": "Example TK-9 and HO-9 mentioned in text"},
        },
        "error": None,
        "grade": None,
    }


class FakeWorld:
    def __init__(self):
        self.state = copy.deepcopy(PRISTINE)
        self.state["approvals"] = {"stale": True}  # practice copy dirty before start
        self.view = documented_view()
        self.calls = []
        self.replies = {}
        self.reset_leaves_ticket = False
        self.resets = 0
        self.flip_after_views = None

    async def list_tools(self):
        names = vp.READS | vp.MUTATIONS | {vp.RESET, "mark_build_complete"}
        schema = {"type": "object", "properties": {"idempotency_key": {"type": "string"}}}
        return [{"name": n, "inputSchema": schema} for n in names]

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        key = arguments.get("idempotency_key")
        if key in self.replies:
            replay = copy.deepcopy(self.replies[key])
            replay["data"]["replayed"] = True
            return replay
        result = self.handle(name, arguments)
        if key:
            self.replies[key] = copy.deepcopy(result)
        return result

    def pristine_line(self, lid):
        return self.state["order"]["lines"][lid] == PRISTINE["order"]["lines"][lid]

    def handle(self, name, a):
        s = self.state
        if name == "view":
            views = sum(1 for n, _ in self.calls if n == "view")
            if self.flip_after_views and views > self.flip_after_views:
                self.view["data"]["run"]["phase"]["clock"] = "running"
            return copy.deepcopy(self.view)
        if name == "helpdesk_get_ticket":
            return ok(**s["ticket"]) if a["ticket_id"] == "TK-1" else missing()
        if name == "payments_get_order":
            return ok(order=copy.deepcopy(s["order"])) if a["order_id"] == "HO-1" else missing()
        if name == "helpdesk_customer_returns":
            return ok(customer=a["customer"], days=90, count=s["returns"], returns=[])
        if name == "payments_find_orders":
            return ok(order_ids=["HO-1"])
        if name == vp.RESET:
            assert a == {"instance": "practice"}
            self.state = copy.deepcopy(PRISTINE)
            self.resets += 1
            if self.reset_leaves_ticket and self.resets > 1:
                self.state["ticket"]["status"] = "solved"
            return {"ok": True, "data": {"instance": "practice"}, "error": None, "grade": None}
        line = s["order"]["lines"].get(a.get("line_id"))
        if name in ("payments_label", "payments_replacement") and not self.pristine_line(a["line_id"]):
            return {"ok": True, "data": {"status": "error", "error": "dirty_fixture"}}
        if name in ("payments_refund", "payments_credit"):
            field = "refunded" if name == "payments_refund" else "credited"
            line[field] += a["amount"]
            line["remaining"] -= a["amount"]
            s["returns"] += 1
            return ok(ok=True, amount=a["amount"], status="pending")
        if name == "payments_label":
            line["labels"] = 1
            return ok(ok=True, label_id="LB-1")
        if name == "payments_replacement":
            return ok(ok=False, error="out_of_stock")
        if name == "teamchat_request_approval":
            s["approvals"]["AP-1"] = "pending"
            return ok(ok=True, approval_id="AP-1", status="pending")
        if name == "teamchat_get_approval":
            if a["approval_id"] not in s["approvals"]:
                return missing()
            return ok(approval={"approval_id": "AP-1", "subject": "TK-1",
                                "amount": vp.APPROVAL_CENTS, "status": "pending"})
        raise AssertionError(name)

    def names(self):
        return [n for n, _ in self.calls]


def args(**kw):
    base = {"ticket": ["TK-1"], "order": [], "execute": False, "approved": False,
            "approval_wait": 0}
    return SimpleNamespace(**{**base, **kw})


ARMED = {"execute": True, "approved": True}
CHANGES = vp.MUTATIONS | {vp.RESET}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", AsyncMock())


async def test_read_only_never_mutates_and_accepts_parsers():
    world = FakeWorld()
    report = await vp.verify(vp.Guard(world), "halden-order-1", args())
    assert not set(world.names()) & CHANGES
    assert report["discovered"] == {"tickets": 1, "orders": 1}
    assert report["suitable_record"] is True
    assert all(v == "accepted" for v in report["parsers"].values()), report["parsers"]


async def test_ids_come_only_from_operator_and_documented_lookups():
    world = FakeWorld()
    await vp.verify(vp.Guard(world), "o", args())
    probed = {a.get("ticket_id") or a.get("order_id") for n, a in world.calls
              if n in ("helpdesk_get_ticket", "payments_get_order")}
    assert probed == {"TK-1", "HO-1"}  # HO-1 via the ticket and find_orders; no TK-9/HO-9


async def test_no_suitable_record_is_reported_and_blocks_mutation():
    world = FakeWorld()
    report = await vp.verify(vp.Guard(world), "o", args(ticket=["TK-404"]))
    assert report["suitable_record"] is False
    assert any("No undisputed" in note for note in report["limitations"])
    with pytest.raises(vp.Blocked, match="No suitable practice record"):
        await vp.verify(vp.Guard(world), "o", args(ticket=["TK-404"], **ARMED))
    assert not set(world.names()) & CHANGES


async def test_cases_are_isolated_replayed_and_reset():
    world = FakeWorld()
    report = await vp.verify(vp.Guard(world), "halden-order-1", args(**ARMED))
    by_tool = {m["tool"]: m for m in report["mutations"]}
    # Refund and credit ran before label and replacement, yet both saw pristine lines.
    assert by_tool["payments_label"]["first"] == "accepted"
    assert by_tool["payments_replacement"]["first"] == "accepted"
    assert by_tool["payments_refund"]["single_effect"] is True
    assert by_tool["payments_credit"]["single_effect"] is True
    assert by_tool["payments_refund"]["repeat_replayed"] is True
    assert all(m["same_idempotency_key"] for m in report["mutations"])
    assert [r["after"] for r in report["resets"]] == ["start", *by_tool]
    assert all(r["restored"] for r in report["resets"])
    assert world.state == PRISTINE
    assert "mark_build_complete" not in world.names()


async def test_every_mutation_and_reset_is_preceded_by_phase_check():
    world = FakeWorld()
    await vp.verify(vp.Guard(world), "o", args(**ARMED))
    names = world.names()
    changes = [i for i, n in enumerate(names) if n in CHANGES]
    assert changes and all(names[i - 1] == "view" for i in changes)


async def test_approval_receipt_checked_without_waiting():
    world = FakeWorld()
    report = await vp.verify(vp.Guard(world), "o", args(**ARMED))
    entry = next(m for m in report["mutations"] if m["tool"] == "teamchat_request_approval")
    assert entry["approval_id_parser"] == "accepted"
    # The production parser accepts the layout; only the decision is open.
    assert entry["production_parser_problems"] == ["pending"]
    assert entry["approval_statuses"] == ["pending"]
    assert entry["decision_webhook"] == "unverified"
    names = world.names()
    request = names.index("teamchat_request_approval")
    after_case = names.index(vp.RESET, request)
    assert names[request:after_case].count("teamchat_get_approval") == 1
    assert report["approval_after_reset"] == "absent"
    assert any("webhook" in note for note in report["limitations"])
    assert vp.arguments(["--ticket", "TK-1"]).approval_wait == 0


async def test_incomplete_reset_fails_closed():
    world = FakeWorld()
    world.reset_leaves_ticket = True
    report = {}
    guard = vp.Guard(world)
    with pytest.raises(vp.Blocked, match="did not restore ticket.status"):
        report = await vp.verify(guard, "o", args(**ARMED))
    assert not report
    names = world.names()
    # The refund case ran, its reset failed verification, a best-effort reset
    # followed, and no later case started.
    assert names.count("payments_refund") == 2 and "payments_credit" not in names
    assert names.count(vp.RESET) == 3 and guard.armed is False


async def test_phase_change_mid_run_stops_further_changes():
    world = FakeWorld()
    world.flip_after_views = 3
    with pytest.raises(vp.Blocked, match="frozen practice"):
        await vp.verify(vp.Guard(world), "o", args(**ARMED))
    names = world.names()
    flipped = [i for i, n in enumerate(names) if n == "view"][3]
    assert not set(names[flipped:]) & CHANGES


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(instances=["live"]),
        lambda p: p.update(instances=["practice", "live"]),
        lambda p: p.update(principals=["app"]),
        lambda p: p.pop("instances"),
        lambda p: p.update(clock="running"),
        lambda p: p.update(id="acceptance"),
        lambda p: p.update(deadline_passed=True),
    ],
)
async def test_unconfirmed_practice_phase_fails_closed(change):
    world = FakeWorld()
    change(world.view["data"]["run"]["phase"])
    with pytest.raises(vp.Blocked):
        await vp.verify(vp.Guard(world), "o", args(**ARMED))
    assert world.names() == ["view"]


async def test_mutations_need_explicit_approval():
    world = FakeWorld()
    with pytest.raises(vp.Blocked, match="approve"):
        await vp.verify(vp.Guard(world), "o", args(execute=True))
    assert not set(world.names()) & CHANGES


@pytest.mark.parametrize(
    "tool", ["mark_build_complete", "report_change_live", "payments_refund", "practice_reset"]
)
async def test_guard_blocks_disallowed_tools(tool):
    world = FakeWorld()
    with pytest.raises(vp.Blocked):
        await vp.Guard(world).call_tool(tool, {})
    assert not world.calls


async def test_shapes_hide_values():
    raw = ok(order=PRISTINE["order"], status="pending", note="free text")
    text = str(vp.shape(raw))
    assert "example.invalid" not in text and "free text" not in text and "18000" not in text
    assert "pending" in text
    phase = vp.shape(documented_view())["data"]["run"]["phase"]
    assert phase["instances"] == {"list": 1, "item": "practice"}
    assert phase["clock"] == "frozen"


async def test_practice_reports_production_parser_problems_for_unknown_layout(monkeypatch):
    """A layout production cannot verify is reported, never assumed."""
    world = FakeWorld()
    inner = world.call_tool

    async def call(name, arguments):
        if name == "teamchat_get_approval":
            return ok(result={"state": "pending"})
        return await inner(name, arguments)

    world.call_tool = call
    report = await vp.verify(vp.Guard(world), "o", args(**ARMED))
    entry = next(m for m in report["mutations"] if m["tool"] == "teamchat_request_approval")
    assert "status" in entry["production_parser_problems"]
    assert entry["get_approval_shape"]  # sanitized key layout recorded
