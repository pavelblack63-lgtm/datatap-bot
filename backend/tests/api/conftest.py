"""Фикстуры API-тестов: сборка подписи initData, вход, HTTP-клиент.

`initData` собирается ровно так, как это делает Telegram Web Apps
(см. `app.core.security.validate_telegram_init_data`): data-check-string
из отсортированных пар, HMAC-SHA256 с ключом `WebAppData` от токена бота.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from app.core.config import get_settings

TEST_BOT_TOKEN = get_settings().BOT_TOKEN


def build_init_data(
    *,
    tg_id: int = 100_000_001,
    username: str = "player",
    first_name: str = "Игрок",
    language_code: str = "ru",
    auth_date: int | None = None,
    start_param: str | None = None,
    bot_token: str | None = None,
    tamper: bool = False,
) -> str:
    """Собирает валидный (или намеренно испорченный) `initData`."""
    token = bot_token or TEST_BOT_TOKEN
    user = {
        "id": tg_id,
        "username": username,
        "first_name": first_name,
        "language_code": language_code,
    }
    data: dict[str, str] = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")),
    }
    if start_param:
        data["start_param"] = start_param

    check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    signature = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if tamper:
        signature = ("0" if signature[0] != "0" else "1") + signature[1:]
    data["hash"] = signature
    return urlencode(list(data.items()))


@pytest.fixture
def make_init_data() -> Callable[..., str]:
    return build_init_data


@pytest.fixture
def app():
    """Свежее приложение с собственными лимитерами на каждый тест."""
    from app.main import create_app

    return create_app()


@pytest.fixture
async def client(app) -> Any:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as value:
        yield value


@pytest.fixture
async def login(client) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Вход через `/auth/telegram`; возвращает токены, заголовки и профиль."""

    async def _login(
        *,
        tg_id: int = 100_000_001,
        start_param: str | None = None,
        auth_date: int | None = None,
        tamper: bool = False,
        expect: int = 200,
    ) -> dict[str, Any]:
        init_data = build_init_data(
            tg_id=tg_id,
            start_param=start_param,
            auth_date=auth_date,
            tamper=tamper,
        )
        response = await client.post(
            "/api/v1/auth/telegram",
            json={"initData": init_data},
            headers={"user-agent": "pytest"},
        )
        assert response.status_code == expect, response.text
        data = response.json()
        result: dict[str, Any] = {"response": response, "data": data}
        if expect == 200:
            tokens = data["tokens"]
            result.update(
                {
                    "user": data["user"],
                    "access_token": tokens["access_token"],
                    "refresh_token": tokens["refresh_token"],
                    "headers": {
                        "Authorization": f"Bearer {tokens['access_token']}"
                    },
                }
            )
        return result

    return _login


__all__ = ["build_init_data"]
