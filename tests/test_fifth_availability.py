"""Phase 4: availability and reliability (audit section 5, D9).

Run 4: three deliveries answered handled after 61-70 s were late; the
Relay re-offered unanswered messages near 30 s. Mock World only.
"""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_traffic import Desk

from verified_delivery_harness.services import ServiceResponseError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def desk(tmp_path):
    d = Desk(tmp_path)
    d.app.early_defer = 0.1
    d.app.backoff = 0.001
    return d


def slow(desk, seconds):
    for name in ("get_ticket", "get_order", "customer_returns", "write"):
        original = getattr(desk, name)

        async def delayed(*args, _original=original):
            await asyncio.sleep(seconds)
            return await _original(*args)

        setattr(desk, name, delayed)


async def settle(desk, seconds=5):
    for _ in range(int(seconds / 0.01)):
        with desk.db.connection() as c:
            if not c.execute("SELECT count(*) FROM inbox WHERE done=0 AND exhausted=0").fetchone()[0]:
                return
        await asyncio.sleep(0.01)
    raise AssertionError("jobs did not settle")


def gate(desk):
    """Hold every World call until the event is set. An implementation that
    waits for the job before answering deadlocks, so the answer proves the
    bound without measuring elapsed time."""
    opened = asyncio.Event()
    for name in ("get_ticket", "get_order", "customer_returns", "write"):
        original = getattr(desk, name)

        async def held(*args, _original=original):
            await opened.wait()
            return await _original(*args)

        setattr(desk, name, held)
    return opened


def bounds(monkeypatch):
    """The answer bounds actually handed to asyncio.wait_for."""
    seen = []
    original = asyncio.wait_for

    async def spy(awaitable, timeout):
        seen.append(timeout)
        return await original(awaitable, timeout)

    monkeypatch.setattr(asyncio, "wait_for", spy)
    return seen


async def test_slow_world_answers_deferred_in_bound_and_still_completes(desk, monkeypatch):
    opened = gate(desk)
    seen = bounds(monkeypatch)
    async with asyncio.timeout(10):  # guards a broken test only
        first = await desk.send()
    assert (first["status"], first["served_by_version"]) == ("deferred", "1.0.0")
    assert seen and seen[0] <= desk.app.early_defer
    opened.set()
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]
    assert desk.calls[-1][1]["status"] == "solved"  # every business action ran
    again = await desk.send()  # same request ID after completion
    assert again == first  # the first answer is final
    assert desk.payments() == [("payments_refund", 17200)]


async def test_fast_ticket_still_answers_handled(desk):
    assert (await desk.send())["status"] == "handled"


async def test_supplied_deadline_shorter_than_bound_is_respected(desk, monkeypatch):
    desk.app.early_defer = 5
    opened = gate(desk)
    seen = bounds(monkeypatch)
    async with asyncio.timeout(10):
        answer = await desk.app.deliver(
            "P", "r", "ticket.created", "2026-12-20T15:00:00Z", {"ticket_id": "T", "order_id": "O"},
            timeout=0.05,
        )
    assert answer["status"] == "deferred" and seen[0] <= 0.05
    opened.set()
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]


async def test_bound_is_measured_from_receipt(desk, monkeypatch):
    desk.app.early_defer = 0.5
    opened = gate(desk)
    seen = bounds(monkeypatch)
    # The item waited 0.45 s in the listener before deliver was called.
    async with asyncio.timeout(10):
        answer = await desk.app.deliver(
            "P", "r", "ticket.created", "2026-12-20T15:00:00Z", {"ticket_id": "T", "order_id": "O"},
            received=time.monotonic() - 0.45,
        )
    assert answer["status"] == "deferred" and seen[0] <= 0.05
    with desk.db.connection() as c:  # durably accepted before the answer
        assert c.execute("SELECT count(*) FROM inbox WHERE rid='r'").fetchone()[0] == 1
    opened.set()
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]


