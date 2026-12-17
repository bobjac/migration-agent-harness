import asyncio
import json
import time

import httpx
import pytest
from copilot.copilot_request_handler import CopilotRequestContext
from sanka_harness.inference_broker import MESSAGES, InferenceBroker, foundry_messages

MODEL = "claude-opus-5-5"
ENDPOINT = "https://mock.services.ai.azure.com/api/projects/test"
BODY = {"model": MODEL, "max_tokens": 64, "stream": True,
        "messages": [{"role": "user", "content": "private-fixture"}]}


async def mock_token():
    return "host-only-test-token"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, content: bytes):
        self.content = content

    async def __aiter__(self):
        for offset in range(0, len(self.content), 251):
            yield self.content[offset:offset + 251]


@pytest.mark.parametrize("endpoint", ["http://mock.services.ai.azure.com",
    "https://mock.services.ai.azure.com.evil.invalid", "https://user@mock.services.ai.azure.com",
    "https://mock.services.ai.azure.com:8080", "https://mock.services.ai.azure.com/?redirect=elsewhere"])
def test_foundry_endpoint_rejects_noncanonical_hosts(endpoint):
    with pytest.raises(ValueError):
        foundry_messages(endpoint)


def test_broker_shared_budget_headers_and_sse():
    async def run():
        upstream = []
        events = []

        def respond(request):
            upstream.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                stream=Chunks(b'data: {"type":"message_start","message":{"usage":{"input_tokens":8}}}\n\n'
                        b'data: {"type":"message_delta","usage":{"output_tokens":4}}\n\n'
                        b'data: {"type":"message_stop"}\n\n'))

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            broker = InferenceBroker(http, project_endpoint=ENDPOINT, model=MODEL,
                get_token=mock_token, deadline=time.monotonic() + 10, max_requests=1,
                emit=lambda name, **fields: events.append((name, fields)))
            ctx = CopilotRequestContext("test", "http", MESSAGES, {}, asyncio.Event())
            request = httpx.Request("POST", MESSAGES, json=BODY,
                                    headers={"Authorization": "untrusted", "X-Metadata": "private-fixture",
                                             "anthropic-beta": "thinking-binding-controls-2026-08-01"})
            assert (await broker.send_request(httpx.Request("POST", MESSAGES + "?alternate=1", json=BODY), ctx)).status_code == 403
            assert (await broker.send_request(httpx.Request("POST", MESSAGES, json={**BODY, "model": "other"}), ctx)).status_code == 400
            assert (await broker.send_request(httpx.Request("POST", MESSAGES, json=BODY,
                    headers={"anthropic-beta": "unapproved"}), ctx)).status_code == 400
            assert (await broker.send_request(httpx.Request("POST", MESSAGES, content=b"x" * (2**21 + 1)), ctx)).status_code == 413
            response = await broker.send_request(request, ctx)
            assert response.status_code == 200 and broker.active == 1
            assert (await broker.send_request(request, ctx)).status_code == 429
            assert b"message_stop" in await response.aread()
            assert broker.active == 0
            assert (await broker.send_request(request, ctx)).status_code == 429
            broker.deadline = 0
            assert (await broker.send_request(request, ctx)).status_code == 408

        assert len(upstream) == 1
        assert str(upstream[0].url) == "https://mock.services.ai.azure.com/anthropic/v1/messages"
        assert upstream[0].headers["authorization"] == "Bearer host-only-test-token"
        assert upstream[0].headers["anthropic-beta"] == "thinking-binding-controls-2026-08-01"
        assert "x-metadata" not in upstream[0].headers
        assert json.loads(upstream[0].content) == BODY
        assert ("copilot.provider_usage", {"stream_complete": True, "input_tokens": 8, "output_tokens": 4}) in events
        assert "private-fixture" not in str(events) and "host-only-test-token" not in str(events)

    asyncio.run(run())


def test_broker_does_not_follow_upstream_redirects():
    async def run():
        urls = []

        def redirect(request):
            urls.append(str(request.url))
            return httpx.Response(307, headers={"Location": "https://unrelated.invalid/credential-trap"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(redirect), follow_redirects=True) as http:
            broker = InferenceBroker(http, project_endpoint=ENDPOINT, model=MODEL, get_token=mock_token,
                                     deadline=time.monotonic() + 10, emit=lambda *_a, **_kw: None)
            ctx = CopilotRequestContext("test", "http", MESSAGES, {}, asyncio.Event())
            reply = await broker.send_request(httpx.Request("POST", MESSAGES, json=BODY), ctx)
            assert reply.status_code == 502 and broker.active == 0
        assert urls == [foundry_messages(ENDPOINT)]

    asyncio.run(run())
