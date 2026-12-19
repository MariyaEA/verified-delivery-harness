"""One operator-authorized retry of a failed Halden change verification.

No Relay startup, inbox recovery or manual activation. The installed Relay
continues to own traffic. Keep this operator command outside its source digest.
"""

import argparse
import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from verified_delivery_harness.attempt import check_order, database, directory
from verified_delivery_harness.discovery import Discovery
from verified_delivery_harness.pipeline import RUNTIME_DIGEST
from verified_delivery_harness.repository import RepositoryManager, source_digest
from verified_delivery_harness.runtime import Runtime
from verified_delivery_harness.storage import Storage
from verified_delivery_harness.worker import Worker


class Blocked(Exception):
    """Only static, non-sensitive explanations may be printed."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def relay_check(c, product):
    base = c.execute(
        """SELECT release_json FROM releases JOIN active_releases USING(product_id,version)
           WHERE product_id=? AND version='1.0.0'""",
        (product,),
    ).fetchone()
    beat = c.execute(
        "SELECT seen,digest,sha,enabled FROM heartbeat WHERE id=1"
    ).fetchone()
    require(base and beat, "Missing base release or Relay heartbeat")
    release = json.loads(base[0])
    require(
        0 <= time.time() - beat[0] <= 30
        and beat[1] == RUNTIME_DIGEST
        and beat[2] == release["commit_sha"]
        and beat[3] == 1
        and release["notes"] == "Halden source " + RUNTIME_DIGEST,
        "Stale Relay, inactive processing or release mismatch",
    )
    require(
        not c.execute(
            "SELECT 1 FROM releases WHERE product_id=? AND version='2.0.0'", (product,)
        ).fetchone(),
        "Target already exists",
    )
    return release


def eligible(c, oid):
    row = c.execute(
        """SELECT * FROM orders WHERE order_id=? AND kind='change'
           AND state='failed' AND stage='verification' AND release_json IS NULL""",
        (oid,),
    ).fetchone()
    require(row, "Only a failed change at verification can be recovered")
    order = json.loads(row["request_json"])
    require(
        all(order[k] == row[k] for k in ("order_id", "kind", "run_id", "product_id")),
        "Order identity mismatch",
    )
    product = order["product_id"]
    pending = c.execute(
        """SELECT received_at FROM pending_changes WHERE order_id=? AND product_id=?
           AND effective_at=? AND target_version='2.0.0' AND state='failed'""",
        (oid, product, order["virtual_now"]),
    ).fetchone()
    require(pending, "Missing failed change or effective time mismatch")
    base = relay_check(c, product)
    require(
        c.execute(
            """SELECT 1 FROM orders WHERE product_id=? AND run_id=? AND kind='new_product'
           AND state='live' AND json_extract(release_json,'$.commit_sha')=?""",
            (product, order["run_id"], base["commit_sha"]),
        ).fetchone(),
        "Original live order mismatch",
    )
    if c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='change_recovery'"
    ).fetchone():
        require(
            not c.execute(
                "SELECT 1 FROM change_recovery WHERE order_id=?", (oid,)
            ).fetchone(),
            "Recovery already consumed",
        )
    return order, base, pending[0]


class RecoveryWorker(Worker):
    def __init__(self, runtime, expected):
        super().__init__(runtime.storage, runtime.process_order)
        self.expected = expected

    def claim_order(self, order_id):
        # Never expose a queued order to a second worker. The claim and
        # refreshed hold are committed together even across process races.
        with self.storage.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            order, base, received = eligible(c, order_id)
            require(order == self.expected, "Original request changed")
            c.execute("""CREATE TABLE IF NOT EXISTS change_recovery(
                order_id TEXT PRIMARY KEY,run_id TEXT,product_id TEXT,effective_at TEXT,
                received_at REAL,claimed_at REAL,base_sha TEXT,prior_note TEXT)""")
            now = time.time()
            c.execute(
                """INSERT INTO change_recovery
                SELECT order_id,run_id,product_id,?,?,?,?,note FROM orders WHERE order_id=?""",
                (order["virtual_now"], received, now, base["commit_sha"], order_id),
            )
            c.execute(
                """UPDATE pending_changes SET state='pending',received_at=?,updated_at=?
                         WHERE order_id=?""",
                (now, now, order_id),
            )
            c.execute(
                """UPDATE orders SET state='discovering',stage='recovery',
                         updated_at=CURRENT_TIMESTAMP WHERE order_id=?""",
                (order_id,),
            )
            return order


async def live_check(order, deadline):
    require(time.time() < deadline, "Operator deadline passed")
    view = await Discovery(order).client.call_tool("view")
    require(view.get("ok") is True, "Cannot verify live phase")
    run = view["data"]["run"]
    phase = run["phase"]
    require(
        run["ended"] is False
        and phase["id"] in ("acceptance", "shift")
        and phase["deadline_passed"] is False
        and phase.get("terminal", False) is False
        and time.time() < deadline,
        "No active acceptance shift or deadline passed",
    )
    for key in ("id", "run_id"):
        if key in run:
            require(run[key] == order["run_id"], "World run mismatch")


def failure_summary(output, code, suite):
    # Only test identifiers and source locations. Never include arguments,
    # parameter values, exception text, request bodies or captured logs.
    text = output.decode(errors="replace")
    return {
        "suite": suite,
        "exit": code,
        "failures": re.findall(
            r"^(?:FAILED|ERROR) (tests/test_\w+\.py(?:::\w+)*)", text, re.MULTILINE
        )[:50],
        "locations": re.findall(r"^(tests/test_\w+\.py:\d+):", text, re.MULTILINE)[:50],
    }


class RecoveryRepository(RepositoryManager):
    def __init__(self, storage, order, deadline, evidence):
        super().__init__()
        self.storage = storage
        self.order = order
        self.deadline = deadline
        self.evidence = evidence

    async def run(self, *args, cwd=None):
        if args[:3] != (sys.executable, "-m", "pytest"):
            return await super().run(*args, cwd=cwd)
        # Same two invocations as RepositoryManager.verify. Give this retry
        # a private pytest cache, preserving the failed run's lastfailed.
        suite = "policy" if "tests/test_halden.py" in args else "integration"
        scratch = self.evidence / "tmp"
        scratch.mkdir(exist_ok=True, mode=0o700)
        env = {
            **os.environ,
            "PYTHONPATH": str(Path(cwd).resolve() / "src"),
            "PYTHON_DOTENV_DISABLED": "1",
            "TMPDIR": str(scratch),
        }
        env.pop("PYTEST_ADDOPTS", None)
        proc = await asyncio.create_subprocess_exec(
            *args,
            "--tb=short",
            "-o",
            f"cache_dir={self.evidence / 'pytest-cache'}",
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            output, _ = await asyncio.wait_for(proc.communicate(), timeout=180)
        except (TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            (self.evidence / "verification-failure.json").write_text(
                json.dumps({"suite": suite, "interrupted": True})
            )
            raise
        if proc.returncode:
            (self.evidence / "verification-failure.json").write_text(
                json.dumps(failure_summary(output, proc.returncode, suite), indent=2)
            )
            raise RuntimeError("Product verification failed")
        return output.decode().strip()

    async def publish(self, **kwargs):
        await live_check(self.order, self.deadline)
        with self.storage.connection() as c:
            relay_check(c, self.order["product_id"])
        require(
            source_digest(kwargs["path"] / "src/verified_delivery_harness")
            == RUNTIME_DIGEST == source_digest(),
            "Runtime changed during verification",
        )
        release = await super().publish(**kwargs)
        await live_check(self.order, self.deadline)
        return release


async def recover(storage, order, deadline):
    check_order(storage, order)
    oid = order["order_id"]
    with storage.connection() as c:
        saved, base, _ = eligible(c, oid)
    require(order == saved, "Original request changed")
    require(time.time() < deadline, "Operator deadline passed")
    evidence = (directory() / "change-recovery" / "2.0.0").resolve()
    require(not evidence.exists(), "Retry evidence already exists")
    repo = RecoveryRepository(storage, order, deadline, evidence)
    path = repo.root / repo.product_name(order["product_id"])
    require(
        (path / ".git").is_dir()
        and await repo.run("git", "rev-parse", "HEAD", cwd=path) == base["commit_sha"],
        "Product checkout differs from base",
    )
    require(
        await repo.run("git", "branch", "--show-current", cwd=path) == "main"
        and not await repo.run("git", "diff", "--cached", "--name-only", cwd=path),
        "Unexpected branch or staged product changes",
    )
    require(
        source_digest(path / "src/verified_delivery_harness") == RUNTIME_DIGEST,
        "Product runtime differs from Relay",
    )
    await live_check(order, deadline)
    runtime = Runtime(storage)
    runtime.pipeline.repositories = repo
    worker = RecoveryWorker(runtime, order)
    process = worker.processor

    async def preserve_and_process(original):
        evidence.mkdir(mode=0o700, parents=True)
        for file in (
            path / "VERSION",
            path / "VERIFICATION.txt",
            path / ".pytest_cache/v/cache/lastfailed",
            path / ".pytest_cache/v/cache/nodeids",
            path / "tests/test_fifth_availability.py",
            directory() / "discovery/change_decision.json",
            directory() / "discovery/change_page.json",
            directory() / "world-schemas/latest.json",
        ):
            if file.is_file():
                shutil.copy2(file, evidence / file.name)
        return await process(original)

    worker.processor = preserve_and_process
    require(
        await worker.process_order(oid),
        "Recovery failed. Inspect order stage and private evidence",
    )
    require(storage.get_order(oid)["state"] == "live", "Live status unconfirmed")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order", required=True)
    parser.add_argument("--confirm-permitted", action="store_true")
    parser.add_argument("--deadline", type=datetime.fromisoformat)
    args = parser.parse_args()
    with closing(
        sqlite3.connect(database().resolve().as_uri() + "?mode=ro", uri=True)
    ) as c:
        c.row_factory = sqlite3.Row
        order, base, _ = eligible(c, args.order)
    print(
        "Eligible locally",
        args.order,
        order["run_id"],
        order["product_id"],
        order["virtual_now"],
        base["version"],
        flush=True,
    )
    if not args.confirm_permitted:
        print("Read-only check only. No World call or recovery performed.")
        return
    require(
        args.deadline
        and args.deadline.tzinfo
        and args.deadline.timestamp() > time.time(),
        "Supply a future deadline with UTC offset",
    )
    await recover(Storage(str(database())), order, args.deadline.timestamp())
    print("Recovery complete. Verified, published, activated and reported.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Blocked as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - never print payloads
        raise SystemExit("Recovery stopped: " + type(exc).__name__) from None
