"""Checks that tie a plan and its examples to what the live World accepts.

Attempt three passed 9/9 product tests and 34/34 examiner checks, then
failed every live ticket: rules posted to a harness-default channel the World
does not have (channel_unknown) and read an event field live deliveries never
carry (event.received_at). Both passed because the examples and the mock World
were written from the same assumptions as the plan. These checks use evidence
the plan cannot invent:

- a chat channel is usable only when a person, a policy page or the order
  named it (a "#name" in verbatim evidence) or a non-default decision holds
  it; a harness default is never a verified resource;
- live deliveries carry identifiers (ticket_id, order_id) and nothing else,
  unless a payload key was observed on a live delivery; any other data is
  read from documented tools, and event time is `now`.

Nothing here names a client.
"""

from __future__ import annotations

import json
import re

CHANNEL_TOKEN = re.compile(r"(?<![\w#])#([a-z0-9][a-z0-9_\-]{1,40})", re.IGNORECASE)
EVENT_FIELD = re.compile(r"""\bevent\s*(?:\.\s*|\[\s*['"])([A-Za-z_][A-Za-z0-9_]*)""")
SCHEDULE_FIELDS = frozenset({"slot", "rule"})
STEP_GROUPS = ("steps", "otherwise", "handoff", "on_rejected")


def identifier(field: str) -> bool:
    f = field.casefold()
    return f == "id" or f.endswith(("_id", "_ids"))


def channels_in(text: str) -> set[str]:
    return {m.group(1).casefold() for m in CHANNEL_TOKEN.finditer(text or "")}


def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def verified_channels(mold_or_data) -> set[str]:
    """Channels named in non-default evidence, plus non-default channel decisions."""
    found: set[str] = set()
    for group in ("requirements", "decisions", "examples"):
        for item in _get(mold_or_data, group, []) or []:
            if group == "decisions" and _get(item, "default"):
                continue
            for ev in _get(item, "evidence", []) or []:
                if _get(ev, "source") != "default":
                    found |= channels_in(_get(ev, "quote") or "")
    for d in _get(mold_or_data, "decisions", []) or []:
        if _get(d, "kind") == "channel" and not _get(d, "default") and isinstance(_get(d, "value"), str):
            value = _get(d, "value").lstrip("#").casefold()
            if value:
                found.add(value)
    return found


def _channel_value(arg, decisions):
    """(value, why) for a channel argument: a literal, or a decision reference."""
    if not isinstance(arg, str):
        return None, "not a string"
    if arg.startswith("="):
        m = re.fullmatch(r"=\s*d\.([A-Za-z_][A-Za-z0-9_]*)\s*", arg)
        if not m:
            return None, "computed channel"
        d = decisions.get(m.group(1))
        if d is None:
            return None, f"unknown decision d.{m.group(1)}"
        if _get(d, "default"):
            return None, f"d.{m.group(1)} is a harness default nobody confirmed"
        value = _get(d, "value")
        return (value.lstrip("#").casefold() if isinstance(value, str) else None), ""
    return arg.lstrip("#").casefold(), ""


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def plan_findings(mold, observed_fields=None) -> list[str]:
    """Errors for rules that depend on resources or event data the World does
    not provide. Fed back to planning and repair like validation errors."""
    errors = []
    verified = verified_channels(mold)
    decisions = {_get(d, "id"): d for d in _get(mold, "decisions", []) or []}
    # Fields every verified example of an event carries: a rule must not
    # require an identifier the event does not deliver (attempt four read
    # event.order_id on tickets that carry only ticket_id).
    carried = {}
    for ex in _get(mold, "examples", []) or []:
        ev, payload = _get(ex, "event") or "", _get(ex, "payload") or {}
        if ev and not ev.startswith("schedule:") and isinstance(payload, dict):
            carried[ev] = carried[ev] & set(payload) if ev in carried else set(payload)
    for rule in _get(mold, "rules", []) or []:
        rid = _get(rule, "id")
        trigger = _get(rule, "trigger")
        schedule = _get(trigger, "kind") == "schedule"
        event = _get(trigger, "event")
        fields = (observed_fields or {}).get(event, ())
        dumped = rule.model_dump() if hasattr(rule, "model_dump") else rule
        for text in _strings({k: v for k, v in dumped.items() if k not in ("title", "summary", "requirement_ids")}):
            for field in EVENT_FIELD.findall(text):
                if schedule and field in SCHEDULE_FIELDS:
                    continue
                if not schedule and event in carried and field not in carried[event] and field not in fields:
                    errors.append(
                        f"rule {rid}: event.{field} is not carried by live deliveries ({event} examples carry "
                        f"only {sorted(carried[event])}); read it from a documented tool via the record those identify")
                    continue
                if not schedule and (identifier(field) or field in fields):
                    continue
                errors.append(
                    f"rule {rid}: event.{field} is not carried by live deliveries (they carry identifiers only); "
                    "read the data from a documented tool, and use now for the event time")
        override = (_get(rule, "approval_args", {}) or {}).get("channel")
        if override is not None:
            value, why = _channel_value(override, decisions)
            if value is None or value not in verified:
                reason = why or f"'{value}' was never named by a person, a policy page or the order"
                errors.append(f"rule {rid}: approval channel is unverified ({reason}); verified channels: "
                              f"{sorted(verified) or 'none'}")
        for group in STEP_GROUPS:
            for step in _get(rule, group, []) or []:
                args = _get(step, "args", {}) or {}
                if "channel" not in args:
                    continue
                value, why = _channel_value(args["channel"], decisions)
                if value is None or value not in verified:
                    reason = why or f"'{value}' was never named by a person, a policy page or the order"
                    errors.append(
                        f"rule {rid}: {_get(step, 'tool')} channel is unverified ({reason}); verified channels: "
                        f"{sorted(verified) or 'none'}. Without a verified channel, hand off with no post "
                        "(the delivery is deferred for review)")
    errors += evidence_gate_findings(mold)
    return sorted(set(errors))


