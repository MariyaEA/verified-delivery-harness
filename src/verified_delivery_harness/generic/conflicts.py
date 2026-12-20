"""Business-rule conflicts and evidence gates found in discovery text.

Two generic checks, both deterministic and grounded in verbatim sentences:

* Lead-time conflicts. A policy may state a lead time ("up to 48 hours before
  your delivery day") while a person gives a cutoff table ("Tuesday boxes
  close Sunday 18:00", which is 30 hours before Tuesday). When two sources
  about the same subject imply different lead times, an action near the
  boundary is ambiguous. Discovery asks one clarification question; analysis
  treats a conflict without a clear answer as unresolved, which stops the
  build before anything is generated.

* Evidence gates. A rule such as "store credit only with a photo" makes a
  money action depend on evidence. A plan that pays for such a requirement
  must require that evidence in its own condition, read from data, and must
  never default it to present; examples must include a case without the
  evidence in which no money moves.
"""

from __future__ import annotations

import hashlib
import re

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_DAY = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?"
LEAD = re.compile(r"(?i)\b(\d+)\s*(hours?|hrs?|days?)\s+(?:before|ahead of|prior to)\b")
CUTOFF_ROW = re.compile(
    rf"(?i)\b{_DAY}\s+\w+\s+(?:close|closes|cut\s*off|cuts\s*off|lock|locks)\s+(?:on\s+)?{_DAY}\s+(?:at\s+)?"
    r"([01]?\d|2[0-3]):([0-5]\d)\b")
STOP = {"the", "and", "your", "you", "our", "for", "with", "can", "has", "have", "are", "from", "this", "that",
        "each", "every", "before", "after", "hours", "hour", "days", "day", "time", "irish", "up"}
# Further rows of the same table often drop the verb: "Thursday boxes Tuesday 18:00".
ELIDED_ROW = re.compile(rf"(?i)\b{_DAY}\s+\w+\s+(?:on\s+)?{_DAY}\s+(?:at\s+)?([01]?\d|2[0-3]):([0-5]\d)\b")
CLARIFY_TOPIC = "conflict:"


def _words(text):
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", str(text).casefold())} - STOP


def lead_windows(text):
    """Lead times a sentence states, in hours: '48 hours before' -> [48]."""
    out = []
    for n, unit in LEAD.findall(text or ""):
        hours = int(n) * (24 if unit.lower().startswith("day") else 1)
        out.append(hours)
    return out


def cutoff_leads(text):
    """Lead times implied by a cutoff table, in hours before the start of the
    delivery day: 'Tuesday boxes close Sunday 18:00' -> {'tuesday': 30}."""
    out = {}
    rows = CUTOFF_ROW.findall(text or "")
    if rows:  # only a sentence that is a cutoff table contributes verb-less rows
        rows += ELIDED_ROW.findall(text or "")
    for day, cut_day, hh, mm in rows:
        d, c = DAYS.index(day.lower()), DAYS.index(cut_day.lower())
        days_before = (d - c) % 7 or 7
        out[day.lower()] = days_before * 24 - int(hh) - int(mm) / 60
    return out


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def statements(pages, records, usable):
    """(ref, sentence) pairs from policy pages and usable interview replies."""
    out = [(f"page:{name}", s) for name, text in (pages or {}).items() for s in _sentences(text)]
    for r in records or []:
        if r.get("topic", "").startswith(CLARIFY_TOPIC):
            continue  # a clarification answers a conflict; it does not start one
        if isinstance(r.get("reply"), str) and usable(r):
            out += [(f"interview:{r['key']}", s) for s in _sentences(r["reply"])]
    return out


