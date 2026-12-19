"""Unit regressions from official attempt two (larkspur-final-2b at b0ebd40);
see test_attempt2_replay.py for the end-to-end replay. Replies quoted here
are the World's own, captured in tests/fixtures/larkspur_attempt2.json."""

import json
from pathlib import Path

import pytest

from verified_delivery_harness.generic import analysis as an
from verified_delivery_harness.generic import planning
from verified_delivery_harness.generic.catalog import app_catalog
from verified_delivery_harness.generic.discovery import stated_areas, unclear
from verified_delivery_harness.productkit import expr, spec

CAPTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "larkspur_attempt2.json").read_text())
CATALOG = app_catalog(CAPTURE["tools"])
APPROVAL = "Refunds of €300.00 or more need my approval in #accounts before money moves."


# ---- money: currencies, boundaries and scope ------------------------------------

@pytest.mark.parametrize("text,expected", [
    (APPROVAL, (30000, True, "refund", "EUR")),
    ("Anything over $40 needs approval first.", (4000, False, None, "USD")),
    ("Credits above £25 need approval.", (2500, False, "credit", "GBP")),
    ("Any payment of 50 EUR or more needs approval.", (5000, True, None, "EUR")),
    ("Approval is needed at least from 120 euros for refunds and credits.", (12000, True, "refund,credit", "EUR")),
    ("We approve refunds of $10 and $20 separately.", None),  # two amounts: not one threshold
    ("Missing items are refunded to the card at the meal's price.", None),  # no approval
])
def test_approval_limits_keep_currency_boundary_and_scope(text, expected):
    assert an.approval_limit(text) == expected


def test_threshold_from_any_interview_answer_is_inclusive_and_scoped():
    records = [{"key": "a1", "persona": "aoife", "topic": "approval_channel", "expects": "text",
                "question": "Which team chat channel should approval requests go to?", "reply": APPROVAL}]
    out = an.deterministic({"request_text": "Build a box desk.", "order_id": "o"}, {"records": records, "pages": {}})
    d = next(x for x in out["decisions"] if x.id == "approval_threshold")
    assert (d.value, d.applies_to, d.default) == (29999, "refund", False), "€300.00 or more: amount > 29999"
    assert "EUR" in d.rationale and d.evidence[0].quote == APPROVAL
    assert next(x for x in out["decisions"] if x.id == "approval_channel").value == "accounts"


def test_two_people_with_different_limits_stay_unresolved_not_guessed():
    records = [{"key": f"k{i}", "persona": p, "topic": "omissions", "expects": "text", "question": "q", "reply": r}
               for i, (p, r) in enumerate([("aoife", APPROVAL), ("tomas", "Refunds over €100 need approval.")])]
    out = an.deterministic({"request_text": "x", "order_id": "o"}, {"records": records, "pages": {}})
    d = next(x for x in out["decisions"] if x.id == "approval_threshold")
    assert d.default and d.value == 0 and any("conflicting limits" in q for q in out["open_questions"])


# ---- money: examples may not take amounts from customer text ---------------------

def example(**kw):
    base = {"id": "x", "event": "ticket.created", "payload": {"ticket_id": "T"}, "world": {}, "expect_effects": []}
    return spec.Example(**{**base, **kw})


def test_customer_claimed_amount_is_not_an_oracle():
    captured = next(e for e in CAPTURE["model_examples"] if e["id"] == "ex-req3-large-refund-pending-approval")
    problems = an.untrusted_money(spec.Example(**captured), CATALOG, {30000, 7})
    assert problems == [("teamchat_request_approval.amount=32000 is not derivable from trusted tool data "
                         "or grounded decisions")]


@pytest.mark.parametrize("amount,world,grounded,ok", [
    (4800, {"payments_get": {"O": {"remaining": 4800}}}, set(), True),       # a trusted read
    (600, {"read_meter": {"B": {"kwh": 200}}}, {3}, True),                    # grounded rate x trusted quantity
    (2400, {"loans_get": {"L": {"deposit": 3000, "days_late": 2}}}, {300}, True),  # deposit - fee x days
    (1200, {"helpdesk_get_ticket": {"T": {"text": "Lentil dal (12.00 EUR) missing"}}}, set(), False),  # text only
])
def test_expected_amounts_must_come_from_trusted_data(amount, world, grounded, ok):
    ex = example(world=world, expect_effects=[{"tool": "payments_refund", "args": {"order_id": "O", "amount": amount}}])
    assert (an.untrusted_money(ex, CATALOG, grounded) == []) == ok


# ---- planning: money from free text or extraction is refused, actionably ----------

def test_money_parsed_from_free_text_is_refused():
    mold = spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "p", "client_name": "c",
        "requirements": [{"id": "REQ-1", "text": "Refund", "evidence": [{"source": "order", "ref": "r", "quote": "q"}]}],
        "decisions": [{"id": "approval_threshold", "topic": "t", "kind": "approval_threshold_cents", "value": 0}],
        "approvals": {"request_tool": "teamchat_request_approval", "request_args": {
            "channel": "accounts", "subject": "=subject", "amount": "=amount", "reason": "r"},
            "read_tool": "teamchat_get_approval"},
        "rules": [{"id": "r", "title": "t", "requirement_ids": ["REQ-1"],
                   "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "event.ticket_id",
                   "reads": [{"name": "t", "tool": "helpdesk_get_ticket", "args": {"ticket_id": "=event.ticket_id"}}],
                   "amount": "int(find(reads.t.text, '\\\\d{1,5}')) * 100", "approval_threshold": "d.approval_threshold",
                   "steps": [{"tool": "payments_refund", "money": True, "amount_arg": "amount",
                              "args": {"order_id": "O", "amount": "=amount", "reason": "r"}}]}],
    })
    errors = spec.validate(mold, CATALOG)
    assert any("parsed from free text with find()" in e and "reads.*" in e for e in errors)


