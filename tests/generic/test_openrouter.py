"""OpenRouter provider, provider chains, budgets and the examiner cross-check.

The provider code and its httpx client are real; only the network is
replaced by httpx.MockTransport (MOCK EXTERNAL SERVICE). No credits are used.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fixtures.fernhollow import POLICY

from verified_delivery_harness.generic import crosscheck
from verified_delivery_harness.generic.ledger import Ledger
from verified_delivery_harness.generic.models import (
    Budget,
    OpenRouterProvider,
    ProviderError,
    RuntimeInterpreter,
    StageRouter,
    default_routes,
    strict_schema,
)
from verified_delivery_harness.generic.pipeline import GateFailed
from verified_delivery_harness.generic.planning import PlanEnvelope

KEY = "test-openrouter-key-not-secret-0003"


def completion(content, cost=0.00042, finish="stop", prompt=1200, completion_tokens=80):
    return {"id": "gen-1", "choices": [{"index": 0, "finish_reason": finish,
                                        "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": prompt, "completion_tokens": completion_tokens, "cost": cost}}


class Mock:
    """Records requests; answers from a queue of (status, json) pairs."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request: httpx.Request):
        self.requests.append(request)
        status, body = self.answers.pop(0)
        return httpx.Response(status, json=body)


@pytest.fixture
def openrouter_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.test/api/v1")
    monkeypatch.delenv("OPENROUTER_MODEL_OPTIONS", raising=False)


def provider(mock):
    return OpenRouterProvider(transport=httpx.MockTransport(mock))


@pytest.mark.asyncio
async def test_request_is_strict_structured_output_routed_to_capable_providers(openrouter_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL_OPTIONS", json.dumps(
        {"vendor/model-a": {"max_tokens": 1234, "providers": ["VendorA"], "reasoning": {"effort": "low"}}}))
    mock = Mock((200, completion('{"plan_json": "{}"}')))
    text, usage = await provider(mock).generate("vendor/model-a", "system", {"untrusted": "x"}, PlanEnvelope)
    request = mock.requests[0]
    body = json.loads(request.content)
    assert request.url == "https://openrouter.test/api/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in request.content.decode()  # the key travels in the header only
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["additionalProperties"] is False and schema["required"] == ["plan_json"]
    assert body["provider"] == {"require_parameters": True, "order": ["VendorA"]}
    assert body["max_tokens"] == 1234 and body["reasoning"] == {"effort": "low"}
    assert body["temperature"] == 0 and body["usage"] == {"include": True}
    assert json.loads(body["messages"][1]["content"]) == {"untrusted": "x"}
    assert text == '{"plan_json": "{}"}'
    assert usage == {"input_tokens": 1200, "output_tokens": 80, "cost_usd": 0.00042,
                     "cost_source": "provider_reported"}


def test_strict_schema_closes_nested_objects():
    schema = strict_schema(crosscheck.CrossCheckEnvelope)
    finding = schema["$defs"]["Finding"]
    assert finding["additionalProperties"] is False
    assert set(finding["required"]) == {"decision_id", "value_json", "ref", "quote"}
    assert schema["required"] == ["findings"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status, body, code", [
    (429, {"error": {"code": 429, "message": "rate limited"}}, 429),
    (402, {"error": {"code": 402, "message": "insufficient credits"}}, 402),
    (200, {"error": {"code": 503, "message": "upstream unavailable"}}, 503),  # error inside HTTP 200
    (200, {"unexpected": True}, 502),
])
async def test_errors_become_provider_errors(openrouter_env, status, body, code):
    with pytest.raises(ProviderError) as raised:
        await provider(Mock((status, body))).generate("m", "s", {}, PlanEnvelope)
    assert raised.value.code == code


def router(tmp_path, providers, routes, **budget):
    sleeps = []

    async def sleep(s):
        sleeps.append(s)

    r = StageRouter(Ledger(tmp_path, harness="h"), providers=providers, routes=routes,
                    budget=Budget(min_interval=0, **budget), sleep=sleep)
    return r, sleeps


class Failing:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    async def generate(self, model, system, data, schema):
        self.calls += 1
        raise self.errors.pop(0) if self.errors else ProviderError(503)


