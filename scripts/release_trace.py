"""Write docs/RELEASE_TRACE.md: one chain per release, from the statement a
requirement rests on to the deliveries the release served.

Reads committed records only (conversations, verification, ledger, GitHub
records, deliveries and rehearsal evidence). Offline and deterministic.
"""

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REH = ROOT / "evidence/rehearsal-2d001d1-claude-code"


def load(path):
    return json.loads((ROOT / path).read_text())


def jsonl(path):
    return [json.loads(line) for line in (ROOT / path).read_text().splitlines() if line.strip()]


def short(text, n=150):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def source_of(ev, records, pages, order_text=None):
    """Where an evidence quote comes from, as a readable reference."""
    ref = ev["ref"]
    if ref.startswith("page:"):
        page = ref.split(":", 1)[1]
        found = ev["quote"] in pages.get(page, "")
        asked = [r for r in records if r.get("ref") == ref and ev["quote"] in (r.get("question") or "")]
        tail = ""
        if asked:
            tail = "; confirmation questions quoting it in the discovery log: " + "; ".join(
                f"`{r['key']}` to {r['persona']}: " + (f"\"{short(r['reply'], 70)}\"" if r.get("reply") else "no reply")
                for r in asked)
        return f"policy page `{page}` (quote {'found' if found else 'NOT found'} in the committed page){tail}"
    if ref.startswith("interview:"):
        key = ref.split(":", 1)[1]
        rec = next((r for r in records if r["key"] == key), None)
        if rec is None:
            return f"interview `{key}` (record not committed)"
        found = ev["quote"] in (rec.get("reply") or "")
        return (f"interview `{key}`: {rec['persona']} was asked \"{short(rec['question'], 90)}\" "
                f"(quote {'found' if found else 'NOT found'} in the reply)")
    if ref == "request_text":
        return "the order text"
    return f"`{ref}`"


def chain(out, analysis, mold, verification, records, pages, issues=None):
    rules_by_req = {}
    for rule in mold["rules"]:
        for rid in rule["requirement_ids"]:
            rules_by_req.setdefault(rid, []).append(rule["id"])
    issue_of = {}
    for i in issues or []:
        title = i["title"]
        if title.startswith("Rule "):
            issue_of[title.split()[1]] = i["number"]
    out += ["| Requirement | Evidence and its source | Mold rules (issue) | Examples asserted by the examiner |",
            "| --- | --- | --- | --- |"]
    for req in analysis["requirements"]:
        srcs = "<br>".join(f"\"{short(e['quote'], 110)}\" from {source_of(e, records, pages)}" for e in req["evidence"])
        rules = ", ".join(f"`{r}`" + (f" (#{issue_of[r]})" if r in issue_of else "") for r in rules_by_req.get(req["id"], []))
        examples = ", ".join(verification.get("assertions", {}).get(req["id"], [])) or "none"
        out.append(f"| {req['id']}: {short(req['text'], 90)} | {srcs} | {rules or 'none'} | {examples} |")
    out += ["", "| Decision | Value in the mold | Source |", "| --- | --- | --- |"]
    for d in mold["decisions"]:
        if d.get("default"):
            src = "**marked default** (no usable answer)"
        else:
            src = "<br>".join(f"\"{short(e['quote'], 90)}\" from {source_of(e, records, pages)}" for e in d["evidence"])
        out.append(f"| `{d['id']}` | `{short(json.dumps(d['value']), 60)}` | {src} |")


