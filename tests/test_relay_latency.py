"""Exercise the listener offline. No network, real credentials or live storage."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from verified_delivery_harness.storage import Storage


@pytest.fixture
def relay_fixture(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("SIMHOURS_REGISTRATION_SECRET", "fixture")
    monkeypatch.setenv("HALDEN_ATTEMPT", "offline")
    monkeypatch.setenv("SIMHOURS_RELAY_URL", "https://example.invalid/mcp")
    monkeypatch.setenv("SIMHOURS_RELAY_KEY", "unused")
    from verified_delivery_harness import relay

    monkeypatch.setattr(relay, "storage", Storage(str(tmp_path / "outbox.sqlite3")))
    return relay


@pytest.mark.asyncio
async def test_reply_does_not_queue_behind_poll(relay_fixture, monkeypatch, caplog):
    relay = relay_fixture
    polling = asyncio.Event()
    replied = asyncio.Event()
    channels = []
    closed = []

    class Channel:
        def __init__(self):
            self.lock = asyncio.Lock()
            self.calls = []

        async def list_tools(self):
            return []

        async def call_tool(self, name, arguments, read_timeout_seconds):
            async with self.lock:
                self.calls.append(name)
                if name == "endpoint_inbox_next":
                    if len(self.calls) == 1:
                        result = {
                            "item": {
                                "kind": "call",
                                "message_id": "private-id",
                                "tool": "order_status",
                                "args": {"order_id": "synthetic"},
                            }
                        }
                    else:
                        polling.set()
                        await asyncio.Event().wait()
                else:
                    assert name == "endpoint_reply"
                    assert arguments["output"] == {"state": "queued"}
                    replied.set()
                    result = {"status": "accepted"}
                return SimpleNamespace(structured_content=result)

    @asynccontextmanager
    async def session(self):
        channel = Channel()
        channels.append(channel)
        owner = asyncio.current_task()
        try:
            yield channel
        finally:
            assert asyncio.current_task() is owner
            closed.append(channel)

    async def handler(order_id):
        await polling.wait()
        return {"state": "queued"}

    monkeypatch.setattr(relay.WorldClient, "session", session)
    monkeypatch.setitem(relay.FACTORY_TOOLS, "order_status", handler)
    with caplog.at_level(logging.INFO, logger="relay.timing"):
        listener = asyncio.create_task(relay.poll())
        try:
            await asyncio.wait_for(replied.wait(), 2)
            assert [c.calls for c in channels] == [
                ["endpoint_inbox_next"] * 2,
                ["endpoint_reply"],
            ]
            with relay.storage.connection() as c:
                assert (
                    c.execute("SELECT status FROM relay_outbox").fetchone()[0]
                    == "accepted"
                )
        finally:
            listener.cancel()
            with pytest.raises(asyncio.CancelledError):
                await listener
    assert closed == channels[::-1]
    assert "handler_ms=" in caplog.text and "transport_ms=" in caplog.text
    assert "private-id" not in caplog.text


@pytest.mark.asyncio
async def test_pending_replay_uses_reply_session(relay_fixture):
    relay = relay_fixture
    with relay.storage.connection() as c:
        c.execute(
            "CREATE TABLE relay_outbox(mid TEXT PRIMARY KEY, reply TEXT, status TEXT)"
        )
        c.execute(
            "INSERT INTO relay_outbox VALUES(?,?,NULL)",
            ("prior", json.dumps({"message_id": "prior", "output": {}})),
        )
    started = asyncio.Event()

    class Inbox:
        async def call_tool(self, name, **kwargs):
            assert name == "endpoint_inbox_next"
            started.set()
            await asyncio.Event().wait()

    class Replies:
        async def call_tool(self, name, arguments, **kwargs):
            assert name == "endpoint_reply" and arguments["message_id"] == "prior"
            return SimpleNamespace(structured_content={"status": "duplicate"})

    task = asyncio.create_task(relay.listen(Inbox(), Replies()))
    try:
        await asyncio.wait_for(started.wait(), 2)
        with relay.storage.connection() as c:
            assert (
                c.execute("SELECT status FROM relay_outbox").fetchone()[0]
                == "duplicate"
            )
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
