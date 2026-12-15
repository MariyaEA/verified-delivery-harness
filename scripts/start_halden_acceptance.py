"""Preflight by default. Only --confirm authorizes the World transition."""

import argparse
import asyncio
import json
import os
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

from jsonschema import validate
from monitor_halden import connect, current, selected

from verified_delivery_harness.attempt import database, directory
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.halden_services import HaldenServices
from verified_delivery_harness.repository import RepositoryManager, source_digest
from verified_delivery_harness.services import check_app_catalog, unwrap_response
from verified_delivery_harness.storage import Storage


def require(value, reason):
    if not value:
        raise SystemExit("Preflight blocked. " + reason)


async def main(confirm):
    with closing(connect()) as db:
        row, order = selected(db)
        order_id = row["order_id"]
        require(
            row["stage"] == "awaiting_world_notification"
            and row["state"] == "deploying",
            "No verified staged release",
        )
        product = row["product_id"]
        release = json.loads(row["release_json"])
        active = db.execute(
            "SELECT release_json FROM releases JOIN active_releases USING(product_id,version) WHERE product_id=?",
            (product,),
        ).fetchone()
        require(
            active
            and json.loads(active[0]) == release
            and release["product_id"] == product
            and release["version"] == "1.0.0",
            "Release mismatch",
        )
        require(
            all(
                os.getenv(k)
                for k in (
                    "SIMHOURS_REGISTRATION_SECRET",
                    "SIMHOURS_RELAY_KEY",
                    "SIMHOURS_RELAY_URL",
                    "GEMINI_API_KEY",
                )
            ),
            "Configuration incomplete",
        )
        expiry = datetime.fromisoformat(order["world"]["expires_at"])
        require(
            expiry > datetime.now(UTC) + timedelta(minutes=25),
            "Insufficient World credential lifetime",
        )
        manager = RepositoryManager()
        repo = f"{manager.owner}/{manager.product_name(product)}"
        path = manager.root / manager.product_name(product)
        sha = release["commit_sha"]
        require(
            release["repo_url"] == "https://github.com/" + repo, "Unexpected repository"
        )
        require(
            await manager.run(
                "gh",
                "repo",
                "view",
                repo,
                "--json",
                "visibility",
                "--jq",
                ".visibility",
            )
            == "PUBLIC",
            "Repository unavailable",
        )
        remote = await manager.run(
            "git", "ls-remote", release["repo_url"], "refs/heads/main"
        )
        require(
            remote.split()[0]
            == sha
            == await manager.run("git", "rev-parse", "HEAD", cwd=path),
            "Remote SHA mismatch",
        )
        require(
            not await manager.run("git", "status", "--porcelain", cwd=path),
            "Dirty product checkout",
        )
        digest = source_digest()
        require(
            source_digest(path / "src/verified_delivery_harness") == digest
            and release["notes"] == "Halden source " + digest,
            "Source mismatch",
        )
        await manager.verify(path)
        await manager.run("uv", "run", "ruff", "check", "src", "tests")
        app = HaldenServices(product, order["world"])
        await app.initialize()
        check_app_catalog(app.services.tools)
        require(
            {
                x["name"]
                for x in json.loads(
                    directory().joinpath("world-schemas/latest.json").read_text()
                )["app_tools"]
            }
            <= app.services.tools.keys(),
            "Missing World tools",
        )
        # The frozen order phase permits Factory reads. App tools can be
        # listed here, but their service calls are phase-gated until acceptance.
        client = Discovery(order).client
        require(
            unwrap_response(
                await client.call_tool("policy_read", {"page_id": "returns"})
            )
            == unwrap_response(
                json.loads(
                    directory().joinpath("discovery/returns_policy.json").read_text()
                )
            ),
            "Policy changed",
        )
        schema = next(
            t["inputSchema"]
            for t in await client.list_tools()
            if t["name"] == "mark_build_complete"
        )
        args = {
            "order_id": order_id,
            "release": {
                k: release[k]
                for k in ("product_id", "version", "repo_url", "commit_sha")
            },
        }
        validate(args, schema)
        run = await current(client)
        require(
            not run["ended"]
            and run["phase"]["id"] == "order"
            and not run["phase"]["deadline_passed"]
            and run["phase"]["clock"] == "frozen",
            "World not frozen in build phase",
        )
        require(
            db.execute(
                "SELECT count(*) FROM inbox WHERE product=? AND done=0", (product,)
            ).fetchone()[0]
            == 0,
            "Unfinished traffic",
        )
        require(
            db.execute("SELECT 1 FROM sqlite_master WHERE name='heartbeat'").fetchone(),
            "Restart updated Relay",
        )
        beat = db.execute("SELECT * FROM heartbeat WHERE id=1").fetchone()
        require(
            beat
            and beat["enabled"]
            and 0 <= time.time() - beat["seen"] < 25
            and beat["digest"] == digest
            and beat["sha"] == sha,
            "Relay heartbeat missing or stale",
        )
        require(
            not directory().joinpath("acceptance-response.json").exists(),
            "An acceptance response already exists",
        )
        require(
            expiry > datetime.now(UTC) + timedelta(minutes=25),
            "Insufficient time after checks",
        )
        print("Preflight passed", order_id, product, sha)
        if not confirm:
            return
        result = await client.call_tool("mark_build_complete", args)
        output = directory().joinpath("acceptance-response.json")
        with os.fdopen(
            os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            json.dump(result, f)
        require(result.get("ok") is True, "World did not confirm acceptance")
        Storage(str(database())).update_order(
            order_id, "live", "serving", release=release
        )
        print("World confirmed acceptance")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--confirm", action="store_true")
    try:
        asyncio.run(main(parser.parse_args().confirm))
    except Exception as exc:  # noqa: BLE001 - never render service payloads
        raise SystemExit("Acceptance check failed " + type(exc).__name__) from None
