import asyncio
import json
import re
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .diagnostics import stage


class WorldToolError(Exception):
    """A world tool returned an unsuccessful result."""

    code = None


CODE = re.compile(r"[a-z][a-z0-9_]{1,63}|[1-5][0-9]{2}")


def error_code(value, default=None):
    """A World error code from a string, number or nested error object.

    Tool descriptions name codes such as out_of_stock and exceeds_remaining.
    The location varies by layer, so look in error and code fields only.
    """
    for _ in range(4):
        if not isinstance(value, dict):
            break
        value = value.get("code", value.get("error"))
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if isinstance(value, str) and CODE.fullmatch(value.strip()):
        return value.strip()
    return default


class WorldClient:
    def __init__(
        self,
        mcp_url: str,
        token: str,
        timeout: float = 30.0,
    ):
        self.mcp_url = mcp_url
        self.token = token
        self.timeout = timeout
        self._binding = ContextVar("world_session", default=None)

    @asynccontextmanager
    async def session(self):
        headers = {
            "Authorization": f"Bearer {self.token}",
        }

        async with (
            httpx2.AsyncClient(
                headers=headers,
                timeout=self.timeout,
            ) as http_client,
            streamable_http_client(
                self.mcp_url,
                http_client=http_client,
            ) as streams,
        ):
            read_stream, write_stream, *_ = streams

            async with ClientSession(
                read_stream,
                write_stream,
                read_timeout_seconds=self.timeout,
            ) as session:
                with stage("initialize"):
                    await session.initialize()
                yield session

    @asynccontextmanager
    async def batch(self):
        # Keep ordinary application failures out of the SDK's task groups.
        # Cancellation must still propagate through their cancel scopes.
        failure = None
        async with self.session() as session:
            token = self._binding.set((asyncio.current_task(), session))
            try:
                yield
            except Exception as exc:  # noqa: BLE001 - rethrow after SDK teardown
                failure = exc
            finally:
                self._binding.reset(token)
        if failure is not None:
            raise failure

    @asynccontextmanager
    async def connection(self):
        bound = self._binding.get()
        if bound and bound[0] is asyncio.current_task():
            yield bound[1]
        else:
            async with self.session() as session:
                yield session

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = []

        async with self.connection() as session:
            result = await session.list_tools()

            tools.extend(tool.model_dump(by_alias=True) for tool in result.tools)

            while result.next_cursor:
                from mcp.types import PaginatedRequestParams

                result = await session.list_tools(
                    params=PaginatedRequestParams(cursor=result.next_cursor)
                )

                tools.extend(tool.model_dump(by_alias=True) for tool in result.tools)

        return tools

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> Any:

        async with self.connection() as session:
            result = await session.call_tool(
                name,
                arguments=arguments or {},
                read_timeout_seconds=self.timeout,
            )

            return self.parse_result(result)

    @staticmethod
    def parse_result(result) -> Any:
        if getattr(result, "is_error", False):
            error = WorldToolError("World tool returned an error")
            for item in getattr(result, "content", None) or []:
                text = getattr(item, "text", None)
                if not isinstance(text, str):
                    continue
                try:
                    text = json.loads(text)
                except json.JSONDecodeError:
                    pass
                if isinstance(text, dict) and "error" not in text:
                    text = text.get("data", text)
                error.code = error_code(text)
                if error.code:
                    break
            raise error

        structured = getattr(result, "structured_content", None)

        if structured is not None:
            return structured

        content = getattr(result, "content", None)

        if content is None:
            raise WorldToolError("Unsupported world tool response")

        values = []

        for item in content:
            if getattr(item, "type", None) == "text":
                try:
                    values.append(json.loads(item.text))
                except json.JSONDecodeError:
                    values.append(item.text)
            else:
                values.append(item.model_dump())

        if len(values) == 1:
            return values[0]

        return values
