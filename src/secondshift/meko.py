"""Minimal Meko MCP client (streamable HTTP, JSON-RPC).

Meko exposes one MCP endpoint per deployment; agents select a datapack by
passing `datapack_id` in each tool call. This client speaks just enough of
the protocol for SecondShift: initialize, then tools/call for
datapack_list, memory_add, and memory_search.

No third-party dependencies: urllib only. The transport is injectable so
tests can run against a fake server.

Failure policy (clean-code: surface specific errors, never swallow):
every transport, protocol, or shape problem raises MekoError with the
method and cause. In particular a malformed memory_search reply raises
instead of returning an empty list — an empty list would read as "no
shared memory" and silently fake a cold start. The API key is sent as a
header and never logged.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

Transport = Callable[[str, dict[str, str], bytes], bytes]

# A hung MCP endpoint must not hang an incident run; 30s is generous for
# a memory read/write and short enough to fail visibly in a demo.
DEFAULT_TIMEOUT_S = 30.0
PROTOCOL_VERSION = "2025-03-26"
CLIENT_VERSION = "0.1.0"
# A memory reply is kilobytes; 8 MiB is generous headroom and stops a
# hostile/broken endpoint from OOM-ing the run with an unbounded body.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: urllib would re-send the Authorization header
    to whatever host the redirect names."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(
            newurl, code, f"redirect to {newurl} refused", headers, fp
        )


def _urllib_transport(url: str, headers: dict[str, str], body: bytes) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    with opener.open(request, timeout=DEFAULT_TIMEOUT_S) as response:
        # Read one byte past the cap so an oversized body is detected,
        # not silently truncated into a parse error.
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise MekoError(
            f"Meko response from {url} exceeded {MAX_RESPONSE_BYTES} bytes; "
            "refusing to buffer it"
        )
    return raw


class MekoError(RuntimeError):
    """Meko transport/protocol failure, with method and cause attached."""


class MekoClient:
    """One MCP endpoint; agent identity and datapack ride per call."""

    def __init__(
        self,
        endpoint: str,
        api_key: str = "",
        datapack_id: str = "",
        transport: Transport | None = None,
    ) -> None:
        parsed = urlparse(endpoint)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(
                f"MEKO_ENDPOINT must be an http(s) MCP URL, got {endpoint!r}"
            )
        # The API key rides in an Authorization header; over plain HTTP
        # to a non-loopback host it would travel in cleartext. Local
        # Meko (loopback, usually no key) stays allowed.
        if api_key and parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS:
            raise ValueError(
                "MEKO_ENDPOINT must be https when MEKO_API_KEY is set "
                f"(got {endpoint!r}); refusing to send the key in cleartext"
            )
        self.endpoint = endpoint
        self.api_key = api_key
        self.datapack_id = datapack_id
        self._transport = transport or _urllib_transport
        self._next_id = 0
        self._initialized = False

    # -- protocol ---------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _send(self, method: str, payload: dict[str, Any]) -> bytes:
        try:
            return self._transport(
                self.endpoint, self._headers(), json.dumps(payload).encode()
            )
        except (urllib.error.URLError, OSError) as exc:
            # Log endpoint and method only — never headers (auth) or body.
            logger.error("Meko %s to %s failed: %s", method, self.endpoint, exc)
            raise MekoError(
                f"Meko {method} request to {self.endpoint} failed: {exc}. "
                "Is Meko running and MEKO_ENDPOINT correct? (see .env.example)"
            ) from exc

    def _rpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            payload["params"] = params
        raw = self._send(method, payload)
        if not raw.strip():
            return None
        try:
            reply = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MekoError(
                f"Meko {method} returned non-JSON ({len(raw)} bytes); "
                f"is {self.endpoint} really an MCP endpoint?"
            ) from exc
        if not isinstance(reply, dict):
            raise MekoError(
                f"Meko {method} returned {type(reply).__name__}, expected a "
                "JSON-RPC object"
            )
        if "error" in reply:
            raise MekoError(f"{method} failed: {reply['error']}")
        return reply.get("result")

    def _notify(self, method: str) -> None:
        self._send(method, {"jsonrpc": "2.0", "method": method})

    def initialize(self) -> Any:
        result = self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "secondshift", "version": CLIENT_VERSION},
            },
        )
        self._notify("notifications/initialized")
        self._initialized = True
        logger.debug("Meko session initialized at %s", self.endpoint)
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
        if isinstance(result, dict) and isinstance(result.get("results"), list):
            return result["results"]
        raise MekoError(
            f"memory_search returned an unexpected shape: {result!r:.200}; "
            "refusing to treat it as 'no memories'"
        )


def _unwrap_tool_result(name: str, result: Any) -> Any:
    """Meko replies carry the JSON payload as text content."""
    if not isinstance(result, dict):
        return result
    for block in result.get("content", []):
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text", "")
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return text
            if isinstance(parsed, dict) and "error" in parsed:
                raise MekoError(f"{name}: {parsed['error']} {parsed.get('detail', '')}".strip())
            return parsed
    return result
