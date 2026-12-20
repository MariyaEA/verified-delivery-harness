"""Generic discovery from the order, documented World tools and personas.

Nothing here knows the client. Questions come from three sources:

1. Requirement confirmations: each sentence of the order and the policy
   pages that states an obligation, limit, number or schedule is put to the
   persona whose role best matches it ("Is this exactly right today?").
2. Topic questions every delivery needs (approvals, people-only cases,
   recurring work, duplicates, outages, reply style, test mode, examples).
3. Follow-ups for unclear replies: empty, hedged, redirected to someone
   else, or missing the number/time/yes-no the question asked for.

The brief allows 60 questions per order. QuestionBudget counts every
ask_person call, including retries, and refuses the 61st. Records are
saved after every reply so an interrupted discovery resumes without
asking again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..diagnostics import is_transient, not_sent, retry_transient
from .catalog import classify

QUESTION_LIMIT = 60
MAX_CONFIRMATIONS = 24
SIGNAL = re.compile(
    r"\b(must|should|never|always|only|within|up to|at least|at most|no more than|"
    r"approv\w*|refund\w*|credit\w*|deposit\w*|fee\w*|charge\w*|every|daily|weekly|"
    r"each (day|night|morning|week)|before|after|unless|except|limit\w*|"
    r"\d+\s*(%|percent|days?|hours?|minutes?)|\$\s?\d)",
    re.IGNORECASE,
)
HEDGE = re.compile(
    r"\b(not sure|don'?t know|no idea|depends|it varies|maybe|"
    # "ask Declan" defers to someone; "ask for a photo" or "ask the customer"
    # is an instruction inside a rule, not a hedge.
    r"ask (?!for\b|the customer|customers?\b|them\b|him\b|her\b|again\b|politely\b)\w+|"
    r"check with|not my (?:area|call)|can'?t say|unsure)\b",
    re.IGNORECASE,
)
NUMBER = re.compile(r"\$\s?\d[\d,]*(?:\.\d{1,2})?|\b\d+(?:\.\d+)?\s*(?:%|percent|days?|hours?|minutes?|cents?)?")
TIME = re.compile(r"\b([01]?\d|2[0-3])(?::([0-5]\d))?\s*(am|pm)?\b", re.IGNORECASE)
YES_NO = re.compile(r"\b(yes|no|yep|nope|correct|right|exactly|absolutely|never|always)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Topic:
    id: str
    question: str
    expects: str  # text | number | money | time | yes_no | list
    roles: tuple[str, ...]


TOPICS = (
    Topic("success", "What single outcome would make this software a success for {client}, and how will you measure it?", "text", ("owner", "manager", "lead", "director", "founder")),
    Topic("approval_threshold", "Above what amount, with its currency, must a person approve a payment, refund or credit before it is sent?", "money", ("finance", "account", "owner", "manager")),
    Topic("approval_channel", "Which team chat channel should approval requests go to?", "text", ("finance", "operations", "ops", "manager")),
    Topic("people_only", "Which situations must always go to a person instead of being handled automatically? Please list them.", "list", ("support", "manager", "owner", "lead")),
    Topic("schedule", "Which recurring jobs should run without anyone asking, and at what time of day (and in which time zone)?", "time", ("operations", "ops", "warehouse", "manager", "coordinator")),
    Topic("duplicates", "If the same request reaches us twice, perhaps with a different reference number, what should happen?", "text", ("engineer", "tech", "it", "developer", "operations")),
    Topic("outages", "When a system we depend on is temporarily down, how many minutes may work wait before a person must be told?", "number", ("engineer", "tech", "it", "operations")),
    Topic("permanent_errors", "When a request can never succeed (for example invalid data), who should be told and how?", "text", ("engineer", "tech", "support", "operations")),
    Topic("reply_style", "How should messages to customers be written and signed?", "text", ("support", "customer", "service", "manager")),
    Topic("test_mode", "Must every payment in this engagement be a simulated test-mode operation, with no real money moved?", "yes_no", ("engineer", "tech", "finance", "owner")),
    Topic("omissions", "What does the public policy get wrong or leave out today?", "text", ("support", "manager", "operations", "owner")),
    Topic("example", "Please give one concrete recent example with real numbers: what came in, what we should do, and the exact amount.", "money", ("manager", "support", "finance", "owner")),
)


def key(persona: str, question: str) -> str:
    return hashlib.sha256(f"{persona}\n{question}".encode()).hexdigest()[:16]


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+\s*[-*•]?\s*", text or "")
    return [" ".join(p.split()) for p in parts if len(p.split()) >= 4]


def candidates(order_text: str, pages: dict[str, str]) -> list[tuple[str, str, str]]:
    """(source, ref, sentence) that state a rule, deduplicated, in order."""
    out, seen = [], set()
    sources = [("order", "request_text", order_text)] + [
        ("policy", f"page:{pid}", text) for pid, text in pages.items()
    ]
    for source, ref, text in sources:
        for s in sentences(text):
            folded = s.casefold()
            if SIGNAL.search(s) and folded not in seen:
                seen.add(folded)
                out.append((source, ref, s[:300]))
    return out


PERSONA_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")  # ask_person's documented persona_id


def _people_holder(view):
    """The people listing in a World view: ``personas`` or ``people``, at the
    top level, under ``data`` or under ``data.run``."""
    data = view.get("data", view) if isinstance(view, dict) else None
    for holder in (data, data.get("run") if isinstance(data, dict) else None):
        if isinstance(holder, dict):
            for key in ("personas", "people"):
                if isinstance(holder.get(key), (list, dict)):
                    return holder[key]
    return None


def people_from_view(view) -> list[dict]:
    """[{id, role}] from the World view, tolerant of list or mapping shapes.
    Only ids that ask_person accepts are kept; nothing is derived from names."""
    people = _people_holder(view)
    if people is None:
        return []
    entries = people.items() if isinstance(people, dict) else enumerate(people)
    out = []
    for k, v in entries:
        if isinstance(v, str):
            pid, role = v, ""
        elif isinstance(v, dict):
            pid = v.get("persona_id") or v.get("id") or (k if isinstance(k, str) else None)
            role = " ".join(str(v.get(f) or "") for f in ("role", "title", "display_name", "name", "description", "about"))
        else:
            continue
        if isinstance(pid, str) and PERSONA_ID.match(pid.strip().casefold()):
            out.append({"id": pid.strip().casefold(), "role": " ".join(role.split())[:300]})
    return out


def view_shape(view, depth=0):
    """Keys and types only (no values), to diagnose an unrecognised view."""
    if depth > 6:
        return "..."
    if isinstance(view, dict):
        return {k: view_shape(v, depth + 1) for k, v in list(view.items())[:40]}
    if isinstance(view, list):
        return [view_shape(view[0], depth + 1)] if view else []
    return type(view).__name__


class PeopleUnavailable(Exception):
    pass


class DiscoveryUnavailable(TimeoutError):
    """The World stayed unreachable longer than the discovery outage budget.
    Transient by type: the order is retried later, the questions that were
    never sent stay unspent."""


# ---- tool-driven scenario questions ---------------------------------------
# People in the World answer specific questions and deflect broad ones. The
# app's own documented tools say which decisions the product must make
# (refund or credit, skip, merge, file a report), so each effect tool yields
# one concrete question to the person whose role best matches it. Nothing
# here names a client: the wording comes from the tool's documentation.
MAX_TOOL_QUESTIONS = 12
SCHEDULE_WORDS = re.compile(r"(?i)\b(weekly|daily|monthly|report|summary|digest|nightly|each week|every)\b")


def _gist(description: str) -> str:
    first = re.split(r"(?<=[.;(])\s|\(", description or "", maxsplit=1)[0]
    return " ".join(first.split()).rstrip(" .;:")[:140]


def tool_questions(tools, people, client, load=None):
    """Specific questions derived from the app's effect tools."""
    if not people:
        return []
    info = classify(tools)
    load = dict(load or {})
    out = []
    for tool in sorted(tools, key=lambda t: t.get("name", "")):
        name = tool.get("name")
        t = info.get(name)
        if t is None or not t.effect or t.factory_only or name in ("ask_person", "practice_reset"):
            continue
        desc = tool.get("description") or ""
        gist = _gist(desc) or name.replace("_", " ")
        review = bool(re.search(r"(?i)needs? review|approv", desc))
        if t.money:
            q = (f"For {client}: when do we do this - \"{gist}\"? Walk me through one real case: what the customer "
                 "reports, exactly how the amount is worked out, any time limit, which cases are excluded, and "
                 "above what amount (with currency) a person must approve it and in which chat channel.")
            expects = "money"
        elif SCHEDULE_WORDS.search(desc) and "channel" not in t.properties:
            q = (f"For {client}: \"{gist}\" - how often does this happen, on which day and at what time "
                 "(with time zone), and what must it contain?")
            expects = "time"
        elif "channel" in t.properties:
            q = (f"For {client}: \"{gist}\" - which cases go to a person, in which exact chat channel "
                 "(its name), and who decides there?")
            expects = "text"
        else:
            q = (f"For {client}: when should we do this - \"{gist}\"? Give the exact rule, any time limit or "
                 "cutoff, the exceptions" + (", and when a person must decide instead." if review else "."))
            expects = "text"
        persona = best_person(people, gist + " " + name.replace("_", " "), (), load)
        load[persona] = load.get(persona, 0) + 1
        out.append({"persona": persona, "question": q[:500], "topic": f"tool:{name}", "expects": expects,
                    "ref": f"tool:{name}"})
    money_first = sorted(out, key=lambda q: (q["expects"] != "money", q["topic"]))
    return money_first[:MAX_TOOL_QUESTIONS]


