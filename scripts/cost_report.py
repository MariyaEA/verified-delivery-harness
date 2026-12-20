"""Routing and cost accounting from committed ledgers.

Reads the official Larkspur stage ledgers, the rehearsal ledgers under
evidence/ and the live delivery records, removes duplicate rows, and writes
ledger/summary.json and docs/COSTS.md:
- per run: model calls, tokens and provider-reported cost, by stage and model;
- per delivery: status, serving version and the runtime model calls it caused;
- per change order: the calls and cost of building and verifying it;
- routing comparison across runs of the same order.
A cost the provider did not report is counted as unavailable, never as zero.

Usage: uv run python scripts/cost_report.py
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NO_REQUEST = ("provider_unavailable", "budget_exceeded")
OFFICIAL = ["larkspur-final-1", "larkspur-final-2b", "larkspur-final-3", "larkspur-final-4"]
FURTHEST = {"larkspur-final-1": "failed at analysis", "larkspur-final-2b": "failed at product tests",
            "larkspur-final-3": "released 1.0.0, served live (46/100)",
            "larkspur-final-4": "failed at product tests after 4 operator recoveries"}
MOCKED_MODELS = ("recorded-fixture", "vendor-a/", "vendor-b/", "vendor-c/")


def rows_of(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def dedup(rows):
    seen, out, dropped = set(), [], 0
    for r in rows:
        key = json.dumps({k: r.get(k) for k in ("run_id", "order_id", "stage", "step", "provider", "model",
                                                 "started_at", "ended_at", "outcome", "commit_sha", "note",
                                                 "duration_ms", "input_tokens", "output_tokens")}, sort_keys=True)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append(r)
    return out, dropped


def is_call(r):
    return r.get("provider") not in (None, "harness") and not str(r.get("outcome") or "").startswith(NO_REQUEST)


def totals(rows):
    calls = [r for r in rows if is_call(r)]
    reported = [r for r in calls if r.get("cost_source") == "provider_reported" and r.get("cost_usd") is not None]
    return {
        "model_calls": len(calls),
        "refused_before_sending": sum(1 for r in rows if r.get("provider") not in (None, "harness")
                                      and str(r.get("outcome") or "").startswith(NO_REQUEST)),
        "input_tokens": sum(r.get("input_tokens") or 0 for r in calls),
        "output_tokens": sum(r.get("output_tokens") or 0 for r in calls),
        "calls_without_token_counts": sum(1 for r in calls if r.get("input_tokens") is None),
        "reported_cost_usd": round(sum(r["cost_usd"] for r in reported), 7),
        "calls_with_reported_cost": len(reported),
        "calls_with_cost_unavailable": len(calls) - len(reported),
        "model_seconds": round(sum(r.get("duration_ms") or 0 for r in calls) / 1000, 5),
    }


def by(rows, *keys):
    groups = defaultdict(list)
    for r in rows:
        groups[" / ".join(str(r.get(k)) for k in keys)].append(r)
    return {k: totals(v) for k, v in sorted(groups.items()) if any(is_call(x) for x in v)}


def deliveries():
    path = ROOT / "deliveries" / "larkspur-final-3-events.jsonl"
    if not path.exists():
        return None
    events = rows_of(path)
    final = {}
    for e in events:
        if e.get("stage") == "decided" or e.get("request_id") not in final:
            final[e["request_id"]] = e
    rows, _ = dedup(rows_of(ROOT / "ledger/larkspur/larkspur-final-3-stages.jsonl"))
    runtime = [r for r in rows if r.get("stage") == "runtime" and is_call(r)]
    return {
        "source": "deliveries/larkspur-final-3-events.jsonl",
        "deliveries": len(final),
        "by_status": dict(Counter(e.get("status") for e in final.values())),
        "by_serving_version": dict(Counter(e.get("served_by_version") for e in final.values())),
        "runtime_model_calls": len(runtime),
        "runtime_note": ("The 1.0.0 mold declared no extraction fields. "
                         "Each delivery incurred zero runtime model charges. Other serving costs and latency are unknown. "
                         "Runtime calls are now attributed to their delivery in the ledger "
                         "(product_id, version, note 'delivery:<id>')."),
    }


def main():
    report = {"runs": {}, "rehearsals": {}, "duplicates_removed": {}}
    for run in OFFICIAL:
        path = ROOT / "ledger" / "larkspur" / f"{run}-stages.jsonl"
        rows, dropped = dedup(rows_of(path))
        report["duplicates_removed"][str(path.relative_to(ROOT))] = dropped
        report["runs"][run] = {
            "outcome": FURTHEST[run],
            "harness_revisions": sorted({r["harness"].split("@")[-1] for r in rows if r.get("harness")}),
            "totals": totals(rows),
            "by_stage_and_model": by(rows, "stage", "provider", "model"),
            "routes_used": sorted({f"{r['stage']}: {r['provider']}:{r['model']}" for r in rows if is_call(r)}),
            "operator_recoveries": sum(1 for r in rows if r.get("stage") == "recovery"),
        }
    changes = {}
    for path in sorted((ROOT / "evidence").glob("*/ledger-stages.jsonl")):
        rows, dropped = dedup(rows_of(path))
        report["duplicates_removed"][str(path.relative_to(ROOT))] = dropped
        models = {r.get("model") for r in rows if is_call(r)}
        report["rehearsals"][path.parent.name] = {
            "model_services": "mocked" if models and all(str(m).startswith(MOCKED_MODELS) for m in models) else "real",
            "totals": totals(rows),
            "by_order": by(rows, "order_id"),
            "by_stage_and_model": by(rows, "stage", "provider", "model"),
        }
        # Count only orders that reached the mock World change-live marker.
        live = {r["order_id"] for r in rows if r.get("stage") == "release"
                and r.get("outcome") == "live" and r.get("order_id")}
        if live:
            changes[path.parent.name] = {
                oid: totals([r for r in rows if r.get("order_id") == oid and r.get("stage") != "runtime"])
                for oid in sorted(live)
            }
    official = [r for run in OFFICIAL for r in dedup(rows_of(ROOT / "ledger/larkspur" / f"{run}-stages.jsonl"))[0]]
    report["official_total"] = totals(official)
    report["deliveries"] = deliveries()
    report["accepted_changes"] = {
        "official": "none: no change order reached a Larkspur release (change 0/2 in the graded result)",
        "rehearsals": changes,
    }
    (ROOT / "ledger" / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    (ROOT / "docs" / "COSTS.md").write_text(markdown(report))
    print(json.dumps(report["official_total"]), "| duplicates removed:", sum(report["duplicates_removed"].values()))


def money(t):
    if t["calls_with_reported_cost"] == 0:
        return "unavailable"
    extra = f" + {t['calls_with_cost_unavailable']} call(s) unavailable" if t["calls_with_cost_unavailable"] else ""
    return f"${t['reported_cost_usd']:.4f}{extra}"


def markdown(r):
    out = ["# Routing and cost", "",
           ("Generated by `scripts/cost_report.py` from the committed ledgers (`ledger/larkspur/`, `evidence/*/ledger-stages.jsonl`) "
           "and live delivery records. Duplicate rows are removed first. A model call is a ledger row whose provider is a model "
           "service and whose request was sent (rows refused by a budget or with no provider configured are counted separately). "
           "Cost is the provider-reported figure; where the provider reports none (Gemini free tier, Claude Code subscription, "
           "NVIDIA free tier) it is **unavailable**, never zero. Machine-readable: [`ledger/summary.json`](../ledger/summary.json)."), "",
           "## Official Larkspur runs (one order, four attempts: comparable routing)", "",
           "| Run | Routes used | Model calls | Tokens in / out | Reported cost | Model time (s) | Outcome |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for run, d in r["runs"].items():
        t = d["totals"]
        out.append(f"| {run} | {'<br>'.join(d['routes_used'])} | {t['model_calls']} (+{t['refused_before_sending']} refused) | "
                   f"{t['input_tokens']:,} / {t['output_tokens']:,} | {money(t)} | {t['model_seconds']} | {d['outcome']} |")
    t = r["official_total"]
    out += ["", (f"All official runs: {t['model_calls']} model calls, {t['input_tokens']:,} input and "
                 f"{t['output_tokens']:,} output tokens, reported cost {money(t)}."), "",
            "### Per stage and model", ""]
    for run, d in r["runs"].items():
        out += [f"**{run}** (harness {', '.join(d['harness_revisions'])}; explicit recovery rows: {d['operator_recoveries']})", "",
                "| Stage / provider / model | Calls | Tokens in / out | Reported cost | Model seconds |", "| --- | --- | --- | --- | --- |"]
        for k, s in d["by_stage_and_model"].items():
            out.append(f"| {k} | {s['model_calls']} | {s['input_tokens']:,} / {s['output_tokens']:,} | {money(s)} | {s['model_seconds']} |")
        out.append("")
    dv = r["deliveries"]
    if dv:
        out += ["## Per delivery (larkspur-final-3, release 1.0.0)", "",
                (f"{dv['deliveries']} deliveries; status {dv['by_status']}; serving version {dv['by_serving_version']}; "
                 f"runtime model calls: {dv['runtime_model_calls']}. {dv['runtime_note']}"), ""]
    out += ["## Change orders", "", f"Official Larkspur changes: {r['accepted_changes']['official']}.", ""]
    out += [("Only rehearsal orders with a release row marked `live` are included below. "
            "Model seconds sum sent requests for that order, excluding runtime. "
            "They exclude non-model work and cannot measure end-to-end change latency."), ""]
    for name, orders in r["accepted_changes"]["rehearsals"].items():
        out.append(f"- Rehearsal `{name}`: " + "; ".join(f"order {k}: {v['model_calls']} calls, {v['model_seconds']} model seconds, {money(v)}" for k, v in orders.items()))
    out += ["", "## Rehearsals", "", "| Rehearsal | Model services | Model calls | Tokens in / out | Reported cost |",
            "| --- | --- | --- | --- | --- |"]
    for name, d in r["rehearsals"].items():
        t = d["totals"]
        out.append(f"| {name} | {d['model_services']} | {t['model_calls']} | {t['input_tokens']:,} / {t['output_tokens']:,} | {money(t)} |")
    out += ["", ("Mocked rehearsals use recorded or stub model answers; their token and cost figures exercise the "
                 "accounting code, they are not measurements of a real provider."), "",
            "## Duplicate rows removed", ""] + [f"- `{k}`: {v}" for k, v in r["duplicates_removed"].items()]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    main()
