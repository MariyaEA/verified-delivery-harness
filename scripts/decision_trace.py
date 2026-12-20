"""Decision trace for the official Larkspur runs, built only from records
committed in this repository.

For every run and every decision in that run's final mold: the value, whether
it is a harness default, and the evidence behind it resolved to its source:
- policy evidence: the policy page text read during discovery (policy_read)
  and every interview question that quoted that page, with the reply and
  whether the reply confirmed, corrected or did not address it;
- interview evidence: the question, the person and their reply;
- defaults: the questions asked on that topic and why no reply settled it.
It also lists statements people made in interviews that name a channel or a
money amount the run's mold does not carry (conflicts between what was said
and what was built). Nothing is invented: a decision with no interview
exchange is reported as policy-derived or default, never given one.

Usage: uv run python scripts/decision_trace.py   (writes
verification/larkspur/decision-trace.json and docs/DECISION_TRACE.md)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verified_delivery_harness.generic.discovery import classify_confirmation, unclear

RUNS = ["larkspur-final-1", "larkspur-final-2b", "larkspur-final-3", "larkspur-final-4"]
CHANNEL = re.compile(r"#([a-z0-9][a-z0-9_-]{1,40})")
MONEY = re.compile(r"[€£$]\s?\d[\d,]*(?:\.\d{2})?")


def load(path, default=None):
    p = ROOT / path
    return json.loads(p.read_text()) if p.exists() else default


def ledger(run):
    p = ROOT / "ledger" / "larkspur" / f"{run}-stages.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []


def final_mold(run):
    return load(f"verification/larkspur/{run}/mold-1.0.0.json")


def exchange(record):
    return {"key": record.get("key"), "person": record.get("persona"), "topic": record.get("topic"),
            "quoted_policy": record.get("ref"), "question": record.get("question"), "reply": record.get("reply")}


def policy_evidence(evidence, pages, records):
    page_id = evidence["ref"].split(":", 1)[1]
    asked = []
    for r in records:
        if r.get("ref") == evidence["ref"] or (evidence["quote"][:60].casefold() in (r.get("question") or "").casefold()):
            verdict, why = classify_confirmation(evidence["quote"], r.get("reply")) if r.get("reply") else ("unanswered", "")
            asked.append(exchange(r) | {"reading": verdict, "why": why or ""})
    return {"source": "policy", "page": page_id, "page_text": pages.get(page_id),
            "quote": evidence["quote"], "obtained_by": "policy_read during discovery",
            "quote_is_verbatim_in_page": evidence["quote"] in (pages.get(page_id) or ""),
            "interview_questions_quoting_it": asked}


def interview_evidence(evidence, records):
    key = evidence["ref"].split(":", 1)[1]
    match = next((r for r in records if r.get("key") == key), None)
    out = {"source": "interview", "ref": evidence["ref"], "quote": evidence["quote"]}
    if match:
        out |= exchange(match) | {"quote_is_verbatim_in_reply": evidence["quote"] in (match.get("reply") or "")}
    else:
        out["missing"] = "no committed interview record has this key"
    return out


def default_reason(decision, records):
    asked = [r for r in records if r.get("topic") == decision["id"]]
    rows = []
    for r in asked:
        reply = r.get("reply")
        why = "no reply" if not reply else (unclear(reply, r.get("expects", "text"), decision["id"]) or "clear")
        rows.append(exchange(r) | {"reading": why})
    if not asked:
        summary = "no question on this topic was answered or asked in this run"
    elif all(row["reading"] != "clear" for row in rows):
        summary = "every reply on this topic was unclear, a deflection or missing"
    else:
        summary = "a reply looked clear but did not pass the evidence checks (see the run's analysis notes)"
    return {"summary": summary, "questions": rows}


def stated_but_not_built(mold, records):
    """Channels and money amounts people stated that the mold does not hold."""
    values = json.dumps(mold, ensure_ascii=False).casefold() if mold else ""
    approval_channels = set()
    for d in (mold or {}).get("decisions", []):
        if d["id"] == "approval_channel" and isinstance(d.get("value"), str):
            approval_channels.add(d["value"].lstrip("#").casefold())
    for r in (mold or {}).get("rules", []):
        ch = (r.get("approval_args") or {}).get("channel")
        if isinstance(ch, str):
            approval_channels.add(ch.lstrip("#").casefold())
    out = []
    for r in records:
        reply = r.get("reply") or ""
        for ch in sorted(set(CHANNEL.findall(reply.casefold()))):
            if f'"{ch}"' not in values and f"#{ch}" not in values:
                out.append({"kind": "channel", "stated": f"#{ch}", **exchange(r)})
            elif "approv" in reply.casefold() and ch not in approval_channels:
                # Named as an approver's channel, but no approval goes there.
                out.append({"kind": "approval channel not used for approvals", "stated": f"#{ch}",
                            "mold_approval_channels": sorted(approval_channels), **exchange(r)})
        for amount in sorted(set(MONEY.findall(reply))):
            digits = re.sub(r"\D", "", amount)
            cents = digits if "." in amount else digits + "00"
            if str(int(cents)) not in values and str(int(cents) - 1) not in values:
                out.append({"kind": "amount", "stated": amount, **exchange(r)})
    return out


def channel_decisions(mold):
    out = {}
    for d in (mold or {}).get("decisions", []):
        if d.get("kind") in ("channel", "channels") or d["id"] in ("approval_channel", "chat_channels"):
            out[d["id"]] = {"value": d.get("value"), "default": d.get("default")}
    per_rule = {r["id"]: r["approval_args"]["channel"] for r in (mold or {}).get("rules", [])
                if (r.get("approval_args") or {}).get("channel")}
    return {"decisions": out, "rule_approval_channels": per_rule}


def run_trace(run):
    rows = ledger(run)
    analysis = load(f"verification/larkspur/{run}/analysis.json", {})
    mold = final_mold(run)
    records = load(f"conversations/larkspur/{run}-discovery.json", [])
    pages = load(f"conversations/larkspur/{run}/policies.json", {})
    released = load(f"verification/larkspur/{run}/release-and-acceptance.json")
    decisions = (mold or analysis).get("decisions", [])
    traced = []
    for d in decisions:
        evidence = []
        for e in d.get("evidence", []):
            if e["source"] == "policy":
                evidence.append(policy_evidence(e, pages, records))
            elif e["source"] == "interview":
                evidence.append(interview_evidence(e, records))
            elif e["source"] == "order":
                evidence.append({"source": "order", "ref": e["ref"], "quote": e["quote"]})
        status = "default" if d.get("default") else (
            "interview" if any(e["source"] == "interview" for e in evidence) else
            "policy" if evidence else "unsupported")
        item = {"id": d["id"], "kind": d.get("kind"), "mold_value": d.get("value"), "status": status,
                "evidence": evidence, "rationale": d.get("rationale", "")}
        if d.get("default"):
            item["default_reason"] = default_reason(d, records)
        traced.append(item)
    return {
        "run": run,
        "order_id": next((r["order_id"] for r in rows if r.get("order_id")), None),
        "run_id": next((r["run_id"] for r in rows if r.get("run_id")), None),
        "harness_revisions": sorted({r["harness"].split("@")[-1] for r in rows if r.get("harness")}),
        "first_ledger_time": rows[0]["started_at"] if rows else None,
        "last_ledger_time": next((r.get("ended_at") or r.get("started_at") for r in reversed(rows)), None),
        "mold_source": f"verification/larkspur/{run}/mold-1.0.0.json" if mold else
                       f"verification/larkspur/{run}/analysis.json (no mold was built)",
        "released": bool(released),
        "questions_answered": sum(1 for r in records if (r.get("reply") or "").strip()),
        "questions_recorded": len(records),
        "decisions": traced,
        "channels_in_mold": channel_decisions(mold or analysis),
        "stated_in_interviews_but_not_in_mold": stated_but_not_built(mold or analysis, records),
    }


def markdown(trace):
    out = ["# Decision trace: official Larkspur runs", "",
           ("Generated by `scripts/decision_trace.py` from records committed in this repository "
            "(`verification/larkspur/`, `conversations/larkspur/`, `ledger/larkspur/`). Each run is separate. "
            "A policy-derived decision is shown with the policy page it came from and the interview questions that "
            "quoted that page; no interview exchange is attributed to it unless one exists. Defaults are marked, "
            "with the questions that failed to settle them."), ""]
    for run in trace["runs"]:
        out += [f"## {run['run']}", "",
                (f"- Order `{run['order_id']}`, run `{run['run_id']}`; harness revisions in its ledger: "
                 f"{', '.join('`' + h + '`' for h in run['harness_revisions'])}; ledger {run['first_ledger_time']} to "
                 f"{run['last_ledger_time']}."),
                (f"- Decisions from `{run['mold_source']}`. Released: {'yes' if run['released'] else 'no'}. "
                 f"Interview questions answered: {run['questions_answered']} of {run['questions_recorded']} recorded."), "",
                "| Decision | Mold value | Status | Evidence |", "| --- | --- | --- | --- |"]
        for d in run["decisions"]:
            parts = []
            for e in d["evidence"]:
                if e["source"] == "policy":
                    asked = e["interview_questions_quoting_it"]
                    q = "; ".join(f"asked {a['person']} (`{a['key']}`): {a['reading']}" for a in asked) or "no interview question quoted it"
                    parts.append(f"policy page `{e['page']}` (read by policy_read): \"{e['quote']}\". {q}")
                elif e["source"] == "interview":
                    parts.append(f"interview `{e.get('key')}`, {e.get('person')}: Q \"{(e.get('question') or '')[:90]}\" "
                                 f"A \"{(e.get('reply') or '')[:160]}\"")
                else:
                    parts.append(f"{e['source']} `{e['ref']}`")
            if d["status"] == "default":
                reason = d["default_reason"]
                asked = "; ".join(f"{q['person']} (`{q['key']}`): {q['reading']}" for q in reason["questions"][:4])
                parts.append(f"harness default: {reason['summary']}" + (f" ({asked})" if asked else ""))
            value = json.dumps(d["mold_value"], ensure_ascii=False)
            out.append(f"| `{d['id']}` | `{value[:60]}` | {d['status']} | {' '.join(parts).replace('|', '/')} |")
        ch = run["channels_in_mold"]
        out += ["", (f"Channels in this mold: {json.dumps(ch['decisions'], ensure_ascii=False)}; "
                     f"per-rule approval channels: {json.dumps(ch['rule_approval_channels']) or '{}'}."), ""]
        gaps = run["stated_in_interviews_but_not_in_mold"]
        if gaps:
            out += ["Stated in interviews but not carried by this mold:", ""]
            for g in gaps:
                out.append(f"- {g['kind']} {g['stated']}: {g['person']} (`{g['key']}`) said \"{g['reply'][:200]}\"")
            out.append("")
    return "\n".join(out) + "\n"


def main():
    trace = {"generated_from": "committed records only", "runs": [run_trace(r) for r in RUNS]}
    (ROOT / "verification" / "larkspur" / "decision-trace.json").write_text(
        json.dumps(trace, indent=2, ensure_ascii=False) + "\n")
    (ROOT / "docs" / "DECISION_TRACE.md").write_text(markdown(trace).rstrip() + "\n")
    for run in trace["runs"]:
        print(run["run"], len(run["decisions"]), "decisions,",
              len(run["stated_in_interviews_but_not_in_mold"]), "stated-but-not-built")


if __name__ == "__main__":
    main()
