#!/usr/bin/env bash
set -uo pipefail

cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"

trap 'bash scripts/netem.sh remove >/dev/null 2>&1 || true' EXIT INT TERM

"$PYTHON" scripts/run_experiments.py "$@"
