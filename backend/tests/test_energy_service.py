"""Тесты Energy Engine: формула, границы времени, отсутствие потерь."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models import User
from app.database.models.base import utcnow
from app.services.energy_service import (
    compute_restored,
    get_current_energy,
    increase_max_energy,
    settle_energy,
)


class TestComputeRestored:
    """Граничные случаи формулы — без обращения к БД."""

    def test_no_elapsed_time(self):
        assert compute_restored(100, 1000, 0, 3) == (100, 0)

    def test_negative_elapsed_is_ignored(self):
        assert compute_restored(100, 1000, -50, 3) == (100, 0)

    def test_partial_period_not_consumed(self):
        # 4 секунды при периоде 3 -> 1 восстановление, потрачено 3, остаток 1.
        assert compute_restored(0, 1000, 4, 3) == (1, 3)

    def test_exactly_one_period(self):
        assert compute_restored(0, 1000, 3, 3) == (1, 3)

    def test_floor_behaviour(self):
        # 8 // 3 = 2, остаток 2 секунды сохраняется.
        assert compute_restored(0, 1000, 8, 3) == (2, 6)

    def test_capped_at_max_energy(self):
        assert compute_restored(999, 1000, 30, 3) == (1000, 3)

    def test_already_full_returns_nothing(self):
        assert compute_restored(1000, 1000, 3600, 3) == (1000, 0)

    def test_long_absence_capped(self):
        # 10 часов -> 12000 восстановлений, но потолок — max_energy.
        assert compute_restored(0, 1000, 10 * 3600, 3) == (1000, 1000 * 3)

    def test_zero_period_rejected(self):
        import pytest

        with pytest.raises(ValueError):
            compute_restored(0, 1000, 10, 0)


class TestSettleEnergy:
    async def test_energy_restores_after_idle(self, session: AsyncSession):
        user = User(tg_id=1, referral_code="R1", energy=100, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=30)
        session.add(user)
        await session.commit()

        restored = await settle_energy(session, user)
        await session.commit()

        # 30 секунд / 3 = 10 восстановлений.
        assert restored == 110
        assert user.energy == 110

    async def test_remainder_is_preserved(self, session: AsyncSession):
        """Неполный период не теряется при последовательных вызовах."""
        user = User(tg_id=2, referral_code="R2", energy=0, max_energy=1000)
        # 4 секунды: 1 восстановление + 1 секунда остатка.
        user.last_energy_at = utcnow() - timedelta(seconds=4)
        session.add(user)
        await session.commit()

        first = await settle_energy(session, user)
        assert first == 1
        first_mark = user.last_energy_at

        # Сразу после — остатка ещё нет, энергия не меняется, метка стоит.
        second = await settle_energy(session, user)
        assert second == 1
        assert user.last_energy_at == first_mark

    async def test_no_restoration_below_one_period(self, session: AsyncSession):
        user = User(tg_id=3, referral_code="R3", energy=500, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=2)
        session.add(user)
        await session.commit()

        assert await settle_energy(session, user) == 500

    async def test_marker_resets_at_max_energy(self, session: AsyncSession):
        """На максимуме метка обновляется, иначе простой «сгорит» мгновенно."""
        user = User(tg_id=4, referral_code="R4", energy=1000, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=3600)
        session.add(user)
        await session.commit()

        before = user.last_energy_at
        await settle_energy(session, user)
        await session.commit()

        # Метка сдвинулась близко к текущему моменту, а не в прошлое.
        assert user.last_energy_at > before + timedelta(seconds=3500)

    async def test_negative_elapsed_does_not_grant_energy(self, session: AsyncSession):
        user = User(tg_id=5, referral_code="R5", energy=100, max_energy=1000)
        user.last_energy_at = utcnow() + timedelta(seconds=600)  # «будущее»
        session.add(user)
        await session.commit()

        assert await settle_energy(session, user) == 100

    async def test_state_restored_after_restart(self, session: AsyncSession):
        """Энергия считается от сохранённой метки, а не от момента запуска."""
        user = User(tg_id=6, referral_code="R6", energy=0, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=300)
        session.add(user)
        await session.commit()

        # «Перезапуск»: новое чтение того же состояния даёт тот же результат.
        reloaded = (
            await session.execute(select(User).where(User.id == user.id))
        ).scalar_one()
        assert await settle_energy(session, reloaded) == 100  # 300 / 3

    async def test_energy_never_exceeds_max(self, session: AsyncSession):
        user = User(tg_id=7, referral_code="R7", energy=990, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=3600)
        session.add(user)
        await session.commit()

        assert await settle_energy(session, user) == 1000
        assert user.energy <= user.max_energy


class TestMaxEnergyIncrease:
    async def test_increasing_max_extends_bar(self, session: AsyncSession):
        user = User(tg_id=8, referral_code="R8", energy=500, max_energy=1000)
        user.last_energy_at = utcnow()
        session.add(user)
        await session.commit()

        new_max = await increase_max_energy(session, user, 50)
        await session.commit()

        assert new_max == 1050
        assert user.max_energy == 1050

    async def test_idle_time_not_granted_beyond_old_max(
        self, session: AsyncSession
    ):
        """После покупки Cooling Fan простой не выдаёт энергию задним числом."""
        user = User(tg_id=9, referral_code="R9", energy=1000, max_energy=1000)
        # Игрок не заходил час: энергия уже на старом максимуме.
        user.last_energy_at = utcnow() - timedelta(seconds=3600)
        session.add(user)
        await session.commit()

        await increase_max_energy(session, user, 50)
        await session.commit()

        assert user.max_energy == 1050
        assert user.energy == 1000

        # Ключевая проверка: последующий пересчёт НЕ дозаполняет до 1050
        # за счёт часа, проведённого на старом максимуме.
        await settle_energy(session, user)
        await session.commit()
        assert user.energy == 1000, "Простой на старом максимуме засчитан повторно"

    async def test_non_positive_delta_ignored(self, session: AsyncSession):
        user = User(tg_id=10, referral_code="R10", energy=100, max_energy=1000)
        user.last_energy_at = utcnow()
        session.add(user)
        await session.commit()

        assert await increase_max_energy(session, user, 0) == 1000
        assert user.max_energy == 1000


class TestGetCurrentEnergy:
    async def test_returns_value_without_writing(self, session: AsyncSession):
        user = User(tg_id=11, referral_code="R11", energy=100, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=30)
        session.add(user)
        await session.commit()

        value = await get_current_energy(session, user.id)
        await session.rollback()

        assert value == 110

    async def test_unknown_user_returns_zero(self, session: AsyncSession):
        assert await get_current_energy(session, 999_999) == 0
