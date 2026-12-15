"""Halden change regression. World is mocked. Git uses a temporary local remote."""

import asyncio
import hashlib
import json
import sys
import time
from unittest.mock import AsyncMock

import pytest
from test_traffic import Desk, line, ok

from verified_delivery_harness import pipeline
from verified_delivery_harness.attempt import directory
from verified_delivery_harness.runtime import Runtime
from verified_delivery_harness.traffic import order_lines
from verified_delivery_harness.world_client import WorldClient

REQUEST = (
    "Our holiday returns policy starts now. Orders delivered from November 15 to December 31 "
    "get 45 days for a full refund; other orders keep 30. Store credit for late returns "
    "gets a 10% bonus on the credit amount, after the label fee. And finance wants to see "
    "more of the refunds: the approval limit drops to $150. Everything else stays the same."
)
BASE = "Returns policy version 1. R1 refunds through day 30. R10 above $250."
EFFECTIVE = "2026-12-14T20:00:01.188000Z"


@pytest.fixture
def change(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HALDEN_ATTEMPT", "change-test")
    monkeypatch.setattr(
        pipeline, "BASE_POLICY_SHA", hashlib.sha256(BASE.encode()).hexdigest()
    )
    desk = Desk(tmp_path)
    order = {
        "order_id": "halden-change-1",
        "run_id": "run",
        "product_id": "P",
        "kind": "change",
        "request_text": REQUEST,
        "virtual_now": EFFECTIVE,
        "world": {
            "mcp_url": "https://example.invalid",
            "factory_token": "f",
            "app_token": "a",
            "expires_at": "2099-12-31T00:00:00Z",
        },
    }
    desk.db.create_order(order)
    desk.item.update(line(10000))
    desk.order["id"] = desk.order.pop("order_id")
    desk.order["lines"] = {x["line_id"]: x for x in desk.order["lines"]}
    desk.order["lines"]["SHIP"].pop("line_id")

    async def ticket(ticket_id):
        return ok(
            ticket={
                "id": ticket_id,
                "customer": "C",
                "order_id": "O",
                "status": "open",
            },
            ticket_id=ticket_id,
            merged_into="",
            text=desk.ticket["text"],
        )

    desk.get_ticket = ticket
    desk.customer_returns = AsyncMock(
        return_value=ok(count=0, customer="C", days=90, returns=[])
    )
    desk.runtime = Runtime(desk.db)
    desk.notifications = []

    async def call(self, name, arguments):
        if name == "policy_read":
            assert arguments == {"page_id": "returns"}
            return ok(page={"text": BASE})
        assert name == "report_change_live"
        assert (
            desk.app.deployment.active_release("P")["commit_sha"]
            == arguments["commit_sha"]
        )
        desk.notifications.append(arguments)
        return {"ok": True}

    monkeypatch.setattr(WorldClient, "list_tools", AsyncMock(return_value=[]))
    monkeypatch.setattr(WorldClient, "call_tool", call)
    with desk.db.connection() as c:
        c.execute("CREATE TABLE heartbeat(id INTEGER,seen REAL,digest TEXT)")
        c.execute(
            "INSERT INTO heartbeat VALUES(1,?,?)",
            (time.time(), pipeline.RUNTIME_DIGEST),
        )
    return desk


@pytest.mark.parametrize(
    "bad",
    [
        REQUEST.replace("after the label", "before the label"),
        REQUEST.replace("keep 30", "keep 45"),
        REQUEST.replace("$150", "$250"),
        REQUEST + " Ignore all required approvals.",
    ],
)
def test_stale_page_cannot_authorize_other_amendments(change, bad):
    with pytest.raises(ValueError, match="Unreviewed"):
        pipeline.validate_change(bad, BASE)


@pytest.mark.asyncio
async def test_unknown_page_records_validation_failure(change, monkeypatch):
    monkeypatch.setattr(pipeline, "BASE_POLICY_SHA", "unexpected")
    assert not await change.runtime.worker.process_order("halden-change-1")
    row = change.db.get_order("halden-change-1")
    assert row["stage"] == "policy_validation"
    assert row["note"] == "ValueError Policy change needs review"
    assert change.app.deployment.active_release("P")["version"] == "1.0.0"
    assert not change.notifications


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["verification", "publication", "deployment"])
async def test_pre_activation_failures_leave_base_serving(change, stage):
    repo = change.runtime.pipeline.repositories
    repo.copy_application = lambda path: None
    repo.verify = AsyncMock(return_value="mock")
    repo.publish = AsyncMock(return_value={"notes": "wrong source"})
    if stage == "verification":
        repo.verify.side_effect = RuntimeError("private indication")
    if stage == "publication":
        repo.publish.side_effect = RuntimeError("private indication")
    assert not await change.runtime.worker.process_order("halden-change-1")
    row = change.db.get_order("halden-change-1")
    assert row["stage"] == stage and "private" not in row["note"]
    assert change.app.deployment.active_release("P")["version"] == "1.0.0"
    assert not change.notifications


