"""Classify documented World tools without trusting their descriptions.

Only the input schema decides what a tool is: a tool whose schema accepts
an ``idempotency_key`` is a side effect; one that also takes an integer
amount moves money. Descriptions are kept only as hashed, length-limited
data for the planner and for webhook-name discovery, and nothing in a
description can mark a tool as safe, add a tool or change an argument.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass

from ..productkit.spec import FACTORY_ONLY

WEBHOOK = re.compile(r"\b([a-z][a-z0-9_]{1,30}\.[a-z][a-z0-9_]{1,30})\s+webhook")
MONEY_WORDS = ("refund", "credit", "charge", "payout", "payment", "deposit", "pay_")


@dataclass(frozen=True)
class ToolInfo:
    name: str
    required: tuple[str, ...]
    properties: tuple[str, ...]
    effect: bool
    money: bool
    factory_only: bool
    description_sha256: str


def schema_of(tool: dict) -> dict:
    return tool.get("inputSchema", tool.get("input_schema", {})) or {}


def classify(tools: list[dict]) -> dict[str, ToolInfo]:
    out = {}
    for tool in tools:
        name = tool.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            continue
        schema = schema_of(tool)
        props = schema.get("properties", {}) or {}
        effect = "idempotency_key" in props
        integer_amount = any(
            "amount" in k or k.endswith("_cents") for k, v in props.items()
            if isinstance(v, dict) and v.get("type") in ("integer", "number")
        )
        money = effect and (integer_amount or any(w in name for w in MONEY_WORDS))
        description = tool.get("description") or ""
        out[name] = ToolInfo(
            name=name,
            required=tuple(sorted(schema.get("required", []) or [])),
            properties=tuple(sorted(props)),
            effect=effect,
            money=money,
            factory_only=name in FACTORY_ONLY,
            description_sha256=hashlib.sha256(description.encode()).hexdigest(),
        )
    return out


def app_catalog(tools: list[dict]) -> dict[str, dict]:
    """Name -> definition for tools a product may use (no factory-only tools)."""
    return {
        t["name"]: {"inputSchema": schema_of(t)}
        for t in tools
        if isinstance(t.get("name"), str) and t["name"] not in FACTORY_ONLY
    }


def webhooks(tools: list[dict]) -> list[str]:
    """Event names documented as webhooks (pattern match only)."""
    found = set()
    for tool in tools:
        for match in WEBHOOK.finditer(tool.get("description") or ""):
            found.add(match.group(1))
    return sorted(found)


def planner_view(tools: list[dict]) -> list[dict]:
    """What the planner sees: schemas plus descriptions marked as data."""
    info = classify(tools)
    view = []
    for tool in tools:
        name = tool.get("name")
        if name not in info or info[name].factory_only:
            continue
        view.append(
            {
                "name": name,
                "input_schema": schema_of(tool),
                "classification": {
                    k: v for k, v in asdict(info[name]).items() if k in ("effect", "money")
                },
                "untrusted_description": (tool.get("description") or "")[:400],
            }
        )
    return view


def fingerprint(tools: list[dict]) -> str:
    """Stable digest of the names and schemas (not descriptions)."""
    import json

    data = sorted((t.get("name"), schema_of(t)) for t in tools if isinstance(t.get("name"), str))
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
