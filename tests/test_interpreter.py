from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from google.genai import errors

from verified_delivery_harness.interpreter import Interpreter


@pytest.fixture
def interpreter():
    instance = Interpreter.__new__(Interpreter)

    instance.models = [
        "primary-model",
        "fallback-model",
    ]

    instance.last_model = None

    instance.client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock()
        )
    )

    return instance


def valid_response():
    return SimpleNamespace(
        text='{"requested_action": "refund"}'
    )


@pytest.mark.asyncio
async def test_primary_model(interpreter):
    interpreter.client.models.generate_content.return_value = (
        valid_response()
    )

    result = await interpreter.interpret({})

    assert result.requested_action == "refund"
    assert interpreter.last_model == "primary-model"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [404, 429, 503])
async def test_model_fallback(interpreter, code):
    interpreter.client.models.generate_content.side_effect = [
        errors.APIError(code, {
            "error": {
                "code": code,
                "message": "Model unavailable",
            }
        }),
        valid_response(),
    ]

    result = await interpreter.interpret({})

    assert result.requested_action == "refund"
    assert interpreter.last_model == "fallback-model"


@pytest.mark.asyncio
async def test_invalid_json_fallback(interpreter):
    interpreter.client.models.generate_content.side_effect = [
        SimpleNamespace(text="invalid json"),
        valid_response(),
    ]

    result = await interpreter.interpret({})

    assert result.requested_action == "refund"
    assert interpreter.last_model == "fallback-model"


@pytest.mark.asyncio
async def test_all_models_fail(interpreter):
    interpreter.client.models.generate_content.return_value = (
        SimpleNamespace(text="")
    )

    with pytest.raises(RuntimeError):
        await interpreter.interpret({})