"""Evidence first: record observations without pretending unlike SDK counters are bills."""
from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import asdict, dataclass
from contextlib import contextmanager
from pathlib import Path

from .contracts import require, utc_now

COUNTERS = ('input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'reasoning_tokens')


def token_count(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 and int(value) == value:
        return int(value)
    return None


@dataclass(frozen=True)
class UsageObservation:
    observation_id: str
    stage: str
    runtime: str
    source: str
    scope: str  # call, stage, run
    model_requested: str | None
    model_reported: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    input_semantics: str = 'unknown'  # inclusive: includes cache read and writes; exclusive: uncached only
    output_billable_confirmed: bool = False
    complete: bool = False  # caller certifies observation coverage, not a guess from event count

    def __post_init__(self):
        require(self.scope in ('call', 'stage', 'run'), 'Unknown usage scope')
        require(self.input_semantics in ('unknown', 'inclusive', 'exclusive'), 'Unknown input semantics')
        require(all(getattr(self, k) is None or (type(getattr(self, k)) is int and getattr(self, k) >= 0) for k in COUNTERS), 'Invalid token count')
        require(bool(self.observation_id and self.stage and self.runtime and self.source), 'Missing usage identity')


def maf_observation(response, *, observation_id, stage, requested_model, complete=False):
    """MAF response-level observation; no assumption about provider/cache semantics."""
    u = getattr(response, 'usage_details', None)
    data = u.model_dump(mode='json') if hasattr(u, 'model_dump') else u if isinstance(u, dict) else {}
    return UsageObservation(observation_id, stage, 'maf', 'response.usage_details', 'stage', requested_model,
        model_reported=getattr(response, 'model_id', None), input_tokens=token_count(data.get('input_token_count')),
        output_tokens=token_count(data.get('output_token_count')), cache_read_tokens=token_count(data.get('cached_input_token_count')),
        # The pinned historical helper did not expose cache writes or reasoning.
        # Leave unknown until the concrete provider/SDK fields are verified.
        complete=complete)


def copilot_observation(event, *, observation_id, stage, requested_model, complete=False):
    """One assistant.usage event (not assumed to equal a billable provider call)."""
    require(getattr(event.type, 'value', str(event.type)) == 'assistant.usage', 'Not a usage event')
    d = event.data
    return UsageObservation(observation_id, stage, 'copilot-sdk', 'assistant.usage', 'call', requested_model,
        model_reported=getattr(d, 'model', None), input_tokens=token_count(getattr(d, 'input_tokens', None)),
        output_tokens=token_count(getattr(d, 'output_tokens', None)), cache_read_tokens=token_count(getattr(d, 'cache_read_tokens', None)),
        complete=complete)


def aggregate_usage(observations, *, expected_stages=None):
    """No double counting of totals plus child events. Known subtotals survive gaps."""
    rows = list(observations)
    require(len(rows) == len({r.observation_id for r in rows}), 'Duplicate usage observation')
    if any(r.scope == 'run' for r in rows):
        require(len(rows) == 1, 'Run aggregate overlaps stage/call observations')
    else:
        for stage in {r.stage for r in rows}:
            group = [r for r in rows if r.stage == stage]
            require(not any(r.scope == 'stage' for r in group) or len(group) == 1,
                    'Stage aggregate overlaps call observations')
    missing = set(expected_stages or ()) - {r.stage for r in rows}
    if len(rows) == 1 and rows[0].scope == 'run':
        missing = set()  # caller explicitly supplies a run aggregate
    totals, known_subtotals, missing_counts = {}, {}, {}
    for k in COUNTERS:
        values = [getattr(r, k) for r in rows]
        known_subtotals[k] = sum(v for v in values if v is not None) if any(v is not None for v in values) else None
        missing_counts[k] = sum(v is None for v in values)
        totals[k] = sum(values) if values and not missing and all(v is not None for v in values) else None
    return {'reported_totals': totals, 'known_subtotals': known_subtotals, 'missing_counts': missing_counts,
            'missing_stages': sorted(missing), 'observation_count': len(rows),
            'coverage_confirmed': bool(rows) and not missing and all(r.complete for r in rows),
            'input_semantics': sorted({r.input_semantics for r in rows}),
            'note': 'Reported totals are not normalized billing quantities.'}


@dataclass(frozen=True)
class PriceCard:
    model: str
    uncached_input_usd_per_m: float
    cache_read_usd_per_m: float
    cache_write_usd_per_m: float
    output_usd_per_m: float
    basis: str  # source, region, date, or explicitly illustrative scenario

    def __post_init__(self):
        require(bool(self.model and self.basis), 'Price card needs model and provenance')
        require(all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
            for v in (self.uncached_input_usd_per_m, self.cache_read_usd_per_m,
                      self.cache_write_usd_per_m, self.output_usd_per_m)), 'Invalid rates')


def normalize_for_pricing(row):
    """Only price explicit accounting semantics. Reasoning is never added to output twice."""
    if (not row.complete or row.input_semantics == 'unknown' or not row.output_billable_confirmed or
            any(getattr(row, k) is None for k in COUNTERS[:4])):
        return None
    a, b, read, write = row.input_tokens, row.output_tokens, row.cache_read_tokens, row.cache_write_tokens
    uncached = a - read - write if row.input_semantics == 'inclusive' else a
    if uncached < 0:
        return None
    return {'uncached_input_tokens': uncached, 'cache_read_tokens': read, 'cache_write_tokens': write,
            'billable_output_tokens': b}


def price_observations(observations, price_card, *, expected_stages=None):
    rows = list(observations)
    audit = aggregate_usage(rows, expected_stages=expected_stages)
    prices = []
    for row in rows:
        quantities = normalize_for_pricing(row)
        if quantities is None or row.model_reported != price_card.model:
            prices.append(None)
        else:
            prices.append((quantities['uncached_input_tokens'] * price_card.uncached_input_usd_per_m +
                           quantities['cache_read_tokens'] * price_card.cache_read_usd_per_m +
                           quantities['cache_write_tokens'] * price_card.cache_write_usd_per_m +
                           quantities['billable_output_tokens'] * price_card.output_usd_per_m) / 1_000_000)
    known = [p for p in prices if p is not None]
    complete = bool(prices) and audit['coverage_confirmed'] and len(known) == len(prices)
    return {'estimated_model_usd': sum(known) if complete else None,
            'known_subtotal_usd': sum(known) if known else None, 'unpriced_observations': len(prices)-len(known),
            'price_card': asdict(price_card), 'basis': 'Estimate from supplied billing semantics and rates, not invoice'}


def cohort_economics(records):
    """One row per generation attempt, regardless of evaluation retries. Unknown never zero."""
    rows = list(records)
    require(len({r['run_id'] for r in rows}) == len(rows), 'Duplicate generation attempts in cohort')
    costs = [r.get('estimated_model_usd') for r in rows]
    require(all(c is None or (type(c) in (int, float) and math.isfinite(c) and c >= 0) for c in costs), 'Invalid attempt cost')
    known = [c for c in costs if c is not None]
    total = sum(known) if rows and len(known) == len(rows) else None
    accepted = sum(r.get('acceptance') == 'PASS' for r in rows)
    unresolved = sum(r.get('acceptance') not in ('PASS', 'FAIL') for r in rows)
    return {'generation_attempts': len(rows), 'observed_accepted': accepted, 'unresolved_acceptance': unresolved,
            'estimated_model_total_usd': total, 'known_model_subtotal_usd': sum(known) if known else None,
            'unpriced_attempts': len(rows)-len(known),
            'cost_per_observed_accepted_usd': total / accepted if total is not None and accepted else None,
            'note': 'Model only; denominator is observed accepted generation attempts, not evaluation attempts. Unresolved rows may change it.'}


class Recorder:
    """Append-only event and usage journals in a unique run directory (single process)."""
    def __init__(self, root):
        self.root = Path(root)
        self._lock = threading.Lock()
        self._start = time.monotonic()
        self._seq = 0
        self.observations = []
        for name in ('events.jsonl', 'usage.jsonl'):
            (self.root / name).open('x', encoding='utf-8').close()

    def event(self, kind, **fields):
        # Callers must pass redacted metadata, never prompts, bearer tokens or raw provider exceptions.
        with self._lock:
            self._seq += 1
            row = {**fields, 'sequence': self._seq, 'event': kind, 'recorded_utc': utc_now(),
                   'elapsed_seconds': round(time.monotonic()-self._start, 6)}
            with (self.root / 'events.jsonl').open('a', encoding='utf-8', newline='\n') as f:
                f.write(json.dumps(row, allow_nan=False) + '\n')

    @contextmanager
    def stage(self, name, runtime):
        """Record a stage without changing its exception semantics."""
        self.event('stage.started', stage=name, runtime=runtime)
        t = time.perf_counter()
        status, error = 'OK', None
        try:
            yield
        except BaseException as exc:
            status, error = 'ERROR', type(exc).__name__
            raise
        finally:
            self.event('stage.finished', stage=name, runtime=runtime, status=status,
                       error_type=error, seconds=round(time.perf_counter()-t, 6))

    def usage(self, row):
        with self._lock:
            require(row.observation_id not in {r.observation_id for r in self.observations}, 'Duplicate usage observation')
            with (self.root / 'usage.jsonl').open('a', encoding='utf-8', newline='\n') as f:
                f.write(json.dumps(asdict(row), allow_nan=False) + '\n')
            self.observations.append(row)
