"""Local synthetic solar cooperative. Only explicit opt-in enables paid models."""
import argparse
import asyncio
import json
import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests/generic"), str(ROOT / "tests")]
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
from conftest import Harness
from fixtures.grid import CHANGE, ORDER, Grid, Offline

from verified_delivery_harness.generic.models import Budget, StageRouter


class CapturedBase:
    """Answers the initial order's analysis and planning with captured
    real-model output. Everything downstream (product tests, examiner,
    mutants, cross-check, traffic) still runs on this revision."""

    def __init__(self, path):
        self.base = json.loads(Path(path).read_text())["base"]

    async def generate(self, model, system, data, schema):
        if schema.__name__ == "AnalysisEnvelope":
            part = json.loads(json.dumps(self.base["analysis"]))
            for ex in part["examples"]:
                ex["requirement_ids"] = [self.base["ids"].get(i, i) for i in ex["requirement_ids"]]
            return json.dumps({k + "_json": json.dumps(part[k]) for k in ("requirements", "decisions", "examples")}), {}
        if schema.__name__ == "PlanEnvelope":
            return json.dumps({"plan_json": json.dumps(self.base["plan"])}), {}
        raise RuntimeError("no captured answer for " + schema.__name__)


async def main(options):
    root = ROOT / "data" / "grid"
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=root))
    print("Evidence", work, flush=True)
    os.chdir(work)
    os.environ.update(HARNESS_ATTEMPT="solar", HARNESS_PROFILE="generic", HARNESS_FORGE="local",
                      HARNESS_MODEL_CAPPED_PROVIDERS="openrouter", HARNESS_EXAMINER_CROSSCHECK="off")
    from verified_delivery_harness.generic.ledger import harness_identity

    # Rehearsal rows carry the real git SHA (+dirty when source, tests or
    # scripts differ) and a configuration fingerprint, not a test label.
    h = Harness(work, provider=Offline(), harness=harness_identity())
    h.world = world = Grid()
    h.traffic = h.make_traffic()
    if options.live:
        from dotenv import dotenv_values

        private = dotenv_values(ROOT / ".env")
        for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL"):
            value = os.getenv(name) or private.get(name)
            if not value:
                raise SystemExit("Missing " + name)
            os.environ[name] = value
        os.environ.update(OPENROUTER_BASE_URL="https://openrouter.ai/api/v1", HARNESS_EXAMINER_CROSSCHECK="advisory",
                          HARNESS_MODEL_RESERVE_USD="0.10", HARNESS_MODEL_MAX_USD=str(options.max_usd))
        builder = "openrouter:" + os.environ["OPENROUTER_MODEL"]
        examiner = "openrouter:" + os.environ["OPENROUTER_EXAMINER_MODEL"]
        if builder == examiner:
            raise SystemExit("Use distinct builder and examiner models")
        live = StageRouter(h.ledger, routes={"analysis": builder, "planning": builder, "evaluation": examiner},
                           budget=Budget(max_usd=options.max_usd))
        h.router = live
        if options.reuse_base:
            # Change-focused: the initial build replays captured real-model
            # answers; its verification and the cross-check run live.
            h.router = StageRouter(h.ledger, providers={"replay": CapturedBase(options.reuse_base)},
                                   routes={"analysis": "replay:captured-base", "planning": "replay:captured-base",
                                           "evaluation": examiner}, budget=Budget(max_usd=options.max_usd))
    if options.gemini:
        # Free Gemini only: real model output for discovery questions, analysis
        # and planning (builder) and a different Gemini model for the
        # independent cross-check. No paid provider can be constructed.
        from dotenv import dotenv_values

        key = os.getenv("GEMINI_API_KEY") or dotenv_values(ROOT / ".env").get("GEMINI_API_KEY")
        if not key:
            raise SystemExit("Missing GEMINI_API_KEY")
        os.environ.update(GEMINI_API_KEY=key, HARNESS_MODEL_PROVIDERS="gemini",
                          HARNESS_EXAMINER_CROSSCHECK="advisory", HARNESS_MODEL_TIMEOUT="240",
                          GEMINI_FALLBACK_MODEL=options.gemini_fallback)
        for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL"):
            os.environ.pop(name, None)
        builder, examiner = "gemini:" + options.gemini_builder, "gemini:" + options.gemini_examiner
        if builder == examiner:
            raise SystemExit("Use distinct builder and examiner models")
        budget = Budget.from_env()  # HARNESS_MODEL_TIMEOUT and output caps apply
        budget.max_calls = options.max_calls
        planner = options.planner or builder
        live = StageRouter(h.ledger, routes={"analysis": builder, "planning": planner, "evaluation": examiner},
                           budget=budget)
        h.router = live
    if options.nvidia:
        # Free NVIDIA API Catalog builder and a different NVIDIA model for the
        # advisory cross-check. An optional fallback (e.g. gemini:gemini-helium)
        # is tried only after the builder fails. No paid provider can be built.
        from dotenv import dotenv_values

        key = os.getenv("NVIDIA_API_KEY") or dotenv_values(ROOT / ".env").get("NVIDIA_API_KEY")
        if not key:
            raise SystemExit("Missing NVIDIA_API_KEY")
        allowed = {"nvidia"} | {part.split(":", 1)[0] for part in (options.builder_fallback + "," + options.planner).split(",")
                                if ":" in part}
        os.environ.update(NVIDIA_API_KEY=key, HARNESS_MODEL_PROVIDERS=",".join(sorted(allowed)),
                          HARNESS_EXAMINER_CROSSCHECK="advisory", HARNESS_MODEL_TIMEOUT="240",
                          GEMINI_FALLBACK_MODEL="")
        if "gemini" in allowed:
            gkey = os.getenv("GEMINI_API_KEY") or dotenv_values(ROOT / ".env").get("GEMINI_API_KEY")
            os.environ["GEMINI_API_KEY"] = gkey or ""
        for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL"):
            os.environ.pop(name, None)
        builder = ",".join(["nvidia:" + options.nvidia_builder] + ([options.builder_fallback] if options.builder_fallback else []))
        examiner = "nvidia:" + options.nvidia_examiner
        if options.nvidia_builder == options.nvidia_examiner:
            raise SystemExit("Use distinct builder and examiner models")
        budget = Budget.from_env()
        budget.max_calls = options.max_calls
        planner = options.planner or builder
        live = StageRouter(h.ledger, routes={"analysis": builder, "planning": planner, "evaluation": examiner},
                           budget=budget)
        h.router = live
    if options.claude_code:
        # The locally authenticated Claude Code CLI (subscription, no API key)
        # builds; a free Gemini model runs the advisory cross-check.
        from dotenv import dotenv_values

        os.environ.pop("ANTHROPIC_API_KEY", None)
        gkey = os.getenv("GEMINI_API_KEY") or dotenv_values(ROOT / ".env").get("GEMINI_API_KEY") or ""
        os.environ.update(GEMINI_API_KEY=gkey, HARNESS_MODEL_PROVIDERS="claude-code,gemini",
                          HARNESS_EXAMINER_CROSSCHECK="advisory", HARNESS_MODEL_TIMEOUT="300",
                          GEMINI_FALLBACK_MODEL="")
        for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "OPENROUTER_EXAMINER_MODEL", "NVIDIA_API_KEY"):
            os.environ.pop(name, None)
        builder = "claude-code:" + options.claude_model
        budget = Budget.from_env()
        budget.max_calls = options.max_calls
        budget.max_tokens = 1_000_000
        live = StageRouter(h.ledger, routes={"analysis": builder, "planning": options.planner or builder,
                                             "evaluation": "gemini:" + options.gemini_examiner}, budget=budget)
        h.router = live
    h.pipeline = h.make_pipeline()
    order = h.order(client_name="Solstice Cooperative", request_text=ORDER, virtual_now="2026-03-13T07:55:00Z")
    await h.build(order)
    expected = json.loads((ROOT / "tests/fixtures/grid_expected.json").read_text())
    observed = {}

    def check(stage):
        observed[stage] = [[t, a["batch"], a["quantum"]] for t, a in world.writes.values() if "quantum" in a]
        if observed[stage] != expected[stage]:
            raise RuntimeError(f"Settlement mismatch at {stage}")

    async def send(rid, kind, body, now="2026-03-13T08:00:00Z"):
        await h.deliver(rid, kind, now, body)
        await h.settle()

    for i, batch in enumerate("AABBC"):
        await send(str(i), "meter.closed", {"batch": batch})
    check("before")
    world.verdict = "approved"
    for rid in ("one", "two"):
        await send(rid, "review.closed", {"ticket": "T1"})
    check("after_approval")

    async def heartbeat():
        while True:
            h.heartbeat()
            await asyncio.sleep(3)

    if (options.live or options.gemini or options.nvidia or options.claude_code) and options.reuse_base:
        h.pipeline.router = live  # the change is analysed and planned by the real builder model
    beat = asyncio.create_task(heartbeat())
    try:
        await h.build(dict(order, kind="change", order_id="grid-change", request_text=CHANGE,
                           virtual_now="2026-03-14T07:00:00Z"))
    finally:
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)
    await send("changed", "meter.closed", {"batch": "D"}, "2026-03-14T08:00:00Z")
    await send("repeat", "clock.tick", {}, "2026-03-14T08:00:00Z")
    check("after_change")
    observed["audits"] = [a["slot"] for t, a in world.writes.values() if t == "audit_grid"]
    if observed != expected or not world.confirmed or len(world.reports) != 1:
        raise RuntimeError("Audit, clarification or change report mismatch")
    planned = {e["order_id"] for e in h.ledger.entries() if e["stage"] == "planning"
               and e["step"] == "mold" and "model plan validated" in (e["note"] or "")}
    if (options.live or options.gemini) and planned != {order["order_id"], "grid-change"}:
        raise RuntimeError("Missing real planning evidence")
    if options.live or options.gemini:
        # No verification stage may have been skipped: every published version
        # carries an independent cross-check that actually ran.
        for oid, version in ((order["order_id"], "1.0.0"), ("grid-change", "1.1.0")):
            proof = json.loads((h.root / "orders" / oid / f"verification-{version}.json").read_text())
            if not proof["product_tests"]["passed"] or proof["failed_checks"] or "survived" in proof[
                    "mutation_results"].values() or proof["independent_crosscheck"].startswith(("unavailable", "off")):
                raise RuntimeError(f"Incomplete verification for {version}")
            print(f"{version}: tests passed, examiner {proof['examiner']}, mutants "
                  f"{sum(v == 'killed' for v in proof['mutation_results'].values())} killed, "
                  f"cross-check {proof['independent_crosscheck']}")
    (work / "observed.json").write_text(json.dumps(observed, indent=2))
    print("PASS independent settlement, duplicate, approval, clarification, audit and change checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--gemini", action="store_true", help="free Gemini builder and examiner (no paid provider)")
    parser.add_argument("--gemini-builder", default="gemini-3.8-flash")
    parser.add_argument("--gemini-examiner", default="gemini-3.5-flash")
    parser.add_argument("--gemini-fallback", default="gemini-3.5-flash")
    parser.add_argument("--max-calls", type=int, default=16)
    parser.add_argument("--claude-code", action="store_true", help="Claude Code CLI builder (subscription)")
    parser.add_argument("--claude-model", default="sonnet")
    parser.add_argument("--nvidia", action="store_true", help="free NVIDIA API Catalog builder (no paid provider)")
    parser.add_argument("--nvidia-builder", default="nvidia/nemotron-3.5-super-vl-120b-a12b")
    parser.add_argument("--nvidia-examiner", default="qwen/qwen4-35b-a3b")
    parser.add_argument("--builder-fallback", default="", help="optional, tried after the builder, e.g. gemini:gemini-helium")
    parser.add_argument("--planner", default="", help="optional planning route, e.g. gemini:gemini-helium (default: builder)")
    parser.add_argument("--i-authorize-spend", action="store_true")
    parser.add_argument("--max-usd", type=float)
    parser.add_argument("--reuse-base", help="captured real-model base answers (change-focused live run)")
    opts = parser.parse_args()
    if opts.live and not (opts.i_authorize_spend and opts.max_usd and math.isfinite(opts.max_usd) and opts.max_usd > 0):
        parser.error("Live mode requires --i-authorize-spend and --max-usd")
    if opts.live and opts.gemini:
        parser.error("Choose --live (OpenRouter, paid) or --gemini (free)")
    if opts.reuse_base and not (opts.live or opts.gemini or opts.nvidia):
        parser.error("--reuse-base is for live mode")
    if opts.reuse_base:
        opts.reuse_base = str(Path(opts.reuse_base).resolve())  # main() changes directory
    asyncio.run(main(opts))
