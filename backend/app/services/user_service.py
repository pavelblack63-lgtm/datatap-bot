"""Регистрация и вход игрока.

* регистрация выдаёт стартовый баланс **только через Economy Engine** —
  в ledger появляется запись с основанием `system:signup`;
* повторная регистрация существующего игрока идемпотентна;
* учёт дней входа (`login_days`) обновляется один раз в календарный день (UTC):
  это условие заданий типа `LOGIN_DAYS` и источник статистики.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.models import OperationType, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.energy_service import settle_energy

logger = get_logger(__name__)


@dataclass(frozen=True)
class RegistrationResult:
    user: User
    created: bool


class UserService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    async def get_by_tg_id(self, tg_id: int) -> User | None:
        result = await self.session.execute(
            select(User).where(User.tg_id == tg_id)
        )
        return result.scalar_one_or_none()

    async def register(
        self,
        *,
        tg_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        language_code: str | None = None,
        now: datetime | None = None,
    ) -> RegistrationResult:
        """Создаёт игрока или возвращает существующего.

        Стартовый баланс начисляется один раз: ключ идемпотентности
        привязан к `tg_id`, запись ledger подтверждает основание.
        """
        moment = now or utcnow()
        existing = await self.get_by_tg_id(tg_id)
        if existing is not None:
            return RegistrationResult(user=existing, created=False)

        from app.core.security import generate_referral_code

        user = User(
            tg_id=tg_id,
            username=username,
            first_name=first_name,
            last_name=last_name,
            language_code=language_code,
            referral_code=generate_referral_code(),
            energy=self.settings.START_ENERGY,
            max_energy=self.settings.MAX_ENERGY,
            tap_power=self.settings.TAP_POWER_BASE,
            last_energy_at=moment,
            last_passive_income_at=moment,
            last_login_at=moment,
            login_days=1,
        )
        self.session.add(user)
        await self.session.flush()

        start = self.settings.START_BALANCE
        if start > 0:
            await EconomyService(self.session).credit(
                user_id=user.id,
                amount=start,
                operation_type=OperationType.ADMIN_ADJUSTMENT,
                source="system:signup",
                idempotency_key=f"signup:{tg_id}",
                metadata={"reason": "START_BALANCE"},
            )

        logger.info("Новый игрок tg_id=%s", tg_id)
        return RegistrationResult(user=user, created=True)

    async def record_login(
        self, user_id: int, *, now: datetime | None = None
    ) -> int:
        """Обновляет метку входа и счётчик дней. Возвращает `login_days`."""
        moment = now or utcnow()
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            return 0

        last = user.last_login_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=moment.tzinfo)

        if last is None or last.date() != moment.date():
            user.login_days = int(user.login_days) + 1

        user.last_login_at = moment
        self.session.add(user)
        await self.session.flush()
        return int(user.login_days)

    async def get_state(self, user_id: int) -> User:
        """Игрок с досчитанной энергией — для чтения состояния."""
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            from app.core.exceptions import NotFound

            raise NotFound("Игрок не найден")
        await settle_energy(self.session, user)
        await self.session.flush()
        return user


__all__ = ["UserService", "RegistrationResult"]
