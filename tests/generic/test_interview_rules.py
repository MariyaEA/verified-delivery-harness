"""Interview rules must become requirements before anything is generated.

Attempt four (live) lost the meal-price refund and photo-only store credit
rules: the reply was misread as hedged ("ask for one" matched "ask <person>"),
and nothing checked that clear interview rules reached a requirement.
"""

import json
from pathlib import Path

from verified_delivery_harness.generic import analysis as A
from verified_delivery_harness.generic.discovery import unclear
from verified_delivery_harness.productkit.spec import Decision, Evidence, Requirement

FIX = Path(__file__).parents[1] / "fixtures"
TOOLS = set(json.loads((FIX / "larkspur_catalog.json").read_text()))

RULES = {
    "aoife": "Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the "
             "meal, and only with a photo; without a photo ask for one and move no money.",
    "aoife2": "Refunds of €300.00 or more need my approval in #accounts before money moves.",
    "declan": "A change after the cutoff applies to the following week.",
    "tomas": "Office customers (customer ids starting office-) are mine: any refund or change on an office order "
             "needs my approval in #office-orders first.",
}
REMARKS = [
    "At 09:00: Refunds and store credit both went up this month in the accounts.",
    "I look after our office customers. What would you like to know?",
    "At 09:00: Subscription numbers grew again after the spring menu went out.",
]


def rec(key, reply, topic="area"):
    return {"key": key, "persona": key, "topic": topic, "expects": "text", "reply": reply}


def test_an_instruction_to_ask_for_evidence_is_not_a_hedge():
    assert unclear(RULES["aoife"], "text") is None
    assert unclear("Ask Declan, that's the kitchen.", "text") == "hedged"
    assert unclear("I'm not sure, maybe ask Aoife.", "text") == "hedged"


def test_rules_are_found_and_remarks_are_not():
    found = A.interview_rules([rec(k, v) for k, v in RULES.items()] + [rec(f"r{i}", t) for i, t in enumerate(REMARKS)],
                              TOOLS)
    quotes = [r["quote"] for r in found]
    assert len(quotes) == 5  # the compound reply gives two sentences
    assert not any(q in REMARKS or "look after" in q for q in quotes)
    assert all(r["ref"].startswith("interview:") for r in found)


def test_worked_examples_goals_and_document_commentary_are_not_rules():
    found = A.interview_rules([
        rec("e", "A $60 deposit returned on time needed my approval before we refunded it.", "example"),
        rec("s", "Members get refunds quickly and nobody is overpaid.", "success"),
        rec("o", "It does not say the refund never exceeds the meal price.", "omissions"),
    ], TOOLS)
    assert found == []


def _req(rid, ref, quote):
    return Requirement(id=rid, text=quote, evidence=[Evidence(source="interview", ref=ref, quote=quote)])


def test_uncarried_until_a_requirement_or_enforced_decision_quotes_it():
    rules = A.interview_rules([rec(k, v) for k, v in RULES.items()], TOOLS)
    assert len(A.uncarried_rules(rules, [])) == 5
    office = next(r for r in rules if "#office-orders" in r["quote"])
    # A bare channel list does not carry the office approval rule...
    channels = Decision(id="chat_channels", topic="channels", kind="channels", value=["#office-orders"], default=False,
                        evidence=[Evidence(source="interview", ref=office["ref"], quote=office["quote"])])
    assert office in A.uncarried_rules(rules, [], [channels])
    # ...a requirement quoting it does.
    left = A.uncarried_rules(rules, [_req("REQ-4", office["ref"], office["quote"])], [channels])
    assert office not in left and len(left) == 4
    # An enforced, grounded approval threshold carries the sentence it quotes; a default never does.
    accounts = next(r for r in rules if "#accounts" in r["quote"])
    ev = [Evidence(source="interview", ref=accounts["ref"], quote=accounts["quote"])]
    assert accounts not in A.uncarried_rules(rules, [], [Decision(id="approval_threshold", topic="approval", kind="approval_threshold_cents",
                                                                  value=30000, default=False, evidence=ev)])
    assert accounts in A.uncarried_rules(rules, [], [Decision(id="approval_threshold", topic="approval", kind="approval_threshold_cents",
                                                              value=30000, default=True, evidence=ev)])