def lead_time_conflicts(pages, records, usable=lambda r: True):
    """Pairs of statements about the same subject whose lead times differ.
    Each conflict has a stable id derived from both quotes."""
    found = statements(pages, records, usable)
    windows = [(ref, s, h) for ref, s in found for h in lead_windows(s)]
    tables = [(ref, s, leads) for ref, s in found if (leads := cutoff_leads(s))]
    conflicts, seen = [], set()
    for wref, wquote, hours in windows:
        for tref, tquote, leads in tables:
            if wref == tref and wquote == tquote:
                continue
            if len(_words(wquote) & _words(tquote)) < 1:
                continue  # different subjects
            differing = {day: lead for day, lead in leads.items() if abs(lead - hours) > 0.01}
            if not differing:
                continue
            cid = hashlib.sha256(f"{wquote}|{tquote}".encode()).hexdigest()[:10]
            if cid in seen:
                continue
            seen.add(cid)
            conflicts.append({
                "id": cid,
                "window": {"ref": wref, "quote": wquote, "hours": hours},
                "table": {"ref": tref, "quote": tquote, "hours_by_day": leads},
                "differs_for": sorted(differing),
            })
    return conflicts


def clarification_question(conflict):
    w, t = conflict["window"], conflict["table"]
    days = ", ".join(f"{d.title()} {t['hours_by_day'][d]:g}h" for d in conflict["differs_for"])
    return (f"Two statements disagree. One says: \"{w['quote']}\" ({w['hours']} hours). Another says: "
            f"\"{t['quote']}\" ({days} before the delivery day). For a change requested between those two times, "
            "which one applies? Please answer in one sentence naming the rule that decides.")


def resolution(conflict, reply):
    """Which side a clear clarification reply chooses: 'window', 'table', or
    None when it names both, neither or something else."""
    text = (reply or "").casefold()
    hours = str(conflict["window"]["hours"])
    says_window = bool(re.search(rf"\b{hours}\s*(?:hours?|h)\b", text))
    says_table = bool(re.search(r"\b(cutoff|cut-off|cut off|table|closes?)\b", text)) or bool(
        re.search(r"\b([01]?\d|2[0-3]):[0-5]\d\b", text))
    if says_window and not says_table:
        return "window"
    if says_table and not says_window:
        return "table"
    return None


# ---- evidence gates --------------------------------------------------------
EVIDENCE_NOUNS = {
    "photo": ("photo", "picture", "image", "attachment"),
    "receipt": ("receipt", "invoice", "proof"),
}
EVIDENCE_GATE = re.compile(
    r"(?i)\b(?:only\s+(?:with|if|when)\s+(?:an?\s+|the\s+)?(?:customer\s+)?(photo|picture|image|receipt|proof)"
    r"|without\s+(?:an?\s+|the\s+)?(photo|picture|image|receipt|proof)[^.;]*?(?:no money|not refund|don't refund|"
    r"do not refund|no refund|no credit|ask for))")


def evidence_gates(requirement):
    """Evidence kinds a requirement's quotes make a precondition for money."""
    kinds = set()
    for e in getattr(requirement, "evidence", None) or requirement.get("evidence", []):
        quote = e.quote if hasattr(e, "quote") else e.get("quote", "")
        for a, b in EVIDENCE_GATE.findall(quote):
            noun = (a or b).lower()
            kinds.add(next((k for k, words in EVIDENCE_NOUNS.items() if noun in words), noun))
    return kinds


def requires_evidence(condition, kind):
    """Does a rule condition require the evidence, read from data, without
    defaulting it to present? Returns (ok, reason)."""
    words = EVIDENCE_NOUNS.get(kind, (kind,))
    text = condition or ""
    if not any(w in text.casefold() for w in words):
        return False, f"its condition never checks for a {kind}"
    for m in re.finditer(r"coalesce\(([^()]*)\)", text):
        inner = m.group(1).casefold()
        if any(w in inner for w in words) and re.search(r",\s*(true|1|'yes'|\"yes\")\s*$", inner):
            return False, f"its condition defaults a missing {kind} to present"
    if re.search(rf"(?i)\bnot\s+[\w.\[\]'\"]*(?:{'|'.join(words)})", text):
        return False, f"its condition pays when the {kind} is absent"
    return True, ""
