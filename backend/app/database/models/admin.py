"""Аудит действий администратора и настраиваемые параметры экономики."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import SERVER_NOW, Base, TimestampType


class AdminAuditLog(Base):
    """Неизменяемый журнал действий администратора.

    Записывается для каждого изменения, затрагивающего игроков или экономику:
    начисление, списание, ограничение, изменение настроек.
    """

    __tablename__ = "admin_audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    admin_tg_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    admin_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Обязательная причина для финансовых действий проверяется на уровне API.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Ссылка на запись ledger, если действие затрагивало баланс.
    transaction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("economy_transactions.id", ondelete="SET NULL"), nullable=True
    )

    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON, nullable=False, default=dict, server_default="{}"
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW, index=True
    )

    __table_args__ = (
        CheckConstraint("admin_tg_id > 0", name="admin_id_positive"),
    )

    def __repr__(self) -> str:
        return f"<AdminAuditLog {self.action} by={self.admin_tg_id} target={self.target_id}>"


class SystemSetting(Base):
    """Параметры экономики, изменяемые администратором без выката кода.

    Значение хранится в JSON — типизируется на уровне Pydantic-схем API.
    Каждое изменение фиксируется в `admin_audit_logs`.
    """

    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[Any] = mapped_column("value", JSON, nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Монотонная версия — позволяет обнаруживать конкурентные изменения.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    updated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        TimestampType,
        nullable=False,
        default=None,
        server_default=SERVER_NOW,
        onupdate=None,
    )

    def __repr__(self) -> str:
        return f"<SystemSetting {self.key} v{self.version}>"


__all__ = ["AdminAuditLog", "SystemSetting"]
