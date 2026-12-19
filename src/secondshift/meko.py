"""Minimal Meko MCP client (streamable HTTP, JSON-RPC).

Meko exposes one MCP endpoint per deployment; agents select a datapack by
passing `datapack_id` in each tool call. This client speaks just enough of
the protocol for SecondShift: initialize, then tools/call for
datapack_list, memory_add, and memory_search.

No third-party dependencies: urllib only. The transport is injectable so
tests can run against a fake server.
"""

from __future__ import annotations

import json
import urllib.request
from typing import Any, Callable

Transport = Callable[[str, dict[str, str], bytes], bytes]


def _urllib_transport(url: str, headers: dict[str, str], body: bytes) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


class MekoError(RuntimeError):
    pass


class MekoClient:
    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        datapack_id: str = "",
        transport: Transport | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.api_key = api_key
        self.datapack_id = datapack_id
        self._transport = transport or _urllib_transport
        self._next_id = 0
        self._initialized = False

    # -- protocol ---------------------------------------------------------
    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            payload["params"] = params
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        raw = self._transport(self.endpoint, headers, json.dumps(payload).encode())
        if not raw.strip():
            return None
        reply = json.loads(raw)
        if "error" in reply:
            raise MekoError(f"{method} failed: {reply['error']}")
        return reply.get("result")

    def _notify(self, method: str) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self._transport(self.endpoint, headers, json.dumps(payload).encode())

    def initialize(self) -> Any:
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "secondshift", "version": "0.1.0"},
            },
        )
        self._notify("notifications/initialized")
        self._initialized = True
        return result

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if not self._initialized:
            self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        return _unwrap_tool_result(name, result)

    # -- SecondShift operations -------------------------------------------
    def create_conversation(self, *, agent_id: str, session_id: str, title: str = "") -> str:
        """Create (or reconnect to) the conversation every other call needs.

        Live Meko (1.20261215.0) rejects datapack_list / memory_add /
        memory_search without a conversation_id that conversation_create
        issued -- a made-up id is not enough. session_id is stable per
        agent, so separate processes for the same agent reconnect to the
        same conversation instead of littering new ones.
        """
        result = self.call_tool(
            "conversation_create",
            {
                "agent_id": agent_id,
                "session_id": session_id,
                "title": title or session_id,
                "datapack_id": self.datapack_id,
            },
        )
        if isinstance(result, dict):
            cid = result.get("id") or result.get("conversation_id")
            if cid:
                return str(cid)
        raise MekoError(f"conversation_create returned no id: {result!r}")

    def list_datapacks(self, conversation_id: str) -> Any:
        return self.call_tool("datapack_list", {"conversation_id": conversation_id})

    def add_memory(
        self, text: str, *, agent_id: str, conversation_id: str, metadata: dict[str, Any]
    ) -> Any:
        return self.call_tool(
            "memory_add",
            {
                "text": text,
                "agent_id": agent_id,
                "conversation_id": conversation_id,
                "datapack_id": self.datapack_id,
                "metadata": json.dumps(metadata),
            },
        )

    def search_memories(
        self, query: str, *, agent_id: str, conversation_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        result = self.call_tool(
            "memory_search",
            {
                "query": query,
                "agent_id": agent_id,
                "conversation_id": conversation_id,
                "datapack_id": self.datapack_id,
                "limit": limit,
            },
        )
        if isinstance(result, dict):
            return result.get("results", [])
        return []


def _unwrap_tool_result(name: str, result: Any) -> Any:
    """Meko replies carry the JSON payload as text content."""
    if not isinstance(result, dict):
        return result
    for block in result.get("content", []):
        if block.get("type") == "text":
            text = block.get("text", "")
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return text
            if isinstance(parsed, dict) and "error" in parsed:
                raise MekoError(f"{name}: {parsed['error']} {parsed.get('detail', '')}".strip())
            return parsed
    return result

