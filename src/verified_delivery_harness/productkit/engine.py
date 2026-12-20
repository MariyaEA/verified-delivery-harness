"""Product runtime: interprets a validated mold against the World app tools.

Guarantees, independent of the business:

* Every side effect has a semantic idempotency key derived from the product,
  rule, subject (a business identity such as an order or booking), step and
  tool. Request IDs, delivery attempts and policy versions are not part of
  it, so a re-sent event under a new request ID never repeats an effect.
* An effect is journaled (intent, then result) before and after the call.
  A journaled result is never sent again; a journaled intent is re-sent with
  the same key, so the World's replay semantics decide.
* Money amounts come only from World reads, decisions and constants (the
  mold validator rejects anything else). Model output can only be a
  declared boolean or enum and is used in conditions, never in amounts,
  tool names or identifiers.
* Money above the approval threshold waits for an approval whose status is
  read back from the World. The approved amount must match on execution.

This module is copied verbatim into every generated product repository.
Standard library and pydantic only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

from . import expr
from .spec import Mold, Rule, Step, _expressions

TRANSIENT_CODES = {
    "429",
    "500",
    "502",
    "503",
    "504",
    "service_unavailable",
    "temporarily_unavailable",
    "rate_limited",
    "timeout",
}
SUBJECT = re.compile(r"^[A-Za-z0-9:._\-@ /]{1,200}$")


class TransientError(Exception):
    """Retry later with the same keys."""

    def __init__(self, code="transient"):
        super().__init__(f"Transient failure: {code}")
        self.code = code


class PermanentError(Exception):
    """Retrying cannot help. A person must review."""

    def __init__(self, code="permanent"):
        super().__init__(f"Permanent failure: {code}")
        self.code = code


def classify(exc: BaseException) -> Exception:
    if isinstance(exc, (TransientError, PermanentError)):
        return exc
    code = getattr(exc, "code", None)
    code = str(code) if code is not None else None
    if code in TRANSIENT_CODES:
        return TransientError(code)
    if code:
        return PermanentError(code)
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return TransientError(type(exc).__name__)
    return PermanentError(type(exc).__name__)


def unwrap(result):
    """World envelopes: {"ok": true, "data": {"status": "ok", "response": X}}
    or a plain object. Errors raise with their code."""
    if not isinstance(result, dict):
        raise PermanentError("invalid_response")
    if "ok" in result:
        if result.get("ok") is not True:
            err = result.get("error")
            code = err.get("code") if isinstance(err, dict) else err
            raise classify(type("WorldError", (Exception,), {"code": code})())
        data = result.get("data")
        if isinstance(data, dict) and "status" in data and "response" in data:
            if data["status"] != "ok":
                raise classify(type("WorldError", (Exception,), {"code": data["status"]})())
            return data["response"]
        return data if data is not None else {}
    return result


def effect_key(product_id, rule_id, subject, group, index, tool):
    text = "\n".join([product_id, rule_id, subject, group, str(index), tool])
    return hashlib.sha256(text.encode()).hexdigest()


class SqliteStore:
    """Durable effect journal, approvals and schedule slots."""

    def __init__(self, path):
        self.path = str(path)
        with self._db() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS px_effects(
                    key TEXT PRIMARY KEY, tool TEXT, args TEXT, result TEXT,
                    rule TEXT, subject TEXT, version TEXT, money INTEGER);
                CREATE TABLE IF NOT EXISTS px_approvals(
                    approval_id TEXT PRIMARY KEY, rule TEXT, subject TEXT,
                    record TEXT, UNIQUE(rule, subject));
                CREATE TABLE IF NOT EXISTS px_plans(
                    rule TEXT, subject TEXT, plan TEXT, PRIMARY KEY(rule, subject));
                CREATE TABLE IF NOT EXISTS px_slots(
                    product TEXT, rule TEXT, slot TEXT, PRIMARY KEY(product, rule, slot));
                """
            )

    def _db(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return _Tx(conn)

    def intent(self, key, tool, encoded, rule, subject, version, money):
        with self._db() as c:
            inserted = c.execute(
                "INSERT OR IGNORE INTO px_effects VALUES(?,?,?,NULL,?,?,?,?)",
                (key, tool, encoded, rule, subject, version, int(money)),
            ).rowcount
            row = c.execute("SELECT args,result FROM px_effects WHERE key=?", (key,)).fetchone()
        return bool(inserted), row["args"], row["result"]

    def result(self, key, value):
        with self._db() as c:
            c.execute("UPDATE px_effects SET result=? WHERE key=?", (json.dumps(value), key))

    def effects(self):
        with self._db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM px_effects ORDER BY rowid")]

    def approval(self, approval_id=None, rule=None, subject=None):
        with self._db() as c:
            if approval_id is not None:
                row = c.execute(
                    "SELECT record FROM px_approvals WHERE approval_id=?", (approval_id,)
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT record FROM px_approvals WHERE rule=? AND subject=?",
                    (rule, subject),
                ).fetchone()
        return json.loads(row["record"]) if row else None

    def approvals(self):
        with self._db() as c:
            return [json.loads(r["record"]) for r in c.execute("SELECT record FROM px_approvals")]

    def save_approval(self, record):
        with self._db() as c:
            c.execute(
                "INSERT OR IGNORE INTO px_approvals VALUES(?,?,?,?)",
                (record["approval_id"], record["rule"], record["subject"], json.dumps(record)),
            )
            row = c.execute(
                "SELECT record FROM px_approvals WHERE rule=? AND subject=?",
                (record["rule"], record["subject"]),
            ).fetchone()
        return json.loads(row["record"])

    def update_approval(self, record):
        with self._db() as c:
            c.execute(
                "UPDATE px_approvals SET record=? WHERE approval_id=?",
                (json.dumps(record), record["approval_id"]),
            )

    def plan(self, rule, subject):
        with self._db() as c:
            row = c.execute(
                "SELECT plan FROM px_plans WHERE rule=? AND subject=?", (rule, subject)
            ).fetchone()
        return json.loads(row["plan"]) if row else None

    def pin(self, rule, subject, plan):
        """First plan wins; returns the stored one."""
        with self._db() as c:
            c.execute(
                "INSERT OR IGNORE INTO px_plans VALUES(?,?,?)", (rule, subject, json.dumps(plan))
            )
            row = c.execute(
                "SELECT plan FROM px_plans WHERE rule=? AND subject=?", (rule, subject)
            ).fetchone()
        return json.loads(row["plan"])

    def claim_slot(self, product, rule, slot):
        with self._db() as c:
            return bool(
                c.execute(
                    "INSERT OR IGNORE INTO px_slots VALUES(?,?,?)", (product, rule, slot)
                ).rowcount
            )


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        with closing(self.conn):
            if exc[0] is None:
                self.conn.commit()
            else:
                self.conn.rollback()


def render(value, env):
    if isinstance(value, str) and value.startswith("="):
        return expr.evaluate(value[1:], env)
    if isinstance(value, dict):
        return {k: render(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, env) for v in value]
    return value


def parse_time(value):
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def due_slots(rule: Rule, last_now: str | None, now: str, limit=None):
    """Schedule slots in (last_now, now], oldest first, at most ``limit``.

    Slots are ISO timestamps in UTC on the virtual clock. A slot is an
    identity: the harness claims each one once, durably.
    """
    t = rule.trigger
    if t.kind != "schedule":
        return []
    end = parse_time(now).astimezone(UTC)
    start = parse_time(last_now).astimezone(UTC) if last_now else end - timedelta(minutes=1)
    if start >= end:
        return []
    slots = []
    if t.every_minutes:
        step = timedelta(minutes=t.every_minutes)
        epoch = datetime(2000, 1, 1, tzinfo=UTC)
        k = (start - epoch) // step + 1
        slot = epoch + k * step
        while slot <= end and (limit is None or len(slots) < limit):
            slots.append(slot)
            slot += step
    else:
        hh, mm = (int(x) for x in t.daily_at.split(":"))
        from zoneinfo import ZoneInfo

        zone = ZoneInfo(t.timezone)
        day = start.astimezone(zone).replace(hour=hh, minute=mm, second=0, microsecond=0, fold=0)
        while day.date() <= end.astimezone(zone).date() and (limit is None or len(slots) < limit):
            slot = day.astimezone(UTC)
            # One occurrence at a fold. Skip nonexistent local minutes.
            if start < slot <= end and slot.astimezone(zone) == day:
                slots.append(slot)
            day += timedelta(days=1)
    return [s.isoformat().replace("+00:00", "Z") for s in slots]


def validate_model(mold: Mold, raw) -> dict:
    """Only declared fields with declared types survive. Everything else is
    unknown (None). Model output is untrusted."""
    out = {}
    if not mold.extraction:
        return out
    raw = raw if isinstance(raw, dict) else {}
    for name, field in mold.extraction.fields.items():
        value = raw.get(name)
        if field.type == "bool":
            out[name] = value if isinstance(value, bool) else None
        else:
            out[name] = value if isinstance(value, str) and value in field.values else None
    return out


class Engine:
    def __init__(self, mold: Mold | dict, world, store, interpreter=None, version=None):
        self.mold = mold if isinstance(mold, Mold) else Mold.model_validate(mold)
        self.world = world
        self.store = store
        self.interpreter = interpreter
        self.version = version or self.mold.version
        self.decisions = self.mold.decision_values()
        self.trace = []

    # ----- public API -------------------------------------------------
    def handles(self, event):
        return bool(
            any(r.trigger.event == event for r in self.mold.rules)
            or (self.mold.approvals and event == self.mold.approvals.decided_event)
        )

    async def handle(self, event: str, payload: dict, now: str | None):
        """Returns (status, summary). Raises TransientError/PermanentError."""
        if self.mold.approvals and event == self.mold.approvals.decided_event:
            return await self.approval_decided(payload)
        rules = [r for r in self.mold.rules if r.trigger.event == event]
        if not rules:
            return "rejected", "No handler for this event"
        if not isinstance(payload, dict):
            raise PermanentError("invalid_payload")
        outcomes = []
        for rule in rules:
            outcomes.extend(await self.run_rule(rule, payload, now))
        return self.summarize(outcomes)

    async def run_schedule(self, rule_id: str, slot: str):
        rule = next((r for r in self.mold.rules if r.id == rule_id), None)
        if rule is None or rule.trigger.kind != "schedule":
            raise PermanentError("unknown_schedule")
        outcomes = await self.run_rule(rule, {"slot": slot, "rule": rule_id}, slot)
        return self.summarize(outcomes)

    async def run_due(self, slot: str):
        """Every schedule rule due at this instant, as the runtime runs them.
        A worked schedule example states what happens at an instant; which
        rule does it is an implementation detail."""
        outcomes = []
        for rule in self.mold.rules:
            if rule.trigger.kind == "schedule" and due_slots(rule, None, slot) == [slot]:
                outcomes += await self.run_rule(rule, {"slot": slot, "rule": rule.id}, slot)
        return self.summarize(outcomes)

    # ----- internals ---------------------------------------------------
    def summarize(self, outcomes):
        if any(o == "awaiting_approval" for o in outcomes):
            return "deferred", "Awaiting approval"
        if "review_required" in outcomes:
            return "deferred", "Review required"
        if any(o == "handoff" for o in outcomes):
            return "handled", "Handed to a person"
        return "handled", "Handled" if outcomes else "Nothing to do"

    async def model_fields(self, env):
        if not self.mold.extraction:
            return {}
        try:
            text = expr.evaluate(self.mold.extraction.source, env)
        except expr.ExprError:
            text = None
        if not isinstance(text, str) or not text.strip() or self.interpreter is None:
            return validate_model(self.mold, {})
        try:
            raw = await self.interpreter(self.mold.extraction.model_dump(), text[:4000])
        except Exception:  # noqa: BLE001 - model failure means unknown, never a decision
            raw = {}
        return validate_model(self.mold, raw)

    async def _resolve_reads(self, rule: Rule, env, expressions):
        """Resolve only reachable reads, dependencies first, once per decision."""
        by_name = {read.name: read for read in rule.reads}
        visiting = set()

        def references(texts):
            for text in texts:
                if text and "reads" in text:
                    for path in expr.access_paths(text, "reads"):
                        yield path[0]

        async def resolve(name):
            if name in env["reads"] or name not in by_name:
                return
            if name in visiting:
                raise PermanentError("cyclic_read_dependency")
            visiting.add(name)
            read = by_name[name]
            for dep in references(_expressions(read.args)):
                await resolve(dep)
            visiting.remove(name)
            await self._read_one(read, env)

        needed = set(references(expressions))
        for name in by_name:
            if name in needed:
                await resolve(name)

    async def gather(self, rule: Rule, payload, now):
        env = {"event": payload, "now": now, "d": self.decisions, "reads": {}, "model": {}}
        await self._resolve_reads(rule, env, [
            rule.subject, rule.when, rule.handoff_when, rule.foreach, rule.amount, rule.approval_threshold,
        ])
        env["model"] = await self.model_fields(env)
        return env

    async def _read_one(self, read, env):
        try:
            args = render(read.args, env)
        except expr.ExprError as exc:
            if read.optional and str(exc).startswith(("missing field", "missing item")):
                # An optional read that does not apply to this event (e.g. no
                # subscription on an order complaint) is absent, not an error.
                env["reads"][read.name] = None
                return
            raise PermanentError("missing_event_field") from exc
        try:
            env["reads"][read.name] = unwrap(await self.world.read(read.tool, args))
        except Exception as exc:
            err = classify(exc)
            # Only explicit record absence may select an absence branch.
            # Outages must reach the retry loop, and refusals must stay failures.
            if read.optional and isinstance(err, PermanentError) and err.code == "not_found":
                env["reads"][read.name] = None
                return
            if err is exc:
                raise
            raise err from exc

    def value(self, text, env, what):
        try:
            return expr.evaluate(text, env)
        except expr.ExprError as exc:
            raise PermanentError(f"missing_data:{what}") from exc

    def subject(self, rule, env):
        value = str(self.value(rule.subject, env, "subject"))
        if not SUBJECT.match(value):
            raise PermanentError("invalid_subject")
        return value

    async def run_rule(self, rule: Rule, payload, now, approved=None):
        env = await self.gather(rule, payload, now)
        items = [None]
        if rule.foreach:
            items = self.value(rule.foreach, env, "foreach")
            if not isinstance(items, list):
                raise PermanentError("foreach_not_list")
        outcomes = []
        for item in items:
            local = dict(env, item=item, reads=env["reads"].copy())
            subject = self.subject(rule, local)
            if approved is not None and subject != approved["subject"]:
                continue
            local["subject"] = subject
            outcomes.append(await self.decide(rule, local, payload, now, approved))
        if approved is not None and not outcomes:
            raise PermanentError("approval_subject_missing")
        return outcomes

    async def decide(self, rule, env, payload, now, approved):
        """Choose a branch, pin it with its rendered steps, then run it.

        A pinned plan is replayed as stored. Re-reads after a crash can
        already show this plan's own effects (a balance already refunded),
        so the decision is never recomputed once any step may have run.
        """
        subject = env["subject"]
        pinned = self.store.plan(rule.id, subject)
        if pinned is not None:
            return await self.run_plan(rule, subject, pinned)
        if rule.handoff_when and self.value(rule.handoff_when, env, "handoff"):
            return await self.pin(rule, env, "handoff", "handoff", rule.handoff)
        if not self.value(rule.when, env, "when"):
            return await self.pin(rule, env, "otherwise", "otherwise", rule.otherwise)
        amount = None
        if rule.amount:
            amount = self.value(rule.amount, env, "amount")
            if type(amount) is not int or amount < 0:
                raise PermanentError("invalid_amount")
        env["amount"] = amount
        moves_money = any(st.money for st in rule.steps)
        if rule.approval_threshold and not moves_money:
            # A required approval for an action that moves no money (e.g. a
            # subscription change): request it and wait; never run unapproved.
            env["amount"] = amount = 0
            record = approved or self.store.approval(rule=rule.id, subject=subject)
            if record is None or record.get("status") not in ("approved", "rejected"):
                if record is None:
                    await self.request_approval(rule, env, payload, now)
                self.trace.append((rule.id, "awaiting_approval"))
                return "awaiting_approval"
            if record["status"] == "rejected":
                return await self.pin(rule, env, "rejected", "on_rejected", rule.on_rejected)
            return await self.pin(rule, env, "done", "steps", rule.steps)
        if amount and rule.approval_threshold:
            threshold = self.value(rule.approval_threshold, env, "threshold")
            if type(threshold) is not int:
                raise PermanentError("invalid_threshold")
            record = approved or self.store.approval(rule=rule.id, subject=subject)
            if amount > threshold or record is not None:
                if record is None or record.get("status") not in ("approved", "rejected"):
                    if record is None:
                        await self.request_approval(rule, env, payload, now)
                    self.trace.append((rule.id, "awaiting_approval"))
                    return "awaiting_approval"
                if record["status"] == "rejected":
                    return await self.pin(rule, env, "rejected", "on_rejected", rule.on_rejected)
                if record["amount"] != amount:
                    # Balances moved since approval: a person decides.
                    return await self.pin(rule, env, "handoff", "handoff", rule.handoff, "amount_changed")
        return await self.pin(rule, env, "done", "steps", rule.steps)

    async def pin(self, rule, env, outcome, group, steps: list[Step], branch=None):
        planned = []
        for index, step in enumerate(steps):
            if step.when:
                await self._resolve_reads(rule, env, [step.when])
                if not self.value(step.when, env, "step_when"):
                    continue
            await self._resolve_reads(rule, env, _expressions(step.args))
            try:
                args = render(step.args, env)
            except expr.ExprError as exc:
                raise PermanentError("missing_data:args") from exc
            if step.money:
                amount = args.get(step.amount_arg)
                if type(amount) is not int or amount <= 0:
                    continue  # nothing to pay
            planned.append({"index": index, "tool": step.tool, "args": args, "money": step.money})
        if sum(step["money"] for step in planned) > 1:
            # One threshold check authorizes one amount per subject.
            raise PermanentError("multiple_payments_for_subject")
        plan = {"outcome": outcome, "group": group, "branch": branch or group,
                "amount": env.get("amount"), "version": self.version, "steps": planned}
        stored = self.store.pin(rule.id, env["subject"], plan)
        return await self.run_plan(rule, env["subject"], stored)

    async def run_plan(self, rule, subject, plan):
        for step in plan["steps"]:
            key = effect_key(self.mold.product_id, rule.id, subject, plan["group"], step["index"], step["tool"])
            await self.effect(rule, subject, step["tool"], step["args"], key, money=step["money"])
        self.trace.append((rule.id, plan["branch"]))
        if plan["outcome"] == "handoff" and not plan["steps"]:
            return "review_required"
        return plan["outcome"]

    async def request_approval(self, rule, env, payload, now):
        a = self.mold.approvals
        request_args = {**a.request_args, **(rule.approval_args or {})}
        await self._resolve_reads(rule, env, _expressions(request_args))
        args = render(request_args, env)
        key = effect_key(self.mold.product_id, rule.id, env["subject"], "approval", 0, a.request_tool)
        result = await self.effect(rule, env["subject"], a.request_tool, args, key, money=False)
        approval_id = result.get(a.id_field) if isinstance(result, dict) else None
        if not isinstance(approval_id, str) or not approval_id or len(approval_id) > 200:
            raise PermanentError("approval_id_missing")
        self.store.save_approval(
            {
                "approval_id": approval_id,
                "rule": rule.id,
                "subject": env["subject"],
                "amount": env["amount"],
                "payload": payload,
                "now": now,
                "version": self.version,
                "status": "pending",
            }
        )

    async def approval_decided(self, payload):
        a = self.mold.approvals
        approval_id = payload.get(a.read_id_arg) if isinstance(payload, dict) else None
        if not isinstance(approval_id, str):
            approval_id = payload.get("approval_id") if isinstance(payload, dict) else None
        record = self.store.approval(approval_id=approval_id) if approval_id else None
        if record is None:
            return "rejected", "Unknown approval"
        if record["status"] in ("approved", "rejected") and record.get("executed"):
            return "handled", "Approval already applied"
        world = unwrap(await self.world.read(a.read_tool, {a.read_id_arg: approval_id}))
        status = world.get(a.status_field) if isinstance(world, dict) else None
        claimed = payload.get("status") or payload.get("decision")
        if status not in ("approved", "rejected", "pending"):
            raise PermanentError("unverified_approval")
        if claimed in ("approved", "rejected") and claimed != status:
            raise PermanentError("approval_status_conflict")
        if status == "pending":
            return "deferred", "Approval pending"
        if world.get(a.id_field, approval_id) != approval_id:
            raise PermanentError("approval_id_conflict")
        if a.request_args.get("subject") == "=subject" and world.get("subject", record["subject"]) != record["subject"]:
            raise PermanentError("approval_subject_conflict")
        if any(key in world and (type(world[key]) is not int or world[key] != record["amount"])
               for key in ({"amount", "amount_cents", "cents"} |
                           {k for k, v in a.request_args.items() if v == "=amount"})):
            raise PermanentError("approval_amount_conflict")
        record["status"] = status
        self.store.update_approval(record)
        rule = next(r for r in self.mold.rules if r.id == record["rule"])
        outcomes = await self.run_rule(rule, record["payload"], record["now"], approved=record)
        record["executed"] = True
        self.store.update_approval(record)
        return self.summarize([o for o in outcomes if o != "awaiting_approval"] or outcomes)

    async def effect(self, rule, subject, tool, args, key, money):
        encoded = json.dumps([tool, args], sort_keys=True)
        _, original, result = self.store.intent(
            key, tool, encoded, rule.id, subject, self.version, money
        )
        if original != encoded:
            # Same business operation, different content: never send both.
            raise PermanentError("conflicting_effect")
        if result is not None:
            return json.loads(result)
        try:
            value = unwrap(await self.world.write(tool, args, key))
        except (TransientError, PermanentError):
            raise
        except Exception as exc:
            raise classify(exc) from exc
        self.store.result(key, value)
        return value
