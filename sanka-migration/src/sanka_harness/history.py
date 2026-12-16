"""Read-only consolidation of NB17–19 and new attempt records.

Historical files can be incomplete and older evaluation.json files can have been
replaced by manual retries. Do not manufacture missing attempts or prices.
"""
from __future__ import annotations

from pathlib import Path

from .candidate import copy_candidate, load_candidate
from .contracts import new_id, read_json, require, utc_now, write_once
from .telemetry import UsageObservation, aggregate_usage, token_count


def _read(path, warnings):
    if not path.is_file():
        return {}
    try:
        data = read_json(path)
        if not isinstance(data, (dict, list)):
            raise ValueError('Unexpected JSON type')
        return data
    except (OSError, ValueError, UnicodeError) as exc:
        warnings.append(f'{path.name}: {type(exc).__name__}')
        return {}


def _mapping(data):
    return data if isinstance(data, dict) else {}


def _legacy_usage(run_dir, architecture, generation, summary, warnings):
    rows = []
    requested = summary.get('model_requested') or _mapping(_read(run_dir/'provenance.json', warnings)).get('model_requested')
    def make(row, index, stage, runtime, source, scope):
        row = _mapping(row)
        return UsageObservation(f'{stage}-{index}', stage, runtime, source, scope, requested,
            model_reported=row.get('reported_model'), input_tokens=token_count(row.get('input_tokens')),
            output_tokens=token_count(row.get('output_tokens')), cache_read_tokens=token_count(row.get('cache_read_tokens')),
            cache_write_tokens=token_count(row.get('cache_write_tokens')), reasoning_tokens=token_count(row.get('reasoning_tokens')))
    stages = generation.get('stages') or summary.get('stages')
    expected = None
    if isinstance(stages, list) and stages:
        expected = [s.get('stage') for s in stages if isinstance(s, dict) and isinstance(s.get('stage'), str)]
        for i, stage in enumerate(stages):
            if isinstance(stage, dict) and isinstance(stage.get('stage'), str) and isinstance(stage.get('usage'), dict):
                rows.append(make(stage['usage'], i, stage['stage'], stage.get('runtime') or architecture,
                                 'legacy stage aggregate', 'stage'))
    elif architecture == 'copilot':
        raw = _read(run_dir/'usage-events.json', warnings)
        if isinstance(raw, list):
            rows = [make(row, i, 'execute', 'copilot-sdk', 'legacy assistant.usage', 'call') for i, row in enumerate(raw) if isinstance(row, dict)]
    if not rows and not expected:
        raw = generation.get('usage') or summary.get('reported_usage')
        if not isinstance(raw, dict) and any(k in summary for k in ('input_tokens', 'output_tokens')):
            raw = summary
        if isinstance(raw, dict):
            rows = [make(raw, 0, 'run', architecture, 'legacy aggregate', 'run')]
    try:
        return aggregate_usage(rows, expected_stages=expected)
    except ValueError as exc:
        warnings.append('Usage ledger overlap/invalidity; manual review needed')
        return aggregate_usage([])


