"""Offline preflight. Synthetic examples exercise invariants independent of client answers."""
import json
from pathlib import Path

import pytest

from verified_delivery_harness.generic import planning, realism
from verified_delivery_harness.generic.examiner import ExaminerWorld
from verified_delivery_harness.productkit import expr, spec
from verified_delivery_harness.productkit.engine import Engine, SqliteStore
from verified_delivery_harness.productkit.fakeworld import FakeWorld


def sample():
    evidence = [{"source": "policy", "ref": "page:service", "quote": "Reply with the region."}]
    return spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "parcel", "client_name": "Parcel",
        "requirements": [{"id": "REQ-1", "text": "Reply with the region.", "evidence": evidence}],
        "decisions": [], "examples": [{"id": "EX-1", "event": "parcel.created",
          "payload": {"parcel_id": "P"}, "requirement_ids": ["REQ-1"], "evidence": evidence}],
        "rules": [{"id": "route", "title": "Route", "requirement_ids": ["REQ-1"],
          "trigger": {"kind": "event", "event": "parcel.created"}, "subject": "event.parcel_id",
          "when": "event.parcel_id == 'P'",
          "reads": [{"name": "parcel", "tool": "parcel_get", "args": {"id": "=event.parcel_id"}},
                    {"name": "office", "tool": "office_get", "args": {"id": "=reads.parcel.office_id"}},
                    {"name": "region", "tool": "region_get", "args": {"id": "=reads.office.region_id"}}],
          "steps": [{"tool": "reply", "args": {"text": "=reads.region.name"}}]}]})


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [False, True])
async def test_step_only_reads_resolve_whole_chain_only_on_selected_branch(tmp_path, selected):
    m = sample()
    world = FakeWorld({"parcel_get": {"P": {"office_id": "B"}},
                       "office_get": {"B": {"region_id": "R"}},
                       "region_get": {"R": {"name": "East"}}})
    engine = Engine(m, world, SqliteStore(tmp_path / "offline.db"), None)
    status, _ = await engine.handle("parcel.created", {"parcel_id": "P" if selected else "Q"}, None)
    assert status == "handled"
    assert [tool for _, tool, _ in world.calls] == (
        ["parcel_get", "office_get", "region_get", "reply"] if selected else [])
    assert world.effects() == ([("reply", {"text": "East"})] if selected else [])


@pytest.mark.parametrize("source", ["documented", "observed"])
def test_unrelated_event_cannot_supply_missing_required_field(source):
    m = sample()
    m.rules[0].when = "event.office_id != ''"
    fields = (realism.documented_event_fields([], "office.closed webhook supplies office_id")
              if source == "documented" else
              realism.observed_event_fields([["office.closed", "2026-01-01", {"office_id": "B"}]]))
    assert "office_id" in fields["office.closed"]
    assert not realism.plan_findings(m, {"parcel.created": {"office_id"}})
    assert any("event.office_id" in e for e in realism.plan_findings(m, fields))


@pytest.mark.asyncio
@pytest.mark.parametrize("world_type", [FakeWorld, ExaminerWorld])
async def test_no_argument_fixture_parity(world_type):
    world = world_type({"hours": {"single": {"open": True}}, "regions": {"east": {}, "west": {}}})
    assert (await world.read("hours", {}))["data"] == {"open": True}
    assert not (await world.read("hours", {"id": "other"}))["ok"]
    assert not (await world.read("regions", {}))["ok"]


def test_long_expression_boundary():
    text = "true".ljust(1000)
    assert expr.evaluate(text, {}) is True
    with pytest.raises(expr.ExprError, match="too long"):
        expr.parse(text + " ")


