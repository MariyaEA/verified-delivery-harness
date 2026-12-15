"""Read-only Halden operations summary. Never render raw requests or errors."""

import asyncio
import json
import sqlite3
import time
from contextlib import closing

from dotenv import load_dotenv

from verified_delivery_harness.attempt import database
from verified_delivery_harness.discovery import Discovery


def selected(db):
    rows = db.execute("""SELECT * FROM orders WHERE kind='new_product'
        AND order_id NOT LIKE 'check-%' AND order_id NOT LIKE 'local-order-%'""").fetchall()
    if len(rows) != 1:
        raise SystemExit("Expected one real order for this attempt")
    return rows[0], json.loads(rows[0]["request_json"])


def connect():
    load_dotenv()
    path = database().resolve()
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
        print(row["order_id"], row["run_id"], product, row["state"], row["stage"])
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
        if "attempts_log" in tables:
            print(
                "Retries",
                [
                    tuple(x)
                    for x in db.execute(
                        "SELECT attempts,exhausted,round(next_retry),count(*) FROM inbox WHERE done=0 GROUP BY 1,2,3"
                    )
                ],
            )
            for rid, number, events in db.execute(
                "SELECT inbox.rowid,attempt,events FROM attempts_log JOIN inbox USING(product,rid) WHERE product=? ORDER BY started DESC LIMIT 8",
                (product,),
            ):
                print("Inbox", rid, "attempt", number, json.loads(events))
        if "heartbeat" in tables and (
            beat := db.execute("SELECT seen FROM heartbeat").fetchone()
        ):
            print("Last Relay poll seconds ago", round(time.time() - beat[0]))
    run = await current(Discovery(order).client)
    print("World", run["phase"]["id"], run["clock"], "ended", run["ended"])


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - never render service payloads
        raise SystemExit("Monitor unavailable " + type(exc).__name__) from None
