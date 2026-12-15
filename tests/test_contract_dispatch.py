"""Offline Relay dispatch with a temporary attempt and no listener."""

import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest

from verified_delivery_harness.attempt import check_order, database, directory
from verified_delivery_harness.orchestrator import Orchestrator
from verified_delivery_harness.storage import Storage

pytestmark = pytest.mark.asyncio


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("SIMHOURS_REGISTRATION_SECRET", "unit-test-only")
    monkeypatch.setenv("HALDEN_ATTEMPT", "isolated")
    monkeypatch.setenv("ENABLE_ORDER_PROCESSING", "true")
    monkeypatch.setenv("HALDEN_CREATE_REPO", "1")
    from verified_delivery_harness import relay, server

    db = Storage(str(database()))
    for module in (relay, server):
        monkeypatch.setattr(module, "storage", db)
    monkeypatch.setattr(server, "orchestrator", Orchestrator(db))
    monkeypatch.setattr(server.runtime, "schedule", Mock())
    return relay


def submission(kind="new_product", product=None):
    args = {
        "run_id": "check-run_id",
        "order_id": "check-order_id",
        "client_name": "check-client_name",
        "request_text": "check-request_text",
        "kind": kind,
        "virtual_now": "check-virtual_now",
        "world": {
            "mcp_url": "check-mcp_url",
            "expires_at": "check-expires_at",
            "factory_token": "placeholder",
            "app_token": "placeholder",
        },
    }
    if product is not None:
        args["product_id"] = product
    return {
        "tool": "submit_order",
        "kind": "call",
        "run_id": "outer-private-routing-id",
        "args": args,
    }


def real():
    item = submission()
    item["run_id"] = "real-private-run"
    item["args"].update(
        run_id=item["run_id"],
        order_id="halden-new",
        client_name="Halden Trail",
        request_text="returns",
        virtual_now="2026-12-01",
        world={
            "mcp_url": "https://example.invalid/mcp",
            "expires_at": "2099-01-01T00:00:00Z",
            "factory_token": "private-f",
            "app_token": "private-a",
        },
    )
    return item


async def test_checker_mismatch_idempotent_and_isolated(endpoint, caplog):
    item = submission()
    first = await endpoint.dispatch(item)
    assert first["accepted"] and first["product_id"]
    assert first == await endpoint.dispatch(item)
    assert "envelope=other argument=fixture equal=False check=True" in caplog.text
    assert all(
        secret not in caplog.text
        for secret in (
            "outer-private-routing-id",
            "check-run_id",
            "placeholder",
            "check-mcp_url",
        )
    )
    change = submission("change", "check-product_id")
    result = await endpoint.dispatch(change)
    assert result["accepted"] and result["product_id"] == "check-product_id"
    assert result == await endpoint.dispatch(change)
    assert not (await endpoint.dispatch(submission("change")))["accepted"]
    status = await endpoint.dispatch(
        {"kind": "call", "tool": "order_status", "args": {"order_id": "check-order_id"}}
    )
    assert status["state"] == "queued"
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() is None
    with endpoint.storage.connection() as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 0
    with closing(sqlite3.connect(directory() / "checks.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM checks").fetchone()[0] == 2
        dump = " ".join(db.iterdump())
        assert "placeholder" not in dump and "check-run_id" not in dump
    assert (await endpoint.dispatch(real()))["accepted"]
    endpoint.runtime.schedule.assert_called_once_with("halden-new")


@pytest.mark.parametrize("outer", [None, "", "wrong-private-run"])
async def test_live_run_mismatch_rejected(endpoint, outer, caplog):
    item = real()
    item["run_id"] = outer
    with pytest.raises(ValueError, match="Wrong run"):
        await endpoint.dispatch(item)
    assert "equal=False check=False" in caplog.text
    assert "private" not in caplog.text
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() is None


@pytest.mark.parametrize(
    "oid", ["check-order_id", "check-any", "local-order-attack", "CHECK-order_id"]
)
async def test_prefix_cannot_bypass_run_or_world_checks(endpoint, oid):
    item = real()
    item["args"]["order_id"] = oid
    with pytest.raises(ValueError, match="Wrong run"):
        await endpoint.dispatch({**item, "run_id": "different"})
    with pytest.raises(ValueError, match="Reserved order"):
        await endpoint.dispatch(item)
    with pytest.raises(ValueError, match="Reserved order"):
        check_order(endpoint.storage, item["args"])
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() is None


async def test_check_cannot_touch_bound_attempt_or_schedule_change(endpoint):
    first = await endpoint.dispatch(real())
    assert first == await endpoint.dispatch(real())
    row = endpoint.storage.original()
    endpoint.runtime.schedule.reset_mock()
    assert (await endpoint.dispatch(submission()))["accepted"]
    with pytest.raises(ValueError, match="cannot target"):
        await endpoint.dispatch(submission("change", first["product_id"]))
    assert (await endpoint.dispatch(submission("change", "check-product_id")))[
        "accepted"
    ]
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() == row
    change = real()
    change["args"].update(
        order_id="halden-change", kind="change", product_id=first["product_id"]
    )
    with pytest.raises(ValueError, match="Wrong run"):
        await endpoint.dispatch({**change, "run_id": "other"})
    with pytest.raises(ValueError, match="Unexpected change"):
        await endpoint.dispatch(
            {**change, "args": {**change["args"], "product_id": "other"}}
        )
    result = await endpoint.dispatch(change)
    assert result["accepted"] and result["product_id"] == first["product_id"]
    endpoint.runtime.schedule.assert_called_once_with("halden-change")


async def test_local_smoke_fixture_is_inert(endpoint):
    message = submission()
    message["args"].update(
        order_id="local-order-abc",
        run_id="local-run-abc",
        client_name="Local Test Client",
    )
    assert (await endpoint.dispatch(message))["accepted"]
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() is None


async def test_non_fixture_run_needs_independent_placeholders(endpoint):
    item = submission()
    item["args"]["run_id"] = "different-route"
    assert (await endpoint.dispatch(item))["accepted"]
    item["args"]["client_name"] = "Halden Trail"
    with pytest.raises(ValueError, match="Wrong run"):
        await endpoint.dispatch(item)
    assert endpoint.storage.original() is None
    endpoint.runtime.schedule.assert_not_called()


async def test_synthetic_change_preserves_created_product(endpoint):
    product = (await endpoint.dispatch(submission()))["product_id"]
    change = submission("change", product)
    change["args"]["order_id"] = "check-change"
    first = await endpoint.dispatch(change)
    assert first["product_id"] == product
    assert first == await endpoint.dispatch(change)
    endpoint.runtime.schedule.assert_not_called()
    assert endpoint.storage.original() is None
