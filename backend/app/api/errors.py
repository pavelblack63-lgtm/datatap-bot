"""Маппинг исключений приложения на HTTP-ответы.

Единый формат ошибки:

    {"error": {"code": "...", "message": "...", "details": {...}}}

Клиент никогда не получает внутренних деталей (трассировки, SQL, пути):
`AppError` несёт только сообщение, безопасное для игрока.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.exceptions import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)


def _retry_after(exc: AppError) -> str | None:
    retry = exc.details.get("retry_after") if isinstance(exc.details, dict) else None
    if isinstance(retry, (int, float)) and retry >= 0:
        return str(max(1, int(retry + 0.999)))
    return None


def error_payload(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        headers: dict[str, str] = {}
        retry = _retry_after(exc)
        if retry is not None:
            headers["Retry-After"] = retry
        # Ожидаемые игровые ошибки логируем без трассировки.
        if exc.status_code >= 500:
            logger.error(
                "Ошибка запроса path=%s code=%s: %s",
                request.url.path, exc.code, exc.message,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_dict(),
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(part) for part in err.get("loc", ())),
                "message": err.get("msg", ""),
                "type": err.get("type", ""),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_payload(
                "validation_error",
                "Ошибка валидации данных",
                {"errors": errors},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        detail = exc.detail
        message = detail if isinstance(detail, str) else "Ошибка запроса"
        code = {
            400: "bad_request",
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
            429: "rate_limited",
        }.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code, message),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # Трассировка уже залогирована ServerErrorMiddleware; клиенту — только
        # общий конверт без деталей.
        logger.exception(
            "Необработанная ошибка path=%s", request.url.path, exc_info=exc
        )
        return JSONResponse(
            status_code=500,
            content=error_payload("internal_error", "Внутренняя ошибка сервера"),
        )


__all__ = ["register_exception_handlers", "error_payload"]
