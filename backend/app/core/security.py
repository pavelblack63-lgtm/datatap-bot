"""Криптографические примитивы: валидация Telegram initData и токены сессий.

Ключевые гарантии:
* подпись initData проверяется по официальному алгоритму Web Apps;
* сравнение подписей — constant-time (`hmac.compare_digest`);
* в токенах нет секретов, подписанных ключом, известным клиенту;
* refresh-токен хранится в БД только в виде хеша.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import parse_qsl

from app.core.config import get_settings
from app.core.exceptions import Unauthorized, ValidationFailed

TokenType = Literal["access", "refresh"]


# --------------------------------------------------------------------- helpers
def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def constant_time_equals(a: str | bytes, b: str | bytes) -> bool:
    if isinstance(a, str):
        a = a.encode("utf-8")
    if isinstance(b, str):
        b = b.encode("utf-8")
    return hmac.compare_digest(a, b)


def sign(payload: dict[str, Any], secret: str) -> str:
    """Подписывает payload: base64url(json) + '.' + base64url(hmac_sha256)."""
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(mac)}"


def verify_signature(token: str, secret: str) -> dict[str, Any]:
    """Возвращает payload или бросает Unauthorized. Подпись проверяется constant-time."""
    try:
        body, signature = token.rsplit(".", 1)
    except ValueError as err:
        raise Unauthorized("Некорректный формат токена") from err

    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    try:
        received = _b64url_decode(signature)
    except ValueError as err:
        # binascii.Error — подкласс ValueError: битый base64 в подписи.
        raise Unauthorized("Некорректная подпись токена") from err
    if not hmac.compare_digest(expected, received):
        raise Unauthorized("Подпись токена недействительна")

    try:
        payload = json.loads(_b64url_decode(body))
    except (ValueError, TypeError) as err:
        raise Unauthorized("Повреждённое содержимое токена") from err
    if not isinstance(payload, dict):
        raise Unauthorized("Некорректный формат токена")
    return payload


# -------------------------------------------------------------- telegram initData
def build_data_check_string(pairs: list[tuple[str, str]]) -> str:
    """Сортирует пары по ключу и склеивает через '\\n' (спецификация Web Apps)."""
    return "\n".join(f"{k}={v}" for k, v in sorted(pairs, key=lambda item: item[0]))


def validate_telegram_init_data(
    init_data: str,
    *,
    bot_token: str | None = None,
    max_age_seconds: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Проверяет подпись Telegram `initData` и возвращает словарь данных.

    Алгоритм (https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app):
      1. Разобрать query-string, изъять `hash`.
      2. Исключить `hash` и `signature` из строки проверки.
      3. data_check_string = отсортированные пары через перевод строки.
      4. secret_key = HMAC_SHA256(key=b"WebAppData", msg=bot_token)
      5. hash = HMAC_SHA256(key=secret_key, msg=data_check_string) в hex.
      6. Сравнить с полученным `hash` constant-time.

    Бросает ValidationFailed при любой ошибке проверки.
    """
    settings = get_settings()
    token = bot_token or settings.BOT_TOKEN
    if not token:
        raise ValidationFailed("Сервер не настроен для проверки подписи Telegram")
    if not init_data or not isinstance(init_data, str):
        raise ValidationFailed("Отсутствует initData")

    try:
        pairs = parse_qsl(init_data, keep_blank_values=True)
    except ValueError as exc:
        raise ValidationFailed("Не удалось разобрать initData") from exc

    if not pairs:
        raise ValidationFailed("Пустая initData")

    data = dict(pairs)
    received_hash = data.pop("hash", None)
    # `signature` добавлен Telegram для сторонней валидации и не входит в проверку.
    data.pop("signature", None)

    if not received_hash:
        raise ValidationFailed("В initData отсутствует подпись hash")

    data_check_string = build_data_check_string(list(data.items()))
    secret_key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    computed = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed, received_hash.lower()):
        raise ValidationFailed("Подпись initData недействительна")

    # Проверка возраста данных — защита от повторного использования перехваченного initData.
    max_age = max_age_seconds if max_age_seconds is not None else settings.TELEGRAM_AUTH_MAX_AGE_SECONDS
    auth_date_raw = data.get("auth_date")
    if not auth_date_raw:
        raise ValidationFailed("В initData отсутствует auth_date")
    try:
        auth_date = int(auth_date_raw)
    except ValueError as exc:
        raise ValidationFailed("Некорректный auth_date") from exc

    current = now or datetime.now(UTC)
    current_ts = int(current.timestamp())
    if auth_date > current_ts + 60:
        raise ValidationFailed("auth_date из будущего")
    if current_ts - auth_date > max_age:
        raise ValidationFailed("Срок действия авторизации истёк")

    user_raw = data.get("user")
    if not user_raw:
        raise ValidationFailed("В initData отсутствует пользователь")
    try:
        user = json.loads(user_raw)
    except ValueError as exc:
        raise ValidationFailed("Некорректный блок user") from exc
    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise ValidationFailed("Некорректный идентификатор пользователя")

    result: dict[str, Any] = {"user": user, "auth_date": auth_date}
    if "chat" in data:
        try:
            result["chat"] = json.loads(data["chat"])
        except ValueError:
            result["chat"] = None
    if "start_param" in data:
        result["start_param"] = data["start_param"]
    if "signature" in pairs_dict(pairs):
        result["signature"] = data.get("signature")
    return result


