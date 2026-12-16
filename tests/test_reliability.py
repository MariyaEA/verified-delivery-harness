"""All World interactions here use memory streams or mocks."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anyio
import pytest
from mcp import ClientSession
from test_traffic import Desk, ok

from verified_delivery_harness.attempt import budget, check_order, database, directory
from verified_delivery_harness.diagnostics import describe_error
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.world_client import WorldClient


@pytest.fixture
def desk(tmp_path):
    return Desk(tmp_path)


def query(desk, sql):
    with desk.db.connection() as c:
        return c.execute(sql).fetchall()


@asynccontextmanager
async def memory_session():
    incoming, reader = anyio.create_memory_object_stream(1)
    writer, outgoing = anyio.create_memory_object_stream(1)
    async with incoming, outgoing, ClientSession(reader, writer) as sdk:
        yield sdk


@pytest.mark.asyncio
async def test_real_sdk_wraps_and_batch_preserves_original(monkeypatch):
    with pytest.raises(ExceptionGroup) as caught:
        async with memory_session():
            raise TypeError("Unknown kit composition")
    assert isinstance(caught.value.exceptions[0], TypeError)
    client = WorldClient("unused", "unused")
    monkeypatch.setattr(client, "session", memory_session)
    with pytest.raises(TypeError, match="Unknown kit composition"):
        async with client.batch():
            raise TypeError("Unknown kit composition")


@pytest.mark.asyncio
async def test_batch_concurrency_cancellation_and_inherited_context(monkeypatch):
    client = WorldClient("unused", "unused")
    owners = []
    closed = []

    @asynccontextmanager
    async def session():
        owner = asyncio.current_task()
        owners.append(owner)
        async with memory_session() as sdk:
            try:
                yield sdk
            finally:
                assert owner is asyncio.current_task()
                closed.append(owner)

    monkeypatch.setattr(client, "session", session)
    started = asyncio.Event()

    async def child(parent):
        async with client.connection() as other:
            assert other is not parent
        async with client.batch(), client.connection() as own:
            assert own is not parent
            started.set()
            await asyncio.Event().wait()

    async with client.batch(), client.connection() as parent:
        task = asyncio.create_task(child(parent))
        await asyncio.wait_for(started.wait(), 1)
        async with client.connection() as current:
            assert current is parent
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with client.connection() as current:
            assert current is parent
    assert len(owners) == len(closed) == 3


@pytest.mark.asyncio
async def test_schema_once_per_identity_and_one_session_per_batch(desk, monkeypatch):
    calls = []

    @asynccontextmanager
    async def session(self):
        calls.append("open")

        async def listed():
            calls.append("list")
            return SimpleNamespace(tools=[], next_cursor=None)

        yield SimpleNamespace(list_tools=listed)

    monkeypatch.setattr(WorldClient, "session", session)
    for credential in ("a", "a", "b"):
        async with desk.app.application(
            "P", {"mcp_url": "unused", "app_token": credential}
        ):
            pass
    assert calls == ["open", "list", "open", "open", "list"]


def test_nested_redaction():
    try:
        raise KeyError("remaining")
    except KeyError as exc:
        info = describe_error(
            ExceptionGroup(
                "private",
                [
                    ExceptionGroup("private", [exc]),
                    RuntimeError("Bearer private https://private"),
                ],
            )
        )
    assert "private" not in json.dumps(info)
    leaf = info["children"][0]["children"][0]
    assert leaf["message"] == "missing field remaining"
    assert "test_reliability.py:" in leaf["locations"][-1]


@pytest.mark.asyncio
async def test_exhausted_job_diagnostics(desk, caplog):
    desk.app.attempts_limit = 3
    desk.app.backoff = 0.001
    desk.get_order = AsyncMock(
        side_effect=ExceptionGroup(
            "private",
            [
                KeyError("remaining"),
                ExceptionGroup("private", [ValueError("Bearer private")]),
            ],
        )
    )
    assert (await desk.send())["status"] == "deferred"
    assert tuple(
        query(desk, "SELECT attempts,done,exhausted,next_retry FROM inbox")[0]
    ) == (3, 0, 1, 0)
    rows = query(desk, "SELECT events FROM attempts_log")
    assert len(rows) == 3
    event = next(e for e in json.loads(rows[0][0]) if e["stage"] == "order")
    assert event["tool"] == "payments_get_order"
    assert event["error"]["children"][1]["children"][0]["type"] == "ValueError"
    assert "private" not in caplog.text + rows[0][0]
    desk.restart()
    desk.app.recover()
    assert not desk.app.tasks
    assert not desk.calls


@pytest.mark.asyncio
async def test_persisted_backoff_recovery(desk):
    desk.lost = True
    desk.app.backoff = 60
    task = desk.app.enqueue(
        "P", "r", "ticket.created", "2026-12-15", {"ticket_id": "T", "order_id": "O"}
    )
    await asyncio.sleep(0.05)
    job = query(desk, "SELECT attempts,next_retry,lease_until FROM inbox")[0]
    assert job[0] == 1 and 0 < job[1] - time.time() <= 30 and job[2] == 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    desk.restart()
    desk.app.recover()
    assert not desk.app.tasks
    with desk.db.connection() as c:
        c.execute("UPDATE inbox SET next_retry=0")
    desk.app.schedule_due()
    await asyncio.gather(*desk.app.tasks.values())
    assert desk.calls[0] == desk.calls[1]
    assert desk.payments() == [("payments_refund", 17200)]
    assert tuple(query(desk, "SELECT attempts,done FROM inbox")[0]) == (2, 1)


@pytest.mark.asyncio
async def test_crash_lease_and_slow_deadline(desk):
    original = desk.get_ticket
    gate = asyncio.Event()

    async def slow(ticket):
        if ticket == "T":
            await gate.wait()
        return await original(ticket)

    desk.get_ticket = slow
    data = {"ticket_id": "T", "order_id": "O"}
    result = await desk.app.deliver(
        "P", "slow", "ticket.created", "2026-12-15", data, timeout=0.02
    )
    assert result["summary"] == "Queued for processing"
    assert (await asyncio.wait_for(desk.send("fast", ticket="U"), 1))[
        "status"
    ] == "handled"
    gate.set()
    await asyncio.gather(*desk.app.tasks.values())
    assert await desk.send("slow") == result
    assert sum(x[0] for x in query(desk, "SELECT done FROM inbox")) == 2
    with desk.db.connection() as c:
        c.execute(
            "UPDATE inbox SET lease_until=?,done=0 WHERE rid='slow'",
            (time.time() + 100,),
        )
    desk.restart()
    desk.app.recover()
    await asyncio.gather(*desk.app.tasks.values())
    assert len(desk.payments()) == 2
    assert query(desk, "SELECT done FROM inbox WHERE rid='slow'")[0][0] == 1


@pytest.mark.asyncio
async def test_timeout_then_recovery(desk):
    desk.app.attempt_timeout = 0.05
    desk.app.backoff = 0.001
    original = desk.get_ticket
    first = True

    async def slow(ticket):
        nonlocal first
        if first:
            first = False
            await asyncio.sleep(1)
        return await original(ticket)

    desk.get_ticket = slow
    assert (await desk.send())["status"] == "handled"
    times = [
        json.loads(x[0])
        for x in query(desk, "SELECT events FROM attempts_log ORDER BY attempt")
    ]
    assert len(times) == 2
    assert {"ticket", "order", "history", "policy", "gemini", "financial"} <= {
        x["stage"] for x in times[1]
    }
    assert all(e["ms"] >= 0 for e in times[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("parts", [None, "absent"])
async def test_optional_parts_do_not_authorize_unknown_kit(desk, parts):
    desk.item.pop("kit_parts")
    if parts is None:
        desk.item["kit_parts"] = None
    await desk.send()
    assert not desk.payments()
    assert desk.calls[-1][1]["status"] == "waiting_on_customer"


@pytest.mark.asyncio
async def test_optional_fields(desk):
    desk.item.pop("kit_parts")
    desk.item["parts"] = []
    desk.ticket.update(merged_into=None, order_id=None, opened_at=None)
    desk.customer_returns = AsyncMock(return_value=ok(count=0, returns=None))
    assert (await desk.send())["status"] == "handled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["remaining", "refunded", "final_sale", "paid", "credited"]
)
async def test_no_defaults(desk, field):
    desk.item.pop(field)
    desk.app.attempts_limit = 1
    assert (await desk.send())["status"] == "deferred"
    assert not desk.calls


@pytest.mark.asyncio
async def test_history_missing_count(desk):
    desk.customer_returns = AsyncMock(return_value=ok(returns=[]))
    desk.app.attempts_limit = 1
    await desk.send()
    assert not desk.calls


def test_deadline():
    now = datetime.now(UTC)
    assert budget((now + timedelta(seconds=120)).isoformat(), now) == 110
    assert budget((now + timedelta(seconds=24)).timestamp() * 1000, now) == 19
    assert budget(now.isoformat(), now) == 0.01
    assert budget(None) == 110


def test_isolated_attempt(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HALDEN_ATTEMPT", "second")
    db = Storage(str(database()))
    order = {
        "run_id": "new-run",
        "order_id": "different-order",
        "product_id": "P",
        "kind": "new_product",
        "client_name": "Halden Trail",
        "world": {
            "mcp_url": "https://example.invalid",
            "app_token": "a",
            "factory_token": "b",
            "expires_at": "2099-01-01T00:00:00Z",
        },
    }
    check_order(db, order)
    db.create_order(order)
    assert db.original()["run_id"] == "new-run"
    with pytest.raises(ValueError):
        check_order(db, {**order, "run_id": "other"})
    with pytest.raises(ValueError):
        check_order(
            db,
            {
                **order,
                "world": {**order["world"], "expires_at": "2001-01-01T00:00:00Z"},
            },
        )
    monkeypatch.setenv("HALDEN_ATTEMPT", "third")
    assert Storage(str(database())).original() is None
    monkeypatch.setenv("HALDEN_ATTEMPT", "../escape")
    with pytest.raises(ValueError):
        database()


@pytest.mark.asyncio
async def test_change_during_read_decides_by_opening_time_after_retry(desk):
    """Fifth attempt: the receipt version is no longer an upper bound. This
    ticket opened on Dec 31, after the Dec 30 change, so after its failed
    read it is decided under 2.0.0 (brief: "Tickets opened after the change
    follow it"). It used to stay pinned to 1.0.0 (run 4 TK-120's cause)."""
    desk.item.update(paid=10000, remaining=10000)
    gate = asyncio.Event()
    entered = asyncio.Event()
    desk.app.backoff = 0.001
    get_ticket = desk.get_ticket

    async def paused(ticket):
        if ticket == "old" and not entered.is_set():
            entered.set()
            await gate.wait()
            raise ConnectionError
        return await get_ticket(ticket)

    desk.get_ticket = paused
    old = asyncio.create_task(desk.send("first", 41, ticket="old"))
    await asyncio.wait_for(entered.wait(), 1)
    desk.activate("2.0.0", "2026-12-30")
    new = await desk.send("second", 41, ticket="new")
    gate.set()
    first = await old
    assert (new["status"], new["served_by_version"]) == ("handled", "2.0.0")
    # The first answer may be deferred (early answer); the job finishes.
    for _ in range(200):
        if len(desk.payments()) == 2:
            break
        await asyncio.sleep(0.01)
    assert desk.payments() == [("payments_refund", 9200), ("payments_refund", 9200)]
    with desk.db.connection() as c:
        plan = c.execute("SELECT plan FROM plans WHERE ticket='old'").fetchone()[0]
    assert '"policy_version": "2.0.0"' in plan
    assert first["status"] in ("handled", "deferred")


@pytest.mark.asyncio
async def test_fresh_background_build_and_change(tmp_path, monkeypatch):
    import hashlib

    from verified_delivery_harness import pipeline
    from verified_delivery_harness.orchestrator import Orchestrator
    from verified_delivery_harness.repository import source_digest
    from verified_delivery_harness.runtime import Runtime

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HALDEN_ATTEMPT", "fresh")
    monkeypatch.delenv("HALDEN_CREATE_REPO", raising=False)
    monkeypatch.setattr(
        pipeline, "BASE_POLICY_SHA", hashlib.sha256(b"base").hexdigest()
    )
    db = Storage(str(database()))
    runtime = Runtime(db)
    factory = Orchestrator(db)
    repo = runtime.pipeline.repositories
    repo.copy_application = lambda path: None
    repo.verify = AsyncMock(return_value="mock tests")
    change = "Nov 15 through Dec 31 45-day return, 10% credit bonus, $150 approval"
    page = "base"
    seen = []

    async def publish(**kwargs):
        if kwargs["version"] == "2.0.0":
            assert (
                runtime.pipeline.deployment.active_release(product)["version"]
                == "1.0.0"
            )
        return {
            "product_id": product,
            "version": kwargs["version"],
            "notes": "Halden source " + source_digest(),
            "commit_sha": "a" * 40,
            "repo_url": "https://example.invalid/test",
        }

    repo.publish = publish

    async def call(self, name, arguments):
        seen.append(name)
        if name == "policy_read":
            return ok(page={"text": page})
        if name == "view":
            return {"ok": True, "data": {"run": {}}}
        if name == "ask_person":
            if arguments["question"].startswith("If a customer asks to return"):
                return {"ok": True, "data": {"reply": "Ask them first."}}
            if arguments["question"].startswith("To confirm: may a gift"):
                return {"ok": True, "data": {"reply": "Yes."}}
            if page == change and "exceed what the customer paid" in arguments["question"]:
                return {"ok": True, "data": {"reply": "Send bonus credits to the team for review."}}
            return {"ok": True, "data": {"reply": "mock interview"}}
        assert name == "report_change_live"
        assert runtime.pipeline.deployment.active_release(product)["version"] == "2.0.0"
        return {"ok": True}

    monkeypatch.setattr(WorldClient, "call_tool", call)
    monkeypatch.setattr(WorldClient, "list_tools", AsyncMock(return_value=[]))
    order = {
        "order_id": "new-order",
        "run_id": "fresh-run",
        "client_name": "Halden Trail",
        "kind": "new_product",
        "virtual_now": "2026-11-01",
        "request_text": "returns",
        "world": {
            "mcp_url": "https://example.invalid",
            "expires_at": "2099-12-31T00:00:00Z",
            "factory_token": "f",
            "app_token": "a",
        },
    }
    product = factory.submit_order(order).product_id
    runtime.schedule("new-order")
    assert await runtime.tasks["new-order"]
    assert db.get_order("new-order")["stage"] == "awaiting_world_notification"
    from verified_delivery_harness import business_rules

    # 5 settings got an unrelated mock answer, so each gets one follow-up
    # first; unrelated requirement answers get rephrased questions with the
    # rest of the budget, leaving room for the change order.
    from verified_delivery_harness.discovery import change_plan as plan_change
    from verified_delivery_harness.discovery import new_product_plan

    people = ["rosa", "tomas", "ivy", "sam"]
    asked = min(
        len(new_product_plan(people)) + 5 + len(business_rules.REQUIREMENTS),
        business_rules.MAX_QUESTIONS - len(plan_change(people)) - 1,
    )
    assert seen.count("ask_person") == asked
    rules = business_rules.load(db)
    assert rules.unstated_condition == "ask"
    assert rules.sources["unstated_condition"]["from"] == "discovery"
    assert rules.sources["gift_recipient_credit"]["from"] == "follow_up"
    assert rules.bonus_over_cap == "bonus"
    assert rules.sources["bonus_over_cap"]["from"] == "default"
    assert (directory() / "discovery" / "business_rules.json").exists()
    with db.connection() as c:
        c.execute("CREATE TABLE heartbeat(id INTEGER,seen REAL,digest TEXT)")
        c.execute("INSERT INTO heartbeat VALUES(1,?,?)", (time.time(), source_digest()))
    page = change
    factory.submit_order(
        {
            **order,
            "kind": "change",
            "order_id": "new-change",
            "virtual_now": "2026-12-30",
            "request_text": change,
        }
    )
    runtime.schedule("new-change")
    assert await runtime.tasks["new-change"]
    assert seen.count("report_change_live") == 1
    from verified_delivery_harness.discovery import change_plan

    total = seen.count("ask_person")
    assert total == asked + len(change_plan(["rosa", "tomas", "ivy", "sam"]))
    assert total <= business_rules.MAX_QUESTIONS
    # Fifth attempt: change-time answers are recorded after activation and
    # never change a setting; the change order's explicit values decide
    # (run 4: a generic R6 answer capped the documented holiday bonus).
    assert business_rules.load(db).bonus_over_cap == "bonus"
    decision = json.loads((directory() / "discovery" / "change_decision.json").read_text())
    assert decision["settings_changed_by_interviews"] is False
    review = json.loads((directory() / "discovery" / "change_review.json").read_text())
    assert review["asked"] == len(change_plan(["rosa", "tomas", "ivy", "sam"]))
    assert review["settings_changed"] is False
    assert seen.index("report_change_live") < len(seen) - 1  # interviews after it
    assert seen[seen.index("report_change_live") + 1 :].count("ask_person") == review["asked"]
    assert db.get_order("new-change")["state"] == "live"
