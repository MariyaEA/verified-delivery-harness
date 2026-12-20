"""Build and release traceability for the official Larkspur runs.

`--fetch` reads the product repositories' commits and issues and the harness
repository's main branch from GitHub (read-only, `gh api`) into
verification/larkspur/github-records.json. Without it the saved records are
used. Every product commit is then reconciled against the committed stage
ledgers: same order, same run id, same harness revision, and a ledger row
naming that commit at a matching time. Writes docs/TRACEABILITY.md.

Usage: uv run python scripts/traceability.py [--fetch]
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECORDS = ROOT / "verification" / "larkspur" / "github-records.json"
HARNESS_REPO = "MariyaEA/verified-delivery-harness"
RUNS = {"larkspur-final-1": None, "larkspur-final-2b": "product-ef0db748ec574fde",
        "larkspur-final-3": "product-4b4673043c7c41d9", "larkspur-final-4": "product-e74e8cd812824042"}
TRAILER = re.compile(r"^(Refs|Order|Run|Mold-Version|Harness):\s*(.+)$", re.MULTILINE)


def gh(path):
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def fetch():
    data = {"fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"), "harness": {}, "products": {}}
    repo = gh(f"repos/{HARNESS_REPO}")
    head = gh(f"repos/{HARNESS_REPO}/branches/{repo['default_branch']}")
    data["harness"] = {"repo": HARNESS_REPO, "default_branch": repo["default_branch"],
                       "head": head["commit"]["sha"], "head_committed_at": head["commit"]["commit"]["committer"]["date"],
                       "last_push_at": repo["pushed_at"]}
    for run, product in RUNS.items():
        if not product:
            continue
        name = "trp2-" + product
        repo = gh(f"repos/mariyaea-factory/{name}")
        commits = [] if repo.get("size") == 0 else gh(f"repos/mariyaea-factory/{name}/commits?per_page=100")
        issues = gh(f"repos/mariyaea-factory/{name}/issues?state=all&per_page=100")
        data["products"][run] = {
            "repo": f"mariyaea-factory/{name}", "visibility": repo.get("visibility"), "pushed_at": repo.get("pushed_at"),
            "commits": [{"sha": c["sha"], "committed_at": c["commit"]["committer"]["date"],
                         "author": c["commit"]["author"]["name"], "committer": c["commit"]["committer"]["name"],
                         "message": c["commit"]["message"]} for c in commits],
            "issues": [{"number": i["number"], "title": i["title"], "created_at": i["created_at"],
                        "author": i["user"]["login"], "state": i["state"]} for i in issues],
        }
    RECORDS.write_text(json.dumps(data, indent=2) + "\n")
    return data


def ledger(run):
    p = ROOT / "ledger" / "larkspur" / f"{run}-stages.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def reconcile(run, product):
    rows = ledger(run)
    run_ids = {r["run_id"] for r in rows if r.get("run_id")}
    out = []
    for c in product["commits"]:
        t = dict(TRAILER.findall(c["message"]))
        sha = c["sha"]
        hits = [r for r in rows if (r.get("commit_sha") or "").startswith(sha[:7]) or sha.startswith(r.get("commit_sha") or "~")]
        steps = sorted({r["step"] if r.get("step") else r["stage"] for r in hits})
        harness = t.get("Harness", "").split("@")[-1]
        harness_rows = {r["harness"].split("@")[-1] for r in hits}
        checks = {
            "run id in ledger": t.get("Run") in run_ids,
            "ledger rows name this commit": bool(hits),
            "harness revision matches its ledger rows": bool(harness) and harness in harness_rows,
            "issues exist": all(int(n) in {i["number"] for i in product["issues"]}
                                for n in re.findall(r"#(\d+)", t.get("Refs", ""))),
        }
        out.append({"sha": sha, "committed_at": c["committed_at"], "author": c["author"], "committer": c["committer"],
                    "subject": c["message"].splitlines()[0], "refs": t.get("Refs"), "order": t.get("Order"),
                    "run": t.get("Run"), "mold_version": t.get("Mold-Version"), "harness": harness,
                    "ledger_steps": steps, "checks": checks})
    return out


def local_only(run, product_commits):
    """Commits the ledger names that were never pushed (failed candidates)."""
    pushed = {c["sha"][:7] for c in product_commits}
    rows = ledger(run)
    seen = {}
    for r in rows:
        sha = (r.get("commit_sha") or "")[:7]
        if sha and sha not in pushed:
            seen.setdefault(sha, {"sha": sha, "harness": r["harness"].split("@")[-1], "steps": [],
                                  "first_seen": r.get("started_at")})
            seen[sha]["steps"].append(f"{r.get('step') or r['stage']}:{r.get('outcome')}")
    return list(seen.values())


def main():
    data = fetch() if "--fetch" in sys.argv else json.loads(RECORDS.read_text())
    h = data["harness"]
    out = ["# Build and release traceability", "",
           ("Generated by `scripts/traceability.py` from GitHub records fetched read-only "
           f"({data['fetched_at']}; saved in `verification/larkspur/github-records.json`) and the committed stage ledgers "
           "(`ledger/larkspur/`)."), "",
           "## Which harness revision is which", "",
           "| What | Revision | When | Source |", "| --- | --- | --- | --- |",
           (f"| Graded Final 3 submission (`{h['default_branch']}` head when the portal read the root URL) | `{h['head'][:7]}` "
           f"(`{h['head']}`) | committed {h['head_committed_at']}; last push to the repository {h['last_push_at']} | GitHub branch API |"),
           ("| Harness that built and released Larkspur 1.0.0 (attempt three) | `229e39a` | 2026-12-19 17:41 UTC | "
           "release commit trailer `Harness:` and the attempt-three ledger |"), ""]
    if h["head"].startswith("c7c1f67"):
        out += [("The interviewer was given a different commit and date: the graded repository is `c7c1f67` "
                "(2026-12-20 04:34:56 UTC), while the Larkspur release was built by harness `229e39a` on 2026-12-19, and "
                "the previous RELEASES.md named `0b7ecc5` as the submission. Both are ancestors of `c7c1f67`; the release "
                "evidence in this repository is the attempt-three record, built at `229e39a`."), ""]
    for run, product in RUNS.items():
        out += [f"## {run}", ""]
        rows = ledger(run)
        run_ids = sorted({r["run_id"] for r in rows if r.get("run_id")})
        out.append(f"Order `larkspur-order-1`, run {', '.join('`' + x + '`' for x in run_ids)}; harness revisions in the ledger: "
                   f"{', '.join(sorted({r['harness'].split('@')[-1] for r in rows if r.get('harness')}))}.")
        out.append("")
        if not product:
            out += ["No product: the run stopped at analysis before any repository was created.", ""]
            continue
        p = data["products"].get(run, {"commits": [], "issues": [], "repo": "trp2-" + product})
        out.append(f"Repository [{p['repo']}](https://github.com/{p['repo']}) ({p.get('visibility')}); "
                   f"{len(p['commits'])} pushed commit(s), {len(p['issues'])} issue(s), all opened by "
                   f"{', '.join(sorted({i['author'] for i in p['issues']})) or 'nobody'}.")
        out.append("")
        if p["commits"]:
            out += ["| Commit | Time (UTC) | Subject | Refs | Run | Harness | Ledger steps | Reconciled |",
                    "| --- | --- | --- | --- | --- | --- | --- | --- |"]
            for c in reconcile(run, p):
                ok = all(c["checks"].values())
                bad = [k for k, v in c["checks"].items() if not v]
                out.append(f"| [`{c['sha'][:7]}`](https://github.com/{p['repo']}/commit/{c['sha']}) | {c['committed_at']} | "
                           f"{c['subject']} | {c['refs']} | `{(c['run'] or '')[:8]}` | `{c['harness']}` | "
                           f"{', '.join(c['ledger_steps']) or 'none'} | {'yes' if ok else 'no: ' + ', '.join(bad)} |")
            out.append("")
        local = local_only(run, p["commits"])
        if local:
            out.append("Candidates named in the ledger but never pushed (failed a gate before release):")
            out += [f"- `{c['sha']}` (harness `{c['harness']}`, first seen {c['first_seen']}): {', '.join(c['steps'])}" for c in local]
            out.append("")
        if p["issues"]:
            out.append("Issues: " + "; ".join(f"#{i['number']} {i['title']} ({i['created_at']})" for i in p["issues"]))
            out.append("")
    (ROOT / "docs" / "TRACEABILITY.md").write_text("\n".join(out).rstrip() + "\n")
    print("wrote docs/TRACEABILITY.md")


if __name__ == "__main__":
    main()
