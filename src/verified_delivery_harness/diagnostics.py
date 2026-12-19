"""Allowlisted diagnostics only. Never serialize request data or exception repr."""

import json
import logging
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_trace = ContextVar("attempt_trace", default=None)
TOOLS = {
    "helpdesk_get_ticket",
    "helpdesk_customer_returns",
    "helpdesk_reply",
    "helpdesk_note",
    "helpdesk_set_status",
    "payments_get_order",
    "payments_find_orders",
    "payments_refund",
    "payments_credit",
    "payments_label",
    "payments_exchange",
    "payments_replacement",
    "teamchat_request_approval",
    "teamchat_get_approval",
    "policy_read",
}
MESSAGES = {
    "Unreviewed amendment to unchanged base policy",
    "Policy change needs review",
    "Base release missing",
    "Base policy needs review",
    "Live Relay unavailable",
    "Release already exists",
    "Change notification failed",
    "Invalid line collection",
    "Line identity mismatch",
    "Invalid line",
    "Mismatched ticket",
    "Invalid history",
    "Unknown kit composition",
    "Invalid count or cents",
    "Missing policy flag",
    "Inconsistent balance",
    "Missing identifier",
    "Ticket unavailable",
    "Duplicate lines",
    "World tool returned an error",
    "Invalid ticket text",
    "Unverified approval",
    "Interview unavailable",
    "Invalid business rules",
    "Unknown approval",
    "Approval busy",
    "Approval collision",
    "Balance changed during approval",
    "Invalid World object",
    "Missing shipping line",
    "Conflicting effect",
    "Gemini unavailable",
    "Attempted to exit cancel scope in a different task than it was entered in",
    # Generic pipeline gates (static text only).
    "Product tests failed",
    "Examiner checks failed",
    "A planted defect was not detected",
    "Release differs from the examined build",
    "Release digest mismatch",
    "Release does not match the live app catalog",
    "Release health probe failed",
    "Release not active",
    "Release not published",
    "Change states no decision the product reads",
    "Changed decisions are not read by any rule",
    "Change requirements have no rule",
    "Unexpected client",
    "Independent cross-check disagrees with the mold",
    "Change active but not reported live",
    "Automatic repair timed out",
    "Requirement without an executable example",
    "Independent cross-check unavailable",
}
CODES = {
    "503",
    "service_unavailable",
    "out_of_stock",
    "exceeds_remaining",
    "invalid_response",
    "invalid_result",
    "missing_data",
    "missing_response",
    "temporarily_unavailable",
    "ticket_merged",
}


def describe_error(exc, seen=None):
    seen = set() if seen is None else seen
    if id(exc) in seen:
        return {"type": type(exc).__name__, "message": "already recorded"}
    seen = seen | {id(exc)}
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__):
        frames.append(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}")
    message = "details withheld"
    if isinstance(exc, TimeoutError):
        message = "operation timed out"
    elif (
        isinstance(exc, KeyError)
        and exc.args
        and exc.args[0]
        in (
            "customer",
            "paid",
            "remaining",
            "refunded",
            "credited",
            "gift",
            "dispute_open",
            "final_sale",
            "count",
            "text",
            "status",
            "line_id",
            "delivered_on",
            "list_price",
            "lines",
            "approval_id",
            "subject",
            "amount",
            "decision",
        )
    ):
        message = "missing field " + exc.args[0]
    elif getattr(exc, "code", None) in tuple(CODES):
        message = exc.code
    elif exc.args and isinstance(exc.args[0], str) and exc.args[0] in MESSAGES:
        message = exc.args[0]
    result = {"type": type(exc).__name__, "message": message, "locations": frames}
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        result["http_status"] = status  # a number only; never the body or URL
    code = getattr(getattr(exc, "error", None), "code", None)
    if isinstance(code, int):
        result["mcp_code"] = code
    if isinstance(exc, BaseExceptionGroup):
        result["children"] = [describe_error(e, seen) for e in exc.exceptions]
    if exc.__cause__ is not None:
        result["cause"] = describe_error(exc.__cause__, seen)
    return result


