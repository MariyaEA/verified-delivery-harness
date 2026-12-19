"""Mutation checks: plant known failures and require the examiner to catch them.

Each mutant is a copy of the exported product with one deliberate defect.
A mutant is killed when at least one examiner check fails on it. A mutant
whose target is absent (for example no money rules) is not applicable and
is recorded as such, never counted as killed.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path


def _mold(root):
    return json.loads((root / "product" / "mold.json").read_text())


def _save(root, mold):
    (root / "product" / "mold.json").write_text(json.dumps(mold, indent=2))


def _edit(root, old, new):
    path = root / "product" / "engine.py"
    text = path.read_text()
    if old not in text:
        return False
    path.write_text(text.replace(old, new, 1))
    return True


def approval_bypass(root):
    mold = _mold(root)
    hit = False
    for rule in mold["rules"]:
        if rule.get("approval_threshold") and any(s.get("money") for s in rule["steps"]):
            rule["approval_threshold"] = "999999999"
            hit = True
    _save(root, mold)
    return hit


def amount_inflation(root):
    mold = _mold(root)
    hit = False
    for rule in mold["rules"]:
        if rule.get("amount") and any(s.get("money") for s in rule["steps"]):
            rule["amount"] = f"({rule['amount']}) + 100"
            hit = True
    _save(root, mold)
    return hit


def ignore_people_only(root):
    """Money rules stop recognising people-only situations, wherever the plan
    checks them: the decision's terms are replaced by none in when,
    handoff_when and step conditions. A plan whose money handoff does not use
    the decision loses that handoff instead (the earlier plant)."""
    mold = _mold(root)
    hit = False
    for rule in mold["rules"]:
        if not any(s.get("money") for s in rule["steps"]):
            continue
        uses = False
        for holder, key in [(rule, "when"), (rule, "handoff_when"),
                            *((s, "when") for g in ("steps", "otherwise", "handoff", "on_rejected") for s in rule.get(g, []))]:
            text = holder.get(key)
            if isinstance(text, str) and "d.people_only" in text:
                holder[key] = text.replace("d.people_only", "[]")
                uses = True
        if not uses and rule.get("handoff_when"):
            rule["handoff_when"] = None
            uses = True
        hit = hit or uses
    _save(root, mold)
    return hit


def unstable_key(root):
    # The request-ID mistake: a key that changes on every delivery.
    return _edit(
        root,
        'text = "\\n".join([product_id, rule_id, subject, group, str(index), tool])',
        'import uuid\n    text = "\\n".join([product_id, rule_id, subject, group, str(index), tool, uuid.uuid4().hex])',
    )


def resend_journaled(root):
    return _edit(root, "        if result is not None:\n            return json.loads(result)\n",
                 "        if False:\n            return json.loads(result)\n")


def transient_as_permanent(root):
    return _edit(root, "    if code in TRANSIENT_CODES:\n        return TransientError(code)\n",
                 "    if False:\n        return TransientError(code)\n")


def trust_model_output(root):
    mold = _mold(root)
    if not mold.get("extraction") or "model." not in json.dumps(mold["rules"]):
        return False
    return _edit(root, "            out[name] = value if isinstance(value, bool) else None",
                 "            out[name] = value")


def duplicate_schedule(root):
    # The live failure: a changed schedule added beside the old one, not in place.
    mold = _mold(root)
    rule = next((r for r in mold["rules"] if r["trigger"]["kind"] == "schedule" and r["steps"]), None)
    if rule is None:
        return False
    mold["rules"].append({**json.loads(json.dumps(rule)), "id": rule["id"] + "_copy"})
    _save(root, mold)
    return True


MUTANTS = {
    "approval_bypass": approval_bypass,
    "amount_inflation": amount_inflation,
    "ignore_people_only": ignore_people_only,
    "unstable_key": unstable_key,
    "resend_journaled_effect": resend_journaled,
    "transient_as_permanent": transient_as_permanent,
    "trust_model_output": trust_model_output,
    "duplicate_schedule": duplicate_schedule,
}


async def run_mutants(examiner, export_dir: Path, harness_mold: dict, catalog: dict, workdir: Path):
    results = {}
    plants = dict(MUTANTS)
    if harness_mold.get("change_order_id"):
        def omit_change(root):
            mold = _mold(root)
            for ex in examiner.oracles:
                for expected in ex["expect_effects"]:
                    for rule in mold["rules"]:
                        if set(rule["requirement_ids"]).intersection(ex["requirement_ids"]):
                            for group in ("steps", "otherwise", "handoff", "on_rejected"):
                                for step in rule[group]:
                                    if step["tool"] == expected["tool"]:
                                        step["when"] = "false"
                                        _save(root, mold)
                                        return True
            return False
        plants["omit_change_effect"] = omit_change
    for name, plant in plants.items():
        target = Path(workdir) / f"mutant-{name}"
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(export_dir, target)
        if not plant(target):
            results[name] = "not_applicable"
            continue
        planted = json.loads((target / "product" / "mold.json").read_text())
        report = await examiner.examine(target, planted, catalog, tag=f"m{name[:10]}")
        behavioral = [c for c in report["checks"] if c["family"] != "static"]
        if name == "omit_change_effect":
            behavioral = [c for c in behavioral if c["id"].startswith("assertion:")]
        killed = (not report["passed"]) and any(not c["passed"] for c in behavioral)
        results[name] = "killed" if killed else "survived"
        shutil.rmtree(target, ignore_errors=True)
    applicable = [v for v in results.values() if v != "not_applicable"]
    return {
        "results": results,
        "killed": sum(1 for v in applicable if v == "killed"),
        "applicable": len(applicable),
        "all_killed": all(v == "killed" for v in applicable),
    }
