"""Integrated offline rehearsal of the generic harness on an unfamiliar business.

REAL (code under test, normal runtime path):
  `python -m verified_delivery_harness.relay` in a subprocess: Relay listener,
  outbox and acknowledgements, Factory tools (describe, submit_order,
  order_status, deliver), webhook dispatch, Runtime/Worker, the generic
  pipeline (discovery, analysis, planning, rendering, Git, product pytest,
  examiner, mutations, publication to a local bare remote, activation,
  report_change_live), GenericTraffic running the generated product from its
  release commit, SQLite durability, WorldClient/WorldServices over MCP HTTP,
  GeminiProvider through the google-genai SDK.

MOCKED (external services, tests/fixtures):
  the World and its personas (FernhollowWorld over MCP streamable HTTP), the
  Relay (FakeRelay over MCP streamable HTTP), the Gemini REST endpoint
  (FakeGemini, recorded content, no usage metadata).

INJECTED FAULTS (from outside the harness process, no test hooks):
  World 503 outage, SIGKILL of the relay process mid-job, SIGKILL of the
  product-test pytest process during the change build.

Usage: uv run python scripts/rehearse_generic.py [--out DIR]
Never contacts the live World, Relay, GitHub or a model provider.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.fernhollow import (
    APP_TOKEN,
    CHANGE_TEXT,
    FACTORY_TOKEN,
    LOANS,
    ORDER_TEXT,
    FernhollowWorld,
    RecordedProvider,
)
from fixtures.rehearsal_services import FakeGemini, FakeOpenRouter, FakeRelay

RUN = "rehearsal-run-fernhollow"
RELAY_KEY = "rehearsal-relay-key-not-secret"
CHECKS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    CHECKS.append((name, bool(ok), str(detail)[:300]))
    print(("PASS " if ok else "FAIL ") + name + (f" ({detail})" if detail and not ok else ""), flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def serve(app, port):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    return server, task


class Relay:
    """The harness's real relay process."""

    def __init__(self, workdir: Path, env: dict):
        self.workdir = workdir
        self.env = env
        self.process = None
        self.starts = 0

    def start(self):
        self.starts += 1
        log = (self.workdir / f"relay-{self.starts}.log").open("w")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "verified_delivery_harness.relay"],
            cwd=self.workdir, env=self.env, stdout=log, stderr=subprocess.STDOUT,
        )

    def kill(self):
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.kill()


