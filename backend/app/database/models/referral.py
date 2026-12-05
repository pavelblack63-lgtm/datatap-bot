"""Реферальная программа.

Инварианты, обеспечиваемые схемой:

* `UNIQUE(referred_user_id)` — у игрока только один пригласивший;
* `CHECK (referrer_user_id <> referred_user_id)` — самореферал невозможен;
* `UNIQUE(referred_user_id, operation_type)` в выплатах — повторное
  начисление бонуса за одного реферала исключено даже при гонке;
* каждая выплата ссылается на запись в ledger (`transaction_id`).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import SERVER_NOW, Base, TimestampType


class RewardKind:
    """Схемы начисления реферального вознаграждения."""

    FIXED = "FIXED"          # разовый бонус за приглашение
    PERCENT = "PERCENT"      # процент с разрешённой операции приглашённого

    ALL: frozenset[str] = frozenset({FIXED, PERCENT})


class ReferralRelationship(Base):
    """Связь «пригласивший — приглашённый». Единственный источник правды."""

    __tablename__ = "referral_relationships"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    referrer_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    referred_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )

    # Откуда пришёл переход: deep-link бота, Mini App и т.п.
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    referrer: Mapped[object] = relationship(
        "User", foreign_keys=[referrer_user_id], lazy="raise"
    )
    referred: Mapped[object] = relationship(
        "User", foreign_keys=[referred_user_id], lazy="raise"
    )

    __table_args__ = (
        CheckConstraint(
            "referrer_user_id <> referred_user_id", name="no_self_referral"
        ),
        Index("idx_referral_referrer_created", "referrer_user_id", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<Referral {self.referrer_user_id} -> {self.referred_user_id}>"


class ReferralReward(Base):
    """Выплата по реферальной программе. Каждая связана с записью ledger."""

    __tablename__ = "referral_rewards"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    referrer_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    referred_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    reward_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # В минимальных единицах DATS, всегда положительное.
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # Операция, с которой начислен процент (для PERCENT); NULL для FIXED.
    source_operation: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="SET NULL"), nullable=True
    )
    # Собственная запись в ledger, подтверждающая выплату.
    transaction_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="RESTRICT"), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("reward_kind IN ('FIXED','PERCENT')", name="reward_kind_valid"),
        # Блокирует повторное начисление одного вида бонуса за одного реферала.
        UniqueConstraint(
            "referred_user_id", "reward_kind", name="uq_referral_reward_once"
        ),
        Index("idx_referral_rewards_referrer", "referrer_user_id", "created_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<ReferralReward {self.reward_kind} {self.amount} "
            f"from={self.referred_user_id} to={self.referrer_user_id}>"
        )


__all__ = ["ReferralRelationship", "ReferralReward", "RewardKind"]
