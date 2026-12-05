"""Тесты middleware: лимит тела запроса, rate limit, CORS, fail-open."""

from __future__ import annotations


async def test_request_body_over_limit_returns_413(client, settings):
    oversized = "x" * (settings.MAX_REQUEST_BODY_BYTES + 1024)
    response = await client.post(
        "/api/v1/auth/telegram", json={"initData": oversized}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_request_within_body_limit_reaches_route(client, settings):
    # Тело меньше ограничения доходит до валидации схемы (не413).
    payload = "y" * (settings.MAX_REQUEST_BODY_BYTES - 2048)
    response = await client.post(
        "/api/v1/auth/telegram", json={"initData": payload}
    )
    assert response.status_code != 413
    assert response.status_code in (400, 422)
    assert response.json()["error"]["code"] in (
        "validation_error",
        "bad_request",
    )


async def test_global_rate_limit_returns_429(app, client):
    limiter = app.state.api_limiter
    original = limiter.limit
    limiter.limit = 3
    try:
        statuses = []
        for _ in range(4):
            response = await client.get("/api/v1/daily")
            statuses.append(response.status_code)
        assert statuses == [401, 401, 401, 429]

        limited = await client.get("/api/v1/daily")
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "rate_limited"
        assert "retry-after" in limited.headers
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.headers["x-ratelimit-remaining"] == "0"
    finally:
        limiter.limit = original


async def test_health_is_exempt_from_global_rate_limit(app, client):
    limiter = app.state.api_limiter
    original = limiter.limit
    limiter.limit = 1
    try:
        await client.get("/api/v1/daily")  # исчерпывает окно
        response = await client.get("/health")
        assert response.status_code == 200
    finally:
        limiter.limit = original


async def test_tap_route_uses_own_limit_not_global(app, client, login):
    limiter = app.state.api_limiter
    original = limiter.limit
    limiter.limit = 1
    try:
        auth = await login(tg_id=4001)  # единственный слот занят входом

        tap = await client.post(
            "/api/v1/game/tap",
            json={"batchId": "exempt-1", "taps": 1},
            headers=auth["headers"],
        )
        assert tap.status_code == 200  # маршрут освобождён от общего лимита

        blocked = await client.get("/api/v1/daily", headers=auth["headers"])
        assert blocked.status_code == 429
    finally:
        limiter.limit = original


async def test_rate_limit_fails_open_when_store_is_broken(app, client, login):
    class BrokenStore:
        async def try_hit(self, *args, **kwargs):
            raise RuntimeError("redis недоступен")

        async def count(self, *args, **kwargs):
            raise RuntimeError("redis недоступен")

        async def reset(self, *args, **kwargs):
            return None

    limiter = app.state.api_limiter
    original_store = limiter.store
    limiter.store = BrokenStore()
    try:
        auth = await login(tg_id=4002)
        response = await client.get(
            "/api/v1/game/state", headers=auth["headers"]
        )
        assert response.status_code == 200
    finally:
        limiter.store = original_store


async def test_cors_headers_are_present(client):
    response = await client.get(
        "/api/v1/daily", headers={"Origin": "http://testserver"}
    )
    assert response.headers.get("access-control-allow-origin") == "http://testserver"
    assert response.headers.get("access-control-allow-credentials") == "true"


async def test_validation_error_returns_field_details(client):
    response = await client.post("/api/v1/auth/telegram", json={})
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert any(
        "init" in error["field"].lower()
        for error in body["error"]["details"]["errors"]
    )
