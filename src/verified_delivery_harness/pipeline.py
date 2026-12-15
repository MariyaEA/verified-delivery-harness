import time

from verified_delivery_harness.repository import (
    RepositoryManager,
)
from verified_delivery_harness.deployment import (
    DeploymentManager,
)
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.evidence import record_event


class Pipeline:
    def __init__(self, storage):
        self.storage = storage
        self.repositories = RepositoryManager()
        self.deployment = DeploymentManager(storage)

    async def process(self, order):
        order_id = order["order_id"]
        product_id = order["product_id"]
        run_id = order["run_id"]

        started = time.perf_counter()

        discovery = Discovery(order)
        tools = await discovery.inspect_tools()

        discovery.save({
            "order_id": order_id,
            "tools": tools,
            "conversations": [],
        })

        if order["kind"] == "change":
            version = "2.0.0"
        else:
            version = "1.0.0"

        self.storage.update_order(
            order_id,
            state="building",
            stage="implementation",
        )

        path = await self.repositories.prepare(
            product_id
        )

        self.repositories.copy_application(path)

        (path / "VERSION").write_text(
            version + "\n"
        )

        self.storage.update_order(
            order_id,
            state="testing",
            stage="verification",
        )

        verification = await self.repositories.verify(
            path
        )

        (path / "VERIFICATION.txt").write_text(
            verification + "\n"
        )

        release = await self.repositories.publish(
            path=path,
            product_id=product_id,
            order_id=order_id,
            run_id=run_id,
            version=version,
        )

        self.storage.update_order(
            order_id,
            state="deploying",
            stage="deployment",
        )

        self.deployment.activate(
            release,
            activated_at=order["virtual_now"],
        )

        self.storage.update_order(
            order_id,
            state="deploying",
            stage="awaiting_world_notification",
            note="Verified release published",
            release=release,
        )

        record_event(
            "ledger",
            {
                "order_id": order_id,
                "product_id": product_id,
                "run_id": run_id,
                "stage": "build_and_verify",
                "version": version,
                "commit_sha": release["commit_sha"],
                "duration_ms": (
                    time.perf_counter() - started
                ) * 1000,
                "outcome": "verified_release_published",
            },
        )

        return release