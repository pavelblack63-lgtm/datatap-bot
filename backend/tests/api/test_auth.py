"""Тесты авторизации: подпись initData, токены, ротация, реферальный вход."""

from __future__ import annotations

import time

from app.database.models import AntiCheatEvent, EconomyTransaction, User, UserSession
from sqlalchemy import select


async def test_login_creates_user_and_issues_tokens(client, login, settings):
    result = await login(tg_id=1001)

    assert result["data"]["created"] is True
    user = result["user"]
    assert user["tg_id"] == 1001
    assert user["balance"] == settings.START_BALANCE
    assert user["energy"] == settings.START_ENERGY
    assert user["login_days"] == 1

    tokens = result["data"]["tokens"]
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] > 0
    assert tokens["access_token"]
    assert tokens["refresh_token"]

    me = await client.get("/api/v1/auth/me", headers=result["headers"])
    assert me.status_code == 200
    body = me.json()
    assert body["user"]["id"] == user["id"]
    assert len(body["sessions"]) == 1
    assert body["sessions"][0]["user_agent"] == "pytest"


async def test_start_balance_credited_once_through_ledger(login, session, settings):
    await login(tg_id=1002)
    await login(tg_id=1002)  # повторный вход того же игрока

    rows = (
        (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.source == "system:signup"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].amount == settings.START_BALANCE
    assert rows[0].balance_after == settings.START_BALANCE

    users = (await session.execute(select(User).where(User.tg_id == 1002))).scalars().all()
    assert len(users) == 1


async def test_invalid_signature_is_rejected_and_logged(client, login, session):
    result = await login(tg_id=1003, tamper=True, expect=400)
    assert result["data"]["error"]["code"] == "validation_error"

    events = (await session.execute(select(AntiCheatEvent))).scalars().all()
    auth_failures = [e for e in events if e.event_type == "AUTH_FAILURE"]
    assert auth_failures, "попытка входа с подделанной подписью должна быть в журнале"
    assert auth_failures[0].user_id is None


async def test_expired_init_data_is_rejected(login, settings):
    stale = int(time.time()) - settings.TELEGRAM_AUTH_MAX_AGE_SECONDS - 60
    result = await login(tg_id=1004, auth_date=stale, expect=400)
    assert result["data"]["error"]["code"] == "validation_error"
    assert "истёк" in result["data"]["error"]["message"]


async def test_init_data_signed_with_foreign_token_is_rejected(
    client, make_init_data
):
    forged = make_init_data(tg_id=1005, bot_token="123456:attacker_token_value")
    response = await client.post(
        "/api/v1/auth/telegram", json={"initData": forged}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"


async def test_missing_and_malformed_access_token(client, login):
    no_header = await client.get("/api/v1/auth/me")
    assert no_header.status_code == 401
    assert no_header.json()["error"]["code"] == "unauthorized"

    bad_scheme = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Basic dXNlcjpwYXNz"}
    )
    assert bad_scheme.status_code == 401

    await login(tg_id=1006)
    forged = await client.get(
        "/api/v1/auth/me", headers={"Authorization": "Bearer not.a.token"}
    )
    assert forged.status_code == 401


async def test_refresh_rotates_tokens_and_detects_reuse(client, login, session):
    first = await login(tg_id=1007)
    old_access = first["access_token"]
    old_refresh = first["refresh_token"]

    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refreshToken": old_refresh}
    )
    assert refreshed.status_code == 200, refreshed.text
    new_tokens = refreshed.json()["tokens"]
    assert new_tokens["refresh_token"] != old_refresh
    assert new_tokens["access_token"] != old_access

    # Новая пара работает.
    fresh_me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_tokens['access_token']}"},
    )
    assert fresh_me.status_code == 200

    # Повтор старого refresh-токена — признак кражи:401 и отзыв сессии.
    reuse = await client.post(
        "/api/v1/auth/refresh", json={"refreshToken": old_refresh}
    )
    assert reuse.status_code == 401
    assert reuse.json()["error"]["code"] == "unauthorized"

    # После отзыва не работает ни старый, ни новый токен.
    old_access_check = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"}
    )
    assert old_access_check.status_code == 401
    new_access_check = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_tokens['access_token']}"},
    )
    assert new_access_check.status_code == 401

    # Новый refresh-токен тоже недействителен — сессия отозвана.
    after_revoke = await client.post(
        "/api/v1/auth/refresh", json={"refreshToken": new_tokens["refresh_token"]}
    )
    assert after_revoke.status_code == 401

    # Повтор зафиксирован в журнале античита (коммит до проброса ошибки).
    events = (await session.execute(select(AntiCheatEvent))).scalars().all()
    reuse_events = [
        event
        for event in events
        if event.event_type == "AUTH_FAILURE"
        and event.metadata_json.get("reason") == "refresh_token_reuse"
    ]
    assert reuse_events, "повтор refresh-токена должен попасть в журнал"


