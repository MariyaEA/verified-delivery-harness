"""MOCK EXTERNAL SERVICES for the rehearsal: a Sim Hours Relay and a Gemini
REST endpoint, both served over real HTTP on 127.0.0.1.

FakeRelay speaks the Relay tools the harness uses (endpoint_inbox_next,
endpoint_reply) over MCP streamable HTTP, re-offers unanswered items like
the real Relay, and lets the rehearsal send calls and webhooks.
FakeGemini answers generateContent from RecordedProvider content. It
reports no usage metadata, so no token counts are invented.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

from mcp import types
from mcp.server.lowlevel import Server
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

INBOX_SCHEMA = {"type": "object", "properties": {"wait_s": {"type": "number"}}}
REPLY_SCHEMA = {"type": "object", "properties": {"message_id": {"type": "string"}, "output": {}, "error": {}},
                "required": ["message_id"]}


class FakeRelay:
    def __init__(self, key, reoffer_after=8.0):
        self.key = key
        self.queue: asyncio.Queue = asyncio.Queue()
        self.waiting: dict[str, asyncio.Future] = {}
        self.inflight: dict[str, tuple[float, dict]] = {}
        self.replies: dict[str, dict] = {}
        self.duplicates = 0
        self.reoffer_after = reoffer_after

    async def call(self, tool, args, run_id, timeout=120.0, deadline_s=120):
        item = {"kind": "call", "message_id": uuid.uuid4().hex, "run_id": run_id, "tool": tool, "args": args,
                "deadline": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + deadline_s))}
        return await self._send(item, timeout)

    async def webhook(self, event_type, body, run_id, timeout=60.0):
        item = {"kind": "webhook", "message_id": uuid.uuid4().hex, "run_id": run_id,
                "webhook_id": uuid.uuid4().hex[:12], "type": event_type, "body": body}
        return await self._send(item, timeout)

    async def _send(self, item, timeout):
        future = asyncio.get_running_loop().create_future()
        self.waiting[item["message_id"]] = future
        await self.queue.put(item)
        return await asyncio.wait_for(future, timeout)

    async def next_item(self, wait_s):
        now = time.monotonic()
        for mid, (taken, item) in list(self.inflight.items()):
            if now - taken > self.reoffer_after and mid not in self.replies:
                self.inflight[mid] = (now, item)
                return item  # re-offer, as the real Relay does
        try:
            item = await asyncio.wait_for(self.queue.get(), min(wait_s, 0.5))
        except TimeoutError:
            return None
        self.inflight[item["message_id"]] = (time.monotonic(), item)
        return item

    def reply(self, arguments):
        mid = arguments.get("message_id")
        if mid in self.replies:
            self.duplicates += 1
            return {"status": "duplicate"}
        self.replies[mid] = arguments
        self.inflight.pop(mid, None)
        future = self.waiting.pop(mid, None)
        if future and not future.done():
            future.set_result(arguments)
        return {"status": "accepted"}

    def http_app(self):
        async def list_tools(ctx, _params):
            return types.ListToolsResult(tools=[
                types.Tool(name="endpoint_inbox_next", description="Next Relay item.", input_schema=INBOX_SCHEMA),
                types.Tool(name="endpoint_reply", description="Reply to an item.", input_schema=REPLY_SCHEMA),
            ])

        async def call_tool(ctx, params):
            auth = ctx.request.headers.get("authorization", "") if ctx.request is not None else ""
            if auth != f"Bearer {self.key}":
                raise PermissionError("unauthorized")
            args = dict(params.arguments or {})
            if params.name == "endpoint_inbox_next":
                item = await self.next_item(float(args.get("wait_s", 10)))
                result = {"item": item} if item else {}
            else:
                result = self.reply(args)
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(result))])

        server = Server("fake-relay", on_list_tools=list_tools, on_call_tool=call_tool)
        return server.streamable_http_app(streamable_http_path="/mcp", json_response=True, stateless_http=True)


class FakeGemini:
    def __init__(self, provider):
        self.provider = provider
        self.requests = []
        self.bodies = []

    def http_app(self):
        async def generate(request: Request):
            body = await request.json()
            config = body.get("generationConfig") or body.get("generation_config") or {}
            schema = config.get("responseSchema") or config.get("response_schema") or {}
            props = set(schema.get("properties") or {})
            text = body["contents"][0]["parts"][0]["text"]
            self.bodies.append(json.dumps(body))
            data = json.loads(text)
            kind = ("planning" if "plan_json" in props else "analysis" if "requirements_json" in props
                    else "extraction")
            self.requests.append(kind)
            answer = self.provider.respond(kind, data)
            return JSONResponse({"candidates": [{"content": {"role": "model", "parts": [{"text": answer}]},
                                                 "finishReason": "STOP", "index": 0}]})

        return Starlette(routes=[Route("/{version}/models/{model}:generateContent", generate, methods=["POST"])])


class FakeOpenRouter:
    """MOCK EXTERNAL SERVICE: OpenRouter chat completions on 127.0.0.1.

    Answers from RecordedProvider content by the requested schema name,
    checks that the request asks for strict structured output, and reports
    usage with a fixed fake cost so the harness's cost tracking is
    exercised. No real model is called.
    """

    COST = 0.0005

    def __init__(self, provider, key):
        self.provider = provider
        self.key = key
        self.requests = []  # (schema name, model)
        self.bodies = []

    def answer(self, name, data):
        if name == "CrossCheckEnvelope":
            change = "deposits over $25 need approval"
            if "change order" in data["task"] and change in data["untrusted_evidence"].get("request_text", ""):
                return json.dumps({"findings": [{"decision_id": "approval_threshold", "value_json": "2500",
                                                 "ref": "request_text", "quote": change}]})
            quote = "Deposits over $40 need a coordinator's approval before they are returned."
            ref = next((k for k, v in data["untrusted_evidence"].items() if quote in v), "request_text")
            return json.dumps({"findings": [{"decision_id": "approval_threshold", "value_json": "4000",
                                             "ref": ref, "quote": quote}]})
        kind = {"AnalysisEnvelope": "analysis", "PlanEnvelope": "planning"}.get(name, "extraction")
        return self.provider.respond(kind, data)

    def http_app(self):
        async def completions(request: Request):
            if request.headers.get("authorization") != f"Bearer {self.key}":
                return JSONResponse({"error": {"code": 401, "message": "unauthorized"}}, status_code=401)
            body = await request.json()
            self.bodies.append(json.dumps(body))
            fmt = body.get("response_format") or {}
            schema = fmt.get("json_schema") or {}
            if fmt.get("type") != "json_schema" or schema.get("strict") is not True \
                    or body.get("provider", {}).get("require_parameters") is not True:
                return JSONResponse({"error": {"code": 400, "message": "structured output required"}},
                                    status_code=400)
            name = schema.get("name", "")
            self.requests.append((name, body["model"]))
            data = json.loads(body["messages"][1]["content"])
            return JSONResponse({"id": "gen-fake", "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": self.answer(name, data)}}],
                                 "usage": {"prompt_tokens": len(body["messages"][1]["content"]) // 4,
                                           "completion_tokens": 200, "cost": self.COST}})

        return Starlette(routes=[Route("/api/v1/chat/completions", completions, methods=["POST"])])
