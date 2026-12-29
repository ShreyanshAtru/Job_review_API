#!/bin/sh
set -eu

# Static files are already pre-collected during `docker build` (see Dockerfile).
# Migrations run only when RUN_MIGRATIONS_ON_START=true (default true for safety).
# Once your schema is live, set RUN_MIGRATIONS_ON_START=false in Render for faster cold starts,
# and flip it back to true only on deploys that include new migrations.
if [ "${RUN_MIGRATIONS_ON_START:-true}" = "true" ]; then
  echo "[render-free] Running Django migrations (--skip-checks)..."
  python manage.py migrate --noinput --skip-checks

  echo "[render-free] Running FastAPI Alembic migrations..."
  alembic upgrade head
else
  echo "[render-free] Skipping migrations (RUN_MIGRATIONS_ON_START=false)."
fi

cleanup() {
  echo "[render-free] Stopping background processes..."
  kill "${CELERY_PID:-}" "${API_PID:-}" 2>/dev/null || true
}
trap cleanup TERM INT EXIT

# Start Celery and internal FastAPI in parallel to cut cold-start wait time.
echo "[render-free] Starting Celery worker (concurrency=1, low-RAM flags)..."
celery -A talent_api.tasks.celery_app:celery_app worker \
  --loglevel=INFO \
  --concurrency=1 \
  --without-gossip \
  --without-mingle \
  --without-heartbeat &
CELERY_PID=$!

echo "[render-free] Starting internal FastAPI service on 127.0.0.1:8001..."
uvicorn talent_api.main:app --host 127.0.0.1 --port 8001 &
API_PID=$!

echo "[render-free] Waiting for FastAPI health check..."
python -c '
import time, urllib.request
for _ in range(50):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8001/health/live", timeout=1) as resp:
            if resp.status == 200:
                print("[render-free] FastAPI is ready.")
                break
    except Exception:
        time.sleep(0.2)
'

echo "[render-free] Starting Django ASGI web server on 0.0.0.0:${PORT:-10000}..."
uvicorn config.asgi:application --host 0.0.0.0 --port "${PORT:-10000}"
