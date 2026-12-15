import asyncio
import hashlib
import json
import os
import re
import time

from verified_delivery_harness.deployment import (
    DeploymentManager,
)
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.evidence import record_event
from verified_delivery_harness.repository import (
    RepositoryManager,
)

from .attempt import directory
from .discovery import QUESTIONS
from .repository import source_digest
from .services import unwrap_response

RUNTIME_DIGEST = source_digest()
BASE_POLICY_SHA = "4444b02b54e282524c8d3107ffdbc2f22324ee0533e998aafdac3568d3b56594"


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
        page = await discovery.client.call_tool("policy_read", {"page_id": "returns"})
        policy = unwrap_response(page)["page"]["text"]
        folder = directory() / "discovery"
        folder.mkdir(parents=True, exist_ok=True)
        if order["kind"] == "change":
            validate_change(order["request_text"], policy)
            if not self.deployment.active_release(product_id):
                raise ValueError("Base release missing")
            (folder / "updated_policy.json").write_text(json.dumps(page))
        else:
            # Validate the new page against the source of the implemented mold.
            if hashlib.sha256(policy.encode()).hexdigest() != BASE_POLICY_SHA:
                raise ValueError("Base policy needs review")
            (folder / "returns_policy.json").write_text(json.dumps(page))
            for person, question in QUESTIONS.items():
                saved = folder / (person + ".json")
                if saved.exists():
                    continue
                answer = await discovery.ask_person(person, question)
                if answer.get("ok") is not True or not answer["data"].get("reply"):
                    raise ValueError("Interview unavailable")
                saved.write_text(
                    json.dumps({"question": question, "reply": answer["data"]["reply"]})
                )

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

        await asyncio.to_thread(self.repositories.copy_application, path)

        (path / "VERSION").write_text(version + "\n")

        self.storage.update_order(
            order_id,
            state="testing",
            stage="verification",
        )

        verification = await self.repositories.verify(path)

        (path / "VERIFICATION.txt").write_text(verification + "\n")

        if order["kind"] == "new_product" and os.getenv("HALDEN_CREATE_REPO") == "1":
            await self.repositories.provision(product_id)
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
        if order["kind"] == "change":
            with self.storage.connection() as c:
                beat = c.execute(
                    "SELECT seen,digest FROM heartbeat WHERE id=1"
                ).fetchone()
                if not beat or time.time() - beat[0] > 30 or beat[1] != RUNTIME_DIGEST:
                    raise RuntimeError("Live Relay unavailable")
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
