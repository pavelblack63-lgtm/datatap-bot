"""Тесты Economy Engine — самого критичного модуля платформы.

Покрывают сценарии из ТЗ §20 «Тесты игровой экономики»:
баланс, идемпотентность, отсутствие двойных списаний, конкурентный доступ,
соответствие ledger балансу.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DATS_SCALE
from app.core.exceptions import InsufficientBalance, NotFound, ValidationFailed
from app.database.models import EconomyTransaction, OperationType, User
from app.services.economy_service import EconomyService

pytestmark = pytest.mark.concurrency


async def _create_user(session: AsyncSession, tg_id: int, balance: int = 0) -> User:
    """Создаёт игрока.

    Стартовый баланс выдаётся через Economy Engine, а не присваивается
    напрямую: иначе инвариант «баланс == сумма ledger» (ТЗ §6.2 п.5)
    перестаёт выполняться.
    """
    user = User(tg_id=tg_id, referral_code=f"REF{tg_id}", balance=0)
    session.add(user)
    await session.flush()

    if balance:
        await EconomyService(session).credit(
            user_id=user.id,
            amount=balance,
            operation_type=OperationType.ADMIN_ADJUSTMENT,
            source="system:signup",
            idempotency_key=f"signup-{tg_id}",
            metadata={"reason": "START_BALANCE"},
        )

    await session.commit()
    await session.refresh(user)
    return user


class TestCreditDebit:
    async def test_credit_increases_balance(self, session: AsyncSession):
        user = await _create_user(session, 1, balance=1000)
        svc = EconomyService(session)

        result = await svc.credit(
            user_id=user.id,
            amount=500,
            operation_type=OperationType.TAP_REWARD,
            source="test",
            idempotency_key="credit-1",
        )
        await session.commit()

        assert result.balance == 1500
        assert result.replayed is False
        assert user.balance == 1500

    async def test_debit_decreases_balance(self, session: AsyncSession):
        user = await _create_user(session, 2, balance=1000)
        svc = EconomyService(session)

        result = await svc.debit(
            user_id=user.id,
            amount=300,
            operation_type=OperationType.UPGRADE_PURCHASE,
            source="test",
            idempotency_key="debit-1",
        )
        await session.commit()

        assert result.balance == 700
        assert user.balance == 700

    async def test_balance_cannot_go_negative(self, session: AsyncSession):
        user = await _create_user(session, 3, balance=100)
        svc = EconomyService(session)

        with pytest.raises(InsufficientBalance):
            await svc.debit(
                user_id=user.id,
                amount=500,
                operation_type=OperationType.UPGRADE_PURCHASE,
                source="test",
                idempotency_key="debit-fail",
            )
        await session.rollback()

        await session.refresh(user)
        balance = await session.scalar(select(User.balance).where(User.id == user.id))
        assert int(balance) == 100

    async def test_ledger_written_for_each_operation(self, session: AsyncSession):
        user = await _create_user(session, 4, balance=1000)
        svc = EconomyService(session)

        await svc.credit(
            user_id=user.id, amount=100, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="k1",
        )
        await svc.debit(
            user_id=user.id, amount=40, operation_type=OperationType.UPGRADE_PURCHASE,
            source="test", idempotency_key="k2",
        )
        await session.commit()

        # Операции, созданные тестом, — без служебной записи о стартовом балансе.
        rows = (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.user_id == user.id,
                    EconomyTransaction.source != "system:signup",
                )
            )
        ).scalars().all()
        assert len(rows) == 2
        assert sum(int(r.amount) for r in rows) == 60

    async def test_unknown_operation_type_rejected(self, session: AsyncSession):
        user = await _create_user(session, 5, balance=0)
        svc = EconomyService(session)

        with pytest.raises(ValidationFailed):
            await svc.credit(
                user_id=user.id, amount=10, operation_type="HACK",
                source="test", idempotency_key="bad",
            )
        await session.rollback()

    async def test_zero_amount_rejected(self, session: AsyncSession):
        user = await _create_user(session, 6, balance=0)
        svc = EconomyService(session)

        with pytest.raises(ValidationFailed):
            await svc.credit(
                user_id=user.id, amount=0, operation_type=OperationType.TAP_REWARD,
                source="test", idempotency_key="zero",
            )
        await session.rollback()

    async def test_missing_user_raises_not_found(self, session: AsyncSession):
        svc = EconomyService(session)
        with pytest.raises(NotFound):
            await svc.credit(
                user_id=999_999, amount=10, operation_type=OperationType.TAP_REWARD,
                source="test", idempotency_key="ghost",
            )
        await session.rollback()


class TestIdempotency:
    async def test_repeat_does_not_credit_twice(self, session: AsyncSession):
        """Повторный запрос с тем же ключом не начисляет деньги повторно."""
        user = await _create_user(session, 10, balance=1000)
        svc = EconomyService(session)

        first = await svc.credit(
            user_id=user.id, amount=500, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="same-key",
        )
        await session.commit()

        second = await svc.credit(
            user_id=user.id, amount=500, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="same-key",
        )
        await session.commit()

        assert first.replayed is False
        assert second.replayed is True
        assert second.transaction_id == first.transaction_id
        assert second.balance == first.balance == 1500
        assert user.balance == 1500

        count = await session.scalar(
            select(func.count())
            .select_from(EconomyTransaction)
            .where(EconomyTransaction.idempotency_key == "same-key")
        )
        assert count == 1

    async def test_replay_does_not_touch_totals(self, session: AsyncSession):
        user = await _create_user(session, 11, balance=0)
        svc = EconomyService(session)

        await svc.credit(
            user_id=user.id, amount=100, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="totals-key",
        )
        await session.commit()
        earned_after_first = int(user.total_earned)

        replay = await svc.credit(
            user_id=user.id, amount=100, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="totals-key",
        )
        await session.commit()

        assert replay.replayed is True
        assert int(user.total_earned) == earned_after_first

    async def test_different_keys_credit_separately(self, session: AsyncSession):
        user = await _create_user(session, 12, balance=0)
        svc = EconomyService(session)

        for key in ("a", "b", "c"):
            await svc.credit(
                user_id=user.id, amount=100, operation_type=OperationType.TAP_REWARD,
                source="test", idempotency_key=key,
            )
        await session.commit()

        assert user.balance == 300
        assert int(user.total_earned) == 300


class TestConsistency:
    async def test_ledger_matches_balance(self, session: AsyncSession):
        user = await _create_user(session, 20, balance=5000)
        svc = EconomyService(session)

        await svc.credit(
            user_id=user.id, amount=1234, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="c1",
        )
        await svc.debit(
            user_id=user.id, amount=999, operation_type=OperationType.UPGRADE_PURCHASE,
            source="test", idempotency_key="d1",
        )
        await session.commit()

        ok, report = await svc.verify_consistency(user.id)
        assert ok, f"Рассинхрон ledger и баланса: {report}"
        assert report["balance"] == 5000 + 1234 - 999

    async def test_reversal_restores_balance(self, session: AsyncSession):
        user = await _create_user(session, 21, balance=1000)
        svc = EconomyService(session)

        original = await svc.credit(
            user_id=user.id, amount=777, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="orig",
        )
        await session.commit()
        assert user.balance == 1777

        await svc.reverse(
            transaction_id=original.transaction_id,
            source="test",
            idempotency_key="reversal-1",
            reason="тестовая корректировка",
            admin_tg_id=42,
        )
        await session.commit()

        assert user.balance == 1000
        ok, report = await svc.verify_consistency(user.id)
        assert ok, report

        # Исходная запись сохранена — история не редактируется.
        original_tx = await session.get(EconomyTransaction, original.transaction_id)
        assert original_tx.amount == 777
        assert original_tx.reverses_id is None

    async def test_double_reversal_is_rejected(self, session: AsyncSession):
        user = await _create_user(session, 22, balance=1000)
        svc = EconomyService(session)

        original = await svc.credit(
            user_id=user.id, amount=100, operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="orig2",
        )
        await session.commit()

        await svc.reverse(
            transaction_id=original.transaction_id, source="test",
            idempotency_key="rev-a", reason="первый раз",
        )
        await session.commit()

        with pytest.raises(ValidationFailed):
            await svc.reverse(
                transaction_id=original.transaction_id, source="test",
                idempotency_key="rev-b", reason="второй раз",
            )
        await session.rollback()

    async def test_expected_balance_mismatch_rejected(self, session: AsyncSession):
        user = await _create_user(session, 23, balance=1000)
        user_id = user.id
        svc = EconomyService(session)

        with pytest.raises(ValidationFailed):
            await svc.credit(
                user_id=user_id, amount=10, operation_type=OperationType.TAP_REWARD,
                source="test", idempotency_key="stale", expected_balance=999,
            )
        await session.rollback()

        # После rollback ORM-объект инвалидирован: значение читаем заново,
        # а не через ленивый доступ (он синхронный и здесь недопустим).
        balance = await session.scalar(select(User.balance).where(User.id == user_id))
        assert int(balance) == 1000


@pytest.mark.concurrency
class TestConcurrency:
    async def test_parallel_credits_do_not_lose_updates(
        self, session_factory
    ) -> None:
        """Конкурентные начисления одного игрока складываются, а не теряются."""
        async with session_factory() as setup:
            user = await _create_user(setup, 30, balance=0)
            user_id = user.id

        async def credit(index: int) -> None:
            async with session_factory() as s:
                svc = EconomyService(s)
                await svc.credit(
                    user_id=user_id,
                    amount=100,
                    operation_type=OperationType.TAP_REWARD,
                    source="test",
                    idempotency_key=f"par-{index}",
                )
                await s.commit()

        await asyncio.gather(*(credit(i) for i in range(20)))

        async with session_factory() as s:
            balance = await s.scalar(select(User.balance).where(User.id == user_id))
            ledger_sum = await s.scalar(
                select(func.coalesce(func.sum(EconomyTransaction.amount), 0)).where(
                    EconomyTransaction.user_id == user_id
                )
            )

        assert int(balance) == 20 * 100, "Часть начислений потеряна при гонке"
        assert int(ledger_sum) == 20 * 100

    async def test_parallel_same_key_credits_only_once(
        self, session_factory
    ) -> None:
        """20 одновременных запросов с одним ключом дают одно начисление."""
        async with session_factory() as setup:
            user = await _create_user(setup, 31, balance=0)
            user_id = user.id

        results: list[int] = []

        async def credit() -> None:
            async with session_factory() as s:
                svc = EconomyService(s)
                res = await svc.credit(
                    user_id=user_id,
                    amount=500,
                    operation_type=OperationType.TAP_REWARD,
                    source="test",
                    idempotency_key="only-once",
                )
                await s.commit()
                results.append(res.balance)

        await asyncio.gather(*(credit() for _ in range(20)))

        async with session_factory() as s:
            balance = await s.scalar(select(User.balance).where(User.id == user_id))
            tx_count = await s.scalar(
                select(func.count())
                .select_from(EconomyTransaction)
                .where(EconomyTransaction.user_id == user_id)
            )

        assert int(balance) == 500, "Идемпотентность не сработала при гонке"
        assert int(tx_count) == 1
        assert set(results) == {500}, "Все ответы должны вернуть один и тот же результат"

    async def test_parallel_spends_cannot_overdraw(self, session_factory) -> None:
        """Конкурентные списания не уводят баланс в минус."""
        start_balance = 1000
        async with session_factory() as setup:
            user = await _create_user(setup, 32, balance=start_balance)
            user_id = user.id

        successes = 0
        failures = 0

        async def spend(index: int) -> None:
            nonlocal successes, failures
            async with session_factory() as s:
                svc = EconomyService(s)
                try:
                    await svc.debit(
                        user_id=user_id,
                        amount=300,
                        operation_type=OperationType.UPGRADE_PURCHASE,
                        source="test",
                        idempotency_key=f"spend-{index}",
                    )
                    await s.commit()
                    successes += 1
                except InsufficientBalance:
                    await s.rollback()
                    failures += 1

        await asyncio.gather(*(spend(i) for i in range(10)))

        async with session_factory() as s:
            balance = await s.scalar(select(User.balance).where(User.id == user_id))

        # 1000 / 300 = 3 успешных списания, остаток 100.
        assert successes == 3, f"Ожидалось 3 успешных списания, получено {successes}"
        assert failures == 7
        assert int(balance) == 100
        assert int(balance) >= 0, "Баланс ушёл в минус"

    async def test_concurrent_mixed_operations_keep_consistency(
        self, session_factory
    ) -> None:
        """Смешанные начисления и списания сохраняют инвариант ledger."""
        async with session_factory() as setup:
            user = await _create_user(setup, 33, balance=10_000)
            user_id = user.id

        async def credit(i: int) -> None:
            async with session_factory() as s:
                await EconomyService(s).credit(
                    user_id=user_id, amount=250,
                    operation_type=OperationType.TAP_REWARD,
                    source="test", idempotency_key=f"cc-{i}",
                )
                await s.commit()

        async def spend(i: int) -> None:
            async with session_factory() as s:
                try:
                    await EconomyService(s).debit(
                        user_id=user_id, amount=400,
                        operation_type=OperationType.UPGRADE_PURCHASE,
                        source="test", idempotency_key=f"ss-{i}",
                    )
                    await s.commit()
                except InsufficientBalance:
                    await s.rollback()

        tasks = [credit(i) for i in range(30)] + [spend(i) for i in range(30)]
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

        assert balance >= 0, "Отрицательный баланс при смешанной нагрузке"
        assert balance == ledger_sum, (
            f"Баланс {balance} != сумма ledger {ledger_sum} — операции потеряны"
        )


class TestScaleHandling:
    async def test_amounts_are_integers(self, session: AsyncSession):
        """Экономика работает только с целыми минимальными единицами."""
        user = await _create_user(session, 40, balance=0)
        svc = EconomyService(session)

        await svc.credit(
            user_id=user.id, amount=50 * DATS_SCALE,
            operation_type=OperationType.TAP_REWARD,
            source="test", idempotency_key="scale",
        )
        await session.commit()

        assert isinstance(user.balance, int)
        assert user.balance == 50 * DATS_SCALE

        tx = (
            await session.execute(
                select(EconomyTransaction).where(EconomyTransaction.user_id == user.id)
            )
        ).scalar_one()
        assert isinstance(tx.amount, int)
        assert isinstance(tx.balance_before, int)
        assert isinstance(tx.balance_after, int)
