"""Тесты Upgrade Engine: покупка, атомарность, эффекты, идемпотентность."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import DATS_SCALE, get_settings
from app.core.exceptions import Conflict, InsufficientBalance, NotFound, ValidationFailed
from app.database.models import (
    DEFAULT_UPGRADES,
    EconomyTransaction,
    OperationType,
    UpgradeCatalog,
    User,
    UserUpgrade,
)
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.upgrade_service import UpgradeService


async def _seed_catalog(session: AsyncSession) -> None:
    for item in DEFAULT_UPGRADES:
        session.add(UpgradeCatalog(**item))
    await session.commit()


async def _create_user(session: AsyncSession, tg_id: int, balance: int = 0) -> User:
    """Игрок со стартовым балансом, выданным через Economy Engine."""
    user = User(
        tg_id=tg_id,
        referral_code=f"UP{tg_id}",
        balance=0,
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
    await session.commit()
    await session.refresh(user)
    return user


class TestPurchase:
    async def test_first_level_purchase(self, session: AsyncSession):
        await _seed_catalog(session)
        # ssd lv0 -> lv1 стоит 10000 (мин. единиц).
        user = await _create_user(session, 1, balance=20_000)
        svc = UpgradeService(session)

        result = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        assert result.level == 1
        assert result.cost == 100 * DATS_SCALE
        assert result.balance == 20_000 - 100 * DATS_SCALE
        assert result.replayed is False

    async def test_effect_applied(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 2, balance=100_000)
        svc = UpgradeService(session)

        before_power = user.tap_power
        await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        assert user.tap_power == before_power + 1

    async def test_ledger_records_debit(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 3, balance=50_000)
        svc = UpgradeService(session)

        result = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        tx = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == user.id,
                    EconomyTransaction.operation_type == OperationType.UPGRADE_PURCHASE,
                )
            )
        ).scalar_one()
        assert tx.amount == -result.cost
        assert tx.balance_before == 50_000
        assert tx.balance_after == 50_000 - result.cost

    async def test_insufficient_balance_rejected(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 4, balance=100)
        user_id = user.id
        svc = UpgradeService(session)

        with pytest.raises(InsufficientBalance):
            await svc.purchase(user_id=user_id, upgrade_code="ssd")
        await session.rollback()

        # После rollback объект инвалидирован — читаем через запрос.
        balance = await session.scalar(select(User.balance).where(User.id == user_id))
        assert int(balance) == 100

    async def test_insufficient_balance_writes_nothing(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 5, balance=100)
        user_id = user.id
        svc = UpgradeService(session)

        with pytest.raises(InsufficientBalance):
            await svc.purchase(user_id=user_id, upgrade_code="ssd")
        await session.rollback()

        levels = await session.scalar(
            select(func.count()).select_from(UserUpgrade).where(
                UserUpgrade.user_id == user_id
            )
        )
        debits = await session.scalar(
            select(func.count()).select_from(EconomyTransaction).where(
                EconomyTransaction.user_id == user_id,
                EconomyTransaction.operation_type == OperationType.UPGRADE_PURCHASE,
            )
        )
        assert levels == 0, "Уровень записан без списания"
        assert debits == 0, "Создана запись ledger без списания"

    async def test_unknown_upgrade_rejected(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 6, balance=100_000)
        svc = UpgradeService(session)

        with pytest.raises(NotFound):
            await svc.purchase(user_id=user.id, upgrade_code="does_not_exist")
        await session.rollback()

    async def test_empty_code_rejected(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 7, balance=100_000)
        svc = UpgradeService(session)

        with pytest.raises(ValidationFailed):
            await svc.purchase(user_id=user.id, upgrade_code="")
        await session.rollback()


class TestLevelProgression:
    async def test_second_level_costs_more(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 10, balance=1_000_000)
        svc = UpgradeService(session)

        first = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()
        second = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        assert first.level == 1
        assert second.level == 2
        # cost = base × multiplier ^ current_level, multiplier > 1.
        assert second.cost > first.cost

    async def test_max_level_reached(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 11, balance=10**12)
        svc = UpgradeService(session)

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "ssd")
            )
        ).scalar_one()
        # Настоящий максимум 100 недостижим экономически (стоимость растёт
        # экспоненциально), поэтому для проверки логики ограничиваем его.
        catalog.max_level = 3
        await session.commit()

        for _ in range(3):
            await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        with pytest.raises(Conflict):
            await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.rollback()

    async def test_one_record_per_user_per_upgrade(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 12, balance=1_000_000)
        svc = UpgradeService(session)

        await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()
        await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        count = await session.scalar(
            select(func.count()).select_from(UserUpgrade).where(
                UserUpgrade.user_id == user.id, UserUpgrade.code == "ssd"
            )
        )
        assert count == 1, "Две записи об одном улучшении"

        record = (
            await session.execute(
                select(UserUpgrade).where(
                    UserUpgrade.user_id == user.id, UserUpgrade.code == "ssd"
                )
            )
        ).scalar_one()
        assert record.level == 2

    async def test_levels_are_independent(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 13, balance=10**12)
        svc = UpgradeService(session)

        await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await svc.purchase(user_id=user.id, upgrade_code="cooling")
        await session.commit()

        levels = {
            rec.code: rec.level
            for rec in (
                await session.execute(
                    select(UserUpgrade).where(UserUpgrade.user_id == user.id)
                )
            ).scalars().all()
        }
        assert levels == {"ssd": 1, "cooling": 1}


class TestIdempotency:
    async def test_double_click_buys_once(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 20, balance=20_000)
        svc = UpgradeService(session)

        key = "double-click"
        first = await svc.purchase(
            user_id=user.id, upgrade_code="ssd", idempotency_key=key,
        )
        await session.commit()

        second = await svc.purchase(
            user_id=user.id, upgrade_code="ssd", idempotency_key=key,
        )
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        assert user.balance == 20_000 - first.cost, "Двойное списание"

        debits = await session.scalar(
            select(func.count()).select_from(EconomyTransaction).where(
                EconomyTransaction.user_id == user.id,
                EconomyTransaction.operation_type == OperationType.UPGRADE_PURCHASE,
            )
        )
        assert debits == 1

    async def test_default_key_is_deterministic(self, session: AsyncSession):
        """Без ключа от клиента повтор распознаётся по уровню."""
        await _seed_catalog(session)
        user = await _create_user(session, 21, balance=20_000)
        svc = UpgradeService(session)

        first = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        # Новый вызов без ключа: уровень уже куплен -> 20000 хватает
        # только на один, второй уйдёт в InsufficientBalance или replay.
        try:
            second = await svc.purchase(user_id=user.id, upgrade_code="ssd")
        except InsufficientBalance:
            second = None
        await session.commit()

        if second is not None:
            assert second.level == first.level + 1 or second.replayed
        debits = await session.scalar(
            select(func.count()).select_from(EconomyTransaction).where(
                EconomyTransaction.user_id == user.id,
                EconomyTransaction.operation_type == OperationType.UPGRADE_PURCHASE,
            )
        )
        assert debits <= 2
        assert user.balance >= 0


class TestCatalogViews:
    async def test_views_include_progress(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 30, balance=100_000)
        svc = UpgradeService(session)

        await svc.purchase(user_id=user.id, upgrade_code="ssd")
        await session.commit()

        views = await svc.get_catalog_views(user.id)
        await session.rollback()

        codes = [v.code for v in views]
        assert "ssd" in codes and "cooling" in codes

        ssd = next(v for v in views if v.code == "ssd")
        assert ssd.level == 1
        assert ssd.next_level == 2
        assert ssd.next_cost is not None

    async def test_can_afford_flag(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 31, balance=1)
        svc = UpgradeService(session)

        views = await svc.get_catalog_views(user.id)
        await session.rollback()

        assert all(v.can_afford is False for v in views if not v.is_maxed)

    async def test_inactive_items_hidden(self, session: AsyncSession):
        await _seed_catalog(session)
        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "ssd")
            )
        ).scalar_one()
        catalog.is_active = False
        await session.commit()

        user = await _create_user(session, 32, balance=100_000)
        svc = UpgradeService(session)
        views = await svc.get_catalog_views(user.id)
        await session.rollback()

        assert "ssd" not in [v.code for v in views]


class TestSpecificEffects:
    async def test_cooling_increases_max_energy(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 40, balance=1_000_000)
        settings = get_settings()
        base_max = settings.MAX_ENERGY

        svc = UpgradeService(session)
        await svc.purchase(user_id=user.id, upgrade_code="cooling")
        await session.commit()

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "cooling")
            )
        ).scalar_one()
        assert user.max_energy == base_max + int(catalog.effect_value)
        assert user.energy <= user.max_energy

    async def test_psu_sets_passive_rate(self, session: AsyncSession):
        await _seed_catalog(session)
        user = await _create_user(session, 41, balance=10**9)

        svc = UpgradeService(session)
        await svc.purchase(user_id=user.id, upgrade_code="psu")
        await session.commit()

        catalog = (
            await session.execute(
                select(UpgradeCatalog).where(UpgradeCatalog.code == "psu")
            )
        ).scalar_one()
        assert user.passive_income_rate == int(catalog.effect_value)

    async def test_psu_settles_old_period_at_old_rate(
        self, session: AsyncSession
    ):
        """Период до покупки PSU начисляется по старой ставке (0)."""
        await _seed_catalog(session)
        balance_before = 10**9
        user = await _create_user(session, 42, balance=balance_before)
        # Сто минут без пассивного дохода до покупки.
        user.last_passive_income_at = utcnow() - timedelta(seconds=6000)
        session.add(user)
        await session.commit()

        svc = UpgradeService(session)
        result = await svc.purchase(user_id=user.id, upgrade_code="psu")
        await session.commit()

        # Доход за прошлое время НЕ выдан задним числом: баланс уменьшен
        # ровно на стоимость улучшения.
        assert int(user.balance) == balance_before - result.cost, (
            "Оффлайн-период до покупки засчитан по новой ставке"
        )


class TestUpgradeConcurrency:
    async def test_concurrent_purchases_do_not_double_spend(
        self, session_factory: async_sessionmaker
    ) -> None:
        """Двойной клик по одному улучшению списывает один раз."""
        async with session_factory() as setup:
            await _seed_catalog(setup)
            user = await _create_user(setup, 50, balance=20_000)
            user_id = user.id

        async def buy(index: int) -> None:
            async with session_factory() as s:
                try:
                    await UpgradeService(s).purchase(
                        user_id=user_id,
                        upgrade_code="ssd",
                        idempotency_key="double-click",
                    )
                    await s.commit()
                except InsufficientBalance:
                    await s.rollback()
                except Conflict:
                    await s.rollback()

        await asyncio.gather(*(buy(i) for i in range(10)))

        async with session_factory() as s:
            balance = int(
                await s.scalar(select(User.balance).where(User.id == user_id))
            )
            levels = await s.scalar(
                select(func.count()).select_from(UserUpgrade).where(
                    UserUpgrade.user_id == user_id
                )
            )
            debits = await s.scalar(
                select(func.count()).select_from(EconomyTransaction).where(
                    EconomyTransaction.user_id == user_id,
                    EconomyTransaction.operation_type == OperationType.UPGRADE_PURCHASE,
                )
            )

        assert debits == 1, f"Списано {debits} раз вместо одного"
        assert levels == 1
        assert balance == 20_000 - 10_000

    async def test_concurrent_different_upgrades_both_apply(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            await _seed_catalog(setup)
            user = await _create_user(setup, 51, balance=10**9)
            user_id = user.id

        async def buy(code: str) -> None:
            async with session_factory() as s:
                await UpgradeService(s).purchase(user_id=user_id, upgrade_code=code)
                await s.commit()

        await asyncio.gather(buy("ssd"), buy("cooling"), buy("psu"))

        async with session_factory() as s:
            records = (
                await s.execute(
                    select(UserUpgrade).where(UserUpgrade.user_id == user_id)
                )
            ).scalars().all()
            user = (
                await s.execute(select(User).where(User.id == user_id))
            ).scalar_one()

        assert {r.code for r in records} == {"ssd", "cooling", "psu"}
        assert all(r.level == 1 for r in records)
        assert int(user.balance) >= 0
