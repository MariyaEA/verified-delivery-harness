"""Scheduled requirements need a passing positive example at the scheduled
instant and a passing negative one at a forbidden instant.

Captured from the Helium rehearsal (b4d3b9a): the model's negative example
"at 09:00 Nairobi the audit must not run" was correct behavior but the
examiner marked it untraced, because no rule runs in a negative scenario.
Negatives are now traced by structure (a schedule rule serves the requirement
and is not due then), never exempted."""
import json
import shutil

import pytest
from conftest import PRODUCT
from fixtures.grid import ORDER, TOOLS, Offline
from test_execution_contracts import solar

from verified_delivery_harness.generic import analysis
from verified_delivery_harness.generic.catalog import app_catalog
from verified_delivery_harness.generic.examiner import Examiner
from verified_delivery_harness.generic.pipeline import GateFailed

EVIDENCE = [{"source": "policy", "ref": "page:grid", "quote": "Every morning the audit must run at 09:00."}]


def example(eid, slot, positive):
    return {"id": eid, "requirement_ids": ["REQ-5"], "event": "schedule:audit", "payload": {"slot": slot},
            "world": {}, "model": {}, "approval": None, "expect_status": None, "evidence": EVIDENCE,
            "expect_effects": [{"tool": "audit_grid", "args": {"slot": slot}}] if positive else [],
            "forbid_tools": [] if positive else ["audit_grid"]}


def test_a_scheduled_requirement_needs_both_a_positive_and_a_negative_example():
    on, off = example("on", "2026-03-14T08:00:00Z", True), example("off", "2026-03-14T06:00:00Z", False)
    assert [m["requirement"] for m in analysis.schedule_pairs([on])] == ["REQ-5"]
    assert [m["requirement"] for m in analysis.schedule_pairs([off])] == ["REQ-5"]
    assert analysis.schedule_pairs([on, off]) == []
    assert analysis.schedule_pairs([on])[0]["need"]


async def verified_product(tmp_path):
    h = solar(tmp_path / "build", Offline())
    await h.build(h.order(request_text=ORDER, client_name="Solar"))
    export = h.root / "examiner" / "fern-1" / "export"
    checks = json.loads((h.root / "examiner" / "fern-1" / "ex1_0_0-checks.json").read_text())
    checks = checks["checks"] if isinstance(checks, dict) else checks
    return h, export, {c["id"]: c for c in checks}


@pytest.mark.asyncio
async def test_correct_product_passes_the_negative_and_the_pair(harness, tmp_path):
    h, _export, checks = await verified_product(tmp_path)
    negatives = [i for i in checks if i.startswith("assertion:") and i.endswith("-off")]
    assert negatives and all(checks[i]["passed"] for i in negatives)
    pairs = [i for i in checks if i.startswith("schedule:pair:")]
    assert pairs and all(checks[i]["passed"] for i in pairs)
    assert h.traffic.deployment.active_release(PRODUCT)["version"] == "1.0.0"


async def examine_variant(tmp_path, export, change):
    """Run the independent examiner on a copy of the verified product whose
    mold is changed the way a faulty builder would change it."""
    copy = tmp_path / "variant"
    shutil.copytree(export, copy)
    path = copy / "product" / "mold.json"
    mold = json.loads(path.read_text())
    change(mold)
    path.write_text(json.dumps(mold))
    examiner = Examiner(tmp_path / "private")
    examiner.oracles = mold["examples"]
    examiner.obligations = {r["id"] for r in mold["requirements"]}
    report = await examiner.examine(copy, mold, app_catalog(TOOLS), tag="variant")
    return report, {c["id"]: c for c in report["checks"]}


def audit_rule(mold):
    return next(r for r in mold["rules"] if r["trigger"]["kind"] == "schedule")


@pytest.mark.asyncio
async def test_negative_example_without_a_serving_rule_fails(harness, tmp_path):
    _h, export, _checks = await verified_product(tmp_path)

    def drop_rule(mold):
        # The audit rule no longer lists the scheduled requirements: nothing serves them.
        audit_rule(mold)["requirement_ids"] = []

    report, checks = await examine_variant(tmp_path, export, drop_rule)
    negatives = [c for i, c in checks.items() if i.startswith("assertion:") and i.endswith("-off")]
    assert negatives and all(not c["passed"] and "untraced" in c["detail"] for c in negatives)
    assert not any(c["passed"] for i, c in checks.items() if i.startswith("schedule:pair:"))
    assert not report["passed"]