def evidence_gate_findings(mold) -> list[str]:
    """A rule that moves money for a requirement whose evidence makes a photo
    (or receipt) a precondition must check for it in its own condition, read
    from data, and must never default it to present. Handing off when it is
    absent (handoff_when) also satisfies the gate."""
    from .conflicts import EVIDENCE_NOUNS, evidence_gates, requires_evidence

    gated = {_get(r, "id"): evidence_gates(r) for r in _get(mold, "requirements", []) or []}
    errors = []
    for rule in _get(mold, "rules", []) or []:
        kinds = set().union(*(gated.get(rid, set()) for rid in _get(rule, "requirement_ids", []) or []))
        pays = any(_get(st, "money") for g in ("steps", "otherwise") for st in _get(rule, g, []) or [])
        if not kinds or not pays:
            continue
        when, handoff = _get(rule, "when") or "", _get(rule, "handoff_when") or ""
        for kind in sorted(kinds):
            ok, why = requires_evidence(when, kind)
            words = EVIDENCE_NOUNS.get(kind, (kind,))
            hands_off = (any(w in handoff.casefold() for w in words)
                         and bool(re.search(r"(?i)\bnot\b|==\s*false|!=\s*true", handoff))
                         and not re.search(rf"(?i)coalesce\([^()]*({'|'.join(words)})[^()]*,\s*(true|1)\s*\)", handoff))
            if not ok and not hands_off:
                errors.append(f"rule {_get(rule, 'id')}: moves money for a requirement that needs a {kind}, but "
                              f"{why}; require the {kind} from a tool read in when, or hand off when it is absent, "
                              f"and never assume it exists")
    return errors


def example_findings(example, verified, observed_fields=None) -> list[str]:
    """Why an example could never happen live, or [] when it could."""
    out = []
    event = _get(example, "event") or ""
    payload = _get(example, "payload") or {}
    if not event.startswith("schedule:") and isinstance(payload, dict):
        fields = (observed_fields or {}).get(event, ())
        extra = sorted(k for k in payload if not identifier(k) and k not in fields)
        if extra:
            out.append(f"payload fields {extra} are not carried by live deliveries (identifiers only)")
    for exp in _get(example, "expect_effects", []) or []:
        args = _get(exp, "args") or {}
        ch = args.get("channel") if isinstance(args, dict) else None
        if isinstance(ch, str) and ch.lstrip("#").casefold() not in verified:
            out.append(f"expects a post to unverified channel '{ch}'")
    return out


def observed_event_fields(inbox_bodies) -> dict[str, set[str]]:
    """Payload keys seen on live deliveries ([type, time, payload] bodies)."""
    seen = {}
    for raw in inbox_bodies:
        try:
            body = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            continue
        if not isinstance(body, list) or len(body) != 3:
            continue
        event, _, payload = body
        if isinstance(event, str) and event and event != "slot" and isinstance(payload, dict):
            seen.setdefault(event, set()).update(payload)
    return seen


DOCUMENTED = re.compile(
    r"\b(?P<event>[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+)\b(?:\s+webhook|\s+event)?\s+(?:supplies|carries|includes|contains|with)\s+"
    r"(?P<fields>[a-z][a-z0-9_]*(?:\s*(?:,|and)\s*[a-z][a-z0-9_]*)*)", re.IGNORECASE)


def documented_event_fields(tools, *texts) -> dict[str, set[str]]:
    """Payload fields the World's documentation says an event carries
    ("meter.closed webhook supplies batch")."""
    found = {}
    for text in [t.get("description") or "" for t in tools or []] + [x or "" for x in texts]:
        for m in DOCUMENTED.finditer(text):
            fields = re.split(r"\s*,\s*|\s+and\s+", m.group("fields"), flags=re.IGNORECASE)
            found.setdefault(m.group("event"), set()).update(fields)
    return found


def check_args(schema: dict, args: dict) -> str | None:
    """A strict reading of a documented input schema, as the World applies
    it: missing required fields, unknown fields, wrong basic types."""
    if not isinstance(args, dict):
        return "invalid_arguments"
    props = schema.get("properties", {}) or {}
    for name in schema.get("required", []) or []:
        if name not in args:
            return f"invalid_arguments:missing:{name}"
    if schema.get("additionalProperties") is False:
        extra = set(args) - set(props)
        if extra:
            return f"invalid_arguments:unknown:{min(extra)}"
    types = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list}
    for name, value in args.items():
        kind = (props.get(name) or {}).get("type")
        want = types.get(kind)
        if want is None:
            continue
        if want is int and (type(value) is not int):
            return f"invalid_arguments:type:{name}"
        if want is not int and not isinstance(value, want):
            return f"invalid_arguments:type:{name}"
        minimum = (props.get(name) or {}).get("minimum")
        if want is int and isinstance(minimum, int) and value < minimum:
            return f"invalid_arguments:minimum:{name}"
        if want is str and (props.get(name) or {}).get("minLength") and not value:
            return f"invalid_arguments:empty:{name}"
    return None
