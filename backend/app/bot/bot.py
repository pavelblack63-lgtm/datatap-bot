"""Жизненный цикл Telegram-бота: polling и webhook.

* polling (по умолчанию) — `dp.start_polling` в фоновой задаче;
* webhook — если задан `BOT_WEBHOOK_URL`: при старте ставится `set_webhook`,
  а обновления принимает маршрут `BOT_WEBHOOK_PATH` приложения (см.
  `app.main`), который зовёт `handle_webhook_update`.
"""

from __future__ import annotations

import asyncio

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.bot.handlers import create_dispatcher
from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def create_bot(settings: Settings | None = None) -> Bot:
    """Создаёт `Bot` с текстовыми ответами без Markdown-разметки по умолчанию."""
    settings = settings or get_settings()
    return Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_bot_stack(
    settings: Settings | None = None,
) -> tuple[Bot, Dispatcher]:
    """Бот + диспетчер, готовые к запуску."""
    settings = settings or get_settings()
    return create_bot(settings), create_dispatcher()


async def start_polling(bot: Bot, dp: Dispatcher) -> asyncio.Task[None]:
    """Запускает polling фоновой задачей. Возвращает задачу для остановки."""

    async def _run() -> None:
        try:
            logger.info("Бот запущен в режиме polling")
            await dp.start_polling(
                bot, handle_signals=False, allowed_updates=["message"]
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Смерть polling-задачи не должна ронять приложение:
            # ошибки логируются, приложение продолжает работать.
            logger.exception("Polling бота завершился с ошибкой")

    task = asyncio.create_task(_run(), name="bot-polling")
    return task


async def stop_polling(task: asyncio.Task[None] | None) -> None:
    """Останавливает polling и ждёт выхода задачи."""
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def setup_webhook(
    bot: Bot, settings: Settings, *, secret_token: str | None = None
) -> None:
    """Регистрирует webhook у Telegram (только при заданном URL).

    `secret_token` Telegram будет присылать в заголовке
    `X-Telegram-Bot-Api-Secret-Token` — приёмник сверяет его, чтобы
    посторонние не могли подсовывать обновления.
    """
    if not settings.BOT_WEBHOOK_URL:
        return
    await bot.set_webhook(
        url=settings.BOT_WEBHOOK_URL,
        drop_pending_updates=True,
        allowed_updates=["message"],
        secret_token=secret_token,
    )
    logger.info("Webhook бота установлен: %s", settings.BOT_WEBHOOK_URL)


async def handle_webhook_update(bot: Bot, dp: Dispatcher, body: bytes) -> None:
    """Разбирает JSON-обновление Telegram и отдаёт диспетчеру."""
    from aiogram.types import Update

    update = Update.model_validate_json(body)
    await dp.feed_update(bot, update)


__all__ = [
    "create_bot",
    "create_bot_stack",
    "handle_webhook_update",
    "setup_webhook",
    "start_polling",
    "stop_polling",
]
