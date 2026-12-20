"""Recompute RESULTS.md's stage-accounting table from the committed ledgers.

Exits non-zero on any mismatch or missing row. Sums use Decimal before
rounding; a dash means no numeric value was recorded (unavailable, not zero).
"""

import json
import re
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = {"1": "larkspur-final-1", "2b": "larkspur-final-2b", "3": "larkspur-final-3", "4": "larkspur-final-4"}
ROW = re.compile(r"^\| (1|2b|3|4) \| (\w+) \| (\d+) \| ([\d.—]+) \| ([\d.—]+) \|$", re.MULTILINE)


def computed():
    out, total = {}, 0
    for attempt, run in RUNS.items():
        rows = [json.loads(x) for x in (ROOT / f"ledger/larkspur/{run}-stages.jsonl").read_text().splitlines() if x.strip()]
        total += len(rows)
        acc = defaultdict(lambda: {"rows": 0, "ms": None, "usd": None})
        for r in rows:
            a = acc[r["stage"]]
            a["rows"] += 1
            if isinstance(r.get("duration_ms"), (int, float)):
                a["ms"] = (a["ms"] or Decimal(0)) + Decimal(str(r["duration_ms"]))
            if isinstance(r.get("cost_usd"), (int, float)):
                a["usd"] = (a["usd"] or Decimal(0)) + Decimal(str(r["cost_usd"]))
        for stage, a in acc.items():
            out[(attempt, stage)] = a
    return out, total


def main():
    calc, total = computed()
    table = {(m[0], m[1]): m[2:] for m in ROW.findall((ROOT / "RESULTS.md").read_text())}
    problems = []
    for key, a in sorted(calc.items()):
        if key not in table:
            problems.append(f"missing row {key}")
            continue
        rows, sec, usd = table[key]
        want_sec = "—" if a["ms"] is None else f"{a['ms'] / 1000:.3f}"
        if int(rows) != a["rows"] or sec != want_sec:
            problems.append(f"{key}: table {rows}/{sec}, ledger {a['rows']}/{want_sec}")
        if (usd == "—") != (a["usd"] is None) or (a["usd"] is not None and Decimal(usd) != a["usd"]):
            problems.append(f"{key}: table USD {usd}, ledger {a['usd']}")
    problems += [f"extra row {k}" for k in table if k not in calc]
    print(f"{len(table)} table rows against {total} ledger rows: " + ("all match" if not problems else "; ".join(problems)))
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
