"""Комбо-система на основе существующей модели ComboCode."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import SERVER_NOW, Base, TimestampType


class ComboCode(Base):
    """Активная комбинация: код, срок действия и множитель награды."""

    __tablename__ = "combo_codes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    description: Mapped[str] = mapped_column(String(255), nullable=False, default="", server_default="")

    # Множитель награды, например 2.0 = двойная выдача.
    bonus_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False, default=Decimal("2"))
    # Фиксированная награда (минимальные единицы). Если задана — имеет приоритет.
    bonus_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")

    valid_from: Mapped[datetime] = mapped_column(TimestampType, nullable=False)
    valid_until: Mapped[datetime] = mapped_column(TimestampType, nullable=False)

    # Сколько раз один игрок может активировать код.
    max_claims_per_user: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    max_total_claims: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_claims: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )

    __table_args__ = (
        CheckConstraint("valid_until > valid_from", name="valid_window_positive"),
        CheckConstraint("bonus_multiplier > 0", name="multiplier_positive"),
        CheckConstraint("bonus_amount >= 0", name="bonus_non_negative"),
        CheckConstraint("total_claims >= 0", name="total_claims_non_negative"),
        Index("idx_combo_active_window", "is_active", "valid_from", "valid_until"),
    )

    def is_valid_at(self, moment: datetime) -> bool:
        return self.is_active and self.valid_from <= moment <= self.valid_until

    def __repr__(self) -> str:
        return f"<ComboCode {self.code} x{self.bonus_multiplier}>"


class UserComboClaim(Base):
    """Выданная игроку комбинация. Уникальность — на уровне схемы."""

    __tablename__ = "user_combo_claims"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    combo_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("combo_codes.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # Награда, фактически выданная игроку (минимальные единицы).
    reward_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transaction_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="RESTRICT"), nullable=False
    )
    metadata_json: Mapped[dict] = mapped_column(
        "metadata", JSON, nullable=False, default=dict, server_default="{}"
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    __table_args__ = (
        # Один игрок не может забрать одну и ту же комбинацию повторно.
        UniqueConstraint("user_id", "combo_id", name="uq_combo_claim_user_combo"),
        CheckConstraint("reward_amount >= 0", name="reward_non_negative"),
    )

    def __repr__(self) -> str:
        return f"<UserComboClaim user={self.user_id} combo={self.combo_id} reward={self.reward_amount}>"


__all__ = ["ComboCode", "UserComboClaim"]
