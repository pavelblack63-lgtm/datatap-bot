"""Административный сервис: дашборд, выборки игроков, корректировки, журналы.

Все изменения баланса идут через `EconomyService` (единый источник правды),
каждое админ-действие фиксируется в `admin_audit_logs` в одной транзакции
с самим действием: неудачное действие не оставляет следа в аудите.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import (
    AdminAuditLog,
    AntiCheatEvent,
    EconomyTransaction,
    OperationType,
    SuspicionLevel,
    User,
    UserRestriction,
)
from app.database.models.base import utcnow
from app.services.economy_service import EconomyResult, EconomyService

logger = get_logger(__name__)

# Пороги пагинации списка игроков/журналов.
_PAGE_LIMIT_MAX = 100
_REASON_MIN = 5


class AdminService:
    """Read-модели дашборда и журналируемые админ-операции."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ------------------------------------------------------------ дашборд
    async def dashboard(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Агрегаты для главного экрана панели.

        DAU/WAU считаются по последней активности (вход или тап): поля
        `last_login_at`/`last_tap_at` хранят самое свежее событие, поэтому
        «активен с момента» эквивалентно «был активен за период».
        """
        moment = now or utcnow()
        day_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=day_start.weekday())  # понедельник, UTC
        day_ago = moment - timedelta(hours=24)

        activity = func.greatest(User.last_login_at, User.last_tap_at)

        players_total = await self.session.scalar(
            select(func.count()).select_from(User)
        )
        players_active_day = await self.session.scalar(
            select(func.count()).select_from(User).where(activity >= day_start)
        )
        players_active_week = await self.session.scalar(
            select(func.count()).select_from(User).where(activity >= week_start)
        )
        players_new_day = await self.session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= day_start)
        )
        players_new_week = await self.session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= week_start)
        )

        balance_total = await self.session.scalar(
            select(func.coalesce(func.sum(User.balance), 0))
        )
        earned_total = await self.session.scalar(
            select(func.coalesce(func.sum(User.total_earned), 0))
        )
        spent_total = await self.session.scalar(
            select(func.coalesce(func.sum(User.total_spent), 0))
        )

        # Обороты за 24 часа по ledger: начисления и списания раздельно.
        credits = await self.session.scalar(
            select(func.coalesce(func.sum(EconomyTransaction.amount), 0)).where(
                EconomyTransaction.created_at >= day_ago,
                EconomyTransaction.amount > 0,
            )
        )
        debits_abs = await self.session.scalar(
            select(
                func.coalesce(func.sum(-EconomyTransaction.amount), 0)
            ).where(
                EconomyTransaction.created_at >= day_ago,
                EconomyTransaction.amount < 0,
            )
        )
        ops_day = await self.session.scalar(
            select(func.count()).select_from(EconomyTransaction).where(
                EconomyTransaction.created_at >= day_ago
            )
        )

        events_day = await self.session.scalar(
            select(func.count()).select_from(AntiCheatEvent).where(
                AntiCheatEvent.created_at >= day_ago
            )
        )
        events_day_high = await self.session.scalar(
            select(func.count()).select_from(AntiCheatEvent).where(
                AntiCheatEvent.created_at >= day_ago,
                AntiCheatEvent.severity.in_(("HIGH", "CRITICAL")),
            )
        )
        restricted_now = await self.session.scalar(
            select(func.count()).select_from(User).where(
                or_(
                    User.suspicion_level.in_(
                        (SuspicionLevel.RESTRICTED, SuspicionLevel.BANNED)
                    ),
                    User.is_restricted.is_(True),
                )
            )
        )

        level_rows = await self.session.execute(
            select(User.suspicion_level, func.count())
            .group_by(User.suspicion_level)
        )
        by_level = {level: count for level, count in level_rows.all()}

        return {
            "players_total": int(players_total or 0),
            "players_active_day": int(players_active_day or 0),
            "players_active_week": int(players_active_week or 0),
            "players_new_day": int(players_new_day or 0),
            "players_new_week": int(players_new_week or 0),
            "balance_total": int(balance_total or 0),
            "earned_total": int(earned_total or 0),
            "spent_total": int(spent_total or 0),
            "turnover_day_credits": int(credits or 0),
            "turnover_day_debits": int(debits_abs or 0),
            "turnover_day_ops": int(ops_day or 0),
            "events_day": int(events_day or 0),
            "events_day_high": int(events_day_high or 0),
            "restricted_now": int(restricted_now or 0),
            "suspicion_by_level": by_level,
        }

    # -------------------------------------------------------------- игроки
    async def list_players(
        self, *, search: str | None, limit: int, offset: int
    ) -> tuple[list[User], int]:
        """Страница игроков с поиском по tg_id/username/имени."""
        limit = max(1, min(limit, _PAGE_LIMIT_MAX))
        stmt = select(User)
        if search:
            needle = search.strip()[:64]
            if needle.isdigit():
                stmt = stmt.where(
                    or_(
                        User.tg_id == int(needle),
                        User.username.ilike(f"%{needle}%"),
                        User.first_name.ilike(f"%{needle}%"),
                    )
                )
            else:
                stmt = stmt.where(
                    or_(
                        User.username.ilike(f"%{needle}%"),
                        User.first_name.ilike(f"%{needle}%"),
                    )
                )

        total = int(
            await self.session.scalar(
                select(func.count()).select_from(stmt.subquery())
            )
            or 0
        )
        rows = (
            (
                await self.session.execute(
                    stmt.order_by(User.created_at.desc()).limit(limit).offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return list(rows), total

    async def get_player(self, user_id: int) -> User:
        user = await self.session.get(User, user_id)
        if user is None:
            raise NotFound("Игрок не найден")
        return user

    async def player_transactions(self, user_id: int, *, limit: int = 20) -> list[EconomyTransaction]:
        rows = (
            (
                await self.session.execute(
                    select(EconomyTransaction)
                    .where(EconomyTransaction.user_id == user_id)
                    .order_by(EconomyTransaction.created_at.desc(), EconomyTransaction.id.desc())
                    .limit(max(1, min(limit, _PAGE_LIMIT_MAX)))
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def player_events(self, user_id: int, *, limit: int = 20) -> list[AntiCheatEvent]:
        rows = (
            (
                await self.session.execute(
                    select(AntiCheatEvent)
                    .where(AntiCheatEvent.user_id == user_id)
                    .order_by(AntiCheatEvent.created_at.desc(), AntiCheatEvent.id.desc())
                    .limit(max(1, min(limit, _PAGE_LIMIT_MAX)))
                )
            )
            .scalars()
            .all()
        )
        return list(rows)

    async def active_restriction(self, user_id: int) -> UserRestriction | None:
        moment = utcnow()
        rows = (
            (
                await self.session.execute(
                    select(UserRestriction)
                    .where(
                        UserRestriction.user_id == user_id,
                        UserRestriction.lifted_at.is_(None),
                    )
                    .order_by(UserRestriction.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            if row.expires_at is None or row.expires_at > moment:
                return row
        return None

    # --------------------------------------------------------- корректировка
    async def adjust_balance(
        self,
        *,
        user_id: int,
        amount: int,
        reason: str,
        admin_tg_id: int,
        ip_address: str | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[EconomyResult, int]:
        """Начисление (`amount > 0`) или списание (`amount < 0`) с аудитом.

        Причина обязательна — финансовые действия без основания запрещены.
        `idempotency_key` — клиентский ключ повтора: повтор того же запроса
        (таймаут, ретрай) возвращает исходную операцию вместо второго
        списания. Возвращает результат ledger и id записи аудита.
        """
        clean_reason = (reason or "").strip()
        if len(clean_reason) < _REASON_MIN:
            raise ValidationFailed(
                f"Укажите причину корректировки (минимум {_REASON_MIN} символов)"
            )
        if amount == 0:
            raise ValidationFailed("Сумма корректировки не может быть нулевой")

        key = (idempotency_key or "").strip()
        if len(key) > 128:
            raise ValidationFailed("Ключ идемпотентности слишком длинный (максимум 128)")
        if not key:
            key = f"admin:adjust:{uuid.uuid4().hex}"

        economy = EconomyService(self.session)
        kwargs: dict[str, Any] = {
            "user_id": user_id,
            "amount": abs(amount),
            "operation_type": OperationType.ADMIN_ADJUSTMENT,
            "source": "admin_api",
            "idempotency_key": key,
            "metadata": {"admin_tg_id": admin_tg_id, "reason": clean_reason},
        }
        if amount > 0:
            result = await economy.credit(**kwargs)
        else:
            result = await economy.debit(**kwargs)

        if result.replayed and int(result.amount) != int(amount):
            # Тот же ключ, но другая сумма: ответ обещал бы не ту операцию,
            # которая реально в ledger. Деньги не двигались — безопасно отказаться.
            raise Conflict(
                "Ключ идемпотентности уже использован для операции с другой суммой",
                details={"recorded": int(result.amount), "requested": int(amount)},
            )

        if result.replayed:
            # Повтор не менял деньги и не создавал нового действия:
            # возвращаем аудит исходной операции.
            audit_id = (
                await self._audit_id_for_transaction(int(result.transaction_id))
                if result.transaction_id is not None
                else None
            )
            if audit_id is None:
                audit_id = await self.audit(
                    action="adjust_balance",
                    admin_tg_id=admin_tg_id,
                    target_type="user",
                    target_id=str(user_id),
                    reason=clean_reason,
                    transaction_id=result.transaction_id,
                    ip_address=ip_address,
                    metadata={
                        "amount": amount,
                        "balance_after": result.balance,
                        "replayed": True,
                    },
                )
            logger.info(
                "Админ: повтор корректировки user=%s amount=%s key=%s audit=%s",
                user_id,
                amount,
                key,
                audit_id,
            )
            return result, audit_id

        audit_id = await self.audit(
            action="adjust_balance",
            admin_tg_id=admin_tg_id,
            target_type="user",
            target_id=str(user_id),
            reason=clean_reason,
            transaction_id=result.transaction_id,
            ip_address=ip_address,
            metadata={"amount": amount, "balance_after": result.balance},
        )
        logger.info(
            "Админ: корректировка user=%s amount=%s by=%s audit=%s",
            user_id,
            amount,
            admin_tg_id,
            audit_id,
        )
        return result, audit_id

    async def _audit_id_for_transaction(self, transaction_id: int) -> int | None:
        """Ид записи аудита для операции ledger (для идемпотентных повторов)."""
        row = await self.session.execute(
            select(AdminAuditLog.id)
            .where(AdminAuditLog.transaction_id == transaction_id)
            .order_by(AdminAuditLog.id.asc())
        )
        value = row.scalar_one_or_none()
        return int(value) if value is not None else None

    # ---------------------------------------------------------------- аудит
    async def audit(
        self,
        *,
        action: str,
        admin_tg_id: int,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        transaction_id: int | None = None,
        ip_address: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Пишет запись журнала действий; возвращает её id."""
        entry = AdminAuditLog(
            admin_tg_id=admin_tg_id,
            admin_user_id=None,
            action=action,
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            transaction_id=transaction_id,
            ip_address=ip_address,
            metadata_json=metadata or {},
        )
        self.session.add(entry)
        await self.session.flush()
        return int(entry.id)

    # ------------------------------------------------------------- журналы
    async def list_events(
        self, *, user_id: int | None, severity: str | None, limit: int, offset: int
    ) -> tuple[list[tuple[AntiCheatEvent, int | None]], int]:
        """События античита с tg_id игрока (для разбора)."""
        limit = max(1, min(limit, _PAGE_LIMIT_MAX))
        stmt = select(AntiCheatEvent, User.tg_id).outerjoin(
            User, AntiCheatEvent.user_id == User.id
        )
        if user_id is not None:
            stmt = stmt.where(AntiCheatEvent.user_id == user_id)
        if severity:
            stmt = stmt.where(AntiCheatEvent.severity == severity)

        count_stmt = select(func.count()).select_from(
            stmt.order_by(None).subquery()
        )
        total = int(await self.session.scalar(count_stmt) or 0)
        rows = (
            await self.session.execute(
                stmt.order_by(
                    AntiCheatEvent.created_at.desc(), AntiCheatEvent.id.desc()
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(event, tg_id) for event, tg_id in rows], total

    async def list_audit(
        self, *, limit: int, offset: int
    ) -> tuple[list[AdminAuditLog], int]:
        limit = max(1, min(limit, _PAGE_LIMIT_MAX))
        total = int(
            await self.session.scalar(
                select(func.count()).select_from(AdminAuditLog)
            )
            or 0
        )
        rows = (
            (
                await self.session.execute(
                    select(AdminAuditLog)
                    .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            .scalars()
            .all()
        )
        return list(rows), total


__all__ = ["AdminService"]
