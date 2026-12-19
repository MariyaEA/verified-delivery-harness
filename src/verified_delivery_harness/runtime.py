import asyncio
import json
import logging

from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.pipeline import Pipeline
from verified_delivery_harness.worker import Worker
from verified_delivery_harness.world_client import WorldClient

from .attempt import check_order, directory, profile, reserved_order

logger = logging.getLogger(__name__)


class Runtime:
    def __init__(self, storage, traffic=None):
        self.storage = storage
        self.traffic = traffic
        self._generic = None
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
        if reserved_order(order_id):
            return

        task = asyncio.create_task(self.worker.process_order(order_id))

        self.tasks[order_id] = task

        task.add_done_callback(lambda _: self.tasks.pop(order_id, None))

    async def process_order(self, order):
        order_id = order["order_id"]
        if reserved_order(order_id):
            return
        check_order(self.storage, order)
        original = self.storage.original()
        if not original or (order["run_id"], order["product_id"]) != (
            original["run_id"],
            original["product_id"],
        ):
            raise ValueError("Unexpected client")
        if profile() == "generic":
            return await self.generic_pipeline().process(order)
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

        folder = directory() / "world-schemas"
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

        return await self.pipeline.process(order)

    def generic_pipeline(self):
        if self._generic is None:
            from .generic.pipeline import GenericPipeline
            from .generic.router import TrafficRouter

            traffic = self.traffic
            if isinstance(traffic, TrafficRouter):
                traffic = traffic.generic
            if traffic is None:
                from .generic.traffic import GenericTraffic

                traffic = GenericTraffic(self.storage)
            self._generic = GenericPipeline(self.storage, traffic)
        return self._generic
