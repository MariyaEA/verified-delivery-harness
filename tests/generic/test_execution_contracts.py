"""Offline replay of the failed solar build and independent repair-gate regressions."""
import asyncio
import json
import re
from pathlib import Path

import pytest
from conftest import PRODUCT, Harness
from fixtures.grid import CHANGE, ORDER, TOOLS, Grid, Offline

from verified_delivery_harness.generic.catalog import app_catalog
from verified_delivery_harness.generic.examiner import Examiner
from verified_delivery_harness.generic.pipeline import GateFailed
from verified_delivery_harness.productkit import spec

CAPTURE = Path(__file__).parents[1] / "fixtures/grid_live_mold.json"


def solar(tmp_path, provider):
    h = Harness(tmp_path, provider=provider)
    h.world = Grid()
    h.traffic = h.make_traffic()
    h.pipeline = h.make_pipeline()
    return h


def simulated_negatives(data):
    """Simulated, not captured: the follow-up answer the scheduled-pair gate
    asks for. The captures gave each scheduled requirement only a positive
    example; this adds its negative two hours earlier (an instant the stated
    daily time rules out) with the same evidence, forbidding the same tools."""
    from datetime import datetime, timedelta

    need = {m["requirement"] for m in data["obligations_to_cover"] if m.get("need")}
    out, done = [], set()
    for ex in data["existing_examples"]:
        rid = (ex["requirement_ids"] or [None])[0]
        if rid in need and rid not in done and ex["event"].startswith("schedule:") and ex["expect_effects"]:
            slot = datetime.fromisoformat(ex["payload"]["slot"]) - timedelta(hours=2)
            out.append(dict(ex, id=f"{ex['id']}-off", requirement_ids=[rid], expect_effects=[], approval=None,
                            expect_status=None, payload={"slot": slot.strftime("%Y-%m-%dT%H:%M:%SZ")},
                            forbid_tools=sorted({e["tool"] for e in ex["expect_effects"]})))
            done.add(rid)
    return json.dumps({"examples_json": json.dumps(out)}), {}


class Replay:
    async def generate(self, model, system, data, schema):
        saved = json.loads(CAPTURE.read_text())
        assert data["execution_contract"] == spec.EXECUTION_CONTRACT
        if "requirements_to_cover" in data:
            return simulated_negatives(data)
        if "baseline_requirements" in data:
            return json.dumps({"examples_json": json.dumps(saved["examples"])}), {}
        # The first answer reproduces the captured unsupported field. Model the
        # builder's schema repair without changing any outcome or policy.
        if "validation_errors" in data:
            assert "unsupported event field due" in str(data["validation_errors"])
            saved["rules"] = json.loads(json.dumps(saved["rules"]).replace("event.due", "event.slot"))
        return json.dumps({"plan_json": json.dumps(saved)}), {}


@pytest.mark.asyncio
async def test_captured_plan_replay(harness, tmp_path):
    original = spec.Mold.model_validate_json(CAPTURE.read_text())
    errors = spec.validate(original, app_catalog(TOOLS))
    assert any("unsupported event field due" in e for e in errors)
    assert any("payload.slot" in e for e in errors)
    h = solar(tmp_path / "replay", Replay())
    await h.build(h.order(client_name=original.client_name, request_text=ORDER))
    product = h.traffic.product(PRODUCT, "1.0.0")
    # The captured examples, plus the simulated negative the scheduled pair needs.
    added = product.mold.examples[len(original.examples):]
    assert [e.id for e in added] and all(e.id.endswith("-off") and not e.expect_effects for e in added)
    for ex, captured in zip(product.mold.examples[:len(original.examples)], original.examples, strict=True):
        assert ex.model_dump(exclude={"payload"}) == captured.model_dump(exclude={"payload"})
        assert list(ex.payload.values()) == list(captured.payload.values())
    examiner = Examiner(tmp_path / "private")
    ex = product.mold.examples[1].model_dump()
    for state in (None, "pending", "approved", "rejected"):
        result = await examiner.scenario(product, product.mold_data, ex, approval=state, repeats=2)
        assert result["statuses"] == (["deferred"] * 2 if state in (None, "pending") else ["handled"] * 2)
        assert result["world"].sends("open_review") == 1
        assert result["world"].sends("post_units") == int(state == "approved")
    assert await h.deliver("tamper", "meter.closed", "2026-03-13T07:58:00Z", {"batch": "C"})
    await h.settle()
    assert h.traffic.outcome(PRODUCT, "tamper")["status"] == "deferred"
    assert not h.world.writes


