"""Маршруты ежедневной награды."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import DailyClaimOut, DailyStatusOut
from app.core.dats import format_dats
from app.services.daily_service import DailyRewardService

router = APIRouter(prefix="/daily", tags=["daily"])


@router.get("", response_model=DailyStatusOut, summary="Статус ежедневной награды")
async def daily_status(current: CurrentUser, session: SessionDep) -> DailyStatusOut:
    """Можно ли получить награду сегодня, размер серии и сумма."""
    status = await DailyRewardService(session).get_status(current.user.id)
    return DailyStatusOut(**status)


@router.post("/claim", response_model=DailyClaimOut, summary="Получить награду дня")
async def claim_daily(
    current: CurrentUser, session: SessionDep, request: Request
) -> DailyClaimOut:
    """Выдаёт награду за сегодня. Повтор в пределах дня идемпотентен."""
    result = await DailyRewardService(session).claim(current.user.id)

    # Уведомление о награде — только при первом получении (повтор
    # идемпотентен и не должен спамить в чат).
    if not result.replayed:
        request.app.state.notifier.enqueue(
            current.user.tg_id,
            "🎁 Ежедневная награда: "
            f"+{format_dats(result.amount)} DATS (день {result.streak_day} серии).\n"
            f"Баланс: {format_dats(result.balance)} DATS",
        )

    return DailyClaimOut(
        amount=result.amount,
        streak_day=result.streak_day,
        balance=result.balance,
        reward_date=result.reward_date.isoformat(),
        replayed=result.replayed,
    )


__all__ = ["router"]
