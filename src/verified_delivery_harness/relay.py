import asyncio
import os
import logging
import time

from dotenv import load_dotenv

from verified_delivery_harness.world_client import WorldClient
from verified_delivery_harness.contracts import WorldConfig
from verified_delivery_harness.server import (
    describe,
    submit_order,
    order_status,
    deliver,
    storage,
)
from verified_delivery_harness.runtime import Runtime


load_dotenv()

logging.basicConfig(level=logging.INFO)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)

logger = logging.getLogger("relay")

runtime = Runtime(storage)


FACTORY_TOOLS = {
    "describe": describe,
    "submit_order": submit_order,
    "order_status": order_status,
    "deliver": deliver,
}


async def dispatch(item: dict) -> dict:
    kind = item["kind"]

    if kind not in ("health", "call"):
        raise ValueError("Unsupported message kind")

    tool_name = item.get("tool", "describe")
    arguments = dict(item.get("args") or {})

    if tool_name not in FACTORY_TOOLS:
        raise ValueError("Unknown Factory tool")

    if tool_name == "submit_order" and "world" in arguments:
        arguments["world"] = WorldConfig.model_validate(
            arguments["world"]
        )

    handler = FACTORY_TOOLS[tool_name]

    logger.info(
        "Executing Factory tool: %s",
        tool_name,
    )

    result = await asyncio.to_thread(
        handler,
        **arguments,
    )

    if hasattr(result, "model_dump"):
        return result.model_dump(
            mode="json",
            exclude_none=True,
        )

    if not isinstance(result, dict):
        raise ValueError("Invalid Factory tool response")

    return result


async def relay_call(session, name, arguments):
    result = await session.call_tool(
        name,
        arguments=arguments,
        read_timeout_seconds=40.0,
    )

    return WorldClient.parse_result(result)


async def listen(session):
    while True:
        response = await relay_call(
            session,
            "endpoint_inbox_next",
            {"wait_s": 20},
        )

        item = response.get("item")

        if item is None:
            continue

        started = time.perf_counter()
        message_id = item["message_id"]

        logger.info(
            "Received message: %s kind=%s tool=%s",
            message_id,
            item.get("kind"),
            item.get("tool"),
        )

        try:
            output = await dispatch(item)

            reply = {
                "message_id": message_id,
                "output": output,
            }

        except Exception as exc:
            logger.warning(
                "Dispatch failed: %s",
                type(exc).__name__,
            )

            reply = {
                "message_id": message_id,
                "error": {
                    "code": "dispatch_error",
                    "message": "Factory tool execution failed",
                },
            }

        dispatch_ms = (
            time.perf_counter() - started
        ) * 1000

        result = await relay_call(
            session,
            "endpoint_reply",
            reply,
        )

        total_ms = (
            time.perf_counter() - started
        ) * 1000

        logger.info(
            "Reply: %s | dispatch=%.2f ms | total=%.2f ms",
            result,
            dispatch_ms,
            total_ms,
        )

        # Start background processing only after
        # Sim Hours acknowledges the order.
        if (
            item.get("tool") == "submit_order"
            and reply.get("output", {}).get("accepted")
            and isinstance(result, dict)
            and result.get("status") in (
                "accepted",
                "duplicate",
            )
            and os.getenv(
                "ENABLE_ORDER_PROCESSING",
                "false",
            ).lower() == "true"
        ):
            order_id = item["args"]["order_id"]

            logger.info(
                "Scheduling background order: %s",
                order_id,
            )

            runtime.schedule(order_id)


async def main():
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

            async with client.session() as session:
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
                        "false",
                    ),
                    flush=True,
                )

                await listen(session)

        except Exception as exc:
            logger.warning(
                "Relay connection error: %s. Reconnecting...",
                type(exc).__name__,
            )

            await asyncio.sleep(2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nRelay stopped.")