"""Базовые соглашения ORM: именование ограничений, UTC-время, денежные типы."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import BigInteger, DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase

# Единый стиль именования ограничений — обязателен для читаемых миграций Alembic.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Осознанное время UTC с таймзоной. Единственный источник времени в БД."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    def to_dict(self) -> dict[str, Any]:
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}


# Типы переиспользуются, чтобы сигнатуры колонок были идентичны во всей схеме.
TimestampType = DateTime(timezone=True)
BigInt = BigInteger

# Серверное время. `now()` возвращает timestamptz — абсолютный момент времени,
# поэтому он корректен независимо от часового пояса сессии (требуется UTC в БД).
SERVER_NOW = func.now()


__all__ = ["Base", "utcnow", "NAMING_CONVENTION", "TimestampType", "BigInt", "SERVER_NOW"]
