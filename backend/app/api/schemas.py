"""Pydantic-схемы REST API (`/api/v1`).

Именования в JSON — camelCase (alias), имена полей в коде — snake_case.
Денежные значения всегда целые, в минимальных единицах DATS (`DATS_SCALE`).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

# ----------------------------------------------------------------- запросы


class TelegramAuthRequest(BaseModel):
    """Вход: подписанный `initData` Telegram Mini App."""

    model_config = ConfigDict(populate_by_name=True)

    init_data: str = Field(
        alias="initData", min_length=1, max_length=16_384,
        description="Строка initData из Telegram WebApp",
    )


class RefreshRequest(BaseModel):
    """Обновление пары токенов."""

    model_config = ConfigDict(populate_by_name=True)

    refresh_token: str = Field(
        alias="refreshToken", min_length=1, max_length=4096
    )


class TapRequest(BaseModel):
    """Намерение нажать: сервер сам считает награду и расход энергии."""

    model_config = ConfigDict(populate_by_name=True)

    batch_id: str = Field(alias="batchId", min_length=1, max_length=64)
    taps: int = Field(ge=0, le=10_000)
    sequence: int | None = Field(default=None, ge=0)
    client_timestamp: datetime | None = Field(
        default=None, alias="clientTimestamp"
    )


class ComboClaimRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    code: str = Field(min_length=1, max_length=64)


class ReferralLinkRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    code: str = Field(min_length=1, max_length=32)


# ---------------------------------------------------------------- ответы


class UserProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tg_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    language_code: str | None = None
    referral_code: str

    balance: int
    total_earned: int
    total_spent: int

    energy: int
    max_energy: int
    tap_power: int
    passive_income_rate: int

    suspicion_level: str
    is_restricted: bool
    restricted_reason: str | None = None

    tap_count: int
    login_days: int
    created_at: datetime


class TokenPairOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int = Field(description="Жизнь access-токена, секунд")
    refresh_expires_at: datetime


class AuthOut(BaseModel):
    tokens: TokenPairOut
    user: UserProfileOut
    created: bool = Field(description="True — аккаунт создан этим входом")


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_agent: str | None = None
    ip_address: str | None = None
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime


class MeOut(BaseModel):
    user: UserProfileOut
    sessions: list[SessionOut]


class GameConfigOut(BaseModel):
    """Настройки, необходимые клиенту для корректного поведения."""

    dats_scale: int
    tap_batch_max: int
    tap_max_per_second: int
    tap_burst: int
    tap_cooldown_ms: int
    energy_restore_sec: int
    passive_income_enabled: bool
    daily_reward_base: int
    daily_reward_max_streak: int


class DailyStatusOut(BaseModel):
    claimed_today: bool
    streak_day: int
    next_streak_day: int
    next_amount: int
    last_reward_date: str | None = None


class PassiveInfoOut(BaseModel):
    enabled: bool
    rate_per_minute: int
    # Доход, накопленный с последнего начисления (целые единицы).
    pending_income: int
    pending_seconds: float


class GameStateOut(BaseModel):
    user: UserProfileOut
    config: GameConfigOut
    daily: DailyStatusOut
    passive: PassiveInfoOut
    # Ограничения, из-за которых игровые действия могут быть отклонены.
    play_blocked: bool
    block_reason: str | None = None


class TapOut(BaseModel):
    batch_id: str
    accepted_taps: int
    requested_taps: int
    reward: int
    balance: int
    energy: int
    max_energy: int
    tap_power: int
    status: str
    replayed: bool = False
    clamped: bool = False
    reject_reason: str | None = None
    success: bool = False


class UpgradeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    name: str
    description: str
    icon: str
    level: int
    next_level: int | None = None
    next_cost: int | None = None
    max_level: int
    effect_type: str
    effect_value: int
    can_afford: bool
    is_maxed: bool


class UpgradePurchaseOut(BaseModel):
    code: str
    name: str
    level: int
    cost: int
    balance: int
    tap_power: int
    max_energy: int
    passive_income_rate: int
    replayed: bool = False


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    title: str
    description: str
    icon: str
    task_type: str
    condition_type: str
    progress: int
    target: int
    percent: int
    completed: bool
    reward_amount: int
    claims_count: int
    max_claims: int
    claimable: bool
    resets_daily: bool


class TaskClaimOut(BaseModel):
    task_code: str
    reward: int
    balance: int
    claims_count: int
    replayed: bool = False


class DailyClaimOut(BaseModel):
    amount: int
    streak_day: int
    balance: int
    reward_date: str
    replayed: bool = False


class ComboClaimOut(BaseModel):
    code: str
    reward: int
    balance: int
    replayed: bool = False


class ReferralOut(BaseModel):
    referral_code: str
    referred_count: int
    earned_total: int
    bonus_fixed: int
    bonus_percent: float


class ReferralLinkOut(BaseModel):
    linked: bool = True
    referrer_reward: int = Field(description="Фиксированный бонус пригласившего")
    replayed: bool = False


class HealthOut(BaseModel):
    status: str
    app: str
    version: str
    database: str
    alembic_revision: str | None = None


class ErrorOut(BaseModel):
    code: str
    message: str
    details: dict[str, object] | None = None


# --------------------------------------------------------- админ-панель


class AdminMeOut(BaseModel):
    """Кто вошёл в админ-панель."""

    tg_id: int
    username: str | None = None
    first_name: str | None = None
    via: str = Field(description="telegram — по initData, token — по ADMIN_TOKEN")


class AdminDashboardOut(BaseModel):
    players_total: int
    players_active_day: int
    players_active_week: int
    players_new_day: int
    players_new_week: int

    balance_total: int
    earned_total: int
    spent_total: int
    turnover_day_credits: int
    turnover_day_debits: int
    turnover_day_ops: int

    events_day: int
    events_day_high: int
    restricted_now: int
    suspicion_by_level: dict[str, int]


class AdminPlayerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tg_id: int
    username: str | None = None
    first_name: str | None = None
    balance: int
    total_earned: int
    total_spent: int
    suspicion_score: int
    suspicion_level: str
    is_restricted: bool
    restricted_reason: str | None = None
    tap_count: int
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
    last_tap_at: datetime | None = None


class AdminPlayerListOut(BaseModel):
    items: list[AdminPlayerOut]
    total: int
    limit: int
    offset: int


class AdminTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    operation_type: str
    amount: int
    balance_before: int
    balance_after: int
    source: str
    reference_id: str | None = None
    created_at: datetime


class AdminRestrictionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    restriction_type: str
    reason: str
    expires_at: datetime | None = None
    created_by: int | None = None
    created_at: datetime
    lifted_at: datetime | None = None
    lifted_by: int | None = None


class AdminEventOut(BaseModel):
    id: int
    user_id: int | None = None
    tg_id: int | None = None
    event_type: str
    severity: str
    score: int
    total_score: int
    suspicion_level: str
    metadata: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class AdminPlayerDetailOut(BaseModel):
    player: AdminPlayerOut
    restriction: AdminRestrictionOut | None = None
    transactions: list[AdminTransactionOut]
    events: list[AdminEventOut]


class AdminAdjustRequest(BaseModel):
    """Корректировка баланса: `amount > 0` — начисление, `< 0` — списание."""

    model_config = ConfigDict(populate_by_name=True)

    amount: int = Field(description="Целые единицы DATS со знаком")
    reason: str = Field(min_length=5, max_length=255, description="Обязательная причина")
    idempotency_key: str | None = Field(
        default=None,
        alias="idempotencyKey",
        max_length=128,
        description=(
            "Ключ идемпотентности: повтор того же запроса (таймаут, ретрай) "
            "вернёт исходную операцию вместо второго списания"
        ),
    )


class AdminAdjustOut(BaseModel):
    transaction_id: int
    amount: int
    balance: int
    audit_id: int
    replayed: bool = False


class AdminRestrictRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    restriction_type: str = Field(
        alias="restrictionType",
        description="TAP_LIMIT | READ_ONLY | FULL_BAN",
    )
    reason: str = Field(min_length=5, max_length=255)
    expires_at: datetime | None = Field(default=None, alias="expiresAt")


class AdminRestrictOut(BaseModel):
    restriction: AdminRestrictionOut
    audit_id: int


class AdminResetScoreRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    reason: str = Field(min_length=5, max_length=255)


class AdminResetScoreOut(BaseModel):
    suspicion_score: int
    suspicion_level: str
    audit_id: int


class AdminAuditOut(BaseModel):
    # Собирается явно (см. `_audit_out`): в ORM атрибут журнала —
    # `metadata_json`, а `metadata` у модели SQLAlchemy — это MetaData.
    id: int
    admin_tg_id: int
    action: str
    target_type: str | None = None
    target_id: str | None = None
    reason: str | None = None
    transaction_id: int | None = None
    metadata: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class AdminEventPageOut(BaseModel):
    items: list[AdminEventOut]
    total: int
    limit: int
    offset: int


class AdminAuditPageOut(BaseModel):
    items: list[AdminAuditOut]
    total: int
    limit: int
    offset: int


__all__ = [name for name in dir() if name.endswith(("Out", "Request"))]