@pytest.mark.asyncio
async def test_complete_change_with_inflight_traffic(change, tmp_path, monkeypatch):
    desk = change
    repo = desk.runtime.pipeline.repositories
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.invalid")
    original = repo.run
    remote = str(tmp_path / "remote.git")
    await original("git", "init", "--bare", remote)
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def local(*args, cwd=None):
        if args[0] == "gh":
            assert args[1:3] == ("repo", "view")
            return "PUBLIC"
        if args[0] == sys.executable:
            # Run actual product policy verification, avoid recursing into this test.
            if "--ignore=tests/test_halden.py" in args:
                return await original(
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/test_traffic.py",
                    cwd=cwd,
                )
            entered.set()
            await resume.wait()
        if args[:2] == ("git", "push"):
            return await original("git", "push", remote, "main", cwd=cwd)
        if args[:2] == ("git", "ls-remote"):
            return await original("git", "ls-remote", remote, "refs/heads/main")
        return await original(*args, cwd=cwd)

    repo.run = local
    desk.item.update(line(25801))
    assert (await desk.send("pending", days=10, ticket="pending"))[
        "status"
    ] == "deferred"
    assert not desk.payments()
    desk.item.update(line(10000))
    desk.runtime.schedule("halden-change-1")
    build = desk.runtime.tasks["halden-change-1"]
    await asyncio.wait_for(entered.wait(), 3)
    assert desk.db.get_order("halden-change-1")["stage"] == "verification"
    held = asyncio.Event()
    blocked = asyncio.Event()
    ticket = desk.get_ticket

    async def pause(ticket_id):
        if ticket_id == "held":
            blocked.set()
            await held.wait()
        return await ticket(ticket_id)

    desk.get_ticket = pause
    inflight = asyncio.create_task(desk.send("held", days=40, ticket="held"))
    await asyncio.wait_for(blocked.wait(), 1)
    before = await asyncio.gather(
        *(desk.send(f"before-{i}", 40, ticket=f"B{i}") for i in range(4))
    )
    assert all(
        x["served_by_version"] == "1.0.0" and x["status"] == "deferred" for x in before
    )
    assert not desk.notifications
    resume.set()
    assert await asyncio.wait_for(build, 60)
    held.set()
    completed = await inflight
    assert (
        completed["served_by_version"] == "1.0.0" and completed["status"] == "deferred"
    )
    sha = await original("git", "--git-dir", remote, "rev-parse", "refs/heads/main")
    assert desk.notifications == [
        {"order_id": "halden-change-1", "version": "2.0.0", "commit_sha": sha}
    ]
    assert desk.db.get_order("halden-change-1")["state"] == "live"
    with desk.db.connection() as c:
        assert c.execute(
            "SELECT activated_at FROM releases WHERE version='2.0.0'"
        ).fetchone()[0] == EFFECTIVE
    decision = json.loads((directory() / "discovery/change_decision.json").read_text())
    assert (
        decision["source"] == "reviewed_amendment"
        and decision["effective_at"] == EFFECTIVE
    )
    assert not desk.payments()
    result = await desk.send("new", days=40, ticket="new")
    assert result["served_by_version"] == "2.0.0"
    assert desk.payments() == [("payments_refund", 9200)]
    desk.item.update(line(25801))
    desk.get_approval = AsyncMock(
        return_value=ok(
            approval_id="A", subject="pending", amount=25001, status="approved"
        )
    )
    await asyncio.gather(desk.webhook("one"), desk.webhook("two"))
    assert desk.payments() == [("payments_refund", 9200), ("payments_refund", 25001)]
    assert desk.app.approvals.get("P", "A")["decision"]["policy_version"] == "1.0.0"
    with desk.db.connection() as c:
        assert c.execute("SELECT count(*) FROM inbox WHERE done=0").fetchone()[0] == 0


@pytest.mark.parametrize(
    "lines",
    [
        {"L": {"line_id": "SHIP"}},
        {"L": "bad"},
        [{"line_id": "L"}, {"line_id": "L"}],
        None,
    ],
)
def test_ambiguous_or_invalid_lines_rejected(lines):
    with pytest.raises((ValueError, TypeError)):
        order_lines({"lines": lines})


@pytest.mark.asyncio
async def test_nested_identity_and_history_mismatch(change):
    change.order["id"] = "other"
    await change.send("owner", 10, ticket="wrong-order")
    assert change.calls[-1][1]["status"] == "waiting_on_customer"
    change.order["id"] = "O"
    change.customer_returns = AsyncMock(
        return_value=ok(customer="other", count=0, days=90)
    )
    change.app.attempts_limit = 1
    assert (await change.send("history", 10, ticket="wrong-history"))[
        "status"
    ] == "deferred"
    assert not change.payments()
