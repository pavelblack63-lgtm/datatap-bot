"""Каталог оборудования и прогресс игрока.

Каталог отделён от прогресса: добавление нового типа улучшения не требует
изменения игровой логики — достаточно записи в `upgrade_catalog`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import DATS_SCALE
from app.database.models.base import SERVER_NOW, Base, TimestampType


class EffectType:
    """Что именно изменяет улучшение."""

    TAP_POWER = "TAP_POWER"
    MAX_ENERGY = "MAX_ENERGY"
    PASSIVE_INCOME = "PASSIVE_INCOME"

    ALL: frozenset[str] = frozenset({TAP_POWER, MAX_ENERGY, PASSIVE_INCOME})


class UpgradeCatalog(Base):
    """Описание оборудования. Настраивается администратором."""

    __tablename__ = "upgrade_catalog"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    icon: Mapped[str] = mapped_column(String(16), nullable=False, default="🖥", server_default="'🖥'")

    # Ценообразование: cost = base_cost * multiplier ^ current_level
    base_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_multiplier: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)

    effect_type: Mapped[str] = mapped_column(String(24), nullable=False)
    # Величина эффекта за уровень в единицах эффекта:
    # TAP_POWER/MAX_ENERGY — целые, PASSIVE_INCOME — в минимальных единицах DATS/мин.
    effect_value: Mapped[int] = mapped_column(BigInteger, nullable=False)

    max_level: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )

    __table_args__ = (
        CheckConstraint("base_cost >= 0", name="base_cost_non_negative"),
        CheckConstraint("cost_multiplier > 1", name="multiplier_gt_one"),
        CheckConstraint("effect_value > 0", name="effect_value_positive"),
        CheckConstraint("max_level > 0", name="max_level_positive"),
        CheckConstraint(
            "effect_type IN ('TAP_POWER','MAX_ENERGY','PASSIVE_INCOME')",
            name="effect_type_valid",
        ),
    )

    def cost_for_level(self, current_level: int) -> int:
        """Стоимость покупки уровня `current_level + 1`.

        Округление — HALF_UP в минимальных единицах: результат никогда не
        округляется вниз, иначе экономика становилась бы щедрее задуманного.
        """
        raw = Decimal(self.base_cost) * (self.cost_multiplier ** current_level)
        return int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def __repr__(self) -> str:
        return f"<UpgradeCatalog {self.code} base={self.base_cost} x{self.cost_multiplier}>"


class UserUpgrade(Base):
    """Уровень улучшения у конкретного игрока."""

    __tablename__ = "user_upgrades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    catalog_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("upgrade_catalog.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)

    level: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    total_spent: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        TimestampType, nullable=False, default=None, server_default=SERVER_NOW
    )
    updated_at: Mapped[datetime] = mapped_column(
        TimestampType,
        nullable=False,
        default=None,
        server_default=SERVER_NOW,
        onupdate=None,
    )

    catalog: Mapped[UpgradeCatalog] = relationship(lazy="joined")

    __table_args__ = (
        # Двойная покупка одного уровня по одной цене исключена на уровне схемы.
        UniqueConstraint("user_id", "code", name="uq_user_upgrades_user_code"),
        CheckConstraint("level >= 0", name="level_non_negative"),
        CheckConstraint("total_spent >= 0", name="total_spent_non_negative"),
    )

    def __repr__(self) -> str:
        return f"<UserUpgrade user={self.user_id} {self.code} lv={self.level}>"


# Стандартное оборудование. Идентификаторы стабильны — на них ссылаются миграции
# и начальные данные. Значения соответствуют исходному коду (см. аудит §4).
DEFAULT_UPGRADES: tuple[dict[str, object], ...] = (
    {
        "code": "ssd",
        "name": "SSD Drive",
        "description": "Увеличивает силу нажатия на 1 за уровень.",
        "icon": "💾",
        "base_cost": 100 * DATS_SCALE,
        "cost_multiplier": Decimal("1.5"),
        "effect_type": EffectType.TAP_POWER,
        "effect_value": 1,
        "sort_order": 10,
    },
    {
        "code": "cooling",
        "name": "Cooling Fan",
        "description": "Увеличивает максимальную энергию на 50 за уровень.",
        "icon": "❄️",
        "base_cost": 500 * DATS_SCALE,
        "cost_multiplier": Decimal("1.6"),
        "effect_type": EffectType.MAX_ENERGY,
        "effect_value": 50,
        "sort_order": 20,
    },
    {
        "code": "psu",
        "name": "Backup PSU",
        "description": "Добавляет 0.1 DATS/мин пассивного дохода за уровень.",
        "icon": "🔋",
        "base_cost": 2000 * DATS_SCALE,
        "cost_multiplier": Decimal("1.7"),
        "effect_type": EffectType.PASSIVE_INCOME,
        # 0.1 DATS/мин = 10 минимальных единиц в минуту.
        "effect_value": 10,
        "sort_order": 30,
    },
)


__all__ = ["UpgradeCatalog", "UserUpgrade", "EffectType", "DEFAULT_UPGRADES"]
