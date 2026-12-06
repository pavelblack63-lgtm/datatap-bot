"""Upgrade Engine — покупка оборудования.

Требования (ТЗ §10):

* покупка только на сервере;
* строка игрока блокируется на время финансовой операции;
* баланс проверяется внутри транзакции;
* списание и изменение параметров — атомарно, в одной транзакции с ledger;
* идемпотентность: двойное нажатие не покупает уровень дважды;
* уровень хранится, стоимость следующего уровня вычисляется по формуле
  `cost = base_cost × cost_multiplier ^ current_level`.

Каталог отделён от логики: новое оборудование добавляется записью
в `upgrade_catalog` без изменения этого модуля.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import (
    Conflict,
    InsufficientBalance,
    NotFound,
    ValidationFailed,
)
from app.core.logging import get_logger
from app.database.models import (
    EconomyTransaction,
    OperationType,
    UpgradeCatalog,
    User,
    UserUpgrade,
)
from app.database.models.base import utcnow
from app.services.economy_service import EconomyService
from app.services.energy_service import increase_max_energy
from app.services.passive_income_service import accrue_for_user

logger = get_logger(__name__)


@dataclass(frozen=True)
class UpgradePurchaseResult:
    code: str
    name: str
    level: int
    cost: int
    balance: int
    tap_power: int
    max_energy: int
    passive_income_rate: int
    replayed: bool = False

    @property
    def success(self) -> bool:
        return True


@dataclass(frozen=True)
class UpgradeView:
    """Отображение улучшения для магазина."""

    code: str
    name: str
    description: str
    icon: str
    level: int
    next_level: int | None
    next_cost: int | None
    max_level: int
    effect_type: str
    effect_value: int
    can_afford: bool
    is_maxed: bool


class UpgradeService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.settings = get_settings()

    async def _lock_user(self, user_id: int) -> User:
        result = await self.session.execute(
            select(User).where(User.id == user_id).with_for_update()
        )
        user = result.scalar_one_or_none()
        if user is None:
            raise NotFound("Игрок не найден")
        return user

    async def _get_catalog(self, code: str) -> UpgradeCatalog:
        result = await self.session.execute(
            select(UpgradeCatalog).where(UpgradeCatalog.code == code)
        )
        item = result.scalar_one_or_none()
        if item is None:
            raise NotFound("Улучшение не найдено")
        if not item.is_active:
            raise Conflict("Улучшение недоступно")
        return item

    async def _get_level(self, user_id: int, code: str) -> UserUpgrade | None:
        result = await self.session.execute(
            select(UserUpgrade).where(
                UserUpgrade.user_id == user_id, UserUpgrade.code == code
            )
        )
        return result.scalar_one_or_none()

    async def purchase(
        self,
        *,
        user_id: int,
        upgrade_code: str,
        idempotency_key: str | None = None,
        source: str = "mini_app",
    ) -> UpgradePurchaseResult:
        """Покупает следующий уровень улучшения."""
        if not upgrade_code or len(upgrade_code) > 32:
            raise ValidationFailed("Некорректный код улучшения")

        # Блокировка игрока: параллельные покупки сериализуются, двойное
        # списание и покупка одного уровня дважды исключены.
        user = await self._lock_user(user_id)
        catalog = await self._get_catalog(upgrade_code)
        record = await self._get_level(user_id, upgrade_code)
        current_level = int(record.level) if record else 0

        if current_level >= int(catalog.max_level):
            raise Conflict("Достигнут максимальный уровень")

        target_level = current_level + 1
        cost = catalog.cost_for_level(current_level)

        # Ключ детерминирован по целевому уровню: повтор того же действия
        # распознаётся даже при разных ключах от клиента.
        key = idempotency_key or f"upgrade:{user_id}:{upgrade_code}:{target_level}"

        existing = await self.session.execute(
            select(EconomyTransaction).where(EconomyTransaction.idempotency_key == key)
        )
        if existing.scalar_one_or_none() is not None:
            # Уровень уже куплен — возвращаем текущее состояние без списания.
            return UpgradePurchaseResult(
                code=catalog.code,
                name=catalog.name,
                level=current_level,
                cost=cost,
                balance=int(user.balance),
                tap_power=int(user.tap_power),
                max_energy=int(user.max_energy),
                passive_income_rate=int(user.passive_income_rate),
                replayed=True,
            )

        # Списание — внутри транзакции; при нехватке средств баланс не меняется.
        economy = EconomyService(self.session)
        try:
            debit = await economy.debit(
                user_id=user_id,
                amount=cost,
                operation_type=OperationType.UPGRADE_PURCHASE,
                source=source,
                idempotency_key=key,
                reference_id=catalog.code,
                metadata={
                    "upgrade_code": catalog.code,
                    "target_level": target_level,
                    "cost": cost,
                },
            )
        except InsufficientBalance as err:
            raise InsufficientBalance(
                f"Недостаточно средств: нужно {cost}, доступно {int(user.balance)}"
            ) from err

        # Применение эффекта — в той же транзакции, что и списание.
        await self._apply_effect(user, catalog)

        # Фиксация уровня. Уникальное ограничение (user_id, code) не даёт
        # создать вторую запись, а level изменяется только здесь.
        if record is None:
            record = UserUpgrade(
                user_id=user_id, catalog_id=catalog.id, code=catalog.code, level=1,
                total_spent=cost,
            )
            self.session.add(record)
        else:
            record.level = int(record.level) + 1
            record.total_spent = int(record.total_spent) + cost
            self.session.add(record)

        await self.session.flush()

        logger.info(
            "Покупка улучшения user=%s %s lv=%s cost=%s",
            user.tg_id,
            catalog.code,
            target_level,
            cost,
        )

        return UpgradePurchaseResult(
            code=catalog.code,
            name=catalog.name,
            level=target_level,
            cost=cost,
            balance=int(user.balance),
            tap_power=int(user.tap_power),
            max_energy=int(user.max_energy),
            passive_income_rate=int(user.passive_income_rate),
            replayed=debit.replayed,
        )

    async def _apply_effect(self, user: User, catalog: UpgradeCatalog) -> None:
        """Применяет эффект улучшения к параметрам игрока."""
        effect = catalog.effect_type
        value = int(catalog.effect_value)

        if effect == "TAP_POWER":
            user.tap_power = int(user.tap_power) + value
        elif effect == "MAX_ENERGY":
            # Досчитываем простой и расширяем максимум: старая метка времени
            # не должна выдать энергию задним числом сверх нового предела.
            await increase_max_energy(self.session, user, value)
        elif effect == "PASSIVE_INCOME":
            # Период со старой ставкой должен быть просчитан по старой ставке,
            # иначе после покупки доход за прошлое время был бы переоценён
            # в пользу игрока. Доначисляем и фиксируем метку до изменения.
            await accrue_for_user(
                self.session, user, source="upgrade:settle", force=True
            )
            user.last_passive_income_at = utcnow()
            user.passive_income_rate = int(user.passive_income_rate) + value
        else:
            raise ValidationFailed(f"Неизвестный эффект улучшения: {effect}")

        self.session.add(user)

    async def get_catalog_views(self, user_id: int) -> list[UpgradeView]:
        """Каталог с прогрессом игрока и стоимостью следующего уровня."""
        user = await self._lock_user(user_id)

        catalog_result = await self.session.execute(
            select(UpgradeCatalog)
            .where(UpgradeCatalog.is_active.is_(True))
            .order_by(UpgradeCatalog.sort_order, UpgradeCatalog.id)
        )
        items = catalog_result.scalars().all()

        levels = {
            rec.code: int(rec.level)
            for rec in (
                await self.session.execute(
                    select(UserUpgrade).where(UserUpgrade.user_id == user_id)
                )
            ).scalars().all()
        }

        views: list[UpgradeView] = []
        for item in items:
            level = levels.get(item.code, 0)
            maxed = level >= int(item.max_level)
            next_cost = None if maxed else item.cost_for_level(level)
            views.append(
                UpgradeView(
                    code=item.code,
                    name=item.name,
                    description=item.description,
                    icon=item.icon,
                    level=level,
                    next_level=None if maxed else level + 1,
                    next_cost=next_cost,
                    max_level=int(item.max_level),
                    effect_type=item.effect_type,
                    effect_value=int(item.effect_value),
                    can_afford=(next_cost is not None and int(user.balance) >= next_cost),
                    is_maxed=maxed,
                )
            )
        return views


__all__ = ["UpgradeService", "UpgradePurchaseResult", "UpgradeView"]
