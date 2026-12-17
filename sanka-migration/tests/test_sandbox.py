import io
import os
import tarfile

import pytest
from sanka_harness.contracts import RunPolicy
from sanka_harness.sandbox import (
    DockerWorkspace,
    _run,
    image_id,
    inspect_export,
    source_archive,
)


@pytest.mark.parametrize("name,kind", [
    ("../target_escape.py", tarfile.REGTYPE), ("target_app.py", tarfile.SYMTYPE),
    ("target_app.py", tarfile.LNKTYPE), ("target_app.py", tarfile.FIFOTYPE),
    ("target_app.py:secret", tarfile.REGTYPE), ("unexpected.py", tarfile.REGTYPE),
])
def test_reject_unsafe_export_before_extraction(name, kind):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        entry = tarfile.TarInfo(name)
        entry.type = kind
        entry.linkname = "/etc/passwd"
        archive.addfile(entry)
    with pytest.raises(ValueError):
        inspect_export(data.getvalue(), {}, RunPolicy())


def test_export_requires_exact_source_and_bounded_target():
    source = {"fixture.py": b"original"}
    good = {**source, "target_app.py": b"app = None"}
    assert inspect_export(source_archive(good), source, RunPolicy()) == good
    for bad in ({"fixture.py": b"mutated!"}, {"target_app.py": b"x"},
                {**source, "target_app.py": bytes(24_001)}):
        with pytest.raises(ValueError):
            inspect_export(source_archive(bad), source, RunPolicy())


@pytest.mark.skipif(os.environ.get("SANKA_NB21_DOCKER_TESTS") != "1", reason="requires coding image")
def test_docker_boundary_and_stopped_export():
    workspace = DockerWorkspace(image_id(), {"fixture.txt": b"fixture"})
    with workspace:
        workspace.exec("python", "-c", """
import errno, os, socket
from pathlib import Path
assert os.getuid() == 65532 and os.statvfs('/').f_flag & os.ST_RDONLY
def is_up(name):
    return int(Path(f'/sys/class/net/{name}/flags').read_text(), 16) & 1
assert {name for _, name in socket.if_nameindex() if is_up(name)} <= {'lo'}
assert len(Path('/proc/net/route').read_text().splitlines()) == 1
assert not Path('/var/run/docker.sock').exists()
assert os.statvfs('/workspace').f_blocks * os.statvfs('/workspace').f_frsize == 32 * 2**20
assert not os.path.exists('/root/.azure')
for ip in ('192.0.2.1', '169.254.169.254', '168.63.129.16'):
    try:
        socket.create_connection((ip, 80), timeout=1)
    except OSError as exc:
        assert exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
    else:
        raise AssertionError('Network must be disabled')
for host in ('host.docker.internal', 'nb21.invalid'):
    try:
        socket.create_connection((host, 80), timeout=1)
    except OSError:
        pass
    else:
        raise AssertionError('Host must be unreachable')
Path('/workspace/target_app.py').write_text('app = None')
""")
        stop = workspace.stop_and_export(RunPolicy())
        assert stop["target_app.py"] == b"app = None"
        with pytest.raises(RuntimeError):
            workspace.exec("true")
    resources = _run(workspace.docker, "volume", "ls", "--format", "{{.Name}}")
    assert workspace.volume.encode() not in resources
