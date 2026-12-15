
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, TextContent

from verified_delivery_harness.world_client import (
    WorldClient,
    WorldToolError,
)


def test_structured_response():
    result = SimpleNamespace(
        is_error=False,
        structured_content={"status": "success"},
    )

    assert WorldClient.parse_result(result) == {
        "status": "success"
    }


def test_json_text_response():
    result = SimpleNamespace(
        is_error=False,
        structured_content=None,
        content=[
            SimpleNamespace(
                type="text",
                text='{"ticket_id": "T-001"}',
            )
        ],
    )

    assert WorldClient.parse_result(result) == {
        "ticket_id": "T-001"
    }


def test_plain_text_response():
    result = SimpleNamespace(
        is_error=False,
        structured_content=None,
        content=[
            SimpleNamespace(
                type="text",
                text="Customer requested a refund",
            )
        ],
    )

    assert WorldClient.parse_result(result) == (
        "Customer requested a refund"
    )


def test_tool_error():
    result = SimpleNamespace(
        is_error=True,
        structured_content=None,
        content=[],
    )

    with pytest.raises(WorldToolError):
        WorldClient.parse_result(result)


def test_empty_structured_response():
    result = SimpleNamespace(
        is_error=False,
        structured_content={},
    )

    assert WorldClient.parse_result(result) == {}


def test_real_sdk_response():
    result = CallToolResult(
        content=[
            TextContent(
                type="text",
                text='{"status": "success"}',
            )
        ],
        structured_content={"status": "success"},
        is_error=False,
    )

    assert WorldClient.parse_result(result) == {
        "status": "success"
    }


def test_real_sdk_error():
    result = CallToolResult(
        content=[
            TextContent(
                type="text",
                text="Operation failed",
            )
        ],
        is_error=True,
    )

    with pytest.raises(WorldToolError):
        WorldClient.parse_result(result)
