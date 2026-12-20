"""In-memory World for the product's own tests. Not used in production.

Reads answer from a fixture: {tool: {key: response}} where key is the value
of the tool call's first argument in sorted order. Writes are recorded and
deduplicated by idempotency key, like the real World's replay.
"""

from __future__ import annotations

import hashlib
import json


class FakeWorld:
    def __init__(self, fixture=None, approval_status=None, flow=None):
        self.fixture = fixture or {}
        self.writes = {}
        self.calls = []
        self.flow = flow
        self.approval_status = approval_status

    async def read(self, tool, args):
        self.calls.append(("read", tool, dict(args)))
        if tool in self.fixture:
            table = self.fixture[tool]
            k = str(args[min(args)]) if args else ""
            if k in table:
                return {"ok": True, "data": table[k]}
            if "*" in table:
                return {"ok": True, "data": table["*"]}
            if not args and len(table) == 1:  # a tool without arguments has one answer
                return {"ok": True, "data": next(iter(table.values()))}
        if self.approval_status and (tool == self.flow.read_tool if self.flow else "approval" in tool):
            return {"ok": True, "data": {self.flow.status_field if self.flow else "status": self.approval_status, **args}}
        return {"ok": False, "error": {"code": "not_found"}}

    async def write(self, tool, args, key):
        self.calls.append(("write", tool, dict(args)))
        if key not in self.writes:
            response = {"ok": True}
            if (tool == self.flow.request_tool if self.flow else "approval" in tool):
                response[self.flow.id_field if self.flow else "approval_id"] = "A-" + hashlib.sha256(key.encode()).hexdigest()[:10]
            self.writes[key] = (tool, dict(args), response)
        return {"ok": True, "data": self.writes[key][2]}

    def effects(self):
        return [(tool, args) for tool, args, _ in self.writes.values()]

    def digest(self):
        return hashlib.sha256(json.dumps(self.effects(), sort_keys=True).encode()).hexdigest()
