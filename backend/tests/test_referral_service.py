"""Тесты реферального движка."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.database.models import (
    EconomyTransaction,
    OperationType,
    ReferralRelationship,
    ReferralReward,
    RewardKind,
    User,
)
from app.services.economy_service import EconomyService
from app.services.referral_service import ReferralService


async def _create_user(session: AsyncSession, tg_id: int, **kwargs) -> User:
    user = User(
        tg_id=tg_id,
        referral_code=kwargs.pop("referral_code", f"REF{tg_id}"),
        balance=0,
        **kwargs,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _earn(session: AsyncSession, user: User, amount: int, key: str) -> int:
    """Начисляет деньги через Economy Engine и возвращает id транзакции."""
    result = await EconomyService(session).credit(
        user_id=user.id,
        amount=amount,
        operation_type=OperationType.TAP_REWARD,
        source="test",
        idempotency_key=key,
    )
    await session.commit()
    return result.transaction_id


class TestLink:
    async def test_link_pays_fixed_bonus(self, session: AsyncSession):
        settings = get_settings()
        referrer = await _create_user(session, 1)
        referred = await _create_user(session, 2)
        svc = ReferralService(session)

        result = await svc.link(
            referral_code=referrer.referral_code,
            referred_user_id=referred.id,
            source="deep_link",
        )
        await session.commit()

        assert result.fixed_reward == settings.REFERRAL_BONUS_FIXED
        assert result.replayed is False
        assert int(referrer.balance) == settings.REFERRAL_BONUS_FIXED

    async def test_link_writes_ledger(self, session: AsyncSession):
        referrer = await _create_user(session, 3)
        referred = await _create_user(session, 4)
        svc = ReferralService(session)

        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == referrer.id
                )
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.REFERRAL_BONUS
        assert tx.balance_after == tx.balance_before + tx.amount

    async def test_link_is_idempotent(self, session: AsyncSession):
        referrer = await _create_user(session, 5)
        referred = await _create_user(session, 6)
        svc = ReferralService(session)

        first = await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()
        second = await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        balance = await session.scalar(
            select(User.balance).where(User.id == referrer.id)
        )
        settings = get_settings()
        assert int(balance) == settings.REFERRAL_BONUS_FIXED, "Двойной бонус"

    async def test_self_referral_rejected(self, session: AsyncSession):
        user = await _create_user(session, 7)
        svc = ReferralService(session)

        with pytest.raises(ValidationFailed):
            await svc.link(
                referral_code=user.referral_code, referred_user_id=user.id
            )
        await session.rollback()

    async def test_unknown_code_rejected(self, session: AsyncSession):
        referred = await _create_user(session, 8)
        svc = ReferralService(session)

        with pytest.raises(NotFound):
            await svc.link(
                referral_code="NOPE", referred_user_id=referred.id
            )
        await session.rollback()

    async def test_switching_referrer_rejected(self, session: AsyncSession):
        referrer_a = await _create_user(session, 9, referral_code="AAAA")
        code_a = referrer_a.referral_code
        referrer_b = await _create_user(session, 10, referral_code="BBBB")
        code_b = referrer_b.referral_code
        referred = await _create_user(session, 11)
        referred_id = referred.id
        svc = ReferralService(session)

        await svc.link(referral_code=code_a, referred_user_id=referred_id)
        await session.commit()

        with pytest.raises(Conflict):
            await svc.link(referral_code=code_b, referred_user_id=referred_id)
        await session.rollback()

        count = await session.scalar(
            select(func.count()).select_from(ReferralRelationship).where(
                ReferralRelationship.referred_user_id == referred_id
            )
        )
        assert count == 1

    async def test_empty_code_rejected(self, session: AsyncSession):
        referred = await _create_user(session, 12)
        svc = ReferralService(session)
        with pytest.raises(ValidationFailed):
            await svc.link(referral_code="", referred_user_id=referred.id)
        await session.rollback()


class TestPercentReward:
    async def test_percent_paid_on_eligible_operation(
        self, session: AsyncSession
    ):
        settings = get_settings()
        referrer = await _create_user(session, 20)
        referred = await _create_user(session, 21)
        svc = ReferralService(session)

        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()

        tx_id = await _earn(session, referred, 10_000, "tap-1")

        result = await svc.credit_percent(
            referred_user_id=referred.id,
            amount=10_000,
            operation_type=OperationType.TAP_REWARD,
            source_transaction_id=tx_id,
        )
        await session.commit()

        assert result is not None
        expected = int(10_000 * settings.REFERRAL_BONUS_PERCENT)
        assert result.amount == expected
        assert int(referrer.balance) == settings.REFERRAL_BONUS_FIXED + expected

    async def test_percent_paid_only_once(self, session: AsyncSession):
        referrer = await _create_user(session, 22)
        referred = await _create_user(session, 23)
        svc = ReferralService(session)

        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()

        tx1 = await _earn(session, referred, 10_000, "tap-a")
        first = await svc.credit_percent(
            referred_user_id=referred.id,
            amount=10_000,
            operation_type=OperationType.TAP_REWARD,
            source_transaction_id=tx1,
        )
        await session.commit()
        balance_after_first = int(referrer.balance)

        tx2 = await _earn(session, referred, 50_000, "tap-b")
        second = await svc.credit_percent(
            referred_user_id=referred.id,
            amount=50_000,
            operation_type=OperationType.TAP_REWARD,
            source_transaction_id=tx2,
        )
        await session.commit()

        assert first.replayed is False
        assert second is not None and second.replayed is True
        assert int(referrer.balance) == balance_after_first, (
            "Процент выплачен дважды"
        )

        rewards = await session.scalar(
            select(func.count()).select_from(ReferralReward).where(
                ReferralReward.referred_user_id == referred.id,
                ReferralReward.reward_kind == RewardKind.PERCENT,
            )
        )
        assert rewards == 1

    async def test_percent_skipped_for_ineligible_operation(
        self, session: AsyncSession
    ):
        referrer = await _create_user(session, 24)
        referred = await _create_user(session, 25)
        svc = ReferralService(session)

        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()
        balance_after_link = int(referrer.balance)

        result = await svc.credit_percent(
            referred_user_id=referred.id,
            amount=100_000,
            operation_type=OperationType.UPGRADE_PURCHASE,  # не в списке
            source_transaction_id=1,
        )
        await session.commit()

        assert result is None
        assert int(referrer.balance) == balance_after_link

    async def test_percent_skipped_without_relationship(
        self, session: AsyncSession
    ):
        lone = await _create_user(session, 26)
        svc = ReferralService(session)

        result = await svc.credit_percent(
            referred_user_id=lone.id,
            amount=10_000,
            operation_type=OperationType.TAP_REWARD,
            source_transaction_id=1,
        )
        assert result is None

    async def test_percent_zero_amount_skipped(self, session: AsyncSession):
        referrer = await _create_user(session, 27)
        referred = await _create_user(session, 28)
        svc = ReferralService(session)
        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()

        result = await svc.credit_percent(
            referred_user_id=referred.id,
            amount=0,
            operation_type=OperationType.TAP_REWARD,
            source_transaction_id=1,
        )
        assert result is None


class TestStats:
    async def test_stats_count_referrals_and_earned(
        self, session: AsyncSession
    ):
        settings = get_settings()
        referrer = await _create_user(session, 30)
        svc = ReferralService(session)

        for tg in (31, 32, 33):
            referred = await _create_user(session, tg)
            await svc.link(
                referral_code=referrer.referral_code,
                referred_user_id=referred.id,
            )
            await session.commit()

        stats = await svc.get_referral_stats(referrer.id)
        assert stats["referred_count"] == 3
        assert stats["earned_total"] == 3 * settings.REFERRAL_BONUS_FIXED

    async def test_get_referrer_of(self, session: AsyncSession):
        referrer = await _create_user(session, 34)
        referred = await _create_user(session, 35)
        svc = ReferralService(session)

        assert await svc.get_referrer_of(referred.id) is None
        await svc.link(
            referral_code=referrer.referral_code, referred_user_id=referred.id
        )
        await session.commit()
        assert await svc.get_referrer_of(referred.id) == referrer.id


class TestReferralConcurrency:
    async def test_concurrent_links_pay_once(
        self, session_factory: async_sessionmaker
    ) -> None:
        settings = get_settings()
        async with session_factory() as setup:
            referrer = await _create_user(setup, 40, referral_code="RACE")
            referred = await _create_user(setup, 41)
            referrer_id, referred_id = referrer.id, referred.id

        async def try_link() -> None:
            async with session_factory() as s:
                svc = ReferralService(s)
                try:
                    await svc.link(
                        referral_code="RACE", referred_user_id=referred_id
                    )
                    await s.commit()
                except Conflict:
                    await s.rollback()

        await asyncio.gather(*(try_link() for _ in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == referrer_id))
            )
            rels = await s.scalar(
                select(func.count()).select_from(ReferralRelationship).where(
                    ReferralRelationship.referred_user_id == referred_id
                )
            )
            fixed_rewards = await s.scalar(
                select(func.count()).select_from(ReferralReward).where(
                    ReferralReward.referred_user_id == referred_id,
                    ReferralReward.reward_kind == RewardKind.FIXED,
                )
            )

        assert rels == 1, "Создано несколько связей"
        assert fixed_rewards == 1, "Фиксированный бонус выплачен дважды"
        assert balance == settings.REFERRAL_BONUS_FIXED

    async def test_concurrent_percent_pays_once(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            referrer = await _create_user(setup, 42, referral_code="PCT")
            referred = await _create_user(setup, 43)
            svc = ReferralService(setup)
            await svc.link(
                referral_code="PCT", referred_user_id=referred.id
            )
            await setup.commit()
            referrer_id, referred_id = referrer.id, referred.id
            balance_after_link = int(referrer.balance)

        tx_id = None
        async with session_factory() as s:
            tx_id = await _earn(s, referred, 100_000, "race-tap")

        async def try_percent() -> None:
            async with session_factory() as s:
                svc = ReferralService(s)
                try:
                    await svc.credit_percent(
                        referred_user_id=referred_id,
                        amount=100_000,
                        operation_type=OperationType.TAP_REWARD,
                        source_transaction_id=tx_id,
                    )
                    await s.commit()
                except Conflict:
                    await s.rollback()

        await asyncio.gather(*(try_percent() for _ in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == referrer_id))
            )
            pct_rewards = await s.scalar(
                select(func.count()).select_from(ReferralReward).where(
                    ReferralReward.referred_user_id == referred_id,
                    ReferralReward.reward_kind == RewardKind.PERCENT,
                )
            )

        assert pct_rewards == 1, "Процентный бонус выплачен дважды"
        settings = get_settings()
        expected = balance_after_link + int(100_000 * settings.REFERRAL_BONUS_PERCENT)
        assert balance == expected
