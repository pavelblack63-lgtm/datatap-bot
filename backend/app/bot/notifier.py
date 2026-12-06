"""Очередь уведомлений Telegram-бота.

API и воркеры не должны зависеть от живого `Bot` — они лишь ставят
сообщение в очередь (`enqueue`), а задача отправителя (запускается
вместе с ботом) раздаёт их через `Bot.send_message`.

Если бот в этом процессе не запущен, сообщения копятся в ограниченной
очереди и отправляются при следующем старте; при переполнении очередь
сбрасывает новое сообщение с предупреждением (уведомление — не источник
истины, его потеря не ломает экономику).
"""

from __future__ import annotations

import asyncio
from collections import deque

from aiogram import Bot

from app.core.logging import get_logger

logger = get_logger(__name__)

# Хвост для диагностики/тестов: сколько последних уведомлений помнит очередь.
_HISTORY_LIMIT = 200


class Notifier:
    """Асинхронная очередь уведомлений бота."""

    def __init__(self, *, maxsize: int = 1000) -> None:
        self._queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue(maxsize=maxsize)
        self._task: asyncio.Task[None] | None = None
        self._bot: Bot | None = None
        # Последние отправленные (или ожидающие) уведомления — для тестов.
        self.history: deque[tuple[int, str]] = deque(maxlen=_HISTORY_LIMIT)
        self.sent_count = 0
        self.dropped_count = 0

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def pending(self) -> int:
        return self._queue.qsize()

    def enqueue(self, tg_id: int, text: str) -> bool:
        """Ставит уведомление в очередь. False — очередь переполнена."""
        self.history.append((tg_id, text))
        try:
            self._queue.put_nowait((tg_id, text))
            return True
        except asyncio.QueueFull:
            self.dropped_count += 1
            logger.warning(
                "Очередь уведомлений переполнена — сообщение user=%s потеряно", tg_id
            )
            return False

    def start(self, bot: Bot) -> None:
        """Запускает задачу-отправитель (повторный вызов безопасен)."""
        if self.running:
            return
        self._bot = bot
        self._task = asyncio.create_task(self._run(), name="bot-notifier")

    async def stop(self) -> None:
        """Останавливает отправитель; неотправленное остаётся в очереди."""
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._bot = None

    async def _run(self) -> None:
        while True:
            tg_id, text = await self._queue.get()
            try:
                await self._send(tg_id, text)
            except asyncio.CancelledError:
                # Сообщение не ушло — возвращаем, чтобы не потерять при рестарте.
                self._queue.put_nowait((tg_id, text))
                raise

    async def _send(self, tg_id: int, text: str) -> None:
        bot = self._bot
        if bot is None:
            self.dropped_count += 1
            return
        try:
            await bot.send_message(tg_id, text)
            self.sent_count += 1
        except Exception:
            # Сеть/спам-лимит Telegram: уведомление не критично,
            # но терять его молча нельзя.
            self.dropped_count += 1
            logger.warning(
                "Не удалось отправить уведомление user=%s", tg_id, exc_info=True
            )


__all__ = ["Notifier"]
