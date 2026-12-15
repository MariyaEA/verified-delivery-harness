import asyncio
import hashlib
import json

from jsonschema import validate

from verified_delivery_harness.world_client import (
    WorldClient,
    WorldToolError,
)


def idempotency_key(
    product_id: str,
    operation_id: str,
    action: str,
) -> str:
    value = f"{product_id}:{operation_id}:{action}"

    return hashlib.sha256(
        value.encode()
    ).hexdigest()


class WorldServices:
    def __init__(self, client: WorldClient):
        self.client = client
        self.tools = {}

    async def initialize(self):
        tools = await self.client.list_tools()

        self.tools = {
            tool["name"]: tool
            for tool in tools
        }

        return self.tools

    def schema(self, name: str):
        if name not in self.tools:
            raise ValueError(
                f"Unknown World service: {name}"
            )

        tool = self.tools[name]

        return tool.get(
            "inputSchema",
            tool.get("input_schema", {}),
        )

    async def execute(
        self,
        name: str,
        arguments: dict,
        mutation: bool = False,
        operation_key: str | None = None,
    ):
        schema = self.schema(name)
        arguments = arguments.copy()

        if mutation:
            if not operation_key:
                raise ValueError(
                    "Mutation requires an idempotency key"
                )

            if "idempotency_key" not in schema.get(
                "properties", {}
            ):
                raise ValueError(
                    "Service does not expose "
                    "idempotency protection"
                )

            arguments["idempotency_key"] = (
                operation_key
            )

        validate(
            instance=arguments,
            schema=schema,
        )

        for attempt in range(3):
            try:
                return await self.client.call_tool(
                    name,
                    arguments,
                )

            except (
                TimeoutError,
                ConnectionError,
            ):
                if attempt == 2:
                    raise

                await asyncio.sleep(
                    0.5 * (2 ** attempt)
                )

    def describe_services(self):
        return json.dumps(
            self.tools,
            indent=2,
            ensure_ascii=False,
        )