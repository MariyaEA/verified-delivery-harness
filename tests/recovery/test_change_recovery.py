"""Offline operator tests. Real pipeline, isolated product and local bare remote."""

import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from verified_delivery_harness.attempt import directory
from verified_delivery_harness.repository import RepositoryManager
from verified_delivery_harness.world_client import WorldClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "scripts"))
import recover_change as recovery
from test_change_live import EFFECTIVE
from test_change_live import change as change  # noqa: PLC0414
from test_traffic import line, ok

OID = "halden-change-1"


@pytest_asyncio.fixture
async def failed(change, monkeypatch, tmp_path):
    desk = change
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Offline")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.invalid")
    repo = desk.runtime.pipeline.repositories
    path = await repo.prepare("P")
    repo.copy_application(path)
    await repo.run("git", "add", ".", cwd=path)
    await repo.run("git", "commit", "-m", "base", cwd=path)
    sha = await repo.run("git", "rev-parse", "HEAD", cwd=path)
    remote = str(tmp_path / "remote.git")
    await repo.run("git", "init", "--bare", remote)
    base = desk.app.deployment.active_release("P")
    base.update(commit_sha=sha, notes="Halden source " + recovery.RUNTIME_DIGEST)
    with desk.db.connection() as c:
        c.execute("UPDATE releases SET release_json=?", (json.dumps(base),))
        c.execute("ALTER TABLE heartbeat ADD COLUMN sha TEXT")
        c.execute("ALTER TABLE heartbeat ADD COLUMN enabled INTEGER")
        c.execute("UPDATE heartbeat SET sha=?,enabled=1,seen=?", (sha, time.time()))
    desk.db.update_order("halden-order-1", "live", "serving", release=base)
    repo.verify = AsyncMock(side_effect=RuntimeError("original verification failure"))
    assert not await desk.runtime.worker.process_order(OID)
    desk.saved = json.loads(desk.db.get_order(OID)["request_json"])
    desk.path = path
    desk.remote = remote
    desk.phase = {"id": "acceptance", "deadline_passed": False}
    original_call = WorldClient.call_tool

    async def world(client, name, arguments=None):
        if name == "view":
            return {
                "ok": True,
                "data": {
                    "run": {
                        "id": "run",
                        "ended": False,
                        "phase": desk.phase,
                    }
                },
            }
        if name == "ask_person":
            return {"ok": True, "data": {"reply": "Offline"}}
        return await original_call(client, name, arguments)

    monkeypatch.setattr(WorldClient, "call_tool", world)
    original = recovery.RecoveryRepository.run

    async def local(self, *args, cwd=None):
        if args[0] == "gh":
            assert args[1:3] == ("repo", "view")
            return "PUBLIC"
        if args[:2] == ("git", "push"):
            return await repo.run("git", "push", remote, "main", cwd=cwd)
        if args[:2] == ("git", "ls-remote"):
            return await repo.run("git", "ls-remote", remote, "refs/heads/main")
        return await original(self, *args, cwd=cwd)

    monkeypatch.setattr(recovery.RecoveryRepository, "run", local)
    return desk


@pytest.mark.asyncio
async def test_recover_live_change_once(failed, monkeypatch):
    desk = failed
    desk.app.early_defer = 0.1
    desk.app.hold_poll = 0.01
    desk.item.update(line(25801))
    previous = await desk.send("prior", days=10, ticket="prior")
    approval = desk.app.approvals.get("P", "A")
    assert approval["state"] == "pending"
    desk.item.update(line(10000))
    with desk.db.connection() as c:
        keys = list(map(tuple, c.execute("SELECT * FROM effects")))
    entered, resume = asyncio.Event(), asyncio.Event()
    verify = RepositoryManager.verify

    async def gated(self, path):
        entered.set()
        await resume.wait()
        return await verify(self, path)

    monkeypatch.setattr(recovery.RecoveryRepository, "verify", gated)

    async def heartbeat():
        while True:
            with desk.db.connection() as c:
                c.execute("UPDATE heartbeat SET seen=?", (time.time(),))
            await asyncio.sleep(1)

    pulse = asyncio.create_task(heartbeat())
    try:
        end = time.time() + 300
        first = asyncio.create_task(recovery.recover(desk.db, desk.saved, end))
        await asyncio.wait_for(entered.wait(), 5)
        with pytest.raises(recovery.Blocked):
            await recovery.recover(desk.db, desk.saved, end)
        assert desk.db.get_order(OID)["stage"] == "verification"
        result = await desk.send("during", days=40, ticket="during")
        assert result["status"] == "deferred" and not desk.payments()
        assert await desk.send("prior", days=10, ticket="prior") == previous
        assert not desk.notifications
        with desk.db.connection() as c:
            assert tuple(
                c.execute(
                    "SELECT held,attempts FROM inbox WHERE rid='during'"
                ).fetchone()
            ) == (1, 0)
        resume.set()
        await first
        await asyncio.gather(*list(desk.app.tasks.values()))
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
    sha = await desk.runtime.pipeline.repositories.run(
        "git", "--git-dir", desk.remote, "rev-parse", "refs/heads/main"
    )
    assert desk.notifications == [
        {"order_id": OID, "version": "2.0.0", "commit_sha": sha}
    ]
    assert desk.db.get_order(OID)["state"] == "live"
    assert json.loads(desk.db.get_order(OID)["request_json"]) == desk.saved
    assert desk.app.approvals.get("P", "A") == approval
    assert desk.payments() == [("payments_refund", 9200)]
    assert await desk.send("during", days=40, ticket="during") == result
    with desk.db.connection() as c:
        assert set(keys) <= set(map(tuple, c.execute("SELECT * FROM effects")))
        assert (
            c.execute(
                "SELECT activated_at FROM releases WHERE version='2.0.0'"
            ).fetchone()[0]
            == EFFECTIVE
        )
        assert c.execute("SELECT COUNT(*) FROM change_recovery").fetchone()[0] == 1
    assert (desk.path / "VERIFICATION.txt").read_text().count("passed") == 2
    desk.item.update(line(25801))
    desk.get_approval = AsyncMock(
        return_value=ok(
            approval_id="A", subject="prior", amount=25001, status="approved"
        )
    )
    await asyncio.gather(desk.webhook("a"), desk.webhook("b"))
    assert desk.payments() == [("payments_refund", 9200), ("payments_refund", 25001)]


