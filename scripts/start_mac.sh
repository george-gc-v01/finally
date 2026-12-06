#!/usr/bin/env bash
# Build and start the FinAlly container, then open the app in the browser.
# Safe to run repeatedly: it always rebuilds (fast with layer caching) and
# replaces any existing "finally" container. Data persists in the
# "finally-data" volume.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DOCKER="${DOCKER:-docker}"
IMAGE_NAME="${IMAGE_NAME:-finally}"
CONTAINER_NAME="${CONTAINER_NAME:-finally}"
VOLUME_NAME="${VOLUME_NAME:-finally-data}"
PORT="${PORT:-8000}"
URL="http://localhost:${PORT}"

if ! "$DOCKER" info >/dev/null 2>&1; then
    echo "Error: Docker is not running or not installed. Start Docker and try again." >&2
    exit 1
fi

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Warning: .env not found - created it from .env.example." >&2
    echo "         Set OPENROUTER_API_KEY in .env to enable AI chat." >&2
fi

echo "Building image '${IMAGE_NAME}'..."
"$DOCKER" build -t "$IMAGE_NAME" .

if [ -n "$("$DOCKER" ps -aq --filter "name=^/${CONTAINER_NAME}$")" ]; then
    echo "Removing existing container '${CONTAINER_NAME}'..."
    "$DOCKER" rm -f "$CONTAINER_NAME" >/dev/null
fi

echo "Starting container '${CONTAINER_NAME}'..."
"$DOCKER" run -d \
    --name "$CONTAINER_NAME" \
    -v "${VOLUME_NAME}:/app/db" \
    -p "${PORT}:8000" \
    --env-file .env \
    "$IMAGE_NAME" >/dev/null

echo -n "Waiting for the app to become healthy"
healthy=false
for _ in $(seq 1 60); do
    if curl -fsS "${URL}/api/health" >/dev/null 2>&1; then
        healthy=true
        break
    fi
    if [ -z "$("$DOCKER" ps -q --filter "name=^/${CONTAINER_NAME}$")" ]; then
        break   # container exited
    fi
    echo -n "."
    sleep 1
done
echo

if [ "$healthy" != true ]; then
    echo "Error: the app did not become healthy. Recent container logs:" >&2
    "$DOCKER" logs --tail 50 "$CONTAINER_NAME" >&2 || true
    exit 1
fi

echo "FinAlly is running at ${URL}"

case "$(uname -s)" in
    Darwin) open "$URL" >/dev/null 2>&1 || true ;;
    Linux)
        if command -v xdg-open >/dev/null 2>&1; then
            xdg-open "$URL" >/dev/null 2>&1 || true
        elif command -v wslview >/dev/null 2>&1; then
            wslview "$URL" >/dev/null 2>&1 || true
        fi
        ;;
esac
