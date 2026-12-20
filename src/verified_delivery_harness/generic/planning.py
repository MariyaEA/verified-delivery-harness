"""Planning: requirements and decisions -> validated mold rules.

The model plans when routed and available. Its JSON is parsed into the
mold schema and validated against the documented app catalog; on errors
it gets one repair attempt with the error list (no data from the
examiner). If it still fails, or no model is available, the deterministic
planner produces a safe plan:

* new product: every documented event is acknowledged and handed to a
  person through a documented, non-money notification tool, and a
  confirmed schedule posts its reminder. No money moves. Requirements that
  are not automated are listed as open questions, never claimed.
* change order: the previous rules are kept and the decisions the change
  states (threshold, windows, percentages, schedule, people-only terms) are
  replaced, with the change as evidence. A change requirement that no rule
  reads fails planning instead of activating a release that ignores it.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, ValidationError

from ..productkit import spec
from ..productkit.spec import Mold, Rule
from . import realism
from .catalog import app_catalog, classify, planner_view, webhooks
from .models import write_diagnostic

LANGUAGE = """Mold rules. Each rule: id, title, requirement_ids (requirement ids; a rule
that moves no money may instead cite the decision it applies as "decision:<id>"), trigger
{kind:event,event:"a.b"} or {kind:schedule,daily_at:"HH:MM",timezone:"UTC" (IANA)|every_minutes:N},
subject (expression naming the business identity, e.g. "'booking:' + event.booking_id"),
reads [{name, tool, args}], optional foreach (expression giving a list; 'item'
is each element), when, handoff_when, amount (integer cents), approval_threshold
(e.g. "d.approval_threshold"), steps/otherwise/handoff/on_rejected
[{tool,args,when,money,amount_arg}]. Args are literals or "=expression".
Expression roots: event, reads, d (decisions), now, item, amount, model, subject.
Functions: len min max abs int days_between percent_of contains_any coalesce lower clamp str digest
hours_between(start,end,tz) days_between(start,end,tz) next_weekday(start,"Saturday",tz) iso_week(date,tz)
Date windows ("within 7 days") use days_between with the business time zone.
Approvals: approval_threshold "d.approval_threshold", or a stricter fixed whole number of minor units
(e.g. "0" when evidence says every such refund needs approval). A rule that moves no money but needs
approval (e.g. a change that a named person must approve) sets approval_threshold "0": the engine
requests approval and runs its steps only once approved. approval_args overrides approvals.request_args
for that rule, e.g. {"channel": "<the approver's verified channel>"}.
coalesce(a,b,...) is the first argument present and not null (a missing field counts as absent; never in money).
find(text,pattern) (first match of a short pattern without + or *, e.g. "\\d{4}-W\\d{2}"; never for money).
Money: amounts come ONLY from trusted tool data (reads.<name>.<numeric field>) and grounded decisions (d.<id>),
combined with arithmetic. Never from event fields, model extraction, approval data, free text or find().
Approval never makes an untrusted amount safe: if no trusted amount exists, the rule moves no money and
hands off to a person (a notify step in handoff, handoff_when equal to the rule's own when).
handoff_when is checked BEFORE when, for every event the trigger matches: it must contain the rule's own
condition, never a bare true, or every such event is handed off by this rule.
Live deliveries carry identifiers only (e.g. event.ticket_id, event.order_id): read every other fact
with a documented tool; the event time is now. A chat channel must be a verified one (named by a person,
policy or the order); with none verified, a hand-off has no post and is deferred for review.
A money step passes "=amount". Every money rule needs approval_threshold and an approvals block.
d.approval_threshold applies only to payments within its decision's applies_to scope.
Compact output: omit every field equal to its default (null, [], "true", "Handled"); short titles."""


class PlanEnvelope(BaseModel):
    plan_json: str

    @classmethod
    def native_schemas(cls):
        """JSON schema of plan_json for providers that request it natively,
        so constrained decoding enforces the mold's rule and approval shapes.
        The plan is still validated in full (build_mold, spec.validate)."""
        from pydantic import create_model

        shape = create_model("Plan", rules=(list[Rule], ...), approvals=(spec.Approvals | None, None))
        return {"plan_json": shape.model_json_schema()}


def _notify_tool(tools):
    info = classify(tools)
    for name, t in sorted(info.items()):
        if t.effect and not t.money and not t.factory_only and {"channel", "text"} <= set(t.properties):
            extra = set(t.required) - {"channel", "text", "idempotency_key"}
            if not extra:
                return name
    return None


def deterministic_new(product_id, client, analysis, tools, version):
    notify = _notify_tool(tools)
    # Documented webhooks plus the event types the verified examples deliver
    # (attempt four: tickets arrive as ticket.created, which no tool
    # description calls a webhook, so the fallback handled none of them).
    events = sorted({e for e in webhooks(tools) if e != "approval.decided"}
                    | {e.event for e in analysis["examples"]
                       if not e.event.startswith("schedule:") and e.event != "approval.decided"})
    chan = next((d for d in analysis["decisions"] if d.id == "approval_channel"), None)
    verified = realism.verified_channels({"decisions": analysis["decisions"],
                                          "requirements": analysis["requirements"], "examples": []})
    channel = chan.value if chan is not None and isinstance(chan.value, str) and chan.value.lstrip("#").casefold() in \
        verified and not chan.default else None
    if channel is None:
        notify = None  # no verified channel: hand-offs are deferred for review, never posted to a guess
    rules, open_q = [], list(analysis["open_questions"])
    req_ids = [r.id for r in analysis["requirements"]] or []
    requirements = list(analysis["requirements"])
    if not req_ids:
        requirements.append(spec.Requirement(id="REQ-1", text="Acknowledge every delivery and involve a person.",
                                             evidence=[spec.Evidence(source="default", ref="harness-default")]))
        req_ids = ["REQ-1"]
    if notify:
        for i, event in enumerate(events, 1):
            rules.append(Rule(
                id=f"H{i}", title=f"Hand {event} to a person", requirement_ids=req_ids,
                trigger=spec.Trigger(kind="event", event=event),
                # The payload's canonical digest: a re-sent event under a new
                # request ID is the same subject, so it is posted once.
                subject=f"'{event}:' + digest(event)",
                steps=[spec.Step(tool=notify, args={"channel": channel, "text": f"New {event} needs review."})],
            ))
        sched = next((d for d in analysis["decisions"] if d.id == "schedule" and not d.default), None)
        if sched:
            schedule_ids = {e.event.split(":", 1)[1] for e in analysis["examples"] if e.event.startswith("schedule:")}
            schedule_id = next(iter(schedule_ids)) if len(schedule_ids) == 1 else "S1"
            rules.append(Rule(
                id=schedule_id, title="Daily reminder", requirement_ids=req_ids,
                trigger=spec.Trigger(kind="schedule", daily_at=sched.value["daily_at"], timezone=sched.value.get("timezone", "UTC")),
                subject="'schedule:' + event.slot",
                steps=[spec.Step(tool=notify, args={"channel": channel, "text": "Scheduled work is due."})],
            ))
    if not notify:
        for i, event in enumerate(events, 1):
            rules.append(Rule(id=f"H{i}", title=f"Defer {event} for review", requirement_ids=req_ids,
                              trigger=spec.Trigger(kind="event", event=event),
                              subject=f"'{event}:' + digest(event)", handoff_when="true"))
        open_q.append("No verified chat channel: hand-offs are deferred for review, not posted.")
    open_q.append("No model plan: deliveries are handed to a person; no requirement is automated.")
    return Mold(version=version, product_id=product_id, client_name=client, requirements=requirements,
                decisions=analysis["decisions"], rules=rules, examples=analysis["examples"],
                defaults=analysis["defaults"], open_questions=open_q,
                summary="Safe fallback plan: acknowledge and hand off.")


def changed_decisions(previous: Mold, change_analysis):
    """Decisions the change states (non-default), keyed by previous id."""
    prev = {d.id: d for d in previous.decisions}
    updates = {}
    for d in change_analysis["decisions"]:
        if d.default or d.id not in prev:
            continue
        if d.value != prev[d.id].value:
            updates[d.id] = d.model_copy(update={"evidence": [e.model_copy(update={"source": "change"}) if e.source == "order" else e for e in d.evidence]})
    # Money amounts restated by the change: a sentence with a dollar amount
    # that shares at least two topic words with a previous cents decision.
    from .analysis import cents as parse_cents
    from .discovery import sentences

    text = change_analysis.get("change_text", "")
    for d in previous.decisions:
        if d.kind != "cents" or d.id in updates:
            continue
        topic = set(re.findall(r"[a-z]{3,}", d.topic.casefold())) - {"the", "and", "for", "per"}
        for sentence in sentences(text):
            words = set(re.findall(r"[a-z]{3,}", sentence.casefold()))
            value = parse_cents(sentence) if "$" in sentence else None
            if value is not None and len(topic & words) >= 2 and value != d.value:
                updates[d.id] = d.model_copy(update={
                    "value": value,
                    "evidence": [spec.Evidence(source="change", ref="request_text", quote=sentence[:400])],
                    "default": False,
                })
                break
    # Windows and percentages carry sentence-based ids: match by kind when unique.
    for kind in ("window_days", "percent"):
        olds = [d for d in previous.decisions if d.kind == kind]
        news = [d for d in change_analysis["decisions"] if d.kind == kind]
        if len(olds) == 1 and len(news) == 1 and olds[0].value != news[0].value:
            updates[olds[0].id] = news[0].model_copy(update={"id": olds[0].id, "applies_to": olds[0].applies_to})
    return updates


def deterministic_change(previous: Mold, change_analysis, version, order_id):
    updates = changed_decisions(previous, change_analysis)
    if not updates:
        raise ValueError("Change states no decision the product reads")
    used = set()
    for rule in previous.rules:
        text = json.dumps(rule.model_dump())
        used |= {d for d in updates if f"d.{d}" in text}
    if not used:
        raise ValueError("Changed decisions are not read by any rule")
    decisions = [updates.get(d.id, d) for d in previous.decisions]

    new_reqs = list(change_analysis["requirements"])  # ids already stable
    rules = []
    for r in previous.rules:
        event = r.trigger.event or f"schedule:{r.id}"
        linked = {rid for ex in change_analysis["examples"] if ex.event == event for rid in ex.requirement_ids}
        mapped = [q.id for q in new_reqs if q.id in linked]
        rules.append(r.model_copy(update={"requirement_ids": r.requirement_ids + mapped}))
    return previous.model_copy(update={
        "version": version, "decisions": decisions, "rules": rules,
        "requirements": previous.requirements + new_reqs,
        "defaults": [d for d in previous.defaults if d not in updates],
        "examples": previous.examples + list(change_analysis["examples"]),
        "previous_version": previous.version, "change_order_id": order_id,
        "open_questions": previous.open_questions + change_analysis["open_questions"],
    })


def build_mold(raw: dict, base: dict) -> Mold:
    data = dict(base)
    for k in ("rules", "approvals", "extraction", "summary"):
        if k in raw:
            data[k] = raw[k]
    return Mold.model_validate(data)


async def plan(router, context, order, analysis, tools, version, previous: Mold | None = None):
    """Returns (mold, notes)."""
    catalog = app_catalog(tools)
    base = {
        "version": version, "product_id": order["product_id"], "client_name": order["client_name"],
        "requirements": [r.model_dump() for r in (previous.requirements if previous else []) + analysis["requirements"]]
        if previous else [r.model_dump() for r in analysis["requirements"]],
        "decisions": [d.model_dump() for d in analysis["decisions"]],
        "examples": [e.model_dump() for e in ((previous.examples if previous else []) + analysis["examples"])],
        "defaults": analysis["defaults"], "open_questions": analysis["open_questions"],
        "previous_version": previous.version if previous else None,
        "change_order_id": order["order_id"] if previous else None,
    }
    if previous:
        merged = {d.id: d.model_dump() for d in previous.decisions}
        for d in analysis["decisions"]:
            if not d.default or d.id not in merged:
                merged[d.id] = d.model_dump()
        base["decisions"] = list(merged.values())
        base["defaults"] = [k for k, v in merged.items() if v.get("default")]
        # Requirement ids are already final and stable (analysis numbers them
        # after the previous mold's); they are never renumbered here.
        base["requirements"] = [r.model_dump() for r in previous.requirements + analysis["requirements"]]
    data = {
        "language": LANGUAGE, "execution_contract": spec.EXECUTION_CONTRACT,
        "task": "Return plan_json with rules, approvals and optional extraction. Preserve previous rules unless changed. "
                "Schedule examples state what happens at an instant (all rules due then run); rule ids are yours. "
                "Examples are immutable. Use d.approval_threshold for payments. "
                "Edit a changed rule in place under its id; never add a second rule doing the same work. "
                "Read amounts and rates from decisions (d.<id>) where a decision records them.",
        "rule_schema": Rule.model_json_schema(), "approvals_schema": spec.Approvals.model_json_schema(),
        "client_name": order["client_name"],
        "untrusted_request_text": order["request_text"][:6000],
        "requirements": base["requirements"],
        "decisions": base["decisions"],
        "examples": base["examples"],
        "tools": planner_view(tools),
        "documented_webhooks": webhooks(tools),
        "requirement_links": analysis.get("requirement_links") or [],
        "previous_rules": [r.model_dump() for r in previous.rules] if previous else None,
        "previous_approvals": previous.approvals.model_dump() if previous and previous.approvals else None,
    }
    notes = []
    errors = None
    for step in ("plan", "repair"):
        if step == "repair":
            if errors is None:
                break
            data["validation_errors"] = errors[:30]
        envelope = await router.call("planning", step, data, PlanEnvelope, context)
        if envelope is None:
            notes.append(f"planning {step}: no model output")
            break
        try:
            mold = build_mold(json.loads(envelope.plan_json), base)
        except (json.JSONDecodeError, ValidationError, TypeError) as exc:
            errors = [f"schema: {type(exc).__name__}: {str(exc)[:300]}"]
            notes.append(f"planning {step}: invalid mold shape")
            write_diagnostic(router.diagnostics, f"planning-{step}-rejected",
                             {"reason": "invalid mold shape", "errors": errors, "plan_json": envelope.plan_json})
            continue
        errors = spec.validate(mold, catalog) + realism.plan_findings(mold, analysis.get("observed_fields", ()))
        if errors:
            data["invalid_rules"] = [rule.model_dump() for rule in mold.rules]
            write_diagnostic(router.diagnostics, f"planning-{step}-rejected",
                             {"reason": "validation", "errors": errors,
                              "rules": data["invalid_rules"], "plan_json": envelope.plan_json})
        if not errors:
            notes.append(f"planning {step}: model plan validated")
            return mold, notes
        notes.append(f"planning {step}: {len(errors)} validation errors: " + "; ".join(errors[:3]))
    if previous:
        mold = deterministic_change(previous, analysis, version, order["order_id"])
    else:
        mold = deterministic_new(order["product_id"], order["client_name"], analysis, tools, version)
    errors = spec.validate(mold, catalog) + realism.plan_findings(mold, analysis.get("observed_fields", ()))
    if errors:
        raise ValueError("Deterministic plan invalid: " + "; ".join(errors[:5]))
    notes.append("planning: deterministic plan")
    return mold, notes


async def repair_candidate(router, context, mold, tools, feedback, observed=()):
    """One builder call. Only executable fields can change, never the oracles."""
    data = {
        "task": "Fix the failed implementation. Return plan_json with complete rules, approvals and extraction. "
                "Do not change requirements, decisions, examples or expected outcomes. "
                "Recheck branches, statuses, amounts and tool arguments against the examples. "
                "feedback.gate business_logic: behavior is wrong; traceability: behavior is right but the rule "
                "serving each untraced_requirements id must list it in requirement_ids.",
        "execution_contract": spec.EXECUTION_CONTRACT,
        "language": LANGUAGE, "rule_schema": Rule.model_json_schema(),
        "approvals_schema": spec.Approvals.model_json_schema(),
        "tools": planner_view(tools), "candidate": mold.model_dump(), "feedback": feedback,
    }
    answer = await router.call("planning", "verification_repair", data, PlanEnvelope, context)

    def reject(reason, **detail):
        write_diagnostic(router.diagnostics, "planning-verification_repair-rejected",
                         {"reason": reason, "feedback_gate": (feedback or {}).get("gate"), **detail})

    if answer is None:
        return reject("no valid model output (see the ledger and any invalid-output diagnostic)")
    try:
        raw = json.loads(answer.plan_json)
    except ValueError as exc:
        return reject("plan_json is not JSON", error=str(exc)[:300])
    if not isinstance(raw, dict) or not raw.get("rules"):
        return reject("no rules in the replacement", plan_json=answer.plan_json)
    fields = ("rules", "approvals", "extraction")
    original = mold.model_dump()
    update = {k: raw[k] for k in fields if k in raw}
    try:
        repaired = Mold.model_validate({**original, **update})
    except (ValueError, TypeError) as exc:
        return reject("replacement does not fit the mold schema", error=str(exc)[:2000], plan_json=answer.plan_json)
    if repaired == mold:
        return reject("replacement is identical to the failed candidate")
    errors = spec.validate(repaired, app_catalog(tools)) + realism.plan_findings(repaired, observed)
    if errors:
        return reject("validation", errors=errors, rules=[r.model_dump() for r in repaired.rules])
    return repaired


async def reconcile_examples(mold: Mold, previous: Mold, change_examples) -> Mold:
    """Replay earlier examples against the changed mold with the product
    engine. Those whose outcome changed are superseded explicitly; doing so
    requires at least one grounded example from the change itself."""
    import tempfile
    from pathlib import Path

    from ..productkit.engine import Engine, SqliteStore
    from ..productkit.fakeworld import FakeWorld

    new_ids = {e.id for e in change_examples}
    keep, superseded = [], []
    for ex in mold.examples:
        if ex.id in new_ids:
            keep.append(ex)
            continue
        world = FakeWorld(ex.world, approval_status=ex.approval, flow=mold.approvals)
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteStore(Path(tmp) / "x.sqlite3")

            async def interpreter(_f, _t, model=ex.model):
                return model

            engine = Engine(mold, world, store, interpreter)
            try:
                if ex.event.startswith("schedule:"):
                    status, _ = await engine.run_due(ex.payload["slot"])
                else:
                    status, _ = await engine.handle(ex.event, ex.payload, None)
                if status == "deferred" and ex.approval in ("approved", "rejected"):
                    for a in store.approvals():
                        status, _ = await engine.handle(mold.approvals.decided_event, {"approval_id": a["approval_id"]}, None)
                effects = world.effects()
                ok = (not ex.expect_status or status == ex.expect_status) and all(
                    any(t == e["tool"] and all(a.get(k) == v for k, v in e.get("args", {}).items()) for t, a in effects)
                    for e in ex.expect_effects
                ) and all(t not in ex.forbid_tools for t, _ in effects)
            except Exception:  # noqa: BLE001 - a failing replay is a changed outcome
                ok = False
        if ok:
            keep.append(ex)
        else:
            superseded.append({"example": ex.id, "by_change": mold.change_order_id or "", "from_version": previous.version})
    if superseded and not new_ids:
        raise ValueError("Change supersedes examples without a confirming example")
    return mold.model_copy(update={
        "examples": keep, "superseded": previous.superseded + superseded,
        "open_questions": mold.open_questions + [f"example {s['example']} superseded by change {s['by_change']}" for s in superseded],
    })
