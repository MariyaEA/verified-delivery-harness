"""Apply the interview-rule check to each Larkspur run's committed records.

Offline and deterministic: reads conversations/larkspur/<run>-discovery.json,
the run's committed analysis (when one exists) and the saved Larkspur tool
catalog, and writes verification/larkspur/interview-rules.json. It reports
which stated rules the run's analysis carried; it changes no run record.
"""

import json
import subprocess
from pathlib import Path

from verified_delivery_harness.generic import analysis as A
from verified_delivery_harness.productkit.spec import Decision, Requirement

ROOT = Path(__file__).resolve().parents[1]
TOOLS = set(json.loads((ROOT / "tests/fixtures/larkspur_catalog.json").read_text()))


def main():
    revision = subprocess.run(["git", "rev-parse", "--short", "HEAD"], check=True, cwd=ROOT, capture_output=True,
                              text=True).stdout.strip()
    out = {"kind": "offline check of committed live records", "harness_revision": revision, "runs": {}}
    for f in sorted((ROOT / "conversations/larkspur").glob("*-discovery.json")):
        run = f.name.removesuffix("-discovery.json")
        data = json.loads(f.read_text())
        records = data["records"] if isinstance(data, dict) else data
        rules = A.interview_rules(records, TOOLS)
        an = ROOT / "verification/larkspur" / run / "analysis.json"
        reqs, decs = [], []
        if an.exists():
            a = json.loads(an.read_text())
            reqs = [Requirement.model_validate(r) for r in a.get("requirements", [])]
            decs = [Decision.model_validate(d) for d in a.get("decisions", [])]
        missing = A.uncarried_rules(rules, reqs, decs)
        out["runs"][run] = {
            "records": len(records), "rules_stated": len(rules), "analysis_committed": an.exists(),
            "carried": len(rules) - len(missing) if an.exists() else None,
            "uncarried": [{"persona": r["persona"], "ref": r["ref"], "quote": r["quote"]} for r in missing]
            if an.exists() else None,
            "rules": [{"persona": r["persona"], "ref": r["ref"], "quote": r["quote"]} for r in rules],
        }
    (ROOT / "verification/larkspur/interview-rules.json").write_text(json.dumps(out, indent=2) + "\n")
    for run, r in out["runs"].items():
        print(run, "stated", r["rules_stated"], "carried", r["carried"],
              "uncarried", None if r["uncarried"] is None else len(r["uncarried"]))


if __name__ == "__main__":
    main()
