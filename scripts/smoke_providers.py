"""Real-provider smoke check. Contacts only the providers you select.

Never contacts the World or the Relay, never creates a repository, issue or
commit, and never prints a credential (only whether it is set).

  --gemini   one tiny structured request to GEMINI_MODEL (and, with
             --fallback, GEMINI_FALLBACK_MODEL) through the harness's own
             GeminiProvider; reports latency, schema validity and the
             provider's token counts (or that none were returned).
  --openrouter  free checks: each configured model (OPENROUTER_MODEL,
             OPENROUTER_EXAMINER_MODEL, OPENROUTER_RUNTIME_MODEL) exists, has
             endpoints that support structured outputs, and its price; the
             key's limit, usage and remaining credit (reading these spends
             nothing). With --spend, also one tiny strict-JSON request per
             model (plus a nested schema for the examiner), refused if the
             worst-case estimate exceeds HARNESS_SMOKE_MAX_USD (default 0.02).
  --github   GitHub App mode (HARNESS_GH_APP_ID set): mints one installation
             token (read-only use), checks the installation belongs to the
             HARNESS_GH_OWNER organization, covers all repositories and grants
             the four publishing permissions, and that HARNESS_GIT_NAME and
             HARNESS_GIT_EMAIL are the App's bot identity. PAT mode: the login
             HARNESS_GH_TOKEN belongs to and whether the owner is that login
             or an org it can see. Never creates anything.

Usage: uv run python scripts/smoke_providers.py [--gemini [--fallback]] [--openrouter [--spend]] [--github]
Exit code 0 only if every selected check passed.
"""

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import time

from dotenv import load_dotenv
from pydantic import BaseModel

from verified_delivery_harness.generic.forge import identity_env

RESULTS = []


def report(name, ok, detail=""):
    RESULTS.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail else ""), flush=True)


class Echo(BaseModel):
    word: str
    count: int


async def gemini(fallback):
    from verified_delivery_harness.generic.models import GeminiProvider

    if not os.getenv("GEMINI_API_KEY"):
        return report("gemini key set", False, "GEMINI_API_KEY is not set")
    report("gemini key set", True)
    if os.getenv("GEMINI_BASE_URL"):
        print("note: GEMINI_BASE_URL is set; requests go there, not to Google")
    models = [os.getenv("GEMINI_MODEL")] + ([os.getenv("GEMINI_FALLBACK_MODEL")] if fallback else [])
    provider = GeminiProvider()
    for model in models:
        if not model:
            report("model configured", False, "GEMINI_MODEL / GEMINI_FALLBACK_MODEL not set")
            continue
        started = time.monotonic()
        try:
            raw, usage = await asyncio.wait_for(
                provider.generate(model, "Reply with JSON only.", {"task": "word='ok', count=2"}, Echo), 60
            )
            Echo.model_validate_json(raw)
            tokens = (f"tokens in={usage['input_tokens']} out={usage['output_tokens']}"
                      if usage.get("input_tokens") is not None else "no usage metadata returned")
            report(f"gemini {model}", True, f"{(time.monotonic() - started):.1f}s, valid schema, {tokens}")
        except Exception as exc:  # noqa: BLE001 - report the type only
            report(f"gemini {model}", False, type(exc).__name__)


SMOKE_MAX_TOKENS = 500  # room for hidden reasoning tokens; still a fraction of a cent


def openrouter_models():
    names = ("OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL", "OPENROUTER_RUNTIME_MODEL")
    return {name: os.getenv(name) for name in names if os.getenv(name)}


