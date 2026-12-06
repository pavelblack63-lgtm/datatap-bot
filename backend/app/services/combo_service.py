"""Комбо-коды.

Правила:

* код действует в окне `valid_from..valid_until`, активен и не исчерпан;
* награда: `bonus_amount`, если задана, иначе
  `floor(COMBO_BASE_REWARD × bonus_multiplier)`;
* один игрок активирует код не больше `max_claims_per_user` раз —
  уникальный индекс `UNIQUE(user_id, combo_id)` гарантирует это на уровне БД;
* общий лимит `max_total_claims` проверяется агрегатным UPDATE, поэтому
  конкурентные активации не превышают лимит;
* начисление — через `EconomyService`, запись в ledger обязательна.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import Conflict, NotFound, ValidationFailed
from app.core.logging import get_logger
from app.database.models import ComboCode, OperationType, User, UserComboClaim
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService

logger = get_logger(__name__)


def compute_combo_reward(
    *, bonus_amount: int, bonus_multiplier: Decimal, base_reward: int
) -> int:
    """Чистая функция: сумма награды комбо-кода.

    Фиксированный `bonus_amount` имеет приоритет над множителем.
    """
    if bonus_amount > 0:
        return int(bonus_amount)
    if base_reward <= 0 or bonus_multiplier <= 0:
        return 0
    raw = Decimal(base_reward) * bonus_multiplier
    return int(raw.to_integral_value(rounding=ROUND_FLOOR))


@dataclass(frozen=True)
class ComboClaimResult:
    code: str
    reward: int
    balance: int
    replayed: bool = False


class ComboService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    async def claim(
        self,
        *,
        user_id: int,
        code: str,
        now: datetime | None = None,
        source: str = "mini_app",
    ) -> ComboClaimResult:
        if not code or len(code) > 64:
            raise ValidationFailed("Некорректный комбо-код")

        moment = now or utcnow()

        user = (
            await self.session.execute(
                select(User).where(User.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")

        combo = (
            await self.session.execute(
                select(ComboCode)
                .where(ComboCode.code == code)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if combo is None:
            raise NotFound("Комбо-код не найден")
        if not combo.is_valid_at(moment):
            raise Conflict("Комбо-код недействителен")

        # Повторная активация тем же игроком.
        existing = (
            await self.session.execute(
                select(UserComboClaim).where(
                    UserComboClaim.user_id == user_id,
                    UserComboClaim.combo_id == combo.id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return ComboClaimResult(
                code=combo.code,
                reward=int(existing.reward_amount),
                balance=int(user.balance),
                replayed=True,
            )

        if (
            combo.max_total_claims is not None
            and int(combo.total_claims) >= int(combo.max_total_claims)
        ):
            raise Conflict("Лимит активаций комбо-кода исчерпан")

        reward = compute_combo_reward(
            bonus_amount=int(combo.bonus_amount),
            bonus_multiplier=Decimal(combo.bonus_multiplier),
            base_reward=self.settings.COMBO_BASE_REWARD,
        )
        if reward <= 0:
            raise ValidationFailed("Награда комбо-кода равна нулю")

        economy = EconomyService(self.session)
        result = await economy.credit(
            user_id=user_id,
            amount=reward,
            operation_type=OperationType.COMBO_REWARD,
            source=source,
            idempotency_key=f"combo:{user_id}:{combo.id}",
            reference_id=combo.code,
            metadata={"combo_code": combo.code, "multiplier": str(combo.bonus_multiplier)},
        )

        claim = UserComboClaim(
            user_id=user_id,
            combo_id=combo.id,
            reward_amount=reward,
            transaction_id=result.transaction_id,
        )
        self.session.add(claim)
        try:
            await self.session.flush()
        except IntegrityError as err:
            raise Conflict("Комбо-код уже активирован") from err

        # Агрегатный инкремент: конкуренты сериализуются на строке кода
        # (FOR UPDATE выше), поэтому лимит не будет превышен.
        await self.session.execute(
            update(ComboCode)
            .where(ComboCode.id == combo.id)
            .values(total_claims=ComboCode.total_claims + 1)
        )

        logger.info(
            "Комбо-код активирован user=%s code=%s reward=%s",
            user.tg_id,
            combo.code,
            reward,
        )
        return ComboClaimResult(
            code=combo.code, reward=reward, balance=result.balance, replayed=False
        )

    async def get_active(
        self, *, now: datetime | None = None
    ) -> list[dict[str, object]]:
        """Список действующих кодов (для админки и отладки)."""
        moment = now or utcnow()
        rows = (
            await self.session.execute(
                select(ComboCode).where(
                    ComboCode.is_active.is_(True),
                    ComboCode.valid_from <= moment,
                    ComboCode.valid_until >= moment,
                )
            )
        ).scalars().all()
        return [
            {
                "code": c.code,
                "description": c.description,
                "reward": compute_combo_reward(
                    bonus_amount=int(c.bonus_amount),
                    bonus_multiplier=Decimal(c.bonus_multiplier),
                    base_reward=self.settings.COMBO_BASE_REWARD,
                ),
                "valid_until": c.valid_until.isoformat(),
                "total_claims": int(c.total_claims),
                "max_total_claims": c.max_total_claims,
            }
            for c in rows
        ]


__all__ = ["ComboService", "ComboClaimResult", "compute_combo_reward"]