class FaultyBuilder(Offline):
    def __init__(self):
        self.feedback = []
        self.correct = None

    async def generate(self, model, system, data, schema):
        assert data["execution_contract"] == spec.EXECUTION_CONTRACT
        if "feedback" in data:
            self.feedback.append(data["feedback"])
            assert not any(key in data for key in ("checks", "report", "mutations"))
            # Attempting to remove examples in the replacement must have no effect.
            return json.dumps({"plan_json": json.dumps({**self.correct, "examples": []})}), {}
        raw, usage = await super().generate(model, system, data, schema)
        if "baseline_requirements" in data:
            return raw, usage
        answer = json.loads(raw)
        self.correct = json.loads(answer["plan_json"])
        broken = json.loads(answer["plan_json"])
        if data["previous_rules"]:
            broken["rules"][0]["amount"] = "reads.m.kwh * 5"
        else:
            # The audit moves off its due time: the example's instant now runs nothing.
            broken["rules"][1]["trigger"]["daily_at"] = "12:00"
        return json.dumps({"plan_json": json.dumps(broken)}), usage


@pytest.mark.asyncio
async def test_new_and_changed_builds_require_reverified_replacement(harness, tmp_path):
    builder = FaultyBuilder()
    h = solar(tmp_path / "rebuild", builder)
    order = h.order(request_text=ORDER, client_name="Solar")
    base = await h.build(order)
    h.heartbeat()
    change = await h.build(dict(order, kind="change", order_id="grid-change", request_text=CHANGE,
                                virtual_now="2026-03-14T07:00:00Z"))
    # Both defects are caught by the product's own tests, which run what is due
    # at each example's instant; the builder learns only example positions.
    assert len(builder.feedback) == 2 and all(f["gate"] == "product_tests" and f["example_indexes"]
                                               for f in builder.feedback)
    for oid, release in [(order["order_id"], base), ("grid-change", change)]:
        version = release["version"]
        folder = h.root / "orders" / oid
        before = json.loads((folder / f"mold-{version}-first.json").read_text())
        after = json.loads((folder / f"mold-{version}.json").read_text())
        assert before["examples"] == after["examples"] and after["examples"]
        assert before["rules"] != after["rules"]
        proof = json.loads((folder / f"verification-{version}.json").read_text())
        assert proof["product_tests"]["passed"] and not proof["failed_checks"]
        assert "survived" not in proof["mutation_results"].values()
        assert (h.root / "examiner" / oid / "repair" / "export").is_dir()
    assert h.traffic.deployment.active_release(PRODUCT) == change
    assert len(h.world.reports) == 1


@pytest.mark.asyncio
async def test_pending_examples_keep_money_checks(harness, tmp_path):
    """The captured mold leaves its over-threshold example pending. The
    examiner checks that nothing pays while pending, then drives the approved
    decision itself so the payment still gets the repeated money checks."""
    h = solar(tmp_path / "pending", Replay())
    await h.build(h.order(client_name="Solstice Cooperative", request_text=ORDER))
    product = h.traffic.product(PRODUCT, "1.0.0")
    data = json.loads(json.dumps(product.mold_data))
    pending = [e["id"] for e in data["examples"] if e["approval"] in (None, "pending")
               and e["expect_status"] == "deferred" and any(x["tool"] == "open_review" for x in e["expect_effects"])]
    assert pending
    checks = {c.id: c for c in await Examiner(tmp_path / "private").behavior(product, data)}
    for ex_id in pending:
        assert checks[f"pending:{ex_id}"].passed
        assert checks[f"money_repeat:{ex_id}:approved"].passed
        assert checks[f"permanent:{ex_id}"].passed


class SlowRepair(FaultyBuilder):
    async def generate(self, model, system, data, schema):
        if "feedback" in data:
            await asyncio.sleep(5)
        return await super().generate(model, system, data, schema)


class NoRepair(FaultyBuilder):
    async def generate(self, model, system, data, schema):
        if "feedback" in data:
            self.feedback.append(data["feedback"])
            return json.dumps({"plan_json": "not json"}), {}
        return await super().generate(model, system, data, schema)


@pytest.mark.asyncio
@pytest.mark.parametrize(("builder", "message", "outcome"), [
    (SlowRepair, "Automatic repair timed out", "timeout"),
    (NoRepair, "Product tests failed", "no_valid_replacement"),
])
async def test_failed_repair_never_publishes(harness, tmp_path, builder, message, outcome):
    h = solar(tmp_path / outcome, builder())
    h.pipeline.repair_timeout = 1.0
    with pytest.raises(GateFailed, match=message):
        await h.build(h.order(request_text=ORDER, client_name="Solar"))
    rows = [e for e in h.ledger.entries() if e.get("step") == "automatic_repair"]
    assert [r["outcome"] for r in rows] == [outcome]
    assert h.traffic.deployment.active_release(PRODUCT) is None
    assert not [e for e in h.ledger.entries() if e.get("step") == "release_commit"]
    # The first candidate's failure evidence is preserved.
    first = json.loads((h.root / "orders" / "fern-1" / "product-tests-1.0.0-first.json").read_text())
    assert not first["passed"] and first["attempts"][-1]["failures"]


