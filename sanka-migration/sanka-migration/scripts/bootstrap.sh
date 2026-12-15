#!/usr/bin/env bash
set -euo pipefail
if [[ $# -lt 2 || $# -gt 3 || ! "$1" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo 'Usage: bash bootstrap.sh <upstream-commit-sha> <new-destination> [--microsoft-feed]' >&2
  exit 2
fi
revision="$1"
destination="$2"
feed="${3:-}"
if [[ -n "$feed" && "$feed" != '--microsoft-feed' ]]; then
  echo 'Unknown option' >&2; exit 2
fi
if [[ -e "$destination" || -L "$destination" ]]; then
  echo 'Destination exists; use a fresh directory.' >&2; exit 2
fi
for tool in git uv docker; do command -v "$tool" >/dev/null; done
docker info --format '{{.OSType}}' | grep -qx linux
mkdir -p "$(dirname "$destination")"
git clone https://github.com/sankaHQ/bench.git "$destination"
cd "$destination"
git checkout --detach "$revision"
[[ "$(git rev-parse HEAD)" == "${revision,,}" ]]
export UV_LINK_MODE=copy
unset UV_DEFAULT_INDEX UV_INDEX_URL
if [[ "$feed" == '--microsoft-feed' ]]; then
  if grep -Eq '^[[:space:]]*\[\[tool\.uv\.index\]\]' pyproject.toml; then
    echo 'Existing project indexes require review.' >&2; exit 2
  fi
  cat >> pyproject.toml <<'TOML'

[[tool.uv.index]]
name = "microsoft"
url = "https://packagefeedproxy.microsoft.io/pypi/simple"
default = true
TOML
  uv lock --python 3.12
  uv run --no-project --python 3.12 python - <<'PY'
import subprocess, tomllib
from pathlib import Path
old = tomllib.loads(subprocess.check_output(['git','show','HEAD:uv.lock'], text=True))
new = tomllib.loads(Path('uv.lock').read_text())
def versions(lock):
    return sorted((p['name'], p['version']) for p in lock['package'])
if versions(old) != versions(new):
    raise SystemExit('Package name/version set changed; review before proceeding.')
text = Path('uv.lock').read_text()
if 'files.pythonhosted.org' in text or 'packagefeedproxy.microsoft.io' not in text:
    raise SystemExit('Unexpected lockfile sources; review.')
print('Locked package versions preserved; Microsoft feed recorded.')
PY
fi
uv sync --frozen --python 3.12 --extra fixture --group dev
uv run --frozen sanka-bench validate
mkdir -p reports
git rev-parse HEAD > reports/upstream-revision.txt
git diff -- pyproject.toml uv.lock > reports/environment.patch
uv --version > reports/uv-version.txt
docker version > reports/docker-version.txt
uv run --frozen sanka-bench evaluate \
  --task tasks/drf-fastapi/drf-fastapi-001 \
  --candidate baselines/drf-fastapi-001/native-reference \
  --output reports/docker-reference.json 2>&1 | tee reports/docker-reference.log
grep -Fq 'status=passed fully_migrated=true' reports/docker-reference.log
test -s reports/docker-reference.json
echo 'Reference passed; inspect reports/docker-reference.json and retain evidence.'
