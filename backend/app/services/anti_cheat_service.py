"""Anti-Cheat: события, счёт подозрительности, ограничения.

Модель (ТЗ §11):

* каждое нарушение — запись в `anti_cheat_events` с весом `score`;
* `users.suspicion_score` — сумма весов с **временным затуханием**
  (`ANTICHEAT_DECAY_PER_HOUR`): при новом событии и при плановом
  пересчёте старые баллы гаснут, чистый игрок возвращается в NORMAL;
* уровень подозрения определяется порогами из настроек:
  WATCH / SUSPICIOUS / RESTRICTED / BANNED;
* `RESTRICTED` и `BANNED` блокируют игровые операции
  (`is_restricted = true`), `UserRestriction` хранит ручные ограничения
  с причиной и сроком;
* разбор — вручную администратором (`MANUAL_REVIEW`, `reviewed_by`).

Счёт никогда не уменьшается ниже нуля и никогда не пишется напрямую
минуя `record_event` / `decay_scores`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AntiCheatBlocked, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import (
    AntiCheatEvent,
    AntiCheatEventType,
    Severity,
    SuspicionLevel,
    User,
    UserRestriction,
)
from app.database.models.base import utcnow

logger = get_logger(__name__)

# Вклад события в счёт по его серьёзности.
# INFO не наказывает (аналитика), дальше — растущий вес.
SEVERITY_SCORE: dict[str, int] = {
    Severity.INFO: 0,
    Severity.LOW: 5,
    Severity.MEDIUM: 15,
    Severity.HIGH: 30,
    Severity.CRITICAL: 60,
}

# Ручные ограничения.
RESTRICTION_TAP_LIMIT = "TAP_LIMIT"
RESTRICTION_READ_ONLY = "READ_ONLY"
RESTRICTION_FULL_BAN = "FULL_BAN"


def level_for_score(score: int, settings=None) -> str:
    """Чистая функция: уровень подозрения по суммарному счёту."""
    s = settings or get_settings()
    if score >= s.ANTICHEAT_BANNED_SCORE:
        return SuspicionLevel.BANNED
    if score >= s.ANTICHEAT_RESTRICTED_SCORE:
        return SuspicionLevel.RESTRICTED
    if score >= s.ANTICHEAT_SUSPICIOUS_SCORE:
        return SuspicionLevel.SUSPICIOUS
    if score >= s.ANTICHEAT_WATCH_SCORE:
        return SuspicionLevel.WATCH
    return SuspicionLevel.NORMAL


def apply_decay(
    score: int, last_activity: datetime | None, now: datetime, decay_per_hour: int
) -> int:
    """Чистая функция: гасит счёт пропорционально прошедшему времени."""
    if score <= 0 or decay_per_hour <= 0 or last_activity is None:
        return max(0, score)
    if last_activity.tzinfo is None:
        last_activity = last_activity.replace(tzinfo=now.tzinfo)
    elapsed_hours = (now - last_activity).total_seconds() / 3600.0
    if elapsed_hours <= 0:
        return score
    decayed = score - int(elapsed_hours * decay_per_hour)
    return max(0, decayed)


def blocks_actions(level: str, restriction_type: str | None = None) -> bool:
    """Чистая функция: запрещена ли игровая активность."""
    if level in (SuspicionLevel.RESTRICTED, SuspicionLevel.BANNED):
        return True
    return restriction_type in (
        RESTRICTION_READ_ONLY,
        RESTRICTION_FULL_BAN,
    )


@dataclass(frozen=True)
class EventResult:
    event_id: int
    score_delta: int
    total_score: int
    suspicion_level: str
    restricted: bool


class AntiCheatService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    # ----------------------------------------------------------- события
    async def record_event(
        self,
        *,
        user_id: int | None,
        event_type: str,
        severity: str = Severity.LOW,
        metadata: dict | None = None,
        ip_address: str | None = None,
        score_delta: int | None = None,
        zero: bool = False,
        now: datetime | None = None,
    ) -> EventResult:
        """Фиксирует событие и обновляет счёт/уровень игрока.

        `zero=True` — сброс счёта вручную (после разбора): итог обнуляется,
        в журнал пишется фактическое уменьшение.
        """
        if event_type not in AntiCheatEventType.ALL:
            raise ValidationFailed(f"Неизвестный тип события античита: {event_type}")
        if severity not in Severity.ALL:
            raise ValidationFailed(f"Недопустимая серьёзность: {severity}")

        moment = now or utcnow()
        delta = SEVERITY_SCORE[severity] if score_delta is None else score_delta

        if user_id is None:
            # Событие без привязки к игроку (например, подбор initData):
            # журнал пишем, счёт не трогаем.
            event = AntiCheatEvent(
                user_id=None,
                event_type=event_type,
                severity=severity,
                score=0,
                total_score=0,
                suspicion_level=SuspicionLevel.NORMAL,
                metadata_json=metadata or {},
                ip_address=ip_address,
                created_at=moment,
            )
            self.session.add(event)
            await self.session.flush()
            return EventResult(event.id, 0, 0, SuspicionLevel.NORMAL, False)

        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        # Затухание старых баллов — до начисления нового вклада.
        last_event_at = await self._last_event_at(user_id)
        decayed = apply_decay(
            int(user.suspicion_score),
            last_event_at,
            moment,
            self.settings.ANTICHEAT_DECAY_PER_HOUR,
        )
        if zero:
            # Ручной сброс: итог обнуляется, в журнал — фактическое уменьшение.
            delta = -decayed
            total = 0
        else:
            total = max(0, decayed + delta)
        level = level_for_score(total, self.settings)
        auto_blocked = level in (SuspicionLevel.RESTRICTED, SuspicionLevel.BANNED)

        # Флаг учитывает и автоуровень, и действующее ручное ограничение:
        # сброс счёта не должен снимать наложенный администратором бан.
        manual = await self.active_restriction(user_id)
        manual_blocked = manual is not None and manual.restriction_type in (
            RESTRICTION_READ_ONLY,
            RESTRICTION_FULL_BAN,
        )
        restricted = auto_blocked or manual_blocked

        user.suspicion_score = total
        user.suspicion_level = level
        user.is_restricted = restricted
        if restricted:
            if manual_blocked:
                user.restricted_reason = manual.reason[:255]
            elif not user.restricted_reason:
                user.restricted_reason = f"auto:{event_type}"
        else:
            user.restricted_reason = None
        self.session.add(user)

        event = AntiCheatEvent(
            user_id=user_id,
            event_type=event_type,
            severity=severity,
            score=delta,
            total_score=total,
            suspicion_level=level,
            metadata_json=metadata or {},
            ip_address=ip_address,
            created_at=moment,
        )
        self.session.add(event)
        await self.session.flush()

        if restricted:
            logger.warning(
                "Игрок ограничен античитом user=%s level=%s score=%s event=%s",
                user.tg_id,
                level,
                total,
                event_type,
            )
        return EventResult(event.id, delta, total, level, restricted)

    async def _last_event_at(self, user_id: int) -> datetime | None:
        result = await self.session.execute(
            select(func.max(AntiCheatEvent.created_at)).where(
                AntiCheatEvent.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    # ------------------------------------------------------- пересчёты
    async def decay_scores(self, *, now: datetime | None = None) -> int:
        """Гасит счёт игроков с учётом прошедшего времени. Возвращает число
        изменённых игроков. Вызывается воркером периодически."""
        moment = now or utcnow()

        rows = (
            await self.session.execute(
                select(User.id, User.suspicion_score, User.suspicion_level)
                .where(User.suspicion_score > 0)
                .with_for_update()
            )
        ).all()

        changed = 0
        for user_id, score, _level in rows:
            last_at = await self._last_event_at(user_id)
            decayed = apply_decay(
                int(score), last_at, moment, self.settings.ANTICHEAT_DECAY_PER_HOUR
            )
            if decayed == int(score):
                continue
            new_level = level_for_score(decayed, self.settings)
            await self.session.execute(
                update(User)
                .where(User.id == user_id)
                .values(
                    suspicion_score=decayed,
                    suspicion_level=new_level,
                    is_restricted=new_level
                    in (SuspicionLevel.RESTRICTED, SuspicionLevel.BANNED),
                    restricted_reason=(
                        None
                        if new_level
                        not in (SuspicionLevel.RESTRICTED, SuspicionLevel.BANNED)
                        else User.restricted_reason
                    ),
                )
            )
            changed += 1
        await self.session.flush()
        if changed:
            logger.info("Античит: затухание счёта применено к %s игрокам", changed)
        return changed

    async def reset_score(
        self,
        *,
        user_id: int,
        admin_tg_id: int,
        reason: str,
        now: datetime | None = None,
    ) -> EventResult:
        """Обнуляет счёт вручную (после разбора) с журналом события.

        Действующие ручные ограничения при этом сохраняются: сброс
        подозрительности не отменяет бан, наложенный администратором.
        """
        if not reason or len(reason) > 255:
            raise ValidationFailed("Требуется причина сброса (до 255 символов)")
        return await self.record_event(
            user_id=user_id,
            event_type=AntiCheatEventType.MANUAL_REVIEW,
            severity=Severity.INFO,
            metadata={"admin_tg_id": admin_tg_id, "reason": reason, "reset": True},
            zero=True,
            now=now,
        )

    # ------------------------------------------------------- ограничения
    async def restrict(
        self,
        *,
        user_id: int,
        restriction_type: str,
        reason: str,
        admin_tg_id: int | None = None,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> UserRestriction:
        """Накладывает ручное ограничение и обновляет флаги игрока."""
        if restriction_type not in (
            RESTRICTION_TAP_LIMIT,
            RESTRICTION_READ_ONLY,
            RESTRICTION_FULL_BAN,
        ):
            raise ValidationFailed(
                f"Неизвестный тип ограничения: {restriction_type}"
            )
        if not reason or len(reason) > 255:
            raise ValidationFailed("Требуется причина ограничения (до 255 символов)")

        moment = now or utcnow()
        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        restriction = UserRestriction(
            user_id=user_id,
            restriction_type=restriction_type,
            reason=reason,
            expires_at=expires_at,
            created_by=admin_tg_id,
            created_at=moment,
        )
        self.session.add(restriction)

        if restriction_type in (RESTRICTION_READ_ONLY, RESTRICTION_FULL_BAN):
            # Флаг ставим только для действующего ограничения: истёкшее
            # не должно блокировать игру.
            active_now = expires_at is None or expires_at > moment
            if active_now:
                user.is_restricted = True
                user.restricted_reason = reason[:255]
                self.session.add(user)

        await self.session.flush()
        logger.warning(
            "Ручное ограничение user=%s type=%s reason=%s by=%s",
            user.tg_id,
            restriction_type,
            reason,
            admin_tg_id,
        )
        return restriction

    async def lift_restriction(
        self, *, restriction_id: int, admin_tg_id: int, now: datetime | None = None
    ) -> UserRestriction:
        """Снимает ограничение; флаги игрока пересчитываются."""
        moment = now or utcnow()
        restriction = await self.session.get(UserRestriction, restriction_id)
        if restriction is None:
            raise NotFound("Ограничение не найдено")
        if restriction.lifted_at is not None:
            raise ValidationFailed("Ограничение уже снято")

        restriction.lifted_at = moment
        restriction.lifted_by = admin_tg_id
        self.session.add(restriction)
        # Важно: фабрика сессий работает с autoflush=False — без явного
        # flush подсчёт ниже увидел бы наше же ограничение как активное.
        await self.session.flush()

        user = (
            await self.session.execute(
                select(User)
                .where(User.id == restriction.user_id)
                .with_for_update()
            )
        ).scalar_one()
        # Есть ли ещё активные ограничения?
        active = await self.session.scalar(
            select(func.count())
            .select_from(UserRestriction)
            .where(
                UserRestriction.user_id == user.id,
                UserRestriction.lifted_at.is_(None),
                UserRestriction.restriction_type.in_(
                    [RESTRICTION_READ_ONLY, RESTRICTION_FULL_BAN]
                ),
            )
        )
        level_ok = level_for_score(int(user.suspicion_score), self.settings) not in (
            SuspicionLevel.RESTRICTED,
            SuspicionLevel.BANNED,
        )
        if int(active or 0) == 0 and level_ok:
            user.is_restricted = False
            user.restricted_reason = None
            self.session.add(user)

        await self.session.flush()
        return restriction

    async def active_restriction(self, user_id: int) -> UserRestriction | None:
        """Действующее ограничение игрока (не снятое и не истёкшее)."""
        moment = utcnow()
        result = await self.session.execute(
            select(UserRestriction)
            .where(
                UserRestriction.user_id == user_id,
                UserRestriction.lifted_at.is_(None),
            )
            .order_by(UserRestriction.created_at.desc())
        )
        for row in result.scalars().all():
            if row.expires_at is None or row.expires_at > moment:
                return row
        return None

    # ----------------------------------------------------------- проверки
    async def ensure_can_play(self, user_id: int) -> None:
        """Бросает `AntiCheatBlocked`, если игроку закрыта игра.

        Источники блокировки: уровень подозрения (авто) и действующее
        ручное ограничение. Устаревший флаг `is_restricted` (истёкшее
        ограничение) снимается автоматически.
        """
        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        auto_blocked = user.suspicion_level in (
            SuspicionLevel.RESTRICTED,
            SuspicionLevel.BANNED,
        )
        restriction = await self.active_restriction(user_id)
        manual_blocked = restriction is not None and restriction.restriction_type in (
            RESTRICTION_READ_ONLY,
            RESTRICTION_FULL_BAN,
        )

        if not auto_blocked and not manual_blocked and user.is_restricted:
            # Ограничение снято/истекло, а флаг остался — чиним рассинхрон.
            user.is_restricted = False
            user.restricted_reason = None
            self.session.add(user)
            await self.session.flush()

        if auto_blocked or manual_blocked:
            await self.record_event(
                user_id=user_id,
                event_type=AntiCheatEventType.RESTRICTED_USER_ACTION,
                severity=Severity.MEDIUM,
                metadata={
                    "suspicion_level": user.suspicion_level,
                    "restriction": (
                        restriction.restriction_type if restriction else None
                    ),
                },
            )
            raise AntiCheatBlocked(
                "Игровая активность ограничена",
                details={
                    "level": user.suspicion_level,
                    "restriction": (
                        restriction.restriction_type if restriction else None
                    ),
                },
            )

    # ------------------------------------------------------ аудит баланса
    async def audit_ledger(self, user_id: int) -> bool:
        """Сверяет баланс с ledger; при рассинхроне пишет CRITICAL-событие."""
        from app.services.economy_service import EconomyService

        ok, report = await EconomyService(self.session).verify_consistency(user_id)
        if not ok:
            await self.record_event(
                user_id=user_id,
                event_type=AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA,
                severity=Severity.CRITICAL,
                metadata=report,
            )
        return ok


__all__ = [
    "AntiCheatService",
    "EventResult",
    "level_for_score",
    "apply_decay",
    "blocks_actions",
    "SEVERITY_SCORE",
    "RESTRICTION_TAP_LIMIT",
    "RESTRICTION_READ_ONLY",
    "RESTRICTION_FULL_BAN",
]
