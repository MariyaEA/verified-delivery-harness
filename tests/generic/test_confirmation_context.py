"""Confirmations, corrections, deflections and model timeouts, from the
second readiness audit before the next official attempt.

The World's people answer with rule snippets ("R1 Return window. ... day 0
... day 30 ... day 31 ..."), not with "yes". A confirmation that restated a
rule with extra numbers used to be read as a conflict and stopped the build
("Unresolved operational conflict"); a real correction of an out-of-date
page did too unless it used words like "now" or "instead". Replies quoted
below marked "captured" are verbatim World replies from earlier live runs.
"""

import asyncio

import pytest
from pydantic import BaseModel

from verified_delivery_harness.generic import analysis as an
from verified_delivery_harness.generic import models
from verified_delivery_harness.generic.discovery import (
    GenericDiscovery,
    classify_confirmation,
    key,
    unclear,
)
from verified_delivery_harness.generic.ledger import Ledger
from verified_delivery_harness.generic.models import StageRouter

# Statements from the first official attempt's order and policy pages.
REQ2 = "You can skip, pause or change your box up to 48 hours before your delivery day."
REQ3 = "Missing or damaged items are refunded to your card; contact us within 7 days."
PEOPLE = [{"id": "roisin", "role": "customer care lead"}, {"id": "declan", "role": "kitchen operations"},
          {"id": "aoife", "role": "accounts finance"}, {"id": "tomas", "role": "account manager"}]
# Captured World replies (earlier live runs), used as-is.
CAPTURED_R1 = ("The day of delivery is day 0, so day 30 is inside a 30-day window and day 31 is outside. "
               "Prices include tax. R1 Return window. Unused items in original condition returned within "
               "30 days of delivery get a full refund to the original payment method.")
CAPTURED_R3 = ("R3 Defects. An item defective in normal use is covered for 1 year from delivery, worn or not. "
               "Offer a replacement first; if it is out of stock or declined, refund the item in full.")
CAPTURED_DEFLECT = "Ask me about approvals, limits, fees or repeat refunds and I'll give you the exact rule."
CAPTURED_OFF_TOPIC = "At 09:00: Return requests went up this month with the holidays coming."


def question(sentence):
    return (f'We read this: "{sentence}" Is that exactly right today? '
            "If anything differs (numbers, exceptions, timing), state the exact rule.")


def record(sentence, reply, persona="declan", **extra):
    q = extra.pop("question", None) or question(sentence)
    return {"key": key(persona, q), "persona": persona, "question": q, "topic": "confirm:0",
            "expects": "text", "ref": "request_text", "reply": reply, **extra}


class Budget:
    left = 50


class Interview:
    budget = Budget()


def follow_ups(records):
    return GenericDiscovery.follow_ups(Interview(), records, PEOPLE)


def analyse(sentence, records):
    return an.deterministic({"request_text": sentence, "order_id": "o"}, {"records": records, "pages": {}})


def blocks(out):
    """The pipeline's gate (pipeline.py: "Unresolved operational conflict")."""
    return any(q.startswith("unresolved:") and not q.startswith(("unresolved: reply_style", "unresolved: outages"))
               for q in out["open_questions"])


def answered(sentence, first, then=None, first_persona="declan", then_persona=None):
    """A confirmation and, when discovery asks one, its follow-up."""
    r = record(sentence, first, first_persona)
    records = [r]
    for f in follow_ups([r]):
        persona = then_persona or f["persona"]
        records.append({**f, "persona": persona, "key": key(persona, f["question"]), "reply": then or first})
    return records


# ---- numbers in context ----------------------------------------------------------

@pytest.mark.parametrize("quote,reply", [
    (REQ2, "R2 Changes. Box changes close 48 hours before the delivery day; the kitchen packs from 06:00."),
    (REQ2, "Yes, that's right."),
    ("Unused items returned within 30 days of delivery get a full refund.", CAPTURED_R1),
    ("An item defective in normal use is covered for 1 year from delivery.", CAPTURED_R3),
])
def test_restating_a_rule_with_unrelated_numbers_confirms_it(quote, reply):
    assert classify_confirmation(quote, reply)[0] == "confirmed"
    records = answered(quote, reply)
    assert len(records) == 1, "no follow-up for a clear confirmation"
    out = analyse(quote, records)
    assert not blocks(out) and out["requirements"][0].text == quote and not out["amendments"]


