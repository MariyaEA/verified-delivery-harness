import asyncio
import json
import logging

from verified_delivery_harness.attempt import directory
from verified_delivery_harness.server import storage
from verified_delivery_harness.world_client import WorldClient

logging.basicConfig(level=logging.WARNING)

QUESTIONS = {
    "rosa": [
        "How do you measure success for the returns desk?",
        "Which tickets must be handed to a person rather than handled automatically?",
    ],
    "tomas": [
        "How should we calculate refunds, shipping fees, partial refunds and missing-part deductions?",
        "Which refunds or credits require approval, and what should happen when approval is rejected?",
        "How should gift refunds, kit parts and previously refunded amounts be handled?",
    ],
    "ivy": [
        "Explain the return windows, final-sale exceptions and defective-item replacement rules.",
        "How should we handle wrong items, damaged arrivals, exchanges and unidentified orders?",
        "What should customer replies contain, and which ticket status should we use for each outcome?",
    ],
    "sam": [
        "Which service errors should we retry, and how should we prevent duplicate financial operations?",
        "How should we handle approval webhooks, repeated tickets and test mode?",
        "Which sample ticket IDs and order IDs can we use to test against the practice services?",
    ],
}


async def main():
    row = storage.original()
    order = json.loads(row["request_json"])
    world = order["world"]

    client = WorldClient(
        mcp_url=world["mcp_url"],
        token=world["factory_token"],
    )

    folder = directory()/"conversations"
    folder.mkdir(exist_ok=True)

    path = folder / f'{order["run_id"]}-discovery.json'

    records = []

    if path.exists():
        records = json.loads(path.read_text())

    completed = {
        (record["persona_id"], record["question"])
        for record in records
        if record.get("success")
    }

    for persona_id, questions in QUESTIONS.items():
        for question in questions:
            if (persona_id, question) in completed:
                continue

            print(f"\n===== {persona_id.upper()} =====")
            print("Question:", question)

            try:
                result = await client.call_tool(
                    "ask_person",
                    {
                        "persona_id": persona_id,
                        "question": question,
                    },
                )

                success = (
                    isinstance(result, dict)
                    and result.get("ok") is True
                )

                record = {
                    "run_id": order["run_id"],
                    "order_id": order["order_id"],
                    "persona_id": persona_id,
                    "question": question,
                    "success": success,
                    "response": result,
                }

                print(json.dumps(result, indent=2))

            except Exception as exc:  # noqa: BLE001
                record = {
                    "run_id": order["run_id"],
                    "persona_id": persona_id,
                    "question": question,
                    "success": False,
                    "error_type": type(exc).__name__,
                }

                print("Failed:", type(exc).__name__)

            records.append(record)

            path.write_text(
                json.dumps(
                    records,
                    indent=2,
                    ensure_ascii=False,
                )
            )

    print("\nDiscovery evidence saved:", path)


if __name__ == "__main__":
    asyncio.run(main())