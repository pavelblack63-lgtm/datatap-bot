"""Модель игрока и его игровая сессия.

Баланс хранится в минимальных единицах DATS (см. `app.core.config.DATS_SCALE`)
как BIGINT — это исключает ошибки плавающей точки и позволяет делать
атомарные агрегатные UPDATE.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import DATS_SCALE
from app.database.models.base import SERVER_NOW, Base, TimestampType, utcnow


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tg_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False, index=True)

    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    language_code: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # --- экономика (минимальные единицы DATS) -----------------------------
    balance: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    total_earned: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    total_spent: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )

    # --- энергия ----------------------------------------------------------
    energy: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_energy: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default="1000"
    )
    last_energy_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=utcnow, server_default=SERVER_NOW
    )

    # --- сила тапа и пассив ---------------------------------------------
    tap_power: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    # Пассивный доход в минимальных единицах DATS в минуту.
    passive_income_rate: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    last_passive_income_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=utcnow, server_default=SERVER_NOW
    )

    # --- рефералы ---------------------------------------------------------
    # Связь «кто пригласил» хранится отдельно в `referral_relationships`:
    # это единственный источник правды, с уникальным ограничением на приглашённого.
    referral_code: Mapped[str] = mapped_column(
        String(16), unique=True, nullable=False, index=True
    )

    # --- античит ----------------------------------------------------------
    suspicion_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    suspicion_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="NORMAL", server_default="'NORMAL'"
    )
    is_restricted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    restricted_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # --- статистика -------------------------------------------------------
    tap_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    last_tap_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    # Последний обработанный sequence пакета — для обнаружения переупорядоченных
    # и повторно доставленных пакетов.
    last_tap_sequence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Количество дней входа (уникальных UTC-дат). Обновляется только при
    # входе в новый день — считает задание типа LOGIN_DAYS.
    login_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=utcnow, server_default=SERVER_NOW
    )
    updated_at: Mapped[datetime] = mapped_column(
        TimestampType,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=SERVER_NOW
    )
    last_login_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # --- связи ------------------------------------------------------------
    sessions: Mapped[list["UserSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="raise"
    )

    __table_args__ = (
        CheckConstraint("balance >= 0", name="balance_non_negative"),
        CheckConstraint("total_earned >= 0", name="total_earned_non_negative"),
        CheckConstraint("total_spent >= 0", name="total_spent_non_negative"),
        CheckConstraint("energy >= 0", name="energy_non_negative"),
        CheckConstraint("max_energy > 0", name="max_energy_positive"),
        CheckConstraint("tap_power > 0", name="tap_power_positive"),
        CheckConstraint("passive_income_rate >= 0", name="passive_rate_non_negative"),
        CheckConstraint("login_days >= 0", name="login_days_non_negative"),
        CheckConstraint(
            "suspicion_level IN ('NORMAL','WATCH','SUSPICIOUS','RESTRICTED','BANNED')",
            name="suspicion_level_valid",
        ),
        Index("idx_users_balance_desc", balance.desc()),
        Index("idx_users_suspicion", suspicion_level),
        Index("idx_users_created_at", created_at),
    )

    @property
    def balance_dats(self) -> float:
        """Отображение баланса. Для расчётов используется целое `balance`."""
        return self.balance / DATS_SCALE

    def __repr__(self) -> str:
        return f"<User id={self.id} tg_id={self.tg_id} balance={self.balance}>"


class UserSession(Base):
    """Серверная сессия Mini App. Хранит хеш refresh-токена, не сам токен."""

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    refresh_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Для обнаружения кражи refresh-токена: при ротации старый хеш помечается.
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=utcnow, server_default=SERVER_NOW
    )
    last_used_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=utcnow, server_default=SERVER_NOW
    )
    expires_at: Mapped[datetime] = mapped_column(TimestampType, nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions", lazy="raise")

    __table_args__ = (
        Index("idx_user_sessions_active", user_id, revoked_at),
    )

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.expires_at > utcnow()


__all__ = ["User", "UserSession"]
