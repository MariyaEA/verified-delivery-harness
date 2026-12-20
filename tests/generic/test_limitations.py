"""Regression tests for the limitations closed after the Final 3 grade:

L2 conflicting lead times (policy window against a cutoff table),
L3 evidence-gated money (photo required), L5 cost and latency per delivery
and per build or change, rehearsal attribution (git SHA and configuration
fingerprint) and repository-creation receipts. Each has negative cases, and
the existing gates are asserted to still refuse what they refused before.

The quotes are the ones discovered in attempt four (policy page `changes`
and the kitchen lead's cutoff table); no answer is hard-coded in the code.
"""
import asyncio
import json
from pathlib import Path

import pytest

from verified_delivery_harness.generic import analysis as an
from verified_delivery_harness.generic import conflicts, realism
from verified_delivery_harness.generic.builder import ProductBuilder, repo_name
from verified_delivery_harness.generic.forge import GitHubForge, LocalForge
from verified_delivery_harness.generic.ledger import (
    Ledger,
    config_fingerprint,
    harness_identity,
)
from verified_delivery_harness.generic.pipeline import summarize_order
from verified_delivery_harness.productkit import spec
from verified_delivery_harness.productkit.engine import (
    Engine,
    PermanentError,
    SqliteStore,
)
from verified_delivery_harness.productkit.fakeworld import FakeWorld

WINDOW = "You can skip, pause or change your box up to 48 hours before your delivery day."
TABLE = ("Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, "
         "Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00.")
PAGES = {"changes": WINDOW}


def rec(key, reply, topic="tool:kitchen_get_cutoffs", persona="declan"):
    return {"key": key, "persona": persona, "topic": topic, "question": "q", "expects": "text", "reply": reply}


# ---- L2: conflicting lead times --------------------------------------------
def test_window_and_cutoff_table_conflict_is_detected():
    found = conflicts.lead_time_conflicts(PAGES, [rec("k1", TABLE)])
    assert len(found) == 1
    c = found[0]
    assert c["window"] == {"ref": "page:changes", "quote": WINDOW, "hours": 48}
    assert c["table"]["hours_by_day"] == {"tuesday": 30.0, "thursday": 30.0, "saturday": 30.0}
    assert c["differs_for"] == ["saturday", "thursday", "tuesday"]
    question = conflicts.clarification_question(c)
    assert WINDOW in question and TABLE in question


@pytest.mark.parametrize("pages,reply", [
    ({"changes": "Changes are accepted up to 30 hours before your delivery day."}, TABLE),  # consistent
    (PAGES, "Our Tuesday and Thursday boxes are the busiest."),                          # no table
    ({"changes": "Refunds take 48 hours before they appear."}, "Invoices close Sunday 18:00."),  # no shared subject
])
def test_no_false_conflict(pages, reply):
    assert conflicts.lead_time_conflicts(pages, [rec("k1", reply)]) == []


def test_unclear_reply_cannot_start_a_conflict():
    assert conflicts.lead_time_conflicts(PAGES, [rec("k1", TABLE)], usable=lambda r: False) == []


@pytest.mark.parametrize("reply,side", [
    ("The kitchen cutoff decides: after Sunday 18:00 a Tuesday change goes to the next week.", "table"),
    ("The 48 hours applies; the kitchen table is only internal.", None),   # names both: not a choice
    ("48 hours applies.", "window"),
    ("Not sure, ask Declan.", None),
])
def test_clarification_reply_must_choose_one_side(reply, side):
    c = conflicts.lead_time_conflicts(PAGES, [rec("k1", TABLE)])[0]
    assert conflicts.resolution(c, reply) == side


def _analysis(records):
    return an.deterministic({"request_text": "Build a subscription desk.", "order_id": "o"},
                            {"records": records, "pages": PAGES})


def unresolved(result):
    # The pipeline's gate: any "unresolved:" other than reply style or outages stops the build.
    return [q for q in result["open_questions"] if q.startswith("unresolved:")
            and not q.startswith(("unresolved: reply_style", "unresolved: outages"))]


def test_conflict_without_clarification_stops_the_build():
    out = _analysis([rec("k1", TABLE)])
    assert [c["resolved"] for c in out["conflicts"]] == [None]
    assert any("conflicting lead times" in q and "no clarification" in q for q in unresolved(out))


