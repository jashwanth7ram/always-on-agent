#!/usr/bin/env bash
# Build and exercise a separate Compose project with a new database and random ports.
set -euo pipefail
cd "$(dirname "$0")/.."
name="assistant-check-$(openssl rand -hex 8)"
export ASSISTANT_IMAGE="$name-api:check"
export POSTGRES_PASSWORD POSTGRES_DB=assistant_check POSTGRES_USER=check_owner
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export POSTGRES_PORT=0 API_PORT=0
overlay=$(mktemp)
printf 'services:\n  postgres:\n    container_name: %s-postgres\n' "$name" > "$overlay"
compose() {
  docker compose --env-file /dev/null -p "$name" -f compose.yaml -f compose.api.yaml -f "$overlay" "$@"
}
cleanup() {
  compose down --volumes --rmi local
  docker image rm "$ASSISTANT_IMAGE" >/dev/null 2>&1 || true
  rm -f "$overlay"
}
trap cleanup EXIT
compose build api
compose up --wait postgres

# Only exercise downgrades in this disposable Compose project.
test_sql() {
  compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$1"
}
check_owner_survived() {
  test_sql "SELECT count(*) FROM owners WHERE name = 'Migration test'" | grep -qx 1
}
compose run --rm --no-deps api alembic upgrade 35b1c205c969
test_sql "INSERT INTO owners (id, name) VALUES (gen_random_uuid(), 'Migration test')"
compose run --rm --no-deps api alembic upgrade ccf854e991da
check_owner_survived
compose run --rm --no-deps api alembic downgrade 35b1c205c969
check_owner_survived
compose run --rm --no-deps api alembic upgrade head
check_owner_survived
compose run --rm --no-deps api alembic check
compose up --no-build --wait api
address=$(compose port api 8000)
curl --fail --silent --show-error "http://$address/health"
echo
curl --fail --silent --show-error "http://$address/ready"
echo
compose stop api
compose logs --no-log-prefix api
