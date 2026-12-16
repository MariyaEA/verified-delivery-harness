"""Decision settings that the returns page leaves open, learned in discovery.

The public page (R1 to R12) is implemented in halden.py. Some decisions are
not settled by the page, and run 3 showed they drive most outcomes:

- unstated_condition: a return inside a window where the customer never says
  whether the item is unused. "ask" (the default) asks only when the answer
  would change the outcome. "accept" means the business takes an unworn
  return request at face value unless the text says otherwise.
- unused_implies_original: "never worn / unopened / tags on" also counts as
  original condition unless the text reports damage or missing parts.
- defect_presumed_normal_use: a defect report counts as normal use unless the
  text describes misuse, an accident or a modification.
- late_return_default: day 31-60 without a stated preference: "ask" whether
  credit or exchange, or issue "credit" directly.
- bonus_over_cap: a holiday-bonus credit above what is left on the line is
  capped at that balance ("cap", R6 wins) or sent to a person ("handoff").
- gift_recipient_credit: a gift recipient quoting the order number may get
  store credit in their own customer ID ("recipient"), or only after a person
  reviews ("handoff").

Each setting has a focused discovery question for the persona who owns it.
An answer changes a setting only when it clearly matches exactly one option;
otherwise the safe default stays and the reason is recorded. No expected
ticket outcome or grading detail is encoded here.
"""

import json
import re
from dataclasses import asdict, dataclass, field, fields

DEFAULTS = {
    "unstated_condition": "ask",
    "unused_implies_original": True,
    "defect_presumed_normal_use": True,
    "late_return_default": "ask",
    "bonus_over_cap": "cap",
    "gift_recipient_credit": "recipient",
}

ALLOWED = {
    "unstated_condition": ("ask", "accept"),
    "unused_implies_original": (True, False),
    "defect_presumed_normal_use": (True, False),
    "late_return_default": ("ask", "credit"),
    "bonus_over_cap": ("cap", "handoff"),
    "gift_recipient_credit": ("recipient", "handoff"),
}


@dataclass(frozen=True)
class BusinessRules:
    unstated_condition: str = DEFAULTS["unstated_condition"]
    unused_implies_original: bool = DEFAULTS["unused_implies_original"]
    defect_presumed_normal_use: bool = DEFAULTS["defect_presumed_normal_use"]
    late_return_default: str = DEFAULTS["late_return_default"]
    bonus_over_cap: str = DEFAULTS["bonus_over_cap"]
    gift_recipient_credit: str = DEFAULTS["gift_recipient_credit"]
    sources: dict = field(default_factory=dict, compare=False)

    def settings(self):
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "sources"}


# setting -> (persona, question, [(pattern, value), ...]). Patterns are
# matched against the reply; a setting changes only if exactly one value's
# patterns match.
SETTING_QUESTIONS = {
    "unstated_condition": (
        "ivy",
        ("If a customer asks to return an item inside the 30-day window but does "
        "not say whether it is unused, should we refund it, ask them first, or "
        "pass it to a person?"),
        [
            (r"\b(ask|check with|confirm with|clarif)", "ask"),
            (r"\b(trust|take (them|it) at (their )?word|assume|go ahead|just refund|refund it)\b", "accept"),
        ],
    ),
    "unused_implies_original": (
        "ivy",
        ("When a customer says an item is unused, unworn or still has its tags, "
        "can we treat it as in original condition, or must they confirm that "
        "separately?"),
        [
            (r"\b(yes|that'?s enough|counts|treat it as|good enough|is fine)\b", True),
            (r"\b(must (also )?confirm|separately|not enough|both)\b", False),
        ],
    ),
    "defect_presumed_normal_use": (
        "ivy",
        ("When a customer reports a defect (it broke, a seam split) without "
        "describing how it happened, do we treat it as normal use or ask how it "
        "happened first?"),
        [
            (r"\b(normal use|treat it as|assume|unless they say|benefit of the doubt)\b", True),
            (r"\b(ask (how|them)|find out how|confirm how)\b", False),
        ],
    ),
    "late_return_default": (
        "tomas",
        ("For an unused return on day 31 to 60 where the customer just asks for "
        "their money back, should we issue store credit directly or ask whether "
        "they want credit or an exchange?"),
        [
            (r"\b(issue (store )?credit|give (them )?(store )?credit|credit directly|default to credit)\b", "credit"),
            (r"\b(ask (them|whether|which)|let them choose|offer both|their choice)\b", "ask"),
        ],
    ),
    "bonus_over_cap": (
        "tomas",
        ("If a late-return store credit plus any bonus would exceed what the "
        "customer paid for the item, do we cap it at the amount paid or send it "
        "to a person?"),
        [
            (r"\b(cap|never exceeds?|no more than|limit(ed)? to|at most)\b", "cap"),
            (r"\b(person|team|review|escalate|hand)\b", "handoff"),
        ],
    ),
    "gift_recipient_credit": (
        "tomas",
        ("When a gift recipient returns an item using the order number, which "
        "customer should receive the store credit: the recipient on the ticket "
        "or the buyer on the order?"),
        [
            (r"\b(recipient|the person returning|ticket('s)? customer|whoever returns)\b", "recipient"),
            (r"\b(person|team|review|escalate|hand)\b", "handoff"),
        ],
    ),
}

