"""Задания, прогресс игроков и ежедневные награды."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import SERVER_NOW, Base, TimestampType


class TaskType:
    DAILY = "DAILY"
    ONETIME = "ONETIME"
    GAME = "GAME"
    REFERRAL = "REFERRAL"
    SPECIAL = "SPECIAL"

    ALL: frozenset[str] = frozenset({DAILY, ONETIME, GAME, REFERRAL, SPECIAL})


class ConditionType:
    """Условие выполнения. Считается только на сервере по данным из БД."""

    TAPS_TOTAL = "TAPS_TOTAL"              # суммарное количество тапов
    UPGRADE_LEVEL = "UPGRADE_LEVEL"        # уровень конкретного улучшения
    UPGRADE_OWNED = "UPGRADE_OWNED"        # имеется хотя бы одно улучшение
    REFERRALS_COUNT = "REFERRALS_COUNT"    # количество приглашённых
    EARNED_TOTAL = "EARNED_TOTAL"          # суммарный заработок
    BALANCE_AT_LEAST = "BALANCE_AT_LEAST"  # текущий баланс не ниже порога
    LOGIN_DAYS = "LOGIN_DAYS"              # количество дней входа

    ALL: frozenset[str] = frozenset(
        {
            TAPS_TOTAL,
            UPGRADE_LEVEL,
            UPGRADE_OWNED,
            REFERRALS_COUNT,
            EARNED_TOTAL,
            BALANCE_AT_LEAST,
            LOGIN_DAYS,
        }
    )


class Task(Base):
    """Каталог задания. Настраивается администратором."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)

    title: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    icon: Mapped[str] = mapped_column(String(16), nullable=False, default="🎯", server_default="'🎯'")

    task_type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    condition_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # Цель условия и её параметр (например, код улучшения или количество).
    condition_target: Mapped[str | None] = mapped_column(String(64), nullable=True)
    condition_value: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1, server_default="1")

    # Награда в минимальных единицах DATS — начисляется только через Economy Engine.
    reward_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)

    valid_from: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)

    # Сколько раз один игрок может получить награду (1 для разовых).
    max_claims_per_user: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    # Для DAILY: сбрасывать ли прогресс каждый день.
    resets_daily: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )

    __table_args__ = (
        CheckConstraint("reward_amount >= 0", name="reward_non_negative"),
        CheckConstraint("condition_value >= 0", name="condition_non_negative"),
        CheckConstraint("max_claims_per_user > 0", name="max_claims_positive"),
        CheckConstraint(
            "task_type IN ('DAILY','ONETIME','GAME','REFERRAL','SPECIAL')",
            name="task_type_valid",
        ),
        CheckConstraint(
            "condition_type IN ('TAPS_TOTAL','UPGRADE_LEVEL','UPGRADE_OWNED',"
            "'REFERRALS_COUNT','EARNED_TOTAL','BALANCE_AT_LEAST','LOGIN_DAYS')",
            name="condition_type_valid",
        ),
        Index("idx_tasks_active", "is_active", "sort_order"),
    )

    def __repr__(self) -> str:
        return f"<Task {self.code} type={self.task_type} reward={self.reward_amount}>"


class UserTask(Base):
    """Прогресс игрока по заданию и история полученных наград."""

    __tablename__ = "user_tasks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )

    progress: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    claims_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_claim_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    # Для заданий со сбросом: дата, к которой относится текущий прогресс.
    period_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )
    updated_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )

    __table_args__ = (
        UniqueConstraint("user_id", "task_id", name="uq_user_tasks_user_task"),
        CheckConstraint("progress >= 0", name="progress_non_negative"),
        CheckConstraint("claims_count >= 0", name="claims_non_negative"),
    )

    def __repr__(self) -> str:
        return f"<UserTask user={self.user_id} task={self.task_id} progress={self.progress}>"


class DailyReward(Base):
    """Полученная ежедневная награда. Уникальность дня — на уровне схемы."""

    __tablename__ = "daily_rewards"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    reward_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Номер дня в серии (1 = первый день).
    streak_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)

    transaction_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="RESTRICT"), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )

    __table_args__ = (
        # Повторное получение награды за один день невозможно.
        UniqueConstraint("user_id", "reward_date", name="uq_daily_reward_user_date"),
        CheckConstraint("streak_day > 0", name="streak_day_positive"),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
    )

    def __repr__(self) -> str:
        return f"<DailyReward user={self.user_id} date={self.reward_date} day={self.streak_day}>"


__all__ = ["Task", "UserTask", "DailyReward", "TaskType", "ConditionType"]
