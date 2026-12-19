"""Commit live shift evidence (deliveries and ledger) into a product repository.

Read-only on harness state. Writes only the harness's own product checkout:
deliveries/events.jsonl and ledger/stages.jsonl filtered to the product,
committed under the harness identity with Refs/Order/Run trailers, after the
same secret scan as builds. Nothing is pushed unless --push is given.

Usage: uv run python scripts/export_evidence.py [PRODUCT_ID] [--push]
"""

import argparse
import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor_halden import connect

from verified_delivery_harness.attempt import directory
from verified_delivery_harness.generic.builder import (
    ProductBuilder,
    repo_name,
    secret_values,
)
from verified_delivery_harness.generic.forge import forge_from_env, run
from verified_delivery_harness.generic.ledger import harness_identity


def lines_for(path: Path, product):
    if not path.exists():
        return ""
    keep = [line for line in path.read_text().splitlines() if line and json.loads(line).get("product_id") == product]
    return "\n".join(keep) + ("\n" if keep else "")


async def main(product, push):
    with closing(connect()) as db:
        query = "SELECT * FROM orders WHERE product_id IS NOT NULL" + (" AND product_id=?" if product else "")
        rows = db.execute(query + " ORDER BY rowid", (product,) if product else ()).fetchall()
        if not rows:
            raise SystemExit("No order for that product")
        product = rows[-1]["product_id"]
        active = db.execute("SELECT version FROM active_releases WHERE product_id=?", (product,)).fetchone()
    order = json.loads(rows[-1]["request_json"])
    root = directory()
    builder = ProductBuilder(root / "products", forge_from_env(root / "forge"), ledger=None)
    path = await builder.checkout(product)
    await run("git", "pull", "-q", "--ff-only", "origin", "main", cwd=path, env=builder.forge.git_env())
    (path / "deliveries").mkdir(exist_ok=True)
    (path / "ledger").mkdir(exist_ok=True)
    (path / "deliveries" / "events.jsonl").write_text(lines_for(root / "deliveries" / "events.jsonl", product))
    (path / "ledger" / "stages.jsonl").write_text(lines_for(root / "ledger" / "stages.jsonl", product))
    issue = await builder.forge.ensure_issue(repo_name(product), f"Shift evidence for run {order['run_id']}",
                                             "Deliveries and stage ledger recorded by the harness during the run.")
    secrets = [*secret_values(order)]
    for row in rows:
        secrets += secret_values(json.loads(row["request_json"]))
    sha = await builder.commit(path, "Record shift evidence", [issue], order,
                               active["version"] if active else "unreleased", harness_identity(), secrets)
    print("Committed", sha[:12], "in", repo_name(product))
    if push:
        await builder.push(path, product, sha)
        print("Pushed")
    else:
        print("Not pushed (pass --push after review)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("product", nargs="?")
    parser.add_argument("--push", action="store_true")
    options = parser.parse_args()
    asyncio.run(main(options.product, options.push))
