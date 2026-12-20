"""Provenance of the Larkspur product repositories created before receipts existed.

The harness wrote no repository-creation receipt in attempts 2b, 3 and 4
(receipts were added later: generic/builder.py keep_receipt). What remains
authentic is GitHub's own metadata. This script keeps it, labelled as such,
and checks it against the committed ledgers:

* the repository's created_at falls inside the attempt's first
  implementation stage (render_commit) for that product;
* its owner is the harness's organization;
* its first issue was opened by the harness's App bot.

Offline by default: it re-checks verification/larkspur/repository-provenance.json
against the ledgers. With --fetch it refreshes GitHub's metadata (read-only
``gh api`` calls) before checking. Nothing is inferred when GitHub has no
record; the field stays null.
"""
import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "verification/larkspur/repository-provenance.json"
ATTEMPTS = {"larkspur-final-2b": "product-ef0db748ec574fde",
            "larkspur-final-3": "product-4b4673043c7c41d9",
            "larkspur-final-4": "product-e74e8cd812824042"}
OWNER = "mariyaea-factory"
BOT = "mariyaea-delivery-harness[bot]"


def gh(path, jq):
    out = subprocess.run(["gh", "api", path, "--jq", jq], capture_output=True, text=True, timeout=30, check=False)
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def fetch():
    found = {}
    for attempt, product in ATTEMPTS.items():
        repo = f"{OWNER}/trp2-{product}"
        found[attempt] = {
            "repository": repo,
            "github": gh(f"repos/{repo}", "{full_name, id, created_at, visibility, owner: .owner.login, "
                                          "owner_type: .owner.type}"),
            "first_issue": gh(f"repos/{repo}/issues?state=all&per_page=1&direction=asc",
                              ".[0] | {number, created_at, user: .user.login}"),
        }
    return {"source": "GitHub REST API (read-only), retrieved after the runs; not a harness receipt",
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"), "repositories": found}


def ts(text):
    return datetime.fromisoformat(text)


def check(data):
    results = {}
    for attempt, item in data["repositories"].items():
        product = ATTEMPTS[attempt]
        rows = [json.loads(line) for line in (ROOT / f"ledger/larkspur/{attempt}-stages.jsonl").read_text().splitlines()
                if line.strip()]
        stages = [r for r in rows if r.get("stage") == "implementation" and r.get("product_id") == product
                  and r.get("step") == "render_commit"]
        first = min(stages, key=lambda r: r["started_at"]) if stages else None
        gh_meta, issue = item.get("github") or {}, item.get("first_issue") or {}
        created = gh_meta.get("created_at")
        within = None
        if first and created and first.get("ended_at"):
            within = ts(first["started_at"]) <= ts(created) <= ts(first["ended_at"])
        results[attempt] = {
            "repository": item["repository"],
            "created_at": created,
            "ledger_render_commit": first and {"started_at": first["started_at"], "ended_at": first.get("ended_at"),
                                               "harness": first.get("harness"), "run_id": first.get("run_id")},
            "created_during_render_commit": within,
            "owner_is_harness_org": gh_meta.get("owner") == OWNER and gh_meta.get("owner_type") == "Organization",
            "first_issue_by_bot": issue.get("user") == BOT,
            "creator_recorded": False,  # GitHub's repository API does not name the creating actor
        }
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch", action="store_true", help="refresh GitHub metadata (read-only)")
    options = parser.parse_args()
    data = fetch() if options.fetch else json.loads(OUT.read_text())
    data["checks"] = check(data)
    if options.fetch:
        OUT.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    ok = all(c["created_during_render_commit"] and c["owner_is_harness_org"] and c["first_issue_by_bot"]
             for c in data["checks"].values())
    for attempt, c in data["checks"].items():
        print(attempt, c["repository"], c["created_at"], "within render_commit:", c["created_during_render_commit"],
              "| org:", c["owner_is_harness_org"], "| first issue by bot:", c["first_issue_by_bot"])
    if not options.fetch and json.loads(OUT.read_text()).get("checks") != data["checks"]:
        print("saved checks differ from recomputed checks")
        return 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
