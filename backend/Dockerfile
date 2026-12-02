# syntax=docker/dockerfile:1
FROM python:3.10-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml /build/pyproject.toml
COPY backend/app /build/app
COPY backend/worker /build/worker

ARG INSTALL_EXTRAS=""
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && if [ -n "$INSTALL_EXTRAS" ]; then \
         /opt/venv/bin/pip install ".[$INSTALL_EXTRAS]"; \
       else \
         /opt/venv/bin/pip install .; \
       fi

FROM python:3.10-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    ADB_WORKSPACE_ROOT="/workspace" \
    BACKEND_HOST="0.0.0.0" \
    BACKEND_PORT="8000" \
    RUN_MIGRATIONS="false"

RUN groupadd --system --gid 10001 adb \
    && useradd --system --uid 10001 --gid adb --create-home adb

WORKDIR /workspace/backend

COPY --from=builder /opt/venv /opt/venv
COPY backend/alembic.ini /workspace/backend/alembic.ini
COPY backend/app /workspace/backend/app
COPY backend/worker /workspace/backend/worker
COPY backend/scripts/entrypoint.sh /usr/local/bin/adb-entrypoint.sh
COPY prompts /workspace/prompts
COPY schemas /workspace/schemas
COPY dataset_templates /workspace/dataset_templates

RUN mkdir -p /workspace/projects \
    && chmod +x /usr/local/bin/adb-entrypoint.sh \
    && chown -R adb:adb /workspace

USER adb

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

ENTRYPOINT ["/usr/local/bin/adb-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
