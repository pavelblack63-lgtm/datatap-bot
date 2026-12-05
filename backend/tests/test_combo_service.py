"""Тесты комбо-кодов: валидность, лимиты, идемпотентность."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.database.models import ComboCode, OperationType, User, UserComboClaim
from app.services.combo_service import ComboService, compute_combo_reward


async def _create_user(session: AsyncSession, tg_id: int) -> User:
    user = User(tg_id=tg_id, referral_code=f"CB{tg_id}", balance=0)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


def _make_code(
    code: str = "WIN",
    *,
    bonus_amount: int = 0,
    multiplier: str = "2.0",
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
    max_claims: int = 1,
    max_total: int | None = None,
) -> ComboCode:
    from app.database.models.base import utcnow

    now = utcnow()
    return ComboCode(
        code=code,
        description="тест",
        bonus_amount=bonus_amount,
        bonus_multiplier=Decimal(multiplier),
        valid_from=valid_from or now - timedelta(hours=1),
        valid_until=valid_until or now + timedelta(hours=1),
        max_claims_per_user=max_claims,
        max_total_claims=max_total,
    )


class TestComputeReward:
    def test_multiplier_applies_to_base(self):
        settings = get_settings()
        reward = compute_combo_reward(
            bonus_amount=0, bonus_multiplier=Decimal("2.5"),
            base_reward=settings.COMBO_BASE_REWARD,
        )
        assert reward == settings.COMBO_BASE_REWARD * 5 // 2

    def test_fixed_amount_has_priority(self):
        reward = compute_combo_reward(
            bonus_amount=777, bonus_multiplier=Decimal("9.9"),
            base_reward=1000,
        )
        assert reward == 777

    def test_fractional_multiplier_floors(self):
        reward = compute_combo_reward(
            bonus_amount=0, bonus_multiplier=Decimal("1.5"),
            base_reward=101,
        )
        assert reward == 151  # 151.5 -> 151

    def test_zero_multiplier_returns_zero(self):
        assert compute_combo_reward(
            bonus_amount=0, bonus_multiplier=Decimal("0"), base_reward=1000
        ) == 0


class TestClaim:
    async def test_valid_code_pays(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 1)
        session.add(_make_code("WIN", multiplier="3.0"))
        await session.commit()
        svc = ComboService(session)

        result = await svc.claim(user_id=user.id, code="WIN")
        await session.commit()

        assert result.reward == settings.COMBO_BASE_REWARD * 3
        assert result.replayed is False
        assert int(user.balance) == result.reward

    async def test_fixed_bonus_code(self, session: AsyncSession):
        user = await _create_user(session, 2)
        session.add(_make_code("FIXED", bonus_amount=5000))
        await session.commit()
        svc = ComboService(session)

        result = await svc.claim(user_id=user.id, code="FIXED")
        await session.commit()
        assert result.reward == 5000

    async def test_ledger_written(self, session: AsyncSession):
        from app.database.models import EconomyTransaction

        user = await _create_user(session, 3)
        session.add(_make_code("LEDGER"))
        await session.commit()
        svc = ComboService(session)

        await svc.claim(user_id=user.id, code="LEDGER")
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == user.id
                )
            )
        ).scalar_one()
        assert tx.operation_type == OperationType.COMBO_REWARD
        assert tx.balance_after == tx.balance_before + tx.amount

    async def test_repeat_claim_is_replay(self, session: AsyncSession):
        user = await _create_user(session, 4)
        session.add(_make_code("REP"))
        await session.commit()
        svc = ComboService(session)

        first = await svc.claim(user_id=user.id, code="REP")
        await session.commit()
        second = await svc.claim(user_id=user.id, code="REP")
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        assert int(balance) == first.reward, "Комбо выдано дважды"

    async def test_expired_code_rejected(self, session: AsyncSession):
        user = await _create_user(session, 5)
        now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        session.add(
            _make_code(
                "OLD",
                valid_from=now - timedelta(days=2),
                valid_until=now - timedelta(days=1),
            )
        )
        await session.commit()
        svc = ComboService(session)

        with pytest.raises(Conflict):
            await svc.claim(user_id=user.id, code="OLD", now=now)
        await session.rollback()

    async def test_not_yet_valid_code_rejected(self, session: AsyncSession):
        user = await _create_user(session, 6)
        now = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
        session.add(
            _make_code(
                "FUTURE",
                valid_from=now + timedelta(days=1),
                valid_until=now + timedelta(days=2),
            )
        )
        await session.commit()
        svc = ComboService(session)

        with pytest.raises(Conflict):
            await svc.claim(user_id=user.id, code="FUTURE", now=now)
        await session.rollback()

    async def test_inactive_code_rejected(self, session: AsyncSession):
        user = await _create_user(session, 7)
        code = _make_code("OFF")
        code.is_active = False
        session.add(code)
        await session.commit()
        svc = ComboService(session)

        with pytest.raises(Conflict):
            await svc.claim(user_id=user.id, code="OFF")
        await session.rollback()

    async def test_unknown_code_rejected(self, session: AsyncSession):
        user = await _create_user(session, 8)
        await session.commit()
        svc = ComboService(session)

        with pytest.raises(NotFound):
            await svc.claim(user_id=user.id, code="GHOST")
        await session.rollback()

    async def test_empty_code_rejected(self, session: AsyncSession):
        user = await _create_user(session, 9)
        svc = ComboService(session)
        with pytest.raises(ValidationFailed):
            await svc.claim(user_id=user.id, code="")
        await session.rollback()

    async def test_total_claims_limit(self, session: AsyncSession):
        session.add(_make_code("LTD", max_total=1, bonus_amount=100))
        await session.commit()
        svc = ComboService(session)

        user_a = await _create_user(session, 10)
        user_b = await _create_user(session, 11)
        user_b_id = user_b.id

        await svc.claim(user_id=user_a.id, code="LTD")
        await session.commit()

        with pytest.raises(Conflict):
            await svc.claim(user_id=user_b_id, code="LTD")
        await session.rollback()

        balance_b = await session.scalar(
            select(User.balance).where(User.id == user_b_id)
        )
        assert int(balance_b) == 0

    async def test_one_claim_per_user_enforced(self, session: AsyncSession):
        """Схема UNIQUE(user_id, combo_id): одна активация кода на игрока.

        Повторный запрос идемпотентен — возвращает первую награду.
        """
        session.add(_make_code("MULTI", max_claims=1, bonus_amount=100))
        await session.commit()
        svc = ComboService(session)
        user = await _create_user(session, 12)

        first = await svc.claim(user_id=user.id, code="MULTI")
        await session.commit()
        second = await svc.claim(user_id=user.id, code="MULTI")
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True

        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        assert int(balance) == 100, "Комбо выдано дважды"

        claims = await session.scalar(
            select(func.count()).select_from(UserComboClaim).where(
                UserComboClaim.user_id == user.id
            )
        )
        assert claims == 1

    async def test_get_active_lists_codes(self, session: AsyncSession):
        from app.database.models.base import utcnow

        now = utcnow()
        session.add(
            _make_code(
                "A", bonus_amount=100,
                valid_from=now - timedelta(hours=1),
                valid_until=now + timedelta(hours=1),
            )
        )
        session.add(
            _make_code(
                "B",
                valid_from=now - timedelta(days=2),
                valid_until=now - timedelta(days=1),
            )
        )
        await session.commit()
        svc = ComboService(session)

        active = await svc.get_active(now=now)
        assert [c["code"] for c in active] == ["A"]


class TestComboConcurrency:
    async def test_total_limit_not_exceeded_under_race(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            setup.add(_make_code("RACE", max_total=1, bonus_amount=100))
            await setup.commit()

        async def try_claim(tg: int) -> None:
            async with session_factory() as s:
                user = await _create_user(s, 100 + tg)
                user_id = user.id
                try:
                    await ComboService(s).claim(user_id=user_id, code="RACE")
                    await s.commit()
                except (Conflict, NotFound):
                    await s.rollback()

        await asyncio.gather(*(try_claim(i) for i in range(8)))

        async with session_factory() as s:
            claims = await s.scalar(
                select(func.count()).select_from(UserComboClaim)
            )
            paid = await s.scalar(
                select(func.coalesce(func.sum(UserComboClaim.reward_amount), 0))
            )

        assert claims == 1, "Лимит total_claims превышен при гонке"
        assert int(paid) == 100

    async def test_two_users_can_claim_same_code(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            setup.add(_make_code("SHARED", bonus_amount=250))
            await setup.commit()

        async def claim(tg: int) -> None:
            async with session_factory() as s:
                user = await _create_user(s, tg)
                await ComboService(s).claim(user_id=user.id, code="SHARED")
                await s.commit()

        await asyncio.gather(claim(200), claim(201))

        async with session_factory() as s:
            claims = await s.scalar(
                select(func.count()).select_from(UserComboClaim)
            )
            total = await s.scalar(
                select(func.coalesce(func.sum(UserComboClaim.reward_amount), 0))
            )

        assert claims == 2
        assert int(total) == 500
