"""Unit tests for matching, condition evidence, rule derivation and approvals."""

import json

import pytest

from verified_delivery_harness import business_rules
from verified_delivery_harness.business_rules import BusinessRules
from verified_delivery_harness.facts import condition_evidence, presumed_normal_use
from verified_delivery_harness.interpreter import TicketIntent
from verified_delivery_harness.matching import match_item
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.traffic import kit_parts, verified_decision


def item(lid, name, sku, parts=()):
    return {"line_id": lid, "name": name, "sku": sku, "kit_parts": list(parts)}


JACKET = item("L1", "Rain Jacket", "RJ-100")
SOCKS = item("L2", "Merino Socks", "MS-2")
TENT = item(
    "L3",
    "Tent Kit",
    "TK-9",
    [
        {"name": "Tent body", "sku": "TB", "list_price": 1},
        {"name": "Tent poles", "sku": "TP", "list_price": 1},
    ],
)


@pytest.mark.parametrize(
    "lines,description,text,expected,method",
    [
        ([JACKET], "Rain Jacket", "my Rain Jacket", ("L1", None), "exact"),
        ([JACKET], "rain-jackets", "two rain-jackets", ("L1", None), "normalized"),
        ([JACKET, SOCKS], "jacket", "the jacket", ("L1", None), "tokens"),
        ([JACKET, SOCKS], None, "returning MS-2 please", ("L2", None), "sku_in_text"),
        ([JACKET], "coat", "my coat", ("L1", None), "single_line"),
        ([JACKET], None, "return please", ("L1", None), "single_line"),
        ([TENT, SOCKS], "tent poles", "the tent poles", ("L3", "TP"), "exact"),
        ([TENT], "tent kit", "the tent kit", ("L3", None), "exact"),
    ],
)
def test_match_methods(lines, description, text, expected, method):
    matches, used = match_item(lines, description, text, kit_parts)
    assert used == method
    ((line, part),) = matches
    assert (line["line_id"], part and part["sku"]) == expected


@pytest.mark.parametrize(
    "lines,description,text",
    [
        ([JACKET, item("L9", "Down Jacket", "DJ")], "jacket", "the jacket"),
        ([JACKET, SOCKS], None, "please return my stuff"),
        ([JACKET, SOCKS], "Boots", "returning this"),  # ungrounded description
        ([JACKET], None, "returning XY-999 instead"),  # SKU not on the order
        ([TENT], "tent", "the tent"),  # kit or part: ambiguous
        ([{"line_id": "K", "name": "Kit", "sku": "K", "is_kit": True}], None, "kit"),
    ],
)
def test_match_requires_one_clear_candidate(lines, description, text):
    matches, _ = match_item(lines, description, text, kit_parts)
    assert len(matches) != 1


def facts(**kw):
    return TicketIntent(**kw)


@pytest.mark.parametrize(
    "text,model,expected",
    [
        ("Never worn, tags still on.", {}, (True, True)),
        ("Still sealed in the original box", {}, (True, True)),
        ("Doesn't fit.", {}, (None, None)),
        ("I wore it twice.", {"unused": False}, (False, None)),
        ("Please refund.", {"unused": True, "condition_quote": "never used"}, (None, None)),
        ("I never used it.", {"unused": True, "condition_quote": "never used it"}, (True, True)),
        ("I wore them for a week, never worn since", {"unused": True}, (None, None)),
        ("It is unused", {"original_condition": False}, (True, False)),
    ],
)
def test_condition_evidence(text, model, expected):
    assert condition_evidence(facts(**model), text, BusinessRules()) == expected


def test_unused_alone_when_business_requires_both():
    rules = BusinessRules(unused_implies_original=False)
    assert condition_evidence(facts(), "never used", rules) == (True, None)


def test_normal_use_presumption():
    rules = BusinessRules()
    assert presumed_normal_use(facts(defective=True), "it broke", rules) is True
    assert presumed_normal_use(facts(defective=True), "I dropped it and it broke", rules) is None
    assert presumed_normal_use(facts(defective=True, normal_use=False), "it broke", rules) is False
    off = BusinessRules(defect_presumed_normal_use=False)
    assert presumed_normal_use(facts(defective=True), "it broke", off) is None