CHANGE_CAPTURE = Path(__file__).parents[1] / "fixtures/grid_live_change.json"
CHANGE_CAPTURE_2 = Path(__file__).parents[1] / "fixtures/grid_live_change2.json"
EXPECTED = Path(__file__).parents[1] / "fixtures/grid_expected.json"


class ChangeReplay:
    """Replays the captured real-model analysis and plans of both orders.

    Captured: requirements, decisions, examples and the first plan of each
    order. The captures used per-order requirement numbers; their labels are
    translated with the run's own recorded mapping, because the model now
    receives stable ids. Simulated, not captured: the builder's answer to the
    validator's duplicate-schedule errors, which drops the duplicating rule
    and keeps its requirement ids on the rule it duplicated."""

    def __init__(self, capture=CHANGE_CAPTURE):
        self.saved = json.loads(capture.read_text())
        self.calls = []

    async def generate(self, model, system, data, schema):
        if schema.__name__ == "AnalysisEnvelope":
            if "requirements_to_cover" in data:
                self.calls.append("cover")
                return simulated_negatives(data)
            order = self.saved["change" if "previous_decisions" in data else "base"]
            part = json.loads(json.dumps(order["analysis"]))
            for ex in part["examples"]:
                ex["requirement_ids"] = [order["ids"].get(i, i) for i in ex["requirement_ids"]]
            self.calls.append("refine")
            return json.dumps({k + "_json": json.dumps(part[k]) for k in ("requirements", "decisions", "examples")}), {}
        if schema.__name__ == "PlanEnvelope":
            plan = json.loads(json.dumps(self.saved["change" if data.get("previous_rules") else "base"]["plan"]))
            errors = " ".join(data.get("validation_errors") or [])
            self.calls.append("plan-fix" if errors else "plan")
            for dup, kept in re.findall(r"rule (\S+): duplicates scheduled work of rule (\S+)", errors):
                gone = next(r for r in plan["rules"] if r["id"] == dup)
                plan["rules"].remove(gone)
                keep = next(r for r in plan["rules"] if r["id"] == kept)
                keep["requirement_ids"] += [i for i in gone["requirement_ids"] if i not in keep["requirement_ids"]]
            return json.dumps({"plan_json": json.dumps(plan)}), {}
        return "not captured", {}


@pytest.mark.asyncio
@pytest.mark.parametrize("capture", [CHANGE_CAPTURE, CHANGE_CAPTURE_2], ids=["run1-e1cb9b3", "run2-3f3944d"])
async def test_captured_failed_change_now_completes(harness, tmp_path, capture):
    """Both real-model changes that failed now complete offline: activation,
    one live report, post-change settlement and both scheduled audits match
    the independent expectations."""
    first_run = capture == CHANGE_CAPTURE
    if first_run:
        original = spec.Mold.model_validate({
            **json.loads(CAPTURE.read_text()), **json.loads(capture.read_text())["change"]["plan"], "examples": []})
        assert any("duplicates scheduled work" in e for e in spec.validate(original, app_catalog(TOOLS)))

    provider = ChangeReplay(capture)
    h = solar(tmp_path / "change", provider)
    world = h.world
    expected = json.loads(EXPECTED.read_text())
    order = h.order(client_name="Solstice Cooperative", request_text=ORDER, virtual_now="2026-03-13T07:55:00Z")
    await h.build(order)

    def settled():
        return [[t, a["batch"], a["quantum"]] for t, a in world.writes.values() if "quantum" in a]

    async def send(rid, kind, body, now="2026-03-13T08:00:00Z"):
        await h.deliver(rid, kind, now, body)
        await h.settle()

    for i, batch in enumerate("AABBC"):
        await send(str(i), "meter.closed", {"batch": batch})
    assert settled() == expected["before"]
    world.verdict = "approved"
    for rid in ("one", "two"):
        await send(rid, "review.closed", {"ticket": "T1"})
    assert settled() == expected["after_approval"]

    h.heartbeat()
    change = await h.build(dict(order, kind="change", order_id="grid-change", request_text=CHANGE,
                                virtual_now="2026-03-14T07:00:00Z"))
    analysis = json.loads((h.root / "orders" / "grid-change" / "analysis.json").read_text())
    # The model's mislabels are corrected from evidence and observable behavior:
    # the audit example to the audit requirement, approval examples to the
    # requirement whose approval obligation they show. Nothing is invented.
    moves = {(c["from"], c["to"]) for c in analysis["mapping_corrections"]}
    assert ("REQ-7", "REQ-8") in moves and ("REQ-6", "REQ-7") in moves
    assert all(c["evidence"]["quote"] for c in analysis["mapping_corrections"])
    # The only follow-up asked for is the scheduled pair's negative example.
    assert analysis["uncovered"] == [] and all(m.get("need") for m in analysis["uncovered_obligations"])
    assert provider.calls.count("plan-fix") == (1 if first_run else 0)
    mold = spec.Mold.model_validate_json((h.root / "orders" / "grid-change" / "mold-1.1.0.json").read_text())
    assert len([r for r in mold.rules if r.trigger.kind == "schedule"]) == 1  # no duplicate audit
    proof = json.loads((h.root / "orders" / "grid-change" / "verification-1.1.0.json").read_text())
    assert proof["product_tests"]["passed"] and not proof["failed_checks"]
    assert "survived" not in proof["mutation_results"].values()
    assert proof["mutation_results"]["duplicate_schedule"] == "killed"
    assert h.traffic.deployment.active_release(PRODUCT) == change and change["version"] == "1.1.0"
    assert len(world.reports) == 1

    await send("changed", "meter.closed", {"batch": "D"}, "2026-03-14T08:00:00Z")
    await send("repeat", "clock.tick", {}, "2026-03-14T08:00:00Z")
    assert settled() == expected["after_change"]
    assert [a["slot"] for t, a in world.writes.values() if t == "audit_grid"] == expected["audits"]


