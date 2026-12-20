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
    assert "temperature" not in body and "usage" not in body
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
async def test_truncated_output_is_never_parsed_and_is_retried_larger_once(openrouter_env, tmp_path, monkeypatch):
    """Attempt two's plan stopped at max_tokens. A truncated answer is charged,
    kept for diagnosis (sanitized, private), never parsed as partial JSON, and
    retried once on the same model with a larger limit up to the cap."""
    monkeypatch.setenv("HARNESS_MODEL_MAX_OUTPUT_CAP", "16000")
    truncated = completion('{"plan_json": "{ ' + KEY, finish="length", completion_tokens=8000)
    mock = Mock((200, truncated), (200, truncated))
    r, _ = router(tmp_path, {"openrouter": provider(mock)}, {"planning": "openrouter:m"}, max_usd=None)
    r.diagnostics = tmp_path / "diagnostics"
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert [e["outcome"] for e in r.ledger.entries()] == ["truncated", "truncated"]
    assert [json.loads(q.content)["max_tokens"] for q in mock.requests] == [8000, 16000]
    files = sorted((tmp_path / "diagnostics").glob("*.json"))
    assert len(files) == 2 and all(KEY not in f.read_text() and "[redacted]" in f.read_text() for f in files)
    assert all(e["cost_usd"] == 0.00042 for e in r.ledger.entries()), "truncated calls are still charged"


@pytest.mark.asyncio
async def test_truncation_retry_succeeds_on_the_same_model(openrouter_env, tmp_path):
    mock = Mock((200, completion('{"plan_json": "{', finish="length")), (200, completion('{"plan_json": "{}"}')))
    r, _ = router(tmp_path, {"openrouter": provider(mock)}, {"planning": "openrouter:m,gemini:weak"}, max_usd=None)
    assert (await r.call("planning", "plan", {}, PlanEnvelope, {})).plan_json == "{}"
    assert [e["model"] for e in r.ledger.entries()] == ["m", "m"], "no fallback to a weaker model"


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


class Answers:
    """A fake provider answering from a queue (str: JSON text; Exception: raised)."""

    def __init__(self, name, *answers, usage=None, hold=None):
        self.name = name
        self.answers = list(answers)
        self.calls = 0
        self.usage = usage or {"input_tokens": 300, "output_tokens": 20}
        self.hold = hold

    def max_output(self, model):
        return 1000

    async def generate(self, model, system, data, schema):
        self.calls += 1
        if self.hold is not None:
            await self.hold.wait()
        answer = self.answers.pop(0) if self.answers else self.answers_default()
        if isinstance(answer, BaseException):
            raise answer
        return answer, dict(self.usage)

    def answers_default(self):
        return '{"damaged": false}'


FIELDS_DAMAGED = {"fields": {"damaged": {"type": "bool", "values": []}}}


def test_runtime_route_never_uses_the_builder_model(monkeypatch):
    for name in ("HARNESS_RUNTIME_ROUTE", "GEMINI_RUNTIME_MODEL", "OPENROUTER_RUNTIME_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key-not-secret")
    monkeypatch.setenv("GEMINI_MODEL", "g-main")
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/expensive-builder")
    assert RuntimeInterpreter.from_env().chain == [("gemini", "g-main")]  # no OpenRouter fallback unless set
    monkeypatch.setenv("OPENROUTER_RUNTIME_MODEL", "vendor/cheap")
    assert RuntimeInterpreter.from_env().chain == [("gemini", "g-main"), ("openrouter", "vendor/cheap")]
    monkeypatch.setenv("HARNESS_RUNTIME_ROUTE", "openrouter:vendor/expensive-builder, openrouter:vendor/cheap")
    assert RuntimeInterpreter.from_env().chain == [("openrouter", "vendor/cheap")]  # builder model dropped


