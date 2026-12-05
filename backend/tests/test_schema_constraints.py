"""Проверка того, что гарантии схемы действительно работают в PostgreSQL.

Это тесты не бизнес-логики, а инвариантов БД: если они ломаются, защита
от двойных начислений и отрицательных балансов исчезает незаметно.

`_make_user` намеренно НЕ делает flush — момент нарушения ограничения
должен определять сам тест, внутри `pytest.raises`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DATS_SCALE
from app.database.models import (
    EconomyTransaction,
    OperationType,
    ReferralRelationship,
    UpgradeCatalog,
    User,
    UserUpgrade,
)


def _make_user(session: AsyncSession, tg_id: int, **kwargs) -> User:
    user = User(
        tg_id=tg_id,
        referral_code=kwargs.pop("referral_code", f"CODE{tg_id}"),
        **kwargs,
    )
    session.add(user)
    return user


def _ledger(
    session: AsyncSession, user: User, amount: int, before: int, key: str
) -> EconomyTransaction:
    tx = EconomyTransaction(
        user_id=user.id,
        operation_type=OperationType.TAP_REWARD,
        amount=amount,
        balance_before=before,
        balance_after=before + amount,
        source="test",
        idempotency_key=key,
    )
    session.add(tx)
    return tx


class TestUserConstraints:
    async def test_balance_cannot_be_negative(self, session: AsyncSession):
        _make_user(session, 101, balance=-1)
        with pytest.raises(IntegrityError) as exc:
            await session.flush()
        assert "balance_non_negative" in str(exc.value.orig)
        await session.rollback()

    async def test_referral_code_is_unique(self, session: AsyncSession):
        _make_user(session, 1, referral_code="SAME")
        await session.flush()
        _make_user(session, 2, referral_code="SAME")
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async def test_tg_id_is_unique(self, session: AsyncSession):
        _make_user(session, 555)
        await session.flush()
        _make_user(session, 555)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async def test_energy_cannot_be_negative(self, session: AsyncSession):
        _make_user(session, 7, energy=-1)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async def test_max_energy_must_be_positive(self, session: AsyncSession):
        _make_user(session, 8, max_energy=0)
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


class TestLedgerConstraints:
    async def test_balance_consistency_is_enforced(self, session: AsyncSession):
        """balance_after обязан равняться balance_before + amount."""
        user = _make_user(session, 201, balance=1000)
        await session.flush()
        session.add(
            EconomyTransaction(
                user_id=user.id,
                operation_type=OperationType.TAP_REWARD,
                amount=50,
                balance_before=1000,
                balance_after=1099,  # рассинхрон намеренно
                source="test",
                idempotency_key="bad-consistency",
            )
        )
        with pytest.raises(IntegrityError) as exc:
            await session.flush()
        assert "balance_consistent" in str(exc.value.orig)
        await session.rollback()

    async def test_idempotency_key_is_unique(self, session: AsyncSession):
        user = _make_user(session, 202, balance=0)
        await session.flush()
        _ledger(session, user, 100, 0, "dup-key")
        await session.flush()
        _ledger(session, user, 100, 100, "dup-key")
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async def test_ledger_balance_cannot_go_negative(self, session: AsyncSession):
        user = _make_user(session, 203, balance=10)
        await session.flush()
        session.add(
            EconomyTransaction(
                user_id=user.id,
                operation_type=OperationType.UPGRADE_PURCHASE,
                amount=-500,
                balance_before=10,
                balance_after=-490,  # отрицательный результат запрещён CHECK-ом
                source="test",
                idempotency_key="negative-balance",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()

    async def test_unknown_operation_type_rejected(self, session: AsyncSession):
        user = _make_user(session, 204, balance=0)
        await session.flush()
        session.add(
            EconomyTransaction(
                user_id=user.id,
                operation_type="HACKED",
                amount=10,
                balance_before=0,
                balance_after=10,
                source="test",
                idempotency_key="bad-type",
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


class TestReferralConstraints:
    async def test_self_referral_is_rejected(self, session: AsyncSession):
        user = _make_user(session, 301)
        await session.flush()
        session.add(
            ReferralRelationship(referrer_user_id=user.id, referred_user_id=user.id)
        )
        with pytest.raises(IntegrityError) as exc:
            await session.flush()
        assert "no_self_referral" in str(exc.value.orig)
        await session.rollback()

    async def test_user_can_have_only_one_referrer(self, session: AsyncSession):
        referrer_a = _make_user(session, 302, referral_code="AAAA")
        referrer_b = _make_user(session, 303, referral_code="BBBB")
        referred = _make_user(session, 304, referral_code="CCCC")
        await session.flush()

        session.add(
            ReferralRelationship(
                referrer_user_id=referrer_a.id, referred_user_id=referred.id
            )
        )
        await session.flush()

        session.add(
            ReferralRelationship(
                referrer_user_id=referrer_b.id, referred_user_id=referred.id
            )
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()


class TestUpgradeConstraints:
    async def test_one_level_per_user_per_upgrade(self, session: AsyncSession):
        from tests.conftest import seed_catalog

        await seed_catalog(session)
        user = _make_user(session, 401, balance=10_000 * DATS_SCALE)
        await session.flush()

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "ssd")
            )
        ).scalar_one()

        session.add(
            UserUpgrade(user_id=user.id, catalog_id=catalog.id, code="ssd", level=1)
        )
        await session.flush()

        session.add(
            UserUpgrade(user_id=user.id, catalog_id=catalog.id, code="ssd", level=2)
        )
        with pytest.raises(IntegrityError):
            await session.flush()
        await session.rollback()
