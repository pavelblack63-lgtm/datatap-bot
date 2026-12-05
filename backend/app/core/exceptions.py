"""Иерархия исключений приложения.

Клиенту никогда не отдаются внутренние детали: каждый исходный тип
маппится на безопасный HTTP-ответ в `app.api.errors`.
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Базовое исключение приложения."""

    status_code: int = 500
    code: str = "internal_error"
    message: str = "Внутренняя ошибка сервера"

    def __init__(self, message: str | None = None, *, details: dict[str, Any] | None = None):
        self.message = message or self.message
        self.details = details or {}
        super().__init__(self.message)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        if self.details:
            payload["error"]["details"] = self.details
        return payload


# ----------------------------------------------------------------- клиентские
class BadRequest(AppError):
    status_code = 400
    code = "bad_request"
    message = "Некорректный запрос"


class ValidationFailed(BadRequest):
    code = "validation_error"
    message = "Ошибка валидации данных"


class Unauthorized(AppError):
    status_code = 401
    code = "unauthorized"
    message = "Требуется авторизация"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"
    message = "Доступ запрещён"


class NotFound(AppError):
    status_code = 404
    code = "not_found"
    message = "Ресурс не найден"


class Conflict(AppError):
    status_code = 409
    code = "conflict"
    message = "Конфликт состояния"


class RateLimited(AppError):
    status_code = 429
    code = "rate_limited"
    message = "Слишком много запросов"


# ------------------------------------------------------------------- игровые
class InsufficientBalance(AppError):
    status_code = 409
    code = "insufficient_balance"
    message = "Недостаточно средств"


class InsufficientEnergy(AppError):
    status_code = 409
    code = "insufficient_energy"
    message = "Недостаточно энергии"


class CooldownActive(AppError):
    status_code = 429
    code = "cooldown_active"
    message = "Подождите перед следующим действием"


class AlreadyClaimed(AppError):
    status_code = 409
    code = "already_claimed"
    message = "Награда уже получена"


class InvalidReferral(AppError):
    status_code = 400
    code = "invalid_referral"
    message = "Некорректная реферальная ссылка"


class SelfReferral(AppError):
    status_code = 400
    code = "self_referral"
    message: str = "Нельзя пригласить самого себя"


class TaskNotCompleted(AppError):
    status_code = 409
    code = "task_not_completed"
    message = "Условие задания ещё не выполнено"


# ------------------------------------------------------------------ античит
class AntiCheatBlocked(AppError):
    status_code = 403
    code = "anti_cheat_blocked"
    message = "Операция заблокирована системой безопасности"


class SuspiciousActivity(AppError):
    status_code = 429
    code = "suspicious_activity"
    message = "Обнаружена подозрительная активность"
