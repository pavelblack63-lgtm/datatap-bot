#!/usr/bin/env bash
# Применяет миграции Alembic к БД из настроек backend.
# Управляемый процесс: перед применением выводится текущая и целевая версии.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
BACKEND_DIR="$ROOT_DIR/backend"
VENV_PYTHON="$ROOT_DIR/.venv/bin/python"

if [[ ! -x "$VENV_PYTHON" ]]; then
    echo "ОШИБКА: не найден .venv ($VENV_PYTHON). Создайте его: python -m venv .venv" >&2
    exit 1
fi

cd "$BACKEND_DIR"

echo "== Текущая версия схемы =="
"$VENV_PYTHON" -m alembic current || true

echo "== Целевая версия =="
"$VENV_PYTHON" -m alembic heads

echo "== Применение миграций =="
"$VENV_PYTHON" -m alembic upgrade head

echo "== Итоговая версия =="
"$VENV_PYTHON" -m alembic current
