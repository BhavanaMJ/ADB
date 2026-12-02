#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> [1/6] Backend linting (ruff)..."
cd "${ROOT_DIR}/backend"
.venv/bin/ruff check app worker tests

echo "==> [2/6] Backend type checking (mypy)..."
.venv/bin/mypy app worker

echo "==> [3/6] Backend tests (pytest)..."
.venv/bin/pytest -v

echo "==> [4/6] Frontend linting (eslint)..."
cd "${ROOT_DIR}/frontend"
npm run lint

echo "==> [5/6] Frontend tests (vitest)..."
npm test

echo "==> [6/6] Frontend production build (tsc + vite build)..."
npm run build

echo "==> All verification checks passed."

