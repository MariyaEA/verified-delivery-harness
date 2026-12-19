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


# ---- captured live at 17:16 UTC: ConnectError <- EndOfStream <- SSLEOFError --------

def test_tls_termination_is_transient_but_certificate_failure_is_not():
    import ssl

    import anyio
    import httpcore

    eof = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
    connect = httpcore.ConnectError("x")
    connect.__cause__ = anyio.EndOfStream()
    connect.__cause__.__context__ = eof
    assert diagnostics.is_transient(group(connect))
    bad_cert = httpcore.ConnectError("x")
    bad_cert.__cause__ = ssl.SSLCertVerificationError(1, "certificate verify failed")
    assert not diagnostics.is_transient(group(bad_cert))
    assert not diagnostics.is_transient(group(ssl.SSLError(1, "wrong version")))


@pytest.mark.asyncio
async def test_discovery_does_not_count_a_question_whose_connection_failed_before_sending(tmp_path, monkeypatch):
    import httpcore

    from verified_delivery_harness.generic import discovery as disc

    class Client:
        def __init__(self):
            self.calls = 0

        async def call_tool(self, name, args):
            self.calls += 1
            if self.calls == 1:
                raise group(httpcore.ConnectError("x"))
            return {"reply": "Refunds within 7 days."}

    monkeypatch.setenv("HARNESS_WORLD_RETRY_BACKOFF_S", "0")
    client = Client()
    d = disc.GenericDiscovery(client, tmp_path, "c")
    await d.interview([{"persona": "aoife", "question": "q", "topic": "t", "expects": "text"}])
    rec = d.records()[0]
    assert rec["reply"] == "Refunds within 7 days." and rec["calls"] == 1 and client.calls == 2
    assert d.budget.used == 1, "a connection refused before sending is not a question the World received"
    assert d.unsent == 1


@pytest.mark.asyncio
async def test_setup_reads_retry_transient_but_not_permanent():
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise group(httpx.ConnectError("x"))
        return "ok"

    assert await diagnostics.retry_transient(flaky, backoff=0) == "ok" and len(calls) == 3
    calls.clear()

    async def denied():
        calls.append(1)
        raise group(status_error(401))

    with pytest.raises(BaseExceptionGroup):
        await diagnostics.retry_transient(denied, backoff=0)
    assert len(calls) == 1
