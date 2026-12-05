"""Общие фикстуры тестов.

Тесты работают с настоящим PostgreSQL (см. docs/PLAN.md, Этап 1): поведение
CHECK-ограничений, `SELECT FOR UPDATE` и уникальных индексов отличается от
SQLite, поэтому интеграционные сценарии экономики требуют реальной БД.

Перед импортом приложения выставляются переменные окружения — иначе
`Settings` не пройдёт валидацию.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

# ---------------------------------------------------------------- настройки
# Значения выставляются ДО импорта app.* — см. app.core.config.
_TEST_DB_URL = os.environ.get(
    "DATATAP_TEST_DB_URL",
    "postgresql+asyncpg://datatap:datatap_local_pw@127.0.0.1:5432/datatap_test",
)

os.environ.update(
    {
        "SECRET_KEY": "unit_test_secret_key_not_for_production_use_0123456789",
        "REFRESH_TOKEN_SALT": "unit_test_refresh_salt_not_for_production_0123456789",
        "ENABLE_BOT": "false",
        # Тестовый токен бота: нужен для сборки подписи initData в API-тестах.
        "BOT_TOKEN": "7000000000:test_bot_token_for_unit_tests_only",
        "ENVIRONMENT": "development",
        "DEBUG": "true",
        "LOG_LEVEL": "WARNING",
        "DATABASE_URL": _TEST_DB_URL,
        "REDIS_ENABLED": "false",
        "WORKER_ENABLED": "false",
        "BACKEND_CORS_ORIGINS": "http://testserver",
        # Лимиты подняты, чтобы штатные тесты не упирались в rate limit;
        # сами лимиты проверяются отдельно понижением значения в рантайме.
        "RATE_LIMIT_API_PER_MINUTE": "1000000",
        "RATE_LIMIT_AUTH_PER_MINUTE": "1000000",
        "RATE_LIMIT_TAPS_PER_MINUTE": "1000000",
    }
)

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from app.core.config import reset_settings_cache  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

reset_settings_cache()

from app.database import session as db_session  # noqa: E402
from app.database.models import Base  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def anyio_backend() -> str:
    return "asyncio"


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _prepare_schema() -> AsyncIterator[None]:
    """Создаёт схему один раз на сессию тестов и освобождает пул в конце."""
    engine = db_session.get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    await db_session.dispose_engine()


@pytest_asyncio.fixture(autouse=True)
async def _clean_tables(_prepare_schema: None) -> AsyncIterator[None]:
    """Очищает таблицы между тестами, чтобы данные не протекали."""
    engine = db_session.get_engine()
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE "
                "admin_audit_logs, anti_cheat_events, combo_codes, daily_rewards, "
                "economy_transactions, referral_relationships, referral_rewards, "
                "system_settings, tap_batches, tasks, upgrade_catalog, user_combo_claims, "
                "user_restrictions, user_sessions, user_tasks, user_upgrades, users "
                "RESTART IDENTITY CASCADE"
            )
        )
    yield


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Отдельная сессия на тест. Коммит выполняется самим тестом там, где нужно."""
    async with db_session.get_session_factory()() as sess:
        yield sess
        await sess.rollback()


@pytest_asyncio.fixture
async def session_factory() -> Any:
    """Фабрика сессий — для тестов конкурентного доступа (несколько сессий)."""
    return db_session.get_session_factory()


@pytest.fixture
def settings():
    from app.core.config import get_settings

    return get_settings()


async def seed_catalog(session: AsyncSession) -> None:
    """Наполняет каталог улучшениями стандартным набором."""
    from app.database.models import DEFAULT_UPGRADES, UpgradeCatalog

    for item in DEFAULT_UPGRADES:
        session.add(UpgradeCatalog(**item))
    await session.flush()