def larkspur(out):
    run = "larkspur-final-3"
    analysis = load(f"verification/larkspur/{run}/analysis.json")
    mold = load(f"verification/larkspur/{run}/mold-1.0.0.json")
    ver = load(f"verification/larkspur/{run}/verification-1.0.0.json")
    records = load(f"conversations/larkspur/{run}-discovery.json")
    pages = load(f"conversations/larkspur/{run}/policies.json")
    gh = load("verification/larkspur/github-records.json")["products"][run]
    ledger = jsonl(f"ledger/larkspur/{run}-stages.jsonl")
    responses = jsonl(f"deliveries/{run}-responses.jsonl")
    out += [f"## Live: {run}, release 1.0.0", "",
            (f"Repository `{gh['repo']}` ({gh['visibility']}). Every commit and issue in the saved GitHub record is "
            f"authored by `{gh['commits'][0]['author']}`, the harness's GitHub App identity; the repository is "
            "created through the same App installation token (`src/verified_delivery_harness/generic/forge.py`). "
            "No receipt of the creation call exists for this run (receipts were added in `b75996e`). GitHub's "
            "own metadata places the creation inside this run's render-and-commit stage, under the harness "
            "organization, with the first issue opened by the App bot "
            "([repository-provenance.json](../verification/larkspur/repository-provenance.json))."), "",
            "### Statement to requirement to rule to check", ""]
    chain(out, analysis, mold, ver, records, pages, gh["issues"])
    out += ["", "### Build, routing and release (ledger rows for the released build)", "",
            "| Stage / step | Route | Harness | Outcome | Commit | Seconds | Reported cost (USD) |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    release_harness = "229e39a"
    for r in ledger:
        if r.get("harness", "").endswith(release_harness):
            route = f"{r['provider']}:{r['model']}" if r.get("model") else (r.get("provider") or "harness")
            cost = "unavailable" if r.get("cost_usd") is None and r.get("model") else (r.get("cost_usd") or "")
            secs = "" if r.get("duration_ms") is None else round(r["duration_ms"] / 1000, 1)
            out.append(f"| {r['stage']} / {r.get('step') or '-'} | {route} | `{release_harness}` | {r.get('outcome')} "
                       f"| {(r.get('commit_sha') or '')[:7]} | {secs} | {cost} |")
    counts = Counter((x["served_by_version"], x["status"]) for x in responses)
    out += ["", (f"Verification record: product tests after one repair, examiner `{ver['examiner']}`, "
            f"mutations `{ver['mutations']}`, `money_repeat_checks: {ver['money_repeat_checks']}` "
            f"(no rule moved money), build commit `{ver['build_commit'][:7]}`, released as `6e4b606`."), "",
            "Deliveries served (live, `deliveries/larkspur-final-3-responses.jsonl`): "
            + ", ".join(f"{n} {status} by {version}" for (version, status), n in sorted(counts.items()))
            + ". No other version served Larkspur traffic, so no live changeover exists.", ""]


def rehearsal(out):
    records = load(REH.relative_to(ROOT) / "fern-1-interviews.json")
    traffic = load(REH.relative_to(ROOT) / "traffic.json")
    out += ["## Rehearsal (mock World, real model): `2d001d1`, releases 1.0.0 and 1.1.0", "",
            ("Claude Code Sonnet built the product; the World, GitHub and payment services were mocked. The ledger "
            "labels rows `@test`; the operator checked that `2d001d1` was clean before the run."), "",
            "### 1.0.0: statement to requirement to rule to check", ""]
    chain(out, load(REH.relative_to(ROOT) / "fern-1-analysis.json"), load(REH.relative_to(ROOT) / "fern-1-mold-1.0.0.json"),
          load(REH.relative_to(ROOT) / "fern-1-verification-1.0.0.json"), records,
          load(REH.relative_to(ROOT) / "fern-1-policies.json"))
    change_records = load(REH.relative_to(ROOT) / "grid-change-interviews.json")
    out += ["", "### Change 1.1.0", ""]
    chain(out, load(REH.relative_to(ROOT) / "grid-change-analysis.json"),
          load(REH.relative_to(ROOT) / "grid-change-mold-1.1.0.json"),
          load(REH.relative_to(ROOT) / "grid-change-verification-1.1.0.json"), change_records,
          load(REH.relative_to(ROOT) / "grid-change-policies.json"))
    out += ["", "### Changeover, version attribution and duplicates (`traffic.json`)", "",
            "Activations (virtual time): " + ", ".join(f"{r['version']} at {r['activated_at_virtual']}" for r in traffic["releases"])
            + f"; active at the end: {traffic['active_at_end']}.", "",
            "| Request | Event | Payload | Status | Summary | Served by | Processing ms |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in traffic["requests"]:
        out.append(f"| `{r['request_id']}` | {r['event'] or '-'} | `{json.dumps(r['payload']) if r['payload'] else '-'}` "
                   f"| {r['status']} | {r['summary']} | {r['served_by_version']} | {r['processing_ms'] if r['processing_ms'] is not None else '-'} |")
    out += ["", "| Effect | Arguments | Rule / subject | Version | Moves money |", "| --- | --- | --- | --- | --- |"]
    for e in traffic["effects"]:
        out.append(f"| `{e['tool']}` | `{json.dumps(e['args'])}` | {e['rule']} / {e['subject']} | {e['version']} | {e['moves_money']} |")
    out.append("")


def main():
    out = ["# Release trace", "",
           ("Generated by `scripts/release_trace.py` from committed records. Each quote is checked against its committed "
           "source (`found` or `NOT found`). **Live** sections come from the official Larkspur run; the rehearsal section "
           "is offline with a mocked World."), ""]
    larkspur(out)
    rehearsal(out)
    (ROOT / "docs/RELEASE_TRACE.md").write_text("\n".join(out).rstrip() + "\n")


if __name__ == "__main__":
    main()
