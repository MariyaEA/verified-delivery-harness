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


async def main(options):
    root = ROOT / "data" / "grid"
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=root))
    print("Evidence", work, flush=True)
    os.chdir(work)
    os.environ.update(HARNESS_ATTEMPT="solar", HARNESS_PROFILE="generic", HARNESS_FORGE="local",
                      HARNESS_MODEL_CAPPED_PROVIDERS="openrouter", HARNESS_EXAMINER_CROSSCHECK="off")
    h = Harness(work, provider=Offline())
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
        h.router = StageRouter(h.ledger, routes={"analysis": builder, "planning": builder, "evaluation": examiner},
                               budget=Budget(max_usd=options.max_usd))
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
    if options.live and {e["order_id"] for e in h.ledger.entries() if e["stage"] == "planning"
                         and e["step"] == "mold" and "model plan validated" in (e["note"] or "")} != {
                             order["order_id"], "grid-change"}:
        raise RuntimeError("Missing real planning evidence")
    (work / "observed.json").write_text(json.dumps(observed, indent=2))
    print("PASS independent settlement, duplicate, approval, clarification, audit and change checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--i-authorize-spend", action="store_true")
    parser.add_argument("--max-usd", type=float)
    opts = parser.parse_args()
    if opts.live and not (opts.i_authorize_spend and opts.max_usd and math.isfinite(opts.max_usd) and opts.max_usd > 0):
        parser.error("Live mode requires --i-authorize-spend and --max-usd")
    asyncio.run(main(opts))
