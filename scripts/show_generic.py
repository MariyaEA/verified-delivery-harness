"""Read-only operator review of a generic order before acceptance.

Shows the order stage, every discovery question and reply, unanswered
questions, the mold's decisions with their source (defaults marked), the
verification gates and the staged release. Makes no World or model call and
prints no credentials.

Usage: uv run python scripts/show_generic.py [ORDER_ID]
"""

import json
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_halden import connect

from verified_delivery_harness.attempt import directory


def main(order_id=None):
    with closing(connect()) as db:
        rows = db.execute("SELECT order_id, kind, state, stage, product_id, release_json FROM orders "
                          "ORDER BY rowid").fetchall()
    rows = [r for r in rows if order_id in (None, r["order_id"])]
    if not rows:
        raise SystemExit("No matching order")
    for row in rows:
        folder = directory() / "orders" / row["order_id"]
        release = json.loads(row["release_json"]) if row["release_json"] else {}
        print(f"\n== {row['order_id']} ({row['kind']}) state={row['state']} stage={row['stage']}"
              f" product={row['product_id']} release={release.get('version')} {release.get('commit_sha', '')[:12]}")
        interviews = folder / "discovery" / "interviews.json"
        if interviews.exists():
            records = json.loads(interviews.read_text())
            print(f"-- discovery: {len(records)} questions")
            for r in records:
                print(f"  [{r['topic']}] {r['persona']}: {r['question']}\n      -> {r['reply'] or '(no reply)'}")
        for mold_file in sorted(folder.glob("mold-*.json")):
            mold = json.loads(mold_file.read_text())
            print(f"-- mold {mold['version']}: {len(mold['requirements'])} requirements, {len(mold['rules'])} rules")
            for d in mold["decisions"]:
                mark = "DEFAULT" if d["default"] else d["evidence"][0]["source"] if d["evidence"] else "?"
                print(f"  {d['id']} = {d['value']!r} [{mark}] {d['rationale']}")
            for q in mold.get("open_questions", []):
                print(f"  OPEN: {q}")
        for v in sorted(folder.glob("verification-*.json")):
            data = json.loads(v.read_text())
            print(f"-- {v.stem}: failed checks {data['failed_checks'] or 'none'}; mutations {data['mutation_results']}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