STATES_RULE = re.compile(r"\d|\b(must|never|always|only|needs?|requires?|cannot|can't|not allowed|no more than)\b",
                         re.IGNORECASE)


def canned(records):
    """Replies one person gave word for word to different questions: a
    stock deflection, never an answer."""
    seen: dict[tuple[str, str], set] = {}
    for r in records:
        reply = " ".join((r.get("reply") or "").split()).casefold()
        if reply:
            seen.setdefault((r.get("persona"), reply), set()).add(r.get("question"))
    # A rule repeated to related questions ("Anything over $40 needs
    # approval") is an answer; only a repeated reply stating no rule is stock.
    return {k for k, qs in seen.items() if len(qs) > 1 and not STATES_RULE.search(k[1])}


QUESTION_CHARS = 300


def valid_written(questions, people, asked_questions, per_person=3):
    """Model-written questions, kept only when they name a known person, are
    short, end with a question mark and are not near-duplicates of one
    already asked (shared-word overlap)."""
    ids = {p["id"] for p in people}
    kept, count = [], {}
    seen = [set(stems(q)) for q in asked_questions]
    for q in questions or []:
        if not isinstance(q, dict):
            continue
        persona, text = q.get("persona"), " ".join(str(q.get("question") or "").split())
        if persona not in ids or not (12 <= len(text) <= QUESTION_CHARS) or not text.endswith("?"):
            continue
        words = set(stems(text))
        if not words or any(len(words & s) / max(1, len(words | s)) >= 0.6 for s in seen):
            continue
        if count.get(persona, 0) >= per_person:
            continue
        count[persona] = count.get(persona, 0) + 1
        seen.append(words)
        topic = re.sub(r"[^a-z0-9_]+", "-", str(q.get("topic") or "adaptive").casefold())[:40] or "adaptive"
        kept.append({"persona": persona, "question": text, "topic": f"adaptive:{topic}", "expects": "text",
                     "ref": None})
    return kept


