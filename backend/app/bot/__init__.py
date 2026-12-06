"""Telegram-бот DataTap 2.0 (aiogram 3)."""

from app.bot.bot import (
    create_bot,
    create_bot_stack,
    handle_webhook_update,
    setup_webhook,
    start_polling,
    stop_polling,
)
from app.bot.handlers import create_dispatcher, process_profile, process_start
from app.bot.notifier import Notifier

__all__ = [
    "Notifier",
    "create_bot",
    "create_bot_stack",
    "create_dispatcher",
    "handle_webhook_update",
    "process_profile",
    "process_start",
    "setup_webhook",
    "start_polling",
    "stop_polling",
]
