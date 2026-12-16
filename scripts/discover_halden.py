"""Manual, resumable discovery for the current attempt's order.

Uses the same focused interview plan as the build pipeline, then derives
and stores the business-rule settings. Safe to rerun: answered questions are
skipped. Makes World calls (ask_person, view): run only when authorized.
"""

import asyncio
import json
import logging

from verified_delivery_harness import business_rules
from verified_delivery_harness.attempt import directory
from verified_delivery_harness.discovery import Discovery, new_product_plan
from verified_delivery_harness.server import storage

logging.basicConfig(level=logging.WARNING)


async def main():
    row = storage.original()
    order = json.loads(row["request_json"])
    discovery = Discovery(order)
    folder = directory() / "discovery"
    folder.mkdir(parents=True, exist_ok=True)
    people = await discovery.people()
    records = await discovery.interview(
        new_product_plan(people), folder / "interviews.json"
    )
    answered = sum(1 for r in records if r.get("reply"))
    print(f"Answered {answered} of {len(records)} questions from {', '.join(people)}")
    rules = business_rules.derive(
        {r["setting"]: r["reply"] for r in records if r.get("setting")}
    )
    business_rules.save(storage, rules)
    for name, source in rules.sources.items():
        print(f"{name} = {source['value']!r} ({source['from']}: {source['reason']})")


if __name__ == "__main__":
    asyncio.run(main())
