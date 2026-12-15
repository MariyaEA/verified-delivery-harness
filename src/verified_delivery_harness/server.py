
import os

import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from verified_delivery_harness.middleware import SimHoursAuthMiddleware
from verified_delivery_harness.contracts import DescribeResponse
from typing import Any

from verified_delivery_harness.contracts import (
    WorldConfig,
    OrderKind,
    SubmitOrderResponse,
    OrderStatusResponse,
    DeliveryResponse,
)
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.orchestrator import Orchestrator

load_dotenv()

storage = Storage(
    os.getenv("DATABASE_PATH", "data/harness.sqlite3")
)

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
def submit_order(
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

    return orchestrator.submit_order(order)


@mcp.tool(structured_output=True)
def order_status(order_id: str) -> OrderStatusResponse:
    """Return the current state of an order."""

    return orchestrator.order_status(order_id)


@mcp.tool(structured_output=True)
def deliver(
    product_id: str,
    request_id: str,
    kind: str,
    virtual_now: str,
    payload: dict[str, Any],
) -> DeliveryResponse:
    """Route a request to a deployed product."""

    existing = storage.get_delivery(
        product_id, request_id
    )

    if existing is not None:
        return DeliveryResponse.model_validate(existing)

    response = DeliveryResponse(
        request_id=request_id,
        status="rejected",
        served_by_version="",
        summary="No deployed application available",
    )

    storage.save_delivery(
        product_id,
        request_id,
        response.model_dump(),
    )

    saved = storage.get_delivery(product_id, request_id)

    return DeliveryResponse.model_validate(saved)


registration_secret = os.getenv(
    "SIMHOURS_REGISTRATION_SECRET", ""
)

if not registration_secret:
    raise RuntimeError(
        "SIMHOURS_REGISTRATION_SECRET is required"
    )

mcp_app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    json_response=True,
    stateless_http=True,
)

app = SimHoursAuthMiddleware(
    app=mcp_app,
    secret=registration_secret,
    max_age_seconds=int(
        os.getenv("SIGNATURE_MAX_AGE_SECONDS", "300")
    ),
)


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("PORT", "8000")),
    )
