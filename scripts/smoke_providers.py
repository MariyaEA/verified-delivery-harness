"""Real-provider smoke check. Contacts only the providers you select.

Never contacts the World or the Relay, never creates a repository, issue or
commit, and never prints a credential (only whether it is set).

  --gemini   one tiny structured request to GEMINI_MODEL (and, with
             --fallback, GEMINI_FALLBACK_MODEL) through the harness's own
             GeminiProvider; reports latency, schema validity and the
             provider's token counts (or that none were returned).
  --github   with HARNESS_GH_TOKEN only: the login the token belongs to,
             whether HARNESS_GH_OWNER is that login or an org it can see,
             and the commit identity the harness will use.

Usage: uv run python scripts/smoke_providers.py --gemini --github [--fallback]
Exit code 0 only if every selected check passed.
"""

import argparse
import asyncio
import json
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


def gh(*args):
    env = {**os.environ, **identity_env(), "GH_TOKEN": os.environ["HARNESS_GH_TOKEN"]}
    env.pop("GITHUB_TOKEN", None)  # never fall back to another identity
    out = subprocess.run(["gh", *args], capture_output=True, text=True, env=env, timeout=30, check=False)
    return out.returncode, out.stdout.strip()


def github():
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
    if options.github:
        github()
    if not RESULTS:
        sys.exit("Select --gemini and/or --github")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--fallback", action="store_true")
    parser.add_argument("--github", action="store_true")
    asyncio.run(main(parser.parse_args()))
