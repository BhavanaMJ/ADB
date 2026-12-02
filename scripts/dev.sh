#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_PID=""
FRONTEND_PID=""

cleanup() {
  echo ""
  echo "==> Stopping development servers..."
  if [[ -n "${BACKEND_PID}" ]] && kill -0 "${BACKEND_PID}" 2>/dev/null; then
    kill "${BACKEND_PID}" 2>/dev/null || true
  fi
  if [[ -n "${FRONTEND_PID}" ]] && kill -0 "${FRONTEND_PID}" 2>/dev/null; then
    kill "${FRONTEND_PID}" 2>/dev/null || true
  fi
}

trap cleanup EXIT INT TERM

echo "==> Starting FastAPI backend on http://127.0.0.1:8000 ..."
cd "${ROOT_DIR}/backend"
"${ROOT_DIR}/backend/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port 8000 --reload &
BACKEND_PID=$!

echo "==> Starting Vite frontend on http://127.0.0.1:5173 ..."
cd "${ROOT_DIR}/frontend"
npm run dev &
FRONTEND_PID=$!

wait "${BACKEND_PID}" "${FRONTEND_PID}"

