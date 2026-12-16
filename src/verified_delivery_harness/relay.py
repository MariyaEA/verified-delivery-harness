import asyncio
import fcntl
import inspect
import json
import logging
import os
import re
import time

from dotenv import load_dotenv

from verified_delivery_harness.contracts import WorldConfig
from verified_delivery_harness.server import (
    deliver,
    describe,
    order_status,
    runtime,
    storage,
    submit_order,
    traffic,
)
from verified_delivery_harness.world_client import WorldClient

from .attempt import budget
from .checks import is_check, run_category
from .diagnostics import warn
from .repository import source_digest

load_dotenv()

logging.basicConfig(level=logging.WARNING)
# SDK transport and model errors can include raw URLs or response bodies.
for namespace in ("mcp", "httpx", "httpx2", "google", "httpcore", "httpcore2"):
    logging.getLogger(namespace).setLevel(logging.CRITICAL + 1)


logger = logging.getLogger("relay")
timing = logging.getLogger("relay.timing")
timing.setLevel(logging.INFO)

START_DIGEST = source_digest()


FACTORY_TOOLS = {
    "describe": describe,
    "submit_order": submit_order,
    "order_status": order_status,
    "deliver": deliver,
}


async def dispatch(item: dict, received: float | None = None) -> dict:
    """received: monotonic time the item came off the Relay inbox."""
    kind = item["kind"]

    if kind == "webhook":
        row = storage.original()
        if not row or item["run_id"] != row["run_id"]:
            raise ValueError("Wrong run")
        body = item["body"]
        if isinstance(body, str):
            body = json.loads(body)
        if body.get("product_id", row["product_id"]) != row["product_id"]:
            raise ValueError("Wrong product")
        traffic.enqueue(
            row["product_id"],
            "webhook:" + item["webhook_id"],
            item["type"],
            None,
            body.get("payload", body.get("data", body)),
        )
        return {}
    if kind == "probe":
        return {"status": 200, "body": {"ok": True}}
    if kind not in ("health", "call"):
        raise ValueError("Unsupported message kind")

    tool_name = item.get("tool", "describe")
    arguments = dict(item.get("args") or {})

    if tool_name not in FACTORY_TOOLS:
        raise ValueError("Unknown Factory tool")

    if tool_name == "submit_order":
        envelope = item.get("run_id")
        argument = arguments.get("run_id")
        matches = isinstance(envelope, str) and bool(envelope) and envelope == argument
        check = is_check(arguments)
        # Classifications and equality only. Never include IDs or tool inputs.
        if check or not matches:
            logger.warning(
                "submit_order envelope=%s argument=%s equal=%s check=%s",
                run_category(envelope),
                run_category(argument),
                matches,
                check,
            )
        if not matches and not check:
            raise ValueError("Wrong run")
        arguments["world"] = WorldConfig.model_validate(arguments["world"])

    handler = FACTORY_TOOLS[tool_name]

    logger.info(
        "Executing Factory tool: %s",
        tool_name,
    )

    if tool_name == "deliver":
        row = storage.original()
        if (
            row
            and arguments["product_id"] == row["product_id"]
            and item.get("run_id") != row["run_id"]
        ):
            raise ValueError("Wrong run")
        return await traffic.deliver(
            **arguments, timeout=budget(item.get("deadline")), received=received
        )
    result = (
        await handler(**arguments)
        if inspect.iscoroutinefunction(handler)
        else await asyncio.to_thread(
            handler,
            **arguments,
        )
    )

    if hasattr(result, "model_dump"):
        return result.model_dump(
            mode="json",
            exclude_none=True,
        )

    if not isinstance(result, dict):
        raise TypeError("Invalid Factory tool response")

    return result


async def relay_call(session, name, arguments):
    result = await session.call_tool(
        name,
        arguments=arguments,
        read_timeout_seconds=40.0,
    )

    return WorldClient.parse_result(result)