def test_deflected_clarification_still_stops_the_build():
    cid = conflicts.lead_time_conflicts(PAGES, [rec("k1", TABLE)])[0]["id"]
    out = _analysis([rec("k1", TABLE), rec("k2", "I'd have to check, I'm not sure.", topic="conflict:" + cid)])
    assert any("did not choose" in q or "no clarification" in q for q in unresolved(out))


def test_clear_clarification_resolves_and_is_traced():
    cid = conflicts.lead_time_conflicts(PAGES, [rec("k1", TABLE)])[0]["id"]
    out = _analysis([rec("k1", TABLE), rec("k2", "The kitchen cutoff table decides, not the 48 hours window. "
                                                 "After the cutoff it is next week.", topic="conflict:" + cid)])
    # Names both numbers: not a clear choice, so still unresolved (never guessed).
    assert out["conflicts"][0]["resolved"] is None
    out = _analysis([rec("k1", TABLE), rec("k2", "The kitchen cutoff table decides. After the cutoff it is next "
                                                 "week.", topic="conflict:" + cid)])
    assert out["conflicts"][0]["resolved"] == "table"
    assert out["conflicts"][0]["clarification"] == "interview:k2"
    assert not any("conflicting lead times" in q for q in unresolved(out))


def test_discovery_asks_one_clarification_per_conflict(tmp_path):
    from verified_delivery_harness.generic.discovery import GenericDiscovery

    d = GenericDiscovery.__new__(GenericDiscovery)
    asked = []

    async def interview(plan):
        asked.extend(plan)
        return [rec("k1", TABLE)] + [{**p, "key": "c", "reply": None} for p in plan]

    d.interview = interview
    people = [{"id": "declan"}, {"id": "aoife"}]
    asyncio.run(d.clarify_conflicts([rec("k1", TABLE)], people, PAGES))
    assert len(asked) == 1 and asked[0]["persona"] == "declan"
    assert asked[0]["topic"].startswith("conflict:")
    asked.clear()
    asyncio.run(d.clarify_conflicts([rec("k1", "Tuesday is busy.")], people, PAGES))
    assert asked == []  # nothing ambiguous, no question spent


# ---- L3: photo evidence ----------------------------------------------------
PHOTO = "Spoiled items get store credit only with a photo; without a photo ask for one and do not refund."


def photo_mold(when, handoff_when=None, examples=()):
    rule = {"id": "spoiled", "title": "Spoiled credit", "requirement_ids": ["REQ-1"],
            "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "'credit:' + event.ticket_id",
            "reads": [{"name": "ticket", "tool": "helpdesk_get_ticket", "args": {"ticket_id": "=event.ticket_id"}}],
            "when": when, "amount": "reads.ticket.item_price_cents",
            "steps": [{"tool": "payments_credit", "args": {"ticket_id": "=event.ticket_id", "amount": "=amount"},
                       "money": True, "amount_arg": "amount"}]}
    if handoff_when:
        rule["handoff_when"] = handoff_when
        rule["handoff"] = [{"tool": "helpdesk_reply", "args": {"ticket_id": "=event.ticket_id",
                                                               "text": "Please send a photo."}}]
    return spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "p", "client_name": "C",
        "requirements": [{"id": "REQ-1", "text": PHOTO,
                          "evidence": [{"source": "interview", "ref": "interview:aoife", "quote": PHOTO}]}],
        "decisions": [], "examples": list(examples), "rules": [rule]})


@pytest.mark.parametrize("when,handoff", [
    ("reads.ticket.spoiled == true", None),                                          # never checks the photo
    ("reads.ticket.spoiled == true and coalesce(reads.ticket.has_photo, true)", None),  # assumes it exists
    ("reads.ticket.spoiled == true and not reads.ticket.has_photo", None),           # pays without it
])
def test_money_without_required_photo_is_refused(when, handoff):
    errors = realism.evidence_gate_findings(photo_mold(when, handoff))
    assert len(errors) == 1 and "needs a photo" in errors[0]


@pytest.mark.parametrize("when,handoff", [
    ("reads.ticket.spoiled == true and reads.ticket.has_photo == true", None),
    ("reads.ticket.spoiled == true", "not reads.ticket.has_photo"),
])
def test_money_requiring_the_photo_is_accepted(when, handoff):
    assert realism.evidence_gate_findings(photo_mold(when, handoff)) == []


