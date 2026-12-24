#!/usr/bin/env bash
# Create or update the Python environment for tests and benchmarks, outside the repo.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
command -v uv >/dev/null || die "uv is required"
lock="$ROOT/router/requirements-dev.txt"
stamp="$CACHE/venv/.lock-hash"
want="$(sha256sum "$lock" | cut -d' ' -f1)"
[[ "$(cat "$stamp" 2>/dev/null)" == "$want" ]] && exit
[[ -d "$CACHE/venv" ]] || uv venv --quiet --python 3.14 "$CACHE/venv"
VIRTUAL_ENV="$CACHE/venv" uv pip sync --quiet --require-hashes "$lock"
echo "$want" >"$stamp"