class NoOracle(Offline):
    """A requirement the analysis leaves without an executable example, even when asked again."""
    def __init__(self):
        self.cover_requests = []

    async def generate(self, model, system, data, schema):
        if "requirements_to_cover" in data:
            self.cover_requests.append([r["id"] for r in data["requirements_to_cover"]])
            return json.dumps({"examples_json": "[]"}), {}
        raw, usage = await super().generate(model, system, data, schema)
        if "baseline_requirements" in data:
            examples = json.loads(json.loads(raw)["examples_json"])
            return json.dumps({"examples_json": json.dumps(examples[1:])}), usage
        return raw, usage


@pytest.mark.asyncio
async def test_missing_oracle_goes_back_to_analysis_and_stops_before_generation(harness, tmp_path):
    provider = NoOracle()
    h = solar(tmp_path / "uncovered", provider)
    with pytest.raises(GateFailed, match="Requirement without an executable example"):
        await h.build(h.order(request_text=ORDER, client_name="Solar"))
    assert len(provider.cover_requests) == 2 and all(len(r) == 1 for r in provider.cover_requests)
    steps = [(e["stage"], e.get("step"), e["outcome"]) for e in h.ledger.entries()]
    assert ("analysis", "coverage", "uncovered") in steps
    assert not any(stage in ("planning", "implementation", "evaluation") for stage, _, _ in steps)


class Untraced(Offline):
    """Correct behavior, but the first plan lists one requirement on the wrong rule."""
    def __init__(self):
        self.feedback = []
        self.correct = None

    async def generate(self, model, system, data, schema):
        if "feedback" in data:
            self.feedback.append(data["feedback"])
            return json.dumps({"plan_json": json.dumps(self.correct)}), {}
        raw, usage = await super().generate(model, system, data, schema)
        if "baseline_requirements" in data or "requirements" not in data:
            return raw, usage
        self.correct = json.loads(json.loads(raw)["plan_json"])
        plan = json.loads(json.loads(raw)["plan_json"])
        moved = plan["rules"][0]["requirement_ids"].pop(0)
        plan["rules"][1]["requirement_ids"].append(moved)
        return json.dumps({"plan_json": json.dumps(plan)}), usage


@pytest.mark.asyncio
async def test_repair_is_told_traceability_not_business_logic(harness, tmp_path):
    builder = Untraced()
    h = solar(tmp_path / "trace", builder)
    release = await h.build(h.order(request_text=ORDER, client_name="Solar"))
    assert builder.feedback == [{"gate": "traceability", "untraced_requirements": ["REQ-1"]}]
    assert release["version"] == "1.0.0"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["gate", "advisory"])
async def test_a_required_cross_check_that_cannot_run_is_never_silent(harness, tmp_path, monkeypatch, mode):
    monkeypatch.setenv("HARNESS_EXAMINER_CROSSCHECK", mode)
    h = solar(tmp_path / mode, Offline())  # the offline builder gives no cross-check answer
    if mode == "gate":
        with pytest.raises(GateFailed, match="Independent cross-check unavailable"):
            await h.build(h.order(request_text=ORDER, client_name="Solar"))
        assert h.traffic.deployment.active_release(PRODUCT) is None
    else:
        await h.build(h.order(request_text=ORDER, client_name="Solar"))
        proof = json.loads((h.root / "orders" / "fern-1" / "verification-1.0.0.json").read_text())
        assert proof["independent_crosscheck"].startswith("unavailable (")
