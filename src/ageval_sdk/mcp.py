"""Lightweight MCP client helper for task ``run.py`` loops (zero ``ageval`` imports).

Connects to the Attempt's configured MCP recording proxy over the parent Agent
Service socket, converts ``tools/list`` schemas for ``openai-http`` and
``anthropic-http``, executes ``tools/call``, and formats structured tool
messages for multi-turn task loops.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ageval_sdk.agent import AgentSession, _parent_call


@dataclass(frozen=True, slots=True)
class McpToolResult:
    """Structured result from one MCP ``tools/call`` invocation."""

    server: str
    tool_name: str
    tool_call_id: str
    content: str
    is_error: bool = False
    structured_content: object = None
    raw_output: object = None

    def to_openai_message(self) -> dict[str, object]:
        """Format as an OpenAI chat ``role: "tool"`` message."""
        return {
            "role": "tool",
            "tool_call_id": self.tool_call_id,
            "content": self.content,
        }

    def to_anthropic_block(self) -> dict[str, object]:
        """Format as an Anthropic ``tool_result`` content block."""
        block: dict[str, object] = {
            "type": "tool_result",
            "tool_use_id": self.tool_call_id,
            "content": self.content,
        }
        if self.is_error:
            block["is_error"] = True
        return block


def mcp_tools_for_openai(tools: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Convert MCP ``tools/list`` items into ``openai-http`` / ``anthropic-http`` ``tools=``."""
    out: list[dict[str, object]] = []
    for item in tools:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        raw_schema = item.get("inputSchema") or item.get("input_schema")
        params: dict[str, object] = (
            dict(raw_schema)
            if isinstance(raw_schema, Mapping)
            else {"type": "object", "properties": {}}
        )
        fn: dict[str, object] = {"name": name, "parameters": params}
        desc = item.get("description")
        if isinstance(desc, str) and desc.strip():
            fn["description"] = desc.strip()
        out.append({"type": "function", "function": fn})
    return out


def mcp_tools_for_anthropic(tools: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Convert MCP ``tools/list`` items into Anthropic Messages ``tools`` definitions."""
    out: list[dict[str, object]] = []
    for item in tools:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        raw_schema = item.get("inputSchema") or item.get("input_schema")
        schema: dict[str, object] = (
            dict(raw_schema)
            if isinstance(raw_schema, Mapping)
            else {"type": "object", "properties": {}}
        )
        entry: dict[str, object] = {"name": name, "input_schema": schema}
        desc = item.get("description")
        if isinstance(desc, str) and desc.strip():
            entry["description"] = desc.strip()
        out.append(entry)
    return out


def format_openai_tool_message(result: McpToolResult) -> dict[str, object]:
    """Build an OpenAI ``role: "tool"`` message from *result*."""
    return result.to_openai_message()


def format_anthropic_tool_result(result: McpToolResult) -> dict[str, object]:
    """Build an Anthropic ``tool_result`` block from *result*."""
    return result.to_anthropic_block()


class McpClient:
    """Async MCP client backed by the Attempt's parent recording proxy."""

    def __init__(self) -> None:
        self._tool_servers: dict[str, str] = {}
        self._call_seq = 0

    async def list_tools(self, *, server: str | None = None) -> list[dict[str, object]]:
        """Query ``tools/list`` from one or all declared MCP servers."""
        payload: dict[str, object] = {"op": "mcp_list_tools"}
        if server:
            payload["server"] = server
        resp = await _parent_call(payload)
        if not resp.get("ok"):
            err = str(resp.get("error") or "mcp_list_tools_failed")
            raise RuntimeError(err)
        raw = resp.get("tools")
        tools = (
            [dict(item) for item in raw if isinstance(item, Mapping)]
            if isinstance(raw, list)
            else []
        )
        for item in tools:
            tname = str(item.get("name") or "").strip()
            sname = str(item.get("server") or "").strip()
            if tname and sname:
                self._tool_servers[tname] = sname
        return tools

    async def openai_tools(self, *, server: str | None = None) -> list[dict[str, object]]:
        """Fetch MCP tools and convert them for ``openai-http`` / ``anthropic-http`` ``tools=``."""
        return mcp_tools_for_openai(await self.list_tools(server=server))

    async def anthropic_tools(self, *, server: str | None = None) -> list[dict[str, object]]:
        """Fetch MCP tools and convert them into Anthropic Messages tool schemas."""
        return mcp_tools_for_anthropic(await self.list_tools(server=server))

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, object] | None = None,
        *,
        server: str | None = None,
        session: AgentSession | None = None,
        tool_call_id: str | None = None,
        invocation_id: str | None = None,
    ) -> McpToolResult:
        """Execute ``tools/call`` via the Attempt's recording proxy."""
        resolved_server = (server or "").strip() or self._tool_servers.get(name, "")
        if not resolved_server:
            await self.list_tools()
            resolved_server = self._tool_servers.get(name, "")
        if not resolved_server:
            raise KeyError(name)
        self._call_seq += 1
        call_id = (tool_call_id or "").strip() or f"call_mcp_{self._call_seq}"
        payload: dict[str, object] = {
            "op": "mcp_call_tool",
            "server": resolved_server,
            "name": name,
            "arguments": dict(arguments or {}),
            "tool_call_id": call_id,
        }
        if session is not None:
            sid = getattr(session, "_session_id", None)
            if isinstance(sid, str) and sid:
                payload["session_id"] = sid
            if invocation_id is None:
                last_inv = getattr(session, "_last_invocation_id", None)
                if isinstance(last_inv, str) and last_inv:
                    invocation_id = last_inv
        if invocation_id:
            payload["invocation_id"] = invocation_id
        resp = await _parent_call(payload)
        if not resp.get("ok") and "raw_output" not in resp:
            err_text = str(resp.get("error") or "mcp_call_failed")
            return McpToolResult(
                server=resolved_server,
                tool_name=name,
                tool_call_id=call_id,
                content=json.dumps({"ok": False, "error": err_text}, ensure_ascii=False),
                is_error=True,
                structured_content=None,
                raw_output={"ok": False, "error": err_text},
            )
        content = str(resp.get("content") or "")
        return McpToolResult(
            server=str(resp.get("server") or resolved_server),
            tool_name=str(resp.get("tool_name") or name),
            tool_call_id=call_id,
            content=content,
            is_error=bool(resp.get("is_error")),
            structured_content=resp.get("structured_content"),
            raw_output=resp.get("raw_output"),
        )


__all__ = [
    "McpClient",
    "McpToolResult",
    "format_anthropic_tool_result",
    "format_openai_tool_message",
    "mcp_tools_for_anthropic",
    "mcp_tools_for_openai",
]
