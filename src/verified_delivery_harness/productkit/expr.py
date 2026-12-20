"""A small, safe expression language for product rules.

Expressions are parsed with Python's ``ast`` in ``eval`` mode and only a
whitelist of nodes is evaluated. There is no attribute access to Python
objects, no imports, no calls except the functions below, and no access to
anything outside the supplied environment. Rule text produced by a model or
a person can therefore select values and compute amounts, but can never run
code or name a tool that the validated mold does not already contain.

This module is copied verbatim into every generated product repository.
Standard library only.
"""

from __future__ import annotations

import ast
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

MAX_LENGTH = 1000  # attempts three and four: real multi-clause conditions reached 466


class ExprError(ValueError):
    """An expression is invalid or could not be evaluated."""


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        text = value.strip().replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return date.fromisoformat(text[:10])
    raise ExprError("not a date")


def days_between(start, end, tz=None):
    """Calendar days from start to end. With tz, both instants are first
    converted to that zone's local dates (a policy's "within 7 days" counts
    the business's days, across local midnight and daylight saving)."""
    if tz:
        return (_instant(end, tz).astimezone(ZoneInfo(tz)).date()
                - _instant(start, tz).astimezone(ZoneInfo(tz)).date()).days
    return (_date(end) - _date(start)).days


def percent_of(cents, percent):
    """Whole cents of ``percent`` of ``cents``, half up. Decimal arithmetic."""
    value = Decimal(int(cents)) * Decimal(str(percent)) / Decimal(100)
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def contains_any(text, words):
    if not isinstance(text, str):
        return False
    folded = text.casefold()
    return any(isinstance(w, str) and w.casefold() in folded for w in words or ())


def coalesce(*values):
    for value in values:
        if value is not None:
            return value
    return None


def lower(value):
    return value.casefold() if isinstance(value, str) else value


def clamp(value, low, high):
    return max(low, min(high, value))


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _instant(value, tz="UTC"):
    """An aware datetime. A date alone is midnight in ``tz``."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ExprError("not a time") from exc
    else:
        raise ExprError("not a time")
    if moment.tzinfo is None:
        try:
            moment = moment.replace(tzinfo=ZoneInfo(tz))
        except Exception as exc:
            raise ExprError("unknown time zone") from exc
    return moment


def hours_between(start, end, tz="UTC"):
    """Hours from start to end; a date-only value is local midnight in tz."""
    return (_instant(end, tz) - _instant(start, tz)).total_seconds() / 3600


def next_weekday(start, day, tz="UTC"):
    """ISO date of the first ``day`` (e.g. "Saturday") on or after start's local date."""
    if not isinstance(day, str) or day.strip().casefold()[:3] not in [d[:3] for d in WEEKDAYS]:
        raise ExprError("not a weekday")
    target = [d[:3] for d in WEEKDAYS].index(day.strip().casefold()[:3])
    local = _instant(start, tz).astimezone(ZoneInfo(tz)).date()
    return (local + timedelta(days=(target - local.weekday()) % 7)).isoformat()


def iso_week(value, tz="UTC"):
    """ISO week of a date or time, as "2026-W02"."""
    local = _instant(value, tz).astimezone(ZoneInfo(tz)).date() if not (
        isinstance(value, str) and len(value.strip()) == 10) else _date(value)
    year, week, _ = local.isocalendar()
    return f"{year}-W{week:02d}"


FIND_PATTERN = re.compile(r"[\w\s\\\-:/.\[\]{}()?|,^$]{1,60}")


def find(text, pattern):
    """The first match of a short pattern in text, or None. Deterministic: it
    reads a constrained value (a week, a reference) out of free text without
    a model. Patterns are short and may not nest repetition; money
    expressions may not use it (spec.validate)."""
    if not isinstance(text, str) or not isinstance(pattern, str) or not FIND_PATTERN.fullmatch(pattern):
        raise ExprError("invalid find pattern")
    if re.search(r"[)\]][*+?{]|[*+][*+{]|\{\d*,?\d*\}[*+{]", pattern):
        raise ExprError("nested repetition in find pattern")
    try:
        match = re.search(pattern, text[:4000])
    except re.error as exc:
        raise ExprError("invalid find pattern") from exc
    return match.group(0) if match else None


def digest(value):
    """Short canonical digest of JSON data: a semantic identity for content."""
    import hashlib
    import json

    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:24]


FUNCTIONS = {
    "len": len,
    "min": min,
    "max": max,
    "abs": abs,
    "int": int,
    "days_between": days_between,
    "percent_of": percent_of,
    "contains_any": contains_any,
    "coalesce": coalesce,
    "lower": lower,
    "clamp": clamp,
    "digest": digest,
    "str": str,
    "hours_between": hours_between,
    "next_weekday": next_weekday,
    "iso_week": iso_week,
    "find": find,
}

_ALLOWED = (
    ast.Expression,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.BinOp,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.FloorDiv,
    ast.Mod,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.IfExp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Attribute,
    ast.Subscript,
    ast.Constant,
    ast.List,
    ast.Tuple,
)


def parse(text: str) -> ast.Expression:
    if not isinstance(text, str) or not text.strip():
        raise ExprError("empty expression")
    if len(text) > MAX_LENGTH:
        raise ExprError("expression too long")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ExprError("syntax error") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise ExprError(f"unsupported syntax: {type(node).__name__}")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ExprError("private attribute")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
                raise ExprError("unknown function")
            if node.keywords:
                raise ExprError("keyword arguments are not supported")
        if isinstance(node, ast.Constant) and not isinstance(
            node.value, (str, int, float, bool, type(None))
        ):
            raise ExprError("unsupported constant")
    return tree


