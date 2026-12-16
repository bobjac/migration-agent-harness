"""Small, versioned contracts for the Sanka lane. No cloud calls on import."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

SCHEMA = 'migration-agent-harness/sanka-run/v1'
GATES = ('source_qualified', 'regression_tests', 'target_boot', 'native_target',
         'behavior_parity', 'database_parity', 'side_effect_parity', 'deterministic')
TARGET_NAME = re.compile(r'target_[a-z][a-z0-9_]*\.py\Z')
SAFE_ID = re.compile(r'[a-z0-9][a-z0-9-]{1,119}\Z')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}\Z')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix):
    value = f'{prefix}-{datetime.now(timezone.utc):%Y%m%dt%H%M%Sz}-{uuid.uuid4().hex[:8]}'
    require(bool(SAFE_ID.fullmatch(value)), 'Unsafe ID')
    return value


def sha(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def digest_files(files):
    """Sanka digest_tree ordering and delimiters for our clean file maps."""
    h = hashlib.sha256()
    for name in sorted(files, key=lambda n: PurePosixPath(n).parts):
        h.update(name.encode('utf-8')); h.update(b'\0')
        h.update(files[name]); h.update(b'\0')
    return 'sha256:' + h.hexdigest()


def write_once(path, value):
    """Immutable JSON records. Never overwrite a previous attempt."""
    with Path(path).open('x', encoding='utf-8', newline='\n') as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


@dataclass(frozen=True)
class Task:
    task_id: str
    role: str
    capability: str
    task_digest: str
    source_digest: str

    def __post_init__(self):
        require(bool(re.fullmatch(r'drf-fastapi-[0-9]{3}', self.task_id)), 'Unexpected task ID')
        require(self.role in ('development', 'heldout'), 'Unknown task role')
        require(all(DIGEST.fullmatch(d) for d in (self.task_digest, self.source_digest)), 'Invalid digest')

    @property
    def path(self):
        return f'tasks/drf-fastapi/{self.task_id}'


@dataclass(frozen=True)
class Pilot:
    upstream_commit: str
    manifest_digest: str
    tasks: tuple[Task, ...]

    @classmethod
    def load(cls, path):
        raw = Path(path).read_bytes()
        data = json.loads(raw)
        require(data.get('schema_version') == 'migration-agent-harness/sanka-pilot/v1', 'Unknown pilot schema')
        require(data.get('lane') == 'drf-fastapi', 'Unexpected lane')
        require(data.get('upstream_repository') == 'https://github.com/sankaHQ/bench.git', 'Unexpected repository')
        require(bool(re.fullmatch('[0-9a-f]{40}', data['upstream_commit'])), 'Invalid revision')
        tasks = tuple(Task(**t) for t in data['tasks'])
        require(len(tasks) == len({t.task_id for t in tasks}), 'Duplicate task')
        require(sum(t.role == 'development' for t in tasks) == 1, 'Expected one development task')
        return cls(data['upstream_commit'], sha(raw), tasks)

    def task(self, task_id=None, *, allow_heldout=False):
        task = next((t for t in self.tasks if t.task_id == task_id or (task_id is None and t.role == 'development')), None)
        require(task is not None, 'Task is not in the frozen pilot')
        require(task.role == 'development' or allow_heldout, 'Held-out task requires an explicitly frozen experiment policy')
        return task


@dataclass(frozen=True)
class RunPolicy:
    """Proposed common limits for the next development experiments, not a spend cap."""
    model: str = 'claude-opus-5-5'
    requested_reasoning_effort: str = 'medium'
    generation_seconds: int = 900
    tool_attempts: int = 40
    max_file_bytes: int = 24_000
    max_target_files: int = 6
    max_total_bytes: int = 96_000
    command_seconds: int = 60
    hash_seconds: int = 600
    evaluator_seconds: int = 1900
    observe_evaluator_image: bool = False

    def __post_init__(self):
        require(bool(self.model) and self.model.lower() != 'auto' and 'router' not in self.model.lower(), 'Use a fixed model')
        require(all(type(v) is int and v > 0 for v in (self.generation_seconds, self.tool_attempts,
                self.max_file_bytes, self.max_target_files, self.max_total_bytes, self.command_seconds,
                self.hash_seconds, self.evaluator_seconds)), 'Limits must be positive integers')

    def as_dict(self):
        return asdict(self)
