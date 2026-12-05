"""Тесты заданий: серверная проверка условий, выдача, сбросы."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.database.models import (
    ConditionType,
    EconomyTransaction,
    OperationType,
    ReferralRelationship,
    Task,
    TaskType,
    UpgradeCatalog,
    User,
    UserUpgrade,
)
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.task_service import TaskService
from app.database.models import DEFAULT_UPGRADES


async def _create_user(session: AsyncSession, tg_id: int, **kwargs) -> User:
    balance = kwargs.pop("balance", 0)
    user = User(
        tg_id=tg_id,
        referral_code=f"TSK{tg_id}",
        balance=0,
        last_energy_at=utcnow(),
        **kwargs,
    )
    session.add(user)
    await session.flush()
    if balance:
        # Стартовый баланс — через Economy Engine, чтобы сохранить
        # инвариант «баланс == сумма ledger».
        await EconomyService(session).credit(
            user_id=user.id,
            amount=balance,
            operation_type=OperationType.ADMIN_ADJUSTMENT,
            source="system:signup",
            idempotency_key=f"signup-{tg_id}",
        )
    await session.commit()
    await session.refresh(user)
    return user


def _make_task(
    code: str,
    *,
    condition: str = ConditionType.TAPS_TOTAL,
    target: str | None = None,
    value: int = 100,
    reward: int = 500,
    task_type: str = TaskType.ONETIME,
    max_claims: int = 1,
    resets_daily: bool = False,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
) -> Task:
    return Task(
        code=code,
        title=f"Задание {code}",
        description="тест",
        task_type=task_type,
        condition_type=condition,
        condition_target=target,
        condition_value=value,
        reward_amount=reward,
        max_claims_per_user=max_claims,
        resets_daily=resets_daily,
        valid_from=valid_from,
        valid_until=valid_until,
    )


class TestConditionEvaluation:
    async def test_taps_total(self, session: AsyncSession):
        session.add(_make_task("T1", condition=ConditionType.TAPS_TOTAL, value=100))
        await session.commit()
        user = await _create_user(session, 1, tap_count=150)

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t1 = next(p for p in progress if p.code == "T1")
        assert t1.progress == 150
        assert t1.completed is True
        assert t1.claimable is True

    async def test_balance_at_least(self, session: AsyncSession):
        session.add(
            _make_task("T2", condition=ConditionType.BALANCE_AT_LEAST, value=1000)
        )
        await session.commit()
        user = await _create_user(session, 2, balance=500)

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t2 = next(p for p in progress if p.code == "T2")
        assert t2.progress == 500
        assert t2.completed is False
        assert t2.claimable is False

    async def test_earned_total(self, session: AsyncSession):
        session.add(
            _make_task("T3", condition=ConditionType.EARNED_TOTAL, value=5000)
        )
        await session.commit()
        user = await _create_user(session, 3, total_earned=7000)

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t3 = next(p for p in progress if p.code == "T3")
        assert t3.completed is True

    async def test_upgrade_level(self, session: AsyncSession):
        for item in DEFAULT_UPGRADES:
            session.add(UpgradeCatalog(**item))
        session.add(
            _make_task(
                "T4",
                condition=ConditionType.UPGRADE_LEVEL,
                target="ssd",
                value=3,
            )
        )
        await session.commit()
        user = await _create_user(session, 4)

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "ssd")
            )
        ).scalar_one()
        session.add(
            UserUpgrade(user_id=user.id, catalog_id=catalog.id, code="ssd", level=2)
        )
        await session.commit()

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t4 = next(p for p in progress if p.code == "T4")
        assert t4.progress == 2
        assert t4.completed is False

    async def test_upgrade_owned(self, session: AsyncSession):
        for item in DEFAULT_UPGRADES:
            session.add(UpgradeCatalog(**item))
        session.add(
            _make_task(
                "T5",
                condition=ConditionType.UPGRADE_OWNED,
                target="cooling",
                value=1,
            )
        )
        await session.commit()
        user = await _create_user(session, 5)

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "cooling")
            )
        ).scalar_one()
        session.add(
            UserUpgrade(
                user_id=user.id, catalog_id=catalog.id, code="cooling", level=1
            )
        )
        await session.commit()

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t5 = next(p for p in progress if p.code == "T5")
        assert t5.completed is True

    async def test_referrals_count(self, session: AsyncSession):
        session.add(
            _make_task(
                "T6", condition=ConditionType.REFERRALS_COUNT, value=2
            )
        )
        await session.commit()
        user = await _create_user(session, 6)
        friend_a = await _create_user(session, 7)
        friend_b = await _create_user(session, 8)

        for friend in (friend_a, friend_b):
            session.add(
                ReferralRelationship(
                    referrer_user_id=user.id, referred_user_id=friend.id
                )
            )
        await session.commit()

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t6 = next(p for p in progress if p.code == "T6")
        assert t6.progress == 2
        assert t6.completed is True

    async def test_login_days(self, session: AsyncSession):
        session.add(
            _make_task("T7", condition=ConditionType.LOGIN_DAYS, value=3)
        )
        await session.commit()
        user = await _create_user(session, 9, login_days=3)

        svc = TaskService(session)
        progress = await svc.list_for_user(user.id)
        t7 = next(p for p in progress if p.code == "T7")
        assert t7.completed is True


class TestClaim:
    async def test_claim_pays_reward(self, session: AsyncSession):
        session.add(
            _make_task("C1", condition=ConditionType.TAPS_TOTAL, value=10, reward=777)
        )
        await session.commit()
        user = await _create_user(session, 10, tap_count=50)

        svc = TaskService(session)
        result = await svc.claim(user.id, "C1")
        await session.commit()

        assert result.reward == 777
        assert result.claims_count == 1
        assert int(user.balance) == 777

    async def test_ledger_written(self, session: AsyncSession):
        session.add(_make_task("C2", condition=ConditionType.TAPS_TOTAL, value=1))
        await session.commit()
        user = await _create_user(session, 11, tap_count=10)

        svc = TaskService(session)
        await svc.claim(user.id, "C2")
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == user.id
                )
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.TASK_REWARD

    async def test_double_claim_rejected(self, session: AsyncSession):
        session.add(_make_task("C3", condition=ConditionType.TAPS_TOTAL, value=1))
        await session.commit()
        user = await _create_user(session, 12, tap_count=10)

        svc = TaskService(session)
        await svc.claim(user.id, "C3")
        await session.commit()
        user_id = user.id

        with pytest.raises(Conflict):
            await svc.claim(user_id, "C3")
        await session.rollback()

        balance = await session.scalar(select(User.balance).where(User.id == user_id))
        assert int(balance) == 500, "Награда выдана дважды"

    async def test_condition_not_met_rejected(self, session: AsyncSession):
        session.add(
            _make_task("C4", condition=ConditionType.TAPS_TOTAL, value=1000)
        )
        await session.commit()
        user = await _create_user(session, 13, tap_count=5)

        svc = TaskService(session)
        with pytest.raises(ValidationFailed):
            await svc.claim(user.id, "C4")
        await session.rollback()

    async def test_unknown_task_rejected(self, session: AsyncSession):
        user = await _create_user(session, 14)
        svc = TaskService(session)
        with pytest.raises(NotFound):
            await svc.claim(user.id, "GHOST")
        await session.rollback()

    async def test_inactive_task_rejected(self, session: AsyncSession):
        task = _make_task("C5", condition=ConditionType.TAPS_TOTAL, value=1)
        task.is_active = False
        session.add(task)
        await session.commit()
        user = await _create_user(session, 15, tap_count=10)

        svc = TaskService(session)
        with pytest.raises(Conflict):
            await svc.claim(user.id, "C5")
        await session.rollback()

    async def test_validity_window(self, session: AsyncSession):
        now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        session.add(
            _make_task(
                "C6",
                condition=ConditionType.TAPS_TOTAL,
                value=1,
                valid_from=now + timedelta(days=1),
                valid_until=now + timedelta(days=2),
            )
        )
        await session.commit()
        user = await _create_user(session, 16, tap_count=10)

        svc = TaskService(session)
        # Вне окна: не видно в списке.
        progress = await svc.list_for_user(user.id, now=now)
        assert all(p.code != "C6" for p in progress)

        with pytest.raises(Conflict):
            await svc.claim(user.id, "C6", now=now)
        await session.rollback()

    async def test_repeatable_task_allows_multiple_claims(
        self, session: AsyncSession
    ):
        session.add(
            _make_task(
                "C7",
                condition=ConditionType.TAPS_TOTAL,
                value=1,
                reward=100,
                task_type=TaskType.DAILY,
                max_claims=3,
            )
        )
        await session.commit()
        user = await _create_user(session, 17, tap_count=10)

        svc = TaskService(session)
        for _ in range(3):
            await svc.claim(user.id, "C7")
            await session.commit()

        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        assert int(balance) == 300

        with pytest.raises(Conflict):
            await svc.claim(user.id, "C7")
        await session.rollback()

    async def test_daily_task_resets_progress(self, session: AsyncSession):
        session.add(
            _make_task(
                "C8",
                condition=ConditionType.BALANCE_AT_LEAST,
                value=100,
                reward=10,
                task_type=TaskType.DAILY,
                max_claims=1,
                resets_daily=True,
            )
        )
        await session.commit()
        user = await _create_user(session, 18, balance=500)

        svc = TaskService(session)
        await svc.claim(user.id, "C8")
        await session.commit()

        # Следующий день: прогресс и лимит получения сбрасываются.
        tomorrow = utcnow() + timedelta(days=1)
        progress = await svc.list_for_user(user.id, now=tomorrow)
        t8 = next(p for p in progress if p.code == "C8")
        assert t8.claims_count == 0
        assert t8.claimable is True

        result = await svc.claim(user.id, "C8", now=tomorrow)
        await session.commit()
        assert result.claims_count == 1
        assert int(user.balance) == 520


class TestClaimConcurrency:
    async def test_concurrent_claims_pay_once(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            setup.add(
                _make_task(
                    "RACE",
                    condition=ConditionType.TAPS_TOTAL,
                    value=1,
                    reward=999,
                )
            )
            await setup.commit()
            user = await _create_user(setup, 30, tap_count=100)
            user_id = user.id

        async def try_claim() -> None:
            async with session_factory() as s:
                try:
                    await TaskService(s).claim(user_id, "RACE")
                    await s.commit()
                except Conflict:
                    await s.rollback()

        await asyncio.gather(*(try_claim() for _ in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == user_id))
            )
            txs = await s.scalar(
                select(func.count()).select_from(EconomyTransaction).where(
                    EconomyTransaction.user_id == user_id,
                    EconomyTransaction.operation_type == OperationType.TASK_REWARD,
                )
            )

        assert txs == 1, "Награда за задание проведена дважды"
        assert balance == 999
