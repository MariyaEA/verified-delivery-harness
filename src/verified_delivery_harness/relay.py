
import asyncio
import os
import logging

from dotenv import load_dotenv

from verified_delivery_harness.world_client import WorldClient
from verified_delivery_harness.contracts import WorldConfig
from verified_delivery_harness.server import (
    describe,
    submit_order,
    order_status,
    deliver,
)

load_dotenv()

logging.basicConfig(level=logging.INFO)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)

logger = logging.getLogger("relay")


FACTORY_TOOLS = {
    "describe": describe,
    "submit_order": submit_order,
    "order_status": order_status,
    "deliver": deliver,
}


async def dispatch(item: dict) -> dict:
    kind = item["kind"]

    if kind in ("health", "call"):
        tool_name = item.get("tool", "describe")
        arguments = dict(item.get("args") or {})

        if tool_name not in FACTORY_TOOLS:
            raise ValueError("Unknown Factory tool")

        # Convert the world configuration into its Pydantic model.
        if tool_name == "submit_order" and "world" in arguments:
            arguments["world"] = WorldConfig.model_validate(
                arguments["world"]
            )

        handler = FACTORY_TOOLS[tool_name]

        logger.info("Executing Factory tool: %s", tool_name)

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

    raise ValueError("Unsupported message kind")


async def main():
    client = WorldClient(
        mcp_url=os.environ["SIMHOURS_RELAY_URL"],
        token=os.environ["SIMHOURS_RELAY_KEY"],
        timeout=40.0,
    )

    print("Connecting to Sim Hours Relay...", flush=True)

    tools = await client.list_tools()

    print("Connected successfully.", flush=True)
    print("Available Relay tools:", flush=True)

    for tool in tools:
        print(" -", tool["name"], flush=True)

    print("Listening for incoming messages...", flush=True)

    while True:
        try:
            response = await client.call_tool(
                "endpoint_inbox_next",
                {"wait_s": 20},
            )

            item = response.get("item")

            if item is None:
                continue

            message_id = item["message_id"]

            logger.info(
                "Received message: %s kind=%s tool=%s",
                message_id,
                item.get("kind"),
                item.get("tool"),
            )

            # Acknowledge the incoming message.
            ack = await client.call_tool(
                "endpoint_inbox_ack",
                {"message_id": message_id},
            )

            # Inspect the actual acknowledgement response.
            logger.info(
                "Acknowledgement response: %s",
                ack,
            )

            try:
                output = await dispatch(item)

                reply = {
                    "message_id": message_id,
                    "output": output,
                }

                logger.info(
                    "Factory tool executed successfully"
                )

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

            result = await client.call_tool(
                "endpoint_reply",
                reply,
            )

            logger.info(
                "Reply response: %s",
                result,
            )

        except Exception as exc:
            logger.warning(
                "Relay error: %s. Retrying...",
                type(exc).__name__,
            )

            await asyncio.sleep(2)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nRelay stopped.")
