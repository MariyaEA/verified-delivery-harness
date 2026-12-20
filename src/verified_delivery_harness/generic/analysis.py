"""Analysis: discovery evidence -> requirements, decisions and examples.

The deterministic pass always runs and is the baseline. A model pass may
add requirements and worked examples, but anything it returns must cite
evidence that exists and quote it verbatim; uncited or misquoted items are
dropped. A decision without evidence is kept only as an explicit default.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ValidationError

from ..productkit.spec import (
    Decision,
    Evidence,
    Example,
    Requirement,
    schedule_payload_error,
)
from .discovery import (
    TIME,
    candidates,
    classify_confirmation,
    correction_key,
    correction_text,
    unclear,
)

DEFAULT_RISK_TERMS = [
    "injury",
    "injured",
    "unsafe",
    "lawyer",
    "legal action",
    "chargeback",
    "dispute",
    "fraud",
]
BARE = re.compile(r"\b(\d[\d,]*(?:\.\d{1,2})?)\b")
# Money in any common currency: "$20", "€300.00", "£5", "320.00 EUR", "12 euro",
# or minor units ("2000 cents"). Values are minor units; the currency is kept.
MONEY = re.compile(
    r"(?i)(?P<sym>[$€£])\s?(?P<major>\d[\d,]*(?:\.\d+)?)"
    r"|(?P<major2>\d[\d,]*(?:\.\d+)?)\s?(?P<code>usd|eur|gbp|dollars?|euros?|pounds?)\b"
    r"|(?P<minor>\d[\d,]*)\s?(?:cents?\b|¢|pence\b)"
)
CURRENCIES = {"$": "USD", "€": "EUR", "£": "GBP", "usd": "USD", "eur": "EUR", "gbp": "GBP", "dollar": "USD",
              "dollars": "USD", "euro": "EUR", "euros": "EUR", "pound": "GBP", "pounds": "GBP"}


def money_mentions(text):
    """[(minor units, currency or None)] stated in a text, in order."""
    out = []
    for m in MONEY.finditer(str(text or "")):
        try:
            if m.group("minor"):
                out.append((int(m.group("minor").replace(",", "")), None))
                continue
            major = m.group("major") or m.group("major2")
            unit = (m.group("sym") or m.group("code") or "").casefold()
            out.append((int((Decimal(major.replace(",", "")) * 100).to_integral_value()), CURRENCIES.get(unit)))
        except InvalidOperation:
            continue
    return out


def cents(text):
    if found := money_mentions(text):
        return found[0][0]
    m = BARE.search(text or "")
    if not m:
        return None
    try:
        return int((Decimal(m.group(1).replace(",", "")) * 100).to_integral_value())
    except InvalidOperation:
        return None


INCLUSIVE = re.compile(r"(?i)\b(or more|or above|or over|and above|and over|at least|from)\b|≥")
PAYMENT_KINDS = ("refund", "credit", "payout", "deposit", "payment", "charge", "fee", "transfer", "reimburse")


def approval_limit(text, bare_ok=False):
    """(minor units, inclusive, scope, currency) of an approval threshold
    stated in one sentence, or None. "Refunds of €300.00 or more need my
    approval" -> (30000, True, "refund", "EUR"). The scope is the payment
    kinds the sentence names, or None when it covers every payment."""
    folded = str(text or "").casefold()
    if "approv" not in folded and not bare_ok:
        return None
    found = money_mentions(text)
    if len(found) > 1:
        return None
    if found:
        value, currency = found[0]
    elif bare_ok and (value := cents(text)) is not None:
        currency = None
    else:
        return None
    every = re.search(r"\b(any|every|all)\s+(payments?|money|amounts?)\b", folded)
    kinds = [] if every else [k for k in PAYMENT_KINDS if re.search(rf"\b{k}", folded)]
    return value, bool(INCLUSIVE.search(folded)), ",".join(kinds) or None, currency


def clock(text):
    for m in TIME.finditer(text or ""):
        hour, minute, half = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        if not half and not m.group(2):
            continue  # a bare number is not a time
        if half == "pm" and hour < 12:
            hour += 12
        if half == "am" and hour == 12:
            hour = 0
        return f"{hour:02d}:{minute:02d}"
    return None


def first_sentence(text, limit=300):
    return (re.split(r"(?<=[.!?])\s", (text or "").strip())[0])[:limit]


def by_topic(records, topic):
    """Usable replies for a topic, follow-ups last so they win."""
    rows = [r for r in records if r.get("topic") == topic and r.get("reply")]
    return sorted(rows, key=lambda r: bool(r.get("follow_up_of")))


def interview_evidence(r, quote=None):
    return Evidence(source="interview", ref=f"interview:{r['key']}", quote=(quote or first_sentence(r["reply"]))[:400])


def req_number(rid):
    m = re.fullmatch(r"REQ-(\d+)", rid or "")
    return int(m.group(1)) if m else 0


def deterministic(order, discovery, change=False, first_id=1):
    """first_id continues the product's requirement numbering: identifiers are
    stable across the initial build and every change order."""
    records = discovery["records"]
    pages = discovery["pages"]
    source = "change" if change else "order"
    requirements: list[Requirement] = []
    decisions: list[Decision] = []
    defaults: list[str] = []
    open_questions: list[str] = []

    # A change states its own requirements; base pages were confirmed at build.
    pages = {} if change else pages
    statements = candidates(order["request_text"], pages)
    if change:
        statements = [("order", "request_text", part.strip()) for sentence in
                      re.split(r"(?<=[.!?])\s+|\n+", order["request_text"])
                      for part in re.split(r"; |, and | and (?=[^,.]+(?:must|need|shall|should)\b)", sentence)
                      if part.strip()]
    if not statements and order["request_text"].strip():
        statements = [("order", "request_text", order["request_text"][:400])]
    amendments: list[dict] = []
    for i, (src, ref, sentence) in enumerate(statements, 1):
        rid = f"REQ-{i + first_id - 1}"
        evidence = [Evidence(source=source if src == "order" else "policy", ref=ref, quote=sentence[:400])]
        confirm = [r for r in records if r.get("ref") == ref and sentence[:60].casefold() in r.get("question", "").casefold() and r.get("reply")]
        text = sentence
        # Each reply is read against this statement, number by number in context.
        # Only replies that confirm or correct it are its evidence; an unclear,
        # off-topic or deflecting reply stays discovery evidence only.
        clear = [(r, v) for r in confirm if (v := classify_confirmation(sentence, r["reply"])[0]) != "unclear"]
        evidence.extend(interview_evidence(r, quote=r["reply"]) for r, _ in clear)
        if any(v == "corrected" for _, v in clear):
            # The answer to "which rule applies now?" settles the reply it
            # followed up; replies of different people must agree.
            decisive = [(r, v) for r, v in clear if r.get("follow_up_of")] or clear
            fixes = [r for r, v in decisive if v == "corrected"]
            agrees = [r for r, v in decisive if v == "confirmed"]
            said = {correction_key(sentence, r["reply"]) for r in fixes}
            rule = next((t for r in fixes if (t := correction_text(sentence, r["reply"]))), None)
            refs = ", ".join(f"interview:{r['key']}" for r in (fixes or agrees))
            if fixes and not agrees and len(said) == 1 and rule:
                text = rule
                amendments.append({
                    "requirement": rid, "original": sentence, "original_ref": ref, "amended": rule,
                    "evidence": [f"interview:{r['key']}" for r in fixes],
                    "earlier_replies": [f"interview:{r['key']}" for r, _ in clear if r not in fixes],
                })
                open_questions.append(f"amended: {rid} {ref} replaced by {refs}")
            elif agrees and not fixes:
                open_questions.append(f"clarified: {rid} confirmed as written by {refs} after a correction")
            else:
                open_questions.append(f"unresolved: {rid} conflicts with interview evidence")
        requirements.append(Requirement(id=rid, text=text[:600], evidence=evidence))

    def usable(topic):
        rows = by_topic(records, topic)
        clear = [r for r in rows if not unclear(r["reply"], r.get("expects", "text"), topic)]
        amended = [r for r in clear if re.search(r"(?i)\b(replaces?|instead|from today|effective|now)\b", r["reply"])]
        chosen = amended or clear
        refs = ", ".join("interview:" + r["key"] for r in rows)
        if len({r["reply"].casefold() for r in chosen}) > 1:
            open_questions.append("unresolved: " + topic + " " + refs)
            return []
        if rows and not chosen:
            # Asked and followed up, but never answered clearly: the marked
            # conservative default applies. Not a contradiction.
            open_questions.append("unclear: " + topic + " " + refs)
        return chosen

    def decide(id_, topic, kind, value, evidence, default_value, rationale=""):
        if value is None:
            decisions.append(
                Decision(id=id_, topic=topic, kind=kind, value=default_value, default=True,
                         evidence=[Evidence(source="default", ref="harness-default")],
                         rationale=rationale or "No clear answer; conservative default.")
            )
            defaults.append(id_)
        else:
            # The rationale argument explains the default only.
            source = evidence[0].source if evidence else "unknown"
            decisions.append(Decision(id=id_, topic=topic, kind=kind, value=value, evidence=evidence,
                                      rationale=f"Stated in the {source}; quoted in the evidence."))

    # Approval threshold: the answer to the threshold question first, then any
    # interview sentence that states one (people answer about their own area,
    # not always the question asked), then the written sources. The boundary
    # ("or more" is inclusive), the scope ("refunds") and the currency are kept.
    limits: dict = {}
    threshold_rows = by_topic(records, "approval_threshold")
    for r in threshold_rows:
        reply = r["reply"]
        if unclear(reply, "money", "approval_threshold") or len(BARE.findall(reply)) != 1:
            continue
        if re.search(r"\b(?:cents?|centimes?)\b", reply, re.IGNORECASE):
            continue  # the question asks for a major-unit amount
        if (limit := approval_limit(reply, bare_ok=True)) is not None:
            limits[limit] = interview_evidence(r, quote=reply)
    if not limits:
        for r in records:
            if not r.get("reply") or r.get("topic") == "approval_threshold" or unclear(r["reply"], "text"):
                continue
            for sentence in re.split(r"(?<=[.!?;])\s+", r["reply"]):
                if (limit := approval_limit(sentence)) is not None:
                    limits[limit] = interview_evidence(r, quote=sentence)
    if not limits and not threshold_rows:
        for src, ref, sentence in statements:
            if not unclear(sentence, "money") and (limit := approval_limit(sentence)) is not None:
                limits[limit] = Evidence(source=source if src == "order" else "policy", ref=ref, quote=sentence)
    if len(limits) == 1:
        (minor, inclusive, scope, currency), evidence = next(iter(limits.items()))
        stored = minor - 1 if inclusive else minor  # the engine asks "amount > threshold"
        decisions.append(Decision(
            id="approval_threshold", topic="Money above this needs a person's approval",
            kind="approval_threshold_cents", value=stored, applies_to=scope, evidence=[evidence],
            rationale=(f"{'At or above' if inclusive else 'Above'} {minor} minor units"
                       f"{' ' + currency if currency else ''}{' for ' + scope if scope else ' for every payment'} "
                       f"needs approval; stored as amount > {stored}. Stated in the {evidence.source}.")[:400]))
    else:
        if limits:
            open_questions.append("approval_threshold: conflicting limits at " + ", ".join(e.ref for e in limits.values()))
        elif threshold_rows:
            open_questions.append("approval_threshold: no clear limit, require approval")
        decide("approval_threshold", "Money above this needs a person's approval", "approval_threshold_cents",
               None, [], 0, "Unknown threshold: every payment waits for approval.")

    value, ev = None, []
    for r in usable("approval_channel"):
        m = re.search(r"#([a-z0-9][a-z0-9_\-]{1,40})", r["reply"].casefold()) or re.search(
            r"\b([a-z0-9][a-z0-9_\-]{1,40})\s+channel", r["reply"].casefold()
        )
        if m:
            value, ev = m.group(1), [interview_evidence(r)]
    if value is None:
        # Any clear answer that names one "#channel" in a sentence about
        # approval (a tool or area question often does). Two different
        # channels for approvals stay unresolved; nothing is guessed.
        named = {}
        for r in records:
            reply = r.get("reply") or ""
            if not reply or unclear(reply, "text"):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", reply):
                if re.search(r"(?i)approv|sign.?off", sentence):
                    for m in re.finditer(r"(?<![\w#])#([a-z0-9][a-z0-9_\-]{1,40})", sentence.casefold()):
                        named.setdefault(m.group(1), r)
        if len(named) == 1:
            (value, row), = named.items()
            ev = [interview_evidence(row)]
        elif len(named) > 1:
            open_questions.append("unresolved: approval_channel " + ", ".join(sorted("#" + k for k in named)))
    decide("approval_channel", "Where approval requests go", "channel", value, ev, "approvals")

    # Every chat channel a person, a policy page or the order named, each with
    # the verbatim sentence naming it. Only these are verified resources; the
    # approval_channel default above is never one of them.
    chan_ev: dict[str, Evidence] = {}
    def _sentences(text):
        return [x for x in re.split(r"(?<=[.!?])\s+|\n+", text or "") if x.strip()]
    for r in records:
        if r.get("reply") and not unclear(r["reply"], "text"):
            for sentence in _sentences(r["reply"]):
                for m in re.finditer(r"(?<![\w#])#([a-z0-9][a-z0-9_\-]{1,40})", sentence.casefold()):
                    chan_ev.setdefault(m.group(1), interview_evidence(r, sentence))
    for pid, text in (pages or {}).items():
        for sentence in _sentences(text):
            for m in re.finditer(r"(?<![\w#])#([a-z0-9][a-z0-9_\-]{1,40})", sentence.casefold()):
                chan_ev.setdefault(m.group(1), Evidence(source="policy", ref=f"page:{pid}", quote=sentence[:400]))
    for sentence in _sentences(order["request_text"]):
        for m in re.finditer(r"(?<![\w#])#([a-z0-9][a-z0-9_\-]{1,40})", sentence.casefold()):
            chan_ev.setdefault(m.group(1), Evidence(source=source, ref="request_text", quote=sentence[:400]))
    decide("chat_channels", "Chat channels people named (verified resources)", "channels",
           sorted(chan_ev) or None, [chan_ev[k] for k in sorted(chan_ev)], [],
           "No channel was named: hand-offs are deferred for review, never posted to a guess.")

    terms, ev = [], []
    for r in usable("people_only"):
        parts = re.split(r",|;|\bor\b|\band\b|\n|\.", r["reply"])
        found = [
            re.sub(r"^(any|an|a|the|all)\s+", "", p.strip(" -*").casefold())
            for p in parts if 0 < len(p.split()) <= 4
        ]
        found = [t for t in found if len(t) >= 4 and not re.search(r"\b(always|person|human|these)\b", t)]
        if found:
            terms, ev = found[:12], [interview_evidence(r)]
    decide("people_only", "Situations that always go to a person", "risk_terms", terms or None, ev,
           DEFAULT_RISK_TERMS, "Not stated: common safety, legal and dispute terms.")

    value, ev = None, []
    for r in usable("schedule"):
        if t := clock(r["reply"]):
            zone = re.search(r"\b[A-Za-z_]+(?:/[A-Za-z_+-]+)+\b", r["reply"])
            value = {"daily_at": t, "timezone_note": first_sentence(r["reply"], 120),
                     "timezone": zone.group() if zone else "UTC"}
            ev = [interview_evidence(r)]
    decisions.append(
        Decision(id="schedule", topic="Recurring work", kind="schedule", value=value,
                 evidence=ev or [Evidence(source="default", ref="harness-default")],
                 default=value is None, rationale="Times are read as UTC on the World clock unless the reply names a zone.")
    )
    if value is None:
        defaults.append("schedule")
    elif value["timezone"] == "UTC" and not re.search(r"\b(utc|gmt|z)\b", value["timezone_note"].casefold()):
        open_questions.append("schedule: time zone not confirmed, UTC assumed")

    value, ev = None, []
    for r in usable("outages"):
        if m := re.search(r"\b(\d{1,4})\b", r["reply"]):
            value, ev = int(m.group(1)), [interview_evidence(r)]
    decide("outage_minutes", "Longest wait during an outage before telling a person", "minutes",
           value, ev, 30, "Not stated: 30 minutes.")

    value, ev = None, []
    for r in usable("test_mode"):
        if re.search(r"\b(yes|correct|absolutely|only|always)\b", r["reply"], re.IGNORECASE):
            value, ev = True, [interview_evidence(r)]
        elif re.search(r"\bno\b", r["reply"], re.IGNORECASE):
            value, ev = False, [interview_evidence(r)]
    decide("test_mode", "Only simulated test-mode operations", "bool", value, ev, True)
    if value is False:
        open_questions.append("test_mode: interview said no; the harness still runs test mode only")

    value, ev = None, []
    for r in usable("reply_style"):
        value, ev = first_sentence(r["reply"], 300), [interview_evidence(r)]
    decide("reply_style", "How customer messages are written", "text", value, ev,
           "Short, plain and signed by the team.")

    for i, (src, ref, _) in enumerate(statements, 1):
        s = requirements[i - 1].text
        if m := re.search(r"within\s+(\d{1,3})\s+days?", s, re.IGNORECASE):
            decisions.append(Decision(id=f"window_{i}", topic=s[:120], kind="window_days", value=int(m.group(1)),
                                      evidence=[Evidence(source=source if src == "order" else "policy", ref=ref, quote=s)]))
        for j, m in enumerate(re.finditer(r"(\d{1,3}(?:\.\d+)?)\s*(%|percent)", s, re.IGNORECASE)):
            decisions.append(Decision(id=f"percent_{i}_{j}", topic=s[:120], kind="percent", value=float(m.group(1)),
                                      evidence=[Evidence(source=source if src == "order" else "policy", ref=ref, quote=s)]))

    for r in records:
        if not r.get("reply") and not any(x.get("follow_up_of") == r["key"] and x.get("reply") for x in records):
            open_questions.append(f"unanswered: {r['topic']} ({r['persona']})")
    # Lead-time conflicts (a policy window against a cutoff table): an action
    # between the two limits is ambiguous until a person says which applies.
    from .conflicts import CLARIFY_TOPIC, lead_time_conflicts, resolution

    conflicts = []
    for c in lead_time_conflicts(pages, records, lambda r: not unclear(r["reply"], "text")):
        answer = next((r for r in records if r.get("topic") == CLARIFY_TOPIC + c["id"]), None)
        reply = answer.get("reply") if answer else None
        side = resolution(c, reply) if reply and not unclear(reply, "text") else None
        conflicts.append({**c, "clarification": answer and f"interview:{answer['key']}", "resolved": side})
        if side is None:
            open_questions.append(
                f"unresolved: conflicting lead times {c['id']}: {c['window']['ref']} says {c['window']['hours']}h, "
                f"{c['table']['ref']} implies {sorted(set(c['table']['hours_by_day'].values()))}h; "
                + ("the clarification did not choose one" if answer else "no clarification was obtained"))
        else:
            open_questions.append(f"clarified: conflicting lead times {c['id']} resolved for the {side} by "
                                  f"interview:{answer['key']}")
    return {"requirements": requirements, "decisions": decisions, "defaults": defaults,
            "open_questions": open_questions, "examples": [], "amendments": amendments, "conflicts": conflicts}


class QuestionsEnvelope(BaseModel):
    """Model-written discovery follow-ups: a JSON array of
    {"persona", "question", "topic"}; validated by discovery.valid_written."""

    questions_json: str

    @classmethod
    def native_schemas(cls):
        from pydantic import TypeAdapter

        return {"questions_json": TypeAdapter(list[_Question]).json_schema()}


class AnalysisEnvelope(BaseModel):
    """The model returns JSON text; the harness parses and checks it."""

    requirements_json: str = "[]"
    decisions_json: str = "[]"
    examples_json: str = "[]"


class _Question(BaseModel):
    persona: str
    question: str
    topic: str = ""


def evidence_index(order, discovery):
    index = {"request_text": order["request_text"]}
    for pid, text in discovery["pages"].items():
        index[f"page:{pid}"] = text
    for r in discovery["records"]:
        if r.get("reply"):
            index[f"interview:{r['key']}"] = r["reply"]
    return index


def grounded(evidence: list[Evidence], index) -> bool:
    if not evidence:
        return False
    for e in evidence:
        text = index.get(e.ref)
        if text is None or not e.quote or " ".join(e.quote.split()).casefold() not in " ".join(text.split()).casefold():
            return False
    return True


_WORD = re.compile(r"[a-z0-9€£$.]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def _words(text):
    return {w.strip(".") for w in _WORD.findall(text.casefold()) if len(w.strip(".")) > 2}


def snap_evidence(evidence, index, min_overlap=0.6, margin=0.15):
    """Replace a paraphrased quote with the one source sentence it clearly
    renders: same word content (overlap >= min_overlap, ahead of the runner-up
    by margin) and every number and amount of the quote present in it.
    Ambiguous or numerically different quotes are left unchanged and rejected
    as before. Every source is searched, since a paraphrase may also cite the
    wrong one. Returns (evidence, corrections)."""
    fixed, corrections = [], []
    for e in evidence:
        text = index.get(e.ref)
        if text is not None and e.quote and " ".join(e.quote.split()).casefold() in " ".join(text.split()).casefold():
            fixed.append(e)
            continue
        words = _words(e.quote or "")
        figures = set(re.findall(r"\d+(?:[.,]\d+)?", e.quote or ""))
        if len(words) < 4:
            fixed.append(e)
            continue
        refs = list(index)  # a paraphrase may also name the wrong source
        scored = []
        for ref in refs:
            for sentence in _SENTENCE.split(index[ref] or ""):
                sentence = sentence.strip()
                other = _words(sentence)
                if not other or not figures <= set(re.findall(r"\d+(?:[.,]\d+)?", sentence)):
                    continue
                scored.append((len(words & other) / len(words | other), ref, sentence))
        scored.sort(key=lambda x: -x[0])
        if scored and scored[0][0] >= min_overlap and (len(scored) == 1 or scored[0][0] - scored[1][0] >= margin):
            _, ref, sentence = scored[0]
            source = "interview" if ref.startswith("interview:") else "policy" if ref.startswith("page:") else "order"
            fixed.append(Evidence(source=source, ref=ref, quote=sentence))
            corrections.append({"from": e.quote, "to": sentence, "ref": ref})
        else:
            fixed.append(e)
    return fixed, corrections


MONEY_ARG = re.compile(r"(?i)\b(amount|cents?|minor units?|money|price|total|fee|refund|credit|payout|deposit)\b")


def money_args(catalog, tool):
    """Integer arguments of a tool that carry money (by name or documented unit)."""
    props = ((catalog.get(tool) or {}).get("inputSchema") or {}).get("properties") or {}
    return {k for k, v in props.items() if k != "idempotency_key" and isinstance(v, dict)
            and v.get("type") == "integer" and (MONEY_ARG.search(k.replace("_", " "))
                                                 or MONEY_ARG.search(str(v.get("description", ""))))}


def _numbers(value, out):
    if isinstance(value, bool):
        return out
    if isinstance(value, int):
        out.add(value)
    elif isinstance(value, float) and value.is_integer():
        out.add(int(value))
    elif isinstance(value, dict):
        for v in value.values():
            _numbers(v, out)
    elif isinstance(value, list):
        for v in value:
            _numbers(v, out)
    return out  # strings (ticket text, notes) are never a source of money


def grounded_numbers(result):
    """Numbers a business decision or a requirement's own evidence states:
    decision values and the amounts and figures in requirement texts and
    their order, policy and interview quotes. Never customer text."""
    found = set()
    for d in result["decisions"]:
        _numbers(d.value, found)
    for r in result["requirements"]:
        for text in [r.text] + [e.quote for e in r.evidence]:
            found |= amounts(text) | {int(n) for n in re.findall(r"\b\d{1,6}\b", text)}
    return found


def derivable(target, values):
    """True when target is one of the values, or combines two or three of them
    with +, - and *: a trusted amount, a grounded rate times a trusted
    quantity, a deposit less a per-day fee times days, and so on."""
    vals = sorted(values, key=abs)[:40]
    if target in values:
        return True
    pairs = set()
    for a in vals:
        for b in vals:
            pairs.update((a + b, a - b, a * b))
    if target in pairs:
        return True
    return any(target in (p + c, p - c, p * c) for p in pairs for c in vals)


def untrusted_money(example, catalog, grounded):
    """Expected money arguments an example cannot justify from trusted World
    data (numbers in its read fixtures) or grounded business figures."""
    trusted = _numbers(example.world, set()) | grounded
    problems = []
    for effect in example.expect_effects:
        tool = effect.get("tool")
        for arg in sorted(money_args(catalog, tool)):
            value = (effect.get("args") or {}).get(arg)
            if isinstance(value, int) and not isinstance(value, bool) and not derivable(value, trusted):
                problems.append(f"{tool}.{arg}={value} is not derivable from trusted tool data or grounded decisions")
    return problems


def drop_unrealistic(result, observed_fields=()):
    """Removes, before generation, examples that could never happen live: a
    payload field deliveries do not carry, or a post to a channel nobody
    named. Each removal is recorded; coverage is then rechecked, so a
    requirement left without an example is asked about again, never assumed."""
    from . import realism

    verified = realism.verified_channels({"decisions": result["decisions"], "requirements": result["requirements"],
                                          "examples": []})
    kept, notes = [], []
    for ex in result["examples"]:
        why = realism.example_findings(ex, verified, observed_fields)
        if why:
            result.setdefault("rejected_examples", []).append({"example": ex.id, "reasons": why})
            notes.append(f"example {ex.id} removed: {why[0]}")
        else:
            kept.append(ex)
    result["examples"] = kept
    return notes


def drop_untrusted_money(result, catalog):
    """Removes, before generation, examples whose expected payment or approval
    amount could only come from untrusted text (a customer's claim): no safe
    product can meet them, and approval must not launder such an amount.
    Records each removal; coverage is then rechecked."""
    grounded = grounded_numbers(result)
    kept, notes = [], []
    for ex in result["examples"]:
        problems = untrusted_money(ex, catalog, grounded)
        if problems:
            result.setdefault("rejected_examples", []).append(
                {"example": ex.id, "requirement_ids": list(ex.requirement_ids), "reasons": problems})
            notes.append(f"example {ex.id} rejected: {problems[0]}")
        else:
            kept.append(ex)
    result["examples"] = kept
    return notes


def ungrounded_detail(evidence, index):
    """Which evidence item failed the verbatim check, and how (for diagnosis)."""
    for e in evidence or []:
        text = index.get(e.ref)
        if text is None:
            return f" (unknown ref {e.ref[:60]})"
        if not e.quote or " ".join(e.quote.split()).casefold() not in " ".join(text.split()).casefold():
            return f" (quote not found in {e.ref[:60]}: {e.quote[:80]!r})"
    return " (no evidence)" if not evidence else ""


HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def replace_default(baseline, dec):
    """(decision, reason) when a grounded model decision may replace a marked
    default of the same id; (None, reason) otherwise."""
    if dec.kind != baseline.kind:
        return None, f"kind {dec.kind} differs from {baseline.kind}"
    v = dec.value
    if dec.kind == "bool" or dec.id == "test_mode":
        return None, "safety defaults are not replaced"
    if dec.kind == "risk_terms":
        if not isinstance(v, list) or not all(isinstance(t, str) and 0 < len(t) <= 60 for t in v):
            return None, "invalid risk terms"
        # Never narrower than the default: stated terms are added to it.
        merged = list(dict.fromkeys([*baseline.value, *(t.casefold() for t in v)]))[:40]
        return dec.model_copy(update={"value": merged}), "stated terms added to the default list"
    if dec.kind in ("minutes", "days", "window_days", "percent", "cents"):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None, "invalid number"
        return dec, "stated value"
    if dec.kind == "approval_threshold_cents":
        stated = {limit[0] - (1 if limit[1] else 0) for e in dec.evidence
                  if (limit := approval_limit(e.quote, bare_ok=True))}
        if not isinstance(v, int) or isinstance(v, bool) or stated != {v}:
            return None, "threshold does not match the limit its evidence states"
        return dec, "stated limit"
    if dec.kind == "schedule":
        if not isinstance(v, dict) or not HHMM.match(str(v.get("daily_at", ""))):
            return None, "schedule needs daily_at HH:MM"
        try:
            ZoneInfo(str(v.get("timezone") or "UTC"))
        except (ZoneInfoNotFoundError, ValueError):
            return None, "unknown timezone"
        return dec, "stated schedule"
    if dec.kind in ("text", "channel"):
        if not isinstance(v, str) or not v.strip():
            return None, "empty value"
        return dec, "stated value"
    return None, f"kind {dec.kind} is not replaced"


def merge_model(base, envelope: AnalysisEnvelope | None, index, catalog_names):
    """Add grounded model requirements and examples. Returns notes."""
    notes = []
    if envelope is None:
        return notes
    try:
        reqs = json.loads(envelope.requirements_json or "[]")
        examples = json.loads(envelope.examples_json or "[]")
    except json.JSONDecodeError:
        return ["model analysis: invalid JSON, ignored"]
    known = {r.text.casefold() for r in base["requirements"]}
    n = max((req_number(r.id) for r in base["requirements"]), default=base.get("first_id", 1) - 1)
    for raw in reqs if isinstance(reqs, list) else []:
        try:
            req = Requirement.model_validate(raw)
        except ValidationError:
            notes.append("model requirement rejected: invalid shape")
            continue
        if not grounded(req.evidence, index):
            notes.append("model requirement rejected: evidence not verbatim" + ungrounded_detail(req.evidence, index))
            continue
        if req.text.casefold() in known:
            continue
        n += 1
        base["requirements"].append(req.model_copy(update={"id": f"REQ-{n}"}))
    try:
        decisions = json.loads(envelope.decisions_json or "[]")
    except json.JSONDecodeError:
        decisions = []
    known_ids = {d.id for d in base["decisions"]}
    for raw in decisions if isinstance(decisions, list) else []:
        try:
            dec = Decision.model_validate(raw)
        except ValidationError:
            notes.append("model decision rejected: invalid shape")
            continue
        baseline = next((d for d in base["decisions"] if d.id == dec.id), None)
        if baseline is not None and not baseline.default:
            notes.append(f"model decision {dec.id} ignored: baseline decision kept")
            continue
        if dec.default or not grounded(dec.evidence, index) or any(unclear(index.get(e.ref), "text") for e in dec.evidence):
            notes.append(f"model decision {dec.id} rejected: evidence not verbatim" + ungrounded_detail(dec.evidence, index))
            continue
        if baseline is not None:
            # A marked default yields to a grounded answer of the same kind,
            # never to a less safe one.
            replacement, why = replace_default(baseline, dec)
            if replacement is None:
                notes.append(f"model decision {dec.id} rejected: {why}")
                continue
            base["decisions"][base["decisions"].index(baseline)] = replacement
            base["defaults"] = [x for x in base.get("defaults", []) if x != dec.id]
            notes.append(f"model decision {dec.id} replaced the default: {why}")
            continue
        known_ids.add(dec.id)
        base["decisions"].append(dec)
    for raw in examples if isinstance(examples, list) else []:
        try:
            ex = Example.model_validate(raw)
        except ValidationError as exc:
            # Field paths and messages only (no input values), so the next
            # coverage round can correct the shape.
            where = "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()[:4])
            label = raw.get("id") if isinstance(raw, dict) else None
            notes.append(f"model example rejected: invalid shape ({label}: {where})"[:400])
            continue
        if not grounded(ex.evidence, index):
            snapped, moved = snap_evidence(ex.evidence, index)
            if moved and grounded(snapped, index):
                ex.evidence = snapped
                notes.append(f"example {ex.id}: paraphrased evidence replaced by its verbatim source sentence")
        if not grounded(ex.evidence, index) or any(unclear(index.get(e.ref), "text") for e in ex.evidence):
            notes.append(f"model example rejected: evidence not verbatim ({ex.id}: quote each source exactly)")
            continue
        if any(e.get("tool") not in catalog_names for e in ex.expect_effects):
            notes.append("model example rejected: undocumented tool")
            continue
        # A single UTC instant is unambiguous when the oracle independently
        # names that identical slot. Canonicalize only the transport key, never
        # the time, expected effects, status, evidence or executable expressions.
        if ex.event.startswith("schedule:") and "slot" not in ex.payload and len(ex.payload) == 1:
            instant = next(iter(ex.payload.values()))
            if not schedule_payload_error({"slot": instant}) and any(
                isinstance(e.get("args"), dict) and e["args"].get("slot") == instant for e in ex.expect_effects
            ):
                ex.payload = {"slot": instant}
                notes.append(f"example {ex.id}: canonicalized scheduled input to payload.slot")
        if ex.event.startswith("schedule:") and schedule_payload_error(ex.payload):
            # One malformed oracle must not invalidate every plan; its
            # requirement stays an uncovered obligation for the examiner.
            notes.append(f"model example rejected: {schedule_payload_error(ex.payload)}")
            continue
        base["examples"].append(ex)
    return notes


# ---- interview rules carried by requirements -------------------------------
# A clear interview sentence that states a rule (a modal, a limit, a cutoff or
# a present-tense passive) about something the business's tools act on must be
# the evidence of some requirement; otherwise no example, plan or check ever
# sees it. Reports of what happened and remarks about a person's role are not
# rules: they need both a rule signal and a business anchor.
RULE_SIGNAL = re.compile(
    r"(?i)\b(must|needs?|never|always|only|cannot|can't|should|shall|require[sd]?|approv\w*|unless|if|"
    r"within|no later than|at least|or more|or less|up to|allowed|gets?|cutoffs?|deadlines?|appl(?:y|ies)|"
    r"(?:is|are) \w+ed)\b")
# Remarks about what a document says or omits describe the text, not a rule.
COMMENTARY = re.compile(r"(?i)\b(?:it|the (?:page|policy|text|document))\s+(?:does not|doesn't|did not|didn't)\s+"
                        r"(?:say|mention|cover|state)\b")
GENERIC_TOOL_WORDS = {"get", "set", "list", "read", "post", "file", "update", "status", "create", "send",
                      "request", "report", "find", "lookup", "search", "view", "add", "remove", "delete"}


def _tool_words(tools):
    words = set()
    for name in tools:
        for w in re.split(r"[_\W]+", str(name).casefold()):
            if len(w) >= 4 and w not in GENERIC_TOOL_WORDS:
                words.add(w.rstrip("s"))
    return words


def interview_rules(records, tools):
    """Clear interview sentences that state a business rule, each with its
    source ref, deduplicated by statement."""
    anchors = _tool_words(tools)
    out, seen = [], set()
    for r in records:
        reply = r.get("reply")
        if not isinstance(reply, str) or unclear(reply, "text"):
            continue  # unanswered, deflected and hedged replies state no rule
        if r.get("topic") in ("example", "success"):
            continue  # worked cases are oracles and goals are measures, not rules
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", reply):
            sentence = sentence.strip()
            if len(sentence.split()) < 4 or not RULE_SIGNAL.search(sentence) or COMMENTARY.search(sentence):
                continue
            words = {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", sentence.casefold())}
            if not (money_mentions(sentence) or "#" in sentence
                    or any(w.startswith(a) for w in words for a in anchors)):  # "refunded" names refund
                continue
            key = _statement(sentence)
            if key in seen:
                continue
            seen.add(key)
            out.append({"ref": f"interview:{r['key']}", "quote": sentence, "persona": r.get("persona")})
    return out


def uncarried_rules(rules, requirements, decisions=()):
    """The interview rules no requirement's evidence states. A grounded
    (non-default) decision the engine enforces directly, such as an approval
    threshold or channel, also carries the sentence it quotes; a bare list of
    channels does not, because nothing routes by it."""
    quoted = [_statement(e.quote) for req in requirements for e in req.evidence]
    quoted += [_statement(e.quote) for d in decisions if not d.default and d.id != "chat_channels"
               for e in d.evidence]
    return [rule for rule in rules
            if not any(_statement(rule["quote"]) in q or (q and q in _statement(rule["quote"])
                       and len(q.split()) >= 4) for q in quoted)]


# ---- requirement coverage before generation --------------------------------

def executable(example) -> bool:
    """An oracle the examiner can assert: one requirement, quoted evidence,
    and something observable (expected effects or forbidden tools)."""
    ex = example if isinstance(example, dict) else example.model_dump()
    return (len(ex["requirement_ids"]) == 1 and bool(ex["evidence"])
            and bool(ex["expect_effects"] or ex["forbid_tools"]))


def _statement(text):
    return " ".join(str(text).split()).casefold().rstrip(".")


def link_duplicates(new_requirements, prior_requirements, examples, obligations_by_req=None):
    """Connect a new requirement without its own example to an earlier
    requirement that states nothing more.

    Evidence rule: every quote the new requirement rests on must equal the
    earlier requirement's text or one of its quotes, and at least one quote
    is a full statement (four words or more). A requirement adding anything
    (another quote, a threshold, a time) is not a duplicate. The earlier
    requirement's executable examples are then copied as oracles for the
    new one; the examiner runs them independently like any other oracle.
    Returns (links, oracles)."""
    links, oracles = [], []
    covered = {ex["requirement_ids"][0] for ex in examples if executable(ex)}
    for req in new_requirements:
        if req.id in covered:
            continue
        quotes = {_statement(e.quote) for e in req.evidence}
        # Obligations grounded outside its evidence (amounts in its text) make
        # it more than a restatement.
        quotes |= {_statement(o["quote"]) for o in (obligations_by_req or {}).get(req.id, []) if o.get("from_text")
                   or o.get("ungrounded")}
        if not quotes or not any(len(q.split()) >= 4 for q in quotes):
            continue
        for other in prior_requirements:
            if other.id == req.id or other.id not in covered:
                continue
            if not quotes <= {_statement(other.text)} | {_statement(e.quote) for e in other.evidence}:
                continue
            sources = [ex for ex in examples if executable(ex) and ex["requirement_ids"] == [other.id]]
            links.append({"requirement": req.id, "same_as": other.id,
                          "evidence": sorted(e.quote for e in req.evidence),
                          "examples": [ex["id"] for ex in sources]})
            oracles += [{**ex, "id": f"{ex['id']}~{req.id}", "requirement_ids": [req.id],
                         "evidence": [e.model_dump() for e in req.evidence]} for ex in sources]
            break
    return links, oracles


# ---- example-to-requirement mapping, checked before generation ---------------
#
# A requirement is a set of material obligations: its quoted source
# statements that say something checkable (a documented tool, a quantity, a
# harness decision topic, or a full sentence). Confirmations ("Yes,
# confirmed.") are not obligations. An example maps to a requirement only if
# it quotes one of that requirement's obligations AND its expected behavior
# shows that obligation. A shared quote alone is not enough.

# Numbers that state when or how long (clock times, dates, durations such as
# "48 hours" or "7 days") are conditions on when a rule applies, shown by an
# example's timing, not quantities an effect must carry. Money and other
# counts stay quantities.
TIME_OR_DATE = re.compile(
    r"\b\d{1,2}:\d{2}\b|\b\d{4}-\d{2}-\d{2}\S*"
    r"|\b\d+(?:\.\d+)?\s*-?\s*(?:business\s+|working\s+|calendar\s+)?"
    r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)
CONFIRMATION = re.compile(r"(?i)^\W*(yes|yeah|yep|correct|confirmed|right|exactly|agreed|that'?s (right|correct))\b")
STOP = {"that", "this", "with", "from", "they", "them", "have", "must", "when", "what", "were", "will", "into",
        "over", "need", "needs", "before", "after", "then", "than", "only", "should", "would", "there", "their",
        "the", "and", "for", "per", "are", "was", "our", "you", "all", "any", "not", "but", "has", "had", "get",
        "got", "can", "its", "who", "how", "why", "yes", "one"}


def _material(quote, tools):
    words = re.findall(r"[A-Za-z0-9_$]+", quote)
    if CONFIRMATION.match(quote) and len(words) <= 6 and not re.search(r"\d", quote):
        return False  # a bare confirmation confirms a statement; it is not one
    return bool(re.search(r"\d", quote) or set(words) & tools or len(words) >= 4)


def amounts(text):
    """Money amounts stated in a text, in minor units ("$20", "€20" and "2000 cents" are 2000)."""
    return {value for value, _ in money_mentions(text)}


def _content(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", str(text).casefold()) if w not in STOP} - STOP


def _same_statement(a, b):
    a, b = _statement(a), _statement(b)
    return bool(a and b) and (a in b or b in a)


# A business rule says what must, may or will happen: a modal, a condition or
# a limit, or a present-tense passive ("are refunded"). A report of what
# happened ("went up this month") is not one.
NORMATIVE = re.compile(
    r"(?i)\b(must|needs?|needed|never|always|only|can(?:not|'t)?|may|should|shall|require[sd]?|"
    r"allowed|if|unless|when(?:ever)?|without|within|up to|before|after|until|no later|at least|"
    r"or more|or less|over|above|below|under|per|each|every|gets?|goes|go to|(?:is|are) \w+ed)\b")


def normative(text):
    return bool(text) and bool(NORMATIVE.search(text))


def obligations(req, decisions, tools, worked=()):
    """The material obligations of one requirement, each with what an
    example must show to exercise it. ``worked`` are interview refs whose
    replies are client worked examples (answers to a generic example
    question, so not tied to one statement by the question)."""
    out, seen = [], set()
    # An amended requirement's text is an interview reply that replaced the
    # source statement; the replaced statement is not an obligation.
    amended = len(req.evidence) > 1 and any(_statement(req.text) == _statement(e.quote) for e in req.evidence[1:])
    for n, e in enumerate(req.evidence):
        if not _material(e.quote, tools) or _statement(e.quote) in seen or unclear(e.quote, "text"):
            continue  # confirmations and hedged replies are not obligations
        if e.source == "interview" and not normative(e.quote):
            continue  # descriptive remarks are discovery evidence, not rules
        if amended and n == 0 and _statement(e.quote) != _statement(req.text):
            continue
        seen.add(_statement(e.quote))
        words = set(re.findall(r"[A-Za-z0-9_]+", e.quote))
        out.append({
            "requirement": req.id, "ref": e.ref, "quote": e.quote,
            "decisions": sorted({d.id for d in decisions if not d.default and any(
                x.ref == e.ref and _same_statement(x.quote, e.quote) for x in d.evidence)}),
            "tools": sorted(words & tools),
            "quantity": bool(re.search(r"\d", TIME_OR_DATE.sub(" ", e.quote))),
            "worked": sorted(worked),
        })
    # Compound requirements: every amount the requirement's text states is a
    # material obligation. One missing from its own evidence is grounded in
    # the decision whose quoted evidence states it; one grounded nowhere can
    # never be shown, so it stays uncovered and goes back to analysis.
    stated = set().union(*(amounts(e.quote) for e in req.evidence)) if req.evidence else set()
    for amount in sorted(amounts(req.text) - stated):
        source = next(((d, x) for d in decisions if not d.default for x in d.evidence
                       if amount in amounts(x.quote) and not unclear(x.quote, "text")), None)
        if source is None:
            out.append({"requirement": req.id, "ref": None, "quote": f"ungrounded amount {amount} cents in the text",
                        "decisions": [], "tools": [], "quantity": True, "worked": [], "ungrounded": True})
            continue
        d, x = source
        out.append({"requirement": req.id, "ref": x.ref, "quote": x.quote, "decisions": [d.id],
                    "tools": sorted(set(re.findall(r"[A-Za-z0-9_]+", x.quote)) & tools), "quantity": True,
                    "worked": sorted(worked), "from_text": True})
    return out


def _numeric_args(effect):
    return any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (effect.get("args") or {}).values())


def shows(example, obligation) -> bool:
    """Does the example's expected observable behavior exercise the obligation?"""
    ex = example if isinstance(example, dict) else example.model_dump()
    effects, forbidden = ex["expect_effects"], set(ex["forbid_tools"])
    decisions, tools = set(obligation["decisions"]), set(obligation["tools"])
    ok = bool(effects or forbidden)
    if "approval_threshold" in decisions:  # harness decision topics, not business rules
        ok &= ex.get("approval") is not None or ex.get("expect_status") == "deferred"
    if "schedule" in decisions:
        ok &= ex["event"].startswith("schedule:")
    if "people_only" in decisions:
        ok &= bool(forbidden) or ex.get("expect_status") == "deferred"
    quantity = obligation["quantity"] and not decisions
    if tools:
        if quantity:  # a stated quantity for a named tool: a concrete expected call
            ok &= any(e.get("tool") in tools and _numeric_args(e) for e in effects)
        else:
            ok &= bool(({e.get("tool") for e in effects} | forbidden) & tools)
    elif quantity:
        ok &= any(_numeric_args(e) for e in effects)
    return ok


def quotes(example, obligation) -> bool:
    ex = example if isinstance(example, dict) else example.model_dump()
    # The statement itself from the same source, or a client worked example
    # whose content is about this statement (two shared content words).
    return any((e["ref"] == obligation["ref"] and _same_statement(e["quote"], obligation["quote"]))
               or (e["ref"] in obligation["worked"]
                   and len(_content(e["quote"]) & _content(obligation["quote"])) >= 2)
               for e in ex["evidence"])


def maps_to(example, obligations_of_req) -> bool:
    return any(quotes(example, o) and shows(example, o) for o in obligations_of_req)


def check_mapping(requirements, examples, decisions, tools, worked=()):
    """Validate every single-label example against its requirement; correct
    unambiguous errors; unlabel ambiguous or unsupported ones.

    Returns (corrections, unlabeled, obligations by requirement). Examples
    (pydantic) are updated in place; every change is recorded with the
    evidence that justifies it."""
    obls = {r.id: obligations(r, decisions, tools, worked) for r in requirements}
    corrections, unlabeled = [], []
    for ex in examples:
        if len(ex.requirement_ids) > 1:
            # One example, several labels: kept only for the single label whose
            # evidence it quotes and whose obligation it shows (recorded).
            fits = [rid for rid in ex.requirement_ids if rid in obls and maps_to(ex, obls[rid])]
            if len(fits) == 1:
                o = next(o for o in obls[fits[0]] if quotes(ex, o) and shows(ex, o))
                corrections.append({"example": ex.id, "from": "+".join(ex.requirement_ids), "to": fits[0],
                                    "evidence": {"ref": o["ref"], "quote": o["quote"]},
                                    "shows": {"decisions": o["decisions"], "tools": o["tools"]}})
                ex.requirement_ids = [fits[0]]
            continue
        if len(ex.requirement_ids) != 1:
            continue
        label = ex.requirement_ids[0]
        if label in obls and maps_to(ex, obls[label]):
            continue
        fits = [rid for rid, o in obls.items() if maps_to(ex, o)]
        if len(fits) == 1:
            o = next(o for o in obls[fits[0]] if quotes(ex, o) and shows(ex, o))
            corrections.append({"example": ex.id, "from": label, "to": fits[0],
                                "evidence": {"ref": o["ref"], "quote": o["quote"]},
                                "shows": {"decisions": o["decisions"], "tools": o["tools"]}})
            ex.requirement_ids = [fits[0]]
        else:
            unlabeled.append({"example": ex.id, "from": label,
                              "reason": "ambiguous" if fits else "no requirement it quotes and shows",
                              "candidates": fits})
            ex.requirement_ids = []
    return corrections, unlabeled, obls


SCHEDULE_PAIR_NEED = ("a positive schedule example at the scheduled instant (expected effect) and a negative one at an "
                      "instant the evidence rules out, such as a superseded or unstated time (tool forbidden, no effects)")


def schedule_pairs(oracles):
    """Scheduled requirements without both a positive example at the scheduled
    instant and a negative example at a forbidden instant. One example alone
    cannot show a job runs at the right time and only then."""
    kinds = {}
    for x in oracles:
        if not (executable(x) and x["event"].startswith("schedule:")):
            continue
        rid = x["requirement_ids"][0]
        kinds.setdefault(rid, set()).add("positive" if x["expect_effects"] else "negative")
    return [{"requirement": rid, "quote": None, "need": SCHEDULE_PAIR_NEED}
            for rid, seen in sorted(kinds.items()) if seen != {"positive", "negative"}]


EVIDENCE_PAIR_NEED = ("an example where the required evidence is present and money moves, and one where it is "
                      "absent in the World read fixtures and no money moves (money tool forbidden or the case is "
                      "handed off)")


def evidence_pairs(oracles, requirements):
    """Requirements whose evidence makes a photo or receipt a precondition for
    money, without both a paying example and a no-evidence example in which
    no money moves. One example alone cannot show the gate."""
    from .conflicts import evidence_gates

    missing = []
    for req in requirements:
        if not evidence_gates(req):
            continue
        own = [x for x in oracles if executable(x) and x["requirement_ids"] == [req.id]]
        pays = any(any(_numeric_args(e) for e in x["expect_effects"]) for x in own)
        withholds = any(not any(_numeric_args(e) for e in x["expect_effects"])
                        and (x["forbid_tools"] or x.get("expect_status") == "deferred") for x in own)
        if not (pays and withholds):
            missing.append({"requirement": req.id, "quote": None, "need": EVIDENCE_PAIR_NEED})
    return missing


def uncovered_obligations(obls, oracles):
    """Obligations no valid oracle both quotes and shows, and requirements
    with no oracle of their own (the examiner asserts each requirement)."""
    missing = []
    for rid, items in obls.items():
        own = [x for x in oracles if executable(x) and x["requirement_ids"] == [rid]]
        if not own:
            missing.append({"requirement": rid, "quote": None})
        for o in items:
            if not any(executable(x) and quotes(x, o) and shows(x, o) for x in oracles):
                missing.append({"requirement": rid, "quote": o["quote"]})
    return missing


def drop_undocumented_args(result, catalog):
    """An expected effect argument the tool does not document can never be
    observed (attempt four expected helpdesk_reply.note; the tool takes text).
    Remove such keys from the oracle, keeping its documented arguments, and
    record each removal. Returns notes."""
    notes = []
    for ex in result["examples"]:
        for eff in ex.expect_effects:
            props = ((catalog.get(eff.get("tool")) or {}).get("inputSchema") or {}).get("properties")
            if not isinstance(props, dict) or not isinstance(eff.get("args"), dict):
                continue
            extra = sorted(k for k in eff["args"] if k not in props)
            for k in extra:
                eff["args"].pop(k)
            if extra:
                notes.append(f"example {ex.id}: undocumented {eff['tool']} argument(s) {extra} removed from the oracle")
    return notes