@pytest.mark.asyncio
async def test_schedule_due_at_the_forbidden_instant_fails(harness, tmp_path):
    _h, export, _checks = await verified_product(tmp_path)

    def every_hour(mold):
        # Runs at the right time and at the forbidden one too.
        audit_rule(mold)["trigger"].update(daily_at=None, every_minutes=60)

    report, checks = await examine_variant(tmp_path, export, every_hour)
    negatives = [c for i, c in checks.items() if i.startswith("assertion:") and i.endswith("-off")]
    assert negatives and all(not c["passed"] and "due_at_forbidden_instant" in c["detail"] for c in negatives)
    assert not any(c["passed"] for i, c in checks.items() if i.startswith("schedule:pair:"))
    assert not report["passed"]


@pytest.mark.asyncio
async def test_wrong_scheduled_time_fails_the_positive_and_the_pair(harness, tmp_path):
    _h, export, _checks = await verified_product(tmp_path)

    def stale_time(mold):
        # The superseded 09:00 local time: the positive example's instant runs nothing.
        audit_rule(mold)["trigger"]["daily_at"] = "09:00"

    report, checks = await examine_variant(tmp_path, export, stale_time)
    failed = [c for i, c in checks.items() if i.startswith("assertion:") and "-off" not in i and not c["passed"]]
    assert failed and all("behavior" in c["detail"] or "untraced" in c["detail"] for c in failed)
    assert not any(c["passed"] for i, c in checks.items() if i.startswith("schedule:pair:"))
    assert not report["passed"]


class NoNegative(Offline):
    """Analysis gives only positive scheduled examples, even when asked again."""
    def __init__(self):
        self.cover_requests = []

    async def generate(self, model, system, data, schema):
        if "requirements_to_cover" in data:
            self.cover_requests.append(data["obligations_to_cover"])
            return json.dumps({"examples_json": "[]"}), {}
        raw, usage = await super().generate(model, system, data, schema)
        if "baseline_requirements" in data:
            examples = json.loads(json.loads(raw)["examples_json"])
            kept = [e for e in examples if not e["id"].endswith("-off")]
            return json.dumps({"examples_json": json.dumps(kept)}), usage
        return raw, usage


@pytest.mark.asyncio
async def test_missing_negative_goes_back_to_analysis_and_stops_before_generation(harness, tmp_path):
    provider = NoNegative()
    h = solar(tmp_path / "pair", provider)
    with pytest.raises(GateFailed, match="Requirement without an executable example"):
        await h.build(h.order(request_text=ORDER, client_name="Solar"))
    assert len(provider.cover_requests) == 2 and all(m.get("need") for r in provider.cover_requests for m in r)
    steps = [(e["stage"], e.get("step")) for e in h.ledger.entries()]
    assert not any(stage in ("planning", "implementation", "evaluation") for stage, _ in steps)


class Incremental(Offline):
    """Analysis returns only part of the examples; each follow-up round
    supplies one missing requirement's examples, so coverage needs rounds."""
    def __init__(self):
        self.full = []
        self.rounds = []

    async def generate(self, model, system, data, schema):
        if "requirements_to_cover" in data:
            want = min(m["requirement"] for m in data["obligations_to_cover"])
            self.rounds.append(want)
            return json.dumps({"examples_json": json.dumps(
                [e for e in self.full if e["requirement_ids"] == [want]])}), {}
        raw, usage = await super().generate(model, system, data, schema)
        if "baseline_requirements" in data:
            self.full = json.loads(json.loads(raw)["examples_json"])
            ids = sorted({e["requirement_ids"][0] for e in self.full})
            kept = [e for e in self.full if e["requirement_ids"][0] not in ids[:2]]
            return json.dumps({"examples_json": json.dumps(kept)}), usage
        return raw, usage


@pytest.mark.asyncio
async def test_coverage_is_completed_incrementally_in_bounded_rounds(harness, tmp_path):
    provider = Incremental()
    h = solar(tmp_path / "incremental", provider)
    release = await h.build(h.order(request_text=ORDER, client_name="Solar"))
    assert release["version"] == "1.0.0"
    assert len(provider.rounds) == 2 and len(set(provider.rounds)) == 2  # one new requirement per round
