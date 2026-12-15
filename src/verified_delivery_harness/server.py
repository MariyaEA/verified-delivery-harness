
import os

import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from verified_delivery_harness.middleware import SimHoursAuthMiddleware
from verified_delivery_harness.contracts import DescribeResponse

load_dotenv()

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