async def test_opening_burst_answers_every_delivery_in_bound_once(desk, monkeypatch):
    opened = gate(desk)
    seen = bounds(monkeypatch)
    async with asyncio.timeout(10):
        answers = await asyncio.gather(
            *(desk.send(f"r{i}", days=10, ticket=f"T{i}") for i in range(12)),
            *(desk.send(f"r{i}", days=10, ticket=f"T{i}") for i in range(12)),  # re-offers
        )
    assert {a["status"] for a in answers} == {"deferred"}
    assert seen and max(seen) <= desk.app.early_defer
    assert answers[:12] == answers[12:]
    opened.set()
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)] * 12
    solved = [a["ticket_id"] for n, a, _ in desk.calls if n == "helpdesk_set_status"]
    assert sorted(solved) == sorted(f"T{i}" for i in range(12))  # one reply each


async def test_temporary_helpdesk_outage_is_retried_to_completion(desk):
    calls = {"n": 0}
    original = desk.get_ticket

    async def flaky(ticket):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise ServiceResponseError("service_unavailable", retryable=True)
        return await original(ticket)

    desk.get_ticket = flaky
    answer = await desk.send()
    await settle(desk)
    assert answer["status"] in ("deferred", "handled")
    assert desk.payments() == [("payments_refund", 17200)]
    with desk.db.connection() as c:
        row = c.execute("SELECT attempts, done, exhausted FROM inbox").fetchone()
    assert tuple(row) == (3, 1, 0)


async def test_restart_after_deferred_answer_finishes_once(desk):
    gate = asyncio.Event()
    original = desk.get_order

    async def stuck(oid):
        await gate.wait()
        return await original(oid)

    desk.get_order = stuck
    first = await desk.send()
    assert first["status"] == "deferred"
    for task in list(desk.app.tasks.values()):
        task.cancel()
    await asyncio.sleep(0.02)
    desk.get_order = original
    desk.restart()
    desk.app.recover()
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]
    assert await desk.send() == first


async def test_model_overlaps_reads_without_changing_the_decision(desk, tmp_path):
    """The model call runs during the order and history reads; the saved
    decision is identical to a sequential run."""

    model_started = asyncio.Event()
    history_read = asyncio.Event()
    get_order = desk.get_order
    history = desk.customer_returns

    async def think(_):
        model_started.set()
        await history_read.wait()
        return desk.facts

    async def read_order(oid):
        await model_started.wait()
        return await get_order(oid)

    async def read_history(customer, days):
        result = await history(customer, days)
        history_read.set()
        return result

    (tmp_path / "ref").mkdir()
    reference = Desk(tmp_path / "ref")  # sequential model, instant reads
    await reference.send()
    desk.model.interpret.side_effect = think
    desk.get_order = read_order
    desk.customer_returns = read_history
    # Each side needs the other to progress. A sequential implementation
    # deadlocks. The timeout only bounds a broken test, never scores latency.
    async with asyncio.timeout(15):
        await desk.send()
        await asyncio.gather(*list(desk.app.tasks.values()))
    assert model_started.is_set() and history_read.is_set()
    desk.model.interpret.assert_awaited_once()
    with desk.db.connection() as c, reference.db.connection() as r:
        mine = json.loads(c.execute("SELECT plan FROM plans").fetchone()[0])
        theirs = json.loads(r.execute("SELECT plan FROM plans").fetchone()[0])
    assert mine["steps"] == theirs["steps"]
    assert {k: v for k, v in mine["record"].items() if k != "model"} == {
        k: v for k, v in theirs["record"].items() if k != "model"
    }


async def test_prefetch_error_never_preempts_a_risk_handoff(desk):
    desk.get_order = AsyncMock(side_effect=ServiceResponseError("invalid_result"))
    desk.facts.safety_incident = True
    await desk.send()
    assert desk.calls[-1][1]["status"] == "with_person"
    assert not desk.payments()


async def test_prefetched_history_for_another_customer_is_not_used(desk):
    desk.ticket["customer"] = "R"  # not the owner of a non-gift order
    await desk.send()
    assert desk.calls[-1][1]["status"] == "waiting_on_customer"
    assert not desk.payments()


# ------------------------------------------------------------ Relay layer


