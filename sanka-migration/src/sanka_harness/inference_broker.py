"""Use the SDK's LLM-inference RPC bridge as a single-route host broker."""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from copilot.copilot_request_handler import CopilotRequestContext, CopilotRequestHandler

BASE_URL = "https://nb21.invalid/anthropic"
MESSAGES = BASE_URL + "/v1/messages"
REQUEST_BYTES = 2 * 1024 * 1024
RESPONSE_BYTES = 8 * 1024 * 1024
REQUESTS = 40
MAX_TOKENS = 48_000
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_BETAS = {"thinking-binding-controls-2026-08-01", "mid-conversation-output-config-2026-07-01"}
MESSAGE_FIELDS = {
    "model", "max_tokens", "messages", "system", "tools", "tool_choice", "stream",
    "temperature", "top_p", "top_k", "stop_sequences", "thinking", "output_config",
}


def foundry_messages(project_endpoint: str) -> str:
    endpoint = urlsplit(project_endpoint)
    if not (endpoint.scheme == "https" and re.fullmatch(
            r"[a-z0-9][a-z0-9-]*\.services\.ai\.azure\.com", endpoint.hostname or "")
            and endpoint.username is None and endpoint.password is None and endpoint.port in (None, 443)
            and not endpoint.query and not endpoint.fragment):
        raise ValueError("Expected an approved HTTPS Azure AI Foundry project endpoint")
    return f"https://{endpoint.hostname}/anthropic/v1/messages"


def _text_content(content: object) -> bool:
    if isinstance(content, str):
        return True
    if not isinstance(content, list):
        return False
    for block in content:
        if not isinstance(block, dict):
            return False
        kind = block.get("type")
        if kind == "tool_result":
            result = block.get("content", "")
            if not (isinstance(result, str) or isinstance(result, list) and all(
                    isinstance(item, dict) and item.get("type") == "text" for item in result)):
                return False
        elif kind not in ("text", "thinking", "redacted_thinking", "tool_use"):
            return False
    return True


def _valid_payload(body: object, model: str) -> bool:
    if not isinstance(body, dict) or set(body) - MESSAGE_FIELDS or body.get("model") != model:
        return False
    tokens = body.get("max_tokens")
    messages = body.get("messages")
    tools = body.get("tools", [])
    return (
        type(tokens) is int and 0 < tokens <= MAX_TOKENS and body.get("stream") is True
        and _text_content(body.get("system", ""))
        and isinstance(messages, list) and bool(messages)
        and all(isinstance(msg, dict) and msg.get("role") in ("user", "assistant")
                and _text_content(msg.get("content")) for msg in messages)
        and isinstance(tools, list) and all(isinstance(tool, dict)
            and tool.get("type", "custom") == "custom"
            and isinstance(tool.get("input_schema"), dict) for tool in tools)
    )


