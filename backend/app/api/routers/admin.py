"""Административный API: дашборд, игроки, экономика, античит, журналы.

Каждое изменяющее действие фиксируется в `admin_audit_logs` в одной
транзакции с результатом: финансовые операции — с id записи ledger.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.api.deps import AdminDep, SessionDep
from app.api.middleware import client_ip
from app.api.schemas import (
    AdminAdjustOut,
    AdminAdjustRequest,
    AdminAuditOut,
    AdminAuditPageOut,
    AdminDashboardOut,
    AdminEventOut,
    AdminEventPageOut,
    AdminMeOut,
    AdminPlayerDetailOut,
    AdminPlayerListOut,
    AdminPlayerOut,
    AdminResetScoreOut,
    AdminResetScoreRequest,
    AdminRestrictionOut,
    AdminRestrictOut,
    AdminRestrictRequest,
    AdminTransactionOut,
)
from app.core.exceptions import NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import SuspicionLevel, UserRestriction
from app.services.admin_service import AdminService
from app.services.anti_cheat_service import (
    RESTRICTION_FULL_BAN,
    RESTRICTION_READ_ONLY,
    RESTRICTION_TAP_LIMIT,
    AntiCheatService,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

_RESTRICTION_TYPES = (RESTRICTION_TAP_LIMIT, RESTRICTION_READ_ONLY, RESTRICTION_FULL_BAN)
_LEVELS = frozenset(SuspicionLevel.ALL)
_SEVERITIES = frozenset({"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"})


@router.get("/me", response_model=AdminMeOut, summary="Кто вошёл в панель")
async def admin_me(admin: AdminDep) -> AdminMeOut:
    user = admin.user
    return AdminMeOut(
        tg_id=admin.tg_id,
        username=user.username if user is not None else None,
        first_name=user.first_name if user is not None else None,
        via=admin.via,
    )


@router.get("/dashboard", response_model=AdminDashboardOut, summary="Дашборд")
async def admin_dashboard(admin: AdminDep, session: SessionDep) -> AdminDashboardOut:
    """DAU/WAU, обороты за сутки, события античита, заблокированные."""
    data = await AdminService(session).dashboard()
    return AdminDashboardOut(**data)


@router.get("/players", response_model=AdminPlayerListOut, summary="Список игроков")
async def admin_players(
    admin: AdminDep,
    session: SessionDep,
    search: str | None = Query(default=None, max_length=64, description="tg_id, username или имя"),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> AdminPlayerListOut:
    service = AdminService(session)
    rows, total = await service.list_players(search=search, limit=limit, offset=offset)
    return AdminPlayerListOut(
        items=[AdminPlayerOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/players/{user_id}", response_model=AdminPlayerDetailOut, summary="Карточка игрока"
)
async def admin_player_detail(
    admin: AdminDep, session: SessionDep, user_id: int
) -> AdminPlayerDetailOut:
    service = AdminService(session)
    user = await service.get_player(user_id)
    restriction = await service.active_restriction(user_id)
    transactions = await service.player_transactions(user_id)
    events = await service.player_events(user_id)
    return AdminPlayerDetailOut(
        player=AdminPlayerOut.model_validate(user),
        restriction=(
            AdminRestrictionOut.model_validate(restriction)
            if restriction is not None
            else None
        ),
        transactions=[
            AdminTransactionOut.model_validate(tx) for tx in transactions
        ],
        events=[_event_out(event, user.tg_id) for event in events],
    )


@router.post(
    "/players/{user_id}/adjust",
    response_model=AdminAdjustOut,
    summary="Корректировка баланса (начисление/списание)",
)
async def admin_adjust(
    user_id: int,
    payload: AdminAdjustRequest,
    admin: AdminDep,
    session: SessionDep,
    request: Request,
) -> AdminAdjustOut:
    """Меняет баланс через Economy Service; причина обязательна."""
    service = AdminService(session)
    # Игрок должен существовать до экономической операции (FK ledger).
    await service.get_player(user_id)
    result, audit_id = await service.adjust_balance(
        user_id=user_id,
        amount=payload.amount,
        reason=payload.reason,
        admin_tg_id=admin.tg_id,
        ip_address=client_ip(request.scope),
        idempotency_key=payload.idempotency_key,
    )
    return AdminAdjustOut(
        transaction_id=result.transaction_id,
        amount=payload.amount,
        balance=result.balance,
        audit_id=audit_id,
        replayed=result.replayed,
    )


@router.post(
    "/players/{user_id}/restrict",
    response_model=AdminRestrictOut,
    summary="Наложить ограничение",
)
async def admin_restrict(
    user_id: int,
    payload: AdminRestrictRequest,
    admin: AdminDep,
    session: SessionDep,
    request: Request,
) -> AdminRestrictOut:
    if payload.restriction_type not in _RESTRICTION_TYPES:
        raise ValidationFailed(
            f"Неизвестный тип ограничения: {payload.restriction_type}"
        )
    service = AdminService(session)
    await service.get_player(user_id)

    restriction = await AntiCheatService(session).restrict(
        user_id=user_id,
        restriction_type=payload.restriction_type,
        reason=payload.reason,
        admin_tg_id=admin.tg_id,
        expires_at=payload.expires_at,
    )
    audit_id = await service.audit(
        action="restrict",
        admin_tg_id=admin.tg_id,
        target_type="user",
        target_id=str(user_id),
        reason=payload.reason,
        ip_address=client_ip(request.scope),
        metadata={
            "restriction_id": restriction.id,
            "restriction_type": payload.restriction_type,
            "expires_at": payload.expires_at.isoformat() if payload.expires_at else None,
        },
    )
    return AdminRestrictOut(
        restriction=AdminRestrictionOut.model_validate(restriction),
        audit_id=audit_id,
    )


@router.post(
    "/restrictions/{restriction_id}/lift",
    response_model=AdminRestrictOut,
    summary="Снять ограничение",
)
async def admin_lift_restriction(
    restriction_id: int,
    admin: AdminDep,
    session: SessionDep,
    request: Request,
) -> AdminRestrictOut:
    service = AdminService(session)
    restriction = await session.get(UserRestriction, restriction_id)
    if restriction is None:
        raise NotFound("Ограничение не найдено")
    user_id = restriction.user_id

    lifted = await AntiCheatService(session).lift_restriction(
        restriction_id=restriction_id, admin_tg_id=admin.tg_id
    )
    audit_id = await service.audit(
        action="lift_restriction",
        admin_tg_id=admin.tg_id,
        target_type="user",
        target_id=str(user_id),
        reason=lifted.reason,
        ip_address=client_ip(request.scope),
        metadata={"restriction_id": restriction_id, "type": lifted.restriction_type},
    )
    return AdminRestrictOut(
        restriction=AdminRestrictionOut.model_validate(lifted),
        audit_id=audit_id,
    )


@router.post(
    "/players/{user_id}/reset-score",
    response_model=AdminResetScoreOut,
    summary="Сбросить счёт античита",
)
async def admin_reset_score(
    user_id: int,
    payload: AdminResetScoreRequest,
    admin: AdminDep,
    session: SessionDep,
    request: Request,
) -> AdminResetScoreOut:
    """Обнуляет подозрительность после разбора; ручные баны сохраняются."""
    service = AdminService(session)
    await service.get_player(user_id)

    result = await AntiCheatService(session).reset_score(
        user_id=user_id,
        admin_tg_id=admin.tg_id,
        reason=payload.reason,
    )
    audit_id = await service.audit(
        action="reset_score",
        admin_tg_id=admin.tg_id,
        target_type="user",
        target_id=str(user_id),
        reason=payload.reason,
        ip_address=client_ip(request.scope),
        metadata={"score": result.total_score, "level": result.suspicion_level},
    )
    return AdminResetScoreOut(
        suspicion_score=result.total_score,
        suspicion_level=result.suspicion_level,
        audit_id=audit_id,
    )


@router.get("/events", response_model=AdminEventPageOut, summary="События античита")
async def admin_events(
    admin: AdminDep,
    session: SessionDep,
    user_id: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> AdminEventPageOut:
    if severity is not None and severity not in _SEVERITIES:
        raise ValidationFailed(f"Неизвестная серьёзность: {severity}")
    rows, total = await AdminService(session).list_events(
        user_id=user_id, severity=severity, limit=limit, offset=offset
    )
    return AdminEventPageOut(
        items=[_event_out(event, tg_id) for event, tg_id in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/audit", response_model=AdminAuditPageOut, summary="Журнал действий админов")
async def admin_audit(
    admin: AdminDep,
    session: SessionDep,
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> AdminAuditPageOut:
    rows, total = await AdminService(session).list_audit(limit=limit, offset=offset)
    return AdminAuditPageOut(
        items=[_audit_out(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _audit_out(entry) -> AdminAuditOut:
    """Явная сборка: `metadata` в ORM — это MetaData, а не журнал."""
    return AdminAuditOut(
        id=entry.id,
        admin_tg_id=entry.admin_tg_id,
        action=entry.action,
        target_type=entry.target_type,
        target_id=entry.target_id,
        reason=entry.reason,
        transaction_id=entry.transaction_id,
        metadata=entry.metadata_json,
        created_at=entry.created_at,
    )


def _event_out(event, tg_id: int | None) -> AdminEventOut:
    """Явная сборка: в ORM атрибут журнала называется `metadata_json`."""
    return AdminEventOut(
        id=event.id,
        user_id=event.user_id,
        tg_id=tg_id,
        event_type=event.event_type,
        severity=event.severity,
        score=event.score,
        total_score=event.total_score,
        suspicion_level=event.suspicion_level,
        metadata=event.metadata_json,
        created_at=event.created_at,
    )


__all__ = ["router"]
