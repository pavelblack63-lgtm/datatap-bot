"""Health-check для оркестратора и `scripts/healthcheck.sh`."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import SessionDep
from app.api.schemas import HealthOut
from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["system"])

_MIGRATION_TABLE = "alembic_version"


@router.get("/health", response_model=HealthOut, summary="Проверка работоспособности")
async def health(request: Request, session: SessionDep) -> Response | HealthOut:
    """`200` — БД отвечает; `503` — сервис не готов принимать трафик.

    Ревизия Alembic запрашивается отдельно: в тестовой схеме (созданной
    через metadata) таблицы миграций нет, и это не должно ломать проверку.
    """
    settings = get_settings()
    database = "ok"
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - БД недоступна, это и есть ответ
        logger.error("Health-check: PostgreSQL не отвечает: %s", exc)
        database = "unavailable"
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 - соединение уже потеряно
            pass

    revision: str | None = None
    if database == "ok":
        try:
            revision = await session.scalar(
                text(f"SELECT version_num FROM {_MIGRATION_TABLE}")
            )
        except Exception:  # noqa: BLE001 - таблицы миграций может не быть
            revision = None

    payload = HealthOut(
        status="ok" if database == "ok" else "degraded",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        database=database,
        alembic_revision=revision,
    )
    if database != "ok":
        return JSONResponse(status_code=503, content=payload.model_dump())
    return payload


__all__ = ["router"]
