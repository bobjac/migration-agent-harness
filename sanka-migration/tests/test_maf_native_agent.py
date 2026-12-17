import asyncio
import json
import os
from dataclasses import replace
from functools import partial

import pytest
from agent_framework import BaseChatClient, ChatMiddlewareLayer, ChatResponse, Content, FunctionInvocationLayer, Message
from sanka_harness.contracts import RunPolicy, digest_files
from sanka_harness.maf_experiment import generation_diagnostics
from sanka_harness.maf_native_agent import migrate_maf, verify_sdk
from sanka_harness.observability import Observability
from sanka_harness.runner import prepare_run, run_generation
from sanka_harness.sandbox import DockerWorkspace, _run, image_id
from test_foundation import IDENTITY, PILOT, SOURCE, TASK, prepare


class ScriptedClient(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    def __init__(self, blocks, middleware):
        super().__init__(middleware=[middleware])
        self.blocks = iter(blocks)
        self.calls = []

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):
        assert not stream
        self.calls.append((messages, options))
        return ChatResponse(messages=Message("assistant", [next(self.blocks)]),
                            model="scripted", usage_details={"input_token_count": 5, "output_token_count": 2})


def test_pinned_maf_packages():
    verify_sdk()


def test_empty_timeout_diagnostics_distinguish_export_from_evaluation(tmp_path):
    (tmp_path / "generation.json").write_text(json.dumps({
        "execution_status": "TIMEOUT", "termination_reason": "Deadline reached",
        "artifact_status": "EMPTY", "target_files": [],
    }))
    events = [
        {"event": "maf_native.export", "status": "OK"},
        {"event": "maf_native.inference", "seconds": 230.613},
        {"event": "maf_native.tool", "sequence": 3, "status": "ERROR", "exit_code": 2, "command": "private"},
    ]
    (tmp_path / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    result = generation_diagnostics(tmp_path)
    assert result["sandbox"] == {"export": "OK"}
    assert result["evaluation_attempts"] == result["verification_runs"] == 0
    assert result["longest_model_call_seconds"] == 230.613
    assert result["tool_failures"] == [{"sequence": 3, "status": "ERROR", "exit_code": 2}]


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
def test_maf_tools_repair_legacy_import_and_freeze_candidate(tmp_path):
    async def exercise():
        target = (
            "from fastapi import FastAPI\napp = FastAPI()\n"
            "@app.get('/api/widgets/')\ndef widgets(): return []  # private source\n"
        )
        blocks = [
            Content.from_function_call("a", "terminal", arguments={
                "command": "set -e; ls; test ! -e /var/run/docker.sock; python -c 'print(\"x\" * 40000)'"}),
            Content.from_function_call("denied", "write_target", arguments={
                "path": "../target_escape.py", "content": "not written"}),
            Content.from_function_call("b", "write_target", arguments={
                "path": "target_app.py", "content": "import rest_framework\n" + target}),
            Content.from_text("done"),
            Content.from_function_call("c", "write_target", arguments={"path": "target_app.py", "content": target}),
            Content.from_text("repaired"),
        ]
        clients = []

        def factory(middleware):
            clients.append(ScriptedClient(blocks, middleware))
            return clients[-1]

        obs = Observability()
        try:
            source = {**SOURCE, "manage.py": b"import sys\nassert sys.argv[1] in ('test', 'migrate')\n"}
            task = replace(TASK, source_digest=digest_files(source))
            pilot = replace(PILOT, tasks=(task,))
            run = prepare_run(tmp_path, pilot=pilot, task=task, source=source, policy=RunPolicy(),
                              architecture="maf-native-agent",
                              revision="b" * 40, evaluator_identity=IDENTITY)
            result = await obs.generate(run, partial(migrate_maf, image=image_id(), client_factory=factory,
                                                     obs=obs))
            assert result.record["execution_status"] == "COMPLETED", result.record["termination_reason"]
            assert result.record["artifact_status"] == "PRESENT"
            rows = [json.loads(line) for line in (run.root / "events.jsonl").read_text().splitlines()]
            assert [r["status"] for r in rows if r["event"] == "maf_native.tool"] == ["OK", "DENIED", "OK", "OK"]
            terminal = next(r for r in rows if r.get("operation") == "terminal")
            assert terminal["exit_code"] == 0 and terminal["truncated"] is True
            assert sum(r["event"] == "maf_native.inference" for r in rows) == 6
            assert [r["check_code"] for r in rows if r["event"] == "maf_native.verification"] == ["legacy_modules", "passed"]
            [timing] = [r for r in rows if r["event"] == "maf_native.timing"]
            phases = ("inference", "tool", "verification", "workflow", "sandbox_setup", "export", "cleanup", "unattributed")
            assert sum(timing[phase] for phase in phases) == pytest.approx(result.record["agent_seconds"], abs=0.1)
            assert timing["tool"] > 0 and timing["verification"] > 0
            assert timing["workflow"] == 0
            assert any(span["attributes"].get("gen_ai.agent.id") == "sanka-maf-native" for span in obs.rows())
            observed = result.record["usage"]
            assert observed["reported_totals"]["input_tokens"] == 30
            assert not observed["coverage_confirmed"] and result.record["estimated_model_usd"] is None
            assert all(options["reasoning"] == {"effort": "medium"} for _, options in clients[0].calls)
            assert "private source" not in repr(rows) + repr(obs.rows())
            tool_result = [str(c.result) for messages, _ in clients[0].calls for m in messages
                           for c in m.contents if c.type == "function_result" and c.call_id == "a"]
            assert tool_result and '"truncated": true' in tool_result[0] and len(tool_result[0]) < 17_000
            assert "README.md" in tool_result[0] and '"exit_code": 0' in tool_result[0]
        finally:
            obs.close()
    asyncio.run(exercise())


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
@pytest.mark.parametrize("interrupt", ["cancel", "timeout"])
def test_maf_interruption_stops_writers_and_freezes_partial_output(tmp_path, monkeypatch, interrupt):
    async def exercise():
        workspaces = []
        turn_started = asyncio.Event()

        def workspace_factory(*args):
            workspace = DockerWorkspace(*args)
            workspaces.append(workspace)
            return workspace

        async def execute(*_):
            workspaces[0].exec("python", "-IB", "-c",
                               "from pathlib import Path; Path('target_app.py').write_text('app=None')")
            turn_started.set()
            if interrupt == "timeout":
                raise TimeoutError
            await asyncio.Future()

        monkeypatch.setattr("sanka_harness.maf_native_agent.DockerWorkspace", workspace_factory)
        run = prepare(tmp_path)
        task = asyncio.create_task(run_generation(run, partial(migrate_maf, image=image_id(),
            client_factory=lambda middleware: ScriptedClient([], middleware), execution=execute)))
        if interrupt == "cancel":
            await asyncio.wait_for(turn_started.wait(), timeout=60)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task

        record = json.loads((run.root / "generation.json").read_text())
        assert record["execution_status"] == {"cancel": "CANCELLED", "timeout": "TIMEOUT"}[interrupt]
        assert record["artifact_status"] == "PRESENT" and record["acceptance"] == "NOT_EVALUATED"
        [workspace] = workspaces
        volumes = _run(workspace.docker, "volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        assert workspace.volume not in volumes

    asyncio.run(exercise())