def test_photo_gate_does_not_touch_rules_that_move_no_money():
    m = photo_mold("reads.ticket.spoiled == true")
    m.rules[0].steps[0].money = False
    assert realism.evidence_gate_findings(m) == []


@pytest.mark.parametrize("ticket,paid", [
    ({"spoiled": True, "has_photo": True, "item_price_cents": 900}, True),
    ({"spoiled": True, "has_photo": False, "item_price_cents": 900}, False),
    ({"spoiled": True, "item_price_cents": 900}, False),  # field absent: never assumed present
])
def test_runtime_pays_only_with_the_photo(tmp_path, ticket, paid):
    m = photo_mold("reads.ticket.spoiled == true and reads.ticket.has_photo == true")
    world = FakeWorld({"helpdesk_get_ticket": {"T-1": ticket}})
    store = SqliteStore(tmp_path / "s.sqlite3")

    async def interp(_f, _t):
        return {}

    async def go():
        try:
            return (await Engine(m, world, store, interp).handle("ticket.created", {"ticket_id": "T-1"},
                                                                  "2026-01-01T00:00:00Z"))[0]
        except PermanentError as exc:  # missing data: deferred for review, no money
            return type(exc).__name__

    asyncio.run(go())
    assert any(c[:2] == ("write", "payments_credit") for c in world.calls) is paid


def _example(ex_id, effects=(), forbid=(), status=None):
    return {"id": ex_id, "event": "ticket.created", "payload": {"ticket_id": "T"}, "requirement_ids": ["REQ-1"],
            "evidence": [{"source": "interview", "ref": "interview:aoife", "quote": PHOTO}],
            "expect_effects": list(effects), "forbid_tools": list(forbid), "expect_status": status}


def test_evidence_requirement_needs_a_paying_and_a_withholding_example():
    req = photo_mold("x").requirements
    paying = _example("EX-1", effects=[{"tool": "payments_credit", "args": {"amount": 900}}])
    withholding = _example("EX-2", forbid=["payments_credit"])
    assert an.evidence_pairs([paying], req)[0]["requirement"] == "REQ-1"
    assert an.evidence_pairs([withholding], req)[0]["requirement"] == "REQ-1"
    assert an.evidence_pairs([paying, withholding], req) == []


def test_requirement_without_evidence_precondition_is_not_paired():
    plain = [spec.Requirement(id="REQ-1", text="Refund missing items.",
                              evidence=[{"source": "interview", "ref": "x", "quote": "Refund missing items."}])]
    assert an.evidence_pairs([], plain) == []


# ---- attribution and cost ---------------------------------------------------
def test_config_fingerprint_ignores_secret_values_and_tracks_settings():
    base = {"HARNESS_MODEL_MAX_CALLS": "40", "GEMINI_API_KEY": "one", "NVIDIA_API_KEY": "a", "PATH": "/x"}
    same = {**base, "GEMINI_API_KEY": "two", "NVIDIA_API_KEY": "b", "PATH": "/y"}
    changed = {**base, "HARNESS_MODEL_MAX_CALLS": "41"}
    assert config_fingerprint(base) == config_fingerprint(same)
    assert config_fingerprint(base) != config_fingerprint(changed)
    assert config_fingerprint(base).startswith("cfg-")


def test_every_ledger_row_carries_harness_and_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL_MAX_CALLS", "40")
    ledger = Ledger(tmp_path)
    row = ledger.record(stage="analysis", provider="harness")
    assert row["harness"].startswith("verified-delivery-harness@") and "@test" not in row["harness"]
    assert row["config"] == config_fingerprint()
    assert harness_identity() == row["harness"]


def test_historical_ledgers_keep_their_original_attribution():
    root = Path(__file__).parents[2]
    old = [json.loads(line) for line in (root / "ledger/larkspur/larkspur-final-3-stages.jsonl").read_text().splitlines()
           if line]
    assert old and all("config" not in row for row in old)  # not back-filled
    # Each row keeps the revision it was recorded under; none is relabelled.
    assert all(row["harness"].startswith("verified-delivery-harness@") for row in old)
    assert "verified-delivery-harness@229e39a" in {row["harness"] for row in old}


