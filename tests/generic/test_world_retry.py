"""Attempt three (larkspur-final-3): app list_tools failed with a nested
ExceptionGroup and was not retried. Transient failures are retried a bounded
number of times; authentication and other permanent errors stop at once."""

import httpx
import pytest
from mcp.shared.exceptions import MCPError

from verified_delivery_harness import diagnostics
from verified_delivery_harness.generic import pipeline as pipeline_mod


def status_error(code):
    request = httpx.Request("POST", "https://world.invalid/mcp")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(code, request=request))


def group(*errors):
    return ExceptionGroup("unhandled errors in a TaskGroup", [ExceptionGroup("inner", list(errors))])


@pytest.mark.parametrize("exc,transient", [
    (group(httpx.ConnectError("refused")), True),
    (group(status_error(503)), True),
    (group(status_error(429)), True),
    (group(TimeoutError()), True),
    (group(status_error(401)), False),
    (group(status_error(403)), False),
    (group(status_error(400)), False),
    (group(ValueError("schema")), False),
    (group(httpx.ConnectError("x"), status_error(401)), False),
    # Captured live in attempt three: list_tools -> MCPError -32001 after ~43 s.
    (group(MCPError(code=-32001, message="Request 'tools/list' timed out")), True),
    (group(MCPError(code=-32601, message="Method not found")), False),
    (group(MCPError(code=-32602, message="Invalid params")), False),
])
def test_transient_classification(exc, transient):
    assert diagnostics.is_transient(exc) is transient


def test_nested_error_records_status_without_details():
    d = diagnostics.describe_error(group(status_error(503)))
    leaf = d["children"][0]["children"][0]
    assert leaf["http_status"] == 503 and "world.invalid" not in str(d)


class Flaky:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    async def list_tools(self):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return [{"name": "helpdesk_get_ticket"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,ok,calls", [
    ([group(httpx.ConnectError("x")), group(status_error(503))], True, 3),
    ([group(status_error(401))], False, 1),
    ([group(httpx.ConnectError("x"))] * 4, False, 4),
])
async def test_app_tools_retry_is_bounded_and_classified(monkeypatch, errors, ok, calls):
    client = Flaky(errors)
    monkeypatch.setattr(pipeline_mod, "WorldClient", lambda url, token: client)
    p = pipeline_mod.GenericPipeline.__new__(pipeline_mod.GenericPipeline)
    order = {"world": {"mcp_url": "https://world.invalid/mcp", "app_token": "t"}}
    if ok:
        assert await p._app_tools(order, backoff=0) == [{"name": "helpdesk_get_ticket"}]
    else:
        with pytest.raises(BaseExceptionGroup):
            await p._app_tools(order, backoff=0)
    assert client.calls == calls
