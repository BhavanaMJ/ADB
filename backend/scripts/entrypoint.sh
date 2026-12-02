#!/usr/bin/env bash
set -euo pipefail

if [ "${DATABASE_PROVIDER:-sqlite}" = "postgresql" ] && [ -n "${DATABASE_URL:-}" ]; then
    python - <<'PY'
import os, sys, time
from sqlalchemy import create_engine, text
from app.database.session import normalize_database_url

url = normalize_database_url(os.environ["DATABASE_URL"])
deadline = time.monotonic() + float(os.environ.get("WAIT_FOR_DB_SECONDS", "30"))
while True:
    try:
        eng = create_engine(url)
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        break
    except Exception as exc:
        if time.monotonic() >= deadline:
            print(f"Timed out waiting for PostgreSQL: {exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(1.0)
PY
fi

if [ "${RATE_LIMIT_ENABLED:-true}" = "true" ] && [ "${RATE_LIMIT_BACKEND:-memory}" = "redis" ] && [ -n "${REDIS_URL:-}" ]; then
    python - <<'PY'
import os, sys, time
import redis

url = os.environ["REDIS_URL"]
deadline = time.monotonic() + float(os.environ.get("WAIT_FOR_REDIS_SECONDS", "30"))
while True:
    try:
        client = redis.Redis.from_url(url)
        client.ping()
        client.close()
        break
    except Exception as exc:
        if time.monotonic() >= deadline:
            print(f"Timed out waiting for Redis: {exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(1.0)
PY
fi

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
    echo "Running Alembic database migrations..."
    alembic upgrade head
fi

exec "$@"
