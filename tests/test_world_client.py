
from types import SimpleNamespace

import pytest

from verified_delivery_harness.world_client import (
    WorldClient,
    WorldToolError,
)


def test_structured_response():
    result = SimpleNamespace(
        isError=False,
        structuredContent={"status": "success"},
    )

    assert WorldClient.parse_result(result) == {
        "status": "success"
    }


def test_json_text_response():
    result = SimpleNamespace(
        isError=False,
        structuredContent=None,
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
        isError=False,
        structuredContent=None,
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
        isError=True,
        structuredContent=None,
        content=[],
    )

    with pytest.raises(WorldToolError):
        WorldClient.parse_result(result)


def test_empty_structured_response():
    result = SimpleNamespace(
        isError=False,
        structuredContent={},
    )

    assert WorldClient.parse_result(result) == {}
