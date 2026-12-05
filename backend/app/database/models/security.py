"""Античит: события подозрительной активности и ограничения игроков."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import SERVER_NOW, Base, TimestampType


class Severity:
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    ALL: frozenset[str] = frozenset({INFO, LOW, MEDIUM, HIGH, CRITICAL})


class SuspicionLevel:
    NORMAL = "NORMAL"
    WATCH = "WATCH"
    SUSPICIOUS = "SUSPICIOUS"
    RESTRICTED = "RESTRICTED"
    BANNED = "BANNED"

    ALL: tuple[str, ...] = (NORMAL, WATCH, SUSPICIOUS, RESTRICTED, BANNED)
    # Порядок возрастания — по нему определяется, что уровень повышен.
    ORDER: dict[str, int] = {name: idx for idx, name in enumerate(ALL)}


class AntiCheatEventType:
    """Категории событий. Параметры и веса настраиваются администратором."""

    TAP_RATE_EXCEEDED = "TAP_RATE_EXCEEDED"          # превышена частота нажатий
    BATCH_TOO_LARGE = "BATCH_TOO_LARGE"              # пакет больше допустимого
    ENERGY_MISMATCH = "ENERGY_MISMATCH"              # тапы без соответствующего расхода энергии
    IMPOSSIBLE_BALANCE_DELTA = "IMPOSSIBLE_BALANCE_DELTA"
    SEQUENCE_OUT_OF_ORDER = "SEQUENCE_OUT_OF_ORDER"  # нарушена последовательность пакетов
    DUPLICATE_BATCH = "DUPLICATE_BATCH"               # повторная отправка пакета
    AUTH_FAILURE = "AUTH_FAILURE"                    # ошибка подписи initData
    RATE_LIMIT_HIT = "RATE_LIMIT_HIT"
    ANOMALOUS_EARNINGS = "ANOMALOUS_EARNINGS"        # аномальная динамика заработка
    RESTRICTED_USER_ACTION = "RESTRICTED_USER_ACTION"
    MANUAL_REVIEW = "MANUAL_REVIEW"                  # отметка администратора

    ALL: frozenset[str] = frozenset(
        {
            TAP_RATE_EXCEEDED,
            BATCH_TOO_LARGE,
            ENERGY_MISMATCH,
            IMPOSSIBLE_BALANCE_DELTA,
            SEQUENCE_OUT_OF_ORDER,
            DUPLICATE_BATCH,
            AUTH_FAILURE,
            RATE_LIMIT_HIT,
            ANOMALOUS_EARNINGS,
            RESTRICTED_USER_ACTION,
            MANUAL_REVIEW,
        }
    )


class AntiCheatEvent(Base):
    """Журнал событий античита. Используется для выставления score и разбора."""

    __tablename__ = "anti_cheat_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    event_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default=Severity.LOW)

    # Вклад события в общий счёт подозрительности (может быть отрицательным — снятие).
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Итоговый счёт пользователя на момент события — для удобства разбора.
    total_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    suspicion_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SuspicionLevel.NORMAL, server_default="'NORMAL'"
    )

    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, nullable=False, default=dict, server_default="{}"
    )

    # Кем просмотрено/закрыто.
    reviewed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    __table_args__ = (
        CheckConstraint(
            "severity IN ('INFO','LOW','MEDIUM','HIGH','CRITICAL')",
            name="severity_valid",
        ),
        CheckConstraint(
            "suspicion_level IN ('NORMAL','WATCH','SUSPICIOUS','RESTRICTED','BANNED')",
            name="suspicion_level_valid",
        ),
        Index("idx_anticheat_user_created", "user_id", "created_at"),
        Index("idx_anticheat_type_created", "event_type", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<AntiCheatEvent {self.event_type} user={self.user_id} score={self.score}>"


class UserRestriction(Base):
    """Ограничение доступа. Назначается вручную или по порогу score."""

    __tablename__ = "user_restrictions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    restriction_type: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)

    # Ограничение может быть бессрочным (NULL = до снятия вручную).
    expires_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True, index=True)

    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )
    lifted_at: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    lifted_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    user: Mapped[Any] = relationship("User", lazy="raise")

    __table_args__ = (
        CheckConstraint(
            "restriction_type IN ('TAP_LIMIT','READ_ONLY','FULL_BAN')",
            name="restriction_type_valid",
        ),
        Index("idx_restrictions_active", "user_id", "lifted_at", "expires_at"),
    )

    @property
    def is_active(self) -> bool:
        if self.lifted_at is not None:
            return False
        return self.expires_at is None or self.expires_at > datetime.now(tz=None)

    def __repr__(self) -> str:
        return f"<UserRestriction user={self.user_id} type={self.restriction_type}>"


__all__ = [
    "AntiCheatEvent",
    "UserRestriction",
    "Severity",
    "SuspicionLevel",
    "AntiCheatEventType",
]