def best_person(people, text, roles=(), load=None):
    load = load or {}
    words = set(re.findall(r"[a-z]{3,}", text.casefold())) | set(roles)

    def score(p):
        role = p["role"].casefold()
        hits = sum(1 for w in words if w in role)
        return (-hits, load.get(p["id"], 0), p["id"])

    return min(people, key=score)["id"]


# A reply that answers a different question than the one asked: the World's
# people may point at what they can talk about, or answer with an unrelated
# fact. Either is treated as unclear so the follow-up budget is used.
DEFLECT = re.compile(
    r"\b(ask me about|i can (?:only )?(?:tell|help) you (?:about|with)|(?:that'?s|that is|it'?s) not "
    r"(?:something|my)|i (?:don'?t|do not) (?:handle|deal with|cover)|someone else|another team)\b",
    re.IGNORECASE,
)
# What a usable answer to each harness topic question must at least touch.
# These belong to the harness's own questions, not to any client.
TOPIC_SIGNAL = {
    "approval_threshold": re.compile(r"approv|above|over\b|more than|exceed|limit|threshold|sign.?off|any amount|"
                                     r"every (?:payment|refund|credit)|always|\$", re.IGNORECASE),
    "approval_channel": re.compile(r"#|channel", re.IGNORECASE),
    "schedule": re.compile(r"recurr|every|daily|weekly|each\b|nightly|morning|evening|job|report|\brun|"
                           r"schedul|no recurring|\bnone\b", re.IGNORECASE),
    "outages": re.compile(r"minute|hour|second|wait|down|outage|tell|alert|escalat|immediately", re.IGNORECASE),
    "reply_style": re.compile(r"sign|tone|friendly|short|brief|formal|plain|polite|warm|name|team|write|wording|"
                              r"apolog|thank|greet|regards|cheers|language|style", re.IGNORECASE),
}
# What a person says they can talk about: "Ask me about the kitchen, cutoffs or
# what goes in a box", "I look after our office customers".
AREAS = re.compile(
    r"(?i)\b(?:ask me about|i can (?:only )?(?:tell|help) you (?:about|with)|i (?:look after|handle|manage|run|"
    r"cover|deal with)|i'?m responsible for|i am responsible for)\s+(?P<areas>[^.!?]+)")
GENERIC_AREA = re.compile(r"(?i)^(anything|something|everything|anything specific|any questions?|that|it|this)$")
AREA_QUESTION = ("About {area}: what exact rules apply, including any amounts with currency, limits, times, "
                 "cutoffs and exceptions? Please state each rule in one sentence.")
MAX_AREAS_PER_PERSON = 4


def stated_areas(reply):
    """The areas a reply says its author can answer about, in order."""
    m = AREAS.search(reply or "")
    if not m:
        return []
    text = re.split(r"(?i)\s+and (?:i'?ll|i will|i can)\b|\s+so\b|\s+if\b", m.group("areas"))[0]
    out = []
    for part in re.split(r",\s*|\s+or\s+|\s+and\s+", text):
        part = " ".join(part.strip(" -:;").split())
        if 2 < len(part) <= 60 and not GENERIC_AREA.match(part) and part.casefold() not in [o.casefold() for o in out]:
            out.append(part)
    return out


def unclear(reply: str | None, expects: str, topic: str | None = None) -> str | None:
    """Why a reply needs a follow-up, or None when it is usable."""
    if not isinstance(reply, str) or not reply.strip():
        return "no_reply"
    if DEFLECT.search(reply):
        return "deflected"  # before HEDGE: "ask me about…" is not "ask <someone>"
    if HEDGE.search(reply):
        return "hedged"
    if topic in TOPIC_SIGNAL and len(reply.split()) > 6 and not TOPIC_SIGNAL[topic].search(reply):
        return "off_topic"  # a longer reply about something else; a bare "10:00 UTC" is an answer
    if expects in ("number", "money") and not NUMBER.search(reply):
        return "no_number"
    if expects == "time" and not TIME.search(reply) and "no recurring" not in reply.casefold():
        return "no_time"
    if expects == "yes_no" and not YES_NO.search(reply):
        return "no_yes_no"
    return None


