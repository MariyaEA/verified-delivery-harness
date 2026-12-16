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
  paid with the bonus on top ("bonus", the default: the change order's worked
  example offers $167.20 = $152 plus 10% on a $160 item), capped at that
  balance ("cap", R6 wins) or sent to a person ("handoff"). Only an answer
  that speaks about the bonus changes it; a restatement of R6 alone does not.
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
    "bonus_over_cap": "bonus",
    "gift_recipient_credit": "recipient",
}

ALLOWED = {
    "unstated_condition": ("ask", "accept"),
    "unused_implies_original": (True, False),
    "defect_presumed_normal_use": (True, False),
    "late_return_default": ("ask", "credit"),
    "bonus_over_cap": ("bonus", "cap", "handoff"),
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
            (r"\b(on top|full bonus|pay the bonus|keep the bonus|bonus (still |always )?applies|allow (it|the bonus))\b", "bonus"),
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
        "What does the approval.decided webhook contain, and what does teamchat_get_approval return?",
        "Can the same ticket or webhook be delivered more than once, and how should we treat repeats?",
        "What happens when a replacement or exchange item is out of stock?",
        "Are payments in test mode, and is there anything we must never call?",
    ],
}

# Asked after the change is live, for the record (pipeline.change_review).
# None maps to a setting: the change order's explicit values decide.
CHANGE_QUESTIONS = {
    "tomas": [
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
        [(r"^\W*yes\b", "cap"), (r"^\W*no\b", "bonus")],
    ),
    "gift_recipient_credit": (
        "To confirm: may a gift recipient who gives the order number receive store credit in their own name? Please answer yes or no.",
        [(r"^\W*yes\b", "recipient"), (r"^\W*no\b", "handoff")],
    ),
}
FOLLOW_UP_SETTING = {q: s for s, (q, _) in FOLLOW_UPS.items()}
# A reply must speak about this topic to change the setting. Run 3 showed
# people answer with a rule's text; "R6 Cap. ... never exceeds ..." restates
# R6 and says nothing about the holiday bonus. A yes/no follow-up passes.
REQUIRED_TOPIC = {"bonus_over_cap": r"(\bbonus|\bholiday|\b10 ?%)"}

# The brief's Factory contract v1 documents ask_person as "Up to 60
# questions per order". Whether a change order has its own 60 is not stated,
# so the build, its follow-ups and the change order share one budget.
MAX_QUESTIONS = 60

