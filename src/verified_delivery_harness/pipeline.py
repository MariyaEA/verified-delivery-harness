import json
import re
import time
from pathlib import Path

from verified_delivery_harness.deployment import (
    DeploymentManager,
)
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.evidence import record_event
from verified_delivery_harness.repository import (
    RepositoryManager,
)

from .repository import source_digest
from .services import unwrap_response

RUNTIME_DIGEST = source_digest()


def validate_change(request, page):
    for text in (request, page):
        for pattern in (
            r"nov(?:ember)?\.? 15",
            r"dec(?:ember)?\.? 31",
            r"45[- ]day",
            r"10%",
            r"\b150\b",
            r"credit",
            r"approval",
        ):
            if not re.search(pattern, text, re.IGNORECASE):
                raise ValueError("Policy change needs review")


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
        policy = unwrap_response(
            await discovery.client.call_tool("policy_read", {"page_id": "returns"})
        )["page"]["text"]
        if order["kind"] == "change":
            validate_change(order["request_text"], policy)
            if not self.deployment.active_release(product_id):
                raise ValueError("Base release missing")
        else:
            recorded = json.loads(
                Path("data/discovery/returns_policy.json").read_text()
            )
            interviews = json.loads(
                Path(f"conversations/{run_id}-discovery.json").read_text()
            )
            if policy != unwrap_response(recorded)["page"]["text"] or not {
                "rosa",
                "ivy",
                "sam",
                "tomas",
            } <= {x["persona_id"] for x in interviews if x.get("success")}:
                raise ValueError("Discovery mismatch")

        if order["kind"] == "change":
            version = "2.0.0"
        else:
            version = "1.0.0"

        if self.deployment.get_release(product_id, version):
            raise ValueError("Release already exists")
        self.storage.update_order(
            order_id,
            state="building",
            stage="implementation",
        )

        path = await self.repositories.prepare(product_id)

        self.repositories.copy_application(path)

        (path / "VERSION").write_text(version + "\n")

        self.storage.update_order(
            order_id,
            state="testing",
            stage="verification",
        )

        verification = await self.repositories.verify(path)

        (path / "VERIFICATION.txt").write_text(verification + "\n")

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

        if (
            release["notes"] != "Halden source " + RUNTIME_DIGEST
            or source_digest() != RUNTIME_DIGEST
        ):
            raise ValueError("Runtime source mismatch")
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

        if order["kind"] == "change":
            if self.deployment.active_release(product_id) != release:
                raise RuntimeError("Release not active")
            with self.storage.connection() as c:
                beat = c.execute(
                    "SELECT seen,digest FROM heartbeat WHERE id=1"
                ).fetchone()
                if not beat or time.time() - beat[0] > 30 or beat[1] != RUNTIME_DIGEST:
                    raise RuntimeError("Live Relay unavailable")
            result = await discovery.client.call_tool(
                "report_change_live",
                {
                    "order_id": order_id,
                    "version": version,
                    "commit_sha": release["commit_sha"],
                },
            )
            if result.get("ok") is not True:
                raise RuntimeError("Change notification failed")
            self.storage.update_order(order_id, "live", "serving", release=release)
        record_event(
            "ledger",
            {
                "order_id": order_id,
                "product_id": product_id,
                "run_id": run_id,
                "stage": "build_and_verify",
                "version": version,
                "commit_sha": release["commit_sha"],
                "duration_ms": (time.perf_counter() - started) * 1000,
                "outcome": "verified_release_published",
            },
        )

        return release
