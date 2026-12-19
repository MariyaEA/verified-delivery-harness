"""Regressions from the requeued attempt two (larkspur-final-2b at f3aede5),
which failed at analysis: an off-topic reply to a confirmation question
("At 09:00: Refunds and store credit both went up this month in the
accounts.") became REQ-2 evidence and so an obligation no example covered,
and model decisions with grounded evidence could not replace marked defaults."""

import json
from pathlib import Path

from verified_delivery_harness.generic import analysis as an
from verified_delivery_harness.productkit import spec

FIX = Path(__file__).parents[1] / "fixtures"
RETRY = json.loads((FIX / "larkspur_attempt2_retry.json").read_text())
FIRST = json.loads((FIX / "larkspur_attempt2.json").read_text())
REMARK = "At 09:00: Refunds and store credit both went up this month in the accounts."


def baseline():
    order = {"order_id": "larkspur-order-1", "request_text": FIRST["request_text"]}
    discovery = {"records": RETRY["interviews"], "pages": RETRY["policies"]}
    return order, discovery, an.deterministic(order, discovery)


def test_captured_failure_is_the_remark():
    assert RETRY["uncovered_obligations"] == [{"requirement": "REQ-2", "quote": REMARK}]
    assert sum(r["reply"] == REMARK for r in RETRY["interviews"] if r["topic"].startswith("confirm")) >= 3


def test_off_topic_confirmation_reply_is_not_requirement_evidence_or_an_obligation():
    order, discovery, result = baseline()
    tools = {t["name"] for t in FIRST["tools"]}
    for req in result["requirements"]:
        assert all(e.quote != REMARK for e in req.evidence), req.id
        assert all(o["quote"] != REMARK for o in an.obligations(req, result["decisions"], tools))
    # Still discovery evidence: the reply stays quotable from the index.
    index = an.evidence_index(order, discovery)
    assert any(REMARK == text for key, text in index.items() if key.startswith("interview:"))
    # Each requirement keeps its source statement as a material obligation.
    assert all(an.obligations(r, result["decisions"], tools) for r in result["requirements"])


def test_genuine_correction_is_still_evidence_and_an_obligation():
    statement = "You can skip, pause or change your box up to 48 hours before your delivery day."
    records = [{"key": "c1", "persona": "declan", "topic": "confirm:0", "ref": "page:changes", "expects": "text",
                "question": f'We read this: "{statement}" Is that exactly right today?',
                "reply": "No, it's 72 hours before your delivery day now."}]
    order = {"order_id": "o", "request_text": "Build our box service."}
    result = an.deterministic(order, {"records": records, "pages": {"changes": statement}})
    req = next(r for r in result["requirements"] if r.evidence[0].ref == "page:changes")
    assert any(e.ref == "interview:c1" for e in req.evidence)
    assert any("72 hours" in o["quote"] for o in an.obligations(req, result["decisions"], set()))


def test_normative_statements():
    rules = ["Refunds of €300.00 or more need my approval in #accounts before money moves.",
             "Missing items are refunded to the card at the meal's price.",
             "Spoiled items get store credit for the meal, and only with a photo.",
             "We pack three delivery days a week: Tuesday, Thursday and Saturday."]
    remarks = [REMARK, "We were busy last winter.", "Our office team grew a lot this year."]
    assert [an.normative(t) for t in rules] == [True, True, True, False]
    assert not any(an.normative(t) for t in remarks)


# ---- marked defaults yield to grounded answers, never to less safe ones ----------

def dec(id_, kind, value, quote="q", default=False):
    return spec.Decision(id=id_, topic="t", kind=kind, value=value, default=default,
                         evidence=[spec.Evidence(source="interview", ref="interview:k", quote=quote)])


def test_grounded_model_decision_replaces_a_default_only_when_valid_and_no_less_safe():
    risk = dec("people_only", "risk_terms", ["injury", "legal action"], default=True)
    new, _ = an.replace_default(risk, dec("people_only", "risk_terms", ["Allergic reaction"]))
    assert new.value == ["injury", "legal action", "allergic reaction"], "never narrower than the default"
    sched = dec("schedule", "schedule", None, default=True)
    assert an.replace_default(sched, dec("schedule", "schedule", {"daily_at": "07:30", "timezone": "Europe/Dublin"}))[0]
    assert an.replace_default(sched, dec("schedule", "schedule", {"daily_at": "7am"}))[0] is None
    assert an.replace_default(sched, dec("schedule", "schedule", {"daily_at": "07:30", "timezone": "Mars/Base"}))[0] is None
    assert an.replace_default(dec("test_mode", "bool", True, default=True), dec("test_mode", "bool", False))[0] is None
    threshold = dec("approval_threshold", "approval_threshold_cents", 0, default=True)
    quote = "Refunds of €300.00 or more need my approval in #accounts before money moves."
    assert an.replace_default(threshold, dec("approval_threshold", "approval_threshold_cents", 29999, quote))[0]
    assert an.replace_default(threshold, dec("approval_threshold", "approval_threshold_cents", 30000, quote))[0] is None
    assert an.replace_default(dec("outage_minutes", "minutes", 30, default=True), dec("outage_minutes", "minutes", -5))[0] is None


def test_merge_replaces_defaults_but_keeps_stated_baseline_decisions():
    quote = "Bring anything about an allergic reaction straight to me."
    index = {"interview:k": quote}
    base = {"requirements": [], "examples": [], "defaults": ["people_only"], "decisions": [
        dec("people_only", "risk_terms", ["injury"], default=True),
        dec("approval_channel", "channel", "accounts", quote="#accounts")]}
    envelope = an.AnalysisEnvelope(decisions_json=json.dumps([
        dec("people_only", "risk_terms", ["allergic reaction"], quote).model_dump(),
        dec("approval_channel", "channel", "general", quote).model_dump()]))
    notes = an.merge_model(base, envelope, index, set())
    by_id = {d.id: d for d in base["decisions"]}
    assert by_id["people_only"].value == ["injury", "allergic reaction"] and not by_id["people_only"].default
    assert base["defaults"] == [] and by_id["approval_channel"].value == "accounts"
    assert "model decision approval_channel ignored: baseline decision kept" in notes


def test_rejected_model_evidence_says_what_failed():
    index = {"interview:k": "Spoiled items get store credit for the meal."}
    missing = [spec.Evidence(source="interview", ref="interview:zz", quote="x")]
    wrong = [spec.Evidence(source="interview", ref="interview:k", quote="Spoiled items get a refund.")]
    assert an.ungrounded_detail(missing, index) == " (unknown ref interview:zz)"
    assert an.ungrounded_detail(wrong, index).startswith(" (quote not found in interview:k:")
