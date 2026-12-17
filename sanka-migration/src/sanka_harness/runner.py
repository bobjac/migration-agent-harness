"""Small adapter boundary: prepare -> generate -> seal/audit -> freeze.

Independent grading is intentionally a separate function. No automatic retries,
SDK imports or model calls in this module. A native sandbox adapter can later
return a separately audited workspace rather than gaining host tool authority.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .candidate import FrozenCandidate, package_candidate
from .contracts import SCHEMA, Pilot, RunPolicy, Task, new_id, require, utc_now, write_once
from .telemetry import Recorder, aggregate_usage, price_observations
from .workspace import GenerationBudget, RepositoryTools, audit_workspace, create_workspace, static_diagnostics


@dataclass(frozen=True)
class AdapterOutcome:
    execution_status: str = 'COMPLETED'
    termination_reason: str = 'Normal adapter return'

    def __post_init__(self):
        require(self.execution_status in ('COMPLETED', 'LIMIT_REACHED', 'TIMEOUT', 'ERROR'), 'Unknown execution status')


@dataclass
class RunContext:
    """Trusted adapter API, not a model-visible object."""
    run_id: str
    policy: RunPolicy
    tools: RepositoryTools
    budget: GenerationBudget
    recorder: Recorder
    task: Task
    _external_overlay: dict[str, bytes] | None = field(default=None, init=False, repr=False)
    _native_handoff_failed: bool = field(default=False, init=False, repr=False)

    def admit_native_workspace(self, exported_workspace):
        """Trusted adapter handoff AFTER sandbox writers stop and files are exported.

        This is not a sandbox, and must never be registered as a model tool. Audit
        the entire exported source tree; take bounded byte snapshots, not paths.
        A native adapter should call this during cleanup even on timeout, if safe.
        """
        try:
            require(self._external_overlay is None and not self.tools.written, 'Mixed or duplicate output handoff')
            self.tools.seal()
            overlay = audit_workspace(exported_workspace, self.tools.source, self.policy)
            self._external_overlay = overlay
        except Exception:
            self.reject_native_workspace()
            raise
        self.recorder.event('artifact.native_handoff', target_files=sorted(overlay), bytes=sum(map(len, overlay.values())))

    def reject_native_workspace(self):
        """Prevent an unsafe or failed export from looking like an empty candidate."""
        self._native_handoff_failed = True
        self.tools.seal()

    @property
    def remaining_seconds(self):
        return self.budget.remaining()


@dataclass(frozen=True)
class PreparedRun:
    root: Path
    run_id: str
    architecture: str
    task: Task
    policy: RunPolicy
    revision: str
    source: dict[str, bytes]
    evaluator_identity: dict


@dataclass(frozen=True)
class GenerationResult:
    record: dict
    candidate: FrozenCandidate | None


def prepare_run(base, *, pilot: Pilot, task: Task, source, policy: RunPolicy,
                architecture, revision, evaluator_identity, environment_patch=b'',
                runtime_config=None, allow_heldout=False):
    require(pilot.task(task.task_id, allow_heldout=allow_heldout) == task, 'Task identity mismatch')
    require(evaluator_identity.get('upstream_commit') == pilot.upstream_commit, 'Evaluator revision mismatch')
    run_id = new_id(architecture)
    root = Path(base) / run_id
    root.mkdir(parents=True, exist_ok=False)
    write_once(root / 'run.json', {'schema_version': SCHEMA, 'run_id': run_id, 'architecture': architecture,
        'task': asdict(task), 'phase': task.role, 'policy': policy.as_dict(), 'harness_commit': revision,
        'pilot_digest': pilot.manifest_digest, 'evaluator_identity': evaluator_identity,
        'runtime_config': runtime_config or {}, 'created_utc': utc_now()})
    (root / 'environment.patch').write_bytes(environment_patch)
    create_workspace(root / 'workspace', source, task.source_digest)
    return PreparedRun(root, run_id, architecture, task, policy, revision, dict(source), dict(evaluator_identity))


async def run_generation(run: PreparedRun, adapter, *, expected_stages=None, price_card=None):
    """One paid attempt ONLY if the trusted adapter actually calls a model.

    The adapter must cancel/close SDK sessions and stop all external writers
    before returning/raising. The host seals scoped tools even after timeout.
    The deadline is cooperative, not a provider billing or OS process kill cap.
    """
    write_once(run.root / 'live-attempt.started.json', {'run_id': run.run_id,
        'model_requested': run.policy.model, 'started_utc': utc_now()})
    recorder = Recorder(run.root)
    budget = GenerationBudget(run.policy.generation_seconds)
    tools = RepositoryTools(run.root / 'workspace', run.source, run.policy, budget=budget, emit=recorder.event)
    ctx = RunContext(run.run_id, run.policy, tools, budget, recorder, run.task)
    status, reason = 'ERROR', 'Adapter did not finish'
    candidate = None
    cancellation = None
    recorder.event('generation.started', architecture=run.architecture)
    start = time.perf_counter()
    try:
        result = await asyncio.wait_for(adapter(ctx), timeout=budget.remaining())
        require(isinstance(result, AdapterOutcome), 'Adapter must return AdapterOutcome')
        status, reason = result.execution_status, result.termination_reason
        if budget.expired() and status == 'COMPLETED':
            status, reason = 'TIMEOUT', 'Adapter returned after nominal deadline'
    except TimeoutError:
        status, reason = 'TIMEOUT', 'Adapter or overall generation deadline reached'
    except asyncio.CancelledError as exc:
        status, reason = 'CANCELLED', 'Generation cancelled'
        cancellation = exc
    except Exception as exc:
        status, reason = 'ERROR', type(exc).__name__
    finally:
        tools.seal()
        agent_seconds = round(time.perf_counter()-start, 3)
        recorder.event('generation.stopped', execution_status=status, termination_reason=reason, agent_seconds=agent_seconds)
        write_once(run.root / 'tool-log.json', tools.log)
        try:
            require(not ctx._native_handoff_failed, 'Native export failed integrity audit')
            overlay = tools.freeze()
            artifact_origin = 'scoped_repository_tools'
            if ctx._external_overlay is not None:
                require(not overlay, 'Unexpected mixed output handoff')
                overlay = ctx._external_overlay
                artifact_origin = 'audited_native_workspace_export'
            candidate = package_candidate(run.root / 'candidate', overlay, run.run_id, run.revision, run.architecture, run.policy)
            artifact = candidate.artifact_status
            write_once(run.root / 'candidate-frozen.json', {'candidate_id': candidate.candidate_id,
                'candidate_digest': candidate.digest, 'artifact_status': artifact,
                'target_files': list(candidate.target_files), 'static_diagnostics': static_diagnostics(overlay),
                'frozen_utc': utc_now()})
            freeze_error = None
        except Exception as exc:
            artifact, freeze_error = 'INTEGRITY_ERROR', type(exc).__name__
            artifact_origin = None
            candidate = None
        try:
            usage = aggregate_usage(recorder.observations, expected_stages=expected_stages)
            pricing = price_observations(recorder.observations, price_card, expected_stages=expected_stages) if price_card is not None else None
            usage_error = None
        except Exception as exc:
            usage, pricing, usage_error = None, None, type(exc).__name__
        record = {'schema_version': SCHEMA, 'run_id': run.run_id, 'task_id': run.task.task_id,
                  'architecture': run.architecture, 'execution_status': status, 'termination_reason': reason,
                  'artifact_status': artifact, 'artifact_origin': artifact_origin, 'freeze_error': freeze_error,
                  'candidate_id': candidate.candidate_id if candidate else None,
                  'candidate_digest': candidate.digest if candidate else None,
                  'target_files': list(candidate.target_files) if candidate else [],
                  'acceptance': 'NOT_EVALUATED', 'agent_seconds': agent_seconds,
                  'tool_attempts': len(tools.log), 'tool_count_scope': 'controlled repository tool attempts only', 'denied_attempts': sum(r['status'] == 'DENIED' for r in tools.log),
                  'usage': usage, 'usage_error': usage_error, 'pricing': pricing,
                  'estimated_model_usd': pricing['estimated_model_usd'] if pricing else None,
                  'finished_utc': utc_now()}
        write_once(run.root / 'generation.json', record)
    if cancellation is not None:
        raise cancellation
    return GenerationResult(record, candidate)
