# syntax=docker/dockerfile:1
#
# FinAlly - single-container image (PLAN.md §11)
#   Stage 1: build the Next.js static export (frontend/out)
#   Stage 2: Python 3.12 + uv runtime serving FastAPI and the static files on :8000
#
# Build:  docker build -t finally .
# Run:    docker run -v finally-data:/app/db -p 8000:8000 --env-file .env finally

# ---------------------------------------------------------------------------
# Stage 1 - frontend build
# ---------------------------------------------------------------------------
FROM node:20-slim AS frontend

WORKDIR /frontend
ENV NEXT_TELEMETRY_DISABLED=1

# Dependency layer: re-runs only when the manifests change.
COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; \
    else npm install --no-audit --no-fund; fi

# Source layer + static export (output: 'export' -> out/)
COPY frontend/ ./
RUN npm run build && test -f out/index.html

# ---------------------------------------------------------------------------
# Stage 2 - Python runtime
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:${PATH}" \
    DB_PATH=/app/db/finally.db

WORKDIR /app

# Dependency layer: install third-party packages from the lockfile only.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Application layer: backend package, then install the project itself.
COPY backend/ ./
RUN uv sync --frozen --no-dev

# Frontend static export, served by FastAPI from /app/static.
COPY --from=frontend /frontend/out ./static

# Non-root user; /app/db is the named-volume mount point (a new volume
# inherits this directory's ownership).
RUN useradd --system --uid 1000 --home-dir /app finally \
    && mkdir -p /app/db \
    && chown -R finally:finally /app/db
USER finally

EXPOSE 8000
VOLUME ["/app/db"]

HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
