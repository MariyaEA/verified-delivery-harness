"""NVIDIA API Catalog provider: a separate OpenAI-compatible provider.

The provider code and its httpx client are real; only the network is replaced
by httpx.MockTransport (MOCK EXTERNAL SERVICE). No external calls are made.
"""

from __future__ import annotations

import json

import httpx
import pytest
from test_openrouter import Mock, completion, router

from verified_delivery_harness.generic import builder
from verified_delivery_harness.generic.models import (
    NvidiaProvider,
    allowed_providers,
    make_provider,
    sanitize,
)
from verified_delivery_harness.generic.planning import PlanEnvelope

KEY = "nvapi-test-key-not-secret-000000000000000000"
OR_KEY = "test-openrouter-key-not-secret-0003"


@pytest.fixture
def nvidia_env(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)
    monkeypatch.setenv("NVIDIA_BASE_URL", "https://nvidia.test/v1")
    monkeypatch.delenv("NVIDIA_MODEL_OPTIONS", raising=False)
    monkeypatch.delenv("HARNESS_MODEL_PROVIDERS", raising=False)


def provider(mock):
    return NvidiaProvider(transport=httpx.MockTransport(mock))


def free(content, finish="stop"):
    """NVIDIA free-tier answers carry token counts but no cost."""
    body = completion(content, finish=finish)
    body["usage"].pop("cost")
    return body


@pytest.mark.asyncio
async def test_request_is_strict_json_schema_with_its_own_key_and_options(nvidia_env, monkeypatch):
    monkeypatch.setenv("NVIDIA_MODEL_OPTIONS", json.dumps({"vendor/m": {
        "max_tokens": 12000, "chat_template_kwargs": {"enable_thinking": False}, "temperature": 2}}))
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    mock = Mock((200, free('{"plan": {}}')))
    _text, usage = await provider(mock).generate("vendor/m", "system", {"untrusted": "x"}, PlanEnvelope)
    request = mock.requests[0]
    body = json.loads(request.content)
    assert request.url == "https://nvidia.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode() and OR_KEY not in str(request.headers)
    sent = body["response_format"]["json_schema"]["schema"]
    assert list(sent["properties"]) == ["plan"] and sent["additionalProperties"] is False
    assert body["max_tokens"] == 12000 and "provider" not in body  # no OpenRouter routing fields
    assert body["chat_template_kwargs"] == {"enable_thinking": False}  # reasoning off, per model
    assert "temperature" not in body  # only the documented option is forwarded
    assert usage == {"input_tokens": 1200, "output_tokens": 80}  # no cost reported: not invented


@pytest.mark.asyncio
async def test_free_calls_are_attributed_uncapped_and_cost_unavailable(nvidia_env, tmp_path):
    mock = Mock((200, free('{"plan": {}}')))
    r, _ = router(tmp_path, {"nvidia": provider(mock)}, {"planning": "nvidia:vendor/m"}, max_usd=0.01)
    assert (await r.call("planning", "plan", {}, PlanEnvelope, {"order_id": "o"})).plan_json == "{}"
    row = r.ledger.entries()[0]
    assert (row["provider"], row["model"], row["outcome"]) == ("nvidia", "vendor/m", "ok")
    assert row["cost_usd"] is None and row["cost_source"] == "unavailable" and row["budget_usd"] is None
    assert row["input_tokens"] == 1200 and r.budget.calls == 1


