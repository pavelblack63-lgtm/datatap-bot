"""Фоновые воркеры DataTap 2.0.

Один процесс — один набор фоновых задач (`WorkerRunner`):

* **passive** — начисление пассивного дохода (`accrue_batch`, каждый игрок
  в отдельной транзакции с блокировкой строки);
* **decay** — затухание счёта античита (`decay_scores`);
* **cleanup** — истёкшие сессии и ограничения, устаревшие флаги;
* **notice** — уведомления о наложенных ограничениях через `Notifier`
  (водяной знак хранится в `system_settings`, чтобы после рестарта
  уведомления не дублировались и не терялись).

Каждый цикл — независимая задача: падение одного воркера логируется
и не останавливает остальные.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from sqlalchemy import delete, select, update

from app.bot.notifier import Notifier
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.database.models import (
    SystemSetting,
    User,
    UserRestriction,
    UserSession,
)
from app.database.models.base import utcnow
from app.database.session import session_scope
from app.services.anti_cheat_service import AntiCheatService
from app.services.passive_income_service import accrue_batch

logger = get_logger(__name__)

# Водяной знак отправленных уведомлений об ограничениях (id последнего).
NOTICE_WATERMARK_KEY = "bot.notice.last_restriction_id"

_RESTRICTION_TITLES = {
    "TAP_LIMIT": "ограничение нажатий",
    "READ_ONLY": "режим только чтения",
    "FULL_BAN": "полный бан",
}


# --------------------------------------------------------------- одиночные прогоны
async def run_passive_once() -> int:
    """Один проход пассивного дохода. Возвращает число обработанных игроков."""
    accruals = await accrue_batch()
    total = sum(item.income for item in accruals)
    if accruals:
        logger.info(
            "Пассивный доход: %s игроков, начислено %s минимальных единиц",
            len(accruals),
            total,
        )
    return len(accruals)


async def run_decay_once() -> int:
    """Один проход затухания счёта античита."""
    async with session_scope() as session:
        return await AntiCheatService(session).decay_scores()


async def run_cleanup_once() -> int:
    """Очищает истёкшие сессии/ограничения и устаревшие флаги игроков.

    Возвращает суммарное число затронутых строк.
    """
    now = utcnow()
    touched = 0
    async with session_scope() as session:
        # 1. Просроченные сессии (refresh истёк) удаляем целиком.
        expired_sessions = await session.execute(
            delete(UserSession).where(UserSession.expires_at < now)
        )
        touched += expired_sessions.rowcount or 0

        # 2. Истёкшие ручные ограничения помечаем снятыми (housekeeping:
        #    чтение и так игнорирует просроченные, но флаг должен честно
        #    отражать состояние).
        expired_restrictions = await session.execute(
            update(UserRestriction)
            .where(
                UserRestriction.expires_at.is_not(None),
                UserRestriction.expires_at < now,
                UserRestriction.lifted_at.is_(None),
            )
            .values(lifted_at=UserRestriction.expires_at)
        )
        touched += expired_restrictions.rowcount or 0

        # 3. Устаревший флаг is_restricted снимаем, если нет ни действующего
        #    ручного ограничения, ни порога уровней RESTRICTED/BANNED.
        stale_flags = await session.execute(
            update(User)
            .where(
                User.is_restricted.is_(True),
                ~User.id.in_(select(UserRestriction.user_id).where(
                    UserRestriction.lifted_at.is_(None),
                    (UserRestriction.expires_at.is_(None))
                    | (UserRestriction.expires_at > now),
                )),
                User.suspicion_level.notin_(("RESTRICTED", "BANNED")),
            )
            .values(is_restricted=False, restricted_reason=None)
        )
        touched += stale_flags.rowcount or 0

    if touched:
        logger.info("Очистка: затронуто строк=%s", touched)
    return touched


async def run_notice_once(notifier: Notifier) -> int:
    """Отправляет уведомления о новых ограничениях (водяной знак в БД).

    Возвращает число поставленных в очередь уведомлений.
    """
    async with session_scope() as session:
        row = await session.get(SystemSetting, NOTICE_WATERMARK_KEY)
        watermark = int(row.value_json) if row is not None else 0

        result = await session.execute(
            select(
                UserRestriction.id,
                User.tg_id,
                UserRestriction.restriction_type,
                UserRestriction.reason,
                UserRestriction.expires_at,
            )
            .join(User, User.id == UserRestriction.user_id)
            .where(UserRestriction.id > watermark)
            .order_by(UserRestriction.id)
        )
        rows = result.all()
        for _restriction_id, tg_id, kind, reason, expires_at in rows:
            title = _RESTRICTION_TITLES.get(kind, kind)
            text = f"⚠️ Вам наложено ограничение: {title}.\nПричина: {reason}"
            if expires_at is not None:
                text += f"\nДействует до: {expires_at:%d.%m.%Y %H:%M} UTC"
            text += "\nВопросы — администраторам проекта."
            notifier.enqueue(int(tg_id), text)

        if rows:
            last_id = int(rows[-1][0])
            if row is None:
                session.add(
                    SystemSetting(
                        key=NOTICE_WATERMARK_KEY,
                        value_json=last_id,
                        description="Id последнего ограничения с уведомлением",
                    )
                )
            else:
                row.value_json = last_id
                row.updated_at = utcnow()
                session.add(row)
    if rows:
        logger.info("Уведомления об ограничениях: поставлено %s", len(rows))
    return len(rows)


# --------------------------------------------------------------------- циклы
async def _loop(
    name: str,
    interval: float,
    stop: asyncio.Event,
    run: Callable[[], Awaitable[object]],
) -> None:
    """Периодически вызывает `run`; ошибки не прерывают цикл."""
    while not stop.is_set():
        started = asyncio.get_running_loop().time()
        try:
            await run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Воркер %s: итерация завершилась ошибкой", name)
        elapsed = asyncio.get_running_loop().time() - started
        remaining = max(0.1, interval - elapsed)
        try:
            await asyncio.wait_for(stop.wait(), remaining)
        except TimeoutError:
            continue


class WorkerRunner:
    """Управляет набором фоновых воркеров в одном процессе."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def running(self) -> bool:
        return bool(self._tasks) and any(not t.done() for t in self._tasks)

    @property
    def task_names(self) -> list[str]:
        """Имена задач воркеров (для диагностики и тестов)."""
        return [task.get_name() for task in self._tasks]

    async def start(self, notifier: Notifier | None = None) -> None:
        """Запускает воркеры (повторный вызов безопасен)."""
        if self.running:
            return
        self._stop.clear()
        specs: list[tuple[str, float, Callable[[], Awaitable[object]]]] = [
            (
                "passive",
                self.settings.PASSIVE_INCOME_INTERVAL_SEC,
                run_passive_once,
            ),
            (
                "decay",
                self.settings.ANTICHEAT_DECAY_INTERVAL_SEC,
                run_decay_once,
            ),
            (
                "cleanup",
                self.settings.CLEANUP_INTERVAL_SEC,
                run_cleanup_once,
            ),
        ]
        if notifier is not None:
            specs.append(
                ("notice", self.settings.CLEANUP_INTERVAL_SEC, lambda: run_notice_once(notifier))
            )

        self._tasks = [
            asyncio.create_task(
                _loop(name, interval, self._stop, run), name=f"worker-{name}"
            )
            for name, interval, run in specs
        ]
        logger.info(
            "Фоновые воркеры запущены: %s",
            ", ".join(name for name, _, _ in specs),
        )

    async def stop(self, timeout: float = 10.0) -> None:
        """Штатно останавливает все воркеры и ждёт их завершения."""
        if not self._tasks:
            return
        self._stop.set()
        tasks, self._tasks = self._tasks, []
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None:
                logger.error("Воркер завершился с ошибкой: %s", exc)
        logger.info("Фоновые воркеры остановлены")


__all__ = [
    "NOTICE_WATERMARK_KEY",
    "WorkerRunner",
    "run_cleanup_once",
    "run_decay_once",
    "run_notice_once",
    "run_passive_once",
]