TIMING_TABLE = """CREATE TABLE IF NOT EXISTS relay_timing(
    mid TEXT PRIMARY KEY, tool TEXT, request_id TEXT, received_at REAL,
    deadline TEXT, queue_ms REAL, handler_ms REAL, transport_ms REAL,
    total_ms REAL, ack_status TEXT, ack_attempts INTEGER)"""


def sanitized_deadline(value):
    """The item's deadline as given, only if it is a number or a timestamp."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)[:32]
    if isinstance(value, str) and re.fullmatch(r"[0-9T:.+\-Z ]{1,40}", value):
        return value
    return None


def record_timing(item, received, started, handled):
    """Run 4 could not show where late answers spent their time. One row
    per Relay message: receipt (wall), the supplied deadline, queue and
    handler time; the reply transport and final acknowledgement are added
    by acknowledge(). No ticket text, customer data or credentials."""
    args = item.get("args") if isinstance(item.get("args"), dict) else {}
    request = args.get("request_id") if item.get("tool") == "deliver" else None
    tool = item.get("tool", item.get("kind"))
    with storage.connection() as c:
        c.execute(TIMING_TABLE)
        c.execute(
            "INSERT OR IGNORE INTO relay_timing VALUES(?,?,?,?,?,?,?,NULL,NULL,NULL,0)",
            (
                item["message_id"],
                tool if tool in FACTORY_TOOLS or tool in ("webhook", "probe", "health") else "other",
                request if isinstance(request, str) and len(request) <= 200 else None,
                time.time() - (time.monotonic() - received),
                sanitized_deadline(item.get("deadline")),
                (started - received) * 1000,
                (handled - started) * 1000,
            ),
        )


async def answer(session, item, received):
    started = time.monotonic()
    reply = {"message_id": item["message_id"]}
    try:
        reply["output"] = await dispatch(item, received)
    except Exception as exc:  # noqa: BLE001 - isolate individual jobs and redact errors
        warn("dispatch", exc)
        reply["error"] = {"code": "dispatch_error"}
    handled = time.monotonic()
    try:
        record_timing(item, received, started, handled)
    except Exception as exc:  # noqa: BLE001 - evidence must never block a reply
        warn("timing", exc)
    with storage.connection() as c:
        c.execute(
            "INSERT OR IGNORE INTO relay_outbox VALUES(?,?,NULL)",
            (item["message_id"], json.dumps(reply)),
        )
        reply = json.loads(
            c.execute(
                "SELECT reply FROM relay_outbox WHERE mid=?", (item["message_id"],)
            ).fetchone()[0]
        )
    tool = item.get("tool", "describe")
    timing.info(
        "dispatch tool=%s queue_ms=%.2f handler_ms=%.2f outbox_ms=%.2f",
        tool if tool in FACTORY_TOOLS else "other",
        (started - received) * 1000,
        (handled - started) * 1000,
        (time.monotonic() - handled) * 1000,
    )
    await acknowledge(
        session, reply, received, tool if tool in FACTORY_TOOLS else "other"
    )


async def acknowledge(session, reply, started, tool="replay"):
    for attempt in range(3):
        sent = time.monotonic()
        try:
            result = await relay_call(session, "endpoint_reply", reply)
            returned = time.monotonic()
            if result.get("status") in ("accepted", "duplicate", "expired", "unknown"):
                with storage.connection() as c:
                    c.execute(
                        "UPDATE relay_outbox SET status=? WHERE mid=?",
                        (result["status"], reply["message_id"]),
                    )
            with storage.connection() as c:
                c.execute(TIMING_TABLE)
                c.execute(
                    """UPDATE relay_timing SET transport_ms=?,total_ms=?,ack_status=?,
                    ack_attempts=? WHERE mid=?""",
                    (
                        (returned - sent) * 1000,
                        (returned - started) * 1000,
                        result.get("status")
                        if result.get("status")
                        in ("accepted", "duplicate", "expired", "unknown")
                        else "invalid",
                        attempt + 1,
                        reply["message_id"],
                    ),
                )
            timing.info(
                "reply tool=%s status=%s attempt=%d transport_ms=%.2f total_ms=%.2f",
                tool,
                result.get("status")
                if result.get("status")
                in ("accepted", "duplicate", "expired", "unknown")
                else "invalid",
                attempt + 1,
                (returned - sent) * 1000,
                (returned - started) * 1000,
            )
            return
        except Exception as exc:  # noqa: BLE001 - isolate individual jobs and redact errors
            timing.warning(
                "reply tool=%s failed attempt=%d transport_ms=%.2f",
                tool,
                attempt + 1,
                (time.monotonic() - sent) * 1000,
            )
            warn("ack", exc)
            await asyncio.sleep(0.25 * 2**attempt)
    with storage.connection() as c:
        c.execute(TIMING_TABLE)
        c.execute(
            "UPDATE relay_timing SET ack_status='failed',ack_attempts=3 WHERE mid=?",
            (reply["message_id"],),
        )
    raise ConnectionError("Relay acknowledgement unavailable")


async def listen(inbox, replies):
    with storage.connection() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS relay_outbox(mid TEXT PRIMARY KEY, reply TEXT, status TEXT)"
        )
        outstanding = c.execute(
            "SELECT reply FROM relay_outbox WHERE status IS NULL"
        ).fetchall()
    for entry in outstanding:
        await acknowledge(replies, json.loads(entry[0]), time.monotonic())
    pending = set()
    async with asyncio.TaskGroup() as group:
        while True:
            if len(pending) >= 32:
                await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            response = await relay_call(inbox, "endpoint_inbox_next", {"wait_s": 10})
            received = time.monotonic()
            row = storage.original()
            if row:
                active = traffic.deployment.active_release(row["product_id"])
                with storage.connection() as c:
                    c.execute(
                        "CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY, seen REAL, digest TEXT, sha TEXT, enabled INTEGER)"
                    )
                    c.execute(
                        "INSERT OR REPLACE INTO heartbeat VALUES(1,?,?,?,?)",
                        (
                            time.time(),
                            START_DIGEST,
                            (active or {}).get("commit_sha"),
                            os.getenv("ENABLE_ORDER_PROCESSING", "true").lower()
                            == "true",
                        ),
                    )
            if item := response.get("item"):
                task = group.create_task(answer(replies, item, received))
                pending.add(task)
                task.add_done_callback(pending.discard)


async def main():
    with await asyncio.to_thread(open, "data/halden.relay.lock", "a") as lock:
        await serve(lock)


async def serve(lock):
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    traffic.recover()
    if os.getenv("ENABLE_ORDER_PROCESSING", "true").lower() == "true":
        with storage.connection() as c:
            queued = c.execute(
                "SELECT order_id FROM orders WHERE state='queued'"
            ).fetchall()
        for row in queued:
            runtime.schedule(row[0])
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(traffic.scheduler())
        await poll()


async def poll():
    client = WorldClient(
        mcp_url=os.environ["SIMHOURS_RELAY_URL"],
        token=os.environ["SIMHOURS_RELAY_KEY"],
        timeout=40.0,
    )

    while True:
        try:
            print(
                "Connecting to Sim Hours Relay...",
                flush=True,
            )

            # One inbox consumer. A long poll must never occupy the session
            # used by concurrent replies or replayed outbox entries.
            async with client.session() as inbox, client.session() as replies:
                await replies.list_tools()
                print(
                    "Connected successfully.",
                    flush=True,
                )

                print(
                    "Listening for incoming messages...",
                    flush=True,
                )

                print(
                    "Background order processing: "
                    + os.getenv(
                        "ENABLE_ORDER_PROCESSING",
                        "true",
                    ),
                    flush=True,
                )

                await listen(inbox, replies)

        except Exception as exc:  # noqa: BLE001 - isolate individual jobs and redact errors
            warn("relay", exc)

            await asyncio.sleep(2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nRelay stopped.")
