"""Реферальный движок.

Модель (соответствует схеме `referral_relationships` / `referral_rewards`):

* связь «пригласивший — приглашённый» создаётся **один раз** — уникальный
  индекс на `referred_user_id` не даёт сменить пригласившего;
* фиксированный бонус (`REFERRAL_BONUS_FIXED`) выплачивается пригласившему
  один раз за каждого приглашённого;
* процентный бонус (`REFERRAL_BONUS_PERCENT`) выплачивается один раз —
  с первой подходящей операции приглашённого (уникальность
  `UNIQUE(referred_user_id, reward_kind)` гарантирует это на уровне БД);
* каждая выплата имеет собственную запись в ledger через `EconomyService`;
* повторная обработка (гонка, ретрай) не создаёт вторую выплату:
  конфликт уникального ограничения превращается в идемпотентный повтор.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppError, Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import (
    OperationType,
    ReferralRelationship,
    ReferralReward,
    RewardKind,
    User,
)
from app.services.economy_service import EconomyService

logger = get_logger(__name__)


@dataclass(frozen=True)
class LinkResult:
    referrer_user_id: int
    referred_user_id: int
    fixed_reward: int
    balance_after: int
    replayed: bool = False


@dataclass(frozen=True)
class PercentRewardResult:
    referrer_user_id: int
    amount: int
    balance_after: int
    replayed: bool = False


class ReferralService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    # ------------------------------------------------------------- внутреннее
    async def _find_referrer_by_code(self, code: str) -> User:
        result = await self.session.execute(
            select(User).where(User.referral_code == code).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Реферальный код не найден")
        return user

    async def _existing_relationship(
        self, referred_user_id: int
    ) -> ReferralRelationship | None:
        result = await self.session.execute(
            select(ReferralRelationship).where(
                ReferralRelationship.referred_user_id == referred_user_id
            )
        )
        return result.scalar_one_or_none()

    async def _find_reward(
        self, referred_user_id: int, kind: str
    ) -> ReferralReward | None:
        result = await self.session.execute(
            select(ReferralReward).where(
                ReferralReward.referred_user_id == referred_user_id,
                ReferralReward.reward_kind == kind,
            )
        )
        return result.scalar_one_or_none()

    # --------------------------------------------------------------- публичное
    async def link(
        self,
        *,
        referral_code: str,
        referred_user_id: int,
        source: str | None = None,
    ) -> LinkResult:
        """Привязывает приглашённого к пригласившему и платит фиксированный бонус.

        Идемпотентна: повторное привязывание того же игрока возвращает
        существующую связь и не платит второй раз.
        """
        if not referral_code:
            raise ValidationFailed("Не передан реферальный код")

        referred = await self.session.get(
            User, referred_user_id, with_for_update=True
        )
        if referred is None:
            raise NotFound("Игрок не найден")

        referrer = await self._find_referrer_by_code(referral_code)

        if referrer.id == referred.id:
            raise ValidationFailed("Нельзя использовать собственный реферальный код")

        # Повторная привязка: возвращаем существующее состояние.
        existing = await self._existing_relationship(referred_user_id)
        if existing is not None:
            if existing.referrer_user_id != referrer.id:
                raise Conflict("Игрок уже привязан к другому пригласившему")
            reward = await self._find_reward(referred_user_id, RewardKind.FIXED)
            return LinkResult(
                referrer_user_id=referrer.id,
                referred_user_id=referred_user_id,
                fixed_reward=int(reward.amount) if reward else 0,
                balance_after=int(referrer.balance),
                replayed=True,
            )

        settings = self.settings
        fixed = settings.REFERRAL_BONUS_FIXED

        # Связь создаётся первой: уникальный индекс ловит конкурентную привязку.
        relationship = ReferralRelationship(
            referrer_user_id=referrer.id,
            referred_user_id=referred_user_id,
            source=source,
        )
        self.session.add(relationship)

        try:
            await self.session.flush()
        except IntegrityError as err:
            # Конкурент успел привязать — откат savepoint не нужен, транзакция
            # откатывается вызывающим кодом; сообщаем о конфликте.
            raise Conflict("Игрок уже привязан к пригласившему") from err

        balance_after = int(referrer.balance)
        if fixed > 0:
            economy = EconomyService(self.session)
            result = await economy.credit(
                user_id=referrer.id,
                amount=fixed,
                operation_type=OperationType.REFERRAL_BONUS,
                source="referral:link",
                idempotency_key=f"ref:fixed:{referred_user_id}",
                reference_id=str(referred_user_id),
                metadata={"referred_user_id": referred_user_id, "source": source},
            )
            balance_after = result.balance

            reward = ReferralReward(
                referrer_user_id=referrer.id,
                referred_user_id=referred_user_id,
                reward_kind=RewardKind.FIXED,
                amount=fixed,
                transaction_id=result.transaction_id,
            )
            self.session.add(reward)
            await self.session.flush()

        logger.info(
            "Реферальная привязка referrer=%s referred=%s bonus=%s",
            referrer.id,
            referred_user_id,
            fixed,
        )
        return LinkResult(
            referrer_user_id=referrer.id,
            referred_user_id=referred_user_id,
            fixed_reward=fixed,
            balance_after=balance_after,
            replayed=False,
        )

    async def try_link(
        self, *, user: User, referral_code: str, source: str
    ) -> bool:
        """Привязывает пригласившего по `start_param`, не ломая операцию входа.

        Используется авторизацией Mini App и ботом (`/start <код>`).
        Конфликт (дубль, чужой код, собственный код) перехватывается:
        привязка откатывается только до savepoint, остальные изменения
        (регистрация, сессия) остаются целыми. Возвращает True, если
        привязка выполнена в этом вызове.
        """
        try:
            existing = await self.get_referrer_of(user.id)
            if existing is not None:
                return False
            async with self.session.begin_nested():
                await self.link(
                    referral_code=referral_code,
                    referred_user_id=user.id,
                    source=source,
                )
        except AppError as exc:
            logger.info(
                "Реферальная привязка отклонена user_id=%s code_len=%s: %s",
                user.id,
                len(referral_code),
                exc.message,
            )
            return False
        return True

    async def credit_percent(
        self,
        *,
        referred_user_id: int,
        amount: int,
        operation_type: str,
        source_transaction_id: int,
        metadata: dict[str, Any] | None = None,
    ) -> PercentRewardResult | None:
        """Платит пригласившему процент с операции приглашённого.

        Возвращает `None`, если процентный бонус уже выплачен или операция
        не входит в `REFERRAL_PERCENT_SOURCES`. Повторный вызов идемпотентен.
        """
        if amount <= 0:
            return None
        if operation_type not in self.settings.referral_percent_sources:
            return None

        relationship = await self._existing_relationship(referred_user_id)
        if relationship is None:
            return None

        # Уже выплачено? (проверка до блокировки — быстрый путь)
        existing = await self._find_reward(referred_user_id, RewardKind.PERCENT)
        if existing is not None:
            return PercentRewardResult(
                referrer_user_id=existing.referrer_user_id,
                amount=int(existing.amount),
                balance_after=0,
                replayed=True,
            )

        referrer_id = relationship.referrer_user_id

        # Строка пригласившего блокируется: параллельные проценты сериализуются.
        referrer = (
            await self.session.execute(
                select(User).where(User.id == referrer_id).with_for_update()
            )
        ).scalar_one()
        if not referrer.is_active:
            return None

        percent = self.settings.REFERRAL_BONUS_PERCENT
        reward_amount = int(amount * percent)
        if reward_amount <= 0:
            return None

        economy = EconomyService(self.session)
        try:
            result = await economy.credit(
                user_id=referrer_id,
                amount=reward_amount,
                operation_type=OperationType.REFERRAL_BONUS,
                source="referral:percent",
                idempotency_key=f"ref:percent:{referred_user_id}",
                reference_id=str(source_transaction_id),
                metadata={
                    "referred_user_id": referred_user_id,
                    "source_operation": operation_type,
                    "source_amount": amount,
                    **(metadata or {}),
                },
            )
        except IntegrityError as err:
            # Уникальный индекс (referred, PERCENT) уже занят — конкурент
            # успел начислить. Транзакция откатится, вызывающий код
            # интерпретирует это как повтор.
            raise Conflict("Процентный бонус уже выплачен") from err

        reward = ReferralReward(
            referrer_user_id=referrer_id,
            referred_user_id=referred_user_id,
            reward_kind=RewardKind.PERCENT,
            amount=reward_amount,
            source_operation=operation_type,
            source_transaction_id=source_transaction_id,
            transaction_id=result.transaction_id,
        )
        self.session.add(reward)
        try:
            await self.session.flush()
        except IntegrityError as err:
            raise Conflict("Процентный бонус уже выплачен") from err

        logger.info(
            "Реферальный процент referrer=%s referred=%s amount=%s из %s",
            referrer_id,
            referred_user_id,
            reward_amount,
            operation_type,
        )
        return PercentRewardResult(
            referrer_user_id=referrer_id,
            amount=reward_amount,
            balance_after=result.balance,
            replayed=False,
        )

    async def get_referral_stats(self, user_id: int) -> dict[str, int]:
        """Сводка по приглашениям игрока."""
        referred_count = await self.session.scalar(
            select(func.count())
            .select_from(ReferralRelationship)
            .where(ReferralRelationship.referrer_user_id == user_id)
        )
        earned = await self.session.scalar(
            select(func.coalesce(func.sum(ReferralReward.amount), 0)).where(
                ReferralReward.referrer_user_id == user_id
            )
        )
        return {
            "referred_count": int(referred_count or 0),
            "earned_total": int(earned or 0),
        }

    async def get_referrer_of(self, user_id: int) -> int | None:
        relationship = await self._existing_relationship(user_id)
        return relationship.referrer_user_id if relationship else None


__all__ = [
    "ReferralService",
    "LinkResult",
    "PercentRewardResult",
]