@pytest.mark.asyncio
async def test_transient_errors_retry_boundedly_then_fall_back(nvidia_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL_TRANSIENT_RETRIES", "1")
    mock = Mock((503, {"status": 503}), (503, {"status": 503}))
    backup = Mock((200, free('{"plan": {}}')))
    providers = {"nvidia": provider(mock), "gemini": NvidiaProvider(transport=httpx.MockTransport(backup))}
    r, sleeps = router(tmp_path, providers, {"planning": "nvidia:vendor/m,gemini:helium"}, max_usd=None)
    assert (await r.call("planning", "plan", {}, PlanEnvelope, {})).plan_json == "{}"
    assert len(mock.requests) == 2 and len(sleeps) == 1, "one bounded retry, then the fallback"
    assert [(e["provider"], e["outcome"]) for e in r.ledger.entries()] == [
        ("nvidia", "provider_error:503"), ("nvidia", "provider_error:503"), ("gemini", "ok")]


@pytest.mark.asyncio
async def test_permanent_errors_and_truncation_never_parse(nvidia_env, tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL_MAX_OUTPUT_CAP", "16000")
    mock = Mock((400, {"status": 400, "detail": "DEGRADED function cannot be invoked"}))
    r, sleeps = router(tmp_path, {"nvidia": provider(mock)}, {"planning": "nvidia:m"}, max_usd=None)
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert len(mock.requests) == 1 and sleeps == []
    cut = Mock((200, free('{"plan_json": "{', finish="length")))
    r2, _ = router(tmp_path / "t", {"nvidia": provider(cut)}, {"planning": "nvidia:m"}, max_usd=None)
    assert await r2.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert [e["outcome"] for e in r2.ledger.entries()] == ["truncated"]  # 16000 is already the cap


def test_provider_allow_list_and_credential_isolation(nvidia_env, monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL_PROVIDERS", "nvidia")
    assert allowed_providers() == {"nvidia"}
    monkeypatch.setenv("OPENROUTER_API_KEY", OR_KEY)
    assert make_provider("openrouter") is None  # a paid key present is never used
    assert isinstance(make_provider("nvidia"), NvidiaProvider)
    assert make_provider("nvidia", 300).max_output("x") == 300  # runtime calls stay small
    monkeypatch.delenv("NVIDIA_API_KEY")
    assert make_provider("nvidia") is None


def test_key_is_redacted_and_scanned(nvidia_env):
    assert KEY not in sanitize(f"error near {KEY} in output")
    assert KEY in builder.secret_values()


@pytest.mark.asyncio
async def test_json_text_fields_are_requested_natively_and_reencoded(nvidia_env):
    """Mid-size models mis-escape long double-encoded strings: *_json fields
    are requested as native arrays or objects and re-encoded before the
    harness validates the envelope and its semantics as before."""
    from verified_delivery_harness.generic.analysis import AnalysisEnvelope

    native = {"requirements": [{"id": "REQ-1", "text": "Refund within 7 days."}],
              "decisions": [], "examples": [{"id": "EX-1", "requirement_ids": ["REQ-1"]}]}
    mock = Mock((200, free(json.dumps(native))), (200, free('{"plan": {"rules": []}}')))
    p = provider(mock)
    text, _ = await p.generate("vendor/m", "system", {}, AnalysisEnvelope)
    sent = json.loads(mock.requests[0].content)["response_format"]["json_schema"]["schema"]
    assert sent["properties"]["examples"] == {"type": "array", "items": {"type": "object"}}
    assert sent["required"] == ["decisions", "examples", "requirements"]
    envelope = AnalysisEnvelope.model_validate_json(text)
    assert json.loads(envelope.examples_json) == native["examples"]
    text, _ = await p.generate("vendor/m", "system", {}, PlanEnvelope)
    assert json.loads(json.loads(text)["plan_json"]) == {"rules": []}


@pytest.mark.asyncio
async def test_missing_or_misshaped_native_field_is_invalid_not_defaulted(nvidia_env, tmp_path):
    from verified_delivery_harness.generic.analysis import AnalysisEnvelope

    mock = Mock((200, free('{"requirements": [], "decisions": []}')),
                (200, free('{"requirements": [], "decisions": [], "examples": "[]"}')))
    r, _ = router(tmp_path, {"nvidia": provider(mock)}, {"analysis": "nvidia:vendor/m"}, max_usd=None)
    assert await r.call("analysis", "refine", {}, AnalysisEnvelope, {}) is None
    assert await r.call("analysis", "refine", {}, AnalysisEnvelope, {}) is None
    assert [e["outcome"] for e in r.ledger.entries()] == ["invalid_output", "invalid_output"]


@pytest.mark.asyncio
async def test_native_json_can_be_turned_off_per_model(nvidia_env, monkeypatch):
    monkeypatch.setenv("NVIDIA_MODEL_OPTIONS", json.dumps({"vendor/m": {"native_json": False}}))
    mock = Mock((200, free('{"plan_json": "{}"}')))
    text, _ = await provider(mock).generate("vendor/m", "system", {}, PlanEnvelope)
    assert json.loads(mock.requests[0].content)["response_format"]["json_schema"]["strict"] is True
    assert json.loads(text) == {"plan_json": "{}"}


def test_plan_is_requested_with_the_mold_rule_and_approval_schema(nvidia_env):
    body = provider(Mock()).body("vendor/m", "system", {}, PlanEnvelope)
    sent = body["response_format"]["json_schema"]["schema"]
    plan = sent["properties"]["plan"]
    assert plan["required"] == ["rules"] and "approvals" in plan["properties"]
    assert "Rule" in sent["$defs"] and "Approvals" in sent["$defs"]
    assert all(ref.startswith("#/$defs/") for ref in __import__("re").findall(r'"\$ref": "([^"]+)"', json.dumps(sent)))