async def openrouter(spend, diagnostic=False):
    import httpx

    from verified_delivery_harness.generic.crosscheck import CrossCheckEnvelope
    from verified_delivery_harness.generic.models import (
        OpenRouterProvider,
        ProviderError,
        required_parameters,
    )

    base = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    key = os.getenv("OPENROUTER_API_KEY")
    report("OPENROUTER_API_KEY set", bool(key), "" if key else "not set")
    models = openrouter_models()
    report("OpenRouter models configured", bool(models), ", ".join(f"{k}={v}" for k, v in models.items()) or "none")
    if diagnostic:
        if "OPENROUTER_MODEL" not in models:
            return report("diagnostic builder configured", False)
        models = {"OPENROUTER_MODEL": models["OPENROUTER_MODEL"]}
    prices = {}
    async with httpx.AsyncClient(timeout=20) as client:
        for role, model in models.items():
            try:
                r = await client.get(f"{base}/models/{model}/endpoints")  # public, no key sent
                endpoints = r.json()["data"]["endpoints"] if r.status_code == 200 else []
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                endpoints = []
            capable = [e for e in endpoints
                       if required_parameters(model) <= set(e.get("supported_parameters") or [])
                       and e.get("status", 0) >= 0]
            if capable:
                # Worst case: OpenRouter may route to any capable endpoint.
                prices[model] = (max(float(e["pricing"]["prompt"]) for e in capable),
                                 max(float(e["pricing"]["completion"]) for e in capable))
                detail = (f"{len(capable)}/{len(endpoints)} endpoints with required parameters; up to "
                          f"${prices[model][0] * 1e6:.3f} in / ${prices[model][1] * 1e6:.3f} out per Mtok")
            else:
                detail = f"no healthy endpoint with required parameters ({len(endpoints)} endpoints)"
            report(f"{role} {model} available", bool(capable), detail)
        if key:
            try:
                r = await client.get(f"{base}/key", headers={"Authorization": f"Bearer {key}"})
                data = r.json().get("data", {}) if r.status_code == 200 else {}
            except (httpx.HTTPError, ValueError):
                data = {}
            if data:
                fields = {k: data.get(k) for k in ("limit", "limit_reset", "usage", "usage_weekly", "limit_remaining")}
                report("key status readable", True, ", ".join(f"{k}={v}" for k, v in fields.items() if v is not None))
            else:
                report("key status readable", False, "GET /key failed (key not printed)")
    if not spend or not key or not models or not all(RESULTS):
        if not spend:
            print("No paid request sent. Re-run with --spend after authorizing a few cents of credit.")
        return
    from typing import Literal

    from jsonschema import validate as validate_schema
    from pydantic import create_model

    from verified_delivery_harness.generic.analysis import AnalysisEnvelope
    from verified_delivery_harness.generic.models import strict_schema
    from verified_delivery_harness.generic.planning import PlanEnvelope

    Extracted = create_model("Extracted", damaged=(bool | None, None), mood=(Literal["calm", "upset"] | None, None))
    # Each role is tested with the schemas the harness really sends it.
    plan = {"OPENROUTER_MODEL": [
                (AnalysisEnvelope, {"task": "Set requirements_json, decisions_json and examples_json to '[]'."}),
                (PlanEnvelope, {"task": "Set plan_json to the string '{}'."})],
            "OPENROUTER_EXAMINER_MODEL": [
                (CrossCheckEnvelope, {"task": "Return one finding: decision_id 'fee', value_json '300', "
                                              "ref 'request_text', quote 'fee is $3'.",
                                      "untrusted_evidence": {"request_text": "The fee is $3."}})],
            "OPENROUTER_RUNTIME_MODEL": [
                (Extracted, {"untrusted_text": "The drill came back cracked.",
                             "fields": {"damaged": "bool", "mood": ["calm", "upset"]}})]}
    calls = [(role, models[role], schema, data) for role in models for schema, data in plan.get(role, [])]
    if diagnostic:
        calls = [call for call in calls if call[2] is PlanEnvelope]
    elif len(calls) != 4 or models.get("OPENROUTER_MODEL") == models.get("OPENROUTER_EXAMINER_MODEL"):
        return report("four schemas and distinct builder/examiner required", False)
    limit = 128 if diagnostic else SMOKE_MAX_TOKENS
    estimate = sum(prices[m][0] * 600 + prices[m][1] * limit for _, m, _, _ in calls if m in prices)
    cap = float(os.getenv("HARNESS_SMOKE_MAX_USD", "0.02"))
    if not math.isfinite(cap) or cap <= 0 or not math.isfinite(estimate) or estimate > cap or any(
        m not in prices or min(prices[m]) < 0 for _, m, _, _ in calls
    ):
        return report("paid smoke within cap", False, f"estimate ${estimate:.4f} vs cap ${cap:.4f} or unknown price")
    report("paid smoke within cap", True, f"{len(calls)} requests, estimate ${estimate:.4f} (cap ${cap:.4f})")
    provider = OpenRouterProvider(max_tokens=limit)
    total = 0.0
    for role, model, schema, data in calls:
        if total + prices[model][0] * 600 + prices[model][1] * limit > cap:
            report("remaining smoke budget", False)
            break
        started = time.monotonic()
        try:
            raw, usage = await provider.generate(model, "Reply with JSON only.", data, schema)
            total += usage.get("cost_usd") or 0
            validate_schema(json.loads(raw), strict_schema(schema))  # closed objects, every field present
            schema.model_validate_json(raw)
            cost = usage.get("cost_usd")
            report(f"strict {schema.__name__} from {model}", True,
                   f"{time.monotonic() - started:.1f}s, tokens in={usage['input_tokens']} out={usage['output_tokens']}, "
                   + (f"cost ${cost:.6f}" if cost is not None else "cost unavailable"))
            if cost is None or total > cap:
                report("confirmed spend within cap", False, "cost unavailable or cap exceeded")
                break
        except ProviderError as exc:
            report(f"strict {schema.__name__} from {model}", False, f"ProviderError {exc.code} {exc.reason}")
            break
        except Exception as exc:  # noqa: BLE001 - never print request/response content
            report(f"strict {schema.__name__} from {model}", False, type(exc).__name__)
            break
    await provider.aclose()
    print(f"sum of returned costs (unreported charges unknown): ${total:.6f}")