def test_order_summary_never_counts_unavailable_cost_as_zero():
    rows = [
        {"order_id": "o", "provider": "gemini", "model": "g", "cost_usd": None, "input_tokens": 10,
         "output_tokens": 5, "duration_ms": 1000, "started_at": "2026-01-01T00:00:00+00:00", "outcome": "ok"},
        {"order_id": "o", "provider": "openrouter", "model": "s", "cost_usd": 0.25, "input_tokens": 1,
         "output_tokens": 1, "duration_ms": 500, "started_at": "2026-01-01T00:00:01+00:00", "outcome": "ok"},
        {"order_id": "other", "provider": "gemini", "model": "g", "cost_usd": 9.0},
    ]
    text = summarize_order(rows, "o")
    assert "calls 2" in text and "$0.250000 reported" in text and "cost unavailable for 1" in text
    only_unknown = summarize_order(rows[:1], "o")
    assert "no reported cost" in only_unknown and "$0" not in only_unknown


@pytest.mark.asyncio
async def test_build_records_receipt_deliveries_and_totals(harness):
    release = await harness.build()
    await harness.deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
    await harness.settle()
    await harness.deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})  # duplicate
    await harness.settle()
    rows = harness.pipeline.ledger.entries()
    receipts = [r for r in rows if r.get("step") == "repository_receipt"]
    assert len(receipts) == 1 and receipts[0]["outcome"] == "created" and receipts[0]["order_id"] == "fern-1"
    lines = (harness.root / "receipts/repositories.jsonl").read_text().splitlines()
    receipt = json.loads(lines[0])
    assert receipt["created"] is True and receipt["actor"] == "Verified Delivery Harness"
    assert receipt["run_id"] == "run-fern" and receipt["repository"].endswith(repo_name("product-fern0001"))
    deliveries = [r for r in rows if r.get("stage") == "delivery"]
    assert len(deliveries) == 1  # the duplicate is answered from the journal, not processed again
    assert deliveries[0]["version"] == release["version"] and deliveries[0]["duration_ms"] >= 0
    assert deliveries[0]["note"].startswith("delivery:r1")
    summary = [r for r in rows if r.get("stage") == "summary"]
    assert len(summary) == 1 and summary[0]["step"] == "build" and "cost unavailable for" in summary[0]["note"]


def test_local_receipt_says_created_once_then_existing(tmp_path):
    forge = LocalForge(tmp_path / "remote")
    builder = ProductBuilder(tmp_path / "products", forge, Ledger(tmp_path / "ledger", harness="h@x"))
    asyncio.run(builder.checkout("product-a", context={"order_id": "o", "run_id": "r", "product_id": "product-a"}))
    forge2 = LocalForge(tmp_path / "remote")
    ProductBuilder(tmp_path / "products2", forge2, builder.ledger)
    asyncio.run(forge2.ensure_repo(repo_name("product-a")))
    assert forge2.last_receipt["created"] is False


def test_github_receipt_copies_only_the_response(monkeypatch):
    from verified_delivery_harness.generic import forge as forge_mod

    calls = []

    async def run_status(*args, **kw):
        calls.append(args)
        return 1, json.dumps({"message": "Not Found", "status": "404"})

    async def run(*args, **kw):
        calls.append(args)
        if "users/acme" in args:
            return "Organization"
        return json.dumps({"full_name": "acme/trp2-x", "id": 7, "created_at": "2026-12-20T09:00:00Z",
                           "visibility": "public", "owner": "acme"})

    monkeypatch.setenv("HARNESS_GH_TOKEN", "t" * 20)
    monkeypatch.setattr(forge_mod, "run_status", run_status)
    monkeypatch.setattr(forge_mod, "run", run)
    gh = GitHubForge("acme")
    asyncio.run(gh.ensure_repo("trp2-x"))
    r = gh.last_receipt
    assert r["created"] is True and r["repository_id"] == 7 and r["created_at"] == "2026-12-20T09:00:00Z"
    assert r["auth"] == "token" and "t" * 20 not in json.dumps(r)


# ---- existing gates intact ---------------------------------------------------
def test_unverified_channel_and_missing_requirement_still_refused():
    m = photo_mold("reads.ticket.spoiled == true and reads.ticket.has_photo == true")
    m.rules[0].steps.append(spec.Step(tool="teamchat_post", args={"channel": "approvals", "text": "x"}))
    assert any("channel is unverified" in e for e in realism.plan_findings(m))
    m.rules[0].requirement_ids = ["REQ-9"]
    assert any("unknown or missing requirement ids" in e for e in spec.validate(m, {}))
