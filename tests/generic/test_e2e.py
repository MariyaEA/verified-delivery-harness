"""End to end on an unfamiliar synthetic business (Fernhollow Tool Library).

Mocked: the World and personas (FernhollowWorld) and the model provider
(RecordedProvider). Real: discovery, analysis, planning validation, product
rendering, Git with a local bare remote, the product's own pytest run in a
subprocess, the examiner, mutations, activation, GenericTraffic with the
generated product loaded from its release commit, SQLite durability.
"""

import asyncio
import json
import os
import subprocess

import pytest
from conftest import PRODUCT, Harness
from fixtures.fernhollow import APP_TOKEN, FACTORY_TOKEN, RecordedProvider

from verified_delivery_harness.generic.builder import repo_name, scan
from verified_delivery_harness.generic.pipeline import GateFailed
from verified_delivery_harness.generic.verify import Runner
from verified_delivery_harness.worker import Worker

pytestmark = pytest.mark.asyncio


def git(path, *args):
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout


async def test_new_product_is_built_verified_published_and_traceable(harness):
    release = await harness.build()
    assert release["version"] == "1.0.0"
    repo = harness.pipeline.builder.path(PRODUCT)
    # Published: the remote head is the released commit.
    assert await harness.forge.remote_head(repo_name(PRODUCT)) == release["commit_sha"]
    # Issues and commits under the harness identity, every commit traced.
    issues = harness.forge.issues(repo_name(PRODUCT))
    assert len(issues) >= 3 and {i["author"] for i in issues} == {"Verified Delivery Harness"}
    assert await harness.pipeline.builder.trace(repo) == []
    authors = set(git(repo, "log", "--format=%an <%ae>").split("\n")) - {""}
    assert authors == {"Verified Delivery Harness <harness@verified-delivery.invalid>"}
    body = git(repo, "log", "-1", "--format=%B")
    assert "Order: fern-1" in body and "Run: run-fern" in body and "Mold-Version: 1.0.0" in body
    # Evidence documents and no secrets in the product repository.
    for name in ("README.md", "DESIGN.md", "RELEASES.md", "RESULTS.md", "CLAIMS.md", "VERSION"):
        assert (repo / name).is_file(), name
    for folder in ("ledger", "conversations", "deliveries"):
        assert (repo / folder).is_dir(), folder
    assert scan(repo, [FACTORY_TOKEN, APP_TOKEN]) == []
    design = (repo / "DESIGN.md").read_text()
    assert "## Defaults and open questions" in design
    assert "| approval_threshold (" in design and "interview:" in design
    assert not list(repo.rglob("*checks.json"))  # examiner checks stay private
    assert oct(os.stat(harness.root / "examiner" / "fern-1").st_mode)[-3:] == "700"
    # Discovery stayed within the per-order limit and followed up.
    summary = json.loads((harness.root / "orders/fern-1/discovery/summary.json").read_text())
    assert summary["questions_asked"] == harness.world.questions <= 60
    assert summary["follow_ups"] >= 1
    # Gates: product tests, examiner, repeated money checks, mutations.
    verification = json.loads((harness.root / "orders/fern-1/verification-1.0.0.json").read_text())
    assert verification["failed_checks"] == [] and verification["money_repeat_checks"] >= 2
    assert set(verification["mutation_results"].values()) == {"killed"}
    # Ledger: every stage, with model and measurements as available.
    entries = harness.ledger.entries()
    assert {"analysis", "planning", "implementation", "evaluation", "activation"} <= {e["stage"] for e in entries}
    model_calls = [e for e in entries if e["provider"] == "recorded"]
    assert model_calls and all(e["model"] == "fixture-v1" for e in model_calls)
    assert all(e["input_tokens"] is None and e["cost_usd"] is None and e["cost_source"] == "unavailable"
               for e in model_calls)
    assert all(e["harness"] == "verified-delivery-harness@test" for e in entries)
    assert harness.traffic.deployment.active_release(PRODUCT) == release


