import pytest

from verified_delivery_harness.services import (
    ServiceResponseError,
    unwrap_response,
)


def test_successful_response():
    result = {
        "ok": True,
        "data": {
            "status": "ok",
            "replayed": False,
            "response": {"amount": 17200},
        },
        "error": None,
    }

    assert unwrap_response(result) == {"amount": 17200}


def test_replayed_response():
    result = {
        "ok": True,
        "data": {
            "status": "ok",
            "replayed": True,
            "response": {"amount": 17200},
        },
    }

    assert unwrap_response(result) == {"amount": 17200}


def test_service_unavailable():
    with pytest.raises(ServiceResponseError) as exc:
        unwrap_response({
            "ok": False,
            "error": {"code": "503"},
        })

    assert exc.value.retryable is True


def test_refund_refused():
    with pytest.raises(ServiceResponseError) as exc:
        unwrap_response({
            "ok": False,
            "error": {"code": "exceeds_remaining"},
        })

    assert exc.value.retryable is False


@pytest.mark.parametrize("result", [
    None,
    [],
    {},
    {"ok": True},
    {"ok": True, "data": {"status": "ok"}},
])
def test_invalid_response(result):
    with pytest.raises(ServiceResponseError):
        unwrap_response(result)