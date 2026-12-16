"""Read-only discovery report for the current attempt. No World calls.

Shows every interview question and reply, unanswered questions, the
decision settings derived from them (with source), and what the running
Relay will load. Safe during the frozen order phase, before acceptance.
"""

import json
import sqlite3
from contextlib import closing

from verified_delivery_harness.attempt import database, directory
from verified_delivery_harness.business_rules import MAX_QUESTIONS


def show(path):
    if not path.exists():
        print(f"\n{path.name}: not yet written")
        return []
    records = json.loads(path.read_text())
    print(f"\n{path.name}: {sum(1 for r in records if r.get('reply'))}/{len(records)} answered")
    for r in records:
        tag = f" [{r['setting']}]" if r.get("setting") else ""
        print(f"- {r['persona_id']}{tag}: {r['question']}")
        print(f"    -> {r['reply'] or 'NO ANSWER (' + str(r.get('error')) + ')'}")
    return records


def main():
    folder = directory() / "discovery"
    asked = len(show(folder / "interviews.json")) + len(
        show(folder / "change_interviews.json")
    )
    print(f"\nQuestions asked: {asked} of budget {MAX_QUESTIONS}")
    path = folder / "business_rules.json"
    if path.exists():
        rules = json.loads(path.read_text())
        print("\nDecision settings:")
        for name, src in rules["sources"].items():
            print(f"  {name} = {src['value']!r}  ({src['from']}: {src['reason']})")
        coverage = rules.get("requirements", {})
        if coverage:
            print("\nRequirement coverage (requirement: status -> runtime behaviour):")
            for rid, row in coverage.items():
                print(f"  {rid}: {row['status']} ({row['persona']}) -> {row['implementation']}")
        for check in rules.get("policy_check", []):
            print(f"  policy {check['rule']} from {check['persona']}: {check['status']}")
        unresolved = rules.get("unresolved", [])
        defaults = [n for n, s in rules["sources"].items() if s["from"] == "default"]
        print("\nUNRESOLVED before acceptance:")
        print("  answers that differ from the verified policy page:", unresolved or "none")
        print("  settings still on their default (no clear answer):", defaults or "none")
    review = folder / "change_review.json"
    if review.exists():
        data = json.loads(review.read_text())
        print("\nChange review (after activation; never changes settings):")
        for check in data.get("policy_check", []):
            print(f"  policy {check['rule']} from {check['persona']}: {check['status']}")
        print("  unresolved:", data.get("unresolved") or "none")
    with closing(sqlite3.connect(database().resolve().as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("PRAGMA query_only=ON")
        has = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_rules'"
        ).fetchone()
        row = has and c.execute("SELECT body FROM business_rules WHERE id=1").fetchone()
        live = json.loads(row[0]) if row else None
        print("\nRelay will load:", {k: v for k, v in live.items() if k != "sources"} if live else "defaults (nothing stored)")
        for kind, state, stage, note in c.execute("SELECT kind,state,stage,note FROM orders"):
            print("Order", kind, state, stage, note)
        if c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_changes'"
        ).fetchone():
            for effective, target, state in c.execute(
                "SELECT effective_at,target_version,state FROM pending_changes"
            ):
                print("Change", target, "effective", effective, state)


if __name__ == "__main__":
    main()
