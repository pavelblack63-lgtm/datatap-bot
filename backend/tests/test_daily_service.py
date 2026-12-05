"""Тесты ежедневных наград: серия, уникальность дня, конкурентность."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import Conflict
from app.database.models import DailyReward, EconomyTransaction, OperationType, User
from app.services.daily_service import (
    DailyRewardService,
    compute_daily_amount,
    next_streak_day,
)
from app.services.economy_service import EconomyService


async def _create_user(session: AsyncSession, tg_id: int) -> User:
    user = User(tg_id=tg_id, referral_code=f"DL{tg_id}", balance=0)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


class TestPureFunctions:
    def test_amount_grows_with_streak(self):
        assert compute_daily_amount(100, 1, 7) == 100
        assert compute_daily_amount(100, 5, 7) == 500

    def test_amount_capped(self):
        assert compute_daily_amount(100, 7, 7) == 700
        assert compute_daily_amount(100, 50, 7) == 700

    def test_invalid_streak_rejected(self):
        with pytest.raises(ValueError):
            compute_daily_amount(100, 0, 7)

    def test_first_claim_is_day_one(self):
        assert next_streak_day(None, 0, date(2026, 1, 5), 48) == 1

    def test_consecutive_day_continues_streak(self):
        assert next_streak_day(date(2026, 1, 4), 3, date(2026, 1, 5), 48) == 4

    def test_gap_resets_streak(self):
        # Пауза 3 дня (> 48 часов) — серия начинается заново.
        assert next_streak_day(date(2026, 1, 1), 9, date(2026, 1, 4), 48) == 1

    def test_same_day_rejected(self):
        with pytest.raises(ValueError):
            next_streak_day(date(2026, 1, 5), 3, date(2026, 1, 5), 48)


class TestClaim:
    async def test_first_claim_pays_base(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 1)
        svc = DailyRewardService(session)

        result = await svc.claim(user.id)
        await session.commit()

        assert result.streak_day == 1
        assert result.amount == settings.DAILY_REWARD_BASE
        assert result.replayed is False
        assert int(user.balance) == settings.DAILY_REWARD_BASE

    async def test_ledger_written(self, session: AsyncSession):
        user = await _create_user(session, 2)
        svc = DailyRewardService(session)

        await svc.claim(user.id)
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(EconomyTransaction.user_id == user.id)
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.DAILY_REWARD
        assert tx.balance_after == tx.balance_before + tx.amount

    async def test_second_claim_same_day_is_replay(self, session: AsyncSession):
        user = await _create_user(session, 3)
        svc = DailyRewardService(session)

        first = await svc.claim(user.id)
        await session.commit()
        second = await svc.claim(user.id)
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        settings = get_settings()
        assert int(balance) == settings.DAILY_REWARD_BASE, "Двойная выдача за день"

    async def test_streak_grows_next_day(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 4)
        svc = DailyRewardService(session)

        day1 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        day2 = day1 + timedelta(days=1)
        day3 = day1 + timedelta(days=2)

        r1 = await svc.claim(user.id, now=day1)
        await session.commit()
        r2 = await svc.claim(user.id, now=day2)
        await session.commit()
        r3 = await svc.claim(user.id, now=day3)
        await session.commit()

        assert r1.streak_day == 1
        assert r2.streak_day == 2
        assert r3.streak_day == 3
        assert r3.amount == 3 * settings.DAILY_REWARD_BASE
        assert int(user.balance) == settings.DAILY_REWARD_BASE * (1 + 2 + 3)

    async def test_gap_resets_streak(self, session: AsyncSession):
        user = await _create_user(session, 5)
        svc = DailyRewardService(session)

        day1 = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        far_day = day1 + timedelta(days=10)

        r1 = await svc.claim(user.id, now=day1)
        await session.commit()
        r2 = await svc.claim(user.id, now=far_day)
        await session.commit()

        assert r1.streak_day == 1
        assert r2.streak_day == 1, "Серия не сброшена после паузы"

    async def test_max_streak_caps_amount(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 6)
        svc = DailyRewardService(session)

        day = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        for i in range(settings.DAILY_REWARD_MAX_STREAK + 3):
            await svc.claim(user.id, now=day + timedelta(days=i))
            await session.commit()

        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        base = settings.DAILY_REWARD_BASE
        cap = settings.DAILY_REWARD_MAX_STREAK
        # 1+2+...+cap + cap за каждый лишний день.
        expected = base * (sum(range(1, cap + 1)) + 3 * cap)
        assert int(balance) == expected

    async def test_status_reflects_state(self, session: AsyncSession):
        user = await _create_user(session, 7)
        svc = DailyRewardService(session)

        before = await svc.get_status(user.id)
        assert before["claimed_today"] is False
        assert before["next_streak_day"] == 1

        await svc.claim(user.id)
        await session.commit()

        after = await svc.get_status(user.id)
        assert after["claimed_today"] is True
        assert after["next_amount"] == 0

    async def test_unknown_user_rejected(self, session: AsyncSession):
        svc = DailyRewardService(session)
        with pytest.raises(Exception):
            await svc.claim(999_999)
        await session.rollback()


class TestDailyConcurrency:
    async def test_concurrent_claims_pay_once(
        self, session_factory: async_sessionmaker
    ) -> None:
        settings = get_settings()
        async with session_factory() as setup:
            user = await _create_user(setup, 20)
            user_id = user.id

        async def try_claim() -> None:
            async with session_factory() as s:
                try:
                    await DailyRewardService(s).claim(user_id)
                    await s.commit()
                except Conflict:
                    await s.rollback()

        await asyncio.gather(*(try_claim() for _ in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == user_id))
            )
            rows = await s.scalar(
                select(func.count()).select_from(DailyReward).where(
                    DailyReward.user_id == user_id
                )
            )
            txs = await s.scalar(
                select(func.count()).select_from(EconomyTransaction).where(
                    EconomyTransaction.user_id == user_id,
                    EconomyTransaction.operation_type == OperationType.DAILY_REWARD,
                )
            )

        assert rows == 1, "Запись о награде создана дважды"
        assert txs == 1, "Начисление проведено дважды"
        assert balance == settings.DAILY_REWARD_BASE

    async def test_unique_constraint_on_date(self, session: AsyncSession):
        user = await _create_user(session, 21)
        today = date(2026, 3, 1)

        # Фиктивная запись ledger для FK daily_rewards.transaction_id.
        tx = EconomyTransaction(
            user_id=user.id,
            operation_type=OperationType.DAILY_REWARD,
            amount=100,
            balance_before=0,
            balance_after=100,
            source="test",
            idempotency_key=f"dummy-{user.id}",
        )
        session.add(tx)
        await session.flush()

        session.add(
            DailyReward(
                user_id=user.id, reward_date=today, streak_day=1,
                amount=100, transaction_id=tx.id,
            )
        )
        await session.flush()
        session.add(
            DailyReward(
                user_id=user.id, reward_date=today, streak_day=2,
                amount=200, transaction_id=tx.id,
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()
