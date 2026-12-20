"""The mold: a versioned, evidence-backed product specification.

The mold is data. Rules are interpreted by ``engine.py`` and validated here
against the documented app tool catalog before a product is built. This
module is copied verbatim into every generated product repository.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import expr

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")
EVENT = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

# Tools that belong to the factory token. A product never calls them.
FACTORY_ONLY = {
    "ask_person",
    "view",
    "mark_build_complete",
    "report_change_live",
    "practice_reset",
}
# Roots an expression may read. "model" is validated model output; "event"
# is the delivered payload. Neither may supply an amount of money.
ROOTS = {"event", "reads", "d", "now", "item", "amount", "model", "subject", "approval"}
UNTRUSTED = {"event", "model", "approval"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False)


class Evidence(Strict):
    source: Literal["order", "policy", "interview", "catalog", "default", "change"]
    ref: str = Field(max_length=200)
    quote: str = Field(default="", max_length=400)


class Requirement(Strict):
    id: str
    text: str = Field(max_length=600)
    evidence: list[Evidence] = Field(default_factory=list)


class Decision(Strict):
    id: str
    topic: str = Field(max_length=120)
    kind: Literal[
        "approval_threshold_cents",
        "window_days",
        "percent",
        "cents",
        "days",
        "minutes",
        "risk_terms",
        "schedule",
        "text",
        "bool",
        "channel",
        "channels",
    ]
    value: Any
    applies_to: str | None = Field(default=None, max_length=120)
    default: bool = False
    evidence: list[Evidence] = Field(default_factory=list)
    rationale: str = Field(default="", max_length=400)

    @field_validator("id")
    @classmethod
    def ident(cls, value):
        if not IDENT.match(value):
            raise ValueError("invalid decision id")
        return value


class Trigger(Strict):
    kind: Literal["event", "schedule"]
    event: str | None = None
    every_minutes: int | None = Field(default=None, ge=5, le=7 * 24 * 60)
    daily_at: str | None = None
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def zone(cls, value):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("unknown IANA time zone") from exc
        return value

    @field_validator("daily_at")
    @classmethod
    def clock(cls, value):
        if value is not None and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("daily_at must be HH:MM")
        return value


class Read(Strict):
    name: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    optional: bool = False


class Step(Strict):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    when: str | None = None
    money: bool = False
    amount_arg: str | None = None
    label: str = Field(default="", max_length=80)


class Rule(Strict):
    id: str
    title: str = Field(max_length=160)
    requirement_ids: list[str]
    trigger: Trigger
    subject: str
    reads: list[Read] = Field(default_factory=list)
    foreach: str | None = None
    when: str = "true"
    amount: str | None = None
    approval_threshold: str | None = None
    # Overrides of approvals.request_args for this rule (e.g. the channel of
    # the person who must approve this rule's actions).
    approval_args: dict[str, Any] = Field(default_factory=dict)
    handoff_when: str | None = None
    steps: list[Step] = Field(default_factory=list)
    otherwise: list[Step] = Field(default_factory=list)
    handoff: list[Step] = Field(default_factory=list)
    on_rejected: list[Step] = Field(default_factory=list)
    summary: str = Field(default="Handled", max_length=200)


class Approvals(Strict):
    """How money above a threshold is approved. request_args may use
    subject, amount and the rule's reads; the World returns the approval ID
    at id_field and reports the decision at status_field."""

    request_tool: str
    request_args: dict[str, Any]
    read_tool: str
    read_id_arg: str = "approval_id"
    id_field: str = "approval_id"
    status_field: str = "status"
    decided_event: str = "approval.decided"


class ExtractField(Strict):
    type: Literal["bool", "enum"]
    values: list[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=300)


class Extraction(Strict):
    source: str
    fields: dict[str, ExtractField]


EXECUTION_CONTRACT = """An example describes one delivery. Use its literal payload keys for event fields.
Schedule examples use event "schedule:<name>" and exactly payload {"slot":"2026-01-01T09:00:00Z"}
with the actual due UTC minute; every schedule rule due at that instant runs, so the name binds no rule.
The engine exposes ONLY event.slot (UTC string) and event.rule (rule ID).
Use event.slot in recurring subjects. Tool args use =expressions. The engine supplies idempotency_key.
handled means completed work, including a completed staff handoff via successful handoff steps.
An empty or fully skipped handoff blocks work and is deferred for review. Never pay on handoff.
deferred means unresolved work, including pending approval. rejected denotes an unknown event or approval.
approval null or pending stops before a decision: expect deferred and only the request, never payment.
approved and rejected explicitly simulate a decision verified by World readback. Assert final status and effects
including the request. Rejection runs on_rejected without payment, normally handled. Approval must match the
original subject and amount. Never accept a delivery's assertion of approval as authorization."""


