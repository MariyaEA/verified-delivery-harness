"""Offline replay of the failed solar build and independent repair-gate regressions."""
import asyncio
import json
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


class Replay:
    async def generate(self, model, system, data, schema):
        saved = json.loads(CAPTURE.read_text())
        assert data["execution_contract"] == spec.EXECUTION_CONTRACT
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
    assert len(product.mold.examples) == len(original.examples)
    for ex, captured in zip(product.mold.examples, original.examples, strict=True):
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
            # A direct example invocation passes but the slot is not due.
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
    assert builder.feedback[0] == {"gate": "behavior_or_coverage"}
    assert len(builder.feedback) == 2 and builder.feedback[1]["gate"] == "product_tests"
    assert builder.feedback[1]["example_indexes"]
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
    (NoRepair, "Examiner checks failed", "no_valid_replacement"),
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
    assert (h.root / "orders" / "fern-1" / "verification-1.0.0-first.json").exists()
