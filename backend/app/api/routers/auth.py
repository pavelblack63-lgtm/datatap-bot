"""Маршруты авторизации: вход по initData, ротация и отзыв токенов."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import AuthRateLimit, CurrentUser, SessionDep, get_auth_service
from app.api.middleware import client_ip
from app.api.schemas import (
    AuthOut,
    MeOut,
    RefreshRequest,
    SessionOut,
    TelegramAuthRequest,
    TokenPairOut,
    UserProfileOut,
)
from app.core.exceptions import ValidationFailed
from app.core.logging import get_logger
from app.database.models import AntiCheatEventType, Severity
from app.services.anti_cheat_service import AntiCheatService
from app.services.auth_service import AuthResult

logger = get_logger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def _tokens(result: AuthResult) -> TokenPairOut:
    return TokenPairOut(
        access_token=result.access_token,
        refresh_token=result.refresh_token,
        expires_in=result.expires_in,
        refresh_expires_at=result.refresh_expires_at,
    )


@router.post("/telegram", response_model=AuthOut, summary="Вход по initData Telegram")
async def telegram_login(
    payload: TelegramAuthRequest,
    request: Request,
    session: SessionDep,
    _: AuthRateLimit,
) -> AuthOut:
    """Проверяет подпись initData и выдаёт пару токенов.

    Регистрация идемпотентна: повторный вход не создаёт второй аккаунт.
    """
    auth = get_auth_service(session)
    ip = _client_ip(request)
    user_agent = request.headers.get("user-agent")

    try:
        result = await auth.login_with_init_data(
            payload.init_data, user_agent=user_agent, ip_address=ip
        )
    except ValidationFailed:
        # Подделанная или просроченная подпись: фиксируем попытку.
        await AntiCheatService(session).record_event(
            user_id=None,
            event_type=AntiCheatEventType.AUTH_FAILURE,
            severity=Severity.MEDIUM,
            metadata={"reason": "invalid_init_data", "user_agent": user_agent},
            ip_address=ip,
        )
        await session.commit()
        raise

    return AuthOut(
        tokens=_tokens(result),
        user=UserProfileOut.model_validate(result.user),
        created=result.created,
    )


@router.post("/refresh", response_model=AuthOut, summary="Ротация токенов")
async def refresh_tokens(
    payload: RefreshRequest,
    request: Request,
    session: SessionDep,
) -> AuthOut:
    """Обменивает refresh-токен на новую пару (старый перестаёт работать)."""
    auth = get_auth_service(session)
    result = await auth.refresh(
        payload.refresh_token,
        user_agent=request.headers.get("user-agent"),
        ip_address=_client_ip(request),
    )
    return AuthOut(
        tokens=_tokens(result),
        user=UserProfileOut.model_validate(result.user),
        created=False,
    )


@router.post("/revoke", summary="Выход из текущей сессии")
async def revoke_session(current: CurrentUser, session: SessionDep) -> dict[str, object]:
    """Отзывает сессию, чей access-токен использован в запросе."""
    auth = get_auth_service(session)
    revoked = await auth.revoke(current.session.id, user_id=current.user.id)
    return {"revoked": revoked, "session_id": current.session.id}


@router.get("/me", response_model=MeOut, summary="Профиль и активные сессии")
async def me(current: CurrentUser, session: SessionDep) -> MeOut:
    auth = get_auth_service(session)
    sessions = await auth.list_sessions(current.user.id)
    return MeOut(
        user=UserProfileOut.model_validate(current.user),
        sessions=[SessionOut.model_validate(row) for row in sessions],
    )


def _client_ip(request: Request) -> str:
    return client_ip(request.scope)


__all__ = ["router"]