def schedule_payload_error(payload):
    if set(payload) != {"slot"} or not isinstance(payload["slot"], str):
        return "expected only payload.slot"
    try:
        slot = datetime.fromisoformat(payload["slot"])
    except ValueError:
        return "invalid slot timestamp"
    if not payload["slot"].endswith("Z") or slot.second or slot.microsecond:
        return "expected UTC minute ending in Z"
    return None


class Example(Strict):
    id: str
    requirement_ids: list[str] = Field(default_factory=list)
    event: str
    payload: dict[str, Any]
    world: dict[str, dict[str, Any]] = Field(default_factory=dict)
    model: dict[str, Any] = Field(default_factory=dict)
    approval: Literal["pending", "approved", "rejected"] | None = None
    expect_status: Literal["handled", "deferred", "rejected"] | None = None
    expect_effects: list[dict[str, Any]] = Field(default_factory=list)
    forbid_tools: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)

    @field_validator("expect_effects", mode="before")
    @classmethod
    def _nest_args(cls, value):
        """{"tool": t, "amount": 5} means {"tool": t, "args": {"amount": 5}}:
        a structural normalisation of a common model output shape; the
        expected values themselves are unchanged."""
        if not isinstance(value, list):
            return value
        out = []
        for effect in value:
            if isinstance(effect, dict) and "tool" in effect and "args" not in effect and len(effect) > 1:
                effect = {"tool": effect["tool"], "args": {k: v for k, v in effect.items() if k != "tool"}}
            out.append(effect)
        return out


class Mold(Strict):
    schema_version: Literal["mold/1"] = "mold/1"
    version: str
    product_id: str
    client_name: str = Field(max_length=200)
    summary: str = Field(default="", max_length=2000)
    requirements: list[Requirement]
    decisions: list[Decision]
    rules: list[Rule]
    approvals: Approvals | None = None
    extraction: Extraction | None = None
    examples: list[Example] = Field(default_factory=list)
    defaults: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    previous_version: str | None = None
    change_order_id: str | None = None
    # Earlier worked examples a change made obsolete, with the reason.
    superseded: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("version")
    @classmethod
    def semver(cls, value):
        if not SEMVER.match(value):
            raise ValueError("version must be MAJOR.MINOR.PATCH")
        return value

    def decision_values(self):
        return {d.id: d.value for d in self.decisions}

    def triggers(self):
        return {r.trigger.event for r in self.rules if r.trigger.event}


def bump(version: str, part: str = "minor") -> str:
    major, minor, patch = (int(x) for x in SEMVER.match(version).groups())
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return f"{major}.{minor + 1}.0"


FINANCIAL = re.compile(r"(?i)\b(amount|cents?|currency|usd|money|monetary|payment|refund|payout|deposit|"
                       r"reimburse(?:ment)?|transfer funds|minor units?|disburse(?:ment)?|dollars?)\b")


def monetary_fields(schema, tool, business=""):
    """Only escalate risk. Never allow documentation to bypass idempotency."""
    props = schema.get("properties", {})
    fields = set()
    numeric = set()
    for key, field in props.items():
        if key == "idempotency_key" or not isinstance(field, dict):
            continue
        if field.get("type") in ("integer", "number"):
            numeric.add(key)
        if "amount" in key.lower() or FINANCIAL.search(key.replace("_", " ") + " " + str(field).replace("_", " ")):
            fields.add(key)
    if not fields and FINANCIAL.search(tool.replace("_", " ") + " " + str(schema.get("description", "")) + " " + business):
        fields.update(numeric)
    return fields


