#!/usr/bin/env bash
# Run the FinAlly Playwright E2E suite against a fresh, throwaway app container.
#
#   test/run-e2e.sh [playwright args...]     e.g.  test/run-e2e.sh --project=api
#
# Steps: build the image, start a container with LLM_MOCK=true,
# MARKET_DATA_PROVIDER=simulator, SIMULATOR_LIVE_SEEDS=false and no named
# volume (fresh database every run), wait for /api/health, run the tests,
# then remove the container (and its anonymous volumes) whatever the result.
#
# Environment overrides:
#   E2E_PORT     host port to publish (default 8000)
#   E2E_IMAGE    image tag to build/use (default finally-e2e)
#   SKIP_BUILD=1 reuse an existing image instead of rebuilding
#   DOCKER       docker binary (default: docker, or docker.exe under WSL)
#   NPX          npx binary (default: npx)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

PORT="${E2E_PORT:-8000}"
IMAGE="${E2E_IMAGE:-finally-e2e}"
CONTAINER="finally-e2e"
BASE_URL="http://localhost:${PORT}"

if [[ -z "${DOCKER:-}" ]]; then
  if command -v docker >/dev/null 2>&1 && docker version >/dev/null 2>&1; then
    DOCKER=docker
  elif command -v docker.exe >/dev/null 2>&1; then
    DOCKER=docker.exe
  else
    echo "error: docker not found (set DOCKER=/path/to/docker)" >&2
    exit 1
  fi
fi
NPX="${NPX:-npx}"

cleanup() {
  echo "==> Removing test container"
  "$DOCKER" rm -fv "$CONTAINER" >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [[ "${SKIP_BUILD:-0}" != "1" ]]; then
  echo "==> Building image $IMAGE"
  # docker.exe (Windows) needs a Windows path for the build context under WSL.
  CONTEXT="$REPO_ROOT"
  if [[ "$DOCKER" == *.exe ]] && command -v wslpath >/dev/null 2>&1; then
    CONTEXT="$(wslpath -w "$REPO_ROOT")"
  fi
  "$DOCKER" build -t "$IMAGE" "$CONTEXT"
fi

"$DOCKER" rm -fv "$CONTAINER" >/dev/null 2>&1 || true

echo "==> Starting fresh test container on port $PORT"
"$DOCKER" run -d --name "$CONTAINER" \
  -p "${PORT}:8000" \
  -e LLM_MOCK=true \
  -e MARKET_DATA_PROVIDER=simulator \
  -e SIMULATOR_LIVE_SEEDS=false \
  -e OPENROUTER_API_KEY= \
  "$IMAGE" >/dev/null

echo "==> Waiting for $BASE_URL/api/health"
for i in $(seq 1 90); do
  if curl -fsS "$BASE_URL/api/health" >/dev/null 2>&1; then
    echo "    healthy after ${i}s"
    break
  fi
  if [[ "$("$DOCKER" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" != "true" ]]; then
    echo "error: container exited; logs:" >&2
    "$DOCKER" logs "$CONTAINER" >&2 || true
    exit 1
  fi
  if [[ "$i" == 90 ]]; then
    echo "error: app not healthy after 90s; logs:" >&2
    "$DOCKER" logs "$CONTAINER" >&2 || true
    exit 1
  fi
  sleep 1
done

echo "==> Running Playwright"
cd "$SCRIPT_DIR"
if [[ ! -d node_modules ]]; then
  npm ci || npm install
fi
set +e
BASE_URL="$BASE_URL" "$NPX" playwright test "$@"
STATUS=$?
set -e

if [[ $STATUS -ne 0 ]]; then
  echo "==> Tests failed; last container logs:"
  "$DOCKER" logs --tail 80 "$CONTAINER" 2>&1 || true
fi
exit $STATUS
