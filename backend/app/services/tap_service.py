"""Tap Engine — обработка нажатий.

Правила (ТЗ §7):

* клиент присылает только **намерение**: `batch_id`, количество нажатий,
  `sequence`, время сборки пакета;
* награду, допустимое количество нажатий и состояние энергии определяет
  **сервер** — фронтенд не может их задать;
* повторный `batch_id` возвращает результат первой обработки и не
  начисляет деньги повторно;
* ограничения: размер пакета, частота, энергия, последовательность,
  серверный cooldown.

Награда: `reward = tap_power × подтверждённое_количество_нажатий`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import (
    AntiCheatEventType,
    OperationType,
    Severity,
    TapBatch,
    TapBatchStatus,
    User,
)
from app.database.models.base import utcnow
from app.services.anti_cheat_service import AntiCheatService
from app.services.economy_service import EconomyService
from app.services.energy_service import settle_energy

logger = get_logger(__name__)


@dataclass(frozen=True)
class TapResult:
    """Результат обработки пакета нажатий."""

    batch_id: str
    accepted_taps: int
    requested_taps: int
    reward: int
    balance: int
    energy: int
    max_energy: int
    tap_power: int
    status: str
    replayed: bool = False
    reject_reason: str | None = None
    # Нажатия, отклонённые из-за лимитов (энергия/частота/размер).
    clamped: bool = field(default=False)

    @property
    def success(self) -> bool:
        return self.accepted_taps > 0


def compute_allowed_taps(
    *,
    requested: int,
    energy: int,
    elapsed_seconds: float,
    tap_power: int,
    batch_max: int,
    max_per_second: int,
    burst: int,
) -> tuple[int, str | None]:
    """Чистая функция расчёта допустимого числа нажатий.

    Возвращает (допустимо, причина_ограничения). Выделена для тестирования
    граничных значений без обращения к БД.
    """
    if requested <= 0:
        return 0, "empty_batch"

    # Жёсткий потолок размера пакета.
    allowed = min(requested, batch_max)
    reason = "batch_too_large" if allowed < requested else None

    # Энергия: каждый нажатие тратит единицу.
    if energy <= 0:
        return 0, reason or "no_energy"
    if allowed > energy:
        allowed = energy
        reason = reason or "insufficient_energy"

    # Частота: удерживаем заданную скорость плюс разовый запас.
    elapsed = max(0.0, elapsed_seconds)
    budget = int(elapsed * max_per_second) + burst
    if allowed > budget:
        allowed = budget
        reason = reason or "rate_limited"

    if allowed <= 0:
        return 0, reason or "rate_limited"

    # Защита от переполнения разумным потолком.
    if tap_power > 0 and allowed > 10**9 // tap_power:
        allowed = 10**9 // tap_power

    return allowed, reason


class TapService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    async def _lock_user(self, user_id: int) -> User:
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")
        return user

    async def _find_batch(self, user_id: int, batch_id: str) -> TapBatch | None:
        result = await self.session.execute(
            select(TapBatch).where(
                TapBatch.user_id == user_id, TapBatch.batch_id == batch_id
            )
        )
        return result.scalar_one_or_none()

    async def process_batch(
        self,
        *,
        user_id: int,
        batch_id: str,
        requested_taps: int,
        sequence: int | None = None,
        client_timestamp: datetime | None = None,
        source: str = "mini_app",
    ) -> TapResult:
        """Обрабатывает пакет нажатий. Одна транзакция: блокировка, расчёт,
        запись ledger и запись пакета."""
        if not batch_id or len(batch_id) > 64:
            raise ValidationFailed("Некорректный идентификатор пакета")
        if not isinstance(requested_taps, int) or requested_taps < 0:
            raise ValidationFailed("Некорректное количество нажатий")

        # 1. Блокировка игрока сериализует все его игровые операции.
        user = await self._lock_user(user_id)

        # 1а. Ограничения античита: RESTRICTED/BANNED не играют.
        #     Событие фиксируется в этой же транзакции — вызывающий код
        #     обязан сделать commit перед пробросом ошибки, иначе запись
        #     потеряется при откате.
        anti_cheat = AntiCheatService(self.session)
        await anti_cheat.ensure_can_play(user_id)

        # 2. Идемпотентность: повтор того же пакета не начисляет дважды.
        existing = await self._find_batch(user_id, batch_id)
        if existing is not None:
            await anti_cheat.record_event(
                user_id=user_id,
                event_type=AntiCheatEventType.DUPLICATE_BATCH,
                severity=Severity.INFO,
                metadata={"batch_id": batch_id},
            )
            return self._replay_result(existing, user)

        now = utcnow()

        # 3. Последовательность: устаревший пакет фиксируем, но не блокируем —
        #    причиной может быть нестабильная сеть, а не мошенничество.
        if (
            sequence is not None
            and user.last_tap_sequence is not None
            and sequence <= user.last_tap_sequence
        ):
            logger.warning(
                "Нарушена последовательность пакетов user=%s seq=%s last=%s",
                user.tg_id,
                sequence,
                user.last_tap_sequence,
            )
            await anti_cheat.record_event(
                user_id=user_id,
                event_type=AntiCheatEventType.SEQUENCE_OUT_OF_ORDER,
                severity=Severity.LOW,
                metadata={
                    "sequence": sequence,
                    "last_sequence": int(user.last_tap_sequence or 0),
                },
            )

        # 4. Восстановление энергии — до расчёта допустимого числа нажатий.
        await settle_energy(self.session, user, now)

        # 5. Сервер сам определяет допустимое количество нажатий.
        elapsed = 0.0
        if user.last_tap_at is not None:
            last_tap = user.last_tap_at
            if last_tap.tzinfo is None:
                last_tap = last_tap.replace(tzinfo=now.tzinfo)
            elapsed = (now - last_tap).total_seconds()

        allowed, reason = compute_allowed_taps(
            requested=requested_taps,
            energy=int(user.energy),
            elapsed_seconds=elapsed,
            tap_power=int(user.tap_power),
            batch_max=self.settings.TAP_BATCH_MAX,
            max_per_second=self.settings.TAP_MAX_PER_SECOND,
            burst=self.settings.TAP_BURST,
        )

        # 6. Пакет отклонён — фиксируем попытку и событие античита,
        #    но не двигаем баланс.
        if allowed <= 0:
            if reason in ("rate_limited", "batch_too_large"):
                event_type = (
                    AntiCheatEventType.TAP_RATE_EXCEEDED
                    if reason == "rate_limited"
                    else AntiCheatEventType.BATCH_TOO_LARGE
                )
                await anti_cheat.record_event(
                    user_id=user_id,
                    event_type=event_type,
                    severity=Severity.MEDIUM,
                    metadata={
                        "requested_taps": requested_taps,
                        "batch_max": self.settings.TAP_BATCH_MAX,
                    },
                )
            batch = TapBatch(
                user_id=user_id,
                batch_id=batch_id,
                sequence=sequence,
                requested_taps=requested_taps,
                accepted_taps=0,
                reward_amount=0,
                status=TapBatchStatus.REJECTED,
                reject_reason=reason,
                client_timestamp=client_timestamp,
            )
            self.session.add(batch)
            await self.session.flush()
            return TapResult(
                batch_id=batch_id,
                accepted_taps=0,
                requested_taps=requested_taps,
                reward=0,
                balance=int(user.balance),
                energy=int(user.energy),
                max_energy=int(user.max_energy),
                tap_power=int(user.tap_power),
                status=TapBatchStatus.REJECTED,
                reject_reason=reason,
            )

        # 6б. Частичная обработка из-за лимита — тоже фиксируем попытку
        #     превысить частоту/размер (энергия — штатное поведение).
        if allowed > 0 and reason in ("rate_limited", "batch_too_large"):
            await anti_cheat.record_event(
                user_id=user_id,
                event_type=(
                    AntiCheatEventType.TAP_RATE_EXCEEDED
                    if reason == "rate_limited"
                    else AntiCheatEventType.BATCH_TOO_LARGE
                ),
                severity=Severity.LOW,
                metadata={
                    "requested_taps": requested_taps,
                    "accepted_taps": allowed,
                },
            )

        # 7. Награда считается сервером: tap_power × подтверждённые нажатия.
        reward = int(user.tap_power) * allowed
        energy_after = int(user.energy) - allowed

        # 8. Списание энергии и начисление — одной транзакцией с ledger.
        #    Если начисление не пройдёт, откатится и расход энергии.
        user.energy = energy_after
        user.last_tap_at = now
        if sequence is not None:
            user.last_tap_sequence = max(
                sequence, int(user.last_tap_sequence or 0)
            )
        user.tap_count = int(user.tap_count) + allowed
        self.session.add(user)

        economy = EconomyService(self.session)
        economy_result = await economy.credit(
            user_id=user_id,
            amount=reward,
            operation_type=OperationType.TAP_REWARD,
            source=source,
            idempotency_key=f"tap:{batch_id}",
            reference_id=batch_id,
            metadata={
                "accepted_taps": allowed,
                "requested_taps": requested_taps,
                "tap_power": int(user.tap_power),
            },
        )

        batch = TapBatch(
            user_id=user_id,
            batch_id=batch_id,
            sequence=sequence,
            requested_taps=requested_taps,
            accepted_taps=allowed,
            reward_amount=reward,
            status=(
                TapBatchStatus.PROCESSED
                if allowed == requested_taps
                else TapBatchStatus.PARTIAL
            ),
            transaction_id=economy_result.transaction_id,
            reject_reason=reason,
            client_timestamp=client_timestamp,
        )
        self.session.add(batch)
        await self.session.flush()

        if allowed < requested_taps:
            logger.info(
                "Пакет обработан частично user=%s %s/%s причина=%s",
                user.tg_id,
                allowed,
                requested_taps,
                reason,
            )

        return TapResult(
            batch_id=batch_id,
            accepted_taps=allowed,
            requested_taps=requested_taps,
            reward=reward,
            balance=int(user.balance),
            energy=int(user.energy),
            max_energy=int(user.max_energy),
            tap_power=int(user.tap_power),
            status=batch.status,
            reject_reason=reason,
            clamped=allowed < requested_taps,
        )

    @staticmethod
    def _replay_result(batch: TapBatch, user: User) -> TapResult:
        """Возвращает результат первой обработки пакета без новых начислений."""
        return TapResult(
            batch_id=batch.batch_id,
            accepted_taps=int(batch.accepted_taps),
            requested_taps=int(batch.requested_taps),
            reward=int(batch.reward_amount),
            balance=int(user.balance),
            energy=int(user.energy),
            max_energy=int(user.max_energy),
            tap_power=int(user.tap_power),
            status=batch.status,
            replayed=True,
            reject_reason=batch.reject_reason,
        )


__all__ = ["TapService", "TapResult", "compute_allowed_taps"]
