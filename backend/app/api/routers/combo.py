"""Маршруты комбо-кодов."""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import ComboClaimOut, ComboClaimRequest
from app.core.dats import format_dats
from app.services.combo_service import ComboService

router = APIRouter(prefix="/combo", tags=["combo"])


@router.post("/claim", response_model=ComboClaimOut, summary="Активировать комбо-код")
async def claim_combo(
    payload: ComboClaimRequest,
    current: CurrentUser,
    session: SessionDep,
    request: Request,
) -> ComboClaimOut:
    """Начисляет награду кода. Одна активация на игрока — повтор идемпотентен."""
    result = await ComboService(session).claim(
        user_id=current.user.id, code=payload.code
    )
    if not result.replayed:
        request.app.state.notifier.enqueue(
            current.user.tg_id,
            f"🎉 Комбо-код активирован: +{format_dats(result.reward)} DATS\n"
            f"Баланс: {format_dats(result.balance)} DATS",
        )
    return ComboClaimOut(
        code=result.code,
        reward=result.reward,
        balance=result.balance,
        replayed=result.replayed,
    )


__all__ = ["router"]
