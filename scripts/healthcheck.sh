#!/usr/bin/env bash
# Проверка работоспособности сервисов DataTap.
#
# Проверяет: PostgreSQL, Redis (если настроен), схему Alembic и — при
# заданном HEALTH_URL — HTTP-эндпоинт backend.
#
# Использование:
#   scripts/healthcheck.sh
#   HEALTH_URL=http://127.0.0.1:8000/health scripts/healthcheck.sh
#
# Код возврата: 0 — всё в порядке, 1 — есть проблемы.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
ENV_FILE="$ROOT_DIR/.env"
FAILED=0

get_var() {
    [[ -f "$ENV_FILE" ]] && grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true
}

DB_USER="$(get_var POSTGRES_USER)"
DB_NAME="$(get_var POSTGRES_DB)"
DB_HOST="$(get_var POSTGRES_HOST)"
DB_PORT="$(get_var POSTGRES_PORT)"
REDIS_URL="$(get_var REDIS_URL)"
: "${DB_HOST:=127.0.0.1}"
: "${DB_PORT:=5432}"
export PGPASSWORD="$(get_var POSTGRES_PASSWORD)"

ok()   { echo "  [OK]   $1"; }
bad()  { echo "  [FAIL] $1"; FAILED=1; }

echo "== PostgreSQL =="
if pg_isready -h "$DB_HOST" -p "$DB_PORT" -q; then
    ok "принимает соединения ($DB_HOST:$DB_PORT)"
else
    bad "недоступен ($DB_HOST:$DB_PORT)"
fi

if [[ -n "${DB_NAME:-}" ]] && pg_isready -h "$DB_HOST" -p "$DB_PORT" -d "$DB_NAME" -q; then
    TABLES="$(psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -tAc \
        "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'" 2>/dev/null)"
    if [[ "${TABLES:-0}" -gt 0 ]]; then
        ok "схема БД: $TABLES таблиц"
    else
        bad "схема пуста — выполните scripts/migrate.sh"
    fi
fi

echo "== Alembic =="
if [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
    CURRENT="$(cd "$ROOT_DIR/backend" && "$ROOT_DIR/.venv/bin/python" -m alembic current 2>/dev/null | tail -1)"
    if [[ -n "$CURRENT" ]]; then
        ok "версия: $CURRENT"
    else
        bad "версия схемы не определена"
    fi
else
    bad ".venv не найден"
fi

echo "== Redis =="
if [[ -n "${REDIS_URL:-}" ]]; then
    if command -v redis-cli >/dev/null 2>&1; then
        if redis-cli -u "$REDIS_URL" ping 2>/dev/null | grep -q PONG; then
            ok "отвечает PONG"
        else
            bad "не отвечает ($REDIS_URL)"
        fi
    else
        echo "  [SKIP] redis-cli не установлен"
    fi
else
    echo "  [SKIP] REDIS_URL не задан"
fi

echo "== Backend HTTP =="
if [[ -n "${HEALTH_URL:-}" ]]; then
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$HEALTH_URL" || echo 000)"
    if [[ "$CODE" == "200" ]]; then
        ok "$HEALTH_URL -> $CODE"
    else
        bad "$HEALTH_URL -> $CODE"
    fi
else
    echo "  [SKIP] HEALTH_URL не задан"
fi

echo
if [[ "$FAILED" -eq 0 ]]; then
    echo "ИТОГ: все проверки пройдены."
else
    echo "ИТОГ: есть проблемы (см. [FAIL] выше)."
fi
exit "$FAILED"