def test_attempt_four_fallback_routes_saved_examples_without_inventing_oracles():
    root = Path(__file__).resolve().parents[2]
    saved = spec.Mold.model_validate_json(
        (root / "verification/larkspur/larkspur-final-4/mold-1.0.0.json").read_text())
    tools = json.loads((root / "tests/fixtures/larkspur_attempt2.json").read_text())["tools"]
    analysis = {k: getattr(saved, k) for k in ("decisions", "examples", "requirements", "defaults", "open_questions")}
    frozen = [ex.model_dump() for ex in saved.examples]
    candidate = planning.deterministic_new(saved.product_id, saved.client_name, analysis, tools, saved.version)
    triggers = {r.trigger.event for r in candidate.rules}
    assert {ex.event for ex in saved.examples} <= triggers
    assert [ex.model_dump() for ex in candidate.examples] == frozen
    assert not spec.validate(candidate, planning.app_catalog(tools))
    assert not realism.plan_findings(candidate)


def test_build_only_cli_is_excluded_from_runtime_override(monkeypatch):
    from verified_delivery_harness.generic import models

    monkeypatch.setenv("HARNESS_MODEL_PROVIDERS", "claude-code,gemini")
    monkeypatch.setenv("HARNESS_RUNTIME_ROUTE", "claude-code:sonnet,gemini:small")
    assert models.runtime_route() == [("gemini", "small")]
    assert models.RuntimeInterpreter([("claude-code", "sonnet")]).chain == []


@pytest.mark.parametrize("group", ["steps", "handoff", "otherwise", "on_rejected"])
def test_decision_reference_never_authorizes_money_in_any_branch(group):
    m = sample()
    m.decisions = [spec.Decision(id="desk", topic="desk", kind="text", value="staff", default=True)]
    m.defaults = ["desk"]
    rule = m.rules[0]
    rule.requirement_ids = ["decision:desk"]
    setattr(rule, group, [spec.Step(tool="refund", args={"amount_cents": "=amount"},
                                   amount_arg="amount_cents", money=True)])
    errors = spec.validate(m, {"refund": {"inputSchema": {"properties": {"amount_cents": {"type": "integer"}}}}})
    assert any("unknown or missing requirement ids" in error for error in errors)


def test_attempt_four_mapping_detects_each_removed_requirement_group():
    from verified_delivery_harness.generic import analysis

    root = Path(__file__).resolve().parents[2]
    saved = spec.Mold.model_validate_json(
        (root / "verification/larkspur/larkspur-final-4/mold-1.0.0.json").read_text())
    tools = json.loads((root / "tests/fixtures/larkspur_attempt2.json").read_text())["tools"]
    for removed in [None, *(r.id for r in saved.requirements)]:
        examples = [ex.model_copy(deep=True) for ex in saved.examples if removed not in ex.requirement_ids]
        _, unlabeled, obligations = analysis.check_mapping(
            saved.requirements, examples, saved.decisions, {t["name"] for t in tools})
        assert not unlabeled
        missing = analysis.uncovered_obligations(obligations, [ex.model_dump() for ex in examples])
        assert {item["requirement"] for item in missing} == ({removed} if removed else set())


@pytest.mark.asyncio
@pytest.mark.parametrize("optional", [False, True])
async def test_temporary_lookup_outage_cannot_trigger_absence_effect(tmp_path, optional):
    from verified_delivery_harness.productkit.engine import TransientError

    class Unavailable(FakeWorld):
        async def read(self, tool, args):
            return {"ok": False, "error": {"code": "503"}}

    m = sample()
    rule = m.rules[0]
    rule.reads = rule.reads[:1]
    rule.reads[0].optional = optional
    rule.when = "reads.parcel == null"
    rule.steps[0].args = {"text": "No parcel found"}
    world = Unavailable()
    engine = Engine(m, world, SqliteStore(tmp_path / "offline.db"), None)
    with pytest.raises(TransientError):
        await engine.handle("parcel.created", {"parcel_id": "P"}, None)
    assert world.effects() == [], "A temporary outage is insufficient evidence that a record is absent"

    if optional:
        # The same branch must still run on a confirmed missing record.
        missing = FakeWorld()
        retry = Engine(m, missing, engine.store, None)
        await retry.handle("parcel.created", {"parcel_id": "P"}, None)
        assert missing.effects() == [("reply", {"text": "No parcel found"})]
