"""Final 3 feedback: repeated financial checks (redelivery under a new
delivery id, simultaneous deliveries, money absence), recorded per kind and
per rule, and examiner isolation recorded and gated in the verification
record. Planted failures show each new check can fail."""

import copy
import json

import pytest
from conftest import PRODUCT  # noqa: F401  (the harness fixture builds this product)

from verified_delivery_harness.generic import loader
from verified_delivery_harness.generic.examiner import (
    Examiner,
    catalog_money_tools,
    redelivered,
)
from verified_delivery_harness.generic.pipeline import examiner_isolation

pytestmark = pytest.mark.asyncio


async def built(harness):
    await harness.build()
    export = harness.root / "examiner" / "fern-1" / "export"
    record = json.loads((harness.root / "orders" / "fern-1" / "verification-1.0.0.json").read_text())
    return export, record


async def test_record_has_repeated_money_checks_by_kind_rule_coverage_and_isolation(harness):
    _export, record = await built(harness)
    kinds = record["money_checks"]
    assert record["money_rules"] > 0
    for kind in ("money_repeat", "redelivery", "concurrent"):
        assert kinds[kind]["passed"] > 0 and kinds[kind]["failed"] == 0, kinds
    assert record["money_repeat_checks"] >= kinds["money_repeat"]["passed"]
    money_rules = [r for r, fams in record["check_families_by_rule"].items() if "money_repeat" in fams]
    assert money_rules
    iso = record["isolation"]
    assert iso["isolated"] and iso["examiner_folder_mode"] == "0o700"
    assert iso["builder_prompts_scanned"] > 0 and iso["published_files_scanned"] > 0
    assert not iso["markers_in_builder_prompts"] and not iso["markers_in_published_files"]


def money_rule(data):
    return next(r for r in data["rules"] if any(s.get("money") for s in r["steps"]))


async def run_behavior(harness, export, data, tmp):
    product = loader.load(export, "f3" + tmp.name[-6:].replace("-", "_"))
    examiner = Examiner(tmp)
    examiner.catalog = json.loads((export / "product" / "catalog.json").read_text())
    examiner.obligations, examiner.oracles = set(), None
    return await examiner.behavior(product, data)


async def test_planted_request_id_in_the_effect_key_fails_redelivery(harness, tmp_path):
    export, _ = await built(harness)
    data = json.loads((export / "product" / "mold.json").read_text())
    variant = copy.deepcopy(data)
    rule = money_rule(variant)
    # Planted defect: the business subject includes the delivery id.
    rule["subject"] = f"({rule['subject']}) + ':' + str(coalesce(event.request_id, ''))"
    for ex in variant["examples"]:
        if ex["event"] == rule["trigger"].get("event"):
            ex["payload"]["request_id"] = "REQ-ORIGINAL"
    checks = await run_behavior(harness, export, variant, tmp_path / "planted")
    failed = [c.id for c in checks if not c.passed and c.id.startswith("redelivery:")]
    assert failed, [c.id for c in checks if c.id.startswith("redelivery:")]
    clean = await run_behavior(harness, export, data, tmp_path / "clean")
    assert all(c.passed for c in clean if c.id.startswith(("redelivery:", "concurrent:")))


async def test_planted_hidden_payment_fails_money_absence(harness, tmp_path):
    export, _ = await built(harness)
    data = json.loads((export / "product" / "mold.json").read_text())
    variant = copy.deepcopy(data)
    for rule in variant["rules"]:  # strip every declared money step...
        for step in rule["steps"]:
            step["money"] = False
    # ...so a rule still calling the payment tool is an undeclared payment.
    checks = await run_behavior(harness, export, variant, tmp_path / "hidden")
    absent = [c for c in checks if c.id.startswith("money_absent:")]
    assert absent and any(not c.passed for c in absent)


def test_money_tools_come_from_the_documented_schema():
    catalog = {"payments_refund": {"inputSchema": {"properties": {"amount": {"type": "integer"}}}},
               "helpdesk_reply": {"inputSchema": {"properties": {"text": {"type": "string"}}}},
               "orders_get": {"inputSchema": {"properties": {"amount_note": {"type": "string"}}}}}
    assert catalog_money_tools(catalog) == {"payments_refund"}
    assert redelivered({"ticket_id": "T-1", "request_id": "R-1"}) == {"ticket_id": "T-1", "request_id": "R-1-redelivered"}


def test_isolation_fails_when_check_material_leaks(tmp_path):
    private = tmp_path / "examiner"
    private.mkdir(mode=0o700)
    export = tmp_path / "export"
    export.mkdir()
    (export / "notes.txt").write_text("expected outcome of behavior:EX-1")
    report = {"checks": [{"id": "behavior:EX-1"}, {"id": "static:no_secrets"}]}
    leaked = examiner_isolation(report, private, export, tmp_path / "repo", ["plan the product"])
    assert not leaked["isolated"] and leaked["markers_in_published_files"] == ["behavior:EX-1"]
    (export / "notes.txt").write_text("nothing private")
    prompt_leak = examiner_isolation(report, private, export, tmp_path / "repo", ["see behavior:EX-1"])
    assert not prompt_leak["isolated"]
    clean = examiner_isolation(report, private, export, tmp_path / "repo", ["plan the product"])
    assert clean["isolated"]
    private.chmod(0o755)
    assert not examiner_isolation(report, private, export, tmp_path / "repo", [])["isolated"]
