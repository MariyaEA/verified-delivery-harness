import asyncio
import hashlib
import json
from contextvars import ContextVar

import anyio
import httpx
import httpx2
from jsonschema import validate
from mcp.shared.exceptions import MCPError

from verified_delivery_harness.world_client import (
    WorldClient,
    WorldToolError,
    error_code,
)

from .diagnostics import stage


def idempotency_key(
    product_id: str,
    operation_id: str,
    action: str,
) -> str:
    value = f"{product_id}:{operation_id}:{action}"

    return hashlib.sha256(value.encode()).hexdigest()


class ServiceResponseError(WorldToolError):
    def __init__(self, code, retryable=False):
        self.code = code
        self.retryable = retryable
        super().__init__(f"World service failed: {code}")


# Bound only for the duration of a ticket mutation. Retries may cross
# a change order while sleeping even if the original send was authorized.
mutation_guard = ContextVar("mutation_guard", default=None)


RETRYABLE = {"503", "service_unavailable", "temporarily_unavailable"}


def unwrap_response(result):
    if not isinstance(result, dict):
        raise ServiceResponseError("invalid_response")

    data = result.get("data")
    inner = data.get("response") if isinstance(data, dict) else None
    if (
        isinstance(inner, dict)
        and (inner.get("replacement_id") or inner.get("exchange_id"))
        and (
            result.get("ok") is not True
            or data.get("status") != "ok"
            or inner.get("error")
            or inner.get("ok") is False
            or inner.get("success") is False
            or inner.get("status") == "out_of_stock"
        )
    ):
        raise ServiceResponseError("conflicting_fulfillment_receipt")

    if result.get("ok") is not True:
        code = error_code(result.get("error"), "unknown_error")
        raise ServiceResponseError(code, retryable=code in RETRYABLE)

    if not isinstance(data, dict):
        raise ServiceResponseError("missing_data")

    if data.get("status") != "ok":
        code = str(data.get("status", "unknown_status"))
        for source in (data.get("error"), data.get("code"), data.get("response")):
            if found := error_code(source):
                code = found
                break

        raise ServiceResponseError(code, retryable=code in RETRYABLE)

    if "response" not in data:
        raise ServiceResponseError("missing_response")

    return data["response"]


# Fields actually sent by Traffic and HaldenServices. Check the app catalog
# without invoking phase-gated application tools or inventing sample IDs.
READ_FIELDS = {
    "helpdesk_get_ticket": "ticket_id",
    "helpdesk_customer_returns": "customer days",
    "payments_get_order": "order_id",
    "payments_find_orders": "query",
    "teamchat_get_approval": "approval_id",
}
WRITE_FIELDS = {
    "helpdesk_reply": "ticket_id text",
    "helpdesk_set_status": "ticket_id status",
    "payments_refund": "order_id line_id amount reason",
    "payments_credit": "order_id line_id amount reason customer",
    "payments_replacement": "order_id line_id",
    "payments_exchange": "order_id line_id sku",
    "payments_label": "order_id line_id free",
    "teamchat_request_approval": "subject amount reason channel",
}


def check_app_catalog(tools):
    """Structural preflight only. Runtime still validates each complete payload."""
    for name, fields in (READ_FIELDS | WRITE_FIELDS).items():
        tool = tools.get(name, {})
        schema = tool.get("inputSchema", tool.get("input_schema", {}))
        supplied = set(fields.split())
        if name in WRITE_FIELDS:
            supplied.add("idempotency_key")
        if not set(schema.get("required", [])) <= supplied <= set(
            schema.get("properties", {})
        ):
            raise ValueError(f"Incompatible World arguments for {name}")


class WorldServices:
    def __init__(self, client: WorldClient):
        self.client = client
        self.tools = {}

    async def initialize(self):
        tools = await self.client.list_tools()

        self.tools = {tool["name"]: tool for tool in tools}

        return self.tools

    def schema(self, name: str):
        if name not in self.tools:
            raise ValueError(f"Unknown World service: {name}")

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
                raise ValueError("Mutation requires an idempotency key")

            if "idempotency_key" not in schema.get("properties", {}):
                raise ValueError("Service does not expose idempotency protection")

            arguments["idempotency_key"] = operation_key

        validate(
            instance=arguments,
            schema=schema,
        )

        for attempt in range(3):
            try:
                if mutation and (guard := mutation_guard.get()) is not None:
                    guard()
                with stage("world", name):
                    result = await self.client.call_tool(name, arguments.copy())
                    if isinstance(result, dict) and "ok" in result:
                        unwrap_response(result)
                    return result
            except ServiceResponseError as exc:
                # A read has no side effect. Run 2 saw transient envelope
                # errors on helpdesk reads that the code list did not cover.
                if (mutation and not exc.retryable) or attempt == 2:
                    raise
                await asyncio.sleep(0.5 * (2**attempt))
            except (
                httpx.HTTPError,
                httpx2.HTTPError,
                MCPError,
                ExceptionGroup,
                anyio.EndOfStream,
                anyio.ClosedResourceError,
                anyio.BrokenResourceError,
                WorldToolError,
                TimeoutError,
                ConnectionError,
            ) as exc:
                if isinstance(exc, WorldToolError) and exc.code == "exceeds_remaining":
                    raise
                # After a lost replacement response, a later stock error
                # cannot prove the first send failed. Let the durable job
                # retry so it knows this operation has already been tried.
                if attempt == 2 or (mutation and name in ("payments_replacement", "payments_exchange")):
                    raise

                await asyncio.sleep(0.5 * (2**attempt))

    def describe_services(self):
        return json.dumps(
            self.tools,
            indent=2,
            ensure_ascii=False,
        )
