#!/usr/bin/env python3
"""Генерирует криптостойкие секреты для `.env`.

Использование:
    python scripts/generate_secrets.py

Выводит готовые строки SECRET_KEY и REFRESH_TOKEN_SALT.
Секреты никогда не записываются в Git — только в локальный `.env`.
"""

from __future__ import annotations

import secrets
import sys

LENGTH = 48


def generate(nbytes: int = LENGTH) -> str:
    """URL-safe случайная строка длиной не менее 32 символов."""
    return secrets.token_urlsafe(nbytes)


def main() -> int:
    secret_key = generate()
    salt = generate()

    if len(secret_key) < 32 or len(salt) < 32:
        print("Ошибка: секреты короче 32 символов", file=sys.stderr)
        return 1

    print("# Скопируйте в ваш .env (не коммитьте!):")
    print(f"SECRET_KEY={secret_key}")
    print(f"REFRESH_TOKEN_SALT={salt}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