def test_rules_from_clear_answers_only(tmp_path):
    rules = business_rules.derive(
        {
            "unstated_condition": "Just refund it, we trust customers.",
            "bonus_over_cap": "Hmm, cap the bonus, or maybe send it to the team for review.",
            "late_return_default": None,
        }
    )
    assert rules.unstated_condition == "accept"
    assert rules.sources["unstated_condition"]["from"] == "discovery"
    assert rules.bonus_over_cap == "bonus"  # unclear answer keeps the default
    assert rules.sources["bonus_over_cap"]["reason"] == "unclear answer"
    assert rules.late_return_default == "ask"
    db = Storage(str(tmp_path / "rules.sqlite3"))
    assert business_rules.load(db) == BusinessRules()
    business_rules.save(db, rules)
    assert business_rules.load(db) == rules


def test_invalid_stored_rules_fail_closed(tmp_path):
    db = Storage(str(tmp_path / "rules.sqlite3"))
    business_rules.save(db, BusinessRules(unstated_condition="always"))
    with pytest.raises(ValueError, match="Invalid business rules"):
        business_rules.load(db)


def test_every_question_fits_ask_person():
    for _, question, _ in business_rules.interview_plan():
        assert 0 < len(question) <= 500
    for questions in business_rules.CHANGE_QUESTIONS.values():
        assert all(len(q) <= 500 for q in questions)


PLAN = {"ticket_id": "TK-139", "amount": 25200}
HOOK = {"approval_id": "ap_1", "subject": "TK-139", "amount": 25200, "decision": "approved"}


def wrap(**values):
    return {"ok": True, "data": {"status": "ok", "response": values}}


@pytest.mark.parametrize(
    "raw,hook,approved",
    [
        (wrap(status="approved"), HOOK, True),
        (wrap(ok=True, approval={"id": "ap_1", "status": "rejected"}), {**HOOK, "decision": "rejected"}, False),
        (wrap(ok=True, status="approved", approval={"subject": "TK-139"}), HOOK, True),
        (wrap(approval_id="ap_1", subject="TK-139", amount=25200, status="APPROVED"), {"approval_id": "ap_1"}, True),
    ],
)
def test_verified_decision(raw, hook, approved):
    assert verified_decision(raw, "ap_1", PLAN, hook) is approved


def test_unverified_decision_logs_keys_not_values(caplog):
    with pytest.raises(ValueError, match="Unverified approval"):
        verified_decision(wrap(note="secret text", amount=1), "ap_1", PLAN, HOOK)
    assert "secret text" not in caplog.text
    assert "note:str" in caplog.text and "status" in caplog.text


# ------------------------------------------------- final review (48df294)

from verified_delivery_harness.diagnostics import capture
from verified_delivery_harness.discovery import (
    KNOWN_PEOPLE,
    change_plan,
    new_product_plan,
)


def test_questions_cover_every_rule_and_operation():
    text = " ".join(q for _, q, _ in new_product_plan(KNOWN_PEOPLE)).casefold()
    topics = {
        "R1": "30-day window", "R2": "day 31 to 60", "R3": "defect",
        "R4": "final-sale", "R5": "label fee", "R6": "already partly refunded",
        "R7": "parts missing", "R8": "gift recipient", "R9": "identify",
        "R10": "approval limit", "R11": "always go to your team", "R12": "kit part",
        "retries": "temporary errors", "webhook": "approval.decided", "repeats": "more than once",
        "stock": "out of stock", "test mode": "test mode", "replies": "signed",
        "statuses": "ticket status",
    }
    assert {k for k, v in topics.items() if v not in text} == set()
    holiday = " ".join(q for _, q, _ in change_plan(KNOWN_PEOPLE)).casefold()
    for term in ("10% bonus", "$150", "45-day", "from exactly when"):
        assert term in holiday
    # The change order states the bonus with a worked example; no change
    # question may reopen it as a setting.
    assert not [s for _, _, s in change_plan(KNOWN_PEOPLE) if s]


def rec(question, reply, persona="tomas", setting=None):
    return {"persona_id": persona, "question": question, "reply": reply, "setting": setting}


@pytest.mark.parametrize(
    "setting,reply,value",
    [  # replies in the personas' observed style: one policy line
        ("gift_recipient_credit", "The recipient on the ticket gets the credit.", "recipient"),
        ("defect_presumed_normal_use", "Treat it as normal use unless they say otherwise.", True),
        ("bonus_over_cap", "Cap the holiday bonus so the credit never exceeds what was paid.", "cap"),
        ("bonus_over_cap", "Send bonus credits above the amount paid to the team for review.", "handoff"),
        ("unstated_condition", "Ask them first.", "ask"),
        ("unstated_condition", "Just refund it, we trust them.", "accept"),
    ],
)
def test_stakeholder_answer_overrides_default(setting, reply, value):
    question = business_rules.SETTING_QUESTIONS[setting][1]
    rules = business_rules.from_records([rec(question, reply, setting=setting)])
    assert getattr(rules, setting) == value
    assert rules.sources[setting]["from"] == "discovery"


