"""Generic acceptance preflight. Read-only by default.

Only ``--confirm`` calls mark_build_complete, which starts the timed shift.
Run it from the harness worktree with the same environment as the Relay,
after reviewing ``scripts/show_generic.py``.

Checks: one real order, a verified release active and published (remote
head equals the release commit), the release checkout's runtime digest
equals the examined digest, examiner and mutation gates passed, the live
app catalog still validates the mold, the Relay heartbeat is fresh, no
unfinished traffic, the World credentials outlive the checks by 25 minutes,
the World is in its build phase, and the call arguments match the
documented mark_build_complete schema.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from jsonschema import validate

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_halden import connect, current, selected

from verified_delivery_harness.attempt import database, directory
from verified_delivery_harness.generic import loader
from verified_delivery_harness.generic.catalog import app_catalog
from verified_delivery_harness.generic.forge import forge_from_env
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.world_client import WorldClient


def require(value, reason):
    if not value:
        raise SystemExit("Preflight blocked. " + reason)


async def main(confirm, webhook_url):
    with closing(connect()) as db:
        row, order = selected(db)
        oid, product = row["order_id"], row["product_id"]
        require((row["state"], row["stage"]) == ("deploying", "awaiting_world_notification"),
                "No verified staged release")
        release = json.loads(row["release_json"])
        active = db.execute("SELECT release_json FROM releases JOIN active_releases USING(product_id,version) "
                            "WHERE product_id=?", (product,)).fetchone()
        require(active and json.loads(active[0]) == release, "Release mismatch")
        registered = db.execute("SELECT path, digest FROM gx_releases WHERE product=? AND version=?",
                                (product, release["version"])).fetchone()
        require(registered, "Release not registered for traffic")
        require(Path(registered["path"]).is_dir(), "Release checkout missing")
        require(loader.digest(Path(registered["path"])) == registered["digest"], "Release checkout changed")
        record = directory() / "orders" / oid / f"verification-{release['version']}.json"
        require(record.is_file(), f"Verification record missing for {release['version']}")
        try:
            verification = json.loads(record.read_text())
        except ValueError:
            raise SystemExit("Preflight blocked. Verification record unreadable") from None
        require(isinstance(verification.get("failed_checks"), list) and isinstance(verification.get("mutation_results"), dict)
                and verification.get("runtime_digest"), "Verification record incomplete")
        tests = verification.get("product_tests") or {}
        require(tests.get("passed") is True, "Product tests did not pass for this release")
        require(not verification["failed_checks"] and verification["mutation_results"]
                and "survived" not in verification["mutation_results"].values(),
                "Verification gates not passed")
        require(verification["runtime_digest"] == registered["digest"], "Release differs from the examined build")
        forge = forge_from_env(directory() / "forge")
        require(await forge.remote_head(f"trp2-{product}") == release["commit_sha"], "Remote SHA mismatch")
        expiry = datetime.fromisoformat(order["world"]["expires_at"])
        require(expiry > datetime.now(UTC) + timedelta(minutes=25), "Insufficient World credential lifetime")
        app = WorldClient(order["world"]["mcp_url"], order["world"]["app_token"])
        product_runtime = loader.load(Path(registered["path"]), "preflight")
        require(not product_runtime.spec.validate(product_runtime.mold, app_catalog(await app.list_tools())),
                "Live app catalog no longer matches the mold")
        factory = WorldClient(order["world"]["mcp_url"], order["world"]["factory_token"])
        schema = next(t["inputSchema"] for t in await factory.list_tools() if t["name"] == "mark_build_complete")
        # The keys the Halden acceptance sent successfully; the optional
        # webhook_url and endpoints only when the operator supplies them.
        args = {"order_id": oid, "release": {k: release[k] for k in ("product_id", "version", "repo_url", "commit_sha")}}
        if webhook_url:
            args["release"]["webhook_url"] = webhook_url
            args["release"]["endpoints"] = {"health": webhook_url}
        validate(args, schema)
        run = await current(factory)
        require(not run["ended"] and run["phase"]["id"] == "order" and not run["phase"]["deadline_passed"],
                "World not in its build phase")
        require(db.execute("SELECT count(*) FROM inbox WHERE product=? AND done=0", (product,)).fetchone()[0] == 0,
                "Unfinished traffic")
        beat = db.execute("SELECT * FROM heartbeat WHERE id=1").fetchone() if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='heartbeat'").fetchone() else None
        require(beat and beat["enabled"] and 0 <= time.time() - beat["seen"] < 25
                and beat["sha"] == release["commit_sha"], "Relay heartbeat missing or stale")
        require(not (directory() / "acceptance-response.json").exists(), "An acceptance response already exists")
        print("Preflight passed", oid, product, release["version"], release["commit_sha"])
        if not confirm:
            print("Dry run: nothing was sent. Re-run with --confirm to start acceptance.")
            return
        result = await factory.call_tool("mark_build_complete", args)
        out = directory() / "acceptance-response.json"
        with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(result, f)
        require(isinstance(result, dict) and result.get("ok") is True, "World did not confirm acceptance")
        Storage(str(database())).update_order(oid, "live", "serving", release=release)
        print("World confirmed acceptance")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--confirm", action="store_true")
    parser.add_argument("--webhook-url", default=os.getenv("HARNESS_WEBHOOK_URL", ""))
    options = parser.parse_args()
    try:
        asyncio.run(main(options.confirm, options.webhook_url))
    except Exception as exc:  # noqa: BLE001 - never render service payloads
        raise SystemExit("Acceptance check failed " + type(exc).__name__) from None
