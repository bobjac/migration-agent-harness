"""Notebook 21 adapter: native Copilot tools, isolated execution, shared acceptance."""
from __future__ import annotations

import asyncio
import os
import posixpath
import ssl
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from importlib.metadata import version
from pathlib import Path, PurePosixPath

import httpx
import truststore
from copilot import CopilotClient, RuntimeConnection
from copilot.rpc import (
    PermissionDecisionApproveOnce,
    PermissionDecisionReject,
    SandboxConfig,
)
from copilot.session import PermissionInvocation, PermissionRequest
from copilot.session_events import (
    PermissionRequestRead,
    PermissionRequestShell,
    PermissionRequestWrite,
    SessionEvent,
    SessionEventType,
    ToolExecutionCompleteData,
    ToolExecutionStartData,
)

from .contracts import TARGET_NAME, digest_files
from .inference_broker import BASE_URL, InferenceBroker
from .observability import Observability
from .runner import AdapterOutcome, RunContext
from .sandbox import WORKSPACE, DockerWorkspace
from .telemetry import copilot_observation
from .workspace import create_workspace

SDK_VERSION = "2.0.5"
RUNTIME_VERSION = "1.0.118"
PROTOCOL_VERSION = 4
TOOLS = {"view": "read", "grep": "search", "glob": "search",
         "create": "edit", "edit": "edit", "bash": "terminal"}
DEVELOPMENT_TEST = "python manage.py test --noinput"
PROMPT = f"""Migrate this development fixture from DRF to native FastAPI. Explore the
source and original regression tests with native tools. Preserve all original
files, Django models, ORM, schema and migration files. Add only root target_*.py
files. Export the FastAPI ASGI app as target_app:app. Do not mount or route target
requests through DRF or Django request handlers. Preserve validation, errors,
status codes and database effects. Derive and run focused behavioral checks in
/tmp, not in the output tree; use /tmp for SQLite databases and scratch scripts.
Run the original regression tests with `{DEVELOPMENT_TEST}`. Diagnose and repair
failures in the development sandbox. Do not access any reference or final grader.
"""


def run_source_regressions(workspace: DockerWorkspace) -> None:
    """Run only the staged source's original tests inside Docker."""
    workspace.exec(*DEVELOPMENT_TEST.split())


def _client(workspace: DockerWorkspace, broker: InferenceBroker | None = None) -> CopilotClient:
    if version("microsoft-copilot-sdk") != SDK_VERSION:
        raise RuntimeError("Unexpected Copilot SDK version")
    # These are host prerequisites for docker.exe, not environment passed into Docker.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "USERPROFILE", "HOME", "DOCKER_CONFIG",
                                      "DOCKER_CONTEXT", "XDG_RUNTIME_DIR") if k in os.environ}
    return CopilotClient(
        mode="coding-agent",
        runtime=RuntimeConnection.for_spawned_stdio(
            path=workspace.docker, args=("exec", "-i", workspace.worker, "copilot-runtime"), env=env),
        github={"use_logged_in_user": False},
        observability={"log_level": "error"},
        models={"request_handler": broker} if broker else None,
    )


async def verify_runtime(client: CopilotClient, workspace: DockerWorkspace) -> None:
    state = await client.get_status()
    if (state.version, state.protocol_version) != (RUNTIME_VERSION, PROTOCOL_VERSION):
        raise RuntimeError("Unexpected Linux runtime version or protocol")
    workspace.exec("python", "-c", """
import os
from pathlib import Path
pids = [p for p in Path('/proc').iterdir() if p.name.isdigit()]
def is_runtime(pid):
    try:
        return os.readlink(pid / 'exe').startswith('/opt/copilot/')
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return False
ps = [p for p in pids if is_runtime(p)]
assert ps, 'Copilot runtime process not found in the coding container'
for proc in ps:
    fields = dict(line.split(':', 1) for line in (proc / 'status').read_text().splitlines())
    assert fields['Uid'].split() == ['65532'] * 4
    assert int(fields['CapEff'].strip(), 16) == 0
    assert fields['NoNewPrivs'].strip() == '1'
""")


def _workspace_path(value: str | None) -> PurePosixPath | None:
    if not value:
        return None
    p = PurePosixPath(posixpath.normpath(posixpath.join(WORKSPACE, value)))
    return p if p.is_relative_to(WORKSPACE) else None


def permission_handler(emit: Callable):
    def decide(request: PermissionRequest, invocation: PermissionInvocation):
        kind = request.kind
        granted = False
        if not (getattr(request, "managed_approval_required", False)
                or getattr(request, "request_sandbox_bypass", False)):
            if isinstance(request, PermissionRequestRead):
                granted = _workspace_path(request.resolved_path or request.path) is not None
            elif isinstance(request, PermissionRequestWrite):
                path = _workspace_path(request.resolved_path or request.file_name)
                granted = bool(path and path.parent == PurePosixPath(WORKSPACE) and TARGET_NAME.fullmatch(path.name))
            elif isinstance(request, PermissionRequestShell):
                # Not a shell parser or a security boundary: Docker contains all shell effects.
                granted = (not request.possible_urls and not request.request_sandbox_permissive
                           and _workspace_path(request.resolved_working_directory or WORKSPACE) is not None)
        emit("copilot.permission", operation=kind if kind in ("read", "write", "shell") else "other",
             status="OK" if granted else "DENIED")
        return PermissionDecisionApproveOnce() if granted else PermissionDecisionReject(
            feedback="This operation is outside the configured coding workspace or permission policy.")

    return decide


