#!/usr/bin/env bash
# Генерирует самоподписанный TLS-сертификат в ./ssl для первого запуска.
#
# Использование:
#   scripts/tls_selfsigned.sh localhost          # разработка/тест
#   scripts/tls_selfsigned.sh app.example.com    # боевой домен (самоподписанный!)
#
# Для боевого сертификата используйте certbot (webroot ./certbot):
#   certbot certonly --webroot -w ./certbot -d app.example.com
# и положите fullchain.pem/privkey.pem в ./ssl/.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
DOMAIN="${1:-localhost}"
SSL_DIR="$ROOT_DIR/ssl"

mkdir -p "$SSL_DIR"

if [[ -f "$SSL_DIR/fullchain.pem" && -f "$SSL_DIR/privkey.pem" && "${FORCE:-}" != "1" ]]; then
    echo "Сертификаты уже есть в $SSL_DIR (перезапуск: FORCE=1 $0 $DOMAIN)"
    exit 0
fi

echo "== Самоподписанный сертификат для $DOMAIN =="
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$SSL_DIR/privkey.pem" \
    -out "$SSL_DIR/fullchain.pem" \
    -subj "/CN=$DOMAIN" \
    -addext "subjectAltName=DNS:$DOMAIN,DNS:localhost,IP:127.0.0.1" \
    2>/dev/null

chmod 600 "$SSL_DIR/privkey.pem"
echo "Готово: $SSL_DIR/fullchain.pem, $SSL_DIR/privkey.pem"
echo "ВНИМАНИЕ: сертификат самоподписанный — браузер будет предупреждать."