# Documented requirements, each asked of its owner in one focused question.
# Run 3 showed a person answers a broad question with a single fact (Tomas
# was asked about five topics and answered only R5), so every requirement
# gets its own question. expect: a reply that addresses the requirement.
# A reply that does not gets the rephrased question once, within budget.
# implementation: where the answer is enforced at runtime.
REQUIREMENTS = [
    ("success", "rosa",
     "How do you measure success for the returns desk, and what closure rate do you expect?",
     r"\b(70|percent|%|breach|without (my|the) team)",
     "What share of routine tickets should close without your team touching them?",
     "Routine tickets close without a person; questions only when the answer changes the outcome (resolve_unknowns)."),
    ("R11", "rosa",
     "Which situations must always go to your team rather than be decided automatically?",
     r"\b(R11|injur|safety|legal|dispute)",
     "Which customer situations, such as injuries or legal threats, must go to a person?",
     "Risk text and model flags hand off before any payment (handoff.risk*)."),
    ("R11.history", "rosa",
     "How many returns by the same customer in the last 90 days should send a ticket to your team?",
     r"\b(R11|more than (3|three)|90 days)",
     "At how many recent returns by one customer should your team review the ticket?",
     "helpdesk_customer_returns(90) > 3 hands off (handoff.history)."),
    ("R5", "tomas",
     "How do the original shipping fee and the $8 return label fee work on a refund?",
     r"\b(R5|label|shipping)",
     "When do we refund the original shipping fee and when do we deduct a label fee?",
     "evaluate_return R5: free label and shipping refund on seller error, otherwise $8 once per return (combined())."),
    ("R6", "tomas",
     "What is the most we may refund or credit on an item that was already partly refunded?",
     r"\b(R6|never exceed|already refunded|cap)",
     "Can a refund or credit ever exceed what was paid for the item?",
     "R6 cap per line; payments_refund refuses more than the remaining balance; bonus cap setting."),
    ("R10", "tomas",
     "Above what amount does a single refund or store credit need approval, and where is it approved?",
     r"\b(R10|\$?250|approv)",
     "What refund amount needs a person's approval before we pay it?",
     "Plans above policy.approval_limit wait for teamchat approval (financial(), combined())."),
    ("payment_method", "tomas",
     "Which payment method should refunds be returned to?",
     r"\b(original payment|payment method|same card)",
     "Do refunds always go back to the original payment method?",
     "payments_refund refunds the order's line; no other payout path exists."),
    ("R1", "ivy",
     "How many days after delivery does an unused item qualify for a full refund, and is the delivery day day 0?",
     r"\b(R1|30 days|day 0|full refund)",
     "What is the full-refund return window, counted from the delivery date?",
     "policy.return_window; day 0 is delivery (evaluate_return R1)."),
    ("R2", "ivy",
     "What do customers get when they return an unused item after the full-refund window, and when do returns stop?",
     r"\b(R2|store credit|exchange|day 60|60 days)",
     "What happens to unused returns between day 31 and day 60?",
     "R2 offers credit with the amount, or an exchange; late_return_default setting."),
    ("R3", "ivy",
     "How long are defective items covered, and do we offer a replacement or a refund first?",
     r"\b(R3|defect|replacement|1 year|one year)",
     "What do we offer for an item that fails in normal use?",
     "R3 replacement first, refund fallback when out of stock or declined; defect_presumed_normal_use setting."),
    ("R4", "ivy",
     "Can a final-sale item ever be returned, for example when it is defective or we sent the wrong one?",
     r"\b(R4|final.sale)",
     "What is our rule for returning final-sale items?",
     "R4 declines non-defective final-sale items; wrong item on a final-sale line goes to a person."),
    ("R7", "ivy",
     "How much do we deduct when an item comes back without all the parts it was sold with?",
     r"\b(R7|15|missing|incomplete)",
     "What happens to the refund when parts are missing from a returned item?",
     "R7 15% deduction on that item."),
    ("R8", "ivy",
     "What may a customer receive when they return an item they were given as a gift?",
     r"\b(R8|gift|store credit)",
     "Can a gift recipient get money back, or only store credit?",
     "R8 credit only; gift_recipient_credit setting."),
    ("R9", "ivy",
     "What must a customer give us to identify their order before we act on a return?",
     r"\b(R9|order number|email)",
     "What do we do when a customer gives neither an order number nor a matching email?",
     "R9 asks for the order number or matching email and takes no other action (ask.identity)."),
    ("R12", "ivy",
     "What should happen when a customer returns one part of a kit, or a kit with parts missing?",
     r"\b(R12|kit)",
     "How is a single kit part refunded?",
     "R12 kit price x part list price / sum of list prices (matching kit parts)."),
    ("reply_style", "ivy",
     "What should a customer reply contain, and how should it be signed?",
     r"\b(plain|short|sign|Halden Trail Support|clause)",
     "How should our replies to customers be written and signed?",
     "messages(): short reply naming the rules, signed Halden Trail Support."),
    ("test_mode", "sam",
     "Are payments in test mode, and is there anything we must never call?",
     r"\b(test mode|test payment)",
     "Should every payment call go to the test payment system?",
     "World app token only; live money is never configured."),
    # Run 4 merged these two: "so a retry never pays twice" (idempotency)
    # matched "retry" and the 503 fact was never surfaced. Each requirement
    # now has its own question and is addressed only by its own words.
    ("idempotency", "sam",
     "Do payment and other money calls need idempotency keys, and how should the keys be built?",
     r"\b(idempoten\w*|keys?)\b",
     "Must every money call carry an idempotency key so a repeat is not paid twice?",
     "Stable idempotency keys per ticket, phase and step; effects table."),
    ("outage", "sam",
     "Does the help desk sometimes return HTTP 503, and how should we retry those temporary errors?",
     r"\b(503|5\d\d|unavailable|outages?|temporar\w*|briefly down|goes down|is down|time-?outs?)\b",
     "Does the help desk ever return 503 or go down briefly, and what should we do when it does?",
     "World calls retry transient errors (services.py); durable job retries with backoff (jobs.py); replies and payments keep their idempotency keys across retries."),
    ("approval_channel", "sam",
     "Which team chat channel should refund approval requests be posted to?",
     r"(refund-approvals|channel)",
     "Where in team chat do approval requests go?",
     "teamchat_request_approval channel refund-approvals."),
    ("duplicates", "sam",
     "Can the same ticket or webhook be delivered more than once, and how should we treat repeats?",
     r"\b(twice|more than once|duplicate|approval\.decided|again)",
     "Can an approval decision arrive twice, and what should happen the second time?",
     "Deliveries and approvals are deduplicated; ApprovalStore claim; effects keyed."),
]
REQUIREMENT_FOLLOW_UPS = {r[4]: r[0] for r in REQUIREMENTS}


def interview_plan(people=None):
    """(persona, question, setting_or_None) in asking order: one question per
    documented requirement first, then the open settings, then the rest."""
    # Ask Sam about the documented outage before optional questions or retries.
    ordered = sorted(REQUIREMENTS, key=lambda entry: entry[0] != "outage")
    plan = [(p, q, None) for _, p, q, *_ in ordered]
    plan += [(p, q, s) for s, (p, q, _) in SETTING_QUESTIONS.items()]
    asked = {q for _, q, _ in plan}
    for persona, questions in GENERAL_QUESTIONS.items():
        plan.extend((persona, q, None) for q in questions if q not in asked)
    if people is not None:
        plan = [x for x in plan if x[0] in people]
    return plan


