#!/usr/bin/env bash
# Stop and remove the FinAlly container. The "finally-data" volume is kept,
# so your portfolio persists. Safe to run when nothing is running.
set -euo pipefail

DOCKER="${DOCKER:-docker}"
CONTAINER_NAME="${CONTAINER_NAME:-finally}"

if [ -n "$("$DOCKER" ps -aq --filter "name=^/${CONTAINER_NAME}$")" ]; then
    "$DOCKER" rm -f "$CONTAINER_NAME" >/dev/null
    echo "Stopped and removed container '${CONTAINER_NAME}'. Data volume kept."
else
    echo "Container '${CONTAINER_NAME}' is not running."
fi
