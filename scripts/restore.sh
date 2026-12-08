#!/usr/bin/env bash
# Восстанавливает PostgreSQL из бэкапа, созданного scripts/backup.sh.
#
# ВНИМАНИЕ: целевая БД будет ПЕРЕЗАПИСАНА.
#
# Использование:
#   scripts/restore.sh backups/datatap_20260101T000000Z.dump
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$ROOT_DIR/.env"
DUMP_FILE="${1:-}"

if [[ -z "$DUMP_FILE" || ! -f "$DUMP_FILE" ]]; then
    echo "Использование: $0 <файл.dump>" >&2
    echo "Доступные бэкапы:" >&2
    ls -1 "$ROOT_DIR/backups"/*.dump 2>/dev/null >&2 || echo "  (нет)" >&2
    exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
    echo "ОШИБКА: нет $ENV_FILE" >&2
    exit 1
fi

get_var() {
    # Отсутствующая переменная — пустая строка, а не смерть под set -e.
    grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true
}

DB_USER="$(get_var POSTGRES_USER)"
DB_NAME="$(get_var POSTGRES_DB)"
DB_HOST="$(get_var POSTGRES_HOST)"
DB_PORT="$(get_var POSTGRES_PORT)"

: "${DB_USER:?нет POSTGRES_USER}"
: "${DB_NAME:?нет POSTGRES_DB}"
: "${DB_HOST:=127.0.0.1}"
: "${DB_PORT:=5432}"

export PGPASSWORD="$(get_var POSTGRES_PASSWORD)"

echo "ВНИМАНИЕ: БД $DB_NAME будет перезаписана из $DUMP_FILE"
read -r -p "Продолжить? [y/N] " ANSWER
if [[ "$ANSWER" != "y" && "$ANSWER" != "Y" ]]; then
    echo "Отменено."
    exit 1
fi

echo "== Закрытие активных соединений =="
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 <<SQL
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname = '$DB_NAME' AND pid <> pg_backend_pid();
SQL

echo "== Восстановление =="
pg_restore -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
    --no-owner --no-privileges --clean --if-exists "$DUMP_FILE"

echo "== Проверка =="
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -tAc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';"

echo "Восстановление завершено."
