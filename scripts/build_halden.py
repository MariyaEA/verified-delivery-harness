"""Retry a failed build from this attempt without accepting a new order."""

import asyncio
import json

from dotenv import load_dotenv

from verified_delivery_harness.attempt import database
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.runtime import Runtime
from verified_delivery_harness.storage import Storage


async def main():
    load_dotenv()
    db = Storage(str(database()))
    row = db.original()
    if not row or row["state"] != "failed":
        raise SystemExit("Only failed builds can be retried")
    order = json.loads(row["request_json"])
    view = await Discovery(order).client.call_tool("view")
    if view["data"]["run"]["phase"]["id"] != "order":
        raise SystemExit("Build phase ended")
    with db.connection() as c:
        c.execute(
            "UPDATE orders SET state='queued' WHERE order_id=? AND state='failed'",
            (row["order_id"],),
        )
    if not await Runtime(db).worker.process_order(row["order_id"]):
        raise SystemExit("Build unavailable or failed")


if __name__ == "__main__":
    asyncio.run(main())