def warn(stage_name, exc):
    logging.getLogger("halden").warning(
        "%s %s", stage_name, json.dumps(describe_error(exc))
    )


@contextmanager
def capture():
    events = []
    token = _trace.set(events)
    try:
        yield events
    finally:
        _trace.reset(token)


def note(name, **fields):
    """Add an allowlisted, value-free event to the current attempt trace."""
    if (events := _trace.get()) is not None:
        events.append({"stage": name, "tool": None, **fields})


@contextmanager
def stage(name, tool=None):
    started = time.perf_counter()
    event = {"stage": name, "tool": tool if tool in TOOLS else None}
    try:
        yield
    except BaseException as exc:
        event["error"] = describe_error(exc)
        raise
    finally:
        event["ms"] = round((time.perf_counter() - started) * 1000, 3)
        if (events := _trace.get()) is not None:
            events.append(event)


TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}
MCP_REQUEST_TIMEOUT = -32001  # the MCP SDK's REQUEST_TIMEOUT: the peer did not answer in time


def leaves(exc):
    """The innermost errors of nested exception groups and causes."""
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for e in exc.exceptions for leaf in leaves(e)]
    if exc.__cause__ is not None and not getattr(exc, "response", None):
        return leaves(exc.__cause__) or [exc]
    return [exc]


def _chain(exc, limit=8):
    out = []
    while exc is not None and len(out) < limit:
        out.append(exc)
        exc = exc.__cause__ or exc.__context__
    return out


def is_transient(exc):
    """True only when every innermost error is a connection failure or
    unexpected termination (httpx or httpcore network errors, a TLS EOF, an
    ended stream), a timeout (including an MCP request timeout) or a
    retryable HTTP status. Certificate validation, authentication (401, 403),
    bad requests and anything unrecognised are permanent."""
    import ssl

    import anyio
    import httpcore
    import httpx

    network = (httpx.TransportError, httpcore.NetworkError, httpcore.TimeoutException, TimeoutError,
               ConnectionError, ssl.SSLEOFError, anyio.EndOfStream, anyio.BrokenResourceError)
    found = leaves(exc)
    for leaf in found:
        chain = _chain(leaf)
        if any(isinstance(e, ssl.SSLCertVerificationError) for e in chain):
            return False
        status = getattr(getattr(leaf, "response", None), "status_code", None)
        code = getattr(getattr(leaf, "error", None), "code", None)
        if isinstance(status, int):
            if status not in TRANSIENT_STATUS:
                return False
        elif code == MCP_REQUEST_TIMEOUT:
            continue
        elif not any(isinstance(e, network) for e in chain):
            return False
    return bool(found)


def not_sent(exc):
    """True when every innermost error shows the request never reached the
    server: the connection or TLS handshake failed before anything was sent.
    A timeout or a cut stream after connecting may have been received, so
    it is not "not sent" (honest accounting of counted World calls)."""
    import ssl

    import httpcore
    import httpx

    before = (httpx.ConnectError, httpx.ConnectTimeout, httpcore.ConnectError, httpcore.ConnectTimeout,
              ConnectionRefusedError)
    found = leaves(exc)
    if not found:
        return False
    for leaf in found:
        chain = _chain(leaf)
        if any(isinstance(e, ssl.SSLCertVerificationError) for e in chain):
            return False
        if not any(isinstance(e, before) for e in chain):
            return False
    return True


async def retry_transient(call, attempts=4, backoff=1.0):
    """Await call() again, with exponential backoff, only on transient errors."""
    import asyncio

    for n in range(attempts):
        try:
            return await call()
        except Exception as exc:
            if n == attempts - 1 or not is_transient(exc):
                raise
            await asyncio.sleep(backoff * 2 ** n)
    raise AssertionError("unreachable")
