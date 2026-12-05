"""Маршруты комбо-кодов."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import ComboClaimOut, ComboClaimRequest
from app.services.combo_service import ComboService

router = APIRouter(prefix="/combo", tags=["combo"])


@router.post("/claim", response_model=ComboClaimOut, summary="Активировать комбо-код")
async def claim_combo(
    payload: ComboClaimRequest,
    current: CurrentUser,
    session: SessionDep,
) -> ComboClaimOut:
    """Начисляет награду кода. Одна активация на игрока — повтор идемпотентен."""
    result = await ComboService(session).claim(
        user_id=current.user.id, code=payload.code
    )
    return ComboClaimOut(
        code=result.code,
        reward=result.reward,
        balance=result.balance,
        replayed=result.replayed,
    )


__all__ = ["router"]
