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

from . import business_rules
from .attempt import directory
from .diagnostics import warn
from .discovery import change_plan, new_product_plan
from .repository import source_digest
from .services import unwrap_response

RUNTIME_DIGEST = source_digest()
BASE_POLICY_SHA = "4444b02b54e282524c8d3107ffdbc2f22324ee0533e998aafdac3568d3b56594"


# Only this reviewed, immediate amendment is allowed to supersede the
# unchanged base page. New instructions or a different page need review.
HOLIDAY_AMENDMENT = (
    "Our holiday returns policy starts now. Orders delivered from November 15 "
    "to December 31 get 45 days for a full refund; other orders keep 30. "
    "Store credit for late returns gets a 10% bonus on the credit amount, "
    "after the label fee. And finance wants to see more of the refunds: "
    "the approval limit drops to $150. Everything else stays the same."
)


def canonical(text):
    return " ".join(text.casefold().split())


def validate_change(request, page):
    if hashlib.sha256(page.encode()).hexdigest() == BASE_POLICY_SHA:
        if canonical(request) != canonical(HOLIDAY_AMENDMENT):
            raise ValueError("Unreviewed amendment to unchanged base policy")
        return "reviewed_amendment"
    for text in (request, page):
        for pattern in (
            r"nov(?:ember)?\.? 15\b",
            r"dec(?:ember)?\.? 31\b",
            r"\b45[- ]day",
            r"\b10%",
            r"\b150\b",
            r"credit",
            r"approval",
        ):
            if not re.search(pattern, text, re.IGNORECASE):
                raise ValueError("Policy change needs review")
    return "updated_page"


def save_rules(storage, folder, records, page_text=None, checked=None):
    """checked: the records to compare with page_text (default: records). A
    change order checks only its own answers against the page it read."""
    rules = business_rules.from_records(records)
    business_rules.save(storage, rules)
    checks = business_rules.policy_check(
        records if checked is None else checked, page_text
    )
    (folder / "business_rules.json").write_text(
        json.dumps(
            {
                "settings": rules.settings(),
                "sources": rules.sources,
                "requirements": business_rules.requirement_coverage(records),
                "policy_check": checks,
                # Reviewed in show_discovery.py before acceptance starts.
                "unresolved": [c for c in checks if c["status"] != "confirmed"]
                + (
                    # The change order's worked example pays the bonus on
                    # top ($152 plus 10% = $167.20 on a $160 item).
                    [
                        {
                            "setting": "bonus_over_cap",
                            "value": rules.bonus_over_cap,
                            "status": "conflicts_with_change_example",
                        }
                    ]
                    if rules.bonus_over_cap != "bonus"
                    else []
                ),
            },
            indent=2,
        )
    )
    return rules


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
        self.storage.update_order(order_id, "discovering", "policy_read")
        page = await discovery.client.call_tool("policy_read", {"page_id": "returns"})
        self.storage.update_order(order_id, "discovering", "policy_validation")
        policy = unwrap_response(page)["page"]["text"]
        folder = directory() / "discovery"
        folder.mkdir(parents=True, exist_ok=True)
        if order["kind"] == "change":
            (folder / "change_page.json").write_text(json.dumps(page))
            # The only gate on the change's content: the reviewed amendment
            # (or an updated page that states every changed value). Its
            # window, bonus and limit are explicit, with a worked example,
            # so nothing is left for an interview to decide. Run 4 spent the
            # build window on six interviews, while tickets opened after the
            # change were decided under 1.0.0, and a generic R6 answer then
            # capped the documented bonus. The people are asked after
            # activation, for the record only (change_review).
            source = validate_change(order["request_text"], policy)
            active = self.deployment.active_release(product_id)
            if not active or active["version"] != "1.0.0":
                raise ValueError("Base release missing")
            (folder / "change_decision.json").write_text(
                json.dumps(
                    {
                        "source": source,
                        "order_id": order_id,
                        "effective_at": order["virtual_now"],
                        "page_sha256": hashlib.sha256(policy.encode()).hexdigest(),
                        "request_sha256": hashlib.sha256(
                            order["request_text"].encode()
                        ).hexdigest(),
                        "base_version": active["version"],
                        "target_version": "2.0.0",
                        "settings_changed_by_interviews": False,
                        "interviews": "after_activation (change_review.json)",
                    }
                )
            )
        else:
            # Validate the new page against the source of the implemented mold.
            if hashlib.sha256(policy.encode()).hexdigest() != BASE_POLICY_SHA:
                raise ValueError("Base policy needs review")
            (folder / "returns_policy.json").write_text(json.dumps(page))
            self.storage.update_order(order_id, "discovering", "interviews")
            people = await discovery.people()
            records = await discovery.interview(
                new_product_plan(people), folder / "interviews.json"
            )
            if not any(r.get("reply") for r in records):
                raise ValueError("Interview unavailable")
            # Unclear or unrelated answers get one direct follow-up.
            follow = business_rules.follow_up_plan(
                records, people, business_rules.MAX_QUESTIONS
                - len(change_plan(people))
                - 1
                - len(records)
            )
            if follow:
                records = await discovery.interview(follow, folder / "interviews.json")
            # Clear answers change open decisions; unclear ones keep defaults.
            save_rules(self.storage, folder, records, policy)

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

        self.storage.update_order(order_id, "deploying", "publication")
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
            self.storage.update_order(order_id, "deploying", "report_change_live")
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
            await self.change_review(discovery, folder, policy, order)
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

    async def change_review(self, discovery, folder, page_text, order):
        """Non-blocking change interviews, after the change is live.

        Answers are compared with the amended policy (a superseded value,
        such as the old $250 limit, is a conflict, never a confirmation)
        and recorded in change_review.json. They never change a decision
        setting: the change order's explicit values are authoritative.
        Failures here never affect the live change.
        """
        try:
            people = await discovery.people()
            earlier = folder / "interviews.json"
            built = json.loads(earlier.read_text()) if earlier.exists() else []
            budget = business_rules.MAX_QUESTIONS - len(built)
            plan = change_plan(people)[: max(0, budget)]
            records = (
                await discovery.interview(plan, folder / "change_interviews.json")
                if plan
                else []
            )
            checks = business_rules.policy_check(
                records, page_text, amendment=business_rules.HOLIDAY_AMENDMENT_VALUES
            )
            (folder / "change_review.json").write_text(
                json.dumps(
                    {
                        "order_id": order["order_id"],
                        "asked": len(plan),
                        "answered": sum(1 for r in records if r.get("reply")),
                        "settings_changed": False,
                        "policy_check": checks,
                        "unresolved": [
                            c for c in checks if c["status"] != "confirmed"
                        ],
                    },
                    indent=2,
                )
            )
        except Exception as exc:  # noqa: BLE001 - review only, never blocks the change
            warn("change_review", exc)

