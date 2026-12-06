"""Passive Income Engine.

Проблема исходной реализации (см. аудит §2.4): воркер читал баланс,
складывал в Python и писал обратно — при конкурентном тапе начисление
терялось, а тип `Decimal + float` ронял воркер целиком.

Новая модель (ТЗ §9):

    income = passive_income_rate × elapsed_time

Начисление зависит от **фактически прошедшего времени**, а не от числа
запусков воркера. Метка `last_passive_income_at` сдвигается только на
потреблённую часть интервала, поэтому дробный остаток не теряется.

Гарантии:

* начисление атомарно и сопровождается записью в ledger;
* повторное начисление за один интервал невозможно — метка времени
  двигается в той же транзакции, что и запись ledger;
* после рестарта ничего не теряется: накопленный интервал хранится в БД;
* отрицательный интервал игнорируется;
* офлайн-период ограничен `PASSIVE_MAX_OFFLINE_SEC`;
* координация воркеров — через блокировку строки игрока: даже при
  нескольких экземплярах backend начисления сериализуются.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.models import OperationType, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService

logger = get_logger(__name__)

SECONDS_PER_MINUTE = Decimal(60)


@dataclass(frozen=True)
class PassiveAccrual:
    user_id: int
    income: int
    balance: int
    rate: int
    elapsed_seconds: float
    capped: bool = False


def compute_passive_income(
    *,
    rate_per_minute: int,
    elapsed_seconds: float,
    max_offline_seconds: int,
) -> tuple[int, float, bool]:
    """Чистая функция расчёта пассивного дохода.

    Возвращает (доход_в_мин_единицах, потреблено_секунд, был_обрезан_интервал).

    Доход округляется вниз до целой минимальной единицы, а метка времени
    сдвигается ровно на потреблённые секунды — дробный остаток сохраняется
    и будет доначен при следующем расчёте.
    """
    if rate_per_minute <= 0 or elapsed_seconds <= 0:
        return 0, 0.0, False

    capped = False
    if max_offline_seconds > 0 and elapsed_seconds > max_offline_seconds:
        elapsed_seconds = float(max_offline_seconds)
        capped = True

    rate = Decimal(rate_per_minute)
    income = (
        (rate * Decimal(str(elapsed_seconds)) / SECONDS_PER_MINUTE).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    income_int = int(income)
    if income_int <= 0:
        return 0, 0.0, capped

    # Сколько секунд реально покрыто начисленной суммой.
    consumed = (Decimal(income_int) * SECONDS_PER_MINUTE / rate)
    return income_int, float(consumed), capped


async def accrue_for_user(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
    source: str = "passive_worker",
    force: bool = False,
) -> PassiveAccrual:
    """Начисляет пассивный доход игроку за прошедшее время.

    `user` должен быть заблокирован вызывающим кодом (`SELECT ... FOR UPDATE`).
    Возвращает фактически начисленную сумму (0 — если начислять нечего).
    """
    settings = get_settings()
    moment = now or utcnow()
    user_id = user.id
    rate = int(user.passive_income_rate)

    if rate <= 0 or not settings.PASSIVE_INCOME_ENABLED:
        # Ставки нет: просто приводим метку к текущему моменту, чтобы период
        # без дохода не просчитывался задним числом после покупки PSU.
        if force:
            user.last_passive_income_at = moment
            session.add(user)
        return PassiveAccrual(user_id, 0, int(user.balance), rate, 0.0)

    last = user.last_passive_income_at
    if last is None:
        user.last_passive_income_at = moment
        session.add(user)
        return PassiveAccrual(user_id, 0, int(user.balance), rate, 0.0)

    if last.tzinfo is None:
        last = last.replace(tzinfo=moment.tzinfo)

    elapsed = (moment - last).total_seconds()
    if elapsed < 0:
        logger.warning(
            "Отрицательный интервал пассивного дохода user=%s elapsed=%.1fs",
            user.tg_id,
            elapsed,
        )
        user.last_passive_income_at = moment
        session.add(user)
        return PassiveAccrual(user_id, 0, int(user.balance), rate, 0.0)

    income, consumed, capped = compute_passive_income(
        rate_per_minute=rate,
        elapsed_seconds=elapsed,
        max_offline_seconds=settings.PASSIVE_MAX_OFFLINE_SEC,
    )

    if income <= 0:
        # Интервал ещё не набрал целую единицу — метку не двигаем,
        # остаток продолжает копиться.
        return PassiveAccrual(user_id, 0, int(user.balance), rate, elapsed, capped)

    # Начисление и сдвиг метки — одной транзакцией с записью ledger.
    # Метка двигается только на потреблённую часть интервала, поэтому
    # дробный остаток не теряется.
    user.last_passive_income_at = last + timedelta(seconds=consumed)
    session.add(user)

    economy = EconomyService(session)
    result = await economy.credit(
        user_id=user_id,
        amount=income,
        operation_type=OperationType.PASSIVE_INCOME,
        source=source,
        idempotency_key=f"passive:{user_id}:{int(last.timestamp() * 1000)}:{income}",
        metadata={
            "rate_per_minute": rate,
            "elapsed_seconds": round(elapsed, 3),
            "consumed_seconds": round(consumed, 3),
            "capped": capped,
        },
    )

    return PassiveAccrual(
        user_id=user_id,
        income=income,
        balance=result.balance,
        rate=rate,
        elapsed_seconds=elapsed,
        capped=capped,
    )


async def accrue_batch(
    *,
    now: datetime | None = None,
    limit: int | None = None,
    source: str = "passive_worker",
) -> list[PassiveAccrual]:
    """Начисляет доход всем игрокам со ставкой > 0.

    Каждый игрок обрабатывается в отдельной транзакции с блокировкой строки
    (собственные `session_scope`, а не сессия вызывающего): падение на одном
    игроке не прерывает остальные, а параллельные экземпляры воркера не
    конфликтуют.
    """
    from app.database.session import session_scope

    moment = now or utcnow()

    async with session_scope() as scope:
        stmt = select(User.id).where(
            User.passive_income_rate > 0, User.is_active.is_(True)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await scope.execute(stmt)
        user_ids = [row[0] for row in result.all()]

    accruals: list[PassiveAccrual] = []
    for user_id in user_ids:
        try:
            async with session_scope() as scope:
                locked = await scope.execute(
                    select(User).where(User.id == user_id).with_for_update()
                )
                user = locked.scalar_one_or_none()
                if user is None:
                    continue
                accrual = await accrue_for_user(
                    scope, user, now=moment, source=source
                )
                if accrual.income > 0:
                    accruals.append(accrual)
        except Exception:
            # Ошибка одного игрока не должна останавливать начисления остальным.
            logger.exception("Ошибка начисления пассивного дохода user=%s", user_id)

    return accruals


__all__ = [
    "PassiveAccrual",
    "compute_passive_income",
    "accrue_for_user",
    "accrue_batch",
]
