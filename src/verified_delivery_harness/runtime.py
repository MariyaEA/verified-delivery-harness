import asyncio
import json
import logging
from pathlib import Path

from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.pipeline import Pipeline
from verified_delivery_harness.worker import Worker
from verified_delivery_harness.world_client import WorldClient


logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, storage):
        self.storage = storage
        self.pipeline = Pipeline(storage)
        self.worker = Worker(
            storage,
            self.process_order,
        )
        self.tasks = {}

    def schedule(self, order_id):
        if order_id in self.tasks:
            return

        # Ignore previous synthetic contract checks.
        if order_id.startswith(("check-", "local-order-")):
            return

        task = asyncio.create_task(
            self.worker.process_order(order_id)
        )

        self.tasks[order_id] = task

        task.add_done_callback(
            lambda _: self.tasks.pop(order_id, None)
        )

    async def process_order(self, order):
        order_id = order["order_id"]
        world = order["world"]

        logger.info(
            "Starting discovery for order %s",
            order_id,
        )

        discovery = Discovery(order)

        factory_tools = await discovery.inspect_tools()

        app_client = WorldClient(
            mcp_url=world["mcp_url"],
            token=world["app_token"],
        )

        app_tools = await app_client.list_tools()

        folder = Path("data/world-schemas")
        folder.mkdir(parents=True, exist_ok=True)

        catalog = {
            "factory_tools": factory_tools,
            "app_tools": app_tools,
        }

        path = folder / "latest.json"

        path.write_text(
            json.dumps(
                catalog,
                indent=2,
                ensure_ascii=False,
            )
        )

        logger.info(
            "Discovered %s factory tools and %s app tools",
            len(factory_tools),
            len(app_tools),
        )

        logger.info(
            "World schemas saved to %s",
            path,
        )

        for tool in factory_tools:
            logger.info(
                "Factory tool: %s",
                tool["name"],
            )

        for tool in app_tools:
            logger.info(
                "Application tool: %s",
                tool["name"],
            )

        self.storage.update_order(
            order_id,
            state="discovering",
            stage="schema_inspection",
            note="World schemas discovered",
        )

        logger.info(
            "Discovery checkpoint reached. "
            "Live deployment has not started."
        )