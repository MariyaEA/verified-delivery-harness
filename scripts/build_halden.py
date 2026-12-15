"""Resume the existing frozen order only."""

import asyncio
import json
import os
from dotenv import load_dotenv
from verified_delivery_harness.runtime import Runtime
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.discovery import Discovery


async def main():
    load_dotenv()
    db = Storage(os.getenv("DATABASE_PATH", "data/harness.sqlite3"))
    row = db.get_order("halden-order-1")
    if (
        not row
        or row["run_id"] != "01a27aad-bb07-745f-8054-e933537fb918"
        or row["state"] == "live"
    ):
        raise SystemExit("Unexpected order")
    order = json.loads(row["request_json"])
    view = await Discovery(order).client.call_tool("view")
    if view["data"]["run"]["phase"]["id"] != "order":
        raise SystemExit("Build phase ended")
    release = await Runtime(db).process_order(order)
    print(release["repo_url"], release["commit_sha"])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
