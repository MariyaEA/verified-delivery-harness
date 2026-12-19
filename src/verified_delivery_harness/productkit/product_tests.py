"""Product tests, generated from mold.json. Copied as tests/test_product.py.

Data-driven: every worked example in the mold is replayed against the real
engine with an in-memory World. No wall-clock assertions: ordering and
completion are checked on recorded calls, never on elapsed time.
"""

import asyncio
import json
from pathlib import Path

import pytest
from product import spec
from product.engine import Engine, SqliteStore, due_slots
from product.fakeworld import FakeWorld

ROOT = Path(__file__).resolve().parents[1]
MOLD = spec.Mold.model_validate(json.loads((ROOT / "product" / "mold.json").read_text()))
CATALOG = json.loads((ROOT / "product" / "catalog.json").read_text())


def run(coro):
    return asyncio.run(coro)


def test_mold_validates_against_documented_catalog():
    assert spec.validate(MOLD, CATALOG) == []


def test_every_requirement_has_a_rule():
    covered = {i for r in MOLD.rules for i in r.requirement_ids}
    assert {r.id for r in MOLD.requirements} <= covered


def test_defaults_are_explicit():
    for d in MOLD.decisions:
        assert d.default == (d.id in MOLD.defaults)
        assert d.default or d.evidence


@pytest.mark.parametrize("example", MOLD.examples, ids=lambda e: e.id)
def test_example(example, tmp_path):
    world = FakeWorld(example.world, approval_status=example.approval, flow=MOLD.approvals)
    store = SqliteStore(tmp_path / "p.sqlite3")
    model = example.model

    async def interpreter(_fields, _text):
        return model

    async def handle(engine):
        if example.event.startswith("schedule:"):
            return await engine.run_schedule(example.event.split(":", 1)[1], example.payload["slot"])
        return await engine.handle(example.event, example.payload, "2026-01-01T00:00:00Z")

    async def go():
        engine = Engine(MOLD, world, store, interpreter)
        status, _ = await handle(engine)
        if status == "deferred" and example.approval in ("approved", "rejected") and MOLD.approvals:
            for aid in [a["approval_id"] for a in store.approvals() if a["status"] == "pending"]:
                status, _ = await engine.handle(MOLD.approvals.decided_event, {"approval_id": aid}, None)
        return status

    status = run(go())
    if example.expect_status:
        assert status == example.expect_status
    effects = world.effects()
    for expected in example.expect_effects:
        assert any(
            tool == expected["tool"]
            and all(args.get(k) == v for k, v in expected.get("args", {}).items())
            for tool, args in effects
        ), expected
    for tool in example.forbid_tools:
        assert all(t != tool for t, _ in effects)
    # Replaying the event, with a fresh engine on the same store, adds nothing.
    before = world.digest()
    run(handle(Engine(MOLD, world, store, interpreter)))
    assert world.digest() == before


def test_schedule_slots_are_identities():
    for rule in MOLD.rules:
        if rule.trigger.kind != "schedule":
            continue
        slots = due_slots(rule, "2026-01-01T00:00:00Z", "2026-01-03T00:00:00Z")
        assert slots == sorted(set(slots))
        assert due_slots(rule, "2026-01-03T00:00:00Z", "2026-01-03T00:00:00Z") == []
