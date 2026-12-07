"""Зависимости FastAPI: сессия БД, авторизация, лимиты частоты."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.middleware import client_ip
from app.core.config import get_settings
from app.core.exceptions import Forbidden, RateLimited, Unauthorized
from app.core.ratelimit import RateLimiter
from app.database.models import User, UserSession
from app.database.session import get_session
from app.services.auth_service import AuthService

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@dataclass(frozen=True)
class AuthContext:
    """Авторизованный игрок и его серверная сессия."""

    user: User
    session: UserSession


def get_auth_service(session: SessionDep) -> AuthService:
    """Синхронная зависимость: просто собирает сервис над открытой сессией."""
    return AuthService(session)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


async def get_current_user(
    request: Request, auth: AuthServiceDep
) -> AuthContext:
    """Извлекает `Authorization: Bearer <access>` и проверяет сессию."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Unauthorized("Отсутствует Bearer-токен")
    user, session = await auth.resolve_access(token.strip())
    return AuthContext(user=user, session=session)


CurrentUser = Annotated[AuthContext, Depends(get_current_user)]


# --------------------------------------------------------------- администратор
@dataclass(frozen=True)
class AdminContext:
    """Авторизованный администратор.

    `via="telegram"` — вход по initData (аккаунт в `ADMIN_IDS`);
    `via="token"` — статический `ADMIN_TOKEN` для браузерной админ-панели
    (идентичность для аудита — первый `ADMIN_IDS`).
    """

    tg_id: int
    user: User | None
    via: str


async def get_admin(request: Request, auth: AuthServiceDep) -> AdminContext:
    """Доступ только для администраторов.

    Два способа:
    1. `Authorization: Bearer <access>` — обычный вход, но `tg_id`
       обязан входить в `ADMIN_IDS` (Telegram Mini App админа).
    2. `X-Admin-Token: <ADMIN_TOKEN>` — статический токен панели;
       включается только при заданном `ADMIN_TOKEN` и `ADMIN_IDS`.
    """
    settings = get_settings()
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")

    if scheme.lower() == "bearer" and token.strip():
        user, _session = await auth.resolve_access(token.strip())
        if user.tg_id not in settings.admin_ids:
            raise Forbidden("Доступ только для администраторов")
        return AdminContext(tg_id=user.tg_id, user=user, via="telegram")

    admin_token = request.headers.get("x-admin-token", "")
    if admin_token:
        expected = settings.ADMIN_TOKEN
        if not expected:
            raise Unauthorized("Вход по админ-токену не настроен")
        if not hmac.compare_digest(expected, admin_token):
            raise Unauthorized("Неверный админ-токен")
        admin_ids = settings.admin_ids
        if not admin_ids:
            raise Forbidden("ADMIN_IDS не настроен — вход по токену невозможен")
        # Статический токен не называет конкретного человека: для аудита
        # берётся первый (минимальный) id из списка администраторов.
        return AdminContext(tg_id=min(admin_ids), user=None, via="token")

    raise Unauthorized("Требуется авторизация администратора")


AdminDep = Annotated[AdminContext, Depends(get_admin)]


async def _hit(limiter: RateLimiter, key: str, message: str) -> None:
    result = await limiter.check(key)
    if not result.allowed:
        raise RateLimited(
            message,
            details={"retry_after": int(result.retry_after + 0.999)},
        )


async def auth_rate_limit(request: Request) -> None:
    """Лимит попыток входа на IP: перебор подписей initData не выгоден."""
    await _hit(
        request.app.state.auth_limiter,
        f"auth:{client_ip(request.scope)}",
        "Слишком много попыток авторизации",
    )


async def tap_rate_limit(request: Request, current: CurrentUser) -> None:
    """Лимит нажатий на игрока — независимо от IP (защита от накрутки)."""
    await _hit(
        request.app.state.tap_limiter,
        f"taps:{current.user.id}",
        "Слишком много нажатий, замедлите темп",
    )


AuthRateLimit = Annotated[None, Depends(auth_rate_limit)]
TapRateLimit = Annotated[None, Depends(tap_rate_limit)]

__all__ = [
    "AdminContext",
    "AdminDep",
    "AuthContext",
    "AuthServiceDep",
    "CurrentUser",
    "SessionDep",
    "AuthRateLimit",
    "TapRateLimit",
    "get_admin",
    "get_auth_service",
    "get_current_user",
]
