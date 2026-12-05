"""Реестр всех моделей.

Импорт здесь обязателен: именно он регистрирует таблицы в `Base.metadata`,
что делает возможными и Alembic-ревизии, и `create_all` в тестах.
"""

from app.database.models.base import Base, utcnow
from app.database.models.user import User, UserSession
from app.database.models.economy import EconomyTransaction, OperationType
from app.database.models.upgrade import (
    DEFAULT_UPGRADES,
    EffectType,
    UpgradeCatalog,
    UserUpgrade,
)
from app.database.models.referral import ReferralRelationship, ReferralReward, RewardKind
from app.database.models.task import ConditionType, DailyReward, Task, TaskType, UserTask
from app.database.models.combo import ComboCode, UserComboClaim
from app.database.models.game import TapBatch, TapBatchStatus
from app.database.models.security import (
    AntiCheatEvent,
    AntiCheatEventType,
    Severity,
    SuspicionLevel,
    UserRestriction,
)
from app.database.models.admin import AdminAuditLog, SystemSetting

__all__ = [
    "Base",
    "utcnow",
    "User",
    "UserSession",
    "EconomyTransaction",
    "OperationType",
    "UpgradeCatalog",
    "UserUpgrade",
    "EffectType",
    "DEFAULT_UPGRADES",
    "ReferralRelationship",
    "ReferralReward",
    "RewardKind",
    "Task",
    "UserTask",
    "DailyReward",
    "TaskType",
    "ConditionType",
    "ComboCode",
    "UserComboClaim",
    "TapBatch",
    "TapBatchStatus",
    "AntiCheatEvent",
    "AntiCheatEventType",
    "UserRestriction",
    "Severity",
    "SuspicionLevel",
    "AdminAuditLog",
    "SystemSetting",
]