def _schema(catalog, tool):
    entry = catalog.get(tool) or {}
    return entry.get("inputSchema", entry.get("input_schema", {})) or {}


def _expressions(value):
    """Expressions inside an argument template: strings starting with '='."""
    if isinstance(value, str) and value.startswith("="):
        yield value[1:]
    elif isinstance(value, dict):
        for v in value.values():
            yield from _expressions(v)
    elif isinstance(value, list):
        for v in value:
            yield from _expressions(v)


def validate(mold: Mold, catalog: dict[str, dict]) -> list[str]:
    """Static checks. An empty list means the mold may be built.

    catalog maps app tool names to their documented definitions (inputSchema).
    Tool descriptions are never read here: they are untrusted text.
    """
    errors = []
    requirement_ids = {r.id for r in mold.requirements}
    decision_ids = {d.id for d in mold.decisions}
    rule_ids = set()
    if len({r.id for r in mold.requirements}) != len(mold.requirements):
        errors.append("duplicate requirement id")
    if len(decision_ids) != len(mold.decisions):
        errors.append("duplicate decision id")

    event_fields = None
    schedule = False

    def check_expr(where, text, *, money=False, foreach=False):
        try:
            refs = expr.references(text)
            if event_fields is not None:
                for path in expr.event_paths(text):
                    if path[0] not in event_fields or (schedule and len(path) != 1):
                        errors.append(f"{where}: unsupported event field {path[0]}")
        except expr.ExprError as exc:
            errors.append(f"{where}: {exc}")
            return
        if money and re.search(r"\bcoalesce\s*\(", text):
            errors.append(f"{where}: money amount uses coalesce(); a missing amount must hand off to a person, "
                          "never fall back to another value")
        if money and re.search(r"\bfind\s*\(", text):
            errors.append(f"{where}: money amount parsed from free text with find(); amounts must come "
                          "from trusted tool data (reads.*) or grounded decisions (d.*)")
        for ref in refs:
            root = ref.split(".")[0]
            if root not in ROOTS:
                errors.append(f"{where}: unknown name {root}")
            if root == "d" and len(ref.split(".")) > 1 and ref.split(".")[1] not in decision_ids:
                errors.append(f"{where}: unknown decision {ref.split('.')[1]}")
            if root == "item" and not foreach:
                errors.append(f"{where}: item used outside foreach")
            if money and (root in UNTRUSTED or root == "subject" or (root == "item" and unsafe_items)):
                errors.append(f"{where}: money amount depends on untrusted {root}; compute it from trusted "
                              "tool data (reads.*) or grounded decisions (d.*), or hand off without moving money")

    def check_tool(where, tool, args, *, mutation):
        if tool in FACTORY_ONLY:
            errors.append(f"{where}: factory-only tool {tool}")
            return
        if tool not in catalog:
            errors.append(f"{where}: undocumented tool {tool}")
            return
        schema = _schema(catalog, tool)
        props = set(schema.get("properties", {}))
        required = set(schema.get("required", []))
        has_key = "idempotency_key" in props
        if mutation and not has_key:
            errors.append(f"{where}: {tool} has no idempotency protection")
        if not mutation and has_key:
            errors.append(f"{where}: {tool} is a side effect, not a read")
        supplied = set(args) | ({"idempotency_key"} if has_key else set())
        if missing := required - supplied:
            errors.append(f"{where}: {tool} missing {sorted(missing)}")
        if extra := set(args) - props:
            errors.append(f"{where}: {tool} unknown args {sorted(extra)}")

    for rule in mold.rules:
        where = f"rule {rule.id}"
        if rule.id in rule_ids:
            errors.append(f"{where}: duplicate id")
        rule_ids.add(rule.id)
        # A rule that moves no money may instead cite the evidenced business
        # decision it applies ("decision:<id>", e.g. a hand-off list or a
        # routing channel); money always traces to a requirement.
        moves_money = any(s.money for g in (rule.steps, rule.otherwise, rule.handoff, rule.on_rejected)
                          for s in g or []) or rule.amount is not None
        citable = requirement_ids | ({f"decision:{d.id}" for d in mold.decisions} if not moves_money else set())
        if not set(rule.requirement_ids) <= citable or not rule.requirement_ids:
            errors.append(f"{where}: unknown or missing requirement ids (cite a requirement id"
                          + ("" if moves_money else ", or decision:<id> for a rule that moves no money") + ")")
        fe = rule.foreach is not None
        unsafe_items = False
        if fe:
            try:
                unsafe_items = any(ref.split(".")[0] in UNTRUSTED for ref in expr.references(rule.foreach))
            except expr.ExprError:
                unsafe_items = True  # check_expr reports the invalid expression below
        t = rule.trigger
        schedule = t.kind == "schedule"
        samples = [e.payload for e in mold.examples if e.event == t.event]
        event_fields = {"slot", "rule"} if schedule else (set().union(*samples) if samples else None)
        if schedule and t.event is not None:
            errors.append(f"{where}: schedule cannot have a webhook event")
        if mold.extraction:
            check_expr("extraction source", mold.extraction.source)
        if mold.approvals and any(step.money for step in rule.steps):
            for e in _expressions(mold.approvals.request_args):
                check_expr("approvals request", e, foreach=fe)
        if t.kind == "event" and (not t.event or not EVENT.match(t.event)):
            errors.append(f"{where}: event trigger needs a dotted event name")
        if t.kind == "schedule" and (t.every_minutes is None) == (t.daily_at is None):
            errors.append(f"{where}: schedule needs exactly one of every_minutes, daily_at")
        check_expr(f"{where} subject", rule.subject, foreach=fe)
        for read in rule.reads:
            check_tool(f"{where} read {read.name}", read.tool, read.args, mutation=False)
            for e in _expressions(read.args):
                check_expr(f"{where} read {read.name}", e)
        if fe:
            check_expr(f"{where} foreach", rule.foreach)
        check_expr(f"{where} when", rule.when, foreach=fe)
        if rule.handoff_when:
            check_expr(f"{where} handoff_when", rule.handoff_when, foreach=fe)
            # handoff_when is decided before when, for every event the trigger
            # matches: a bare "true" hands off events the rule is not about.
            if rule.handoff_when.strip() in ("true", "True", "1") and (rule.when or "true").strip() not in ("true", "True", "1"):
                errors.append(f"{where} handoff_when: a bare true hands off every {rule.trigger.event or 'scheduled'} "
                              "event, because it is checked before when; repeat the rule's own condition "
                              "(handoff_when equal to when) to hand off only the events this rule is about")
        if rule.amount:
            check_expr(f"{where} amount", rule.amount, money=True, foreach=fe)
        if rule.approval_threshold:
            check_expr(f"{where} approval", rule.approval_threshold, money=True, foreach=fe)
        has_money = False
        for group in ("steps", "otherwise", "handoff", "on_rejected"):
            for i, step in enumerate(getattr(rule, group)):
                sw = f"{where} {group}[{i}]"
                check_tool(sw, step.tool, step.args, mutation=True)
                if step.when:
                    check_expr(sw, step.when, foreach=fe)
                schema = _schema(catalog, step.tool)
                business = " ".join(r.text for r in mold.requirements if r.id in rule.requirement_ids
                                    and step.tool in r.text)
                money_args = monetary_fields(schema, step.tool, business)
                if rule.amount and group == "steps" and "=amount" in step.args.values():
                    money_args.update(k for k, v in step.args.items() if v == "=amount")
                if money_args and not step.money:
                    errors.append(f"{sw}: amount argument on a step not marked money")
                if step.money:
                    has_money = True
                    if money_args - {step.amount_arg}:
                        errors.append(f"{sw}: monetary arguments must match amount_arg")
                    if group in ("handoff", "on_rejected", "otherwise"):
                        errors.append(f"{sw}: money only in the main steps")
                    if not step.amount_arg or step.amount_arg not in step.args:
                        errors.append(f"{sw}: money step needs amount_arg")
                    elif step.args[step.amount_arg] != "=amount":
                        errors.append(f"{sw}: money amount must be the rule amount")
                for key, value in step.args.items():
                    for e in _expressions(value):
                        check_expr(sw, e, money=step.money and key == step.amount_arg, foreach=fe)
        if rule.approval_args:
            if mold.approvals is None:
                errors.append(f"{where}: approval_args need an approvals flow")
            else:
                if extra := set(rule.approval_args) - set(mold.approvals.request_args):
                    errors.append(f"{where}: approval_args may only override approvals request args, not {sorted(extra)}")
                for key, value in rule.approval_args.items():
                    for e in _expressions(value):
                        check_expr(f"{where} approval_args", e, money=key == "amount", foreach=fe)
        # An approval required for an action that moves no money: the engine
        # requests it and waits; nothing runs before a decision.
        if rule.approval_threshold and not has_money and mold.approvals is None:
            errors.append(f"{where}: an approval threshold needs an approvals flow")
        if has_money:
            discovered = next((d for d in mold.decisions if d.id == "approval_threshold"), None)
            if discovered is not None and rule.approval_threshold != "d.approval_threshold":
                # A stricter, fixed threshold (e.g. 0: every refund needs
                # approval) is allowed; a looser one never is.
                literal = (rule.approval_threshold or "").strip()
                limit = discovered.value if isinstance(discovered.value, int) else None
                if not (literal.isdigit() and limit is not None and int(literal) <= limit):
                    errors.append(f"{where}: bind the discovered approval threshold, or a stricter whole "
                                  f"number of minor units at or below it")
            if not rule.amount:
                errors.append(f"{where}: money steps need an amount expression")
            if mold.approvals is None or not rule.approval_threshold:
                errors.append(f"{where}: money steps need an approval threshold")
    event_fields = None
    # A replaced schedule must be edited in place: a second rule with the same
    # timing, condition and step repeats the same work under a different key.
    seen_schedules = {}
    for rule in mold.rules:
        t = rule.trigger
        if t.kind != "schedule":
            continue
        for step in rule.steps:
            work = repr((t.daily_at, t.timezone, t.every_minutes, rule.when, step.when, step.tool,
                         sorted(step.args.items(), key=str)))
            if work in seen_schedules and seen_schedules[work] != rule.id:
                errors.append(f"rule {rule.id}: duplicates scheduled work of rule {seen_schedules[work]}")
            seen_schedules.setdefault(work, rule.id)
    if mold.approvals:
        a = mold.approvals
        check_tool("approvals request", a.request_tool, a.request_args, mutation=True)
        amounts = monetary_fields(_schema(catalog, a.request_tool), a.request_tool)
        if "=amount" not in a.request_args.values() or any(a.request_args.get(k) != "=amount" for k in amounts):
            errors.append("approval request must bind the rule amount")
        if any(step.tool == a.request_tool for rule in mold.rules for step in rule.steps):
            errors.append("approval request cannot be the payment tool")
        check_tool("approvals read", a.read_tool, {a.read_id_arg: "=approval.id"}, mutation=False)
        for e in _expressions(a.request_args):
            check_expr("approvals request", e, money=False, foreach=True)
        if not EVENT.match(mold.approvals.decided_event):
            errors.append("approvals: invalid decided event")
    covered = {i for r in mold.rules for i in r.requirement_ids}
    for req in mold.requirements:
        if req.id not in covered:
            errors.append(f"requirement {req.id} has no rule")
    for d in mold.decisions:
        if not d.default and not d.evidence:
            errors.append(f"decision {d.id} has no evidence and is not marked default")
        if d.default and d.id not in mold.defaults:
            errors.append(f"decision {d.id} is a default but not listed in defaults")
    if mold.extraction:
        check_expr("extraction source", mold.extraction.source)
    for ex in mold.examples:
        if ex.event.startswith("schedule:"):
            if not any(r.trigger.kind == "schedule" for r in mold.rules):
                errors.append(f"example {ex.id}: no schedule rule")
            if problem := schedule_payload_error(ex.payload):
                errors.append(f"example {ex.id}: {problem}")
        if not set(ex.requirement_ids) <= requirement_ids:
            errors.append(f"example {ex.id}: unknown requirement")
    return errors