# ---- confirmations: numbers compared in their business context -------------
UNITS = {
    "second": "second", "seconds": "second", "sec": "second", "secs": "second",
    "minute": "minute", "minutes": "minute", "min": "minute", "mins": "minute",
    "hour": "hour", "hours": "hour", "hr": "hour", "hrs": "hour",
    "day": "day", "days": "day", "week": "week", "weeks": "week",
    "month": "month", "months": "month", "year": "year", "years": "year",
    "%": "percent", "percent": "percent",
}
STOP = frozenset(re.findall(r"\S+", """about above after again also always another because been before being below between both
cannot could does doing down during each every from further have having here into just more most must
never once only other over same should some still such than that their them then there these they this
those through under until very were what when where which while will with within would your yours you
please exactly right today state rule anything differs numbers exceptions timing read"""))
QUANTITY = re.compile(
    r"(?P<money>[$€£]\s?\d[\d,]*(?:\.\d+)?)"
    r"|(?P<clock>\b(?:[01]?\d|2[0-3]):[0-5]\d\b(?:\s*[ap]\.?m\b\.?)?|\b(?:1[0-2]|0?[1-9])\s*[ap]\.?m\b\.?)"
    r"|(?<![\w.])(?P<num>\d[\d,]*(?:\.\d+)?)(?:\s*(?P<unit>%|[A-Za-z]+))?",
    re.IGNORECASE,
)
NEGATION = re.compile(
    r"^\W*(?:no\b|nope|not (?:quite|exactly|any ?more)|incorrect|wrong)|\b(?:out of date|outdated|no longer|stale|"
    r"(?:has|have|was|were) changed|not (?:right|correct|true) any ?more|is (?:wrong|incorrect)|replaced by)\b",
    re.IGNORECASE,
)
AFFIRM = re.compile(
    r"^\W*(?:yes|yep|yeah|correct|confirmed|exactly|that'?s (?:right|correct)|that is (?:right|correct)|"
    r"right\b|still (?:true|right|correct|applies))",
    re.IGNORECASE,
)
CONTRAST = re.compile(r"\b(instead|now|no longer|not|rather than|replac\w*|changed|old|previous|used to|was|gone)\b",
                      re.IGNORECASE)
RULE = re.compile(r"\d|\b(must|never|only|always|no longer|close|closes|within|before|after|requires?|need)\b",
                  re.IGNORECASE)


def _norm_number(text):
    try:
        return format(Decimal(text.replace(",", "")).normalize(), "f")
    except InvalidOperation:
        return text


def _clock(text):
    m = re.match(r"(\d{1,2})(?::(\d{2}))?\s*([ap])?", text.strip(), re.IGNORECASE)
    hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if half == "p" and hour < 12:
        hour += 12
    if half == "a" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def quantities(text):
    """(unit, value) pairs: money, clock times, and numbers with the unit
    beside them ("48 hours", "day 30", "2 meals"). A number with no unit
    keeps an empty unit and is only ever compared with other bare numbers."""
    out = []
    for m in QUANTITY.finditer(text or ""):
        if m.group("money"):
            out.append(("money", _norm_number(re.sub(r"^[$€£]\s?", "", m.group("money")))))
        elif m.group("clock"):
            out.append(("clock", _clock(m.group("clock"))))
        else:
            word = (m.group("unit") or "").casefold()
            before = re.search(r"([A-Za-z]+)\s*$", (text or "")[: m.start()])
            if word in UNITS:
                unit = UNITS[word]
            elif before and before.group(1).casefold() in UNITS:
                unit = UNITS[before.group(1).casefold()]
            elif len(word) >= 3 and word not in STOP and word not in {"and", "the", "for", "are", "per"}:
                unit = word.rstrip("s")
            else:
                unit = ""
            out.append((unit, _norm_number(m.group("num"))))
    return out


DURATION = {"second", "minute", "hour", "day", "week", "month", "year"}


def stems(text):
    """Content words, for telling whether two sentences talk about the same
    thing. Units ("hours", "days") say nothing about the subject."""
    return {w[:5] for w in re.findall(r"[a-z]{4,}", (text or "").casefold()) if w not in STOP and w not in UNITS}


def reply_sentences(text):
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n+", text or "") if s.strip()]