def test_unclear_answers_get_one_follow_up_within_budget():
    plan = new_product_plan(KNOWN_PEOPLE)
    records = [rec(q, "About 400 return requests a week.", p, s) for p, q, s in plan]
    follow = business_rules.follow_up_plan(records, KNOWN_PEOPLE, 99)
    settings = [s for _, _, s in follow if s]
    # Setting follow-ups come first, then one rephrase per requirement.
    assert settings == list(business_rules.SETTING_QUESTIONS)
    assert [s for _, _, s in follow[: len(settings)]] == settings
    assert len(follow) == len(settings) + len(business_rules.REQUIREMENTS)
    budget = business_rules.MAX_QUESTIONS - len(change_plan(KNOWN_PEOPLE)) - 1 - len(plan)
    assert budget >= len(settings)
    assert len(plan) + len(business_rules.follow_up_plan(records, KNOWN_PEOPLE, budget)) + len(
        change_plan(KNOWN_PEOPLE)
    ) + 1 <= business_rules.MAX_QUESTIONS
    assert len(business_rules.follow_up_plan(records, KNOWN_PEOPLE, 2)) == 2
    answered = records + [rec(q, "No.", p, None) for p, q, _ in follow]
    rules = business_rules.from_records(answered)
    assert rules.unstated_condition == "ask" and rules.gift_recipient_credit == "handoff"
    # "No, do not cap" keeps the bonus on top, as in the change's worked example.
    assert rules.bonus_over_cap == "bonus" and rules.defect_presumed_normal_use is False
    assert rules.sources["bonus_over_cap"]["from"] == "follow_up"
    assert business_rules.follow_up_plan(answered, KNOWN_PEOPLE, 99) == []


@pytest.mark.parametrize(
    "setting,reply",
    [  # run 4: personas answered setting questions with canned rule text
        ("gift_recipient_credit", "R8 Gifts. A gift recipient gets store credit only."),
        ("defect_presumed_normal_use", "R3 Defects. An item defective in normal use is covered for 1 year."),
        ("bonus_over_cap", "R6 Cap. A refund or credit never exceeds what was paid for the returned items."),
        ("unstated_condition", "R1 Return window. Unused items in original condition returned within 30 days get a full refund."),
    ],
)
@pytest.mark.parametrize("follow_up", [False, True])
def test_rule_restatement_never_changes_a_setting(setting, reply, follow_up):
    assert business_rules.classify(setting, reply, follow_up) == (None, "rule restatement")


def test_build_answer_about_the_bonus_still_counts():
    question = business_rules.SETTING_QUESTIONS["bonus_over_cap"][1]
    build = [rec(question, "Cap the bonus at what they paid.", setting="bonus_over_cap")]
    assert business_rules.from_records(build).bonus_over_cap == "cap"


def test_approval_shape_reaches_attempt_trace_without_values():
    with capture() as events:
        verified_decision(wrap(status="approved", note="secret"), "ap_1", PLAN, HOOK)
        with pytest.raises(ValueError):
            verified_decision(wrap(approval={"id": "ap_1", "decision_text": "x"}), "ap_1", PLAN, HOOK)
    ok_event, bad_event = [e for e in events if e["stage"] == "approval_shape"]
    assert ok_event["problems"] == [] and "note:str" in ok_event["keys"]
    assert "approval:dict{decision_text,id}" in bad_event["keys"]
    assert "status" in bad_event["problems"]
    assert "secret" not in json.dumps(events)


def test_r6_restatement_does_not_cap_the_holiday_bonus():
    """Run 3: people answer with a rule's text. R6 alone says nothing about
    the bonus, so it leaves the documented default ($152 plus 10% = $167.20)
    and asks the yes/no follow-up."""
    question = business_rules.SETTING_QUESTIONS["bonus_over_cap"][1]
    reply = "R6 Cap. A refund or credit never exceeds what was paid for the returned items, less anything already refunded on them."
    records = [rec(question, reply, setting="bonus_over_cap")]
    rules = business_rules.from_records(records)
    assert rules.bonus_over_cap == "bonus"
    assert rules.sources["bonus_over_cap"]["reason"] == "rule restatement"
    follow = business_rules.follow_up_plan(records, KNOWN_PEOPLE, 99)
    assert [s for _, _, s in follow if s] == ["bonus_over_cap"]
    yes = records + [rec(follow[0][1], "Yes.", "tomas", None)]
    assert business_rules.from_records(yes).bonus_over_cap == "cap"
