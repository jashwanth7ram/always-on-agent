#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONPATH="$PWD/src"
case "${1:-}" in
  setup) shift; exec uv run --locked python -m assistant.setup "$@" ;;
  start)
    shift
    compose_args=()
    if [[ -f secrets/local.env ]]; then
      compose_args=(--env-file .env --env-file secrets/local.env)
    fi
    docker compose "${compose_args[@]}" up -d --wait postgres
    uv run --locked alembic upgrade head
    exec uv run --locked python -m assistant.cli "$@"
    ;;
  migrate) exec uv run --locked alembic upgrade head ;;
  serve) exec uv run --locked uvicorn assistant.api.main:app --host 127.0.0.1 --port 8000 --no-access-log ;;
  *) exec uv run --locked python -m assistant.cli "$@" ;;
esac
