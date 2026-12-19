import os
from typing import Any

import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

from verified_delivery_harness.contracts import (
    DeliveryResponse,
    DescribeResponse,
    OrderKind,
    OrderStatusResponse,
    SubmitOrderResponse,
    WorldConfig,
)
from verified_delivery_harness.middleware import SimHoursAuthMiddleware
from verified_delivery_harness.orchestrator import Orchestrator
from verified_delivery_harness.storage import Storage

from .attempt import check_order, database, directory, reserved_order
from .checks import check_status, is_check, submit_check
from .generic.router import TrafficRouter
from .generic.traffic import GenericTraffic
from .runtime import Runtime
from .traffic import Traffic

load_dotenv()

storage = Storage(str(database()))

def runtime_interpreter():
    from .generic.ledger import Ledger
    from .generic.models import RuntimeInterpreter

    return RuntimeInterpreter.from_env(ledger=Ledger(directory() / "ledger"))


traffic = TrafficRouter(
    storage,
    halden=Traffic(storage),
    generic=GenericTraffic(storage, interpreter=runtime_interpreter()),
)
runtime = Runtime(storage, traffic)
orchestrator = Orchestrator(storage)
mcp = MCPServer(
    name="Verified Delivery Harness",
    version="0.1.0",
    description="TRP2 Week 2 Factory contract v1",
)


@mcp.tool(structured_output=True)
def describe() -> DescribeResponse:
    """Return the identity and capabilities of the harness."""
    return DescribeResponse(
        contract_version="1",
        name="Verified Delivery Harness",
        version="0.1.0",
        repo_url=os.getenv("HARNESS_REPO_URL", ""),
        harnesses=[],
        models=[],
    )


@mcp.tool(structured_output=True)
async def submit_order(
    order_id: str,
    run_id: str,
    kind: OrderKind,
    client_name: str,
    request_text: str,
    world: WorldConfig,
    virtual_now: str,
    product_id: str | None = None,
    model_gateway: dict[str, Any] | None = None,
) -> SubmitOrderResponse:
    """Accept and persist a product or change order."""

    order = {
        "order_id": order_id,
        "run_id": run_id,
        "kind": kind,
        "client_name": client_name,
        "request_text": request_text,
        "world": world.model_dump(),
        "virtual_now": virtual_now,
        "product_id": product_id,
        "model_gateway": model_gateway,
    }

    if is_check(order):
        if product_id and storage.original(product=product_id):
            raise ValueError("Contract check cannot target a deployed product")
        return submit_check(order)
    check_order(storage, order)
    result = orchestrator.submit_order(order)
    if (
        result.accepted
        and os.getenv("ENABLE_ORDER_PROCESSING", "true").lower() == "true"
    ):
        runtime.schedule(order_id)
    return result


@mcp.tool(structured_output=True)
def order_status(order_id: str) -> OrderStatusResponse:
    """Return the current state of an order."""

    if reserved_order(order_id):
        return check_status(order_id)
    return orchestrator.order_status(order_id)


@mcp.tool(structured_output=True)
async def deliver(
    product_id: str,
    request_id: str,
    kind: str,
    virtual_now: str,
    payload: dict[str, Any],
) -> DeliveryResponse:
    """Route a request to a deployed product."""

    return DeliveryResponse.model_validate(
        await traffic.deliver(product_id, request_id, kind, virtual_now, payload)
    )


registration_secret = os.getenv("SIMHOURS_REGISTRATION_SECRET", "")

if not registration_secret:
    raise RuntimeError("SIMHOURS_REGISTRATION_SECRET is required")

mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    json_response=True,
    stateless_http=True,
)

app = SimHoursAuthMiddleware(
    app=mcp_app,
    secret=registration_secret,
    max_age_seconds=int(os.getenv("SIGNATURE_MAX_AGE_SECONDS", "300")),
)


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
    )
