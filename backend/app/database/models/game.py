"""Пакеты нажатий (tap batches) — основа идемпотентности игрового ввода.

Клиент присылает `batch_id` и *намерение* (количество нажатий, sequence).
Сервер сам решает, сколько нажатий допустимо и какова награда.

`UNIQUE(user_id, batch_id)` гарантирует, что повторная отправка того же пакета
не приводит к повторному начислению: вторая транзакция получает конфликт и
возвращает результат первой обработки.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import SERVER_NOW, Base, TimestampType


class TapBatchStatus:
    PROCESSED = "PROCESSED"      # пакет обработан целиком
    PARTIAL = "PARTIAL"          # обработана только допустимая часть
    REJECTED = "REJECTED"        # отклонён античитом / валидацией
    DUPLICATE = "DUPLICATE"      # повтор, возвращён результат первой обработки

    ALL: frozenset[str] = frozenset({PROCESSED, PARTIAL, REJECTED, DUPLICATE})


class TapBatch(Base):
    __tablename__ = "tap_batches"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # Идентификатор, назначенный клиентом. Уникален в пределах игрока.
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False)

    # Sequence от клиента — для обнаружения переупорядоченных/пропущенных пакетов.
    sequence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Сколько нажатий просил клиент и сколько сервер фактически принял.
    requested_taps: Mapped[int] = mapped_column(Integer, nullable=False)
    accepted_taps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Фактически начисленная награда (минимальные единицы DATS).
    reward_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default=TapBatchStatus.PROCESSED)

    # Ссылка на запись ledger, если начисление было.
    transaction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="SET NULL"), nullable=True
    )

    # Причина отклонения/частичной обработки (античит, энергия, лимит).
    reject_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)

    client_timestamp: Mapped[datetime | None] = mapped_column(TimestampType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    __table_args__ = (
        UniqueConstraint("user_id", "batch_id", name="uq_tap_batches_user_batch"),
        CheckConstraint("requested_taps >= 0", name="requested_non_negative"),
        CheckConstraint("accepted_taps >= 0", name="accepted_non_negative"),
        CheckConstraint("accepted_taps <= requested_taps", name="accepted_le_requested"),
        CheckConstraint("reward_amount >= 0", name="reward_non_negative"),
        CheckConstraint(
            "status IN ('PROCESSED','PARTIAL','REJECTED','DUPLICATE')",
            name="status_valid",
        ),
        Index("idx_tap_batches_user_created", "user_id", "created_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<TapBatch user={self.user_id} batch={self.batch_id} "
            f"{self.accepted_taps}/{self.requested_taps} {self.status}>"
        )


__all__ = ["TapBatch", "TapBatchStatus"]
