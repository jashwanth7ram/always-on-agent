#!/usr/bin/env bash
# The full run always uses the disposable database from tests/conftest.py.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src" APP_ENV=testing CHAT_MODE=mock
mkdir -p data/evaluations
uv run --locked pytest -q tests/unit --junitxml=data/evaluations/unit.xml
if [[ "${1:-}" != --offline ]]; then
  uv run --locked pytest -q tests/integration --junitxml=data/evaluations/postgres.xml
fi