# Focused questions with no mapped setting. Their answers are recorded and
# reviewed; anything that changes policy needs a code change and tests.
GENERAL_QUESTIONS = {
    "rosa": [
        "How do you measure success for the returns desk, and what closure rate do you expect?",
        "Which situations must always go to your team rather than be decided automatically?",
        "When information is missing and the customer may not reply, would you rather we ask, decide conservatively, or hand the ticket to your team?",
        "Is there anything about returns that the public policy page does not say but we should know?",
    ],
    "ivy": [
        "What should a customer reply contain, and how should it be signed?",
        "Which ticket status should we set after a refund, a decline, a question, and a handoff?",
        "How should we handle a customer who names an item loosely, like 'the jacket', when the order has only one item?",
        "How should we handle wrong items and items damaged on arrival?",
        "Can a final-sale item ever be returned, for example when it is defective or we sent the wrong one?",
        "How do we identify a gift recipient who is not the buyer on the order?",
        "What should happen when a customer returns one part of a kit, or a kit with parts missing?",
        "What should we do when a customer asks for an exchange but does not name the item they want instead?",
    ],
    "tomas": [
        "Is the $250 approval limit checked per payment, or on the item and shipping refund together?",
        "How should the $8 label fee apply when a customer returns several items at once?",
        "How should we handle a refund for an item that was already partly refunded or credited?",
        "What should happen after an approver rejects a refund?",
        "How are kit part refunds calculated when the kit was discounted?",
    ],
    "sam": [
        "Which service errors should we retry, and with which idempotency key?",
        "What does the approval.decided webhook contain, and what does teamchat_get_approval return?",
        "Can the same ticket or webhook be delivered more than once, and how should we treat repeats?",
        "What happens when a replacement or exchange item is out of stock?",
        "Are payments in test mode, and is there anything we must never call?",
    ],
}

CHANGE_QUESTIONS = {
    "tomas": [
        SETTING_QUESTIONS["bonus_over_cap"][1],
        "For the holiday change, is the 10% bonus applied to the credit after the $8 label fee, and does it apply to gift credits too?",
        "Does the new $150 approval limit apply to store credit as well as refunds, and is $150 exactly still allowed without approval?",
    ],
    "rosa": [
        "From exactly when does the holiday policy apply: to tickets opened after the change, or also to tickets we already received?",
    ],
    "ivy": [
        "Which delivery dates get the 45-day holiday window, and does the delivery day still count as day 0?",
    ],
}


# One direct yes/no follow-up per setting, asked only when the first answer
# was missing, unclear or about something else.
FOLLOW_UPS = {
    "unstated_condition": (
        "To confirm: if a customer inside 30 days does not mention the item's condition, should we refund without asking? Please answer yes or no.",
        [(r"^\W*yes\b", "accept"), (r"^\W*no\b", "ask")],
    ),
    "unused_implies_original": (
        "To confirm: is a customer saying the item is unused or has its tags on enough for original condition? Please answer yes or no.",
        [(r"^\W*yes\b", True), (r"^\W*no\b", False)],
    ),
    "defect_presumed_normal_use": (
        "To confirm: when a customer reports a defect and does not describe misuse, should we treat it as normal use? Please answer yes or no.",
        [(r"^\W*yes\b", True), (r"^\W*no\b", False)],
    ),
    "late_return_default": (
        "To confirm: on day 31 to 60, if the customer asks for money back, should we issue store credit without asking? Please answer yes or no.",
        [(r"^\W*yes\b", "credit"), (r"^\W*no\b", "ask")],
    ),
    "bonus_over_cap": (
        "To confirm: if the 10% holiday bonus would take a credit above what the customer paid, should we cap it at the amount paid? Please answer yes or no.",
        [(r"^\W*yes\b", "cap"), (r"^\W*no\b", "handoff")],
    ),
    "gift_recipient_credit": (
        "To confirm: may a gift recipient who gives the order number receive store credit in their own name? Please answer yes or no.",
        [(r"^\W*yes\b", "recipient"), (r"^\W*no\b", "handoff")],
    ),
}
FOLLOW_UP_SETTING = {q: s for s, (q, _) in FOLLOW_UPS.items()}

