"""Тесты игровых маршрутов: состояние и пакеты нажатий."""

from __future__ import annotations

from app.database.models import User
from sqlalchemy import select


async def test_game_state_returns_full_snapshot(client, login, settings):
    auth = await login(tg_id=2001)

    response = await client.get("/api/v1/game/state", headers=auth["headers"])
    assert response.status_code == 200
    body = response.json()

    assert body["user"]["balance"] == settings.START_BALANCE
    assert body["user"]["energy"] == settings.START_ENERGY
    assert body["user"]["tap_power"] == settings.TAP_POWER_BASE
    assert body["config"]["dats_scale"] == 100
    assert body["config"]["tap_batch_max"] == settings.TAP_BATCH_MAX
    assert body["config"]["tap_max_per_second"] == settings.TAP_MAX_PER_SECOND
    assert body["config"]["energy_restore_sec"] == settings.ENERGY_RESTORE_SEC
    assert body["daily"]["claimed_today"] is False
    assert body["daily"]["next_streak_day"] == 1
    assert body["daily"]["next_amount"] == settings.DAILY_REWARD_BASE
    assert body["passive"]["rate_per_minute"] == 0
    assert body["passive"]["pending_income"] == 0
    assert body["play_blocked"] is False
    assert body["block_reason"] is None


async def test_tap_batch_credits_reward_and_consumes_energy(client, login, settings):
    auth = await login(tg_id=2002)

    response = await client.post(
        "/api/v1/game/tap",
        json={"batchId": "batch-1", "taps": 10},
        headers=auth["headers"],
    )
    assert response.status_code == 200, response.text
    body = response.json()

    expected_reward = settings.TAP_POWER_BASE * 10
    assert body["success"] is True
    assert body["accepted_taps"] == 10
    assert body["reward"] == expected_reward
    assert body["balance"] == settings.START_BALANCE + expected_reward
    assert body["energy"] == settings.START_ENERGY - 10
    assert body["status"] == "PROCESSED"

    state = await client.get("/api/v1/game/state", headers=auth["headers"])
    assert state.json()["user"]["balance"] == settings.START_BALANCE + expected_reward
    assert state.json()["user"]["tap_count"] == 10


async def test_same_batch_is_idempotent(client, login, settings):
    auth = await login(tg_id=2003)
    payload = {"batchId": "batch-dup", "taps": 7}

    first = await client.post(
        "/api/v1/game/tap", json=payload, headers=auth["headers"]
    )
    second = await client.post(
        "/api/v1/game/tap", json=payload, headers=auth["headers"]
    )
    assert first.status_code == 200
    assert second.status_code == 200

    first_body, second_body = first.json(), second.json()
    assert second_body["replayed"] is True
    assert second_body["reward"] == first_body["reward"]
    assert second_body["balance"] == first_body["balance"]

    state = await client.get("/api/v1/game/state", headers=auth["headers"])
    # Начисление ровно одно: баланс соответствует единственному принятому пакету.
    assert (
        state.json()["user"]["balance"]
        == settings.START_BALANCE + settings.TAP_POWER_BASE * 7
    )


async def test_tap_rejected_without_energy(client, login, session):
    auth = await login(tg_id=2004)
    user = (
        await session.execute(select(User).where(User.id == auth["user"]["id"]))
    ).scalar_one()
    user.energy = 0
    session.add(user)
    await session.commit()

    response = await client.post(
        "/api/v1/game/tap",
        json={"batchId": "batch-broke", "taps": 5},
        headers=auth["headers"],
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is False
    assert body["accepted_taps"] == 0
    assert body["reject_reason"] == "no_energy"


async def test_empty_batch_is_rejected(client, login):
    auth = await login(tg_id=2005)
    response = await client.post(
        "/api/v1/game/tap",
        json={"batchId": "batch-empty", "taps": 0},
        headers=auth["headers"],
    )
    assert response.status_code == 200
    assert response.json()["reject_reason"] == "empty_batch"


async def test_tap_requires_authentication(client):
    response = await client.post(
        "/api/v1/game/tap", json={"batchId": "x", "taps": 1}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_tap_rate_limit_returns_429(app, client, login):
    auth = await login(tg_id=2006)
    limiter = app.state.tap_limiter
    original = limiter.limit
    limiter.limit = 2
    try:
        for index in range(2):
            response = await client.post(
                "/api/v1/game/tap",
                json={"batchId": f"rl-{index}", "taps": 1},
                headers=auth["headers"],
            )
            assert response.status_code == 200

        limited = await client.post(
            "/api/v1/game/tap",
            json={"batchId": "rl-2", "taps": 1},
            headers=auth["headers"],
        )
        assert limited.status_code == 429
        assert limited.json()["error"]["code"] == "rate_limited"
        assert "retry-after" in limited.headers
        assert int(limited.headers["retry-after"]) >= 1
    finally:
        limiter.limit = original


async def test_protected_routes_reject_anonymous_requests(client):
    paths = (
        "/api/v1/game/state",
        "/api/v1/upgrades",
        "/api/v1/tasks",
        "/api/v1/daily",
        "/api/v1/referral",
        "/api/v1/auth/me",
    )
    for path in paths:
        response = await client.get(path)
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "unauthorized", path


async def test_health_is_public_and_ok(client):
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"


async def test_unknown_route_returns_error_envelope(client):
    response = await client.get("/api/v1/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
