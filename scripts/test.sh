#!/usr/bin/env bash
# Прогоняет тесты backend (нужен запущенный PostgreSQL и тестовая БД).
# Дополнительные аргументы передаются pytest:
#   scripts/test.sh -k economy -x
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
BACKEND_DIR="$ROOT_DIR/backend"
VENV_PYTHON="$ROOT_DIR/.venv/bin/python"

if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "ОШИБКА: не найден .venv ($VENV_PYTHON)" >&2
    exit 1
fi

cd "$BACKEND_DIR"
exec "$VENV_PYTHON" -m pytest "$@"