@pytest.mark.asyncio
async def test_runtime_falls_back_when_gemini_fails_with_its_key_present(tmp_path):
    ledger = Ledger(tmp_path, harness="h")
    gemini = Answers("gemini", ProviderError(503))
    cheap = Answers("openrouter", '{"damaged": true}', usage={"input_tokens": 300, "output_tokens": 20,
                                                             "cost_usd": 0.00004, "cost_source": "provider_reported"})
    interpreter = RuntimeInterpreter([("gemini", "g-main"), ("openrouter", "vendor/cheap")],
                                     providers={"gemini": gemini, "openrouter": cheap}, ledger=ledger, max_usd=1.0)
    assert await interpreter(FIELDS_DAMAGED, "The drill came back broken") == {"damaged": True}
    rows = ledger.entries()
    assert [(e["provider"], e["outcome"]) for e in rows] == [("gemini", "provider_error:503"), ("openrouter", "ok")]
    assert rows[1]["cost_usd"] == 0.00004 and rows[1]["budget_usd"] == 0.00004
    assert rows[0]["budget_usd"] is None  # Gemini is not under the OpenRouter cap
    interpreter.max_calls = 1
    assert await interpreter(FIELDS_DAMAGED, "again") == {} and cheap.calls == 1  # call cap: unknown, no request


