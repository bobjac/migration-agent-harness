"""Immutable-by-convention candidate artifacts, hash-verified before each use."""
from __future__ import annotations

import io
import json
import tarfile
from dataclasses import dataclass
from pathlib import Path

from .contracts import SAFE_ID, TARGET_NAME, RunPolicy, digest_files, require
from .workspace import regular_files


@dataclass(frozen=True)
class FrozenCandidate:
    root: Path
    candidate_id: str
    digest: str
    target_files: tuple[str, ...]

    @property
    def artifact_status(self):
        return 'EMPTY' if not self.target_files else 'PRESENT' if 'target_app.py' in self.target_files else 'PARTIAL'


def _overlay_bounds(overlay, policy):
    require(len(overlay) <= policy.max_target_files, 'Target file count exceeded')
    require(all(TARGET_NAME.fullmatch(name) for name in overlay), 'Unexpected target filename')
    require(all(isinstance(data, bytes) and len(data) <= policy.max_file_bytes for data in overlay.values()), 'Target file too large')
    require(sum(map(len, overlay.values())) <= policy.max_total_bytes, 'Target total size exceeded')
    for data in overlay.values():
        data.decode('utf-8')


def package_candidate(root, overlay, candidate_id, revision, producer, policy):
    require(SAFE_ID.fullmatch(candidate_id), 'Unsafe candidate ID')
    _overlay_bounds(overlay, policy)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)
    (root / 'overlay').mkdir()
    payload = {'schema_version': 'sanka-bench/candidate/v0.1', 'id': candidate_id,
               'kind': 'overlay', 'overlay': 'overlay',
               'provenance': {'producer': producer, 'revision': revision, 'command': 'sanka_harness runner'}}
    (root / 'candidate.yaml').write_bytes((json.dumps(payload, indent=2) + '\n').encode('utf-8'))
    for name, data in overlay.items():
        with (root / 'overlay' / name).open('xb') as f:
            f.write(data)
    return load_candidate(root, policy)


def candidate_files(root, policy):
    root = Path(root)
    files = regular_files(root)
    require((root / 'overlay').is_dir(), 'Missing overlay directory')
    require('candidate.yaml' in files and files['candidate.yaml'].stat().st_size <= 8192, 'Missing or oversized manifest')
    names = set(files) - {'candidate.yaml'}
    require(all(n.startswith('overlay/') and TARGET_NAME.fullmatch(n[len('overlay/'):]) for n in names), 'Unexpected candidate file')
    require(len(names) <= policy.max_target_files and all(files[n].stat().st_size <= policy.max_file_bytes for n in names)
            and sum(files[n].stat().st_size for n in names) <= policy.max_total_bytes, 'Candidate bounds exceeded')
    data = {name: p.read_bytes() for name, p in files.items()}
    _overlay_bounds({n[len('overlay/'):]: data[n] for n in names}, policy)
    manifest = json.loads(data['candidate.yaml'])  # our manifests are JSON, valid YAML
    require(manifest.get('schema_version') in ('sanka-bench/candidate/v0.1', 'sanka-bench/candidate/v0.2'), 'Unknown candidate schema')
    require(manifest.get('kind') == 'overlay' and manifest.get('overlay') == 'overlay', 'Unsupported candidate layout')
    require(isinstance(manifest.get('id'), str) and SAFE_ID.fullmatch(manifest['id']), 'Unsafe candidate ID')
    p = manifest.get('provenance', {})
    require(isinstance(p, dict) and all(isinstance(p.get(k), str) for k in ('producer', 'revision', 'command')), 'Invalid candidate provenance')
    return data, manifest


def load_candidate(root, policy, *, expected_digest=None, expected_id=None):
    data, manifest = candidate_files(root, policy)
    digest = digest_files(data)
    require(expected_digest is None or digest == expected_digest, 'Frozen candidate digest mismatch')
    require(expected_id is None or manifest['id'] == expected_id, 'Frozen candidate ID mismatch')
    return FrozenCandidate(Path(root), manifest['id'], digest,
                           tuple(sorted(n[len('overlay/'):] for n in data if n.startswith('overlay/'))))


def tar_candidate(candidate, policy):
    files, manifest = candidate_files(candidate.root, policy)
    require(digest_files(files) == candidate.digest and manifest['id'] == candidate.candidate_id, 'Candidate changed before transfer')
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as tar:
        d = tarfile.TarInfo('overlay'); d.type = tarfile.DIRTYPE; d.mode = 0o755
        tar.addfile(d)
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name); info.size = len(data); info.mode = 0o644; info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    return stream.getvalue()


def copy_candidate(candidate, destination, policy):
    files, manifest = candidate_files(candidate.root, policy)
    require(digest_files(files) == candidate.digest and manifest['id'] == candidate.candidate_id, 'Candidate changed before copy')
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    (destination / 'overlay').mkdir()
    for name, data in files.items():
        with (destination / name).open('xb') as f:
            f.write(data)
    return load_candidate(destination, policy, expected_digest=candidate.digest, expected_id=candidate.candidate_id)
