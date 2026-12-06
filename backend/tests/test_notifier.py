"""Тесты очереди уведомлений Telegram-бота."""

from __future__ import annotations

import asyncio

from app.bot.notifier import Notifier


class FakeBot:
    """Заглушка `Bot`: запоминает отправленные сообщения."""

    def __init__(self, *, fail: bool = False) -> None:
        self.messages: list[tuple[int, str]] = []
        self.fail = fail

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        if self.fail:
            raise RuntimeError("telegram недоступен")
        self.messages.append((chat_id, text))


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("условие не наступило за отведённое время")
        await asyncio.sleep(0.005)


async def test_enqueue_before_start_keeps_message():
    notifier = Notifier()
    assert notifier.enqueue(1, "привет") is True
    assert notifier.pending == 1
    assert notifier.history[-1] == (1, "привет")
    assert notifier.running is False


async def test_start_delivers_queued_messages():
    notifier = Notifier()
    bot = FakeBot()
    notifier.enqueue(42, "🎁 награда")
    notifier.start(bot)  # type: ignore[arg-type]
    try:
        await _wait_until(lambda: notifier.sent_count == 1)
        assert bot.messages == [(42, "🎁 награда")]
        assert notifier.pending == 0
    finally:
        await notifier.stop()
    assert notifier.running is False


async def test_send_failure_is_counted_not_raised():
    notifier = Notifier()
    notifier.enqueue(7, "сообщение")
    notifier.start(FakeBot(fail=True))  # type: ignore[arg-type]
    try:
        await _wait_until(lambda: notifier.dropped_count == 1)
        assert notifier.sent_count == 0
    finally:
        await notifier.stop()


async def test_full_queue_drops_new_message():
    notifier = Notifier(maxsize=1)
    assert notifier.enqueue(1, "первое") is True
    assert notifier.enqueue(2, "второе") is False
    assert notifier.dropped_count == 1
    assert notifier.pending == 1


async def test_stop_is_idempotent():
    notifier = Notifier()
    notifier.start(FakeBot())  # type: ignore[arg-type]
    await notifier.stop()
    await notifier.stop()  # повторная остановка безопасна
    assert notifier.running is False