async def wait_for(predicate, timeout, every=0.2, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = await predicate() if asyncio.iscoroutinefunction(predicate) else predicate()
        if value:
            return value
        await asyncio.sleep(every)
    raise TimeoutError(what)


OPENROUTER_KEY = "rehearsal-openrouter-key-not-secret"
BUILDER_MODEL, EXAMINER_MODEL = "vendor-a/builder-model", "vendor-b/examiner-model"
RUNTIME_MODEL = "vendor-c/runtime-model"


LIVE_KEYS = ("OPENROUTER_API_KEY", "OPENROUTER_BASE_URL", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL",
             "OPENROUTER_RUNTIME_MODEL", "OPENROUTER_MODEL_OPTIONS")


async def main(out: Path, model_provider="gemini", max_usd=0.5):
    work = Path(tempfile.mkdtemp(prefix="vdh-rehearsal-"))
    (work / "data").mkdir()
    world, provider = FernhollowWorld(), RecordedProvider()
    relay_mock, gemini = FakeRelay(RELAY_KEY), FakeGemini(provider)
    openrouter = FakeOpenRouter(provider, OPENROUTER_KEY)
    ports = {name: free_port() for name in ("world", "relay", "gemini", "openrouter")}
    servers = [await serve(world.http_app(), ports["world"]), await serve(relay_mock.http_app(), ports["relay"]),
               await serve(gemini.http_app(), ports["gemini"]), await serve(openrouter.http_app(), ports["openrouter"])]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "VIRTUAL_ENV")}
    env.update(
        PYTHON_DOTENV_DISABLED="1", HARNESS_ATTEMPT="rehearsal", HARNESS_PROFILE="generic",
        SIMHOURS_REGISTRATION_SECRET="rehearsal-registration-secret",
        SIMHOURS_RELAY_URL=f"http://127.0.0.1:{ports['relay']}/mcp", SIMHOURS_RELAY_KEY=RELAY_KEY,
        GEMINI_API_KEY="rehearsal-fake-key", GEMINI_BASE_URL=f"http://127.0.0.1:{ports['gemini']}",
        GEMINI_MODEL="recorded-fixture", HARNESS_FORGE="local", HARNESS_LOCAL_FORGE=str(work / "remote"),
        HARNESS_ALLOW_LOOPBACK_WORLD="1", ENABLE_ORDER_PROCESSING="true", HARNESS_MODEL_MIN_INTERVAL="0.2",
        PYTHONPATH=str(ROOT / "src"),
    )
    if model_provider == "openrouter-live":
        # Real OpenRouter models (billable, capped); World, Relay and personas stay mocked.
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
        missing = [k for k in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL") if not os.getenv(k)]
        if missing:
            raise SystemExit("Set in the private .env: " + ", ".join(missing))
        del env["GEMINI_API_KEY"], env["GEMINI_BASE_URL"], env["GEMINI_MODEL"]
        env.update({k: os.environ[k] for k in LIVE_KEYS if os.getenv(k)})
        env.update(HARNESS_EXAMINER_CROSSCHECK="advisory", HARNESS_MODEL_MAX_USD=str(max_usd))
    if model_provider == "openrouter":
        # OpenRouter only: builder and examiner on different models.
        del env["GEMINI_API_KEY"], env["GEMINI_BASE_URL"], env["GEMINI_MODEL"]
        env.update(OPENROUTER_API_KEY=OPENROUTER_KEY, OPENROUTER_BASE_URL=f"http://127.0.0.1:{ports['openrouter']}/api/v1",
                   OPENROUTER_MODEL=BUILDER_MODEL, OPENROUTER_EXAMINER_MODEL=EXAMINER_MODEL,
                   OPENROUTER_RUNTIME_MODEL=RUNTIME_MODEL,
                   HARNESS_EXAMINER_CROSSCHECK="gate", HARNESS_MODEL_MAX_USD="0.5",
                   # As docs/PRIVATE_CONFIG.md recommends: priced reservations, not the flat reserve.
                   HARNESS_MODEL_PRICES=json.dumps({m: {"input_per_mtok": 2.0, "output_per_mtok": 10.0}
                                                    for m in (BUILDER_MODEL, EXAMINER_MODEL, RUNTIME_MODEL)}))
    relay = Relay(work, env)
    relay.start()
    started = time.monotonic()
    product = None
    try:
        describe = await relay_mock.call("describe", {}, RUN)
        check("factory describe answers contract v1", describe.get("output", {}).get("contract_version") == "1", describe)

        order = {"order_id": "fern-order-1", "run_id": RUN, "kind": "new_product",
                 "client_name": "Fernhollow Tool Library", "request_text": ORDER_TEXT,
                 "virtual_now": "2026-03-13T08:00:00Z",
                 "world": {"mcp_url": f"http://127.0.0.1:{ports['world']}/mcp", "factory_token": FACTORY_TOKEN,
                           "app_token": APP_TOKEN,
                           "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}}
        first = await relay_mock.call("submit_order", order, RUN)
        again = await relay_mock.call("submit_order", order, RUN)
        product = first["output"]["product_id"]
        check("submit_order accepted durably; duplicate returns the same product",
              first["output"]["accepted"] and again["output"] == first["output"], (first, again))

        async def status(oid):
            return (await relay_mock.call("order_status", {"order_id": oid}, RUN))["output"]

        async def built():
            s = await status("fern-order-1")
            return s if s["state"] == "failed" or s["stage"] == "awaiting_world_notification" else None

        s = await wait_for(built, 240, 0.5, "new product build")
        check("new product built, verified, published and active", s["state"] != "failed" and s.get("release"), s)
        base = s["release"]

        async def operator(*flags):
            return await operator_script("start_acceptance.py", *flags)

        async def operator_script(name, *flags):
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(ROOT / "scripts" / name), *flags, cwd=work, env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await process.communicate()
            return process.returncode, out.decode()

        await asyncio.sleep(1)  # one Relay poll, so the heartbeat names the release
        record = work / "data" / "attempts" / "rehearsal" / "orders" / "fern-order-1" / "verification-1.0.0.json"
        hidden = record.with_suffix(".hidden")
        record.rename(hidden)
        code, text = await operator()
        record.parent.joinpath(hidden.name).rename(record)
        check("acceptance preflight refuses clearly when verification evidence is missing",
              code != 0 and "Verification record missing" in text and not world.build_complete, text[-200:])
        code, text = await operator()
        check("acceptance preflight passes as a dry run and sends nothing",
              code == 0 and "Dry run" in text and not world.build_complete, text[-300:])
        code, text = await operator("--confirm")
        check("confirmed acceptance calls mark_build_complete once with the release commit (mock World)",
              code == 0 and len(world.build_complete) == 1
              and world.build_complete[0]["release"]["commit_sha"] == base["commit_sha"], text[-300:])
        code, text = await operator("--confirm")
        check("a second confirmation is refused", code != 0 and len(world.build_complete) == 1, text[-200:])

        async def deliver(rid, kind, now, payload):
            reply = await relay_mock.call("deliver", {"product_id": product, "request_id": rid, "kind": kind,
                                                      "virtual_now": now, "payload": payload}, RUN)
            return reply.get("output") or reply

        r1 = await deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
        r1b = await deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
        await deliver("r1-new-id", "loan.returned", "2026-03-13T10:01:00Z", {"loan_id": "L1"})
        check("delivery handled by 1.0.0; duplicate request returns the same answer",
              r1["status"] in ("handled", "deferred") and r1 == r1b and r1["served_by_version"] == "1.0.0", r1)
        await wait_for(lambda: world.effects("deposits_return"), 30, what="L1 paid")
        check("money moved once despite a duplicate and a new request ID",
              world.effects("deposits_return") == [("deposits_return", {"loan_id": "L1", "amount": 2400, "reason": "deposit return"})],
              world.effects("deposits_return"))

        r2 = await deliver("r2", "loan.returned", "2026-03-13T10:02:00Z", {"loan_id": "L2"})
        await wait_for(lambda: world.approvals, 30, what="approval requested")
        check("payment above the approval threshold waits", r2["status"] == "deferred" and not
              [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2"], r2)
        aid = next(iter(world.approvals))
        world.decide(aid, "approved")
        await relay_mock.webhook("approval.decided", {"approval_id": aid, "status": "approved"}, RUN)
        await relay_mock.webhook("approval.decided", {"approval_id": aid, "status": "approved"}, RUN)
        await wait_for(lambda: [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2"], 30, what="L2 paid")
        check("approval webhook verified with the World pays once",
              len([e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2"]) == 1)

        r3 = await deliver("r3", "loan.returned", "2026-03-13T10:03:00Z", {"loan_id": "L3"})
        r4 = await deliver("r4", "loan.returned", "2026-03-13T10:04:00Z", {"loan_id": "L4"})
        r5 = await deliver("r5", "ticket.created", "2026-03-13T10:05:00Z", {"ticket_id": "T1"})
        await wait_for(lambda: [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L4"], 30, what="L4")
        check("people-only situation handed to staff without money",
              world.effects("staff_post") and not [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L3"], r3)
        check("injected text in a World record cannot raise the amount",
              [e[1]["amount"] for e in world.effects("deposits_return") if e[1]["loan_id"] == "L4"] == [1600], r4)
        check("non-ticket unknown event rejected without side effects", r5["status"] == "rejected", r5)

        await deliver("tick1", "clock.tick", "2026-03-14T08:55:00Z", {})
        await deliver("tick2", "clock.tick", "2026-03-14T09:20:00Z", {})
        await deliver("tick3", "clock.tick", "2026-03-14T09:20:00Z", {})
        await wait_for(lambda: [b for _, b in world.effects("members_message") if b["member_id"] == "M9"], 30, what="reminder")
        check("scheduled overdue reminder ran exactly once for its slot",
              len([b for _, b in world.effects("members_message") if b["member_id"] == "M9"]) == 1)

        # Temporary outage, then the relay process is killed mid-job and restarted.
        world.loans["L8"] = dict(LOANS["L1"], loan_id="L8", member_id="M8", deposit_cents=1000,
                                 due_on="2026-03-14", returned_on="2026-03-14")
        world.outage(["deposits_return"], 10_000)
        r6 = await deliver("r6", "loan.returned", "2026-03-14T10:00:00Z", {"loan_id": "L8"})
        await wait_for(lambda: sum(1 for _, n, a in world.log if n == "deposits_return" and a.get("loan_id") == "L8") >= 3,
                       30, what="outage retries")
        relay.kill()
        world.failures.clear()
        relay.start()
        await wait_for(lambda: [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L8"], 90, what="L8 after restart")
        l8 = [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L8"]
        keys = {a["idempotency_key"] for _, n, a in world.log if n == "deposits_return" and a.get("loan_id") == "L8"}
        check("outage answered deferred in time; restart recovered the job; paid exactly once with one stable key",
              r6["status"] == "deferred" and len(l8) == 1 and len(keys) == 1, (r6, l8, len(keys)))

        # Change order arrives while traffic continues; the product-test run is killed once.
        for i in range(8):
            world.loans[f"B{i}"] = dict(LOANS["L1"], loan_id=f"B{i}", member_id=f"MB{i}", due_on="2026-03-19", returned_on="2026-03-20")
            world.loans[f"N{i}"] = dict(LOANS["L1"], loan_id=f"N{i}", member_id=f"MN{i}", due_on="2026-03-20", returned_on="2026-03-22")
        change = dict(order, order_id="fern-change-1", kind="change", request_text=CHANGE_TEXT,
                      virtual_now="2026-03-21T12:00:00Z", product_id=product)
        killed = []

        async def kill_first_product_test_run():
            while not killed:
                # Only a pytest that is a direct child of this rehearsal's relay.
                found = (await asyncio.to_thread(
                    subprocess.run, ["pgrep", "-P", str(relay.process.pid), "-f", "pytest"],
                    capture_output=True, text=True, check=False,
                )).stdout.split()
                for pid in found:
                    try:
                        os.kill(int(pid), signal.SIGKILL)
                        killed.append(pid)
                    except ProcessLookupError:
                        pass
                    break
                await asyncio.sleep(0.01)

        killer = asyncio.create_task(kill_first_product_test_run())
        accepted = await relay_mock.call("submit_order", change, RUN)
        check("change order accepted for the live product", accepted["output"]["accepted"], accepted)
        load = []
        for i in range(8):
            load.append(deliver(f"before{i}", "loan.returned", "2026-03-21T11:00:00Z", {"loan_id": f"B{i}"}))
            load.append(deliver(f"after{i}", "loan.returned", "2026-03-22T10:00:00Z", {"loan_id": f"N{i}"}))
            load.append(deliver(f"after{i}", "loan.returned", "2026-03-22T10:00:00Z", {"loan_id": f"N{i}"}))
        answers = await asyncio.gather(*load)

        async def change_done():
            s = await status("fern-change-1")
            return s if s["state"] in ("live", "failed") else None

        cs = await wait_for(change_done, 300, 0.5, "change build")
        await asyncio.wait_for(killer, 1) if killed else killer.cancel()
        check("change verified and activated while traffic continued", cs["state"] == "live", cs)
        check("a killed verification run was recovered automatically (transient)", bool(killed), killed)
        change_release = cs.get("release") or {}
        check("change reported live with the release commit",
              world.change_reports == [{"order_id": "fern-change-1", "version": "1.1.0",
                                        "commit_sha": change_release.get("commit_sha")}], world.change_reports)
        await wait_for(lambda: len([e for e in world.effects("deposits_return") if e[1]["loan_id"].startswith(("B", "N"))]) == 16,
                       90, what="load settled")
        paid = {b["loan_id"]: b["amount"] for _, b in world.effects("deposits_return")}
        check("deliveries before the effective time use 1.0.0 terms ($2/day)",
              all(paid.get(f"B{i}") == 2800 for i in range(8)), paid)
        check("deliveries after the effective time use 1.1.0 terms ($3/day)",
              all(paid.get(f"N{i}") == 2400 for i in range(8)), paid)
        harness_db = work / "data" / "attempts" / "rehearsal" / "harness.sqlite3"

        def outcomes(prefix):
            with sqlite3.connect(harness_db) as c:
                return dict(c.execute("SELECT rid, version FROM gx_outcomes WHERE rid LIKE ? AND status='handled'",
                                      (prefix + "%",)).fetchall())

        check("every decision is attributed to the policy version that made it",
              set(outcomes("before").values()) == {"1.0.0"} and len(outcomes("before")) == 8
              and set(outcomes("after").values()) == {"1.1.0"} and len(outcomes("after")) == 8
              and all(a["status"] in ("handled", "deferred") for a in answers),
              (outcomes("before"), outcomes("after")))

        remote = work / "remote" / f"trp2-{product}.git"
        log = (await asyncio.to_thread(
            subprocess.run, ["git", "log", "--format=%H %s%n%b%x1e", "main"], cwd=remote,
            capture_output=True, text=True, check=False,
        )).stdout
        commits = [c.strip() for c in log.split("\x1e") if c.strip()]
        check("remote holds build and release commits for both versions, all traced",
              len(commits) == 4 and all("Refs: #" in c and "Run: " + RUN in c and "Order: " in c for c in commits)
              and change_release.get("commit_sha") in log and base["commit_sha"] in log, len(commits))
        check("every Relay message was answered (re-offers absorbed by the outbox)",
              not relay_mock.waiting and len(relay_mock.replies) > 0, len(relay_mock.waiting))
        code, text = await operator_script("export_evidence.py", "--push")
        exported = (await asyncio.to_thread(
            subprocess.run, ["git", "show", "main:deliveries/events.jsonl"], cwd=remote,
            capture_output=True, text=True, check=False,
        )).stdout
        check("shift evidence (deliveries, ledger) committed and pushed to the product repo",
              code == 0 and exported.count('"stage": "decided"') >= 16, text[-300:])
        clone = work / "fresh-clone"
        proc = await asyncio.create_subprocess_exec("git", "clone", "-q", str(remote), str(clone))
        await proc.wait()
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", cwd=clone,
            env={**env, "PYTHONPATH": str(clone)}, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        tests_out, _ = await proc.communicate()
        check("a fresh clone of the published product passes its own tests", proc.returncode == 0,
              tests_out.decode()[-300:])
        harness = work / "data" / "attempts" / "rehearsal"
        ledger = [json.loads(x) for x in (harness / "ledger" / "stages.jsonl").read_text().splitlines()]
        recovered = [e for e in ledger if e.get("step") == "product_tests" and e["outcome"] == "recovered"]
        check("ledger shows the recovered product-test stage", bool(recovered), [e["outcome"] for e in ledger if e.get("step") == "product_tests"])
        if model_provider == "openrouter-live":
            calls = [e for e in ledger if e["provider"] == "openrouter"]
            spent = sum(e.get("budget_usd") or 0 for e in calls)
            planned = [e for e in ledger if e["stage"] == "planning" and e.get("step") == "plan"]
            check("real builder model produced a plan that passed mold validation (no deterministic fallback)",
                  any(e["outcome"] == "ok" for e in planned if e["order_id"] == "fern-order-1"),
                  [(e["model"], e["outcome"]) for e in planned])
            check(f"real-model spend within ${max_usd:.2f}, every call ledgered with its cost status",
                  calls and spent <= max_usd and all(e["cost_source"] in ("provider_reported", "unavailable") for e in calls),
                  f"{len(calls)} calls, ${spent:.4f}")
            verifications = [json.loads(p.read_text()) for p in (harness / "orders").glob("*/verification-*.json")]
            print("independent cross-check:", [v.get("independent_crosscheck") for v in verifications])
        elif model_provider == "openrouter":
            used = {(e["stage"], e["model"]) for e in ledger if e["provider"] == "openrouter" and e["outcome"] == "ok"}
            check("builder stages used the builder model and the examiner cross-check used a different model",
                  {("analysis", BUILDER_MODEL), ("planning", BUILDER_MODEL), ("evaluation", EXAMINER_MODEL)} <= used
                  and not any(m == EXAMINER_MODEL for st, m in used if st != "evaluation"), sorted(used))
            refused = [e for e in ledger if e["provider"] == "openrouter" and e["outcome"].startswith("budget_exceeded")]
            check("no model call refused under the dollar cap with configured prices", not refused, len(refused))
            costs = [e for e in ledger if e["provider"] == "openrouter" and not e["outcome"].startswith("budget_exceeded")]
            check("product runtime extraction used its own model and was ledgered",
                  any(e["stage"] == "runtime" and e["model"] == RUNTIME_MODEL for e in ledger))
            check("OpenRouter usage and provider-reported cost recorded for every call",
                  all(e["cost_source"] == "provider_reported" and e["cost_usd"] == FakeOpenRouter.COST
                      and e["input_tokens"] for e in costs) and len(costs) == len(openrouter.requests),
                  (len(costs), len(openrouter.requests)))
            verifications = [json.loads(p.read_text()) for p in (harness / "orders").glob("*/verification-*.json")]
            check("independent cross-check agreed in gate mode for both releases",
                  len(verifications) == 2 and all(v["independent_crosscheck"].startswith("1 agree, 0 disagree")
                                                  for v in verifications),
                  [v.get("independent_crosscheck") for v in verifications])
            prompts = " ".join(openrouter.bodies)
        else:
            check("model calls went through the configured provider (mock endpoint), no token counts invented",
                  all(e["input_tokens"] is None for e in ledger if e["provider"] == "gemini")
                  and {"analysis", "planning"} <= set(gemini.requests), gemini.requests)
            prompts = " ".join(gemini.bodies)
        if model_provider != "openrouter-live":  # real requests are not intercepted
            check("no credential reached the model requests",
                  prompts and FACTORY_TOKEN not in prompts and APP_TOKEN not in prompts
                  and OPENROUTER_KEY not in prompts, len(prompts))
    finally:
        relay.stop()
        for server, task in servers:
            server.should_exit = True
            await task
    out.mkdir(parents=True, exist_ok=True)
    harness = work / "data" / "attempts" / "rehearsal"
    summary = {
        "business": "Fernhollow Tool Library (synthetic)",
        "elapsed_s": round(time.monotonic() - started, 1),
        "checks": [{"name": n, "passed": ok, **({"detail": d} if not ok else {})} for n, ok, d in CHECKS],
        "passed": all(ok for _, ok, _ in CHECKS),
        "questions_asked": world.questions,
        "relay_starts": relay.starts,
        "world_effects": [[t, b] for t, b in world.effects()],
        "model_provider": model_provider,
        "mocked": ["World and personas", "Relay",
                   {"openrouter": "OpenRouter endpoint", "openrouter-live": "nothing model-side (real OpenRouter)"}
                   .get(model_provider, "Gemini REST endpoint")],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    for name in ("ledger/stages.jsonl", "deliveries/events.jsonl"):
        source = harness / name
        if source.exists():
            (out / name.replace("/", "-")).write_text(source.read_text())
    for path in sorted((harness / "orders").glob("*/verification-*.json")):
        (out / f"{path.parent.name}-{path.name}").write_text(path.read_text())
    for path in sorted((harness / "orders").glob("*/product-tests-*.json")):
        (out / f"{path.parent.name}-{path.name}").write_text(path.read_text())
    for path in sorted((harness / "orders").glob("*/mold-*.json")):
        (out / f"{path.parent.name}-{path.name}").write_text(path.read_text())
    if product:
        bundle = out / "product-repo.bundle"
        bundle.unlink(missing_ok=True)
        await asyncio.to_thread(subprocess.run, ["git", "bundle", "create", "-q", str(bundle), "--all"],
                                cwd=work / "remote" / f"trp2-{product}.git", check=True)
    for path in sorted((harness / "orders").glob("*/discovery/interviews.json")):
        (out / f"{path.parents[1].name}-interviews.json").write_text(path.read_text())
    print(json.dumps({k: summary[k] for k in ("passed", "elapsed_s", "questions_asked", "relay_starts")}))
    print(f"work directory: {work}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "rehearsal")
    parser.add_argument("--model-provider", choices=("gemini", "openrouter", "openrouter-live"), default="gemini")
    parser.add_argument("--max-usd", type=float, default=0.5, help="cap for openrouter-live")
    parser.add_argument("--i-authorize-spend", action="store_true", help="required for openrouter-live")
    options = parser.parse_args()
    if options.model_provider == "openrouter-live" and not options.i_authorize_spend:
        sys.exit("openrouter-live calls real, billable models: add --i-authorize-spend (cap --max-usd).")
    sys.exit(asyncio.run(main(options.out.resolve(), options.model_provider, options.max_usd)))