def gh(*args):
    env = {**os.environ, **identity_env(), "GH_TOKEN": os.environ["HARNESS_GH_TOKEN"]}
    env.pop("GITHUB_TOKEN", None)  # never fall back to another identity
    out = subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=30, check=False)
    return out.returncode, out.stdout.strip()


def github_app_check():
    from verified_delivery_harness.generic import github_app

    owner = os.getenv("HARNESS_GH_OWNER", "")
    report("HARNESS_GH_OWNER set", bool(owner), owner or "not set")
    try:
        tokens = github_app.AppTokens.from_env()
        app = tokens.app()
        report("App JWT accepted", True, f"app {app['slug']}")
        inst = tokens.installation()
        account = inst.get("account") or {}
        report("installation owner is HARNESS_GH_OWNER", str(account.get("login", "")).casefold() == owner.casefold(),
               str(account.get("login")))
        report("installation owner is an organization", account.get("type") == "Organization", str(account.get("type")))
        report("installation covers all repositories", inst.get("repository_selection") == "all",
               str(inst.get("repository_selection")))
        tokens.token()  # refuses unless the four publishing permissions are granted
        report("installation token minted with publishing permissions", True, ", ".join(
            f"{k}:{v}" for k, v in github_app.PERMISSIONS.items()))
        name, email, _ = tokens.bot_identity()
        ident = identity_env()
        report("commit identity is the App's bot", (ident["GIT_AUTHOR_NAME"], ident["GIT_AUTHOR_EMAIL"]) == (name, email),
               f"expected HARNESS_GIT_NAME={name} HARNESS_GIT_EMAIL={email}")
    except github_app.AppAuthError as exc:
        report("GitHub App check", False, str(exc))
    print(f"repository visibility: {os.getenv('HARNESS_REPO_VISIBILITY', 'public')}")


def github():
    if os.getenv("HARNESS_GH_APP_ID"):
        return github_app_check()
    if not os.getenv("HARNESS_GH_TOKEN"):
        return report("HARNESS_GH_TOKEN set", False, "not set")
    report("HARNESS_GH_TOKEN set", True)
    owner = os.getenv("HARNESS_GH_OWNER", "")
    report("HARNESS_GH_OWNER set", bool(owner), owner or "not set")
    code, login = gh("api", "user", "--jq", ".login")
    report("token authenticates", code == 0 and bool(login), login if code == 0 else "gh api user failed")
    if code == 0 and owner:
        if owner.casefold() == login.casefold():
            report("owner is the token's account", True)
        else:
            code, orgs = gh("api", "user/orgs", "--jq", "[.[].login]")
            visible = code == 0 and owner.casefold() in [o.casefold() for o in json.loads(orgs or "[]")]
            report("owner is an org the token can see", visible, owner)
    ident = identity_env()
    print(f"commit identity: {ident['GIT_AUTHOR_NAME']} <{ident['GIT_AUTHOR_EMAIL']}>")
    print(f"repository visibility: {os.getenv('HARNESS_REPO_VISIBILITY', 'public')}")


async def main(options):
    load_dotenv()
    if options.gemini:
        await gemini(options.fallback)
    if options.openrouter:
        await openrouter(options.spend, options.diagnostic)
    if options.github:
        github()
    if not RESULTS:
        sys.exit("Select --gemini, --openrouter and/or --github")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--fallback", action="store_true")
    parser.add_argument("--github", action="store_true")
    parser.add_argument("--openrouter", action="store_true")
    parser.add_argument("--spend", action="store_true", help="allow the paid OpenRouter requests")
    parser.add_argument("--diagnostic", action="store_true", help="one strict 128-token builder request with --openrouter --spend")
    args = parser.parse_args()
    if args.diagnostic and (not args.openrouter or not args.spend or args.gemini or args.github):
        parser.error("--diagnostic requires --openrouter --spend alone")
    asyncio.run(main(args))