class NativeEvents:
    def __init__(self, emit: Callable, usage: Callable, model: str):
        self.emit, self.usage, self.model = emit, usage, model
        self.counts: Counter[str] = Counter()
        self.pending: dict[str, tuple[str, float]] = {}
        self.errors = 0
        self.usage_count = 0

    def __call__(self, event: SessionEvent) -> None:
        data = event.data
        if isinstance(data, ToolExecutionStartData):
            op = TOOLS.get(data.tool_name, "other")
            if op == "terminal" and isinstance(data.arguments, dict) and data.arguments.get("command") == DEVELOPMENT_TEST:
                op = "test"
            self.pending[data.tool_call_id] = (op, time.monotonic())
            self.counts[op] += 1
            self.emit("copilot.tool_started", operation=op)
        elif isinstance(data, ToolExecutionCompleteData):
            start = self.pending.pop(data.tool_call_id, None)
            if start:
                op, started = start
                self.emit("copilot.tool_finished", operation=op,
                          status="OK" if data.success else "ERROR", seconds=round(time.monotonic() - started, 3))
        elif event.type == SessionEventType.ASSISTANT_USAGE:
            self.usage_count += 1
            self.usage(copilot_observation(event, observation_id=f"native-{self.usage_count}",
                                          stage="execute", requested_model=self.model, complete=False))
        elif event.type == SessionEventType.SESSION_ERROR:
            self.errors += 1
            self.emit("copilot.session_error", status="ERROR")


async def run_session(workspace: DockerWorkspace, broker: InferenceBroker, events: NativeEvents,
                      prompt: str, *, timeout: float) -> None:
    async with asyncio.timeout(timeout), _client(workspace, broker) as client:
        await verify_runtime(client, workspace)
        session = await client.create_session(
            model=f"foundry/{broker.model}", working_directory=WORKSPACE,
            github={"capi": {"enabled": False}, "telemetry_enabled": False, "fetch_managed_settings": False},
            enable_config_discovery=False, skills={"enabled": False},
            inference={"default_provider": "foundry", "reasoning_effort": "medium",
                       "providers": [{"name": "foundry", "type": "anthropic",
                                      "base_url": BASE_URL, "api_key": "nb21-no-credential"}],
                       "models": [{"id": broker.model, "provider": "foundry"}]},
            tools={"available_tools": list(TOOLS)},
            # Nested Bubblewrap cannot create a namespace under Docker's default
            # restrictions. Docker remains the execution boundary.
            permissions={"on_request": permission_handler(events.emit),
                         "sandbox": SandboxConfig(enabled=False, allow_bypass=False)},
        )
        try:
            session.on(events)
            answer = await session.send_and_wait(prompt, timeout=timeout)
            if answer is None or events.errors or broker.completed_streams == 0:
                raise RuntimeError("Native session did not complete successfully through the broker")
        finally:
            async with asyncio.timeout(5):
                await session.disconnect()


async def migrate_native(ctx: RunContext, *, image: str, project_endpoint: str,
                         get_token: Callable[[], Awaitable[str]], obs: Observability | None = None,
                         transport: httpx.AsyncBaseTransport | None = None, prompt: str = PROMPT) -> AdapterOutcome:
    if (ctx.task.task_id, ctx.task.role) != ("drf-fastapi-001", "development"):
        raise ValueError("Notebook 21 is development-task only")
    source = ctx.tools.source
    if digest_files(source) != ctx.task.source_digest:
        raise ValueError("Native sandbox source digest mismatch")
    events = NativeEvents(ctx.recorder.event, ctx.recorder.usage, ctx.policy.model)
    span = obs.step("migration.sandbox", stage_name="execute") if obs else nullcontext()
    admitted = False
    try:
        with span, DockerWorkspace(image, source) as workspace:
            ctx.recorder.event("copilot.sandbox_started")
            try:
                tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                async with httpx.AsyncClient(transport=transport, verify=tls, trust_env=False, timeout=45) as client:
                    broker = InferenceBroker(client, project_endpoint=project_endpoint, model=ctx.policy.model,
                                             get_token=get_token, deadline=ctx.budget.deadline, emit=events.emit)
                    await run_session(workspace, broker, events, prompt, timeout=ctx.remaining_seconds)
            finally:
                freeze = obs.step("migration.freeze", stage_name="freeze") if obs else nullcontext()
                with freeze, tempfile.TemporaryDirectory(prefix="sanka-nb21-export-") as temp:
                    files = workspace.stop_and_export(ctx.policy)
                    ctx.recorder.event("copilot.sandbox_stopped")
                    exported = create_workspace(Path(temp) / "export", files, digest_files(files))
                    ctx.admit_native_workspace(exported)
                    admitted = True
    finally:
        if not admitted:
            ctx.reject_native_workspace()
        ctx.recorder.event("copilot.native_counts", **dict(events.counts))
    return AdapterOutcome()
