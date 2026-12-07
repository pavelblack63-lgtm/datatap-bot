"""Фабрика FastAPI-приложения DataTap 2.0.

Сборка приложения (`create_app`) отделена от модульного уровня, чтобы тесты
создавали свежий экземпляр с собственными лимитерами. `uvicorn app.main:app`
использует готовый экземпляр, созданный при импорте.
"""

from __future__ import annotations

import hmac
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.errors import register_exception_handlers
from app.api.middleware import (
    AccessLogMiddleware,
    BodyLimitMiddleware,
    RateLimitMiddleware,
)
from app.api.routers import (
    admin,
    auth,
    combo,
    daily,
    game,
    health,
    referral,
    tasks,
    upgrades,
)
from app.bot import (
    Notifier,
    create_bot_stack,
    handle_webhook_update,
    setup_webhook,
    start_polling,
    stop_polling,
)
from app.core.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.core.ratelimit import build_limiter
from app.database.session import dispose_engine
from app.workers import WorkerRunner

logger = get_logger(__name__)

# Маршруты с собственными лимитами: общий лимит запросов их не считает.
_API_EXEMPT_PATHS = ("/health", "/api/v1/game/tap")
_WINDOW_SEC = 60.0


def _build_redis(settings):
    """Создаёт клиента Redis (лениво) либо None, если он выключен."""
    if not settings.REDIS_ENABLED:
        return None
    import redis.asyncio as aioredis  # noqa: PLC0415 - опциональная зависимость

    return aioredis.from_url(settings.REDIS_URL, decode_responses=True)


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging()

    redis_client = _build_redis(settings)
    api_limiter = build_limiter(
        settings.RATE_LIMIT_API_PER_MINUTE, _WINDOW_SEC, redis_client=redis_client
    )
    auth_limiter = build_limiter(
        settings.RATE_LIMIT_AUTH_PER_MINUTE, _WINDOW_SEC, redis_client=redis_client
    )
    tap_limiter = build_limiter(
        settings.RATE_LIMIT_TAPS_PER_MINUTE, _WINDOW_SEC, redis_client=redis_client
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "DataTap backend запущен: env=%s version=%s",
            settings.ENVIRONMENT,
            settings.APP_VERSION,
        )

        # --- Telegram-бот ------------------------------------------------
        polling_task = None
        if settings.ENABLE_BOT:
            bot, dispatcher = create_bot_stack(settings)
            app.state.bot = bot
            app.state.dispatcher = dispatcher
            app.state.notifier.start(bot)
            if settings.BOT_WEBHOOK_URL:
                # Webhook: обновления принимает маршрут BOT_WEBHOOK_PATH.
                # Секрет либо из настроек, либо генерируется на каждый запуск
                # (set_webhook вызывается при старте, поэтому Telegram
                # всегда получает актуальное значение).
                secret = settings.BOT_WEBHOOK_SECRET or secrets.token_urlsafe(32)
                app.state.webhook_secret = secret
                await setup_webhook(bot, settings, secret_token=secret)
            else:
                polling_task = await start_polling(bot, dispatcher)
        else:
            app.state.bot = None
            app.state.dispatcher = None

        # --- Фоновые воркеры ---------------------------------------------
        runner = None
        if settings.WORKER_ENABLED:
            runner = WorkerRunner(settings)
            await runner.start(notifier=app.state.notifier)
        app.state.workers = runner

        try:
            yield
        finally:
            if runner is not None:
                await runner.stop()
            app.state.workers = None
            await stop_polling(polling_task)
            if app.state.bot is not None:
                await app.state.bot.session.close()
                logger.info("Сессия бота закрыта")
            await app.state.notifier.stop()
            if redis_client is not None:
                await redis_client.aclose()
            await dispose_engine()
            logger.info("DataTap backend остановлен")

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "Backend игры DataTap 2.0: авторизация Telegram Mini App, "
            "экономика (все суммы — целые минимальные единицы DATS), "
            "античит и антифрод-лимиты."
        ),
        lifespan=lifespan,
        debug=settings.DEBUG,
    )

    app.state.settings = settings
    app.state.api_limiter = api_limiter
    app.state.auth_limiter = auth_limiter
    app.state.tap_limiter = tap_limiter
    app.state.redis_client = redis_client
    # Очередь уведомлений бота: API кладёт сообщения, отправляет — бот.
    app.state.notifier = Notifier()
    app.state.bot = None
    app.state.dispatcher = None
    app.state.workers = None
    app.state.webhook_secret = ""

    # Webhook-приёмник обновлений Telegram (включается при заданном URL).
    if settings.ENABLE_BOT and settings.BOT_WEBHOOK_URL:

        async def telegram_webhook(request: Request) -> JSONResponse:
            bot = request.app.state.bot
            dispatcher = request.app.state.dispatcher
            if bot is None or dispatcher is None:
                return JSONResponse(
                    {"ok": False, "error": "bot is not started"}, status_code=503
                )
            # Секрет выставляется при старте вебхука; пустой секрет —
            # запущенный бот в другом режиме, запрос не принимаем.
            expected = request.app.state.webhook_secret
            received = request.headers.get("x-telegram-bot-api-secret-token", "")
            if not expected or not hmac.compare_digest(expected, received):
                return JSONResponse(
                    {"ok": False, "error": "invalid secret"}, status_code=403
                )
            body = await request.body()
            try:
                await handle_webhook_update(bot, dispatcher, body)
            except Exception:
                logger.exception("Ошибка обработки webhook-обновления")
                return JSONResponse({"ok": False}, status_code=500)
            return JSONResponse({"ok": True})

        app.add_api_route(
            settings.BOT_WEBHOOK_PATH,
            telegram_webhook,
            methods=["POST"],
            include_in_schema=False,
        )

    register_exception_handlers(app)

    prefix = settings.API_V1_PREFIX
    app.include_router(health.router)
    app.include_router(auth.router, prefix=prefix)
    app.include_router(game.router, prefix=prefix)
    app.include_router(upgrades.router, prefix=prefix)
    app.include_router(tasks.router, prefix=prefix)
    app.include_router(daily.router, prefix=prefix)
    app.include_router(combo.router, prefix=prefix)
    app.include_router(referral.router, prefix=prefix)
    app.include_router(admin.router, prefix=prefix)

    # Порядок добавления: последний добавленный — внешний.
    # Внутри: лимит тела -> rate limit -> access log -> CORS.
    app.add_middleware(
        BodyLimitMiddleware, max_bytes=settings.MAX_REQUEST_BODY_BYTES
    )
    app.add_middleware(
        RateLimitMiddleware,
        limiter=api_limiter,
        prefix="api",
        exempt_paths=_API_EXEMPT_PATHS,
        window_sec=_WINDOW_SEC,
    )
    app.add_middleware(AccessLogMiddleware)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    return app


app = create_app()

__all__ = ["create_app", "app"]
