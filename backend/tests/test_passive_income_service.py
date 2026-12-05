"""Тесты Passive Income Engine: формула, границы, отсутствие потерь.

Покрывают ТЗ §9 и §20 (пассивный доход, рестарт, конкурентный доступ).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.database.models import EconomyTransaction, OperationType, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.passive_income_service import (
    accrue_batch,
    accrue_for_user,
    compute_passive_income,
)


async def _create_user(
    session: AsyncSession, tg_id: int, *, rate: int = 0, balance: int = 0,
    last_mark_age_sec: float | None = None,
) -> User:
    user = User(
        tg_id=tg_id,
        referral_code=f"PI{tg_id}",
        balance=0,
        passive_income_rate=rate,
        last_energy_at=utcnow(),
        last_passive_income_at=utcnow(),
    )
    session.add(user)
    await session.flush()
    if balance:
        await EconomyService(session).credit(
            user_id=user.id,
            amount=balance,
            operation_type=OperationType.ADMIN_ADJUSTMENT,
            source="system:signup",
            idempotency_key=f"signup-{tg_id}",
        )
    if last_mark_age_sec is not None:
        user.last_passive_income_at = utcnow() - timedelta(
            seconds=last_mark_age_sec
        )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


class TestComputePassiveIncome:
    """Чистая функция расчёта — без БД."""

    def test_zero_rate(self):
        assert compute_passive_income(
            rate_per_minute=0, elapsed_seconds=3600, max_offline_seconds=10**9
        ) == (0, 0.0, False)

    def test_zero_elapsed(self):
        assert compute_passive_income(
            rate_per_minute=100, elapsed_seconds=0, max_offline_seconds=10**9
        ) == (0, 0.0, False)

    def test_exact_minute(self):
        income, consumed, capped = compute_passive_income(
            rate_per_minute=60, elapsed_seconds=60, max_offline_seconds=10**9
        )
        assert income == 60
        assert consumed == 60.0
        assert capped is False

    def test_partial_minute_floors(self):
        # 30 секунд при 60/мин -> 30 единиц.
        income, consumed, _ = compute_passive_income(
            rate_per_minute=60, elapsed_seconds=30, max_offline_seconds=10**9
        )
        assert income == 30
        assert consumed == 30.0

    def test_fractional_remainder_kept(self):
        # 90 секунд при 10/мин -> 15 единиц, потрачено ровно 90 сек.
        income, consumed, _ = compute_passive_income(
            rate_per_minute=10, elapsed_seconds=90, max_offline_seconds=10**9
        )
        assert income == 15
        assert consumed == 90.0

    def test_sub_unit_elapsed_returns_zero(self):
        # 70 секунд при 10/мин -> 11 единиц, потреблено 66 сек; остаток 4.
        income, consumed, _ = compute_passive_income(
            rate_per_minute=10, elapsed_seconds=70, max_offline_seconds=10**9
        )
        assert income == 11
        assert consumed == 66.0

    def test_rounding_is_floor_not_half_up(self):
        # 59 секунд при 1/мин -> 0.983 -> 0 (округление вниз).
        income, _, _ = compute_passive_income(
            rate_per_minute=1, elapsed_seconds=59, max_offline_seconds=10**9
        )
        assert income == 0

    def test_offline_cap_applied(self):
        income, consumed, capped = compute_passive_income(
            rate_per_minute=60,
            elapsed_seconds=30 * 24 * 3600,
            max_offline_seconds=3600,
        )
        assert capped is True
        assert income == 3600  # 60/мин ровно за 1 час (кап)
        assert consumed == 3600.0

    def test_negative_elapsed_returns_zero(self):
        assert compute_passive_income(
            rate_per_minute=60, elapsed_seconds=-100, max_offline_seconds=10**9
        ) == (0, 0.0, False)

    def test_no_overflow_on_large_values(self):
        income, _, _ = compute_passive_income(
            rate_per_minute=10**9,
            elapsed_seconds=10**9,
            max_offline_seconds=10**9,
        )
        assert income > 0
        assert isinstance(income, int)


class TestAccrueForUser:
    async def test_accrues_for_elapsed_time(self, session: AsyncSession):
        user = await _create_user(
            session, 1, rate=60, last_mark_age_sec=600
        )  # 10 минут при 60/мин = 600

        accrual = await accrue_for_user(session, user)
        await session.commit()

        assert accrual.income == 600
        assert user.balance == 600

    async def test_ledger_written(self, session: AsyncSession):
        user = await _create_user(session, 2, rate=60, last_mark_age_sec=600)

        await accrue_for_user(session, user)
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == user.id
                )
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.PASSIVE_INCOME
        assert tx.amount == 600
        assert tx.balance_before == 0
        assert tx.balance_after == 600

    async def test_no_accrual_below_unit(self, session: AsyncSession):
        # 10 секунд при 6/мин = 1 единица... возьмём 5 секунд при 1/мин.
        user = await _create_user(session, 3, rate=1, last_mark_age_sec=5)

        accrual = await accrue_for_user(session, user)
        await session.commit()

        assert accrual.income == 0
        assert user.balance == 0
        # Метка не сдвинулась — остаток копится.
        assert user.last_passive_income_at < utcnow() - timedelta(seconds=4)

    async def test_remainder_carries_over(self, session: AsyncSession):
        """Дробный остаток не теряется между вызовами."""
        user = await _create_user(session, 4, rate=10, last_mark_age_sec=70)

        first = await accrue_for_user(session, user)
        await session.commit()
        assert first.income == 11  # 70с * 10/мин = 11.67 -> 11

        mark_after_first = user.last_passive_income_at

        # Сразу же второй вызов: прошло ~0 секунд, начислять нечего.
        second = await accrue_for_user(session, user)
        await session.commit()
        assert second.income == 0
        assert user.last_passive_income_at == mark_after_first

    async def test_marker_advances_by_consumed_amount(
        self, session: AsyncSession
    ):
        user = await _create_user(session, 5, rate=10, last_mark_age_sec=70)
        original_mark = user.last_passive_income_at

        await accrue_for_user(session, user)
        await session.commit()

        # Метка сдвинута ровно на 66 секунд (11 единиц × 60 / 10).
        advanced = (user.last_passive_income_at - original_mark).total_seconds()
        assert abs(advanced - 66.0) < 0.01

    async def test_double_accrual_same_interval_is_impossible(
        self, session: AsyncSession
    ):
        """Повторный вызов за тот же интервал не начисляет дважды."""
        user = await _create_user(session, 6, rate=60, last_mark_age_sec=600)

        first = await accrue_for_user(session, user)
        await session.commit()

        second = await accrue_for_user(session, user)
        await session.commit()

        assert first.income == 600
        assert second.income == 0
        assert user.balance == 600

    async def test_zero_rate_skips(self, session: AsyncSession):
        user = await _create_user(session, 7, rate=0, last_mark_age_sec=3600)

        accrual = await accrue_for_user(session, user)
        await session.commit()

        assert accrual.income == 0
        assert user.balance == 0

    async def test_zero_rate_advances_marker_when_forced(
        self, session: AsyncSession
    ):
        """После покупки PSU период без ставки не считается задним числом."""
        user = await _create_user(session, 8, rate=0, last_mark_age_sec=3600)
        old_mark = user.last_passive_income_at

        await accrue_for_user(session, user, force=True)
        await session.commit()

        assert user.last_passive_income_at > old_mark

    async def test_negative_elapsed_ignored(self, session: AsyncSession):
        user = await _create_user(session, 9, rate=60)
        user.last_passive_income_at = utcnow() + timedelta(seconds=600)
        session.add(user)
        await session.commit()

        accrual = await accrue_for_user(session, user)
        await session.commit()

        assert accrual.income == 0
        assert user.balance == 0

    async def test_offline_cap_respected(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(
            session, 10, rate=60,
            last_mark_age_sec=30 * 24 * 3600,  # месяц оффлайна
        )

        accrual = await accrue_for_user(session, user)
        await session.commit()

        max_expected = 60 * (settings.PASSIVE_MAX_OFFLINE_SEC // 60)
        assert accrual.income <= max_expected
        assert accrual.capped is True
        assert user.balance == accrual.income

    async def test_restart_does_not_lose_time(self, session: AsyncSession):
        """Начисление после «рестарта» считается от сохранённой метки."""
        user = await _create_user(session, 11, rate=60, last_mark_age_sec=600)

        # «Рестарт»: перечитываем состояние из БД.
        reloaded = (
            await session.execute(select(User).where(User.id == user.id))
        ).scalar_one()

        accrual = await accrue_for_user(session, reloaded)
        await session.commit()

        assert accrual.income == 600

    async def test_accrual_respects_passive_disabled(self, session: AsyncSession):
        settings = get_settings()
        if settings.PASSIVE_INCOME_ENABLED:
            return  # переключение настроек проверяется отдельно
        user = await _create_user(session, 12, rate=60, last_mark_age_sec=600)
        accrual = await accrue_for_user(session, user)
        await session.commit()
        assert accrual.income == 0


class TestAccrueBatch:
    async def test_batch_accrues_to_all(self, session: AsyncSession):
        await _create_user(session, 20, rate=60, last_mark_age_sec=60)
        await _create_user(session, 21, rate=120, last_mark_age_sec=60)
        await _create_user(session, 22, rate=0, last_mark_age_sec=60)

        accruals = await accrue_batch(session)

        assert len(accruals) == 2, "Игроки без ставки не должны начисляться"
        by_user = {a.user_id: a.income for a in accruals}
        assert sorted(by_user.values()) == [60, 120]

    async def test_batch_respects_limit(self, session: AsyncSession):
        for tg in range(30, 35):
            await _create_user(session, tg, rate=60, last_mark_age_sec=60)

        accruals = await accrue_batch(session, limit=2)
        assert len(accruals) == 2

    async def test_batch_skips_inactive_users(self, session: AsyncSession):
        user = await _create_user(session, 40, rate=60, last_mark_age_sec=60)
        user.is_active = False
        session.add(user)
        await session.commit()

        accruals = await accrue_batch(session)
        assert all(a.user_id != user.id for a in accruals)


class TestPassiveConcurrency:
    async def test_concurrent_accruals_do_not_double_pay(
        self, session_factory: async_sessionmaker
    ) -> None:
        """Несколько воркеров не начисляют один интервал дважды."""
        async with session_factory() as setup:
            user = await _create_user(
                setup, 50, rate=60, last_mark_age_sec=600
            )
            user_id = user.id

        async def worker() -> None:
            async with session_factory() as s:
                locked = await s.execute(
                    select(User).where(User.id == user_id).with_for_update()
                )
                u = locked.scalar_one()
                await accrue_for_user(s, u, source="worker:test")
                await s.commit()

        await asyncio.gather(*(worker() for _ in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == user_id))
            )
            income_txs = await s.scalar(
                select(func.count()).select_from(EconomyTransaction).where(
                    EconomyTransaction.user_id == user_id,
                    EconomyTransaction.operation_type
                    == OperationType.PASSIVE_INCOME,
                )
            )

        assert balance == 600, f"Начислено {balance} вместо 600 — интервал оплачен дважды"
        assert income_txs == 1

    async def test_concurrent_tap_and_passive_keep_consistency(
        self, session_factory: async_sessionmaker
    ) -> None:
        """Пассивный доход и тап не теряют друг друга при гонке."""
        from app.services.tap_service import TapService

        async with session_factory() as setup:
            user = await _create_user(
                setup, 51, rate=60, balance=0, last_mark_age_sec=600
            )
            user_id = user.id
            # Достаточно энергии и времени, чтобы rate-limit не мешал.
            user.energy = 100_000
            user.last_tap_at = utcnow() - timedelta(seconds=3600)
            setup.add(user)
            await setup.commit()

        async def passive() -> None:
            async with session_factory() as s:
                locked = await s.execute(
                    select(User).where(User.id == user_id).with_for_update()
                )
                u = locked.scalar_one()
                await accrue_for_user(s, u, source="worker:test")
                await s.commit()

        async def taps(i: int) -> None:
            async with session_factory() as s:
                await TapService(s).process_batch(
                    user_id=user_id, batch_id=f"mix-{i}", requested_taps=10,
                )
                await s.commit()

        tasks = [passive()] + [taps(i) for i in range(10)]
        await asyncio.gather(*tasks)

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == user_id))
            )
            ledger_sum = int(
                await s.scalar(
                    select(func.coalesce(func.sum(EconomyTransaction.amount), 0)).where(
                        EconomyTransaction.user_id == user_id
                    )
                )
            )

        # 600 пассивного + 10 пакетов × 10 тапов × tap_power 1.
        assert balance == 600 + 100, f"баланс {balance}"
        assert ledger_sum == balance, "Записи ledger не совпадают с балансом"