def read_attempt(run_dir, architecture):
    run_dir = Path(run_dir)
    warnings = []
    gen = _mapping(_read(run_dir/'generation.json', warnings))
    summary = _mapping(_read(run_dir/'summary.json', warnings))
    frozen = _mapping(_read(run_dir/'candidate-frozen.json', warnings))
    meta = _mapping(_read(run_dir/'run.json', warnings))
    provenance = _mapping(_read(run_dir/'provenance.json', warnings))
    if not gen and not summary and not (run_dir/'live-attempt.started.json').exists():
        return None  # workspace prepared, not a recorded generation attempt
    error = gen.get('agent_error')
    status = gen.get('execution_status')
    if not status:
        if error: status = 'TIMEOUT' if error == 'TimeoutError' else 'ERROR'
        elif 'agent_error' in gen and error is None: status = 'COMPLETED'
        else: status = 'INTERRUPTED_OR_UNKNOWN'
        final = run_dir/'agent-final.txt'
        if status in ('COMPLETED', 'INTERRUPTED_OR_UNKNOWN') and architecture == 'maf':
            if final.is_file():
                try:
                    if 'function invocation limit reached' in final.read_text(encoding='utf-8').lower():
                        status = 'LIMIT_REACHED'
                except OSError: warnings.append('Final message unreadable')
            else: warnings.append('MAF termination detail unavailable')
    eval_attempts = []
    for p in sorted((run_dir/'evaluations').glob('eval-*')):
        e = _mapping(_read(p/'evaluation.json', warnings))
        if not e:
            e = {**_mapping(_read(p/'started.json', warnings)), 'acceptance':'ERROR', 'reason':'Evaluation interrupted or record missing'}
        eval_attempts.append(e)
    legacy_eval = _mapping(_read(run_dir/'evaluation.json', warnings))
    if legacy_eval:
        eval_attempts.append(legacy_eval)
        warnings.append('Legacy evaluation record may omit earlier overwritten retries; not reconstructed')
    valid = [e for e in eval_attempts if e.get('acceptance') in ('PASS', 'FAIL')]
    # Never silently prefer a PASS if independent regrades conflict.
    conflict = len({e['acceptance'] for e in valid}) > 1
    chosen = valid[-1] if valid else eval_attempts[-1] if eval_attempts else {}
    acceptance = 'ERROR' if conflict else chosen.get('acceptance', summary.get('acceptance', 'NOT_EVALUATED'))
    if conflict: warnings.append('Conflicting independent verdicts; review required')
    files = frozen.get('target_files', gen.get('target_files', summary.get('target_files', []))) or []
    digest = frozen.get('candidate_digest') or gen.get('candidate_digest') or summary.get('candidate_digest')
    artifact = gen.get('artifact_status') or frozen.get('artifact_status') or (
        'PRESENT' if digest and 'target_app.py' in files else 'PARTIAL' if digest and files else
        'EMPTY' if digest else 'UNFROZEN' if files else 'UNKNOWN_OR_EMPTY')
    task_id = summary.get('task_id') or gen.get('task_id') or _mapping(meta.get('task')).get('task_id') or _mapping(provenance.get('task')).get('task_id')
    usage = gen.get('usage') if meta.get('schema_version') else _legacy_usage(run_dir, architecture, gen, summary, warnings)
    usage = usage if isinstance(usage, dict) and 'reported_totals' in usage else aggregate_usage([])
    return {'run_id': meta.get('run_id') or summary.get('run_id') or run_dir.name,
            'architecture': meta.get('architecture') or architecture, 'task_id': task_id,
            'execution_status': status, 'artifact_status': artifact, 'acceptance': acceptance,
            'agent_seconds': gen.get('agent_seconds', summary.get('agent_seconds')),
            'evaluation_seconds': chosen.get('evaluation_seconds', summary.get('evaluation_seconds')),
            'evaluation_attempts_observed': len(eval_attempts),
            'tool_attempts': gen.get('tool_attempts', summary.get('tool_attempts')),
            'target_files': files, 'candidate_digest': digest,
            'candidate_id': frozen.get('candidate_id') or gen.get('candidate_id') or summary.get('candidate_id'),
            'input_tokens': usage['reported_totals'].get('input_tokens'), 'output_tokens': usage['reported_totals'].get('output_tokens'),
            'known_cache_read_tokens': usage['known_subtotals'].get('cache_read_tokens'),
            'usage': usage, 'estimated_model_usd': gen.get('estimated_model_usd') if meta.get('schema_version') else None,
            'legacy_reported_estimated_model_usd': summary.get('estimated_model_usd') if not meta.get('schema_version') else None,
            'run_dir': str(run_dir), 'candidate_on_disk': (run_dir/'candidate'/'candidate.yaml').is_file(),
            'warnings': warnings}


def load_history(base, *, lanes=('maf', 'copilot', 'hybrid', 'v2')):
    rows = []
    for architecture in lanes:
        for run in sorted((Path(base)/architecture).glob('*')):
            if run.is_dir():
                row = read_attempt(run, architecture)
                if row is not None:
                    rows.append(row)
    return rows


def import_legacy_candidate(record, base, policy, task):
    """Copy an already-frozen historical candidate. Do NOT count as new generation."""
    require(record.get('task_id') == task.task_id, 'Historical task identity mismatch')
    origin = Path(record['run_dir'])
    require(record.get('candidate_digest') and record.get('candidate_id'), 'No frozen historical identity')
    provenance = read_json(origin/'provenance.json')
    require(provenance.get('task', {}).get('task_id') == task.task_id and
            provenance.get('task', {}).get('source_digest') == task.source_digest and
            provenance.get('task', {}).get('task_digest') == task.task_digest, 'Historical frozen task mismatch')
    identity = {k: provenance[k] for k in ('upstream_commit', 'lock_digest', 'patch_digest')}
    original = load_candidate(origin/'candidate', policy, expected_digest=record['candidate_digest'], expected_id=record['candidate_id'])
    root = Path(base)/new_id('regrade')
    root.mkdir(parents=True, exist_ok=False)
    copy = copy_candidate(original, root/'candidate', policy)
    write_once(root/'import.json', {'origin_generation_id': record['run_id'], 'origin_directory': str(origin),
        'task_id': task.task_id, 'candidate_digest': copy.digest, 'evaluator_identity': identity,
        'imported_utc': utc_now(), 'model_calls': 0, 'is_new_generation': False})
    return root, copy, identity