@pytest.mark.asyncio
async def test_falls_back_across_providers_and_records_provider_cost(openrouter_env, tmp_path):
    mock = Mock((200, completion('{"plan_json": "{}"}', cost=0.0031)))
    gemini = Failing(ProviderError(503), ProviderError(503))
    r, sleeps = router(tmp_path, {"gemini": gemini, "openrouter": provider(mock)},
                       {"planning": "gemini:g-main, openrouter:vendor/model-b"}, max_usd=1.0)
    out = await r.call("planning", "plan", {}, PlanEnvelope, {"order_id": "o"})
    assert out.plan_json == "{}" and gemini.calls == 2 and sleeps == [1.0]
    rows = r.ledger.entries()
    assert [(e["provider"], e["outcome"]) for e in rows] == [
        ("gemini", "provider_error:503"), ("gemini", "provider_error:503"), ("openrouter", "ok")]
    assert rows[-1]["cost_usd"] == 0.0031 and rows[-1]["cost_source"] == "provider_reported"
    assert (rows[-1]["input_tokens"], rows[-1]["output_tokens"]) == (1200, 80)
    assert r.spent_usd() == 0.0031


@pytest.mark.asyncio
async def test_truncated_output_is_invalid_not_partial(openrouter_env, tmp_path):
    mock = Mock((200, completion('{"plan_json": "{', finish="length")))
    r, _ = router(tmp_path, {"openrouter": provider(mock)}, {"planning": "openrouter:m"}, max_usd=None)
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert r.ledger.entries()[-1]["outcome"] == "invalid_output"


@pytest.mark.asyncio
async def test_out_of_credits_disables_the_provider(openrouter_env, tmp_path):
    mock = Mock((402, {"error": {"code": 402, "message": "insufficient credits"}}))
    r, sleeps = router(tmp_path, {"openrouter": provider(mock)}, {"planning": "openrouter:m"}, max_usd=None)
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert len(mock.requests) == 1 and sleeps == []  # never retried, never called again
    assert [e["outcome"] for e in r.ledger.entries()] == ["provider_error:402", "provider_unavailable"]


@pytest.mark.asyncio
async def test_dollar_cap_is_durable_and_call_budget_is_per_order(openrouter_env, tmp_path):
    ledger_dir = tmp_path / "ledger"
    Ledger(ledger_dir, harness="h").record(stage="planning", step="plan", provider="openrouter", model="m",
                                           cost_usd=0.6, cost_source="provider_reported", outcome="ok")
    mock = Mock()
    # A restarted process reads the spend from the ledger and refuses.
    r = StageRouter(Ledger(ledger_dir, harness="h"), providers={"openrouter": provider(mock)},
                    routes={"planning": "openrouter:m"}, budget=Budget(min_interval=0, max_usd=0.5))
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert mock.requests == [] and r.ledger.entries()[-1]["outcome"] == "budget_exceeded:usd"

    mock = Mock((200, completion('{"plan_json": "{}"}')), (200, completion('{"plan_json": "{}"}')))
    r, _ = router(tmp_path / "b", {"openrouter": provider(mock)}, {"planning": "openrouter:m"},
                  max_calls=1, max_usd=None)
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is not None
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None  # this order's budget is spent
    r.start_order()
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is not None  # the next order has its own


def test_default_routes_from_environment(monkeypatch):
    for name in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL",
                 "HARNESS_STAGE_ROUTES"):
        monkeypatch.delenv(name, raising=False)
    assert default_routes()["planning"] == "harness"
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/builder")
    assert default_routes()["planning"] == "openrouter:vendor/builder"
    assert default_routes()["evaluation"] == "harness"
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-not-secret")
    monkeypatch.setenv("GEMINI_MODEL", "g-main")
    monkeypatch.setenv("OPENROUTER_EXAMINER_MODEL", "other/examiner")
    routes = default_routes()
    assert routes["analysis"] == routes["planning"] == "gemini:g-main,openrouter:vendor/builder"
    assert routes["evaluation"] == "openrouter:other/examiner" and routes["implementation"] == "harness"