@pytest.mark.asyncio
async def test_failure_is_sanitized_and_cannot_repeat(failed, monkeypatch):
    desk = failed
    cache = desk.path / ".pytest_cache/v/cache/lastfailed"
    cache.parent.mkdir(parents=True)
    cache.write_text('{"original":true}')
    copy = RepositoryManager.copy_application

    def broken(self, path):
        copy(self, path)
        (path / "tests/test_halden.py").write_text(
            "def test_broken():\n    assert False, 'secret-payload'\n"
        )

    monkeypatch.setattr(recovery.RecoveryRepository, "copy_application", broken)
    with pytest.raises(recovery.Blocked, match="Recovery failed"):
        await recovery.recover(desk.db, desk.saved, time.time() + 300)
    evidence = directory() / "change-recovery/2.0.0"
    report = (evidence / "verification-failure.json").read_text()
    assert "secret-payload" not in report and "test_broken" in report
    assert (
        cache.read_text()
        == (evidence / "lastfailed").read_text()
        == '{"original":true}'
    )
    assert desk.db.get_order(OID)["stage"] == "verification"
    assert desk.app.deployment.active_release("P")["version"] == "1.0.0"
    assert desk.app.deployment.policy_for("P", EFFECTIVE)[0] == "failed"
    assert not desk.notifications
    with pytest.raises(recovery.Blocked, match="already consumed"):
        await recovery.recover(desk.db, desk.saved, time.time() + 300)


@pytest.mark.asyncio
async def test_closed_phase_and_identity_mismatch_never_claim(failed):
    desk = failed
    for key in ("order_id", "run_id", "product_id", "virtual_now"):
        with pytest.raises((recovery.Blocked, ValueError)):
            await recovery.recover(
                desk.db, {**desk.saved, key: "different"}, time.time() + 300
            )
    desk.phase["deadline_passed"] = True
    with pytest.raises(recovery.Blocked, match="active acceptance"):
        await recovery.recover(desk.db, desk.saved, time.time() + 300)
    with desk.db.connection() as c:
        assert recovery.eligible(c, OID)[0] == desk.saved
    assert not desk.notifications


@pytest.mark.asyncio
async def test_simultaneous_claims_are_exclusive(failed):
    desk = failed

    def claim():
        try:
            return recovery.RecoveryWorker(desk.runtime, desk.saved).claim_order(OID)
        except recovery.Blocked:
            return None

    outcomes = await asyncio.gather(asyncio.to_thread(claim), asyncio.to_thread(claim))
    assert outcomes.count(desk.saved) == outcomes.count(None) == 1
    assert desk.app.deployment.policy_for("P", EFFECTIVE)[0] == "pending"
    assert not desk.notifications


@pytest.mark.asyncio
async def test_dry_run_is_local_and_read_only(failed, monkeypatch):
    monkeypatch.setattr(recovery, "database", lambda: Path(failed.db.db_path))
    monkeypatch.setattr(sys, "argv", ["recover_change.py", "--order", OID])
    call = AsyncMock(side_effect=AssertionError("no World calls in preflight"))
    monkeypatch.setattr(WorldClient, "call_tool", call)
    await recovery.main()
    call.assert_not_awaited()
    assert failed.db.get_order(OID)["state"] == "failed"
    assert not (directory() / "change-recovery").exists()


@pytest.mark.asyncio
async def test_phase_ends_during_verification(failed, monkeypatch):
    async def close(self, path):
        failed.phase["terminal"] = True
        return "isolated simulated verification"

    monkeypatch.setattr(recovery.RecoveryRepository, "verify", close)
    publish = AsyncMock()
    monkeypatch.setattr(RepositoryManager, "publish", publish)
    with pytest.raises(recovery.Blocked, match="Recovery failed"):
        await recovery.recover(failed.db, failed.saved, time.time() + 300)
    publish.assert_not_awaited()
    assert not failed.notifications
    assert failed.app.deployment.active_release("P")["version"] == "1.0.0"
