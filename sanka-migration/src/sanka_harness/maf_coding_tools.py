"""MAF tools backed exclusively by the existing isolated coding workspace."""
from __future__ import annotations

import json
import subprocess

from agent_framework import tool

from .contracts import TARGET_NAME
from .development import verify_development

OUTPUT_BYTES = 16_384
COMMAND_BYTES = 16_384

# Capture to bounded container scratch, never to an unbounded host pipe.
_COMMAND = """
import json, os, re, resource, signal, subprocess, sys, tempfile
from pathlib import Path
resource.setrlimit(resource.RLIMIT_FSIZE, (262144, 262144))
with tempfile.TemporaryFile(dir='/tmp') as output:
    proc = subprocess.Popen(['/bin/sh', '-c', sys.argv[1]], stdin=subprocess.DEVNULL,
                            stdout=output, stderr=output, start_new_session=True)
    timed_out = False
    try:
        proc.wait(timeout=float(sys.argv[2]))
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    output.seek(0)
    limit = int(sys.argv[3])
    data = output.read(limit + 1)
    target = any(re.fullmatch(sys.argv[4], p.name) and not p.is_symlink()
                 and p.is_file() and p.stat().st_size for p in Path.cwd().glob('target_*.py'))
    print(json.dumps({'exit_code': proc.returncode, 'timed_out': timed_out,
                      'output': data[:limit].decode('utf-8', 'replace'),
                      'truncated': len(data) > limit, 'target_present': target}))
"""

_LIST = """
import re, sys
from pathlib import Path
names = {name for name in sys.argv[2:] if Path(name).is_file()}
names.update(p.name for p in Path.cwd().glob('target_*.py')
             if re.fullmatch(sys.argv[1], p.name) and p.is_file() and not p.is_symlink())
print('\\n'.join(sorted(names)[:64]))
"""

_READ = """
import os, stat, sys
from pathlib import Path
path = Path(sys.argv[1])
if not path.resolve().is_relative_to(Path.cwd()) or path.is_symlink():
    sys.exit(2)
with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as file:
    if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
        sys.exit(2)
    limit = int(sys.argv[4])
    data = file.read(limit + 1)
    if len(data) > limit:
        print('File exceeds the dedicated read limit; use terminal for a bounded line range.')
    else:
        start, lines = int(sys.argv[2]) - 1, int(sys.argv[3])
        sys.stdout.buffer.write(b''.join(data.splitlines(keepends=True)[start:start + lines]))
"""

_WRITE = """
import os, sys
with os.fdopen(os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC |
                       os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), 'wb') as file:
    file.write(sys.stdin.buffer.read())
"""


class CodingTools:
    def __init__(self, workspace, ctx, measure):
        self.workspace, self.ctx, self.measure = workspace, ctx, measure
        self.target_observed = False

    def observe_target(self, operation):
        if not self.target_observed:
            self.target_observed = True
            self.ctx.recorder.event("maf_native.first_target", operation=operation)

    def timeout(self):
        remaining = min(self.ctx.policy.command_seconds, self.ctx.remaining_seconds)
        if remaining <= 1:
            raise TimeoutError("Coding budget exhausted")
        return remaining

    def check(self):
        with self.measure("verification", "migration.test", operation_name="test") as result:
            code = verify_development(self.workspace.exec, timeout=self.timeout())
            result["status"] = "OK" if code == "passed" else "ERROR"
            result["check_code"] = code
            return code

    def register(self):
        @tool
        def list_files() -> str:
            """List the staged source files and current root target files."""
            with self.measure("tool", "migration.tool", operation_name="list"):
                return self.workspace.exec("python", "-IB", "-c", _LIST, TARGET_NAME.pattern,
                                           *self.ctx.tools.source, timeout=self.timeout()).decode("utf-8")

        @tool
        def read_file(path: str, start_line: int = 1, lines: int = 120) -> str:
            """Read up to 120 lines of a source or target file, starting at a 1-based line number."""
            with self.measure("tool", "migration.tool", operation_name="read") as result:
                if (path not in self.ctx.tools.source and not TARGET_NAME.fullmatch(path)) or (
                    not 1 <= start_line <= 1_000_000 or not 1 <= lines <= 120
                ):
                    result["status"] = "DENIED"
                    return "Use a listed source or root target path and a valid line range."
                return self.workspace.exec("python", "-IB", "-c", _READ, path, str(start_line), str(lines),
                                           str(OUTPUT_BYTES), timeout=self.timeout()).decode("utf-8", "replace")

        @tool
        def terminal(command: str) -> str:
            """Run a shell command in /workspace inside the network-disabled sandbox.

            Use ls/find, sed/cat and rg to navigate, read and search. Use Python or
            shell tools for edits to target_*.py only. Use /tmp for scratch. Output
            is capped; request specific line ranges for large files.
            """
            with self.measure("tool", "migration.tool", operation_name="terminal") as result:
                if not command.strip() or "\0" in command or len(command.encode()) > COMMAND_BYTES:
                    result["status"] = "DENIED"
                    return "Command is empty, invalid or exceeds the size limit."
                timeout = self.timeout()
                try:
                    raw = self.workspace.exec("python", "-IB", "-c", _COMMAND, command,
                                              str(timeout - 1), str(OUTPUT_BYTES), TARGET_NAME.pattern, timeout=timeout)
                except subprocess.TimeoutExpired:
                    # The worker may still be running a process: end generation and stop writers.
                    result["status"] = "TIMEOUT"
                    raise TimeoutError("Docker terminal transport timed out") from None
                data = json.loads(raw)
                if data.pop("target_present"):
                    self.observe_target("terminal")
                result["exit_code"] = data["exit_code"]
                result["truncated"] = data["truncated"]
                if data["timed_out"]:
                    result["status"] = "TIMEOUT"
                elif data["exit_code"] != 0:
                    result["status"] = "ERROR"
                return json.dumps(data)

        @tool
        def write_target(path: str, content: str) -> str:
            """Create or replace a root target_*.py file with the supplied UTF-8 content."""
            with self.measure("tool", "migration.tool", operation_name="edit") as result:
                data = content.encode()
                if not TARGET_NAME.fullmatch(path) or len(data) > self.ctx.policy.max_file_bytes:
                    result["status"] = "DENIED"
                    return "Only bounded root target_*.py files can be written."
                try:
                    self.workspace.exec("python", "-IB", "-c", _WRITE, path, data=data, timeout=self.timeout())
                except subprocess.TimeoutExpired:
                    result["status"] = "TIMEOUT"
                    raise TimeoutError("Docker write transport timed out") from None
                if data:
                    self.observe_target("edit")
                return "Target file written."

        @tool
        def development_checks() -> str:
            """Run original source regressions and the public FastAPI runtime compliance smoke check."""
            return self.check()

        return [list_files, read_file, write_target, terminal, development_checks]
