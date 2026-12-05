"""Economy Engine — единственный путь изменения баланса.

Гарантии:

1. Баланс и запись ledger меняются **в одной транзакции**.
2. Строка игрока блокируется `SELECT ... FOR UPDATE` — операции одного
   игрока сериализуются, гонки исключены.
3. Уникальный `idempotency_key` — повтор запроса возвращает исходный
   результат и не начисляет деньги второй раз.
4. Отрицательный баланс невозможен: проверка до записи и CHECK в схеме.
5. Любая ошибка приводит к откату — баланс не меняется частично.

Ни один другой модуль не имеет права менять `users.balance` напрямую.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import InsufficientBalance, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import EconomyTransaction, OperationType, User

logger = get_logger(__name__)


@dataclass(frozen=True)
class EconomyResult:
    """Результат операции над балансом."""

    balance: int
    amount: int
    transaction: EconomyTransaction | None
    # True — это повтор уже обработанной операции; деньги не двигались.
    replayed: bool = False
    # Идентификатор записи ledger (None у повтора без записи — не должно случаться).
    transaction_id: int | None = None

    @property
    def is_credit(self) -> bool:
        return self.amount > 0


class EconomyService:
    """Атомарные операции с балансом и журналом финансовых операций."""

    def __init__(self, session: AsyncSession):
        self.session = session

    # ------------------------------------------------------------- внутреннее
    async def _lock_user(self, user_id: int) -> User:
        """Блокирует строку игрока до конца транзакции.

        Без блокировки две конкурентные операции прочитают один и тот же баланс
        и перезапишут друг друга (lost update).
        """
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")
        return user

    async def _find_existing(self, idempotency_key: str) -> EconomyTransaction | None:
        result = await self.session.execute(
            select(EconomyTransaction).where(
                EconomyTransaction.idempotency_key == idempotency_key
            )
        )
        return result.scalar_one_or_none()

    # --------------------------------------------------------------- публичное
    async def apply(
        self,
        *,
        user_id: int,
        amount: int,
        operation_type: str,
        source: str,
        idempotency_key: str,
        reference_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        expected_balance: int | None = None,
    ) -> EconomyResult:
        """Применяет подписанную операцию над балансом.

        `amount > 0` — начисление, `amount < 0` — списание.
        `expected_balance` — опциональная проверка «что баланс не изменился
        с момента решения клиента» (защита от гонок на стороне фронтенда).
        """
        if operation_type not in OperationType.ALL:
            raise ValidationFailed(f"Неизвестный тип операции: {operation_type}")
        if amount == 0:
            raise ValidationFailed("Нулевая операция запрещена")
        if not idempotency_key or len(idempotency_key) > 128:
            raise ValidationFailed("Некорректный ключ идемпотентности")

        # 1. Быстрая проверка повтора ДО блокировки: если операция уже
        #    обработана, блокировать строку незачем.
        existing = await self._find_existing(idempotency_key)
        if existing is not None:
            return self._replay_result(existing)

        # 2. Сериализация операций одного игрока.
        user = await self._lock_user(user_id)

        # 3. Повторная проверка после получения блокировки: конкурент мог
        #    успеть обработать эту операцию, пока мы ждали блокировку.
        existing = await self._find_existing(idempotency_key)
        if existing is not None:
            return self._replay_result(existing)

        balance_before = int(user.balance)
        balance_after = balance_before + amount

        if balance_after < 0:
            raise InsufficientBalance(
                f"Недостаточно средств: требуется {abs(amount)}, доступно {balance_before}"
            )

        if expected_balance is not None and balance_before != expected_balance:
            raise ValidationFailed(
                "Состояние баланса изменилось — повторите запрос",
                details={"expected": expected_balance, "actual": balance_before},
            )

        # 4. Запись ledger и изменение баланса в одной транзакции.
        #    Savepoint страхует от уникального конфликта ключа, если он был
        #    задан без привязки к игроку.
        try:
            async with self.session.begin_nested():
                tx = EconomyTransaction(
                    user_id=user_id,
                    operation_type=operation_type,
                    amount=amount,
                    balance_before=balance_before,
                    balance_after=balance_after,
                    source=source,
                    reference_id=reference_id,
                    idempotency_key=idempotency_key,
                    metadata_json=metadata or {},
                )
                self.session.add(tx)
                await self.session.flush()

                user.balance = balance_after
                if amount > 0:
                    user.total_earned = int(user.total_earned) + amount
                else:
                    user.total_spent = int(user.total_spent) + abs(amount)
                self.session.add(user)
                await self.session.flush()
        except IntegrityError:
            # Конкурент успел записать такую же операцию — откат savepoint,
            # возвращаем его результат как идемпотентный повтор.
            conflicting = await self._find_existing(idempotency_key)
            if conflicting is None:
                logger.error(
                    "Конфликт ledger без записи-победителя key=%s user=%s",
                    idempotency_key,
                    user_id,
                )
                raise
            return self._replay_result(conflicting)

        await self.session.flush()
        logger.info(
            "Economy %s user=%s amount=%s %s->%s key=%s",
            operation_type,
            user_id,
            amount,
            balance_before,
            balance_after,
            idempotency_key,
        )
        return EconomyResult(
            balance=balance_after,
            amount=amount,
            transaction=tx,
            replayed=False,
            transaction_id=tx.id,
        )

    async def credit(self, **kwargs: Any) -> EconomyResult:
        """Начисление. `amount` передаётся положительным."""
        amount = kwargs.get("amount", 0)
        if amount <= 0:
            raise ValidationFailed("Начисление должно быть положительным")
        return await self.apply(**kwargs)

    async def debit(self, **kwargs: Any) -> EconomyResult:
        """Списание. `amount` передаётся положительным, внутри инвертируется."""
        amount = kwargs.get("amount", 0)
        if amount <= 0:
            raise ValidationFailed("Списание должно быть положительным")
        kwargs["amount"] = -amount
        return await self.apply(**kwargs)

    async def reverse(
        self,
        *,
        transaction_id: int,
        source: str,
        idempotency_key: str,
        reason: str,
        admin_tg_id: int | None = None,
    ) -> EconomyResult:
        """Корректирует ошибочную операцию обратной записью.

        Исходная запись не удаляется и не изменяется — история остаётся
        целостной, а баланс возвращается к состоянию до ошибки.
        """
        original = await self.session.get(
            EconomyTransaction, transaction_id, with_for_update=True
        )
        if original is None:
            raise NotFound("Операция не найдена")

        # Обратная ссылка `reverses_id` хранится на НОВОЙ записи, поэтому
        # проверяем, нет ли уже операции, ссылающейся на эту.
        existing_reversal = await self.session.execute(
            select(EconomyTransaction.id).where(
                EconomyTransaction.reverses_id == original.id
            )
        )
        if existing_reversal.first() is not None:
            raise ValidationFailed("Операция уже была скорректирована")

        metadata: dict[str, Any] = {
            "reason": reason,
            "reverses": original.id,
            "original_type": original.operation_type,
        }
        if admin_tg_id is not None:
            metadata["admin_tg_id"] = admin_tg_id

        result = await self.apply(
            user_id=original.user_id,
            amount=-int(original.amount),
            operation_type=OperationType.REFUND,
            source=source,
            idempotency_key=idempotency_key,
            reference_id=str(original.id),
            metadata=metadata,
        )
        if result.transaction is not None:
            result.transaction.reverses_id = original.id
            await self.session.flush()
        return result

    # -------------------------------------------------------------- проверки
    async def verify_consistency(self, user_id: int) -> tuple[bool, dict[str, int]]:
        """Сверяет текущий баланс с суммой операций ledger.

        Используется тестами и админ-панелью как защита от рассинхрона.
        """
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        rows = await self.session.execute(
            select(EconomyTransaction.amount).where(EconomyTransaction.user_id == user_id)
        )
        total = sum(int(amount) for (amount,) in rows.all())

        report = {
            "balance": int(user.balance),
            "ledger_total": total,
            "total_earned": int(user.total_earned),
            "total_spent": int(user.total_spent),
        }
        return total == int(user.balance), report

    @staticmethod
    def _replay_result(tx: EconomyTransaction) -> EconomyResult:
        return EconomyResult(
            balance=int(tx.balance_after),
            amount=int(tx.amount),
            transaction=tx,
            replayed=True,
            transaction_id=tx.id,
        )


__all__ = ["EconomyService", "EconomyResult"]