async def test_refresh_with_garbage_token_is_rejected(client):
    response = await client.post(
        "/api/v1/auth/refresh", json={"refreshToken": "garbage"}
    )
    assert response.status_code == 401


async def test_revoke_ends_session(client, login):
    first = await login(tg_id=1008)

    revoked = await client.post("/api/v1/auth/revoke", headers=first["headers"])
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True

    after = await client.get("/api/v1/auth/me", headers=first["headers"])
    assert after.status_code == 401

    # Повторный выход идемпотентен.
    again = await client.post("/api/v1/auth/revoke", headers=first["headers"])
    assert again.status_code == 401  # токен сессии уже отозван


async def test_revoke_requires_authentication(client):
    response = await client.post("/api/v1/auth/revoke")
    assert response.status_code == 401


async def test_referral_start_param_links_and_pays_inviter(
    client, login, settings
):
    inviter = await login(tg_id=1009)
    code = inviter["user"]["referral_code"]

    invited = await login(tg_id=1010, start_param=code)
    assert invited["data"]["created"] is True

    inviter_state = await client.get(
        "/api/v1/game/state", headers=inviter["headers"]
    )
    assert inviter_state.status_code == 200
    assert (
        inviter_state.json()["user"]["balance"]
        == settings.START_BALANCE + settings.REFERRAL_BONUS_FIXED
    )

    stats = await client.get("/api/v1/referral", headers=inviter["headers"])
    assert stats.status_code == 200
    assert stats.json()["referred_count"] == 1


async def test_referral_relogin_and_foreign_code_do_not_break_login(client, login):
    first_inviter = await login(tg_id=1011)
    second_inviter = await login(tg_id=1012)
    invited = await login(tg_id=1013, start_param=first_inviter["user"]["referral_code"])
    assert invited["data"]["created"] is True

    # Повторный вход приглашённого со старым кодом — вход успешен.
    again = await login(tg_id=1013, start_param=first_inviter["user"]["referral_code"])
    assert again["data"]["created"] is False

    # Чужой код второй раз: конфликт связей не должен ломать вход.
    conflicting = await login(
        tg_id=1013, start_param=second_inviter["user"]["referral_code"]
    )
    assert conflicting["data"]["created"] is False

    # Связь осталась у первого пригласившего.
    stats = await client.get(
        "/api/v1/referral", headers=first_inviter["headers"]
    )
    assert stats.json()["referred_count"] == 1


async def test_openapi_document_is_available(client):
    response = await client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/auth/telegram" in paths
    assert "/api/v1/game/tap" in paths
    assert "/health" in paths


async def test_sessions_are_stored_hashed_not_raw(client, login, session):
    first = await login(tg_id=1014)

    rows = (await session.execute(select(UserSession))).scalars().all()
    assert len(rows) == 1
    assert rows[0].refresh_token_hash != first["refresh_token"]
    assert len(rows[0].refresh_token_hash) == 64  # HMAC-SHA256 в hex
    assert first["refresh_token"] not in (
        rows[0].refresh_token_hash,
        rows[0].previous_token_hash,
    )
