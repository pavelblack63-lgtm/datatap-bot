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


__all__ = [name for name in dir() if name.endswith(("Out", "Request"))]