RULE_RESTATEMENT = re.compile(r"^\W*R\d{1,2}\b")


def classify(setting, reply, follow_up=False):
    """Return (value, reason). value is None when the reply is unclear.

    Run 4: the bonus follow-up was answered with R6's text ("R6 Cap. A
    refund or credit never exceeds ..."); follow-ups skipped the topic gate
    and "never exceeds" set the cap, overriding the change order's own
    worked example. Now a restated policy rule never changes a setting, and
    the topic gate applies to every answer. A reply that starts with a
    plain yes or no to the direct yes/no follow-up is grounded by that
    question and is still accepted.
    """
    if not isinstance(reply, str) or not reply.strip():
        return None, "no reply"
    if RULE_RESTATEMENT.match(reply):
        return None, "rule restatement"
    options = SETTING_QUESTIONS[setting][2]
    if follow_up:
        yes_no = FOLLOW_UPS[setting][1]
        for pattern, value in yes_no:
            if re.search(pattern, reply, re.IGNORECASE):
                return value, "clear answer"
    required = REQUIRED_TOPIC.get(setting)
    if required and not re.search(required, reply, re.IGNORECASE):
        return None, "answer did not address the setting"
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


def requirement_coverage(records):
    """requirement -> {persona, question, reply, status}. status is
    addressed, unrelated (a reply that does not address it), unanswered or
    not_asked. The latest asked question (rephrase included) wins."""
    by_question = {}
    for record in records:
        by_question[record.get("question")] = record
    coverage = {}
    for rid, persona, question, expect, rephrase, implementation in REQUIREMENTS:
        status, reply, asked = "not_asked", None, None
        for q in (question, rephrase):
            record = by_question.get(q)
            if not record:
                continue
            asked, reply = q, record.get("reply")
            if not reply:
                status = "unanswered" if status != "addressed" else status
            elif re.search(expect, reply, re.IGNORECASE):
                status = "addressed"
            elif status != "addressed":
                status = "unrelated"
        coverage[rid] = {
            "persona": persona,
            "question": asked or question,
            "reply": reply,
            "status": status,
            "implementation": implementation,
        }
    return coverage


def follow_up_plan(records, people, budget):
    """Follow-ups, within budget. First a yes/no question for each setting
    without a clear answer (these change runtime decisions), then the
    rephrased question for each requirement whose reply was unrelated or
    missing. Each follow-up is asked at most once."""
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
    coverage = requirement_coverage(records)
    for rid, persona, _, _, rephrase, _ in REQUIREMENTS:
        if (
            coverage[rid]["status"] in ("unrelated", "unanswered")
            and rephrase not in asked
            and persona in people
        ):
            plan.append((persona, rephrase, None))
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


# Values the holiday change order sets explicitly. A change-time answer
# that states another value for the same rule is a conflict: run 4 recorded
# "R10 ... above $250" as confirmed because the returns page itself was not
# updated with the change.
HOLIDAY_AMENDMENT_VALUES = {
    "R10": {"amounts": {"150"}, "note": "approval limit drops to $150"},
}


def amounts(text):
    return {
        a.replace(",", "").removesuffix(".00")
        for a in re.findall(r"\$\s?(\d[\d,]*(?:\.\d\d)?)", text)
    }


def policy_check(records, page_text, amendment=None):
    """Compare rule statements in replies with the policy in force.

    A reply that quotes a rule (it starts with "R<n>") is "confirmed" when its
    words appear in the page, and "differs" otherwise. With an amendment (a
    change order), a reply about an amended rule that states a value other
    than the amended one is "conflicts_with_change" and is never confirmed;
    one that states the amended value is "confirmed". A difference is an
    unresolved business decision for the operator: the implemented policy
    is never changed from an answer.
    """

    def words(value):
        return " ".join(re.findall(r"[a-z0-9$%.]+", str(value).casefold()))

    page = words(page_text or "")
    checks = []
    for record in records:
        reply = record.get("reply")
        if not isinstance(reply, str):
            continue
        rule = re.match(r"\s*(R\d{1,2})\b", reply)
        if not rule:
            continue
        amended = (amendment or {}).get(rule[1])
        stated = amounts(reply)
        if amended and stated and not stated <= amended["amounts"]:
            status = "conflicts_with_change"
        elif amended and stated:
            status = "confirmed"
        elif amended:
            status = "differs"  # says nothing about the amended value
        else:
            status = "confirmed" if page and words(reply) in page else "differs"
        check = {"rule": rule[1], "persona": record.get("persona_id"), "status": status}
        if status == "conflicts_with_change":
            check["superseded"] = sorted(stated - amended["amounts"])
            check["amended"] = amended["note"]
        checks.append(check)
    return checks
