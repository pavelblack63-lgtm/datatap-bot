"""Тесты UserService: регистрация, стартовый баланс, учёт дней входа."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models import EconomyTransaction, OperationType, User
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.user_service import UserService


class TestRegister:
    async def test_register_creates_user(self, session: AsyncSession):
        svc = UserService(session)
        result = await svc.register(
            tg_id=1001, username="player", first_name="Игрок"
        )
        await session.commit()

        assert result.created is True
        assert result.user.tg_id == 1001
        assert result.user.username == "player"
        assert result.user.referral_code

    async def test_register_grants_start_balance_via_ledger(
        self, session: AsyncSession
    ):
        settings = get_settings()
        svc = UserService(session)
        result = await svc.register(tg_id=1002)
        await session.commit()

        assert int(result.user.balance) == settings.START_BALANCE

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == result.user.id
                )
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.ADMIN_ADJUSTMENT
        assert tx.amount == settings.START_BALANCE
        assert tx.metadata_json.get("reason") == "START_BALANCE"

    async def test_register_is_idempotent(self, session: AsyncSession):
        settings = get_settings()
        svc = UserService(session)

        first = await svc.register(tg_id=1003)
        await session.commit()
        second = await svc.register(tg_id=1003)
        await session.commit()

        assert first.created is True
        assert second.created is False
        assert second.user.id == first.user.id

        balance = await session.scalar(
            select(User.balance).where(User.tg_id == 1003)
        )
        assert int(balance) == settings.START_BALANCE, (
            "Стартовый баланс выдан дважды"
        )

    async def test_register_sets_initial_energy(self, session: AsyncSession):
        settings = get_settings()
        svc = UserService(session)
        result = await svc.register(tg_id=1004)
        await session.commit()

        assert result.user.energy == settings.START_ENERGY
        assert result.user.max_energy == settings.MAX_ENERGY
        assert result.user.tap_power == settings.TAP_POWER_BASE
        assert result.user.login_days == 1

    async def test_unique_tg_id(self, session: AsyncSession):
        svc = UserService(session)
        await svc.register(tg_id=1005)
        await session.commit()

        from sqlalchemy.exc import IntegrityError
        import pytest

        session.add(
            User(tg_id=1005, referral_code="DUPLICATED")
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


class TestRecordLogin:
    async def test_first_login_sets_counter(self, session: AsyncSession):
        svc = UserService(session)
        result = await svc.register(tg_id=2001)
        await session.commit()
        user_id = result.user.id

        days = await svc.record_login(user_id)
        await session.commit()
        assert days == 1

    async def test_same_day_login_does_not_increment(
        self, session: AsyncSession
    ):
        svc = UserService(session)
        result = await svc.register(tg_id=2002)
        await session.commit()
        user_id = result.user.id

        await svc.record_login(user_id)
        await session.commit()
        days = await svc.record_login(user_id)
        await session.commit()

        assert days == 1, "Два входа в один день посчитаны как два дня"

    async def test_new_day_increments(self, session: AsyncSession):
        svc = UserService(session)
        today = utcnow()
        yesterday = today - timedelta(days=1)
        day_before = today - timedelta(days=2)

        result = await svc.register(tg_id=2003, now=day_before)
        await session.commit()
        user_id = result.user.id

        await svc.record_login(user_id, now=yesterday)
        await session.commit()
        days = await svc.record_login(user_id, now=today)
        await session.commit()

        assert days == 3

    async def test_record_login_unknown_user(self, session: AsyncSession):
        svc = UserService(session)
        assert await svc.record_login(999_999) == 0

    async def test_login_days_drives_task_condition(self, session: AsyncSession):
        """Условие LOGIN_DAYS видит актуальное значение после входов."""
        from app.database.models import ConditionType, Task, TaskType
        from app.services.task_service import TaskService

        session.add(
            Task(
                code="LOGIN3",
                title="Войти 3 дня",
                description="",
                task_type=TaskType.ONETIME,
                condition_type=ConditionType.LOGIN_DAYS,
                condition_value=3,
                reward_amount=100,
            )
        )
        await session.commit()

        svc = UserService(session)
        day_before = utcnow() - timedelta(days=2)
        yesterday = utcnow() - timedelta(days=1)
        result = await svc.register(tg_id=2004, now=day_before)
        await session.commit()
        user_id = result.user.id

        await svc.record_login(user_id, now=yesterday)
        await session.commit()
        await svc.record_login(user_id, now=utcnow())
        await session.commit()

        progress = await TaskService(session).list_for_user(user_id)
        task = next(p for p in progress if p.code == "LOGIN3")
        assert task.progress == 3
        assert task.completed is True


class TestGetState:
    async def test_state_settles_energy(self, session: AsyncSession):
        svc = UserService(session)
        result = await svc.register(tg_id=3001)
        await session.commit()
        user_id = result.user.id

        # Энергия потрачена, игрок не заходил 30 секунд.
        user = await session.get(User, user_id)
        user.energy = 100
        user.last_energy_at = utcnow() - timedelta(seconds=30)
        session.add(user)
        await session.commit()

        state = await svc.get_state(user_id)
        energy = int(state.energy)
        await session.rollback()

        # 30 секунд / 3 сек = +10 энергии.
        assert energy == 110

    async def test_unknown_user_raises(self, session: AsyncSession):
        from app.core.exceptions import NotFound
        import pytest

        svc = UserService(session)
        with pytest.raises(NotFound):
            await svc.get_state(999_999)
        await session.rollback()