def event_paths(text):
    yield from access_paths(text, "event")


def access_paths(text, root):
    """Include bracket access, which dotted expression references omit."""
    for node in ast.walk(parse(text)):
        if not isinstance(node, (ast.Attribute, ast.Subscript)):
            continue
        path = []
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Attribute):
                path.append(node.attr)
            elif isinstance(node.slice, ast.Constant):
                path.append(node.slice.value)
            else:
                path.append(None)
            node = node.value
        if isinstance(node, ast.Name) and node.id == root:
            yield tuple(reversed(path))


def references(text: str) -> set[str]:
    """Dotted names an expression reads, e.g. {'event.order_id', 'reads.order.lines'}."""
    found = set()

    def dotted(node):
        parts = []
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Attribute):
                parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return ".".join(reversed(parts))
        return None

    tree = parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Subscript, ast.Name)):
            name = dotted(node)
            if name and name.split(".")[0] not in FUNCTIONS and name not in LITERALS:
                found.add(name)
    # Keep only maximal paths.
    return {n for n in found if not any(o != n and o.startswith(n + ".") for o in found)}


def roots(text: str) -> set[str]:
    return {name.split(".")[0] for name in references(text)}


LITERALS = {"true", "True", "false", "False", "null", "None"}


class _Missing:
    pass


MISSING = _Missing()


def _get(value, key):
    if isinstance(value, dict):
        return value.get(key, MISSING)
    if isinstance(value, (list, tuple)) and isinstance(key, int):
        return value[key] if -len(value) <= key < len(value) else MISSING
    return MISSING


def evaluate(text: str, env: dict):
    """Evaluate an expression. Missing fields raise ExprError: a rule never
    proceeds on data it does not have."""
    tree = parse(text)

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in ("true", "True"):
                return True
            if node.id in ("false", "False"):
                return False
            if node.id in ("null", "None"):
                return None
            if node.id not in env:
                raise ExprError(f"unknown name {node.id}")
            return env[node.id]
        if isinstance(node, ast.Attribute):
            value = _get(ev(node.value), node.attr)
            if value is MISSING:
                raise ExprError(f"missing field {node.attr}")
            return value
        if isinstance(node, ast.Subscript):
            value = _get(ev(node.value), ev(node.slice))
            if value is MISSING:
                raise ExprError("missing item")
            return value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [ev(e) for e in node.elts]
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                result = True
                for v in node.values:
                    result = ev(v)
                    if not result:
                        return result
                return result
            result = False
            for v in node.values:
                result = ev(v)
                if result:
                    return result
            return result
        if isinstance(node, ast.UnaryOp):
            value = ev(node.operand)
            return (not value) if isinstance(node.op, ast.Not) else -value
        if isinstance(node, ast.BinOp):
            left, right = ev(node.left), ev(node.right)
            if isinstance(left, float) or isinstance(right, float):
                raise ExprError("use integer cents, not floats, in arithmetic")
            ops = {
                ast.Add: lambda a, b: a + b,
                ast.Sub: lambda a, b: a - b,
                ast.Mult: lambda a, b: a * b,
                ast.FloorDiv: lambda a, b: a // b,
                ast.Mod: lambda a, b: a % b,
            }
            try:
                return ops[type(node.op)](left, right)
            except (TypeError, ZeroDivisionError) as exc:
                raise ExprError("invalid arithmetic") from exc
        if isinstance(node, ast.Compare):
            def is_null(n):
                return isinstance(n, ast.Name) and n.id in ("null", "None") or (
                    isinstance(n, ast.Constant) and n.value is None)
            try:
                left = ev(node.left)
            except ExprError as exc:
                # An explicit null test ("x != null", "x is None") of absent
                # data (a missing field, or a field of an optional read that
                # returned nothing) means null; any other use still raises.
                if not (len(node.ops) == 1 and is_null(node.comparators[0])
                        and isinstance(node.ops[0], ast.Eq | ast.NotEq | ast.Is | ast.IsNot)
                        and str(exc).startswith(("missing field", "missing item"))):
                    raise
                left = None
            for op, comparator in zip(node.ops, node.comparators, strict=True):
                right = ev(comparator)
                try:
                    ok = {
                        ast.Eq: lambda a, b: a == b,
                        ast.NotEq: lambda a, b: a != b,
                        ast.Lt: lambda a, b: a < b,
                        ast.LtE: lambda a, b: a <= b,
                        ast.Gt: lambda a, b: a > b,
                        ast.GtE: lambda a, b: a >= b,
                        ast.In: lambda a, b: a in b,
                        ast.NotIn: lambda a, b: a not in b,
                        ast.Is: lambda a, b: a is b,
                        ast.IsNot: lambda a, b: a is not b,
                    }[type(op)](left, right)
                except TypeError as exc:
                    raise ExprError("invalid comparison") from exc
                if not ok:
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return ev(node.body) if ev(node.test) else ev(node.orelse)
        if isinstance(node, ast.Call) and node.func.id == "coalesce":
            # The explicit fallback form: an argument whose data is absent (a
            # missing field, or a field of an optional read that returned
            # nothing) counts as null. Any other error still raises.
            for a in node.args:
                try:
                    value = ev(a)
                except ExprError as exc:
                    if not str(exc).startswith(("missing field", "missing item")):
                        raise
                    continue
                if value is not None:
                    return value
            return None
        if isinstance(node, ast.Call):
            args = [ev(a) for a in node.args]
            try:
                return FUNCTIONS[node.func.id](*args)
            except ExprError:
                raise
            except (TypeError, ValueError, ArithmeticError) as exc:
                raise ExprError(f"{node.func.id} failed") from exc
        raise ExprError("unsupported expression")

    return ev(tree)