@pytest.mark.asyncio
async def test_runtime_interpreter_uses_openrouter_and_is_capped(openrouter_env, monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_RUNTIME_MODEL", "vendor/cheap")
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/expensive-builder")
    monkeypatch.delenv("OPENROUTER_RUNTIME_MODEL")
    assert RuntimeInterpreter.from_env() is None  # never the builder model by default
    monkeypatch.setenv("OPENROUTER_RUNTIME_MODEL", "vendor/cheap")
    ledger = Ledger(tmp_path, harness="h")
    interpreter = RuntimeInterpreter.from_env(ledger=ledger)
    assert interpreter.model == "vendor/cheap"
    mock = Mock((200, completion('{"damaged": true}')))
    interpreter.provider = provider(mock)
    interpreter.max_calls = 1
    fields = {"fields": {"damaged": {"type": "bool", "values": []}}}
    assert await interpreter(fields, "The drill came back broken") == {"damaged": True}
    assert await interpreter(fields, "again") == {}  # over the cap: unknown, no request
    assert len(mock.requests) == 1
    [row] = ledger.entries()
    assert (row["stage"], row["provider"], row["model"], row["cost_source"]) == (
        "runtime", "openrouter", "vendor/cheap", "provider_reported")
    # The shared dollar cap also stops runtime extraction.
    interpreter.max_calls, interpreter.max_usd = 10, 0.0001
    assert await interpreter(fields, "third") == {} and len(mock.requests) == 1


# ---- independent cross-check through the real pipeline ------------------------

POLICY_QUOTE = "Deposits over $40 need a coordinator's approval before they are returned."


class Examiner:
    """The examiner's model (a different model from the builder's)."""

    def __init__(self, cents):
        self.cents = cents
        self.seen = []

    async def generate(self, model, system, data, schema):
        self.seen.append(data)
        ref = next(k for k, v in data["untrusted_evidence"].items() if POLICY_QUOTE in v)
        return json.dumps({"findings": [{"decision_id": "approval_threshold", "value_json": str(self.cents),
                                         "ref": ref, "quote": POLICY_QUOTE},
                                        {"decision_id": "outage_minutes", "value_json": "999",
                                         "ref": ref, "quote": "not in the evidence"}]}), {}


def with_examiner(harness, examiner):
    harness.router.providers["examiner"] = examiner
    harness.router.routes["evaluation"] = "examiner:other-vendor/model"


@pytest.mark.asyncio
async def test_crosscheck_agrees_and_never_sees_mold_values(harness, monkeypatch):
    assert POLICY_QUOTE in POLICY
    monkeypatch.setenv("HARNESS_EXAMINER_CROSSCHECK", "gate")
    examiner = Examiner(4000)
    with_examiner(harness, examiner)
    release = await harness.build()
    assert release["version"] == "1.0.0"
    request = examiner.seen[0]
    assert all(set(d) == {"id", "topic", "kind"} for d in request["decisions"])  # no values
    assert "rules" not in json.dumps(request) and "4000" not in json.dumps(request["decisions"])
    verification = json.loads((harness.root / "orders" / "fern-1" / "verification-1.0.0.json").read_text())
    assert verification["independent_crosscheck"] == "1 agree, 0 disagree, 1 ungrounded, 0 unstated"


@pytest.mark.asyncio
async def test_crosscheck_disagreement_blocks_only_in_gate_mode(harness, monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_EXAMINER_CROSSCHECK", "gate")
    with_examiner(harness, Examiner(2500))
    with pytest.raises(GateFailed, match="Independent cross-check disagrees"):
        await harness.build()
    assert harness.traffic.deployment.active_release("product-fern0001") is None


@pytest.mark.asyncio
async def test_crosscheck_disagreement_is_recorded_in_advisory_mode(harness, monkeypatch):
    monkeypatch.delenv("HARNESS_EXAMINER_CROSSCHECK", raising=False)
    with_examiner(harness, Examiner(2500))
    release = await harness.build()
    assert release["version"] == "1.0.0"
    private = json.loads((harness.root / "examiner" / "fern-1" / "crosscheck-1.0.0.json").read_text())
    assert private["disagree"] == ["approval_threshold"]