@pytest.mark.asyncio
async def test_concurrent_calls_cannot_overshoot_the_dollar_cap(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("HARNESS_MODEL_RESERVE_USD", "0.10")
    ledger = Ledger(tmp_path, harness="h")
    hold = asyncio.Event()
    cheap = Answers("openrouter", hold=hold)  # no cost reported: the reservation is charged
    interpreter = RuntimeInterpreter([("openrouter", "vendor/unpriced")], providers={"openrouter": cheap},
                                     ledger=ledger, max_usd=0.25)
    calls = [asyncio.create_task(interpreter(FIELDS_DAMAGED, f"note {i}")) for i in range(5)]
    await asyncio.sleep(0.05)
    assert cheap.calls == 2  # two reservations fit under $0.25 while in flight; three refused
    hold.set()
    results = await asyncio.gather(*calls)
    assert sum(r == {"damaged": False} for r in results) == 2
    rows = [e for e in ledger.entries() if e["outcome"] == "ok"]
    assert all(e["cost_usd"] is None and e["cost_source"] == "unavailable" and e["budget_usd"] == 0.10 for e in rows)
    assert interpreter.guard.spent() == pytest.approx(0.20)
    assert sum(e["outcome"] == "budget_exceeded:usd" for e in ledger.entries()) == 3


@pytest.mark.asyncio
async def test_retries_reserve_each_time_and_restart_keeps_committed_spend(tmp_path, monkeypatch):
    from verified_delivery_harness.generic.models import SpendGuard

    monkeypatch.setenv("HARNESS_MODEL_RESERVE_USD", "0.10")
    ledger_dir = tmp_path / "ledger"
    timeout_then_ok = Answers("openrouter", TimeoutError(), '{"plan_json": "{}"}')
    r = StageRouter(Ledger(ledger_dir, harness="h"), providers={"openrouter": timeout_then_ok},
                    routes={"planning": "openrouter:vendor/unpriced"}, budget=Budget(min_interval=0, max_usd=0.15))
    # The timeout is charged its reservation (it may be billed), so the next
    # call no longer fits: the cap is never exceeded silently.
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert [e["outcome"] for e in r.ledger.entries()] == ["timeout"]
    assert r.ledger.entries()[0]["budget_usd"] == 0.10
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is None
    assert r.ledger.entries()[-1]["outcome"] == "budget_exceeded:usd" and timeout_then_ok.calls == 1
    SpendGuard._registry.clear()  # a restarted process
    again = StageRouter(Ledger(ledger_dir, harness="h"), providers={"openrouter": Answers("openrouter")},
                        routes={"planning": "openrouter:vendor/unpriced"}, budget=Budget(min_interval=0, max_usd=0.15))
    assert again.spent_usd() == pytest.approx(0.10)
    assert await again.call("planning", "plan", {}, PlanEnvelope, {}) is None


@pytest.mark.asyncio
async def test_zero_cost_is_recorded_as_zero_not_unavailable(tmp_path):
    free = Answers("openrouter", '{"plan_json": "{}"}', usage={"input_tokens": 10, "output_tokens": 5,
                                                              "cost_usd": 0.0, "cost_source": "provider_reported"})
    r = StageRouter(Ledger(tmp_path, harness="h"), providers={"openrouter": free},
                    routes={"planning": "openrouter:vendor/free"}, budget=Budget(min_interval=0, max_usd=1.0))
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is not None
    row = r.ledger.entries()[-1]
    assert (row["cost_usd"], row["cost_source"], row["budget_usd"]) == (0.0, "provider_reported", 0.0)


@pytest.mark.asyncio
async def test_provider_switch_after_crash_cannot_change_a_pinned_decision(harness, monkeypatch):
    """First process: Gemini fails, OpenRouter says 'not damaged', the refund
    is pinned and sent, then the process dies before journaling. After the
    restart a different provider says 'damaged' (which would hand off).
    The pinned plan wins: one refund, the same key, no hand-off."""
    import asyncio

    await harness.build()
    world = harness.world
    world.loans["L1"]["condition_note"] = "Returned the drill, there is a small scratch."
    product = harness.traffic.product("product-fern0001", "1.0.0")
    original, crashed = product.engine.SqliteStore.result, []

    def killed(self, key, value):
        if not crashed:
            crashed.append(key)
            raise asyncio.CancelledError
        return original(self, key, value)

    monkeypatch.setattr(product.engine.SqliteStore, "result", killed)
    harness.traffic.interpreter = RuntimeInterpreter(
        [("gemini", "g"), ("openrouter", "vendor/cheap")],
        providers={"gemini": Answers("gemini", ProviderError(503)), "openrouter": Answers("openrouter", '{"damaged": false}')})
    task = harness.traffic.enqueue("product-fern0001", "k1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
    with pytest.raises(asyncio.CancelledError):
        await task
    restarted = harness.make_traffic()
    restarted.interpreter = RuntimeInterpreter(
        [("openrouter", "vendor/other")], providers={"openrouter": Answers("openrouter", '{"damaged": true}')})
    restarted.recover()
    await harness.settle(restarted)
    sends = [a for _, n, a in world.log if n == "deposits_return"]
    assert crashed and len(world.effects("deposits_return")) == 1
    assert len(sends) == 2 and sends[0]["idempotency_key"] == sends[1]["idempotency_key"]
    assert world.effects("staff_post") == []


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


def test_runtime_openrouter_requests_are_small(openrouter_env, monkeypatch):
    monkeypatch.delenv("HARNESS_RUNTIME_MAX_TOKENS", raising=False)
    interpreter = RuntimeInterpreter([("openrouter", "vendor/cheap")])
    assert interpreter.provider("openrouter").max_output("vendor/cheap") == 300


@pytest.mark.asyncio
async def test_crash_reservation_and_fallback_calls_survive_restart(tmp_path):
    from verified_delivery_harness.generic.models import BudgetExceeded, SpendGuard

    ledger = Ledger(tmp_path, harness="h")
    first = SpendGuard(ledger, 0.25)
    first.reserve(0.20, "runtime", 3)  # interrupted after admission, before usage or JSONL
    second = SpendGuard(ledger, 0.25)
    with pytest.raises(BudgetExceeded, match="usd"):
        second.reserve(0.10, "runtime", 3)
    failed = Answers("gemini", ProviderError(503))
    good = Answers("recorded", '{"damaged": true}')
    chain = [("gemini", "a"), ("recorded", "b")]
    providers = {"gemini": failed, "recorded": good}
    runtime = RuntimeInterpreter(chain, providers, max_calls=3, ledger=ledger, max_usd=0.25)
    assert await runtime(FIELDS_DAMAGED, "note") == {"damaged": True}
    SpendGuard._registry.clear()
    restarted = RuntimeInterpreter(chain, providers, max_calls=3, ledger=ledger, max_usd=0.25)
    assert await restarted(FIELDS_DAMAGED, "note") == {}
    assert failed.calls == good.calls == 1


@pytest.mark.asyncio
async def test_routing_failure_is_sanitized_and_falls_back(openrouter_env, tmp_path):
    message = f"No endpoints found supporting requested parameters: temperature. Bearer {KEY}"
    mock = Mock((404, {"error": {"message": message, "metadata": {"raw": KEY}}}),
                (200, completion('{"plan_json":"{}"}')))
    r, _ = router(tmp_path, {"openrouter": provider(mock)}, {"planning": "openrouter:a,openrouter:b"})
    assert await r.call("planning", "plan", {}, PlanEnvelope, {}) is not None
    rows = r.ledger.entries()
    assert rows[0]["note"] == "unsupported_parameters:temperature"
    assert [row["outcome"] for row in rows] == ["provider_error:404", "ok"]
    assert KEY not in r.ledger.path.read_text()
    with pytest.raises(ProviderError, match="privacy_policy") as exc:
        await provider(Mock((404, {"error": {"message": "No endpoints matching your data policy " + KEY}}))).generate(
            "m", "s", {}, PlanEnvelope)
    assert KEY not in str(exc.value)


@pytest.mark.asyncio
async def test_smoke_strict_catalog_diagnostic_and_budget(openrouter_env, monkeypatch, capsys):
    import runpy
    from pathlib import Path

    smoke = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/smoke_providers.py"))
    for role in ("MODEL", "EXAMINER_MODEL", "RUNTIME_MODEL"):
        monkeypatch.setenv("OPENROUTER_" + role, "test/" + role)
    posts = []
    supported = ["max_tokens", "structured_outputs", "response_format"]

    def route(request):
        if request.url.path.endswith("/key"):
            return httpx.Response(200, json={"data": {"limit": 3}})
        if request.method == "GET":
            endpoint = {"supported_parameters": supported, "pricing": {"prompt": "0.000001", "completion": "0.000002"}}
            return httpx.Response(200, json={"data": {"endpoints": [endpoint]}})
        body = json.loads(request.content)
        posts.append(body)
        if "temperature" in body or not body["provider"]["require_parameters"]:
            return httpx.Response(404, json={"error": {"message": "unsupported parameters"}})
        return httpx.Response(200, json=completion('{"plan_json":"{}"}'))

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**(kw | {"transport": httpx.MockTransport(route)})))
    monkeypatch.setenv("HARNESS_SMOKE_MAX_USD", "0.00001")
    await smoke["openrouter"](True, True)
    assert not posts and not all(smoke["RESULTS"])
    smoke["RESULTS"].clear()
    monkeypatch.setenv("HARNESS_SMOKE_MAX_USD", "0.005")
    await smoke["openrouter"](True, True)
    assert all(smoke["RESULTS"]) and len(posts) == 1 and posts[0]["max_tokens"] == 128
    assert posts[0]["response_format"]["json_schema"]["name"] == "PlanEnvelope"
    assert KEY not in capsys.readouterr().out
    smoke["RESULTS"].clear()
    supported.remove("max_tokens")
    await smoke["openrouter"](True, True)
    assert len(posts) == 1 and not all(smoke["RESULTS"])


@pytest.mark.asyncio
async def test_runtime_calls_are_attributed_to_their_delivery(tmp_path):
    """Per-delivery accounting: each runtime call names its product, delivery
    and serving version, with start and end times."""
    from verified_delivery_harness.generic.models import delivery_context

    ledger = Ledger(tmp_path, harness="h")
    cheap = Answers("openrouter", '{"damaged": true}', usage={"input_tokens": 300, "output_tokens": 20,
                                                             "cost_usd": 0.00004, "cost_source": "provider_reported"})
    interpreter = RuntimeInterpreter([("openrouter", "vendor/cheap")], providers={"openrouter": cheap},
                                     ledger=ledger, max_usd=1.0)
    token = delivery_context.set(("product-x", "REQ-7", "1.1.0"))
    try:
        await interpreter(FIELDS_DAMAGED, "The drill came back broken")
    finally:
        delivery_context.reset(token)
    row = ledger.entries()[-1]
    assert (row["product_id"], row["note"], row["version"]) == ("product-x", "delivery:REQ-7", "1.1.0")
    assert row["started_at"] and row["ended_at"] and row["cost_usd"] == 0.00004
