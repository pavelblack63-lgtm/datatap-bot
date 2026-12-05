"""Зависимости FastAPI: сессия БД, авторизация, лимиты частоты."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.middleware import client_ip
from app.core.exceptions import RateLimited, Unauthorized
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
    "AuthContext",
    "AuthServiceDep",
    "CurrentUser",
    "SessionDep",
    "AuthRateLimit",
    "TapRateLimit",
    "get_auth_service",
    "get_current_user",
]
