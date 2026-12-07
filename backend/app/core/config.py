"""Центральная конфигурация DataTap 2.0.

Правила:
* Секреты не имеют небезопасных значений по умолчанию.
* Денежные параметры задаются в минимальных единицах валюты (см. DATS_SCALE).
* Все значения читаются из окружения / .env.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 1 DATS = 100 минимальных единиц (2 знака после запятой).
# Все балансы и суммы в БД хранятся целыми в этих единицах.
DATS_SCALE: int = 100

# Корень репозитория: backend/app/core/config.py -> три уровня вверх.
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _resolve_env_file() -> Path:
    """Ищет .env в корне репозитория, затем в текущей рабочей директории.

    Позволяет запускать alembic/скрипты из backend/ и из корня проекта.
    """
    candidates = (PROJECT_ROOT / ".env", Path.cwd() / ".env")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_resolve_env_file(),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
        validate_default=True,
    )

    # ------------------------------------------------------------------ app
    APP_NAME: str = "DataTap"
    APP_VERSION: str = "2.0.0"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = False

    # ----------------------------------------------------------------- http
    API_V1_PREFIX: str = "/api/v1"
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    BACKEND_CORS_ORIGINS: str = ""
    ALLOWED_HOSTS: str = "*"
    # Размер тела запроса, байт. Защита от раздувания JSON.
    MAX_REQUEST_BODY_BYTES: int = 64 * 1024

    # --------------------------------------------------------------- telegram
    # Требуется при включённом боте; значения по умолчанию отсутствуют намеренно.
    BOT_TOKEN: str = ""
    ENABLE_BOT: bool = True
    BOT_WEBHOOK_URL: str = ""
    BOT_WEBHOOK_PATH: str = "/webhook/telegram"
    BOT_WEBHOOK_HOST: str = "0.0.0.0"
    BOT_WEBHOOK_PORT: int = 8081
    # Секрет заголовка X-Telegram-Bot-Api-Secret-Token для webhook.
    # Пусто — генерируется случайный при старте и передаётся в set_webhook.
    BOT_WEBHOOK_SECRET: str = ""
    ADMIN_IDS: str = ""
    # Статический токен админ-панели (заголовок X-Admin-Token): доступ
    # из обычного браузера, где нет initData Telegram. Пусто — выключен.
    ADMIN_TOKEN: str = ""
    # URL Telegram Mini App — кнопка «Играть» в боте. Пусто — кнопка скрыта.
    MINI_APP_URL: str = ""

    # -------------------------------------------------------------- security
    SECRET_KEY: str = ""
    # Возраст initData Telegram, старше которого авторизация отклоняется.
    TELEGRAM_AUTH_MAX_AGE_SECONDS: int = 86_400
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30
    # Соль для хешей refresh-токенов (не равна SECRET_KEY).
    REFRESH_TOKEN_SALT: str = ""

    # ------------------------------------------------------------- database
    POSTGRES_USER: str = "datatap"
    POSTGRES_PASSWORD: str = ""
    POSTGRES_DB: str = "datatap"
    POSTGRES_HOST: str = "postgres"
    POSTGRES_PORT: int = 5432
    DATABASE_URL: str = ""
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_ECHO: bool = False

    # ----------------------------------------------------------------- redis
    REDIS_URL: str = "redis://redis:6379/0"
    REDIS_ENABLED: bool = True

    # --------------------------------------------------------------- economy
    START_BALANCE: int = 500 * DATS_SCALE
    START_ENERGY: int = 1000
    MAX_ENERGY: int = 1000
    ENERGY_RESTORE_SEC: int = 3
    TAP_POWER_BASE: int = 1
    # Максимальное количество нажатий в одном пакете.
    TAP_BATCH_MAX: int = 500
    # Максимально допустимое нажатий в секунду с серверной стороны.
    TAP_MAX_PER_SECOND: int = 12
    # Разовый запас нажатий: позволяет делать пачку после паузы,
    # не позволяя держать высокую частоту длительно.
    TAP_BURST: int = 60
    # Серверный кулдаун между подтверждёнными нажатиями, мс.
    TAP_COOLDOWN_MS: int = 80

    PASSIVE_INCOME_ENABLED: bool = True
    # Максимальный офлайн-период, за который начисляется пассивный доход.
    PASSIVE_MAX_OFFLINE_SEC: int = 60 * 60 * 24 * 7  # 7 дней

    REFERRAL_BONUS_FIXED: int = 50 * DATS_SCALE
    REFERRAL_BONUS_PERCENT: float = 0.05
    # Операции, с которых начисляется процентный реферальный бонус.
    REFERRAL_PERCENT_SOURCES: str = "TAP_REWARD,PASSIVE_INCOME,TASK_REWARD,DAILY_REWARD"

    # ------------------------------------------------------- ежедневная награда
    # Награда за 1-й день серии: base × min(streak_day, DAILY_REWARD_MAX_STREAK).
    DAILY_REWARD_BASE: int = 10 * DATS_SCALE
    # Потолок множителя серии: после него награда перестаёт расти.
    DAILY_REWARD_MAX_STREAK: int = 7
    # Если между получениями пропущен хотя бы один день — серия начинается заново.
    DAILY_REWARD_STREAK_RESET_HOURS: int = 48

    # --------------------------------------------------------------- комбо-код
    # Базовая награда, к которой применяется bonus_multiplier, если у кода
    # не задана фиксированная bonus_amount.
    COMBO_BASE_REWARD: int = 25 * DATS_SCALE

    # ------------------------------------------------------------ anti-cheat
    RATE_LIMIT_TAPS_PER_MINUTE: int = 600
    RATE_LIMIT_API_PER_MINUTE: int = 300
    RATE_LIMIT_AUTH_PER_MINUTE: int = 20
    ANTICHEAT_WATCH_SCORE: int = 20
    ANTICHEAT_SUSPICIOUS_SCORE: int = 50
    ANTICHEAT_RESTRICTED_SCORE: int = 80
    ANTICHEAT_BANNED_SCORE: int = 120
    ANTICHEAT_DECAY_PER_HOUR: int = 5

    # ---------------------------------------------------------------- worker
    PASSIVE_INCOME_INTERVAL_SEC: int = 30
    ANTICHEAT_DECAY_INTERVAL_SEC: int = 3600
    CLEANUP_INTERVAL_SEC: int = 3600
    WORKER_ENABLED: bool = True

    # ---------------------------------------------------------------- backup
    BACKUP_DIR: str = "/backups"
    BACKUP_KEEP_DAYS: int = 14

    # -------------------------------------------------------------- validators
    @field_validator("LOG_LEVEL")
    @classmethod
    def _upper_log_level(cls, v: str) -> str:
        v = v.upper()
        if v not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError(f"Недопустимый LOG_LEVEL: {v}")
        return v

    @field_validator("SECRET_KEY", "REFRESH_TOKEN_SALT")
    @classmethod
    def _min_length(cls, v: str) -> str:
        # Пустая строка допустима только до проверки в model_validator:
        # так тесты могут подставить значение позже.
        if v and len(v) < 32:
            raise ValueError("Секрет должен содержать не менее 32 символов")
        return v

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        if not self.SECRET_KEY:
            raise ValueError("SECRET_KEY обязателен — сгенерируйте его: scripts/generate_secrets.py")
        if self.ENABLE_BOT and not self.BOT_TOKEN:
            raise ValueError("BOT_TOKEN обязателен при ENABLE_BOT=true")
        if self.ENERGY_RESTORE_SEC <= 0:
            raise ValueError("ENERGY_RESTORE_SEC должен быть > 0")
        if self.TAP_BATCH_MAX <= 0:
            raise ValueError("TAP_BATCH_MAX должен быть > 0")
        if self.REFRESH_TOKEN_SALT and self.REFRESH_TOKEN_SALT == self.SECRET_KEY:
            raise ValueError("REFRESH_TOKEN_SALT должен отличаться от SECRET_KEY")
        if self.is_production and self.ADMIN_TOKEN and len(self.ADMIN_TOKEN) < 32:
            raise ValueError(
                "ADMIN_TOKEN должен содержать не менее 32 символов в production"
            )
        return self

    # -------------------------------------------------------------- properties
    @property
    def admin_ids(self) -> frozenset[int]:
        out: set[int] = set()
        for raw in self.ADMIN_IDS.split(","):
            raw = raw.strip()
            if raw.lstrip("-").isdigit():
                out.add(int(raw))
        return frozenset(out)

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.BACKEND_CORS_ORIGINS.split(",") if o.strip()]

    @property
    def referral_percent_sources(self) -> frozenset[str]:
        return frozenset(s.strip().upper() for s in self.REFERRAL_PERCENT_SOURCES.split(",") if s.strip())

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def resolved_database_url(self) -> str:
        """Собирает URL из частей, если прямой DATABASE_URL не задан."""
        if self.DATABASE_URL:
            return self.DATABASE_URL
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Сбрасывает кэш настроек. Используется только в тестах."""
    get_settings.cache_clear()
