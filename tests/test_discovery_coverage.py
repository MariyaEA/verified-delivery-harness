"""Discovery coverage built from run 3's recorded answers.

Run 3 surfaced 3 of 17 hidden requirements with 7 questions. Each person
answered a broad question with a single fact, for example Tomas, asked about
calculations, fees, limits, credits and thresholds, answered only R5. These
tests check that every documented requirement has its own question to its
owner, that unrelated replies get one rephrased question, that the budget
respects the documented 60 questions per order, and that rule statements
are compared with the verified policy page.
"""

from verified_delivery_harness import business_rules as b
from verified_delivery_harness.discovery import (
    KNOWN_PEOPLE,
    change_plan,
    new_product_plan,
)

# Verbatim replies recorded in the run 3 debrief.
RUN3 = {
    "tomas": "R5 Shipping. When the return is Halden Trail's error (wrong item, damaged on "
    "arrival, defective), the label is free and the original shipping fee is refunded. "
    "Otherwise the shipping fee is not refunded and an $8 label fee is deducted once per return.",
    "ivy": "R9 Identification. A return needs an order number or an email that matches the "
    "order. Without either, ask the customer and take no other action.",
    "rosa": "We measure success by how many routine tickets close without my team touching "
    "them: at least 70% of routine tickets closed without a person, and zero refunds that "
    "break the policy.",
    "sam": "Test mode only: every payment call goes to the test payment system, never live money.",
    "volume": "About 400 return and refund requests a week.",
}

PAGE = " ".join(
    [
        RUN3["tomas"],
        RUN3["ivy"],
        ("R10 Approval. Any single refund or credit above $250 waits for approval in "
        "#refund-approvals. $250 exactly does not."),
    ]
)

# Owners as documented in the brief's people table.
OWNERS = {
    "rosa": {"success", "R11", "R11.history"},
    "tomas": {"R5", "R6", "R10", "payment_method"},
    "ivy": {"R1", "R2", "R3", "R4", "R7", "R8", "R9", "R12", "reply_style"},
    "sam": {"test_mode", "idempotency", "outage", "approval_channel", "duplicates"},
}


def rec(persona, question, reply, setting=None):
    return {"persona_id": persona, "question": question, "reply": reply, "setting": setting}


def test_every_documented_requirement_has_one_focused_question_to_its_owner():
    plan = new_product_plan(KNOWN_PEOPLE)
    questions = {q: p for p, q, _ in plan}
    ids = {r[0] for r in b.REQUIREMENTS}
    assert ids == set().union(*OWNERS.values())
    assert {f"R{n}" for n in range(1, 13)} <= ids
    for rid, persona, question, *_ in b.REQUIREMENTS:
        assert rid in OWNERS[persona]
        assert questions.get(question) == persona
        assert len(question) <= 500
    # No question is asked twice, so no "same answer as before".
    assert len(questions) == len(plan)


def test_budget_is_the_documented_60_per_order():
    assert b.MAX_QUESTIONS == 60
    plan = new_product_plan(KNOWN_PEOPLE)
    unrelated = [rec(p, q, RUN3["volume"], s) for p, q, s in plan]
    budget = b.MAX_QUESTIONS - len(change_plan(KNOWN_PEOPLE)) - 1 - len(plan)
    follow = b.follow_up_plan(unrelated, KNOWN_PEOPLE, budget)
    assert len(plan) + len(follow) + len(change_plan(KNOWN_PEOPLE)) + 1 <= 60
    # Settings that change decisions are followed up before rephrases.
    assert [s for _, _, s in follow[: len(b.SETTING_QUESTIONS)]] == list(b.SETTING_QUESTIONS)


def test_run3_answers_classified_and_unrelated_ones_rephrased():
    by = {r[0]: r for r in b.REQUIREMENTS}
    records = [
        rec("tomas", by["R5"][2], RUN3["tomas"]),
        rec("ivy", by["R9"][2], RUN3["ivy"]),
        rec("rosa", by["success"][2], RUN3["rosa"]),
        rec("sam", by["test_mode"][2], RUN3["sam"]),
        # Asked about R10, answered with R5 again: unrelated to R10.
        rec("tomas", by["R10"][2], RUN3["tomas"]),
        rec("ivy", by["R1"][2], RUN3["volume"]),
        rec("ivy", by["R2"][2], None),
    ]
    coverage = b.requirement_coverage(records)
    for rid in ("R5", "R9", "success", "test_mode"):
        assert coverage[rid]["status"] == "addressed", rid
    assert coverage["R10"]["status"] == "unrelated"
    assert coverage["R1"]["status"] == "unrelated"
    assert coverage["R2"]["status"] == "unanswered"
    assert coverage["R6"]["status"] == "not_asked"
    follow = b.follow_up_plan(records, KNOWN_PEOPLE, 60)
    rephrased = {q for _, q, s in follow if s is None}
    assert {by["R10"][4], by["R1"][4], by["R2"][4]} == rephrased
    # A clear rephrased answer resolves the requirement; it is not asked again.
    records.append(rec("tomas", by["R10"][4], PAGE.split("R10 ")[1]))
    assert b.requirement_coverage(records)["R10"]["status"] == "addressed"
    assert by["R10"][4] not in {q for _, q, _ in b.follow_up_plan(records, KNOWN_PEOPLE, 60)}


def test_rule_answers_checked_against_the_policy_page():
    records = [
        rec("tomas", "q1", RUN3["tomas"]),
        rec("ivy", "q2", RUN3["ivy"]),
        rec("tomas", "q3", "R10 Approval. Any single refund above $200 waits for approval."),
        rec("rosa", "q4", RUN3["rosa"]),
    ]
    checks = b.policy_check(records, PAGE)
    assert checks == [
        {"rule": "R5", "persona": "tomas", "status": "confirmed"},
        {"rule": "R9", "persona": "ivy", "status": "confirmed"},
        {"rule": "R10", "persona": "tomas", "status": "differs"},
    ]
    # Without a page nothing can be confirmed.
    assert {c["status"] for c in b.policy_check(records, None)} == {"differs"}


def test_requirement_coverage_records_runtime_behaviour():
    coverage = b.requirement_coverage([])
    assert all(row["implementation"] for row in coverage.values())
    assert all(row["status"] == "not_asked" for row in coverage.values())