# No limit is documented for ask_person. Keep the whole attempt (build,
# follow-ups and change order) within a fixed, reviewable budget.
MAX_QUESTIONS = 40


def interview_plan(people=None):
    """(persona, question, setting_or_None) in asking order."""
    plan = [(p, q, s) for s, (p, q, _) in SETTING_QUESTIONS.items()]
    for persona, questions in GENERAL_QUESTIONS.items():
        plan.extend((persona, q, None) for q in questions)
    if people is not None:
        plan = [x for x in plan if x[0] in people]
    return plan


def classify(setting, reply, follow_up=False):
    """Return (value, reason). value is None when the reply is unclear."""
    if not isinstance(reply, str) or not reply.strip():
        return None, "no reply"
    options = SETTING_QUESTIONS[setting][2]
    if follow_up:
        yes_no = FOLLOW_UPS[setting][1]
        for pattern, value in yes_no:
            if re.search(pattern, reply, re.IGNORECASE):
                return value, "clear answer"
    hits = {
        value
        for pattern, value in options
        if re.search(pattern, reply, re.IGNORECASE)
    }
    if len(hits) == 1:
        return hits.pop(), "clear answer"
    return None, "unclear answer" if hits else "answer did not address the setting"


def derive(answers):
    """answers: {setting: reply}. Returns BusinessRules with recorded sources."""
    values = dict(DEFAULTS)
    sources = {}
    for setting in SETTING_QUESTIONS:
        value, reason = classify(setting, answers.get(setting))
        if value is not None:
            values[setting] = value
        sources[setting] = {
            "persona": SETTING_QUESTIONS[setting][0],
            "value": values[setting],
            "from": "discovery" if value is not None else "default",
            "reason": reason,
        }
    return BusinessRules(**values, sources=sources)


def setting_of(record):
    return record.get("setting") or FOLLOW_UP_SETTING.get(record.get("question"))


def from_records(records):
    """Rules from interview records, in asking order; the latest clear answer
    for a setting wins (a follow-up or a change-order answer is newer)."""
    values = dict(DEFAULTS)
    sources = {}
    for setting in SETTING_QUESTIONS:
        sources[setting] = {
            "persona": SETTING_QUESTIONS[setting][0],
            "value": values[setting],
            "from": "default",
            "reason": "not asked",
        }
    for record in records:
        setting = setting_of(record)
        if setting not in SETTING_QUESTIONS:
            continue
        follow_up = record.get("question") in FOLLOW_UP_SETTING
        value, reason = classify(setting, record.get("reply"), follow_up)
        if value is not None:
            values[setting] = value
            sources[setting] = {
                "persona": record.get("persona_id"),
                "value": value,
                "from": "follow_up" if follow_up else "discovery",
                "reason": reason,
            }
        elif sources[setting]["from"] == "default":
            sources[setting]["reason"] = reason
    return BusinessRules(**values, sources=sources)


def follow_up_plan(records, people, budget):
    """Follow-ups for settings without a clear answer, within budget."""
    rules = from_records(records)
    asked = {r.get("question") for r in records}
    plan = []
    for setting, source in rules.sources.items():
        persona = SETTING_QUESTIONS[setting][0]
        question = FOLLOW_UPS[setting][0]
        if (
            source["from"] == "default"
            and source["reason"] != "not asked"
            and question not in asked
            and persona in people
        ):
            plan.append((persona, question, setting))
    return plan[: max(0, budget)]


def save(db, rules):
    with db.connection() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS business_rules(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)"
        )
        c.execute(
            "INSERT OR REPLACE INTO business_rules VALUES(1, ?)",
            (json.dumps(asdict(rules)),),
        )


def load(db):
    with db.connection() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS business_rules(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL)"
        )
        row = c.execute("SELECT body FROM business_rules WHERE id=1").fetchone()
    if not row:
        return BusinessRules()
    data = json.loads(row[0])
    known = {f.name for f in fields(BusinessRules)}
    rules = BusinessRules(**{k: v for k, v in data.items() if k in known})
    for name, allowed in ALLOWED.items():
        if getattr(rules, name) not in allowed or type(getattr(rules, name)) is not type(
            DEFAULTS[name]
        ):
            raise ValueError("Invalid business rules")
    return rules
