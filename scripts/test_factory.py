
import hashlib
import hmac
import json
import os
import time
import uuid

import httpx
from dotenv import load_dotenv

load_dotenv()

SECRET = os.environ["SIMHOURS_REGISTRATION_SECRET"]
URL = "http://127.0.0.1:8000/mcp"


def rpc(method, params=None):
    body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": params or {},
    }).encode()

    timestamp = str(int(time.time()))

    signature = hmac.new(
        SECRET.encode(),
        timestamp.encode() + b"." + body,
        hashlib.sha256,
    ).hexdigest()

    response = httpx.post(
        URL,
        content=body,
        headers={
            "Authorization": f"Bearer {SECRET}",
            "X-SimHours-Signature": (
                f"t={timestamp},v1={signature}"
            ),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        timeout=10,
    )

    response.raise_for_status()

    data = response.json()

    assert "error" not in data, data

    return data["result"]


def call_tool(name, arguments=None):
    result = rpc("tools/call", {
        "name": name,
        "arguments": arguments or {},
    })

    assert not result.get("isError"), result

    return result["structuredContent"]


def main():
    # 1. Verify authentication is enforced.
    unauthorized = httpx.post(
        URL,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
        },
    )

    assert unauthorized.status_code == 401
    print("PASS: Unauthorized request rejected")

    # 2. Verify all four tools are registered.
    tools = rpc("tools/list")["tools"]
    names = {tool["name"] for tool in tools}

    assert {
        "describe",
        "submit_order",
        "order_status",
        "deliver",
    }.issubset(names)

    print("PASS: All four Factory tools registered")

    # 3. Verify harness identity.
    description = call_tool("describe")

    assert description["contract_version"] == "1"
    print("PASS: describe")

    # 4. Submit a synthetic local order.
    suffix = uuid.uuid4().hex[:8]

    order = {
        "order_id": f"local-order-{suffix}",
        "run_id": f"local-run-{suffix}",
        "kind": "new_product",
        "client_name": "Local Test Client",
        "request_text": "Build a test application",
        "virtual_now": "2026-12-15T07:00:00Z",
        "world": {
            "mcp_url": "https://example.invalid/mcp",
            "factory_token": "fake-factory-token",
            "app_token": "fake-app-token",
            "expires_at": "2026-12-16T00:00:00Z",
        },
    }

    first = call_tool("submit_order", order)

    assert first["accepted"] is True
    product_id = first["product_id"]

    print("PASS: submit_order")
    print("Product ID:", product_id)

    # 5. Retry the same order.
    second = call_tool("submit_order", order)

    assert second["product_id"] == product_id
    print("PASS: Duplicate order preserves product ID")

    # 6. Check the persisted order status.
    status = call_tool("order_status", {
        "order_id": order["order_id"],
    })

    assert status["state"] == "queued"
    print("PASS: order_status")

    # 7. Verify safe rejection before deployment.
    delivery = {
        "product_id": product_id,
        "request_id": f"request-{suffix}",
        "kind": "ticket.created",
        "virtual_now": order["virtual_now"],
        "payload": {
            "ticket_id": "local-ticket-001",
        },
    }

    result = call_tool("deliver", delivery)

    assert result["status"] == "rejected"
    assert result["request_id"] == delivery["request_id"]

    print("PASS: Undeployed product safely rejects delivery")

    # 8. Retry the same delivery.
    repeated = call_tool("deliver", delivery)

    assert repeated == result

    print("PASS: Duplicate delivery preserves response")

    print("\nAll 8 local Factory smoke checks passed.")


if __name__ == "__main__":
    main()
