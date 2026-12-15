import json
from pathlib import Path

from verified_delivery_harness.world_client import (
    WorldClient,
)


QUESTIONS = {
    "rosa": (
        "What are your business goals, success measures, "
        "and situations that must be handed to a person?"
    ),
    "tomas": (
        "Explain refund calculations, shipping fees, "
        "payment limits, credits and approval thresholds."
    ),
    "ivy": (
        "Explain all return policy rules, exceptions, "
        "customer identification and reply requirements."
    ),
    "sam": (
        "Explain service tools, test mode, idempotency, "
        "approval events, retries and deployment requirements."
    ),
}


class Discovery:
    def __init__(self, order: dict):
        self.order = order

        world = order["world"]

        self.client = WorldClient(
            mcp_url=world["mcp_url"],
            token=world["factory_token"],
        )

    async def inspect_tools(self):
        return await self.client.list_tools()

    async def ask_person(
        self,
        persona_id: str,
        question: str,
    ):
        if len(question) > 500:
            raise ValueError("Question is too long")

        return await self.client.call_tool(
            "ask_person",
            {
                "persona_id": persona_id,
                "question": question,
            },
        )

    async def discover(self, people: dict):
        tools = await self.inspect_tools()

        conversations = []

        for role, question in QUESTIONS.items():
            if role not in people:
                continue

            persona_id = people[role]

            answer = await self.ask_person(
                persona_id,
                question,
            )

            conversations.append({
                "persona_id": persona_id,
                "question": question,
                "answer": answer,
            })

        return {
            "order_id": self.order["order_id"],
            "tools": tools,
            "conversations": conversations,
        }

    def save(self, discovery: dict):
        folder = Path("conversations")
        folder.mkdir(exist_ok=True)

        path = folder / (
            f'{self.order["order_id"]}.json'
        )

        path.write_text(
            json.dumps(
                discovery,
                indent=2,
                ensure_ascii=False,
            )
        )

        return path