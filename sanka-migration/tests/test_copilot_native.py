import asyncio
import json
import os
import time
from functools import partial

import httpx
import pytest
from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject
from copilot.session_events import PermissionRequestRead, PermissionRequestWrite
from sanka_harness import copilot_native
from sanka_harness.contracts import RunPolicy
from sanka_harness.copilot_native import (
    NativeEvents,
    migrate_native,
    permission_handler,
    run_session,
)
from sanka_harness.inference_broker import InferenceBroker
from sanka_harness.runner import run_generation
from sanka_harness.sandbox import DockerWorkspace, _run, image_id
from test_foundation import prepare
from test_inference_broker import ENDPOINT, MODEL, Chunks, mock_token


def test_permissions_are_scoped_and_do_not_record_paths():
    rows = []
    decide = permission_handler(lambda event, **fields: rows.append((event, fields)))
    invocation = {"session_id": "test"}
    assert isinstance(decide(PermissionRequestRead(intention="view", path="/workspace/fixture"), invocation),
                      PermissionDecisionApproveOnce)
    assert isinstance(decide(PermissionRequestRead(intention="view", path="../private"), invocation),
                      PermissionDecisionReject)
    assert isinstance(decide(PermissionRequestWrite(can_offer_session_approval=False, diff="private",
        file_name="/workspace/source.py", intention="write"), invocation), PermissionDecisionReject)
    assert isinstance(decide(PermissionRequestWrite(can_offer_session_approval=False, diff="private",
        file_name="/workspace/target_app.py", intention="write", request_sandbox_bypass=True),
        invocation), PermissionDecisionReject)
    assert "private" not in repr(rows) and "workspace" not in repr(rows)
    assert [fields["status"] for _, fields in rows] == ["OK", "DENIED", "DENIED", "DENIED"]


def sse(model, block, index):
    reason = "tool_use" if block["type"] == "tool_use" else "end_turn"
    delta = ({"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
             if reason == "tool_use" else {"type": "text_delta", "text": block["text"]})
    start = {**block, "input": {}} if reason == "tool_use" else {**block, "text": ""}
    events = [
        {"type": "message_start", "message": {"type": "message", "id": f"msg_{index}",
         "role": "assistant", "model": model, "content": [], "stop_reason": None, "stop_sequence": None,
         "usage": {"input_tokens": 10, "output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": start},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": reason, "stop_sequence": None},
         "usage": {"output_tokens": 4}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
def test_real_runtime_mock_trajectory():
    async def run():
        rows, calls = [], []
        commands = [
            ("grep", {"pattern": "fixture", "paths": "/workspace"}),
            ("view", {"path": "/workspace/fixture.txt"}),
            ("create", {"path": "/workspace/target_app.py", "file_text": "app = None\n"}),
            ("edit", {"path": "/workspace/target_app.py", "old_str": "app = None", "new_str": "app = 1"}),
            ("bash", {"command": "python -m ast target_app.py && printf checked >/tmp/nb21-shell-ok",
                      "description": "Check syntax"}),
            ("view", {"path": "/tmp/outside-fixture.txt"}),
        ]

        def respond(request):
            body = json.loads(request.content)
            assert body["output_config"]["effort"] == "medium"
            calls.append(body)
            index = len(calls) - 1
            if index < len(commands):
                tool, arguments = commands[index]
                names = {item["name"] for item in body.get("tools", [])}
                assert tool in names, sorted(names)
                block = {"type": "tool_use", "id": f"toolu_{index}", "name": tool, "input": arguments}
            else:
                block = {"type": "text", "text": "Mock complete"}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=Chunks(sse(MODEL, block, index).encode()))

        def emit(event, **fields):
            rows.append((event, fields))

        source = {"fixture.txt": b"private-fixture\n"}
        events = NativeEvents(emit, lambda _: None, MODEL)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as http:
            broker = InferenceBroker(http, project_endpoint=ENDPOINT, model=MODEL, get_token=mock_token,
                                     deadline=time.monotonic() + 40, emit=emit)
            with DockerWorkspace(image_id(), source) as workspace:
                workspace.exec("python", "-c", "from pathlib import Path; Path('/tmp/outside-fixture.txt').write_text('must-not-read')")
                await run_session(workspace, broker, events, "Run the fixture qualification.", timeout=30)
                assert workspace.exec("cat", "/tmp/nb21-shell-ok") == b"checked"
                exported = workspace.stop_and_export(RunPolicy())

        assert exported["target_app.py"] == b"app = 1\n"
        assert events.counts == {"search": 1, "read": 2, "edit": 2, "terminal": 1}
        assert len(calls) == 7
        assert "private-fixture" in repr(calls)
        assert "private-fixture" not in repr(rows) and "Check syntax" not in repr(rows)
        assert "must-not-read" not in repr(calls)
        assert [f["status"] for e, f in rows if e == "copilot.tool_finished"] == ["OK"] * 5 + ["ERROR"]
        assert ("copilot.permission", {"operation": "read", "status": "DENIED"}) in rows

    asyncio.run(run())


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
@pytest.mark.parametrize("interrupt", ["cancel", "timeout", "tamper"])
def test_native_adapter_recovers_or_rejects_and_cleans_up(tmp_path, monkeypatch, interrupt):
    async def exercise():
        staged = asyncio.Event()
        names = []

        async def mock_session(workspace, *_args, **_kwargs):
            names.append((workspace.docker, workspace.volume))
            workspace.exec("python", "-c",
                           "from pathlib import Path; Path('/workspace/target_app.py').write_text('app = 1')")
            staged.set()
            if interrupt == "tamper":
                workspace.exec("python", "-c", "from pathlib import Path; Path('/workspace/README.md').unlink()")
                return
            if interrupt == "timeout":
                raise TimeoutError
            await asyncio.Future()

        monkeypatch.setattr(copilot_native, "run_session", mock_session)
        run = prepare(tmp_path)
        task = asyncio.create_task(run_generation(run, partial(
            migrate_native, image=image_id(), project_endpoint=ENDPOINT, get_token=mock_token,
            transport=httpx.MockTransport(lambda _: pytest.fail("No inference expected")))))
        if interrupt == "cancel":
            await asyncio.wait_for(staged.wait(), timeout=20)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        record = json.loads((run.root / "generation.json").read_text())
        assert record["execution_status"] == {"cancel": "CANCELLED", "timeout": "TIMEOUT", "tamper": "ERROR"}[interrupt]
        assert record["artifact_status"] == ("INTEGRITY_ERROR" if interrupt == "tamper" else "PRESENT")
        assert record["acceptance"] == "NOT_EVALUATED" and record["tool_attempts"] == 0
        [(docker, volume)] = names
        current = _run(docker, "volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        assert volume not in current

    asyncio.run(exercise())
