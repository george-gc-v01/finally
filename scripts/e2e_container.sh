#!/usr/bin/env bash
# Start/stop a throwaway FinAlly container for Playwright E2E runs (PLAN.md §12).
#
#   scripts/e2e_container.sh start   # build, start fresh, wait for /api/health
#   scripts/e2e_container.sh stop    # remove the container (and its anonymous DB volume)
#
# The container is named "finally-e2e" so it never clashes with the user's
# "finally" container. It uses LLM_MOCK=true, the simulator without live seeds
# (no network needed) and an anonymous volume for /app/db, so every start gets
# a fresh database. No .env file is used.
#
# Environment overrides: E2E_PORT (default 8000), E2E_CONTAINER (finally-e2e),
# IMAGE_NAME (finally), SKIP_BUILD=1 to reuse an existing image, DOCKER.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DOCKER="${DOCKER:-docker}"
IMAGE_NAME="${IMAGE_NAME:-finally}"
CONTAINER_NAME="${E2E_CONTAINER:-finally-e2e}"
PORT="${E2E_PORT:-8000}"
URL="http://localhost:${PORT}"

remove_container() {
    if [ -n "$("$DOCKER" ps -aq --filter "name=^/${CONTAINER_NAME}$")" ]; then
        # -v also removes the anonymous /app/db volume
        "$DOCKER" rm -f -v "$CONTAINER_NAME" >/dev/null
    fi
}

case "${1:-}" in
    start)
        if [ "${SKIP_BUILD:-0}" != "1" ]; then
            echo "Building image '${IMAGE_NAME}'..."
            "$DOCKER" build -t "$IMAGE_NAME" .
        fi
        remove_container
        echo "Starting '${CONTAINER_NAME}' on port ${PORT}..."
        "$DOCKER" run -d \
            --name "$CONTAINER_NAME" \
            -p "${PORT}:8000" \
            -e LLM_MOCK=true \
            -e MARKET_DATA_PROVIDER=simulator \
            -e SIMULATOR_LIVE_SEEDS=false \
            -e OPENROUTER_API_KEY= \
            "$IMAGE_NAME" >/dev/null
        for _ in $(seq 1 60); do
            if curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
                echo "E2E app ready at ${URL}"
                exit 0
            fi
            if [ -z "$("$DOCKER" ps -q --filter "name=^/${CONTAINER_NAME}$")" ]; then
                break
            fi
            sleep 1
        done
        echo "Error: E2E container did not become healthy. Logs:" >&2
        "$DOCKER" logs --tail 50 "$CONTAINER_NAME" >&2 || true
        exit 1
        ;;
    stop)
        remove_container
        echo "Removed '${CONTAINER_NAME}'."
        ;;
    *)
        echo "Usage: $0 start|stop" >&2
        exit 2
        ;;
esac
