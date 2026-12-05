"""Energy Engine — восстановление энергии.

Формула (ТЗ §8):
    restored = floor(elapsed_seconds / ENERGY_RESTORE_SEC)
    energy   = min(max_energy, previous_energy + restored)

Ключевые свойства:

* **Остаток времени не теряется.** Метка времени сдвигается ровно на
  потреблённое число периодов, поэтому неполный период остаётся в зачёте.
* **При достижении максимума метка обновляется на `now`** — иначе после
  долгого простоя на максимуме первое же списание мгновенно вернуло бы
  полную энергию.
* **Источник времени — сервер.** Клиентское время не используется.
* **Отрицательный elapsed** (перенос часов, рассинхрон) не приводит к
  откату энергии: метка просто приводится к текущему моменту.

Все функции предполагают, что строка игрока уже заблокирована вызывающим
кодом (`SELECT ... FOR UPDATE`), иначе обновление энергии теряется при
конкурентных тапах.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.models import User
from app.database.models.base import utcnow

logger = get_logger(__name__)


def compute_restored(
    energy: int, max_energy: int, elapsed_seconds: float, period_seconds: int
) -> tuple[int, int]:
    """Чистая функция расчёта: возвращает (новая_энергия, потреблено_секунд).

    Выделена отдельно, чтобы граничные случаи тестировались без БД.
    """
    if period_seconds <= 0:
        raise ValueError("Период восстановления должен быть > 0")
    if elapsed_seconds <= 0:
        return energy, 0
    if energy >= max_energy:
        return max_energy, 0

    restored = int(elapsed_seconds // period_seconds)
    if restored <= 0:
        return energy, 0

    new_energy = min(max_energy, energy + restored)
    gained = new_energy - energy
    consumed = gained * period_seconds
    return new_energy, consumed


async def settle_energy(
    session: AsyncSession, user: User, now: datetime | None = None
) -> int:
    """Применяет восстановление энергии к игроку и возвращает актуальное значение.

    Вызывать при входе, перед тапом и при чтении состояния — так энергия
    корректна после перезапуска и долгого отсутствия.
    """
    settings = get_settings()
    moment = now or utcnow()

    last = user.last_energy_at
    if last is None:
        user.last_energy_at = moment
        return int(user.energy)

    # Приводим наивное время к aware-UTC, если БД отдала его без таймзоны.
    if last.tzinfo is None:
        last = last.replace(tzinfo=moment.tzinfo)

    elapsed = (moment - last).total_seconds()

    if elapsed < 0:
        # Часы сместились назад — не начисляем энергию из «будущего».
        logger.warning(
            "Отрицательный интервал восстановления user=%s elapsed=%.1fs",
            user.tg_id,
            elapsed,
        )
        user.last_energy_at = moment
        return int(user.energy)

    if int(user.energy) >= int(user.max_energy):
        # Игрок на максимуме: простой не даёт энергии, но метку всё равно
        # приводим к текущему моменту. Иначе после покупки улучшения,
        # увеличивающего максимум, «накопленный» простой дозаполнил бы его
        # задним числом.
        if elapsed > 0:
            user.last_energy_at = moment
        return int(user.energy)

    new_energy, consumed = compute_restored(
        int(user.energy), int(user.max_energy), elapsed, settings.ENERGY_RESTORE_SEC
    )

    if consumed == 0:
        # Ничего не начислено: метку не трогаем, остаток периода сохраняется.
        return int(user.energy)

    if new_energy >= int(user.max_energy):
        # Достигнут максимум — сбрасываем накопленный «простой»,
        # иначе после расхода энергия вернулась бы мгновенно.
        user.last_energy_at = moment
    else:
        user.last_energy_at = last + timedelta(seconds=consumed)

    user.energy = new_energy
    return new_energy


async def get_current_energy(
    session: AsyncSession, user_id: int, now: datetime | None = None
) -> int:
    """Возвращает энергию без записи изменений — для чтения состояния.

    Строку игрока блокирует: параллельный тап мог бы иначе изменить
    значение между чтением и выдачей ответа.
    """
    result = await session.execute(
        select(User).where(User.id == user_id).with_for_update()
    )
    user = result.scalar_one_or_none()
    if user is None:
        return 0
    return await settle_energy(session, user, now)


async def increase_max_energy(session: AsyncSession, user: User, delta: int) -> int:
    """Увеличивает максимум энергии и досчитывает уже накопленный простой.

    Важно: если игрок долго не заходил, а потом купил Cooling Fan, старая
    метка времени не должна выдать энергию «задним числом» сверх нового
    максимума — `settle_energy` ограничивает результат `max_energy`.
    """
    if delta <= 0:
        return int(user.max_energy)
    await settle_energy(session, user)
    user.max_energy = int(user.max_energy) + delta
    # Энергия не может превышать новый максимум задним числом.
    user.energy = min(int(user.energy), int(user.max_energy))
    return int(user.max_energy)


__all__ = [
    "compute_restored",
    "settle_energy",
    "get_current_energy",
    "increase_max_energy",
]
