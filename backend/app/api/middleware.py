"""ASGI-middleware: лимит размера тела запроса и скользящее окно rate limit.

Оба middleware написаны на «сыром» ASGI (а не на `BaseHTTPMiddleware`),
потому что:

* чтение тела в `BaseHTTPMiddleware` ломает его доставку в приложение;
* ответы 413/429 отправляются до запуска маршрутизатора, поэтому
  обработчики исключений и CORS работают с ними штатно.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from app.core.logging import get_logger
from app.core.ratelimit import RateLimiter

logger = get_logger(__name__)

_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


def client_ip(scope: dict[str, Any]) -> str:
    """IP клиента: `X-Forwarded-For` (за nginx), иначе сокет.

    Значение обрезается до 64 символов — столько вмещает колонка БД.
    """
    headers = Headers(scope=scope)
    forwarded = headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64] or "unknown"
    client = scope.get("client")
    if client and client[0]:
        return str(client[0])[:64]
    return "unknown"


def _json_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message}}
    )


class AccessLogMiddleware:
    """Пишет строку доступа: метод, путь, статус, длительность.

    `uvicorn.access` отключён в `setup_logging`, чтобы журнал вёл именно
    приложение (единый формат и редактирование секретов).
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        status_code = 0
        started = time.perf_counter()

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 0))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "%s %s -> %s (%.1f ms)",
                scope.get("method", "-"),
                scope.get("path", "-"),
                status_code or "n/a",
                duration_ms,
            )


class BodyLimitMiddleware:
    """Отклоняет запросы с телом больше `max_bytes` (413).

    Проверяется `Content-Length`; для запросов без него (chunked) тело
    считается по мере чтения — при превышении ответ 413 отправляется
    немедленно, а дальнейшие сообщения приложения подавляются.
    """

    def __init__(self, app: Any, *, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes должен быть > 0")
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                size = int(content_length)
            except ValueError:
                await _json_error(400, "bad_request", "Некорректный Content-Length")(
                    scope, receive, send
                )
                return
            if size > self.max_bytes:
                await _json_error(
                    413, "payload_too_large", "Тело запроса слишком большое"
                )(scope, receive, send)
                return

        total = 0
        responded = False

        async def capped_receive() -> dict[str, Any]:
            nonlocal total, responded
            message = await receive()
            if message.get("type") == "http.request":
                total += len(message.get("body", b"") or b"")
                if total > self.max_bytes:
                    responded = True
                    await _json_error(
                        413, "payload_too_large", "Тело запроса слишком большое"
                    )(scope, receive, send)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: dict[str, Any]) -> None:
            # Ответ уже отправлен нами при превышении лимита.
            if responded:
                return
            await send(message)

        try:
            await self.app(scope, capped_receive, guarded_send)
        except Exception:
            if not responded:
                raise
            # Клиент отключился после413 — ошибка ожидаема.


class RateLimitMiddleware:
    """Скользящее окно `limit` запросов за60 секунд на ключ (IP/игрок).

    Сбой хранилища (например, Redis недоступен) не блокирует игру:
    лимитер пропускает запрос и пишет предупреждение (fail-open).
    """

    def __init__(
        self,
        app: Any,
        *,
        limiter: RateLimiter,
        prefix: str,
        exempt_paths: Iterable[str] = (),
        window_sec: float = 60.0,
    ) -> None:
        self.app = app
        self.limiter = limiter
        self.prefix = prefix
        self.exempt_paths = tuple(exempt_paths)
        self.window_sec = window_sec

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if any(path.startswith(exempt) for exempt in self.exempt_paths):
            await self.app(scope, receive, send)
            return

        key = f"{self.prefix}:{client_ip(scope)}"
        try:
            result = await self.limiter.check(key)
        except Exception as exc:  # noqa: BLE001 - fail-open, важна доступность
            logger.warning("Rate limit недоступен (%s), запрос пропущен", exc)
            await self.app(scope, receive, send)
            return

        if not result.allowed:
            response = JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "rate_limited",
                        "message": "Слишком много запросов",
                        "details": {"retry_after": int(result.retry_after + 0.999)},
                    }
                },
                headers=result.as_headers(),
            )
            await response(scope, receive, send)
            return

        headers = result.as_headers()

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                raw = message.setdefault("headers", [])
                for name, value in headers.items():
                    raw.append((name.encode("latin-1"), value.encode("latin-1")))
            await send(message)

        await self.app(scope, receive, send_with_headers)


__all__ = ["BodyLimitMiddleware", "RateLimitMiddleware", "AccessLogMiddleware", "client_ip"]