def test_planner_is_told_the_money_rule_and_to_be_compact():
    assert "Never from event fields, model extraction, approval data, free text or find()" in planning.LANGUAGE
    assert "Approval never makes an untrusted amount safe" in planning.LANGUAGE
    assert "Compact output" in planning.LANGUAGE


# ---- the rule language: constrained, deterministic helpers ---------------------

def test_week_and_cutoff_helpers():
    text = "Please skip my box for the week of 2026-W02. Delivery is Saturday 2026-01-10."
    assert expr.evaluate("find(t, '\\\\d{4}-W\\\\d{2}')", {"t": text}) == "2026-W02"
    assert expr.evaluate("find(t, 'W\\\\d{3}')", {"t": text}) is None
    assert expr.evaluate("next_weekday('2026-01-05T10:00:00Z', 'Saturday', 'Europe/Dublin')", {}) == "2026-01-10"
    assert expr.evaluate("hours_between('2026-01-09T10:00:00Z', '2026-01-10', 'Europe/Dublin')", {}) == 14
    assert expr.evaluate("iso_week('2026-01-10')", {}) == "2026-W02"
    for pattern in ("(a+)+", "a*", ".{1,9}{2}", "x" * 61):
        with pytest.raises(expr.ExprError):
            expr.evaluate(f"find(t, '{pattern}')", {"t": "aaa"})


# ---- discovery: deflections lead to the person's own areas --------------------------

@pytest.mark.parametrize("reply,areas", [
    ("Ask me about the kitchen, cutoffs or what goes in a box.", ["the kitchen", "cutoffs", "what goes in a box"]),
    ("Ask me about refunds, credits or invoices.", ["refunds", "credits", "invoices"]),
    ("I look after our office customers. What would you like to know?", ["our office customers"]),
    ("We want every customer sorted the same day. Ask me about anything specific.", []),
])
def test_stated_areas(reply, areas):
    assert stated_areas(reply) == areas


def test_area_questions_use_the_persons_words_within_budget():
    from verified_delivery_harness.generic.discovery import (
        GenericDiscovery,
        QuestionBudget,
    )

    records = [dict(r, key=f"k{i}") for i, r in enumerate(CAPTURE["interviews"])]
    d = GenericDiscovery.__new__(GenericDiscovery)
    d.budget = QuestionBudget(60, 34)
    plan = d.area_plan(records, CAPTURE["people"])
    asked = {(p["persona"], p["area"]) for p in plan}
    assert {("declan", "cutoffs"), ("aoife", "refunds"), ("tomas", "our office customers")} <= asked
    assert ("roisin", "Customer care lead") in asked, "a deflection without areas: ask about the listed role"
    assert len(plan) <= 60 - 34 - 2 and all(len(p["question"]) <= 500 for p in plan)
    d.budget = QuestionBudget(60, 59)
    assert d.area_plan(records, CAPTURE["people"]) == [], "never beyond the 60-question limit"


def test_off_topic_reply_style_is_unclear():
    assert unclear("About twenty office customers order every week.", "text", "reply_style") == "off_topic"
    assert unclear("Warm and short, signed by the Larkspur team.", "text", "reply_style") is None


# ---- engine: an optional read that does not apply is absent, not a failure ----------

@pytest.mark.asyncio
async def test_optional_read_without_its_event_field_is_absent():
    from verified_delivery_harness.productkit.engine import Engine, SqliteStore
    from verified_delivery_harness.productkit.fakeworld import FakeWorld

    mold = spec.Mold.model_validate({
        "version": "1.0.0", "product_id": "p", "client_name": "c",
        "requirements": [{"id": "REQ-1", "text": "t", "evidence": [{"source": "order", "ref": "r", "quote": "q"}]}],
        "decisions": [],
        "rules": [{"id": "r", "title": "t", "requirement_ids": ["REQ-1"],
                   "trigger": {"kind": "event", "event": "ticket.created"}, "subject": "event.ticket_id",
                   "reads": [{"name": "s", "tool": "orders_get_subscription", "optional": True,
                              "args": {"subscription_id": "=event.subscription_id"}}],
                   "when": "reads.s != None",
                   "steps": [{"tool": "helpdesk_reply", "args": {"ticket_id": "=event.ticket_id", "text": "x"}}]}],
    })
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        world = FakeWorld({"orders_get_subscription": {}})
        engine = Engine(mold, world, SqliteStore(Path(tmp) / "s.sqlite3"), None)
        status, _ = await engine.handle("ticket.created", {"ticket_id": "T-1", "order_id": "O-1"}, None)
    assert status == "handled" and world.effects() == []


# ---- cross-check: an inclusive limit is compared with the figure the evidence states ----

def test_crosscheck_reads_inclusive_limits_from_their_evidence():
    from verified_delivery_harness.generic.crosscheck import stated_values

    def decision(value, quote):
        return spec.Decision(id="approval_threshold", topic="t", kind="approval_threshold_cents", value=value,
                             evidence=[spec.Evidence(source="interview", ref="interview:k", quote=quote)])

    assert stated_values(decision(29999, APPROVAL)) == {29999, 30000}
    assert stated_values(decision(30000, "Refunds over €300.00 need approval.")) == {30000}
    assert stated_values(decision(29999, "Refunds over €300.00 need approval.")) == {29999}, "no tolerance without 'or more'"
    assert stated_values(decision(19999, APPROVAL)) == {19999}, "a different amount still disagrees"
