"""22B's native MAF graph and a separate, local recovery qualification."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_framework import Executor, FileCheckpointStorage, WorkflowBuilder, WorkflowContext, handler

from .contracts import digest_files
from .development import verify_development
from .maf_native_agent import MAX_REPAIRS, verification_outcome
from .runner import AdapterOutcome
from .sandbox import DockerWorkspace, inspect_export, source_archive

WORKFLOW_NAME = "sanka-maf-native"


@dataclass(frozen=True)
class CheckResult:
    attempt: int
    code: str


def _storage(path):
    allowed = [f"{cls.__module__}:{cls.__qualname__}" for cls in (CheckResult, AdapterOutcome)]
    return FileCheckpointStorage(path, allowed_checkpoint_types=allowed)


def build_workflow(turn, check, measure, *, storage=None, snapshot=None, verify_snapshot=None, interrupt=None):
    class Implement(Executor):
        @handler
        async def implement(self, attempt: int, ctx: WorkflowContext[int]) -> None:
            with measure("workflow", "migration.stage", stage_name="execute"):
                await turn(attempt)
                if snapshot:
                    ctx.set_state("workspace_digest", snapshot())
                await ctx.send_message(attempt)

    class Verify(Executor):
        @handler
        async def verify(self, attempt: int, ctx: WorkflowContext[CheckResult]) -> None:
            with measure("workflow", "migration.stage", stage_name="validate"):
                if interrupt is not None:
                    interrupt.set()
                    await asyncio.Future()
                if verify_snapshot:
                    verify_snapshot(ctx.get_state("workspace_digest"))
                await ctx.send_message(CheckResult(attempt, check()))

    class Repair(Executor):
        @handler
        async def repair(self, result: CheckResult, ctx: WorkflowContext[int]) -> None:
            with measure("workflow", "migration.stage", stage_name="repair"):
                await turn(result.attempt + 1, result.code)
                await ctx.send_message(result.attempt + 1)

    class Finish(Executor):
        @handler
        async def finish(self, result: CheckResult, ctx: WorkflowContext[None, AdapterOutcome]) -> None:
            with measure("workflow", "migration.stage", stage_name="freeze"):
                outcome = verification_outcome(result.code, result.attempt)
                if outcome is None:
                    raise RuntimeError("Verification routed a nonterminal result to finish")
                await ctx.yield_output(outcome)

    def needs_repair(result: CheckResult) -> bool:
        return verification_outcome(result.code, result.attempt) is None

    implement, verify, repair, finish = Implement("implement"), Verify("verify"), Repair("repair"), Finish("finish")
    return (WorkflowBuilder(name=WORKFLOW_NAME, start_executor=implement,
                            checkpoint_storage=storage, max_iterations=2 * MAX_REPAIRS + 4)
            .add_edge(implement, verify)
            .add_edge(verify, repair, condition=needs_repair)
            .add_edge(verify, finish, condition=lambda result: not needs_repair(result))
            .add_edge(repair, verify)
            .build())


async def native_workflow(agent, check, measure):
    with measure("workflow", "migration.stage"):
        result = await build_workflow(agent.turn, check, measure).run(0)
    [outcome] = result.get_outputs()
    return outcome


async def qualify_recovery(image, source, policy):
    """Cancel after implementation was checkpointed, then restore in a new container."""
    async def write_target(attempt):
        assert attempt == 0
        turns.append(attempt)
        workspace.exec("python", "-IB", "-c",
                       "from pathlib import Path; Path('target_app.py').write_bytes("
                       "b'from fastapi import FastAPI\\napp = FastAPI()\\n"
                       "@app.get(\"/api/widgets/\")\\ndef widgets(): return []\\n')")

    async def must_not_replay(*_):
        raise AssertionError("Recovery repeated implementation or entered repair")

    # This experiment deliberately cancels the real workflow at the next executor,
    # after checking that the preceding superstep was durably recorded below.
    reached = asyncio.Event()

    def measure(*args, **kwargs):
        return nullcontext()

    turns = []
    with TemporaryDirectory(prefix="sanka-maf-recovery-") as directory:
        scratch = Path(directory)
        snapshot_file = scratch / "workspace.tar"
        storage_path = scratch / "checkpoints"
        storage = _storage(storage_path)

        with DockerWorkspace(image, source) as workspace:
            def save_workspace():
                files = workspace.stop_and_export(policy)
                snapshot_file.write_bytes(source_archive(files))
                return digest_files(files)

            workflow = build_workflow(write_target, lambda: "passed", measure,
                                      storage=storage, snapshot=save_workspace, interrupt=reached)
            running = asyncio.create_task(workflow.run(0))
            try:
                await asyncio.wait_for(reached.wait(), timeout=policy.command_seconds)
                checkpoint = await storage.get_latest(workflow_name=WORKFLOW_NAME)
                if checkpoint is None or not snapshot_file.is_file():
                    raise RuntimeError("Missing recovery snapshot or workflow checkpoint")
            finally:
                running.cancel()
                try:
                    await running
                except asyncio.CancelledError:
                    pass
        restored = inspect_export(snapshot_file.read_bytes(), source, policy)
        with DockerWorkspace(image, restored) as workspace:
            def validate_workspace(expected):
                if expected != digest_files(restored) or turns != [0]:
                    raise RuntimeError("Restored workspace does not match the implementation checkpoint")

            workflow = build_workflow(must_not_replay,
                lambda: verify_development(workspace.exec, timeout=policy.command_seconds), measure,
                storage=_storage(storage_path), verify_snapshot=validate_workspace)
            [outcome] = (await workflow.run(checkpoint_id=checkpoint.checkpoint_id)).get_outputs()
            if outcome.execution_status != "COMPLETED" or workspace.stop_and_export(policy) != restored:
                raise RuntimeError("Restored checkpoint did not pass development verification")
    return {"checkpoint_id": checkpoint.checkpoint_id, "implementation_turns": len(turns),
            "interruption": "cancelled at verification", "checkpoint_restored": True,
            "development_verification": "passed"}