@pytest.mark.parametrize("reply,elsewhere", [
    ("At 09:00: 48 hours of rain are forecast for the region.", True),   # the number, about something else
    (CAPTURED_OFF_TOPIC, True),
    ("Delivery drivers start at 7.", False),                             # related, but confirms nothing
])
def test_the_quoted_number_elsewhere_is_not_a_confirmation(reply, elsewhere):
    assert classify_confirmation(REQ2, reply)[0] == "unclear"
    (follow,) = follow_ups([record(REQ2, reply)])
    assert (follow["persona"] != "declan") == elsewhere, "off-topic goes to someone else; unconfirmed is asked again"


@pytest.mark.parametrize("reply,changed", [
    ("That page is out of date: changes close 24 hours before the delivery day.", {"hour": ["24"]}),
    ("Box changes can be made up to 24 hours before delivery; the old 48 hours rule was dropped.", {"hour": ["24"]}),
    ("Changes to a box close 48 days before the delivery day.", {"hour": ["48 day"]}),
])
def test_a_different_quantity_for_the_same_rule_is_a_correction(reply, changed):
    verdict, detail = classify_confirmation(REQ2, reply)
    assert verdict == "corrected" and detail["changed"] == changed


def test_correction_with_clear_evidence_is_adopted_and_both_rules_kept():
    fix = "That page is out of date: changes close 24 hours before the delivery day."
    records = answered(REQ2, fix)
    assert records[1]["reason"] == "conflict" and "Sources disagree" in records[1]["question"]
    out = analyse(REQ2, records)
    assert not blocks(out)
    req = out["requirements"][0]
    assert "24 hours" in req.text
    assert req.evidence[0].quote == REQ2 and req.evidence[0].source == "order"   # the original, with its source
    assert any(e.source == "interview" and "24 hours" in e.quote for e in req.evidence)
    (amendment,) = out["amendments"]
    assert amendment["original"] == REQ2 and amendment["original_ref"] == "request_text"
    assert "24 hours" in amendment["amended"] and amendment["evidence"]
    assert any(q.startswith("amended: REQ-1") for q in out["open_questions"])


def test_no_without_a_rule_then_a_clear_rule_is_adopted():
    records = answered(REQ2, "No, that's out of date.",
                       then="Changes now close 24 hours before the delivery day, replacing 48.")
    out = analyse(REQ2, records)
    assert not blocks(out) and "24 hours" in out["requirements"][0].text
    (amendment,) = out["amendments"]
    assert amendment["earlier_replies"] == [f"interview:{records[0]['key']}"], "kept, not adopted"
    assert amendment["evidence"] == [f"interview:{records[1]['key']}"]


def test_a_correction_that_never_states_the_rule_stays_unresolved():
    out = analyse(REQ2, answered(REQ2, "No, that's out of date.", then="No, that's out of date."))
    assert blocks(out)


def test_two_people_with_different_corrections_stay_unresolved():
    a = record(REQ2, "Changes close 24 hours before the delivery day.", "declan")
    b = record(REQ2, "Changes close 72 hours before the delivery day.", "roisin")
    out = analyse(REQ2, [a, b])
    assert blocks(out) and not out["amendments"]


def test_correction_and_confirmation_from_different_people_stay_unresolved():
    a = record(REQ2, "Changes close 24 hours before the delivery day.", "declan")
    b = record(REQ2, "Yes, that's right.", "roisin")
    assert blocks(analyse(REQ2, [a, b]))


def test_clarification_confirming_the_written_rule_is_recorded():
    records = answered(REQ2, "Changes close 24 hours before the delivery day.",
                       then="Yes, 48 hours before the delivery day still applies.")
    out = analyse(REQ2, records)
    assert not blocks(out) and out["requirements"][0].text == REQ2
    assert any(q.startswith("clarified: REQ-1") for q in out["open_questions"])


def test_units_and_money_are_compared_separately():
    # "within 7 days" confirmed although the reply adds an amount and a time.
    reply = "Missing or damaged items are refunded to your card if you contact us within 7 days; over $50 needs Aoife by 17:00."
    assert classify_confirmation(REQ3, reply)[0] == "confirmed"
    assert classify_confirmation(REQ3, "Missing items are refunded if you contact us within 14 days.")[0] == "corrected"


