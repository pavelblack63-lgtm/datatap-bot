"""Игровые маршруты: состояние игрока и обработка пакета нажатий."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser, SessionDep, TapRateLimit
from app.api.schemas import (
    DailyStatusOut,
    GameConfigOut,
    GameStateOut,
    PassiveInfoOut,
    TapOut,
    TapRequest,
    UserProfileOut,
)
from app.core.config import DATS_SCALE, get_settings
from app.core.exceptions import AntiCheatBlocked
from app.core.logging import get_logger
from app.database.models.base import utcnow
from app.services.anti_cheat_service import (
    RESTRICTION_FULL_BAN,
    RESTRICTION_READ_ONLY,
    AntiCheatService,
    blocks_actions,
)
from app.services.daily_service import DailyRewardService
from app.services.passive_income_service import (
    accrue_for_user,
    compute_passive_income,
)
from app.services.tap_service import TapService
from app.services.user_service import UserService

logger = get_logger(__name__)

router = APIRouter(prefix="/game", tags=["game"])


@router.get("/state", response_model=GameStateOut, summary="Состояние игры")
async def game_state(current: CurrentUser, session: SessionDep) -> GameStateOut:
    """Актуальное состояние: баланс, энергия, пассивный доход, серия.

    Чтение **досчитывает** энергию и пассивный доход (строка игрока
    блокируется на время запроса), поэтому клиент всегда видит свежие
    значения, даже если воркер начисления ещё не отработал.
    """
    settings = get_settings()
    users = UserService(session)
    user = await users.get_state(current.user.id)

    if settings.PASSIVE_INCOME_ENABLED and user.passive_income_rate > 0:
        await accrue_for_user(session, user, source="game_state")
    pending_income, pending_seconds = _pending_passive(user)

    daily = await DailyRewardService(session).get_status(user.id)

    anti_cheat = AntiCheatService(session)
    restriction = await anti_cheat.active_restriction(user.id)
    blocked = blocks_actions(
        user.suspicion_level,
        restriction.restriction_type if restriction is not None else None,
    )
    block_reason = None
    if blocked:
        if restriction is not None and restriction.restriction_type in (
            RESTRICTION_READ_ONLY,
            RESTRICTION_FULL_BAN,
        ):
            block_reason = restriction.reason
        block_reason = block_reason or user.restricted_reason or "Игровая активность ограничена"

    return GameStateOut(
        user=UserProfileOut.model_validate(user),
        config=GameConfigOut(
            dats_scale=DATS_SCALE,
            tap_batch_max=settings.TAP_BATCH_MAX,
            tap_max_per_second=settings.TAP_MAX_PER_SECOND,
            tap_burst=settings.TAP_BURST,
            tap_cooldown_ms=settings.TAP_COOLDOWN_MS,
            energy_restore_sec=settings.ENERGY_RESTORE_SEC,
            passive_income_enabled=settings.PASSIVE_INCOME_ENABLED,
            daily_reward_base=settings.DAILY_REWARD_BASE,
            daily_reward_max_streak=settings.DAILY_REWARD_MAX_STREAK,
        ),
        daily=DailyStatusOut(**daily),
        passive=PassiveInfoOut(
            enabled=settings.PASSIVE_INCOME_ENABLED and user.passive_income_rate > 0,
            rate_per_minute=int(user.passive_income_rate),
            pending_income=pending_income,
            pending_seconds=pending_seconds,
        ),
        play_blocked=blocked,
        block_reason=block_reason,
    )


@router.post("/tap", response_model=TapOut, summary="Пакет нажатий")
async def tap(
    payload: TapRequest,
    session: SessionDep,
    current: CurrentUser,
    _: TapRateLimit,
) -> TapOut:
    """Принимает намерение нажать; награду и расход энергии считает сервер.

    Повтор того же `batch_id` возвращает прежний результат без
    повторного начисления (идемпотентность на уровне БД).
    """
    service = TapService(session)
    try:
        result = await service.process_batch(
            user_id=current.user.id,
            batch_id=payload.batch_id,
            requested_taps=payload.taps,
            sequence=payload.sequence,
            client_timestamp=payload.client_timestamp,
        )
    except AntiCheatBlocked:
        # Событие ограничения уже записано в этой транзакции — коммитим
        # перед пробросом, иначе откат стёр бы запись журнала.
        await session.commit()
        raise

    return TapOut(
        batch_id=result.batch_id,
        accepted_taps=result.accepted_taps,
        requested_taps=result.requested_taps,
        reward=result.reward,
        balance=result.balance,
        energy=result.energy,
        max_energy=result.max_energy,
        tap_power=result.tap_power,
        status=result.status,
        replayed=result.replayed,
        clamped=result.clamped,
        reject_reason=result.reject_reason,
        success=result.success,
    )


def _pending_passive(user) -> tuple[int, float]:
    """Сколько пассивного дохода накопилось с последнего начисления."""
    settings = get_settings()
    rate = int(user.passive_income_rate)
    if rate <= 0 or not settings.PASSIVE_INCOME_ENABLED:
        return 0, 0.0
    last = user.last_passive_income_at
    if last is None:
        return 0, 0.0
    now = utcnow()
    if last.tzinfo is None:
        last = last.replace(tzinfo=now.tzinfo)
    elapsed = max(0.0, (now - last).total_seconds())
    income, _consumed, _capped = compute_passive_income(
        rate_per_minute=rate,
        elapsed_seconds=elapsed,
        max_offline_seconds=settings.PASSIVE_MAX_OFFLINE_SEC,
    )
    return int(income), round(elapsed, 3)


__all__ = ["router"]
