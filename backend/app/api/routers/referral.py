"""Маршруты реферальной программы."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser, SessionDep
from app.api.schemas import ReferralLinkOut, ReferralLinkRequest, ReferralOut
from app.core.config import get_settings
from app.services.referral_service import ReferralService

router = APIRouter(prefix="/referral", tags=["referral"])


@router.get("", response_model=ReferralOut, summary="Статистика приглашений")
async def referral_stats(current: CurrentUser, session: SessionDep) -> ReferralOut:
    """Собственный код, число приглашённых и заработано."""
    settings = get_settings()
    stats = await ReferralService(session).get_referral_stats(current.user.id)
    return ReferralOut(
        referral_code=current.user.referral_code,
        referred_count=int(stats["referred_count"]),
        earned_total=int(stats["earned_total"]),
        bonus_fixed=settings.REFERRAL_BONUS_FIXED,
        bonus_percent=settings.REFERRAL_BONUS_PERCENT,
    )


@router.post("/link", response_model=ReferralLinkOut, summary="Привязаться по коду")
async def referral_link(
    payload: ReferralLinkRequest,
    current: CurrentUser,
    session: SessionDep,
) -> ReferralLinkOut:
    """Привязывает игрока к пригласившему и платит пригласившему бонус."""
    result = await ReferralService(session).link(
        referral_code=payload.code,
        referred_user_id=current.user.id,
        source="mini_app",
    )
    return ReferralLinkOut(
        linked=True,
        referrer_reward=int(result.fixed_reward),
        replayed=bool(result.replayed),
    )


__all__ = ["router"]