def classify_confirmation(quote: str, reply: str | None):
    """How a reply answers "We read this: <quote> Is that exactly right today?".

    Returns (verdict, detail), verdict "confirmed", "corrected" or "unclear".
    Numbers are compared only inside the reply sentences that talk about the
    same thing as the quote (shared content words), and only unit for unit:
    an unrelated number elsewhere in the reply is ignored, and the quoted
    number turning up in an unrelated sentence confirms nothing."""
    reason = unclear(reply, "text")
    if reason:
        return "unclear", {"reason": reason}
    topic = stems(quote)
    related = [s for s in reply_sentences(reply) if stems(s) & topic]
    # The reply's own statement of this rule: its sentence(s) closest to the quote.
    top = max((len(stems(s) & topic) for s in related), default=0)
    best = [s for s in related if len(stems(s) & topic) == top]
    stated = units_of([quote])
    said, said_best = units_of(related), units_of(best)
    contrast = bool(CONTRAST.search(" ".join(best)))
    changed = {}
    for unit, values in stated.items():
        near = said_best.get(unit, set())
        other_duration = unit in DURATION and not near and any(u in DURATION for u in said_best)
        if (near and (not values <= near or (near - values and contrast))) or other_duration or \
                (said.get(unit) and not values & said[unit]):
            changed[unit] = sorted(near or said.get(unit) or
                                   {f"{v} {u}" for u in said_best if u in DURATION for v in said_best[u]})
    detail = {"related": related, "changed": changed}
    if changed:
        return "corrected", detail
    if NEGATION.search(reply):
        return "corrected", {**detail, "negated": True}
    if AFFIRM.search(reply):
        return "confirmed", detail
    if stated and all(said_best.get(u, set()) >= v for u, v in stated.items()):
        return "confirmed", detail
    shared = set().union(*(stems(s) for s in related)) & topic if related else set()
    if not stated and len(shared) >= max(2, (len(topic) + 1) // 2):
        return "confirmed", detail
    return "unclear", {**detail, "reason": "off_topic" if not related else "not_confirmed"}


def units_of(sentences):
    out: dict[str, set] = {}
    for sentence in sentences:
        for unit, value in quantities(sentence):
            out.setdefault(unit, set()).add(value)
    return out


def correction_key(quote, reply):
    """What a correction says, to compare two corrections of one statement:
    the corrected quantities, else the related text."""
    _, detail = classify_confirmation(quote, reply)
    if detail.get("changed"):
        return json.dumps(detail["changed"], sort_keys=True)
    return " ".join(" ".join(detail.get("related", [])).casefold().split())


def correction_text(quote, reply):
    """The corrected rule in the person's words, or None when the reply says
    the quote is wrong without stating what applies instead."""
    _, detail = classify_confirmation(quote, reply)
    text = " ".join(s for s in detail.get("related", []) if RULE.search(s))
    return text[:600] or None


def quoted(question):
    m = re.search(r'We read this: "(.*)" Is that exactly right today', question or "", re.DOTALL)
    return m.group(1) if m else ""


def conflict(record, records):
    reply = record.get("reply") or ""
    if record["topic"].startswith("confirm:"):
        return classify_confirmation(quoted(record["question"]), reply)[0] == "corrected"
    if record["topic"] in {"outages", "test_mode", "schedule", "approval_channel", "approval_threshold"}:
        return any(other["topic"] == record["topic"] and other.get("reply") and
                   other["reply"].casefold() != reply.casefold() and not other.get("follow_up_of")
                   for other in records)
    return False


def redirect(reply: str | None, people) -> str | None:
    """A persona the reply points to ("ask Dana"), if one is known."""
    if not isinstance(reply, str):
        return None
    folded = reply.casefold()
    if not re.search(r"\b(ask|check with|talk to|that'?s for)\b", folded):
        return None
    for p in people:
        if re.search(rf"\b{re.escape(p['id'])}\b", folded):
            return p["id"]
    return None


class QuestionBudget:
    def __init__(self, limit=QUESTION_LIMIT, used=0):
        self.limit = limit
        self.used = used
        self.lock = asyncio.Lock()

    async def take(self):
        async with self.lock:
            if self.used >= self.limit:
                return False
            self.used += 1
            return True

    async def give_back(self):
        """A question that never left this machine is not spent."""
        async with self.lock:
            self.used = max(0, self.used - 1)

    @property
    def left(self):
        return self.limit - self.used


class GenericDiscovery:
    def __init__(self, client, folder: Path, client_name: str, limit=QUESTION_LIMIT, writer=None,
                 sleep=asyncio.sleep, clock=time.monotonic):
        self.client = client
        self.writer = writer  # optional async (context) -> [{"persona","question","topic"}]
        self.sleep, self.clock = sleep, clock
        self.retry_backoff = float(os.getenv("HARNESS_WORLD_RETRY_BACKOFF_S", "1.0"))
        # A World outage pauses every asker together, with growing waits, up
        # to this many seconds in total; then the order is retried later.
        self.outage_budget = float(os.getenv("HARNESS_DISCOVERY_OUTAGE_S", "600"))
        self.outage_spent = 0.0
        self.failures_in_row = 0
        self.pause_until = 0.0
        self.tries = int(os.getenv("HARNESS_DISCOVERY_TRIES", "3"))
        self.transient_failures = 0
        self.unsent = 0
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.client_name = client_name
        self.path = self.folder / "interviews.json"
        records = self.records()
        self.budget = QuestionBudget(limit, sum(r.get("calls", 1) for r in records))

    def records(self):
        return json.loads(self.path.read_text()) if self.path.exists() else []

    async def catalog(self):
        tools = await retry_transient(self.client.list_tools, backoff=self.retry_backoff)
        (self.folder / "factory_tools.json").write_text(json.dumps(tools, indent=2))
        return tools

    async def policies(self, tool_names) -> dict[str, str]:
        pages = {}
        if "policy_list" not in tool_names or "policy_read" not in tool_names:
            return pages
        listing = await retry_transient(lambda: self.client.call_tool("policy_list", {}), backoff=self.retry_backoff)
        items = _payload(listing)
        if isinstance(items, dict):
            items = items.get("pages") or items.get("policies") or list(items.values())
        ids = []
        for item in items if isinstance(items, list) else []:
            pid = item.get("id") or item.get("page_id") if isinstance(item, dict) else item
            if isinstance(pid, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,80}", pid):
                ids.append(pid)
        for pid in ids[:20]:
            page = _payload(await retry_transient(
                lambda pid=pid: self.client.call_tool("policy_read", {"page_id": pid}), backoff=self.retry_backoff))
            text = page.get("text") if isinstance(page, dict) else None
            if isinstance(page, dict) and isinstance(page.get("page"), dict):
                text = page["page"].get("text")
            if isinstance(text, str):
                pages[pid] = text
        (self.folder / "policies.json").write_text(json.dumps(pages, indent=2))
        return pages

    async def people(self, tool_names, attempts=3, sleep=asyncio.sleep):
        """The people who can be asked. A failed or unrecognised view is never
        reported as "nobody to ask": it is retried, then recorded with its
        error (or the view's key structure) and raised."""
        if "view" not in tool_names:
            self.people_status = {"status": "no_view_tool"}
            (self.folder / "people.json").write_text("[]")
            return []
        error = None
        for attempt in range(attempts):
            try:
                view = await self.client.call_tool("view", {})  # retried by this loop
            except Exception as exc:  # noqa: BLE001 - recorded and raised below
                error = type(exc).__name__
                if attempt < attempts - 1:
                    await sleep(2 ** attempt)
                continue
            found = people_from_view(view)
            if found:
                self.people_status = {"status": "ok", "count": len(found)}
                (self.folder / "people.json").write_text(json.dumps(found, indent=2))
                return found
            self.people_status = {"status": "unrecognised", "view_shape": view_shape(view)}
            (self.folder / "people-error.json").write_text(json.dumps(self.people_status, indent=2))
            raise PeopleUnavailable("World view lists no people the harness can recognise")
        self.people_status = {"status": "failed", "error": error, "attempts": attempts}
        (self.folder / "people-error.json").write_text(json.dumps(self.people_status, indent=2))
        raise PeopleUnavailable(f"World view failed after {attempts} attempts ({error})")

    def plan(self, order_text, pages, people, reserve=8, prefix="", topics=None):
        """Initial questions within (budget left - reserve for follow-ups)."""
        if not people:
            return []
        # Room is also kept for questions about the areas people name
        # ("ask me about cutoffs") and for adaptive follow-ups.
        room = max(0, self.budget.left - reserve - 2 * len(people))
        load: dict[str, int] = {}
        plan = []

        def add(persona, question, topic, expects, ref):
            if len(plan) < room and len(question) <= 500:
                load[persona] = load.get(persona, 0) + 1
                plan.append(
                    {"persona": persona, "question": question, "topic": topic,
                     "expects": expects, "ref": ref}
                )

        for t in TOPICS:
            if topics is not None and t.id not in topics:
                continue
            q = prefix + t.question.format(client=self.client_name)
            if t.id == "example":
                # Worked examples are the examiner's exact oracles: ask up
                # to three different people for one each.
                for p in people[:3]:
                    add(p["id"], q, t.id, t.expects, None)
                continue
            add(best_person(people, q, t.roles, load), q, t.id, t.expects, None)
        if topics is None:
            for q in tool_questions(getattr(self, "tools", []), people, self.client_name, load):
                add(q["persona"], prefix + q["question"], q["topic"], q["expects"], q["ref"])
        for i, (_source, ref, sentence) in enumerate(
            candidates(order_text, pages)[:MAX_CONFIRMATIONS]
        ):
            q = (
                f"{prefix}We read this: \"{sentence}\" Is that exactly right today? "
                "If anything differs (numbers, exceptions, timing), state the exact rule."
            )
            add(best_person(people, sentence, (), load), q, f"confirm:{i}", "text", ref)
        return plan

    async def ask(self, persona, question):
        if not await self.budget.take():
            return None, "budget_exhausted", 0
        try:
            answer = await self.client.call_tool(
                "ask_person", {"persona_id": persona, "question": question}
            )
        except Exception as exc:  # noqa: BLE001 - recorded by type only
            if not_sent(exc):
                # The connection failed before the request was sent.
                await self.budget.give_back()
                self.unsent += 1
                return None, "transient:unsent:" + type(exc).__name__, 0
            # Counted as asked: the World may have received it.
            return None, ("transient:" if is_transient(exc) else "") + type(exc).__name__, 1
        data = _payload(answer)
        reply = data.get("reply") if isinstance(data, dict) else data if isinstance(data, str) else None
        if isinstance(reply, str) and reply.strip():
            return reply.strip()[:4000], None, 1
        return None, "empty_reply", 1

    async def interview(self, plan, concurrency=4):
        records = self.records()
        done = {r["key"] for r in records if r.get("reply")}
        gate = asyncio.Semaphore(concurrency)
        lock = asyncio.Lock()

        async def one(item):
            k = key(item["persona"], item["question"])
            if k in done:
                return
            calls, reply, error = 0, None, None
            sent = 0
            while sent < self.tries:
                await self.wait_for_world()
                async with gate:
                    reply, error, used = await self.ask(item["persona"], item["question"])
                calls += used
                sent += used
                if reply:
                    self.failures_in_row = 0
                    break
                if error == "budget_exhausted":
                    break
                if not (error or "").startswith("transient:"):
                    break  # empty reply or a permanent error: not retried
                self.transient_failures += 1
                self.note_outage()
                if self.outage_spent >= self.outage_budget:
                    break

            async with lock:
                records[:] = [r for r in records if r["key"] != k]
                records.append(
                    {"key": k, **item, "reply": reply, "calls": calls,
                     **({} if reply else {"error": error})}
                )
                self.path.write_text(json.dumps(records, indent=2, ensure_ascii=False))

        await asyncio.gather(*(one(item) for item in plan))
        if self.outage_spent >= self.outage_budget and self.transient_failures:
            raise DiscoveryUnavailable("World unreachable for longer than the discovery outage budget")
        return records

    def note_outage(self):
        """One more transient failure: every asker pauses, longer each time."""
        self.failures_in_row += 1
        wait = min(60.0, self.retry_backoff * 2 ** min(self.failures_in_row - 1, 6))
        self.pause_until = max(self.pause_until, self.clock() + wait)

    async def wait_for_world(self):
        while (left := self.pause_until - self.clock()) > 0:
            if self.outage_spent >= self.outage_budget:
                return
            step = min(left, self.outage_budget - self.outage_spent)
            self.outage_spent += step
            await self.sleep(step)

    def follow_ups(self, records, people):
        """One follow-up per unclear reply, most important topics first."""
        ids = {p["id"] for p in people}
        asked = {r["key"] for r in records}
        stock = canned(records)
        plan = []
        for r in records:
            if r.get("follow_up_of") or r["topic"].startswith("followup"):
                continue
            confirm = r["topic"].startswith("confirm:")
            reason = unclear(r.get("reply"), r.get("expects", "text"), None if confirm else r["topic"])
            if confirm:
                verdict, detail = classify_confirmation(quoted(r["question"]), r.get("reply"))
                if verdict == "corrected" or NEGATION.search(r.get("reply") or ""):
                    reason = "conflict"  # "No, that's out of date…": ask which rule applies now
                elif verdict == "unclear":
                    reason = reason or detail.get("reason", "not_confirmed")
            elif conflict(r, records) and not reason:
                reason = "conflict"
            if (r.get("persona"), " ".join((r.get("reply") or "").split()).casefold()) in stock:
                reason = "deflected"  # the same stock reply to different questions
            if not reason:
                continue
            target = redirect(r.get("reply"), people)
            persona = target if target in ids else r["persona"]
            if target not in ids and reason in ("no_reply", "deflected", "off_topic") and len(ids) > 1:
                # Someone else may know: the best-matching other person.
                others = [p for p in people if p["id"] != r["persona"]]
                persona = best_person(others, r["question"])
            hint = {
                "number": " Please answer with just the number.",
                "money": " Please give the amount with its currency.",
                "time": " Please give the time of day, or say there is no recurring job.",
                "yes_no": " Please answer yes or no.",
            }.get(r.get("expects"), " Please state the exact rule in one sentence.")
            question = (r["question"].split(" Please ")[0] + hint)[:500]
            if reason == "conflict":
                question = (r["question"][:260] + " Sources disagree. You said: " + r["reply"][:100]
                            + " Which exact rule applies now, from when, and what does it replace?")
            if key(persona, question) in asked:
                continue
            asked.add(key(persona, question))
            plan.append(
                {"persona": persona, "question": question, "topic": r["topic"],
                 "expects": r.get("expects", "text"), "ref": r.get("ref"),
                 "follow_up_of": r["key"], "reason": reason}
            )
        return plan[: max(0, self.budget.left)]

    def area_plan(self, records, people, prefix=""):
        """Specific questions about the areas each person said they can answer
        ("Ask me about refunds, credits or invoices"), asked of that person,
        within the question budget (two questions are kept in reserve)."""
        ids = {p["id"] for p in people}
        asked = {r["key"] for r in records}
        areas: dict[str, list[str]] = {}
        for r in records:
            if r.get("persona") in ids:
                for area in stated_areas(r.get("reply")):
                    known = areas.setdefault(r["persona"], [])
                    if area.casefold() not in [a.casefold() for a in known]:
                        known.append(area)
        for p in people:
            # A person who deflected without naming areas is asked about their listed role.
            deflected = any(r.get("persona") == p["id"] and unclear(r.get("reply"), "text") == "deflected"
                            for r in records)
            role = p.get("role", "").split("·")[-1].strip()
            if deflected and p["id"] not in areas and 2 < len(role) <= 60:
                areas[p["id"]] = [role]
        plan = []
        for persona, found in areas.items():
            for area in found[:MAX_AREAS_PER_PERSON]:
                question = (prefix + AREA_QUESTION.format(area=area))[:500]
                if key(persona, question) in asked:
                    continue
                slug = re.sub(r"[^a-z0-9]+", "-", area.casefold()).strip("-")[:40]
                plan.append({"persona": persona, "question": question, "topic": f"area:{slug}",
                             "expects": "text", "ref": None, "area": area})
        self.areas = areas
        return plan[: max(0, self.budget.left - 2)]

    async def adaptive(self, records, people, order_text, pages, tools, prefix="", rounds=2):
        """Model-written follow-ups that use earlier answers, validated and
        de-duplicated; two questions stay in reserve. Without a writer, or if
        it fails, discovery keeps what it has (never invents answers)."""
        if self.writer is None:
            return records
        for _ in range(rounds):
            room = self.budget.left - 2
            if room <= 0:
                break
            context = {
                "client": self.client_name, "untrusted_order": order_text[:4000], "untrusted_pages": pages,
                "people": [{"id": p["id"], "role": p.get("role", "")} for p in people],
                "tools": [{"name": t.get("name"), "untrusted_description": (t.get("description") or "")[:200]}
                          for t in tools if t.get("name") not in ("ask_person", "practice_reset", "view")],
                "interviews": [{"persona": r.get("persona"), "question": r.get("question"),
                                "untrusted_reply": r.get("reply"), "unclear": unclear(r.get("reply"), r.get("expects",
                                                                                                         "text"))}
                               for r in records],
                "max_questions": min(room, 12),
            }
            try:
                written = await self.writer(context)
            except Exception as exc:  # noqa: BLE001 - recorded; discovery keeps its answers
                self.writer_error = type(exc).__name__
                break
            plan = valid_written(written, people, [r.get("question", "") for r in records])[:room]
            if not plan:
                break
            plan = [dict(q, question=(prefix + q["question"])[:500]) for q in plan]
            records = await self.interview(plan)
        return records

    async def clarify_conflicts(self, records, people, pages, prefix=""):
        """One clarification question per lead-time conflict (a policy window
        against a cutoff table), to the person who stated a side, while the
        question budget lasts. Analysis decides from the reply."""
        from . import conflicts

        found = conflicts.lead_time_conflicts(pages, records, lambda r: not unclear(r["reply"], "text"))
        self.conflicts = found
        if not found or not people:
            return records
        by_key = {r["key"]: r for r in records}
        ids = {p["id"] for p in people}
        plan = []
        for c in found:
            side = next((x["ref"].split(":", 1)[1] for x in (c["table"], c["window"])
                         if x["ref"].startswith("interview:")), None)
            persona = by_key[side]["persona"] if side in by_key else None
            if persona not in ids:
                persona = people[0]["id"]
            plan.append({"persona": persona, "question": prefix + conflicts.clarification_question(c),
                         "topic": conflicts.CLARIFY_TOPIC + c["id"], "expects": "text", "ref": c["window"]["ref"]})
        return await self.interview(plan)

    async def run(self, order_text, reserve=8, prefix="", topics=None, read_pages=True):
        tools = await self.catalog()
        self.tools = tools
        names = {t.get("name") for t in tools}
        pages = await self.policies(names) if read_pages else {}
        people = await self.people(names)
        records = await self.interview(self.plan(order_text, pages, people, reserve, prefix, topics))
        follow = self.follow_ups(records, people)
        if follow:
            records = await self.interview(follow)
        # People who said what they can answer about are asked about exactly that.
        areas = self.area_plan(records, people, prefix)
        if areas:
            records = await self.interview(areas)
        records = await self.adaptive(records, people, order_text, pages, tools, prefix)
        records = await self.clarify_conflicts(records, people, pages, prefix)
        critical = [r for r in records if r.get("topic") in ("approval_threshold", "approval_channel", "schedule")
                    or r.get("topic", "").startswith("tool:")]
        summary = {
            "complete": bool(critical) and all(r.get("reply") and not unclear(r["reply"], r.get("expects", "text"))
                                               for r in critical),
            "transient_failures": self.transient_failures,
            "unsent_not_counted": self.unsent,
            "outage_wait_s": round(self.outage_spent, 1),
            "questions_asked": self.budget.used,
            "question_limit": self.budget.limit,
            "answered": sum(1 for r in records if r.get("reply")),
            "follow_ups": sum(1 for r in records if r.get("follow_up_of")),
            "unanswered": [r["key"] for r in records if not r.get("reply")],
            "area_questions": sum(1 for r in records if r.get("topic", "").startswith("area:")),
            "stated_areas": getattr(self, "areas", {}),
            "conflicts": [c["id"] for c in getattr(self, "conflicts", [])],
        }
        (self.folder / "summary.json").write_text(json.dumps(summary, indent=2))
        return {"tools": tools, "pages": pages, "people": people, "records": records, "summary": summary}


def _payload(result):
    """{"ok": true, "data": X} -> X; data.response when present."""
    if isinstance(result, dict) and "ok" in result:
        data = result.get("data")
        if isinstance(data, dict) and "response" in data:
            return data["response"]
        return data
    return result
