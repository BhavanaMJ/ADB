#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> Setting up ADB development environment..."

if [[ ! -f "${ROOT_DIR}/.env" && -f "${ROOT_DIR}/.env.example" ]]; then
  cp "${ROOT_DIR}/.env.example" "${ROOT_DIR}/.env"
  echo "Created .env from .env.example"
fi

echo "==> Setting up Python backend virtual environment..."
if [[ ! -d "${ROOT_DIR}/backend/.venv" ]]; then
  if python3 -m venv "${ROOT_DIR}/backend/.venv" 2>/dev/null; then
    true
  else
    rm -rf "${ROOT_DIR}/backend/.venv"
    python3 -m virtualenv "${ROOT_DIR}/backend/.venv"
  fi
fi

"${ROOT_DIR}/backend/.venv/bin/pip" install --upgrade pip
"${ROOT_DIR}/backend/.venv/bin/pip" install -e "${ROOT_DIR}/backend[dev]"

echo "==> Installing frontend dependencies..."
cd "${ROOT_DIR}/frontend"
npm install

echo "==> Setup complete."

