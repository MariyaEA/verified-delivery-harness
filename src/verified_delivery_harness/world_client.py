import json
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


class WorldToolError(Exception):
    """A world tool returned an unsuccessful result."""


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
                await session.initialize()
                yield session

    @asynccontextmanager
    async def batch(self):
        # A client belongs to one delivery task. Keep MCP context entry and
        # exit in that task, including when a delivery is cancelled.
        async with self.session() as session:
            self.bound = session
            try:
                yield
            finally:
                self.bound = None

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = []

        async with self.session() as session:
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

        if session := getattr(self, "bound", None):
            return self.parse_result(
                await session.call_tool(
                    name, arguments=arguments or {}, read_timeout_seconds=self.timeout
                )
            )
        async with self.session() as session:
            result = await session.call_tool(
                name,
                arguments=arguments or {},
                read_timeout_seconds=self.timeout,
            )

            return self.parse_result(result)

    @staticmethod
    def parse_result(result) -> Any:
        if getattr(result, "is_error", False):
            raise WorldToolError("World tool returned an error")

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
