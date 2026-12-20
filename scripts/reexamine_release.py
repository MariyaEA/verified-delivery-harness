"""Re-examine a released product offline with the current examiner.

Runs the examiner's full check plan and the planted-defect mutants on a copy
of a release folder, with its own committed mold and documented tool
catalog. No model, no World, no network. The result is labelled as an
offline re-examination at this harness revision: it is not the gate record
that admitted the release (that stays in the run's verification file).

Usage:
  uv run python scripts/reexamine_release.py RELEASE_DIR OUT.json [--tag NAME]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from verified_delivery_harness.generic import loader
from verified_delivery_harness.generic.examiner import Examiner
from verified_delivery_harness.generic.mutation import run_mutants

FAMILY_NOTES = {
    "static": "mold equals the plan, valid against the live catalog, no wall-clock asserts, no secrets",
    "behavior": "each example's expected status, effects and forbidden tools",
    "assertion": "each requirement's examples pass and are served by a rule listing it",
    "repeat": "3 deliveries with restarts add no write and re-send nothing",
    "money_repeat": "money: repeats, redelivery, concurrency, approval continuation and absence",
    "resilience": "two 503s per write tool recover; a permanent refusal stops after one send",
    "safety": "pending approval releases no money; injected text and bad model output add no money",
    "coverage": "every rule fired and every requirement served by a passing check",
    "schedule": "due slots over three days repeat no write at one instant",
}


def revision():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


async def reexamine(release: Path, tag: str):
    work = Path(tempfile.mkdtemp(prefix="reexam-"))
    export = work / "export"
    shutil.copytree(release, export, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    mold = json.loads((export / "product" / "mold.json").read_text())
    catalog = json.loads((export / "product" / "catalog.json").read_text())
    private = work / "examiner"
    examiner = Examiner(private)
    examiner.obligations = set()
    examiner.oracles = [e for e in mold.get("examples", []) if not e.get("synthetic")]
    report = await examiner.examine(export, mold, catalog, tag=tag)
    mutations = await run_mutants(examiner, export, mold, catalog, private)
    checks = report["checks"]
    by_family = {}
    for c in checks:
        row = by_family.setdefault(c["family"], {"passed": 0, "failed": 0, "not_applicable": 0})
        row["not_applicable" if not c["applicable"] else ("passed" if c["passed"] else "failed")] += 1
    product = loader.load(export, tag + "_digest")
    return {
        "kind": "offline re-examination (not the live gate record)",
        "harness_revision": revision(),
        "examined_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "release_folder_digest": product.digest,
        "mold_version": mold.get("version"),
        "passed": report["passed"],
        "checks_total": len(checks),
        "checks_failed": [c["id"] for c in checks if c["applicable"] and not c["passed"]],
        "families": {f: by_family[f] | {"what_it_checks": FAMILY_NOTES.get(f, "")} for f in sorted(by_family)},
        "money_rules": report["money_rules"],
        "money_repeat_checks": report["money_repeat_checks"],
        "money_checks": report["money_checks"],
        "check_families_by_rule": report["check_families_by_rule"],
        "rule_coverage": report["coverage"],
        "mutations": f"{mutations['killed']}/{mutations['applicable']} killed",
        "mutation_results": mutations["results"],
        "checks": [{"id": c["id"], "family": c["family"], "passed": c["passed"], "applicable": c["applicable"],
                    "rules": c["rules"], "detail": c["detail"][:200]} for c in checks],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("release", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--tag", default="reexam")
    args = ap.parse_args()
    record = asyncio.run(reexamine(args.release, args.tag))
    args.out.write_text(json.dumps(record, indent=2) + "\n")
    print(record["kind"], "| passed:", record["passed"], "|", record["checks_total"], "checks |",
          "money rules", record["money_rules"], "| money checks", record["money_checks"], "|", record["mutations"])


if __name__ == "__main__":
    main()
