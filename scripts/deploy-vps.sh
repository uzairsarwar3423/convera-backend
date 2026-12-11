#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

ENV_FILE="${1:-$ROOT_DIR/.env.prod}"
COMPOSE_FILE="$ROOT_DIR/infrastructure/docker-compose.prod.yml"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Missing env file: $ENV_FILE"
  echo "Copy infrastructure/.env.prod.example to .env.prod and fill in your values."
  exit 1
fi

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" pull
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d --remove-orphans

NEST_CHECK_PORT="${NEST_PORT:-3023}"
PYTHON_CHECK_PORT="${PYTHON_PORT:-8087}"

echo "Waiting for health checks on Nest :$NEST_CHECK_PORT and Python :$PYTHON_CHECK_PORT..."
for _ in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${NEST_CHECK_PORT}/api/v1/health" >/dev/null && \
     curl -fsS "http://127.0.0.1:${PYTHON_CHECK_PORT}/health" >/dev/null; then
    echo "Deploy succeeded!"
    docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" ps
    exit 0
  fi
  sleep 2
done

echo "Health checks timed out:"
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" logs --tail=50
exit 1
