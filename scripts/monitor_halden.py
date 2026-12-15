"""Read-only Halden operations summary. Never render raw requests or errors."""

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path
from contextlib import closing

from dotenv import load_dotenv
from verified_delivery_harness.discovery import Discovery

ORDER = "halden-order-1"
RUN = "01a27aad-bb07-745f-8054-e933537fb918"


def selected(db):
    row = db.execute(
        "SELECT * FROM orders WHERE order_id=? AND run_id=?", (ORDER, RUN)
    ).fetchone()
    if not row:
        raise SystemExit("Existing order not found")
    return row, json.loads(row["request_json"])


def connect():
    load_dotenv()
    path = Path(os.getenv("DATABASE_PATH", "data/harness.sqlite3")).resolve()
    c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    return c


async def current(client):
    view = await client.call_tool("view")
    if view.get("ok") is not True:
        raise SystemExit("World state unavailable")
    return view["data"]["run"]


async def main():
    with closing(connect()) as db:
        row, order = selected(db)
        product = row["product_id"]
        print(ORDER, RUN, product, row["state"], row["stage"])
        tables = {
            x[0]
            for x in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for name, sql in {
            "deliveries": "SELECT json_extract(response_json,'$.status'),count(*) FROM deliveries WHERE product_id=? AND request_id NOT LIKE 'webhook:%' GROUP BY 1",
            "active_releases": "SELECT version FROM active_releases WHERE product_id=?",
            "approvals": "SELECT state,count(*) FROM approvals WHERE product_id=? GROUP BY 1",
            "inbox": "SELECT json_extract(body,'$[0]'),done,failure,count(*) FROM inbox WHERE product=? GROUP BY 1,2,3",
            "orders": "SELECT kind,state,stage FROM orders WHERE product_id=?",
        }.items():
            print(
                name,
                [tuple(x) for x in db.execute(sql, (product,))]
                if name in tables
                else [],
            )
        if "heartbeat" in tables and (
            beat := db.execute("SELECT seen FROM heartbeat").fetchone()
        ):
            print("Last Relay poll seconds ago", round(time.time() - beat[0]))
    run = await current(Discovery(order).client)
    print("World", run["phase"]["id"], run["clock"], "ended", run["ended"])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        raise SystemExit("Monitor unavailable " + type(exc).__name__) from None
