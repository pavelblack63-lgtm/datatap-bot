"""Ежедневные награды.

Правила:

* одна награда в календарный день (UTC) — уникальный индекс
  `UNIQUE(user_id, reward_date)` не даёт получить её дважды даже при гонке;
* серия (`streak_day`) растёт на 1 за каждый день подряд; если между
  получениями пропущен день (пауза дольше `DAILY_REWARD_STREAK_RESET_HOURS`),
  серия начинается заново с 1;
* сумма: `DAILY_REWARD_BASE × min(streak_day, DAILY_REWARD_MAX_STREAK)` —
  растёт по серии и ограничена потолком;
* начисление только через `EconomyService`, запись в ledger обязательна;
* повторный запрос в тот же день возвращает состояние без списания.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import DailyReward, OperationType, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService

logger = get_logger(__name__)


@dataclass(frozen=True)
class DailyClaimResult:
    amount: int
    streak_day: int
    balance: int
    reward_date: date
    replayed: bool = False


def compute_daily_amount(base: int, streak_day: int, max_streak: int) -> int:
    """Чистая функция: сумма награды по номеру дня серии."""
    if streak_day < 1:
        raise ValueError("streak_day должен быть >= 1")
    if base < 0:
        raise ValueError("base не может быть отрицательной")
    return base * min(streak_day, max(1, max_streak))


def next_streak_day(
    last_reward_date: date | None,
    last_streak: int,
    today: date,
    reset_hours: int,
) -> int:
    """Чистая функция: номер дня серии для сегодняшнего получения."""
    if last_reward_date is None:
        return 1
    gap_days = (today - last_reward_date).days
    if gap_days <= 0:
        raise ValueError("Награда за этот день уже получена")
    if gap_days * 24 <= reset_hours:
        return last_streak + 1
    return 1


class DailyRewardService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    async def _lock_user(self, user_id: int) -> User:
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")
        return user

    async def _last_reward(self, user_id: int) -> DailyReward | None:
        result = await self.session.execute(
            select(DailyReward)
            .where(DailyReward.user_id == user_id)
            .order_by(DailyReward.reward_date.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def claim(
        self, user_id: int, *, now: datetime | None = None
    ) -> DailyClaimResult:
        """Выдаёт награду за сегодня. Идемпотентна в пределах дня."""
        moment = now or utcnow()
        today = moment.date()

        user = await self._lock_user(user_id)
        last = await self._last_reward(user_id)

        if last is not None and last.reward_date == today:
            # Уже получено сегодня — возвращаем состояние без начисления.
            return DailyClaimResult(
                amount=int(last.amount),
                streak_day=int(last.streak_day),
                balance=int(user.balance),
                reward_date=today,
                replayed=True,
            )

        last_date = last.reward_date if last else None
        last_streak = int(last.streak_day) if last else 0
        streak = next_streak_day(
            last_date,
            last_streak,
            today,
            self.settings.DAILY_REWARD_STREAK_RESET_HOURS,
        )
        amount = compute_daily_amount(
            self.settings.DAILY_REWARD_BASE,
            streak,
            self.settings.DAILY_REWARD_MAX_STREAK,
        )

        economy = EconomyService(self.session)
        result = await economy.credit(
            user_id=user_id,
            amount=amount,
            operation_type=OperationType.DAILY_REWARD,
            source="daily:claim",
            idempotency_key=f"daily:{user_id}:{today.isoformat()}",
            metadata={"streak_day": streak},
        )

        reward = DailyReward(
            user_id=user_id,
            reward_date=today,
            streak_day=streak,
            amount=amount,
            transaction_id=result.transaction_id,
        )
        self.session.add(reward)
        try:
            await self.session.flush()
        except IntegrityError:
            # Конкурент получил награду за этот же день: откат сохраняет
            # начисление победителя, наша транзакция откатывается целиком.
            raise Conflict("Награда за сегодня уже получена")

        logger.info(
            "Ежедневная награда user=%s day=%s amount=%s", user.tg_id, streak, amount
        )
        return DailyClaimResult(
            amount=amount,
            streak_day=streak,
            balance=result.balance,
            reward_date=today,
            replayed=False,
        )

    async def get_status(
        self, user_id: int, *, now: datetime | None = None
    ) -> dict[str, object]:
        """Состояние для отображения: можно ли получить, серия, следующая сумма."""
        moment = now or utcnow()
        today = moment.date()
        last = await self._last_reward(user_id)

        claimed_today = last is not None and last.reward_date == today
        if last is None:
            next_streak = 1
        elif claimed_today:
            next_streak = int(last.streak_day)
        else:
            next_streak = next_streak_day(
                last.reward_date,
                int(last.streak_day),
                today,
                self.settings.DAILY_REWARD_STREAK_RESET_HOURS,
            )

        next_amount = compute_daily_amount(
            self.settings.DAILY_REWARD_BASE,
            next_streak,
            self.settings.DAILY_REWARD_MAX_STREAK,
        )
        return {
            "claimed_today": claimed_today,
            "streak_day": int(last.streak_day) if last else 0,
            "next_streak_day": next_streak,
            "next_amount": next_amount if not claimed_today else 0,
            "last_reward_date": last.reward_date.isoformat() if last else None,
        }


__all__ = ["DailyRewardService", "DailyClaimResult", "compute_daily_amount", "next_streak_day"]
