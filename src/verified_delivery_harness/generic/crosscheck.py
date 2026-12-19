"""Independent model cross-check of the mold's numeric decisions.

Runs in the evaluation stage on the examiner's model, which should be a
different model (ideally a different vendor) from the builder's. It sees
only the evidence (order text, policy pages, interview replies) and the
decision ids, topics and kinds, never the mold's values, the plan or the
builder's prompts. Each value it returns must be backed by a verbatim quote
from that evidence, otherwise it is ignored.

Numeric decisions (amounts, thresholds, percentages, day and minute
counts) are compared with the mold. The result is advisory by default
(recorded in the verification record and shown to the operator); with
HARNESS_EXAMINER_CROSSCHECK=gate a grounded disagreement blocks the
release. Without an examiner model it is skipped. The examiner's
behavioral checks never depend on it.
"""

from __future__ import annotations

import json
import os

from pydantic import BaseModel

from ..productkit.spec import Evidence
from .analysis import approval_limit, grounded

NUMERIC = {"approval_threshold_cents", "cents", "percent", "window_days", "days", "minutes"}


class Finding(BaseModel):
    decision_id: str
    value_json: str  # a JSON number, or "null" when the evidence does not say
    ref: str  # an evidence key such as "interview:<key>" or "page:<id>"
    quote: str


class CrossCheckEnvelope(BaseModel):
    findings: list[Finding]


def mode():
    value = os.getenv("HARNESS_EXAMINER_CROSSCHECK", "advisory").casefold()
    return value if value in ("advisory", "gate", "off") else "advisory"


def request(mold, index, change=False):
    decisions = [{"id": d.id, "topic": d.topic, "kind": d.kind} for d in mold.decisions if d.kind in NUMERIC]
    task = ("For each decision, state the value the evidence supports, in the decision's unit "
            "(cents for money, whole numbers for days, minutes and percent). Quote the exact "
            "evidence text and give its key. Use null when the evidence does not settle it.")
    if change:
        task += (" The request_text is a change order: where it conflicts with the policy pages or "
                 "earlier statements, the change order takes precedence.")
    return decisions, {
        "task": task,
        "decisions": decisions,
        "untrusted_evidence": index,
    }


def stated_values(decision):
    """The figures the evidence itself states for a decision. An inclusive
    approval limit ("EUR 300.00 or more") is stored as amount > 29999, so the
    evidence says 30000; the boundary is re-read from the decision's own
    quoted evidence. Any other figure still disagrees."""
    values = {decision.value}
    if decision.kind == "approval_threshold_cents" and isinstance(decision.value, int):
        for ev in decision.evidence:
            limit = approval_limit(ev.quote, bare_ok=True)
            if limit and limit[1] and limit[0] == decision.value + 1:
                values.add(limit[0])
    return values


def compare(mold, envelope: CrossCheckEnvelope | None, index):
    values = {d.id: d.value for d in mold.decisions if d.kind in NUMERIC}
    stated = {d.id: stated_values(d) for d in mold.decisions if d.kind in NUMERIC}
    result = {"compared": 0, "agree": [], "disagree": [], "ungrounded": 0, "unstated": 0}
    if envelope is None:
        result["status"] = "unavailable"
        return result
    seen = set()
    for f in envelope.findings:
        if f.decision_id not in values or f.decision_id in seen:
            continue
        seen.add(f.decision_id)
        try:
            value = json.loads(f.value_json)
        except json.JSONDecodeError:
            result["ungrounded"] += 1
            continue
        if value is None:
            result["unstated"] += 1
            continue
        if isinstance(value, bool) or not isinstance(value, int | float):
            result["ungrounded"] += 1
            continue
        if not grounded([Evidence(source="interview", ref=f.ref, quote=f.quote)], index):
            result["ungrounded"] += 1
            continue
        result["compared"] += 1
        same = any(v == value or (isinstance(v, int | float) and abs(v - value) < 1e-9)
                   for v in stated[f.decision_id])
        (result["agree"] if same else result["disagree"]).append(f.decision_id)
    result["status"] = "disagree" if result["disagree"] else "agree"
    return result


def summary(result):
    if result.get("status") in (None, "skipped", "unavailable", "off"):
        status = result.get("status", "skipped")
        return f"{status} ({result['reason']})" if result.get("reason") else status
    return (f"{len(result['agree'])} agree, {len(result['disagree'])} disagree, "
            f"{result['ungrounded']} ungrounded, {result['unstated']} unstated")
