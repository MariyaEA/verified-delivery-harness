"""Unit tests for matching, condition evidence, rule derivation and approvals."""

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
            "bonus_over_cap": "Hmm, cap it, or maybe send it to the team for review.",
            "late_return_default": None,
        }
    )
    assert rules.unstated_condition == "accept"
    assert rules.sources["unstated_condition"]["from"] == "discovery"
    assert rules.bonus_over_cap == "cap"  # unclear answer keeps the default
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