@pytest.fixture
def relay(desk, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("SIMHOURS_REGISTRATION_SECRET", "fixture")
    monkeypatch.setenv("HALDEN_ATTEMPT", "offline")
    from verified_delivery_harness import relay as module

    monkeypatch.setattr(module, "storage", desk.db)
    monkeypatch.setattr(module, "traffic", desk.app)
    with desk.db.connection() as c:
        c.execute("CREATE TABLE IF NOT EXISTS relay_outbox(mid TEXT PRIMARY KEY, reply TEXT, status TEXT)")
    return module


def item(mid, rid="r", deadline="2026-12-31T00:00:00Z"):
    return {
        "kind": "call",
        "message_id": mid,
        "run_id": "run",
        "tool": "deliver",
        "deadline": deadline,
        "args": {
            "product_id": "P",
            "request_id": rid,
            "kind": "ticket.created",
            "virtual_now": "2026-12-20T15:00:00Z",
            "payload": {"ticket_id": "T", "order_id": "O"},
        },
    }


class Replies:
    def __init__(self, failures=0, status="accepted"):
        self.failures = failures
        self.status = status
        self.sent = []

    async def call_tool(self, name, arguments, read_timeout_seconds):
        assert name == "endpoint_reply"
        self.sent.append(arguments)
        if self.failures:
            self.failures -= 1
            raise ConnectionError("lost")
        return SimpleNamespace(structured_content={"status": self.status})


async def test_relay_reoffer_returns_first_answer_and_no_new_effects(relay, desk):
    slow(desk, 0.05)
    replies = Replies()
    await relay.answer(replies, item("m1"), time.monotonic())
    await relay.answer(replies, item("m1"), time.monotonic())  # same message again
    await relay.answer(replies, item("m2"), time.monotonic())  # re-offer, new message
    await settle(desk)
    outputs = [r["output"] for r in replies.sent]
    assert outputs[0] == outputs[1] == outputs[2]
    assert outputs[0]["status"] == "deferred"
    assert desk.payments() == [("payments_refund", 17200)]
    with desk.db.connection() as c:
        assert c.execute("SELECT count(*) FROM relay_outbox").fetchone()[0] == 2


async def test_delayed_acknowledgement_retries_and_records_timing(relay, desk):
    replies = Replies(failures=2, status="duplicate")
    await relay.answer(replies, item("m1", deadline="2026-12-31T00:00:00Z"), time.monotonic() - 0.2)
    with desk.db.connection() as c:
        row = dict(c.execute("SELECT * FROM relay_timing").fetchone())
        status = c.execute("SELECT status FROM relay_outbox").fetchone()[0]
    assert status == "duplicate"
    assert row["ack_status"] == "duplicate" and row["ack_attempts"] == 3
    assert row["tool"] == "deliver" and row["request_id"] == "r"
    assert row["deadline"] == "2026-12-31T00:00:00Z"
    assert row["queue_ms"] >= 150 and row["handler_ms"] >= 0 and row["transport_ms"] >= 0
    assert row["received_at"] <= time.time()
    assert "Boot" not in json.dumps(row)  # no ticket or order content


async def test_failed_acknowledgement_is_recorded(relay, desk):
    replies = Replies(failures=3)
    with pytest.raises(ConnectionError):
        await relay.answer(replies, item("m1"), time.monotonic())
    with desk.db.connection() as c:
        assert c.execute("SELECT ack_status FROM relay_timing").fetchone()[0] == "failed"
        assert c.execute("SELECT status FROM relay_outbox").fetchone()[0] is None


async def test_unparseable_deadline_is_not_stored(relay, desk):
    await relay.answer(Replies(), item("m1", deadline="drop table; secret"), time.monotonic())
    with desk.db.connection() as c:
        assert c.execute("SELECT deadline FROM relay_timing").fetchone()[0] is None



async def test_accepted_ticket_survives_503_beyond_normal_retry_budget(desk):
    original = desk.get_ticket
    desk.get_ticket = AsyncMock(side_effect=[
        *[ServiceResponseError("503", retryable=True) for _ in range(5)],
        await original("T"),
    ])
    desk.app.early_defer = 0
    first = await desk.send()
    assert first["status"] == "deferred"
    await settle(desk)
    assert desk.payments() == [("payments_refund", 17200)]
    assert await desk.send() == first
