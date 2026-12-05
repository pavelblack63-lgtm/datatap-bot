"""Подключение к PostgreSQL и фабрика сессий.

В проде схема управляется только Alembic (`scripts/migrate.sh`).
`create_all` доступен исключительно для тестов.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def build_engine(url: str | None = None) -> AsyncEngine:
    settings = get_settings()
    resolved = url or settings.resolved_database_url

    kwargs: dict[str, Any] = {
        "echo": settings.DB_ECHO,
        "pool_pre_ping": True,
        "future": True,
    }

    if resolved.startswith("sqlite"):
        # sqlite используется только в тестах: там нужен отдельный event loop.
        kwargs["poolclass"] = AsyncAdaptedQueuePool
    else:
        kwargs.update(
            {
                "poolclass": AsyncAdaptedQueuePool,
                "pool_size": settings.DB_POOL_SIZE,
                "max_overflow": settings.DB_MAX_OVERFLOW,
                "pool_recycle": 1800,
                "pool_timeout": 30,
            }
        )

    engine = create_async_engine(resolved, **kwargs)

    if not resolved.startswith("sqlite"):
        # Держим сессии в UTC: таймзона сессии влияет на интерпретацию timestamp.
        @event.listens_for(engine.sync_engine, "connect")
        def _set_utc(dbapi_conn: Any, _record: Any) -> None:  # pragma: no cover - драйверный хук
            with dbapi_conn.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
            dbapi_conn.commit()

    return engine


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = build_engine()
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
    return _session_factory


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Контекст сессии с авто-коммитом и откатом при исключении."""
    session = get_session_factory()()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI-зависимость: одна сессия на запрос, коммит в конце успешного запроса."""
    async with session_scope() as session:
        yield session


async def dispose_engine() -> None:
    """Штатно закрывает пул соединений при завершении приложения."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        logger.info("Пул соединений PostgreSQL закрыт")
    _engine = None
    _session_factory = None


async def init_db_for_tests() -> None:
    """Создаёт схему через metadata. Только для тестов — в проде используется Alembic."""
    from app.database.models import Base  # noqa: F401  (импорт регистрирует модели)

    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


__all__ = [
    "build_engine",
    "get_engine",
    "get_session",
    "get_session_factory",
    "session_scope",
    "dispose_engine",
    "init_db_for_tests",
]
