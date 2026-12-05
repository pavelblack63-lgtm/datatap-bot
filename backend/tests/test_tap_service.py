"""Тесты Tap Engine: серверный расчёт, идемпотентность, лимиты.

Покрывают сценарии ТЗ §7 и §20 (защита от накрутки).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import ValidationFailed
from app.database.models import EconomyTransaction, OperationType, TapBatch, TapBatchStatus, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.tap_service import TapService, compute_allowed_taps


async def _create_user(session: AsyncSession, tg_id: int, **kwargs) -> User:
    user = User(
        tg_id=tg_id,
        referral_code=f"TAP{tg_id}",
        balance=0,
        last_energy_at=utcnow(),
        **kwargs,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


class TestComputeAllowedTaps:
    """Граничные случаи допустимого числа нажатий — без БД."""

    def test_zero_request(self):
        assert compute_allowed_taps(
            requested=0, energy=100, elapsed_seconds=10, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        ) == (0, "empty_batch")

    def test_negative_request(self):
        assert compute_allowed_taps(
            requested=-5, energy=100, elapsed_seconds=10, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        ) == (0, "empty_batch")

    def test_no_energy(self):
        assert compute_allowed_taps(
            requested=10, energy=0, elapsed_seconds=100, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        ) == (0, "no_energy")

    def test_energy_clamps(self):
        allowed, reason = compute_allowed_taps(
            requested=100, energy=30, elapsed_seconds=1000, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        )
        assert allowed == 30
        assert reason == "insufficient_energy"

    def test_batch_max_clamps(self):
        allowed, reason = compute_allowed_taps(
            requested=1000, energy=10_000, elapsed_seconds=1000, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        )
        assert allowed == 500
        assert reason == "batch_too_large"

    def test_rate_limit_with_burst(self):
        # 0 секунд -> бюджет только из burst (60).
        allowed, reason = compute_allowed_taps(
            requested=500, energy=10_000, elapsed_seconds=0, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        )
        assert allowed == 60
        assert reason == "rate_limited"

    def test_rate_limit_grows_with_time(self):
        # 10 секунд -> 10*12 + 60 = 180.
        allowed, _ = compute_allowed_taps(
            requested=500, energy=10_000, elapsed_seconds=10, tap_power=1,
            batch_max=500, max_per_second=12, burst=60,
        )
        assert allowed == 180

    def test_small_request_passes_untouched(self):
        allowed, reason = compute_allowed_taps(
            requested=5, energy=1000, elapsed_seconds=60, tap_power=3,
            batch_max=500, max_per_second=12, burst=60,
        )
        assert allowed == 5
        assert reason is None

    def test_overflow_guard(self):
        allowed, _ = compute_allowed_taps(
            requested=10**9, energy=10**9, elapsed_seconds=10**9, tap_power=10**9,
            batch_max=10**9, max_per_second=10**9, burst=10**9,
        )
        assert allowed <= 10**9 // 10**9


class TestProcessBatch:
    async def test_basic_tap_rewards(self, session: AsyncSession):
        user = await _create_user(session, 1, energy=1000, tap_power=1)
        svc = TapService(session)

        result = await svc.process_batch(
            user_id=user.id, batch_id="b1", requested_taps=10, sequence=1,
        )
        await session.commit()

        assert result.accepted_taps == 10
        assert result.reward == 10  # tap_power 1 × 10
        assert result.balance == 10
        assert result.energy == 990
        assert result.status == TapBatchStatus.PROCESSED

    async def test_reward_scales_with_tap_power(self, session: AsyncSession):
        user = await _create_user(session, 2, energy=1000, tap_power=5)
        svc = TapService(session)

        result = await svc.process_batch(
            user_id=user.id, batch_id="b2", requested_taps=10,
        )
        await session.commit()

        assert result.reward == 50

    async def test_energy_consumed(self, session: AsyncSession):
        user = await _create_user(session, 3, energy=100, tap_power=1)
        svc = TapService(session)

        await svc.process_batch(user_id=user.id, batch_id="b3", requested_taps=25)
        await session.commit()

        assert user.energy == 75

    async def test_ledger_written(self, session: AsyncSession):
        user = await _create_user(session, 4, energy=1000, tap_power=2)
        svc = TapService(session)

        await svc.process_batch(user_id=user.id, batch_id="b4", requested_taps=7)
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(EconomyTransaction.user_id == user.id)
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.TAP_REWARD
        assert tx.amount == 14
        assert tx.balance_before == 0
        assert tx.balance_after == 14

    async def test_replay_does_not_credit_twice(self, session: AsyncSession):
        """Повторная доставка того же пакета не начисляет деньги."""
        user = await _create_user(session, 5, energy=1000, tap_power=1)
        svc = TapService(session)

        first = await svc.process_batch(
            user_id=user.id, batch_id="same", requested_taps=10,
        )
        await session.commit()

        second = await svc.process_batch(
            user_id=user.id, batch_id="same", requested_taps=10,
        )
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        assert second.reward == first.reward
        assert user.balance == 10, "Двойное начисление при повторе пакета"
        assert user.energy == 990, "Энергия списана дважды"

        count = await session.scalar(
            select(func.count()).select_from(TapBatch).where(
                TapBatch.user_id == user.id
            )
        )
        assert count == 1

    async def test_energy_limit_clamps_batch(self, session: AsyncSession):
        user = await _create_user(session, 6, energy=50, tap_power=1)
        svc = TapService(session)

        result = await svc.process_batch(
            user_id=user.id, batch_id="b6", requested_taps=200,
        )
        await session.commit()

        assert result.accepted_taps == 50
        assert result.reward == 50
        assert result.clamped is True
        assert result.status == TapBatchStatus.PARTIAL
        assert user.energy == 0

    async def test_no_energy_rejects_batch(self, session: AsyncSession):
        user = await _create_user(session, 7, energy=0, tap_power=1)
        svc = TapService(session)

        result = await svc.process_batch(
            user_id=user.id, batch_id="b7", requested_taps=10,
        )
        await session.commit()

        assert result.accepted_taps == 0
        assert result.reward == 0
        assert result.status == TapBatchStatus.REJECTED
        assert result.reject_reason == "no_energy"
        assert user.balance == 0

        # Отклонённый пакет тоже фиксируется — для аналитики анти-чита.
        batch = (
            await session.execute(
                select(TapBatch).where(TapBatch.user_id == user.id)
            )
        ).scalar_one()
        assert batch.status == TapBatchStatus.REJECTED

    async def test_rate_limit_applies_after_burst(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 8, energy=100_000, tap_power=1)
        svc = TapService(session)

        # Первый пакет: elapsed=0 -> бюджет = burst.
        first = await svc.process_batch(
            user_id=user.id, batch_id="r1", requested_taps=10_000,
        )
        await session.commit()
        assert first.accepted_taps == settings.TAP_BURST

        # Второй пакет сразу: почти нет времени, бюджет минимален.
        second = await svc.process_batch(
            user_id=user.id, batch_id="r2", requested_taps=10_000,
        )
        await session.commit()
        assert second.accepted_taps < settings.TAP_BURST + settings.TAP_MAX_PER_SECOND

    async def test_batch_too_large_rejected_size(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 9, energy=10**9, tap_power=1)
        # Достаточное время, чтобы rate-limit не сработал раньше размера пакета.
        user.last_tap_at = utcnow() - timedelta(seconds=3600)
        session.add(user)
        await session.commit()
        svc = TapService(session)

        result = await svc.process_batch(
            user_id=user.id,
            batch_id="huge",
            requested_taps=settings.TAP_BATCH_MAX + 1,
        )
        await session.commit()

        assert result.accepted_taps == settings.TAP_BATCH_MAX
        assert result.reject_reason == "batch_too_large"

    async def test_sequence_recorded(self, session: AsyncSession):
        user = await _create_user(session, 10, energy=1000, tap_power=1)
        svc = TapService(session)

        await svc.process_batch(
            user_id=user.id, batch_id="s1", requested_taps=1, sequence=5,
        )
        await session.commit()

        assert user.last_tap_sequence == 5

    async def test_out_of_order_sequence_still_processed(
        self, session: AsyncSession
    ):
        """Устаревший пакет обрабатывается: причиной может быть сеть."""
        user = await _create_user(session, 11, energy=1000, tap_power=1)
        svc = TapService(session)

        await svc.process_batch(
            user_id=user.id, batch_id="s2", requested_taps=1, sequence=10,
        )
        await session.commit()

        result = await svc.process_batch(
            user_id=user.id, batch_id="s3", requested_taps=1, sequence=3,
        )
        await session.commit()

        assert result.accepted_taps == 1
        assert user.last_tap_sequence == 10  # не откатывается назад

    async def test_invalid_batch_id_rejected(self, session: AsyncSession):
        user = await _create_user(session, 12, energy=1000)
        svc = TapService(session)

        with pytest.raises(ValidationFailed):
            await svc.process_batch(
                user_id=user.id, batch_id="", requested_taps=1,
            )
        await session.rollback()

    async def test_negative_taps_rejected(self, session: AsyncSession):
        user = await _create_user(session, 13, energy=1000)
        svc = TapService(session)

        with pytest.raises(ValidationFailed):
            await svc.process_batch(
                user_id=user.id, batch_id="neg", requested_taps=-1,
            )
        await session.rollback()

    async def test_energy_settles_before_tap(self, session: AsyncSession):
        """Восстановление энергии учитывается перед расчётом лимита."""
        user = await _create_user(session, 14, energy=0, max_energy=1000)
        user.last_energy_at = utcnow() - timedelta(seconds=30)  # +10 энергии
        session.add(user)
        await session.commit()

        svc = TapService(session)
        result = await svc.process_batch(
            user_id=user.id, batch_id="settle", requested_taps=100,
        )
        await session.commit()

        assert result.accepted_taps == 10
        assert result.energy == 0

    async def test_tap_count_accumulates(self, session: AsyncSession):
        user = await _create_user(session, 15, energy=1000, tap_power=1)
        svc = TapService(session)

        await svc.process_batch(user_id=user.id, batch_id="tc1", requested_taps=10)
        await session.commit()
        # Делаем паузу, чтобы прошёл rate-limit бюджет.
        user.last_tap_at = utcnow() - timedelta(seconds=60)
        session.add(user)
        await session.commit()

        await svc.process_batch(user_id=user.id, batch_id="tc2", requested_taps=10)
        await session.commit()

        assert user.tap_count == 20


class TestTapConcurrency:
    async def test_concurrent_same_batch_credits_once(
        self, session_factory: async_sessionmaker
    ) -> None:
        """Двойная доставка пакета в конкурентном режиме даёт одно начисление."""
        async with session_factory() as setup:
            user = await _create_user(setup, 20, energy=100_000, tap_power=1)
            user_id = user.id

        async def send() -> None:
            async with session_factory() as s:
                await TapService(s).process_batch(
                    user_id=user_id, batch_id="race", requested_taps=10,
                )
                await s.commit()

        import asyncio

        await asyncio.gather(*(send() for _ in range(10)))

        async with session_factory() as s:
            balance = await s.scalar(
                select(User.balance).where(User.id == user_id)
            )
            energy = await s.scalar(
                select(User.energy).where(User.id == user_id)
            )
            batches = await s.scalar(
                select(func.count()).select_from(TapBatch).where(
                    TapBatch.user_id == user_id
                )
            )

        assert int(balance) == 10, "Пакет начислен повторно при гонке"
        assert int(energy) == 100_000 - 10
        assert batches == 1