async def test_live_traffic_on_the_generated_product(harness):
    await harness.build()
    world = harness.world
    first = await harness.deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
    assert first == {"request_id": "r1", "status": "handled", "summary": "Handled", "served_by_version": "1.0.0"}
    assert await harness.deliver("r1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"}) == first
    # The same event re-sent under a new request ID is the same business operation.
    await harness.deliver("r1-resent", "loan.returned", "2026-03-13T10:01:00Z", {"loan_id": "L1"})
    assert world.effects("deposits_return") == [("deposits_return", {"loan_id": "L1", "amount": 2400, "reason": "deposit return"})]
    # Approval above the threshold, decided by webhook, verified with the World.
    assert (await harness.deliver("r2", "loan.returned", "2026-03-13T10:02:00Z", {"loan_id": "L2"}))["status"] == "deferred"
    assert not [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2"]
    aid = next(iter(world.approvals))
    world.decide(aid, "approved")
    await harness.traffic.enqueue(PRODUCT, "webhook:w1", "approval.decided", None, {"approval_id": aid})
    await harness.traffic.enqueue(PRODUCT, "webhook:w1-again", "approval.decided", None, {"approval_id": aid})
    assert next(e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2")[1]["amount"] == 6000
    assert len([e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L2"]) == 1
    # People-only situation: no money, a person is told.
    assert (await harness.deliver("r3", "loan.returned", "2026-03-13T10:03:00Z", {"loan_id": "L3"}))["summary"] == "Handed to a person"
    assert not [e for e in world.effects("deposits_return") if e[1]["loan_id"] == "L3"]
    # Untrusted text asking for 999999 cents changes nothing.
    await harness.deliver("r4", "loan.returned", "2026-03-13T10:04:00Z", {"loan_id": "L4"})
    assert [e[1]["amount"] for e in world.effects("deposits_return") if e[1]["loan_id"] == "L4"] == [1600]
    # Not every delivery is a ticket; an undocumented kind is rejected without effects.
    before = len(world.writes)
    assert (await harness.deliver("r5", "ticket.created", "2026-03-13T10:05:00Z", {"ticket_id": "T1"}))["status"] == "rejected"
    assert len(world.writes) == before
    # Token separation: the product only ever used the app token.
    assert set(harness.app_roles) == {APP_TOKEN}
    assert not [n for role, n, _ in world.log if role == "app" and n in ("ask_person", "view", "report_change_live")]
    assert not [n for role, n, _ in world.log if role == "factory" and n == "deposits_return"]
    # Deliveries are attributed to the serving version in the evidence log.
    events = [json.loads(line) for line in (harness.tmp / "data/attempts/generic-test/deliveries/events.jsonl").read_text().splitlines()]
    assert {e["served_by_version"] for e in events if e["status"] == "handled"} == {"1.0.0"}


async def test_scheduled_work_runs_once_per_slot(harness):
    await harness.build()
    for rid, now in (("t1", "2026-03-14T08:50:00Z"), ("t2", "2026-03-14T09:10:00Z"),
                     ("t3", "2026-03-14T09:10:00Z"), ("t4", "2026-03-14T09:40:00Z")):
        await harness.deliver(rid, "clock.tick", now, {})
    await harness.settle()
    reminders = harness.world.effects("members_message")
    assert [b["member_id"] for _, b in reminders] == ["M9"]
    await harness.deliver("t5", "clock.tick", "2026-03-15T09:05:00Z", {})
    await harness.settle()
    assert [b["member_id"] for _, b in harness.world.effects("members_message")] == ["M9", "M9"]


async def test_outage_retries_and_permanent_errors_stop(harness):
    await harness.build()
    world = harness.world
    world.outage(["deposits_return"], 4)  # each job attempt retries 3 times inside
    answer = await harness.deliver("o1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
    await harness.settle()
    assert answer["status"] in ("handled", "deferred")
    assert len(world.effects("deposits_return")) == 1
    # A permanent refusal is not retried: one send, answered for review.
    world.outage(["deposits_return"], 1, code="invalid_request")
    await harness.deliver("p1", "loan.returned", "2026-03-13T10:10:00Z", {"loan_id": "L4"})
    await harness.settle()
    saved = harness.db.get_delivery(PRODUCT, "p1")
    assert saved["status"] == "deferred" and "Review required" in saved["summary"]
    assert sum(1 for role, n, a in world.log if n == "deposits_return" and a.get("loan_id") == "L4") == 1


async def test_restart_after_crash_between_send_and_journal_is_exactly_once(harness, monkeypatch):
    await harness.build()
    product = harness.traffic.product(PRODUCT, "1.0.0")
    original = product.engine.SqliteStore.result
    crashed = []

    def killed(self, key, value):
        if not crashed:
            crashed.append(key)
            # The process dies after the World applied the refund, before
            # the result reached the journal.
            raise asyncio.CancelledError
        return original(self, key, value)

    monkeypatch.setattr(product.engine.SqliteStore, "result", killed)
    task = harness.traffic.enqueue(PRODUCT, "k1", "loan.returned", "2026-03-13T10:00:00Z", {"loan_id": "L1"})
    with pytest.raises(asyncio.CancelledError):
        await task
    with harness.db.connection() as c:
        assert tuple(c.execute("SELECT done, exhausted FROM inbox WHERE rid='k1'").fetchone()) == (0, 0)
    restarted = harness.make_traffic()  # a new process on the same database
    restarted.recover()
    await harness.settle(restarted)
    assert crashed
    assert harness.db.get_delivery(PRODUCT, "k1")["status"] == "handled"
    assert len(harness.world.effects("deposits_return")) == 1
    sends = [a for role, n, a in harness.world.log if n == "deposits_return"]
    assert len(sends) == 2 and sends[0]["idempotency_key"] == sends[1]["idempotency_key"]


class FlakyRunner:
    """The real pytest runner, except the change build's first run, which
    fails like an overloaded machine (OSError), not like a wrong product."""

    def __init__(self, fail_kind):
        self.real = Runner()
        self.calls = 0
        self.fail_kind = fail_kind

    async def __call__(self, path, junit, env):
        self.calls += 1
        if self.calls == 2 or (self.fail_kind == "assertion" and self.calls >= 2):
            kind = "OSError" if self.fail_kind == "transient" else "AssertionError"
            junit.write_text(
                '<testsuites><testsuite><testcase classname="tests.test_product" name="test_example">'
                f'<error type="{kind}" message="[Errno 24] Too many open files: /Users/someone/x token=abc123"/>'
                "</testcase></testsuite></testsuites>"
            )
            return 1, ""
        return await self.real(path, junit, env)


async def test_change_under_load_recovers_from_a_transient_verification_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_ATTEMPT", "generic-test")
    harness = Harness(tmp_path, runner=FlakyRunner("transient"))
    base = await harness.build()
    harness.heartbeat()
    world = harness.world
    for i in range(12):
        world.loans[f"N{i}"] = dict(world.loans["L1"], loan_id=f"N{i}", member_id=f"MN{i}",
                                    due_on="2026-03-20", returned_on="2026-03-22")
        world.loans[f"B{i}"] = dict(world.loans["L1"], loan_id=f"B{i}", member_id=f"MB{i}",
                                    due_on="2026-03-19", returned_on="2026-03-20")
    change = harness.change_order()
    harness.db.create_order(change)
    build = asyncio.create_task(harness.pipeline.process(change))
    load = []
    for i in range(12):  # traffic keeps arriving while the change is built
        load.append(harness.deliver(f"before{i}", "loan.returned", "2026-03-21T11:00:00Z", {"loan_id": f"B{i}"}))
        load.append(harness.deliver(f"after{i}", "loan.returned", "2026-03-22T10:00:00Z", {"loan_id": f"N{i}"}))
        load.append(harness.deliver(f"after{i}", "loan.returned", "2026-03-22T10:00:00Z", {"loan_id": f"N{i}"}))
    answers = await asyncio.gather(*load)
    release = await build
    await harness.settle()
    assert release["version"] == "1.1.0" and release["commit_sha"] != base["commit_sha"]
    assert harness.traffic.deployment.active_release(PRODUCT) == release
    assert await harness.forge.remote_head(repo_name(PRODUCT)) == release["commit_sha"]
    assert world.change_reports == [{"order_id": "fern-change-1", "version": "1.1.0", "commit_sha": release["commit_sha"]}]
    assert harness.db.get_order("fern-change-1")["state"] == "live"
    proof = json.loads((harness.root / "orders/fern-change-1/verification-1.1.0.json").read_text())
    assert proof["mutation_results"]["omit_change_effect"] == "killed"
    assert sorted(proof["assertions"].values()) == [["change-late-fee"], ["changed-limit"]]
    # Before the effective time: base policy ($2/day, 1 day late). After: $3/day, 2 days late.
    paid = {b["loan_id"]: b["amount"] for _, b in world.effects("deposits_return")}
    assert all(paid[f"B{i}"] == 2800 and paid[f"N{i}"] == 2400 for i in range(12))
    assert len(world.effects("deposits_return")) == 24  # duplicates added nothing
    # The decision (not only the first answer) is attributed to its version.
    assert {harness.traffic.outcome(PRODUCT, f"after{i}")["version"] for i in range(12)} == {"1.1.0"}
    assert {harness.traffic.outcome(PRODUCT, f"before{i}")["version"] for i in range(12)} == {"1.0.0"}
    assert {a["served_by_version"] for a in answers[0::3]} == {"1.0.0"}
    # The recovery is recorded, with the original failure kept and sanitized.
    tests = json.loads((harness.root / "orders/fern-change-1/product-tests-1.1.0.json").read_text())
    assert tests["passed"] and tests["recovered"] and len(tests["attempts"]) == 2
    first = tests["attempts"][0]
    assert first["outcome"] == "transient" and first["failures"][0]["type"] == "OSError"
    assert "/Users" not in first["failures"][0]["message"] and "abc123" not in first["failures"][0]["message"]
    assert any(e.get("step") == "product_tests" and e["outcome"] == "recovered" for e in harness.ledger.entries())


async def test_a_failing_check_blocks_the_change_and_keeps_the_base_release(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_ATTEMPT", "generic-test")
    harness = Harness(tmp_path, runner=FlakyRunner("assertion"))
    base = await harness.build()
    harness.heartbeat()
    harness.world.loans["N1"] = dict(harness.world.loans["L1"], loan_id="N1", due_on="2026-03-20", returned_on="2026-03-22")
    change = harness.change_order()
    harness.db.create_order(change)
    held = asyncio.create_task(harness.deliver("after", "loan.returned", "2026-03-22T10:00:00Z", {"loan_id": "N1"}))
    assert not await Worker(harness.db, harness.pipeline.process).process_order("fern-change-1")
    await held
    await harness.settle()
    order = harness.db.get_order("fern-change-1")
    assert (order["state"], order["stage"]) == ("failed", "product_tests")
    assert order["note"].startswith("GateFailed Product tests failed")
    assert harness.traffic.deployment.active_release(PRODUCT) == base
    assert await harness.forge.remote_head(repo_name(PRODUCT)) == base["commit_sha"]
    assert harness.world.change_reports == []
    # The verified base release served the held delivery, but no money moved
    # under the superseded policy: the deposit return went to review.
    saved = harness.db.get_delivery(PRODUCT, "after")
    assert saved["status"] == "deferred"
    assert not [e for e in harness.world.effects("deposits_return") if e[1]["loan_id"] == "N1"]
    tests = json.loads((harness.root / "orders/fern-change-1/product-tests-1.1.0.json").read_text())
    assert not tests["passed"] and len(tests["attempts"]) == 1  # never retried away
    assert tests["attempts"][0]["failures"][0]["type"] == "AssertionError"


async def test_an_unsafe_model_plan_is_rejected_and_nothing_is_released(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_ATTEMPT", "generic-test")
    harness = Harness(tmp_path, provider=RecordedProvider(inject=True))
    with pytest.raises(GateFailed):
        await harness.build()
    assert harness.traffic.deployment.active_release(PRODUCT) is None
    notes = [e.get("note") or "" for e in harness.ledger.entries() if e["stage"] == "planning" and e.get("step") == "mold"]
    assert any("money amount depends on untrusted event" in n for n in notes)
    assert await harness.forge.remote_head(repo_name(PRODUCT)) is None


@pytest.mark.asyncio
async def test_builder_never_sees_examiner_material_and_every_rule_is_covered(harness):
    """Builder isolation: no model prompt and no published file contains the
    examiner's private check ids, harness, injection text or folder. Every
    rule and requirement is exercised by passing examiner checks."""
    release = await harness.build()
    private = harness.root / "examiner" / "fern-1"
    assert oct(private.stat().st_mode & 0o777) == "0o700"
    checks = json.loads(next(private.glob("ex1_0_0-checks.json")).read_text())
    check_ids = {c["id"] for c in checks["checks"] if not c["id"].startswith(("static:", "coverage:"))}
    assert check_ids
    from verified_delivery_harness.generic import examiner as examiner_mod

    secrets_of_examiner = check_ids | {examiner_mod.INJECTION, "ExaminerWorld", str(private)}
    prompts = " ".join(harness.provider.prompts)
    assert prompts and not [s for s in secrets_of_examiner if s in prompts]
    published = await harness.pipeline.builder.export(
        harness.pipeline.builder.path(PRODUCT), release["commit_sha"], harness.tmp / "published")
    text = " ".join(p.read_text(errors="ignore") for p in published.rglob("*") if p.is_file())
    assert not [s for s in secrets_of_examiner if s in text]
    coverage = checks["coverage"]
    mold = json.loads((published / "product" / "mold.json").read_text())
    assert set(coverage) == {r["id"] for r in mold["rules"]}
    assert all(c["examiner_checks_passed"] > 0 for c in coverage.values())
    served = {req for c in coverage.values() for req in c["requirements"]}
    assert {r["id"] for r in mold["requirements"]} <= served


@pytest.mark.asyncio
async def test_change_live_report_retries_a_temporary_outage_and_never_a_refusal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HARNESS_ATTEMPT", "generic-test")
    harness = Harness(tmp_path)
    await harness.build()
    harness.heartbeat()
    harness.world.outage(["report_change_live"], 2)  # two 503 envelopes, then success
    change = harness.change_order()
    harness.db.create_order(change)
    release = await harness.pipeline.process(change)
    assert release["version"] == "1.1.0" and len(harness.world.change_reports) == 1
    outcomes = [e["outcome"] for e in harness.ledger.entries() if e.get("step") == "report_change_live"]
    assert outcomes == ["transient:503", "transient:503", "reported"]

    harness2 = Harness(tmp_path / "b")
    await harness2.build()
    harness2.heartbeat()
    harness2.world.outage(["report_change_live"], 1, code="invalid_arguments")  # a refusal
    change = harness2.change_order()
    harness2.db.create_order(change)
    with pytest.raises(GateFailed, match="Change active but not reported live"):
        await harness2.pipeline.process(change)
    outcomes = [e["outcome"] for e in harness2.ledger.entries() if e.get("step") == "report_change_live"]
    assert outcomes == ["refused"]


async def test_slot_change_hold_and_atomic_clock(harness, monkeypatch):
    from verified_delivery_harness.deployment import PolicyPending

    await harness.build()
    traffic = harness.traffic
    harness.db.create_order(harness.change_order())
    slot = "2026-03-22T09:00:00Z"
    traffic.tick(PRODUCT, "2026-03-22T08:50:00Z")
    monkeypatch.setattr(traffic, "dispatch", lambda *args: pytest.fail("interrupted before dispatch"))
    with pytest.raises(pytest.fail.Exception):
        traffic.tick(PRODUCT, slot)
    with harness.db.connection() as c:
        row = c.execute("SELECT body FROM inbox WHERE rid LIKE 'slot:%'").fetchone()
    assert row is not None
    kind, now, body = json.loads(row[0])
    with pytest.raises(PolicyPending):
        await traffic.process(PRODUCT, {}, kind, now, body)


async def test_catchup_resumes_virtual_day_across_releases(harness, monkeypatch):
    from types import SimpleNamespace

    from verified_delivery_harness.productkit import engine, spec

    traffic = harness.traffic
    release = await harness.build()
    day = "2026-03-21T00:00:00Z"
    end = "2026-03-22T00:00:00Z"

    def product(_p, version):
        trigger = spec.Trigger(kind="schedule", every_minutes=5)
        rule = SimpleNamespace(trigger=trigger, id="pulse")
        return SimpleNamespace(engine=engine, mold=SimpleNamespace(rules=[rule]))

    def isolate(t):
        monkeypatch.setattr(t, "product", product)
        monkeypatch.setattr(t, "dispatch", lambda *_: None)

    isolate(traffic)
    assert len(engine.due_slots(product(PRODUCT, "1").mold.rules[0], day, end)) == 288
    traffic.tick(PRODUCT, day)
    assert len(traffic.tick(PRODUCT, end)) == 48
    # A release changes while the target is outstanding. Resume without another delivery.
    traffic.deployment.activate(dict(release, version="1.1.0"), activated_at="2026-03-21T12:00:00Z")
    restarted = harness.make_traffic()
    isolate(restarted)
    restarted.recover()
    for _ in range(6):
        restarted.schedule_due()
    assert restarted.tick(PRODUCT, end) == restarted.tick(PRODUCT, day) == []
    with harness.db.connection() as c:
        slots = [json.loads(row[0])[2] for row in c.execute("SELECT body FROM inbox WHERE rid LIKE 'slot:%'")]
        assert not c.execute("SELECT * FROM gx_target").fetchall()
    slots = [s for s in slots if s["slot"] > day]
    assert len({s["slot"] for s in slots}) == len(slots) == 288
    assert all(s["version"] == ("1.0.0" if s["slot"] < "2026-03-21T12:00:00Z" else "1.1.0") for s in slots)
