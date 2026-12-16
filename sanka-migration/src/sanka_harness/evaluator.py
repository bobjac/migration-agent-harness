"""Independent Sanka Docker evaluation, once per immutable evaluation attempt."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from .candidate import load_candidate, tar_candidate
from .contracts import GATES, new_id, read_json, require, utc_now, write_once


def verdict(report, exit_code, task, candidate):
    if exit_code != 0 or not isinstance(report, dict):
        return 'ERROR', 'Evaluator failed or report missing'
    if report.get('schema_version') != 'sanka-bench/result/v0.2':
        return 'ERROR', 'Unexpected report schema'
    if (report.get('task_id'), report.get('candidate_id')) != (task.task_id, candidate.candidate_id):
        return 'ERROR', 'Task or candidate identity mismatch'
    p = report.get('provenance', {})
    expected = {'task_digest': task.task_digest, 'source_digest': task.source_digest, 'candidate_digest': candidate.digest}
    if not isinstance(p, dict) or any(p.get(k) != v for k, v in expected.items()):
        return 'ERROR', 'Frozen input digest mismatch'
    gates = report.get('hard_gates', {})
    if not isinstance(gates, dict) or any(type(gates.get(k)) is not bool for k in GATES):
        return 'ERROR', 'Invalid hard gates'
    if not gates['source_qualified']:
        return 'ERROR', 'Source not qualified'
    all_pass = all(gates[k] for k in GATES)
    if report.get('status') == 'passed' and report.get('fully_migrated') is True and all_pass:
        return 'PASS', 'Independent acceptance'
    if report.get('status') == 'failed' and report.get('fully_migrated') is False and not all_pass:
        return 'FAIL', 'One or more acceptance gates failed'
    return 'ERROR', 'Inconsistent evaluator verdict'


def evaluate_candidate(env, task, candidate, evidence_root, *, expected_identity,
                       generation_id, retry_of=None, allow_heldout=False):
    """No model calls. A new attempt dir/report path even when retrying the same digest.

    Call only after writers have stopped. Serial use of the upstream checkout is
    recommended. A WSL/CLI timeout may leave remote processes alive; check before retry.
    """
    require(env.pilot.task(task.task_id, allow_heldout=allow_heldout) == task, 'Task identity mismatch')
    root = Path(evidence_root)
    require(root.is_dir(), 'Evidence root must exist')
    parent = root / 'evaluations'
    parent.mkdir(exist_ok=True)
    if retry_of is not None:
        require(isinstance(retry_of, str) and retry_of.startswith('eval-') and Path(retry_of).name == retry_of and '\\' not in retry_of, 'Unsafe retry ID')
        old = read_json(parent / retry_of / 'started.json')
        require(old['candidate_digest'] == candidate.digest and old['generation_id'] == generation_id and old['task_id'] == task.task_id,
                'Retry must use the same generation, task and candidate')
    attempt_id = new_id('eval')
    out = parent / attempt_id
    out.mkdir(exist_ok=False)
    remote = f'reports/harness-v2/{attempt_id}'
    remote_candidate = remote + '/candidate'
    remote_result = remote + '/result.json'
    metadata = {'evaluation_id': attempt_id, 'generation_id': generation_id, 'task_id': task.task_id,
                'candidate_id': candidate.candidate_id, 'candidate_digest': candidate.digest,
                'retry_of': retry_of, 'expected_evaluator_identity': expected_identity, 'started_utc': utc_now(),
                'remote_attempt': remote, 'evaluator_timeout_seconds': env.policy.evaluator_seconds}
    write_once(out / 'started.json', metadata)
    timings = {}
    started = time.perf_counter()
    phase = 'preflight'
    report = None
    exit_code = None
    image_before = image_after = None
    image_observation_errors = []
    acceptance, reason = 'ERROR', 'Evaluation did not complete'
    command = ['run', '--frozen', 'sanka-bench', 'evaluate', '--task', task.path,
               '--candidate', remote_candidate, '--output', remote_result]
    try:
        t = time.perf_counter()
        identity, patch = env.verify()
        require(identity == expected_identity, 'Evaluator identity changed')
        (out / 'environment.patch').write_bytes(patch)
        load_candidate(candidate.root, env.policy, expected_digest=candidate.digest, expected_id=candidate.candidate_id)
        # Independently hash the actual evaluator task tree; not exposed to the agent.
        require(env.digest(task.path) == task.task_digest, 'Evaluator task bytes changed')
        timings['preflight_seconds'] = round(time.perf_counter()-t, 3)
        phase = 'transport'
        t = time.perf_counter()
        env.run('mkdir', '-p', 'reports/harness-v2')
        env.run('mkdir', remote)
        env.run('mkdir', remote_candidate)
        env.run('tar', '-xf', '-', '-C', remote_candidate, input_bytes=tar_candidate(candidate, env.policy))
        require(env.digest(remote_candidate) == candidate.digest, 'Candidate transport changed bytes')
        timings['transport_seconds'] = round(time.perf_counter()-t, 3)
        # The upstream runner already hashes/prepares its image. Extra full-tree
        # hashing on WSL can be slow and must not invalidate a valid grade merely
        # because optional observability timed out.
        if env.policy.observe_evaluator_image:
            t = time.perf_counter()
            try: image_before = env.image()
            except Exception as exc: image_observation_errors.append({'when': 'before', 'error': type(exc).__name__})
            timings['image_before_seconds'] = round(time.perf_counter()-t, 3)
        phase = 'evaluator_cli'
        t = time.perf_counter()
        try:
            p = env.uv(*command, check=False, timeout=env.policy.evaluator_seconds)
        finally:
            timings['evaluation_seconds'] = round(time.perf_counter()-t, 3)
        exit_code = p.returncode
        (out / 'stdout.log').write_bytes(p.stdout)
        (out / 'stderr.log').write_bytes(p.stderr)
        phase = 'read_result'
        raw = env.run('cat', remote_result, check=False)
        if raw.returncode == 0:
            (out / 'result.json').write_bytes(raw.stdout)
            report = json.loads(raw.stdout)
        acceptance, reason = verdict(report, exit_code, task, candidate)
        phase = 'postflight'
        t = time.perf_counter()
        require(env.verify()[0] == expected_identity, 'Evaluator identity changed during grading')
        require(env.digest(task.path) == task.task_digest, 'Evaluator task bytes changed during grading')
        require(env.digest(remote_candidate) == candidate.digest, 'Remote candidate changed during grading')
        load_candidate(candidate.root, env.policy, expected_digest=candidate.digest, expected_id=candidate.candidate_id)
        timings['postflight_seconds'] = round(time.perf_counter()-t, 3)
        if env.policy.observe_evaluator_image:
            t = time.perf_counter()
            try: image_after = env.image()
            except Exception as exc: image_observation_errors.append({'when': 'after', 'error': type(exc).__name__})
            timings['image_after_seconds'] = round(time.perf_counter()-t, 3)
            if image_before and image_after:
                require(image_before['tag'] == image_after['tag'], 'Evaluator image input tag changed')
                if image_before['image_id'] and image_after['image_id']:
                    require(image_before['image_id'] == image_after['image_id'], 'Evaluator image identity changed')
        phase = 'finished'
    except Exception as exc:
        acceptance = 'ERROR'
        # ValueError from our integrity checks is safe; avoid arbitrary subprocess/provider strings.
        reason = f'{phase}: {type(exc).__name__}'
        if isinstance(exc, subprocess.TimeoutExpired):
            (out / 'timeout-stdout.log').write_bytes(exc.stdout or b'')
            (out / 'timeout-stderr.log').write_bytes(exc.stderr or b'')
        if isinstance(exc, subprocess.CalledProcessError):
            (out / 'command-stdout.log').write_bytes(exc.stdout or b'')
            (out / 'command-stderr.log').write_bytes(exc.stderr or b'')
    finally:
        timings['total_evaluation_attempt_seconds'] = round(time.perf_counter()-started, 3)
        result = {**metadata, 'acceptance': acceptance, 'reason': reason, 'last_phase': phase,
                  'exit_code': exit_code, 'timings': timings, 'evaluation_seconds': timings.get('evaluation_seconds'),
                  'hard_gates': report.get('hard_gates') if isinstance(report, dict) else None,
                  'metrics': report.get('metrics') if isinstance(report, dict) else None,
                  'image_before': image_before, 'image_after': image_after,
                  'image_observation_requested': env.policy.observe_evaluator_image,
                  'image_observation_errors': image_observation_errors, 'finished_utc': utc_now()}
        # A keyboard interrupt is still recorded by finally, but never an acceptance.
        if phase != 'finished' and result['acceptance'] != 'ERROR':
            result.update(acceptance='ERROR', reason=f'Interrupted at {phase}')
        write_once(out / 'evaluation.json', result)
    return result
