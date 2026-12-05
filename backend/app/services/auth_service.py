"""Авторизация Mini App: вход по initData Telegram, ротация и отзыв токенов.

Гарантии безопасности:

* `initData` проверяется по официальному алгоритму Web Apps (HMAC) со
  ограничением возраста — перехваченный набор данных быстро устаревает;
* access-токен живёт коротко (`ACCESS_TOKEN_EXPIRE_MINUTES`) и не хранится
  на сервере — его подпись проверяется по `SECRET_KEY`;
* refresh-токен хранится в БД **только хешем** (`jti` в HMAC), при каждой
  выдаче происходит ротация: старый хеш переезжает в `previous_token_hash`;
* повторное использование уже ротированного refresh-токена трактуется как
  возможная кража: сессия отзывается и фиксируется событие античита;
* вход засчитывается один раз в календарный день (UTC) — это условие
  задания `LOGIN_DAYS`.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppError, Unauthorized
from app.core.logging import get_logger
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_refresh_token,
    validate_telegram_init_data,
)
from app.database.models import (
    AntiCheatEventType,
    Severity,
    User,
    UserSession,
)
from app.database.models.base import utcnow
from app.services.anti_cheat_service import AntiCheatService
from app.services.referral_service import ReferralService
from app.services.user_service import UserService

logger = get_logger(__name__)

# Длина идентификатора сессии: `secrets.token_urlsafe(32)` -> 43 символа.
_SESSION_ID_BYTES = 32
# Обновляем `last_used_at` не чаще раза в минуту — экономим запись в БД.
_TOUCH_INTERVAL_SEC = 60


@dataclass(frozen=True)
class AuthResult:
    """Итог входа или ротации токенов."""

    user: User
    session: UserSession
    access_token: str
    refresh_token: str
    # Срок жизни access-токена в секундах (для `expires_in` в ответе).
    expires_in: int
    refresh_expires_at: datetime
    # True — если игрок был создан именно этим входом.
    created: bool = False


class AuthService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    # ------------------------------------------------------------- вход
    async def login_with_init_data(
        self,
        init_data: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthResult:
        """Проверяет initData Telegram и открывает новую сессию.

        Регистрация идемпотентна: повторный вход существующего игрока
        не создаёт второй аккаунт и не начисляет стартовый баланс повторно.
        """
        data = validate_telegram_init_data(init_data)
        tg_user = data["user"]

        users = UserService(self.session)
        registration = await users.register(
            tg_id=int(tg_user["id"]),
            username=_clean(tg_user.get("username"), 64),
            first_name=_clean(tg_user.get("first_name"), 128),
            last_name=_clean(tg_user.get("last_name"), 128),
            language_code=_clean(tg_user.get("language_code"), 16),
        )
        user = registration.user

        # Счётчик уникальных дней входа: обновляется один раз в сутки (UTC).
        await users.record_login(user.id)

        # Реферальный код из `start_param` ссылки бота. Ошибка привязки
        # не должна ломать вход: связь может быть уже установлена.
        start_param = data.get("start_param")
        if isinstance(start_param, str) and start_param:
            await self._try_link_referral(user, start_param)

        tokens = await self._issue_session(
            user, user_agent=user_agent, ip_address=ip_address
        )
        logger.info(
            "Вход игрока tg_id=%s created=%s", user.tg_id, registration.created
        )
        return AuthResult(
            user=user,
            session=tokens.session,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            expires_in=tokens.expires_in,
            refresh_expires_at=tokens.refresh_expires_at,
            created=registration.created,
        )

    # ---------------------------------------------------------- ротация
    async def refresh(
        self,
        refresh_token: str,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthResult:
        """Обменивает refresh-токен на новую пару (ротация).

        Использование уже ротированного токена означает, что кто-то держит
        старую копию: сессия отзывается, событие фиксируется в БД до
        проброса ошибки (иначе откат транзакции удалил бы запись).
        """
        payload = decode_token(refresh_token, "refresh")
        session_id = str(payload.get("sid") or "")
        user_id = int(payload.get("sub") or 0)
        jti = str(payload.get("jti") or "")
        if not session_id or not user_id or not jti:
            raise Unauthorized("Некорректный refresh-токен")

        now = utcnow()
        row = await self.session.get(UserSession, session_id, with_for_update=True)
        if row is None:
            raise Unauthorized("Сессия не найдена")
        if row.user_id != user_id:
            raise Unauthorized("Сессия не принадлежит игроку")
        if row.revoked_at is not None:
            raise Unauthorized("Сессия отозвана")
        if row.expires_at <= now:
            raise Unauthorized("Сессия истекла")

        presented_hash = hash_refresh_token(jti)
        if row.refresh_token_hash != presented_hash:
            if row.previous_token_hash == presented_hash:
                # Повтор старого токена после ротации — признак кражи.
                row.revoked_at = now
                self.session.add(row)
                await AntiCheatService(self.session).record_event(
                    user_id=row.user_id,
                    event_type=AntiCheatEventType.AUTH_FAILURE,
                    severity=Severity.HIGH,
                    metadata={"reason": "refresh_token_reuse"},
                    ip_address=ip_address,
                )
                await self.session.commit()
                logger.warning(
                    "Повторное использование refresh-токена, сессия отозвана "
                    "user_id=%s session_id=%s",
                    row.user_id,
                    session_id,
                )
                raise Unauthorized("Refresh-токен уже был использован")
            raise Unauthorized("Недействительный refresh-токен")

        user = await self.session.get(User, row.user_id)
        if user is None or not user.is_active:
            raise Unauthorized("Аккаунт недоступен")

        tokens = await self._rotate_session(
            row, user, user_agent=user_agent, ip_address=ip_address, now=now
        )
        return AuthResult(
            user=user,
            session=tokens.session,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            expires_in=tokens.expires_in,
            refresh_expires_at=tokens.refresh_expires_at,
            created=False,
        )

    # ------------------------------------------------------------- доступ
    async def resolve_access(self, access_token: str) -> tuple[User, UserSession]:
        """Проверяет access-токен и возвращает игрока с активной сессией."""
        payload = decode_token(access_token, "access")
        session_id = str(payload.get("sid") or "")
        user_id = int(payload.get("sub") or 0)
        if not session_id or not user_id:
            raise Unauthorized("Некорректный access-токен")

        now = utcnow()
        row = await self.session.get(UserSession, session_id)
        if row is None or row.user_id != user_id:
            raise Unauthorized("Сессия не найдена")
        if row.revoked_at is not None or row.expires_at <= now:
            raise Unauthorized("Сессия недействительна")

        user = await self.session.get(User, user_id)
        if user is None or not user.is_active:
            raise Unauthorized("Аккаунт недоступен")

        if (now - row.last_used_at).total_seconds() > _TOUCH_INTERVAL_SEC:
            row.last_used_at = now
            self.session.add(row)
            await self.session.flush()

        return user, row

    async def revoke(self, session_id: str, *, user_id: int | None = None) -> bool:
        """Отзывает сессию (выход). Повторный вызов идемпотентен."""
        row = await self.session.get(UserSession, session_id, with_for_update=True)
        if row is None:
            return False
        if user_id is not None and row.user_id != user_id:
            return False
        if row.revoked_at is None:
            row.revoked_at = utcnow()
            self.session.add(row)
            await self.session.flush()
            logger.info("Сессия отозвана session_id=%s", session_id)
        return True

    async def list_sessions(self, user_id: int) -> list[UserSession]:
        """Активные сессии игрока (для профиля и админки)."""
        now = utcnow()
        result = await self.session.execute(
            select(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .order_by(UserSession.created_at.desc())
        )
        return list(result.scalars().all())

    # -------------------------------------------------------------- private
    async def _issue_session(
        self, user: User, *, user_agent: str | None, ip_address: str | None
    ) -> AuthResult:
        now = utcnow()
        session_id = secrets.token_urlsafe(_SESSION_ID_BYTES)
        raw_refresh, refresh_expires_at, refresh_hash = create_refresh_token(
            user_id=user.id, session_id=session_id
        )
        row = UserSession(
            id=session_id,
            user_id=user.id,
            refresh_token_hash=refresh_hash,
            user_agent=_clean(user_agent, 255),
            ip_address=_clean(ip_address, 64),
            created_at=now,
            last_used_at=now,
            expires_at=refresh_expires_at,
        )
        self.session.add(row)
        await self.session.flush()

        access, access_expires_at = create_access_token(
            user_id=user.id, session_id=session_id
        )
        return AuthResult(
            user=user,
            session=row,
            access_token=access,
            refresh_token=raw_refresh,
            expires_in=max(1, int((access_expires_at - now).total_seconds())),
            refresh_expires_at=refresh_expires_at,
        )

    async def _rotate_session(
        self,
        row: UserSession,
        user: User,
        *,
        user_agent: str | None,
        ip_address: str | None,
        now: datetime,
    ) -> AuthResult:
        raw_refresh, refresh_expires_at, refresh_hash = create_refresh_token(
            user_id=user.id, session_id=row.id
        )
        row.previous_token_hash = row.refresh_token_hash
        row.refresh_token_hash = refresh_hash
        row.expires_at = refresh_expires_at
        row.last_used_at = now
        if user_agent:
            row.user_agent = _clean(user_agent, 255)
        if ip_address:
            row.ip_address = _clean(ip_address, 64)
        self.session.add(row)
        await self.session.flush()

        access, access_expires_at = create_access_token(
            user_id=user.id, session_id=row.id
        )
        return AuthResult(
            user=user,
            session=row,
            access_token=access,
            refresh_token=raw_refresh,
            expires_in=max(1, int((access_expires_at - now).total_seconds())),
            refresh_expires_at=refresh_expires_at,
        )

    async def _try_link_referral(self, user: User, referral_code: str) -> None:
        """Привязывает пригласившего по `start_param`, не ломая вход.

        Привязка выполняется в savepoint: конфликт (дубль, чужой код,
        собственный код) откатывается только до точки входа, а регистрация
        и сессия остаются целыми.
        """
        referral = ReferralService(self.session)
        try:
            existing = await referral.get_referrer_of(user.id)
            if existing is not None:
                return
            async with self.session.begin_nested():
                await referral.link(
                    referral_code=referral_code,
                    referred_user_id=user.id,
                    source="start_param",
                )
        except AppError as exc:
            logger.info(
                "Реферальная привязка отклонена user_id=%s code_len=%s: %s",
                user.id,
                len(referral_code),
                exc.message,
            )


def _clean(value: object, max_length: int) -> str | None:
    """Нормализует строковое поле из initData (Telegram присылает что угодно)."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    return value[:max_length]


__all__ = ["AuthService", "AuthResult"]