class _SSE(httpx.AsyncByteStream):
    def __init__(self, response: httpx.Response, broker: InferenceBroker, deadline: float,
                 cancelled: asyncio.Event):
        self.response = response
        self.broker = broker
        self.deadline = deadline
        self.cancelled = cancelled
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        usage: dict[str, int] = {}
        lines = bytearray()
        complete = False
        try:
            async with asyncio.timeout(self.deadline - time.monotonic()):
                async for chunk in self.response.aiter_raw():
                    if self.cancelled.is_set():
                        raise asyncio.CancelledError
                    total += len(chunk)
                    if total > RESPONSE_BYTES:
                        raise ValueError("Inference response size limit exceeded")
                    lines.extend(chunk)
                    while (pos := lines.find(b"\n")) >= 0:
                        line = bytes(lines[:pos]).strip()
                        del lines[:pos + 1]
                        if line.startswith(b"data:"):
                            event = json.loads(line[5:])
                            event_kind = event.get("type")
                            complete |= event_kind == "message_stop"
                            if event_kind in ("message_start", "message_delta"):
                                values = (event.get("message", {}) if event_kind == "message_start" else event).get("usage", {})
                                for name in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                             "cache_creation_input_tokens"):
                                    value = values.get(name)
                                    if type(value) is int and value >= 0:
                                        usage[name] = value
                    yield chunk
        finally:
            try:
                if complete:
                    self.broker.completed_streams += 1
                self.broker.emit("copilot.provider_usage", stream_complete=complete, **usage)
            finally:
                await self.aclose()

    async def aclose(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                await self.response.aclose()
            finally:
                self.broker.active -= 1


class InferenceBroker(CopilotRequestHandler):
    """No listener or Azure credentials in Docker. Never forward runtime URLs or headers."""

    def __init__(self, client: httpx.AsyncClient, *, project_endpoint: str, model: str,
                 get_token: Callable[[], Awaitable[str]], deadline: float, emit: Callable,
                 max_requests: int = REQUESTS):
        self.client = client
        self.upstream = foundry_messages(project_endpoint)
        self.model = model
        self.get_token = get_token
        self.deadline = deadline
        self.emit = emit
        self.max_requests = max_requests
        self.requests = 0
        self.completed_streams = 0
        self.active = 0

    def _deny(self, status: int, reason: str) -> httpx.Response:
        self.emit("copilot.broker_rejected", status_code=status, reason=reason)
        return httpx.Response(status, json={"type": "error", "error": {
            "type": "invalid_request_error", "message": reason}})

    async def open_websocket(self, context: CopilotRequestContext):
        self.emit("copilot.broker_rejected", status_code=403, reason="transport")
        raise PermissionError("WebSocket inference is not enabled")

    async def send_request(self, request: httpx.Request, ctx: CopilotRequestContext) -> httpx.Response:
        if request.method != "POST" or str(request.url) != MESSAGES or ctx.transport != "http":
            return self._deny(403, "route")
        if ctx.cancel_event.is_set() or time.monotonic() >= self.deadline:
            return self._deny(408, "deadline")
        if self.requests >= self.max_requests or self.active:
            return self._deny(429, "budget")
        if len(request.content) > REQUEST_BYTES:
            return self._deny(413, "body_size")
        flags = {v.strip() for v in request.headers.get("anthropic-beta", "").split(",") if v.strip()}
        if (not flags <= ANTHROPIC_BETAS
                or request.headers.get("anthropic-version", ANTHROPIC_VERSION) != ANTHROPIC_VERSION):
            return self._deny(400, "anthropic_protocol")
        try:
            body = json.loads(request.content)
        except (ValueError, RecursionError):
            return self._deny(400, "body_json")
        if not _valid_payload(body, self.model):
            return self._deny(400, "messages_shape")

        self.requests += 1
        self.active += 1
        stream_transferred = False
        try:
            self.emit("copilot.provider_request", request_number=self.requests)
            async with asyncio.timeout(self.deadline - time.monotonic()):
                token = await self.get_token()
                if ctx.cancel_event.is_set():
                    return self._deny(408, "cancelled")
                headers = {"Authorization": f"Bearer {token}", "anthropic-version": ANTHROPIC_VERSION,
                           "Accept": "text/event-stream", "Accept-Encoding": "identity"}
                if flags:
                    headers["anthropic-beta"] = ",".join(sorted(flags))
                upstream = self.client.build_request("POST", self.upstream, headers=headers, json=body)
                response = await self.client.send(upstream, stream=True, follow_redirects=False)
            self.emit("copilot.provider_response", status_code=response.status_code)
            if (response.status_code != 200 or response.headers.get("content-type", "").split(";")[0] != "text/event-stream"
                    or response.headers.get("content-encoding", "identity") != "identity"):
                await response.aclose()
                return self._deny(502, "upstream_response")
            stream_transferred = True
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  stream=_SSE(response, self, self.deadline, ctx.cancel_event))
        finally:
            if not stream_transferred:
                self.active -= 1
