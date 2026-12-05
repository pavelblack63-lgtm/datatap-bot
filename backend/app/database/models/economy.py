"""Ledger финансовых операций — единственный источник правды о деньгах.

Инварианты, которые обеспечиваются на уровне схемы:

1. `balance_after = balance_before + amount` (CHECK) — рассинхрон невозможен.
2. `amount` со знаком: начисления положительные, списания отрицательные.
3. `idempotency_key` уникален — повтор операции не создаёт вторую запись.
4. Записи не удаляются: корректировка выполняется отдельной обратной записью
   (`amount` противоположного знака со ссылкой на исходную операцию).

Все изменения баланса происходят в одной транзакции с записью в эту таблицу.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import SERVER_NOW, Base, TimestampType


class OperationType:
    """Допустимые типы операций. Значения фиксируются в CHECK-ограничении."""

    TAP_REWARD = "TAP_REWARD"
    PASSIVE_INCOME = "PASSIVE_INCOME"
    UPGRADE_PURCHASE = "UPGRADE_PURCHASE"
    REFERRAL_BONUS = "REFERRAL_BONUS"
    TASK_REWARD = "TASK_REWARD"
    DAILY_REWARD = "DAILY_REWARD"
    COMBO_REWARD = "COMBO_REWARD"
    ADMIN_ADJUSTMENT = "ADMIN_ADJUSTMENT"
    REFUND = "REFUND"

    ALL: frozenset[str] = frozenset(
        {
            TAP_REWARD,
            PASSIVE_INCOME,
            UPGRADE_PURCHASE,
            REFERRAL_BONUS,
            TASK_REWARD,
            DAILY_REWARD,
            COMBO_REWARD,
            ADMIN_ADJUSTMENT,
            REFUND,
        }
    )

    # Операции, с которых начисляется процентный реферальный бонус.
    PERCENT_ELIGIBLE: frozenset[str] = frozenset(
        {TAP_REWARD, PASSIVE_INCOME, TASK_REWARD, DAILY_REWARD}
    )


class EconomyTransaction(Base):
    __tablename__ = "economy_transactions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )

    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)

    # Со знаком, в минимальных единицах DATS.
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_before: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # Источник операции (модуль/worker), например "tap_api", "passive_worker".
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # Ссылка на объект-основание: id задания, покупки, админ-действия.
    reference_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # Уникальный ключ идемпотентности: повтор того же запроса не начисляет дважды.
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)

    # Дополнительный контекст: уровень покупки, размер пакета тапов и т.п.
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, nullable=False, default=dict, server_default="{}"
    )

    # Для корректировок: на какую операцию указывает обратная запись.
    reverses_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="SET NULL"), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    user: Mapped[Any] = relationship("User", lazy="raise")

    __table_args__ = (
        CheckConstraint("balance_after = balance_before + amount", name="balance_consistent"),
        CheckConstraint(
            "operation_type IN ('TAP_REWARD','PASSIVE_INCOME','UPGRADE_PURCHASE',"
            "'REFERRAL_BONUS','TASK_REWARD','DAILY_REWARD','COMBO_REWARD',"
            "'ADMIN_ADJUSTMENT','REFUND')",
            name="operation_type_valid",
        ),
        CheckConstraint("balance_before >= 0", name="balance_before_non_negative"),
        CheckConstraint("balance_after >= 0", name="balance_after_non_negative"),
        Index("idx_economy_user_created", "user_id", "created_at"),
        Index("idx_economy_type_created", "operation_type", "created_at"),
        # Одна операция может быть скорректирована только один раз:
        # частичный уникальный индекс запрещает вторую обратную запись
        # даже при конкурентных запросах.
        Index(
            "uq_economy_transactions_reverses",
            "reverses_id",
            unique=True,
            postgresql_where=text("reverses_id IS NOT NULL"),
        ),
    )

    @property
    def amount_dats(self) -> float:
        from app.core.config import DATS_SCALE

        return self.amount / DATS_SCALE

    def __repr__(self) -> str:
        return (
            f"<EconomyTransaction {self.operation_type} user={self.user_id} "
            f"amount={self.amount} {self.balance_before}->{self.balance_after}>"
        )


__all__ = ["EconomyTransaction", "OperationType"]
