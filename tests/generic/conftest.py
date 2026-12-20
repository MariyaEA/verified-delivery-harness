"""Generic-pipeline fixtures. External services are mocked (tests/fixtures/
fernhollow.py); the harness, the generated product, Git and pytest are real."""

import asyncio
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fixtures.fernhollow import (
    APP_TOKEN,
    CHANGE_TEXT,
    FACTORY_TOKEN,
    ORDER_TEXT,
    FernhollowWorld,
    RecordedProvider,
)

from verified_delivery_harness.generic.forge import LocalForge
from verified_delivery_harness.generic.ledger import Ledger
from verified_delivery_harness.generic.models import Budget, StageRouter
from verified_delivery_harness.generic.pipeline import GenericPipeline
from verified_delivery_harness.generic.traffic import GenericTraffic, ServicesPort
from verified_delivery_harness.services import WorldServices
from verified_delivery_harness.storage import Storage

PRODUCT = "product-fern0001"


class Harness:
    def __init__(self, tmp: Path, provider=None, runner=None, harness=None):
        self.tmp = tmp
        self.world = FernhollowWorld()
        self.db = Storage(str(tmp / "harness.sqlite3"))
        self.provider = provider or RecordedProvider()
        self.runner = runner
        self.app_roles = []
        self.traffic = self.make_traffic()
        self.root = tmp / "attempt"
        # Unit tests use a fixed label; rehearsals pass the real git identity.
        self.ledger = Ledger(self.root / "ledger", harness=harness or "verified-delivery-harness@test")
        self.router = StageRouter(
            self.ledger, providers={"recorded": self.provider},
            routes={"analysis": "recorded:fixture-v1", "planning": "recorded:fixture-v1"},
            budget=Budget(min_interval=0),
        )
        self.forge = LocalForge(tmp / "remote")
        self.pipeline = self.make_pipeline()

    def make_traffic(self):
        traffic = GenericTraffic(self.db)
        world = self.world
        roles = self.app_roles

        @asynccontextmanager
        async def connect(product, order_world):
            # The product receives the app token only.
            roles.append(order_world["app_token"])
            services = WorldServices(world.client("app"))
            await services.initialize()
            yield ServicesPort(services)

        traffic.connect = connect
        traffic.backoff = 0.01
        traffic.early_defer = 5
        return traffic

    def make_pipeline(self):
        pipeline = GenericPipeline(
            self.db, self.traffic, root=self.root, forge=self.forge, router=self.router,
            factory_client=lambda order: self.world.client("factory"),
            app_tools=lambda order: self.world.client("app").list_tools(),
            runner=self.runner, verify_backoff=0,
        )
        pipeline.ledger = self.ledger
        pipeline.builder.ledger = self.ledger
        return pipeline

    def order(self, **kw):
        order = {
            "order_id": "fern-1", "run_id": "run-fern", "kind": "new_product",
            "client_name": "Fernhollow Tool Library", "request_text": ORDER_TEXT,
            "virtual_now": "2026-03-13T08:00:00Z", "product_id": PRODUCT,
            "world": {"mcp_url": "https://world.invalid/mcp", "factory_token": FACTORY_TOKEN,
                      "app_token": APP_TOKEN, "expires_at": "2099-01-01T00:00:00Z"},
        }
        order.update(kw)
        return order

    def change_order(self, **kw):
        return self.order(order_id="fern-change-1", kind="change", request_text=CHANGE_TEXT,
                          virtual_now="2026-03-21T12:00:00Z", **kw)

    def heartbeat(self):
        with self.db.connection() as c:
            c.execute("CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY, seen REAL, digest TEXT, sha TEXT, enabled INTEGER)")
            c.execute("INSERT OR REPLACE INTO heartbeat VALUES(1,?,?,?,1)", (time.time(), "d", "s"))

    async def build(self, order=None):
        order = order or self.order()
        self.db.create_order(order)
        return await self.pipeline.process(order)

    async def deliver(self, rid, kind, now, payload):
        return await self.traffic.deliver(PRODUCT, rid, kind, now, payload)

    async def settle(self, traffic=None):
        traffic = traffic or self.traffic
        while traffic.tasks:
            for task in list(traffic.tasks.values()):
                await task
            # A finished task leaves the map in its done callback, which runs
            # on the next loop turn; awaiting a finished task never yields.
            await asyncio.sleep(0)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_ATTEMPT", "generic-test")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    return Harness(tmp_path)
