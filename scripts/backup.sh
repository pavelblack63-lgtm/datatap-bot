#!/usr/bin/env bash
# Создаёт резервную копию PostgreSQL (pg_dump, формат custom).
#
# Использование:
#   scripts/backup.sh                 # в $BACKUP_DIR из .env или ./backups
#   scripts/backup.sh /path/to/dir
#
# Ретеншн: удаляются бэкапы старше BACKUP_KEEP_DAYS (по умолчанию 14).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$ROOT_DIR/.env"

if [[ ! -f "$ENV_FILE" ]]; then
    echo "ОШИБКА: нет $ENV_FILE" >&2
    exit 1
fi

# Читаем только нужные переменные, не выполняя файл как скрипт.
get_var() {
    # Опциональные переменные (BACKUP_DIR и т.п.) могут отсутствовать в .env:
    # grep вернул бы 1 и set -e убил бы скрипт молча.
    grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true
}

DB_USER="$(get_var POSTGRES_USER)"
DB_NAME="$(get_var POSTGRES_DB)"
DB_HOST="$(get_var POSTGRES_HOST)"
DB_PORT="$(get_var POSTGRES_PORT)"
KEEP_DAYS="$(get_var BACKUP_KEEP_DAYS)"
BACKUP_DIR="${1:-$(get_var BACKUP_DIR)}"

: "${DB_USER:?нет POSTGRES_USER}"
: "${DB_NAME:?нет POSTGRES_DB}"
: "${DB_HOST:=127.0.0.1}"
: "${DB_PORT:=5432}"
: "${KEEP_DAYS:=14}"
: "${BACKUP_DIR:=$ROOT_DIR/backups}"

export PGPASSWORD="$(get_var POSTGRES_PASSWORD)"

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$BACKUP_DIR/${DB_NAME}_${STAMP}.dump"

echo "== pg_dump $DB_NAME@$DB_HOST:$DB_PORT =="
pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
    --format=custom --no-owner --no-privileges -f "$OUT"

SIZE="$(du -h "$OUT" | cut -f1)"
echo "Бэкап создан: $OUT ($SIZE)"

echo "== Ретеншн: $KEEP_DAYS дней =="
find "$BACKUP_DIR" -name "${DB_NAME}_*.dump" -mtime +"$KEEP_DAYS" -delete -print || true

echo "Готово."
