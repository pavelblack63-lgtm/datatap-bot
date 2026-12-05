"""Маршруты магазина улучшений."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import UpgradeOut, UpgradePurchaseOut
from app.services.upgrade_service import UpgradeService

router = APIRouter(prefix="/upgrades", tags=["upgrades"])


@router.get("", response_model=list[UpgradeOut], summary="Каталог улучшений")
async def list_upgrades(current: CurrentUser, session: SessionDep) -> list[UpgradeOut]:
    """Каталог с текущими уровнями и доступностью покупки."""
    views = await UpgradeService(session).get_catalog_views(current.user.id)
    return [UpgradeOut.model_validate(view) for view in views]


@router.post(
    "/{code}/purchase",
    response_model=UpgradePurchaseOut,
    summary="Купить следующий уровень",
)
async def purchase_upgrade(
    current: CurrentUser,
    session: SessionDep,
    code: Annotated[str, Path(min_length=1, max_length=32)],
) -> UpgradePurchaseOut:
    """Списывает стоимость и применяет эффект — только через Economy Engine."""
    result = await UpgradeService(session).purchase(
        user_id=current.user.id, upgrade_code=code
    )
    return UpgradePurchaseOut(
        code=result.code,
        name=result.name,
        level=result.level,
        cost=result.cost,
        balance=result.balance,
        tap_power=result.tap_power,
        max_energy=result.max_energy,
        passive_income_rate=result.passive_income_rate,
        replayed=result.replayed,
    )


__all__ = ["router"]