# ---- deflections and off-topic answers -----------------------------------------------

def test_deflection_is_unclear_and_asks_someone_else():
    assert unclear(CAPTURED_DEFLECT, "list", "people_only") == "deflected"
    r = {"key": "k1", "persona": "roisin", "topic": "people_only", "expects": "list", "ref": None,
         "question": "Which situations must always go to a person instead of being handled automatically? "
                     "Please list them.", "reply": CAPTURED_DEFLECT}
    (f,) = follow_ups([r])
    assert f["reason"] == "deflected" and f["persona"] != "roisin"


def test_deflected_topic_uses_the_marked_default_not_the_deflection():
    r = {"key": "k1", "persona": "roisin", "topic": "people_only", "expects": "list", "ref": None,
         "question": "Which situations must always go to a person?", "reply": CAPTURED_DEFLECT}
    f = {**r, "key": "k2", "persona": "tomas", "follow_up_of": "k1", "reply": CAPTURED_DEFLECT}
    out = analyse("Orders are packed daily.", [r, f])
    people_only = next(d for d in out["decisions"] if d.id == "people_only")
    assert people_only.default and "fees" not in people_only.value
    assert "people_only" in out["defaults"] and any(q.startswith("unclear: people_only") for q in out["open_questions"])
    assert not blocks(out), "never answered clearly is a marked default, not a contradiction"


def test_off_topic_time_does_not_become_the_schedule():
    assert unclear(CAPTURED_OFF_TOPIC, "time", "schedule") == "off_topic"
    assert unclear("10:00 UTC", "time", "schedule") is None, "a bare answer is still an answer"
    r = {"key": "k1", "persona": "declan", "topic": "schedule", "expects": "time", "ref": None,
         "question": "Which recurring jobs should run without anyone asking, and at what time of day?",
         "reply": CAPTURED_OFF_TOPIC}
    out = analyse("Orders are packed daily.", [r])
    schedule = next(d for d in out["decisions"] if d.id == "schedule")
    assert schedule.value is None and schedule.default


def test_two_clear_different_answers_still_block():
    rows = [{"key": str(i), "persona": p, "topic": "approval_channel", "expects": "text", "ref": None,
             "question": "Which team chat channel should approval requests go to?", "reply": reply}
            for i, (p, reply) in enumerate([("aoife", "#approvals"), ("tomas", "#finance-desk")])]
    rows[1]["follow_up_of"] = "0"
    assert blocks(analyse("Orders are packed daily.", rows))


# ---- the configured model timeout reaches both providers ------------------------

def test_model_timeout_reaches_both_providers(monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL_TIMEOUT", "150")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-key")
    assert models.Budget.from_env().timeout == 150
    openrouter = models.OpenRouterProvider()
    assert openrouter.client.timeout.read > 150 and openrouter.client.timeout.connect == 10.0

    seen = {}

    class Client:
        def __init__(self, api_key, http_options):
            seen["timeout_ms"] = http_options.timeout

    import google.genai

    monkeypatch.setattr(google.genai, "Client", Client)
    models.GeminiProvider()
    assert seen["timeout_ms"] > 150_000


class Answer(BaseModel):
    value: int


class Slow:
    def __init__(self, seconds):
        self.seconds = seconds

    async def generate(self, model, system, data, schema):
        await asyncio.sleep(self.seconds)
        return '{"value": 7}', {"input_tokens": 1, "output_tokens": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds,budget,expected", [(0.2, 0.6, 7), (0.6, 0.2, None)])
async def test_the_budget_timeout_governs_the_call(tmp_path, seconds, budget, expected):
    """Scaled down: a call inside HARNESS_MODEL_TIMEOUT completes, a call over
    it is cut at the budget and recorded; nothing else sets the deadline."""
    ledger = Ledger(tmp_path, harness="h")
    router = StageRouter(ledger, providers={"slow": Slow(seconds)}, routes={"analysis": "slow:m"},
                         budget=models.Budget(timeout=budget, min_interval=0))
    out = await router.call("analysis", "refine", {}, Answer, {"order_id": "o"})
    assert (out.value if out else None) == expected