def pairs_dict(pairs: list[tuple[str, str]]) -> dict[str, str]:
    return dict(pairs)


# ------------------------------------------------------------------- токены
def _now() -> datetime:
    return datetime.now(UTC)


def create_access_token(*, user_id: int, session_id: str, expires_minutes: int | None = None) -> tuple[str, datetime]:
    settings = get_settings()
    minutes = expires_minutes if expires_minutes is not None else settings.ACCESS_TOKEN_EXPIRE_MINUTES
    expires_at = _now() + timedelta(minutes=minutes)
    token = sign(
        {
            "sub": str(user_id),
            "sid": session_id,
            "typ": "access",
            "iat": int(_now().timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": secrets.token_urlsafe(16),
        },
        settings.SECRET_KEY,
    )
    return token, expires_at


def create_refresh_token(*, user_id: int, session_id: str, expires_days: int | None = None) -> tuple[str, datetime, str]:
    """Возвращает (raw_token, expires_at, token_hash_for_storage)."""
    settings = get_settings()
    days = expires_days if expires_days is not None else settings.REFRESH_TOKEN_EXPIRE_DAYS
    expires_at = _now() + timedelta(days=days)
    jti = secrets.token_urlsafe(24)
    token = sign(
        {
            "sub": str(user_id),
            "sid": session_id,
            "typ": "refresh",
            "jti": jti,
            "iat": int(_now().timestamp()),
            "exp": int(expires_at.timestamp()),
        },
        settings.SECRET_KEY,
    )
    return token, expires_at, hash_refresh_token(jti)


def hash_refresh_token(jti: str) -> str:
    """Хеш refresh-токена для хранения: HMAC ключом, выведенным из SECRET_KEY."""
    settings = get_settings()
    return hmac.new(settings.SECRET_KEY.encode(), jti.encode(), hashlib.sha256).hexdigest()


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    """Проверяет подпись, тип и срок действия токена."""
    payload = verify_signature(token, get_settings().SECRET_KEY)
    if payload.get("typ") != expected_type:
        raise Unauthorized("Недопустимый тип токена")
    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(time.time()):
        raise Unauthorized("Срок действия токена истёк")
    if expected_type == "refresh" and not payload.get("jti"):
        raise Unauthorized("Отсутствует идентификатор токена")
    return payload


def generate_referral_code(length: int = 8) -> str:
    """Генерирует реферальный код без неоднозначных символов (0/O, 1/I/l)."""
    alphabet = "".join(c for c in "ABCDEFGHJKLMNPQRSTUVWXYZ23456789" if c not in "0O1I")
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(length))
        # Простейшая проверка на повторяющиеся подряд символы — удобно читать вслух.
        if not any(code[i] == code[i + 1] for i in range(len(code) - 1)):
            return code


def generate_idempotency_key(prefix: str, *parts: Any) -> str:
    """Строит детерминированный ключ идемпотентности из компонент операции."""
    material = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(material.encode()).hexdigest()[:32]
    return f"{prefix}:{digest}"
