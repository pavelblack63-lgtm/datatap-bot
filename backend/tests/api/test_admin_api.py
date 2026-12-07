"""Админ API: доступ, дашборд, игроки, корректировки, античит, журналы."""

from __future__ import annotations

import pytest
from app.database.models import (
    AdminAuditLog,
    AntiCheatEvent,
    EconomyTransaction,
    OperationType,
    User,
)
from app.services.anti_cheat_service import AntiCheatService
from sqlalchemy import func, select

ADMIN_TG = 100_000_001
PLAYER_TG = 100_000_002


@pytest.fixture
def admin_settings(settings, monkeypatch):
    """ADMIN_IDS содержит только тестового админа (tg_id по умолчанию)."""
    monkeypatch.setattr(settings, "ADMIN_IDS", str(ADMIN_TG))
    return settings


async def _user_id(session, tg_id: int) -> int:
    await session.rollback()  # увидеть коммиты API-запросов
    user = (
        await session.execute(select(User).where(User.tg_id == tg_id))
    ).scalar_one()
    return int(user.id)


async def _user_row(session, tg_id: int) -> User:
    await session.rollback()
    return (
        await session.execute(select(User).where(User.tg_id == tg_id))
    ).scalar_one()


async def _count(session, model) -> int:
    await session.rollback()
    return int(
        await session.scalar(select(func.count()).select_from(model)) or 0
    )


# ------------------------------------------------------------------ доступ
async def test_admin_endpoints_require_auth(client):
    response = await client.get("/api/v1/admin/dashboard")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_non_admin_forbidden(client, login):
    result = await login(tg_id=PLAYER_TG)
    for path in ("dashboard", "players", "audit"):
        response = await client.get(
            f"/api/v1/admin/{path}", headers=result["headers"]
        )
        assert response.status_code == 403, path
        assert response.json()["error"]["code"] == "forbidden"


async def test_admin_me_via_telegram(client, login, admin_settings):
    result = await login()
    response = await client.get("/api/v1/admin/me", headers=result["headers"])
    assert response.status_code == 200
    data = response.json()
    assert data["tg_id"] == ADMIN_TG
    assert data["via"] == "telegram"


async def test_static_token_grants_access(client, admin_settings, monkeypatch):
    monkeypatch.setattr(admin_settings, "ADMIN_TOKEN", "s3cret-admin-token-value")
    response = await client.get(
        "/api/v1/admin/me", headers={"X-Admin-Token": "s3cret-admin-token-value"}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["via"] == "token"
    assert data["tg_id"] == ADMIN_TG  # первый id из ADMIN_IDS


async def test_static_token_wrong_value_rejected(client, admin_settings, monkeypatch):
    monkeypatch.setattr(admin_settings, "ADMIN_TOKEN", "s3cret-admin-token-value")
    response = await client.get(
        "/api/v1/admin/me", headers={"X-Admin-Token": "wrong"}
    )
    assert response.status_code == 401


async def test_static_token_disabled_when_not_configured(client, admin_settings):
    # ADMIN_TOKEN по умолчанию пуст — заголовок игнорируется.
    response = await client.get(
        "/api/v1/admin/me", headers={"X-Admin-Token": "anything"}
    )
    assert response.status_code == 401


async def test_static_token_requires_admin_ids(client, settings, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    monkeypatch.setattr(settings, "ADMIN_TOKEN", "s3cret-admin-token-value")
    response = await client.get(
        "/api/v1/admin/me", headers={"X-Admin-Token": "s3cret-admin-token-value"}
    )
    assert response.status_code == 403


# --------------------------------------------------------------- дашборд
async def test_dashboard_aggregates(client, login, session, admin_settings, settings):
    admin = await login()
    player = await login(tg_id=PLAYER_TG)
    del player

    # Событие античита HIGH для игрока.
    player_id = await _user_id(session, PLAYER_TG)
    await AntiCheatService(session).record_event(
        user_id=player_id,
        event_type="TAP_RATE_EXCEEDED",
        severity="HIGH",
    )
    await session.commit()

    response = await client.get(
        "/api/v1/admin/dashboard", headers=admin["headers"]
    )
    assert response.status_code == 200
    data = response.json()

    assert data["players_total"] == 2
    assert data["players_new_day"] == 2
    assert data["players_new_week"] == 2
    assert data["players_active_day"] == 2  # оба вошли сегодня
    assert data["balance_total"] >= 2 * settings.START_BALANCE
    assert data["turnover_day_ops"] >= 2  # два стартовых начисления
    assert data["turnover_day_credits"] >= 2 * settings.START_BALANCE
    assert data["events_day"] == 1
    assert data["events_day_high"] == 1
    assert data["restricted_now"] == 0
    assert data["suspicion_by_level"] == {"NORMAL": 1, "WATCH": 1}


# ---------------------------------------------------------------- игроки
async def test_players_list_and_search(client, login, admin_settings):
    admin = await login()
    await login(tg_id=PLAYER_TG)

    response = await client.get(
        "/api/v1/admin/players", headers=admin["headers"]
    )
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2

    response = await client.get(
        "/api/v1/admin/players",
        params={"search": str(PLAYER_TG)},
        headers=admin["headers"],
    )
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["tg_id"] == PLAYER_TG

    response = await client.get(
        "/api/v1/admin/players",
        params={"search": "NoSuchPlayer"},
        headers=admin["headers"],
    )
    assert response.json()["total"] == 0


async def test_player_detail(client, login, session, admin_settings):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.get(
        f"/api/v1/admin/players/{player_id}", headers=admin["headers"]
    )
    assert response.status_code == 200
    data = response.json()
    assert data["player"]["tg_id"] == PLAYER_TG
    assert data["restriction"] is None
    # Стартовое начисление видно в ledger.
    assert any(
        tx["operation_type"] == OperationType.ADMIN_ADJUSTMENT
        or tx["amount"] == 50000
        for tx in data["transactions"]
    )
    assert data["events"] == []


async def test_player_detail_unknown_404(client, login, admin_settings):
    admin = await login()
    response = await client.get(
        "/api/v1/admin/players/999999999", headers=admin["headers"]
    )
    assert response.status_code == 404


# ----------------------------------------------------------- корректировка
async def test_adjust_requires_long_reason(client, login, admin_settings):
    admin = await login()
    response = await client.post(
        "/api/v1/admin/players/1/adjust",
        json={"amount": 100, "reason": "abc"},
        headers=admin["headers"],
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_adjust_credit_moves_balance_and_writes_audit(
    client, login, session, admin_settings, settings
):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={"amount": 1500, "reason": "компенсация за сбой"},
        headers=admin["headers"],
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["amount"] == 1500
    assert data["balance"] == settings.START_BALANCE + 1500
    assert data["replayed"] is False

    # Баланс игрока и ledger согласованы.
    player = await _user_row(session, PLAYER_TG)
    assert player.balance == settings.START_BALANCE + 1500

    tx = await session.get(EconomyTransaction, data["transaction_id"])
    assert tx is not None
    assert tx.operation_type == OperationType.ADMIN_ADJUSTMENT
    assert tx.amount == 1500
    assert tx.source == "admin_api"
    assert tx.metadata_json["reason"] == "компенсация за сбой"

    # Аудит привязан к ledger-записи.
    audit = (
        await session.execute(
            select(AdminAuditLog).where(AdminAuditLog.id == data["audit_id"])
        )
    ).scalar_one()
    assert audit.action == "adjust_balance"
    assert audit.admin_tg_id == ADMIN_TG
    assert audit.target_id == str(player_id)
    assert audit.reason == "компенсация за сбой"
    assert audit.transaction_id == tx.id


async def test_adjust_debit_rejected_without_funds(
    client, login, session, admin_settings, settings
):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={"amount": -10_000_000, "reason": "слишком большое списание"},
        headers=admin["headers"],
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "insufficient_balance"

    # Неудачное действие не оставило ни ledger, ни аудита.
    player = await _user_row(session, PLAYER_TG)
    assert player.balance == settings.START_BALANCE
    assert await _count(session, AdminAuditLog) == 0


async def test_adjust_zero_amount_rejected(client, login, session, admin_settings):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={"amount": 0, "reason": "нулевая операция"},
        headers=admin["headers"],
    )
    # Ноль запрещён на уровне сервиса (ValidationFailed → 400).
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"
    assert await _count(session, AdminAuditLog) == 0


async def test_adjust_idempotent_repeat_not_double_charged(
    client, login, session, admin_settings, settings
):
    """Повтор того же запроса (таймаут/ретрай) не двигает баланс второй раз."""
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    payload = {
        "amount": -300,
        "reason": "повтор не должен списывать",
        "idempotencyKey": "adjust-key-repeat-0001",
    }
    base_tx = await _count(session, EconomyTransaction)
    base_audit = await _count(session, AdminAuditLog)
    first = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json=payload,
        headers=admin["headers"],
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["replayed"] is False

    second = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json=payload,
        headers=admin["headers"],
    )
    assert second.status_code == 200, second.text
    second_data = second.json()
    assert second_data["replayed"] is True
    assert second_data["transaction_id"] == first_data["transaction_id"]
    assert second_data["balance"] == first_data["balance"]
    assert second_data["audit_id"] == first_data["audit_id"]

    # Баланс изменён ровно один раз; в ledger и аудите — по одной новой записи.
    player = await _user_row(session, PLAYER_TG)
    assert player.balance == settings.START_BALANCE - 300
    assert await _count(session, EconomyTransaction) == base_tx + 1
    assert await _count(session, AdminAuditLog) == base_audit + 1


async def test_adjust_idempotency_key_rejects_amount_mismatch(
    client, login, session, admin_settings, settings
):
    """Тот же ключ с другой суммой — отказ, а не «тихая» подмена операции."""
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    base_tx = await _count(session, EconomyTransaction)
    base_audit = await _count(session, AdminAuditLog)
    first = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={
            "amount": 500,
            "reason": "первичное начисление",
            "idempotencyKey": "adjust-key-mismatch",
        },
        headers=admin["headers"],
    )
    assert first.status_code == 200, first.text

    second = await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={
            "amount": -500,
            "reason": "та же причина, другая сумма",
            "idempotencyKey": "adjust-key-mismatch",
        },
        headers=admin["headers"],
    )
    assert second.status_code == 409
    error = second.json()["error"]
    assert error["code"] == "conflict"
    assert error["details"]["recorded"] == 500
    assert error["details"]["requested"] == -500

    # Отказ не изменил баланс и не оставил следов.
    player = await _user_row(session, PLAYER_TG)
    assert player.balance == settings.START_BALANCE + 500
    assert await _count(session, EconomyTransaction) == base_tx + 1
    assert await _count(session, AdminAuditLog) == base_audit + 1


async def test_adjust_without_key_still_works(
    client, login, session, admin_settings, settings
):
    """Совместимость: клиенты без ключа получают отдельные операции."""
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    base_tx = await _count(session, EconomyTransaction)
    base_audit = await _count(session, AdminAuditLog)
    for _ in range(2):
        response = await client.post(
            f"/api/v1/admin/players/{player_id}/adjust",
            json={"amount": 100, "reason": "без ключа идемпотентности"},
            headers=admin["headers"],
        )
        assert response.status_code == 200, response.text
        assert response.json()["replayed"] is False

    player = await _user_row(session, PLAYER_TG)
    assert player.balance == settings.START_BALANCE + 200
    assert await _count(session, EconomyTransaction) == base_tx + 2
    assert await _count(session, AdminAuditLog) == base_audit + 2


# ----------------------------------------------------------------- античит
async def test_restrict_then_lift(
    client, login, session, admin_settings
):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/restrict",
        json={"restrictionType": "FULL_BAN", "reason": "накрутка баланса"},
        headers=admin["headers"],
    )
    assert response.status_code == 200, response.text
    restriction = response.json()["restriction"]
    assert restriction["restriction_type"] == "FULL_BAN"

    player = await _user_row(session, PLAYER_TG)
    assert player.is_restricted is True
    assert player.restricted_reason == "накрутка баланса"

    # Снятие ограничения.
    response = await client.post(
        f"/api/v1/admin/restrictions/{restriction['id']}/lift",
        headers=admin["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.json()["restriction"]["lifted_at"] is not None

    player = await _user_row(session, PLAYER_TG)
    assert player.is_restricted is False
    assert player.restricted_reason is None

    # Оба действия в аудите.
    await session.rollback()
    actions = (
        await session.execute(select(AdminAuditLog.action).order_by(AdminAuditLog.id))
    ).scalars().all()
    assert list(actions) == ["restrict", "lift_restriction"]


async def test_restrict_unknown_type_rejected(client, login, admin_settings):
    admin = await login()
    response = await client.post(
        "/api/v1/admin/players/1/restrict",
        json={"restrictionType": "NUKE", "reason": "неизвестный тип"},
        headers=admin["headers"],
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"


async def test_reset_score_zeroes_suspicion(
    client, login, session, admin_settings
):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    # Накручиваем счёт: HIGH = 30 → уровень WATCH.
    await AntiCheatService(session).record_event(
        user_id=player_id,
        event_type="TAP_RATE_EXCEEDED",
        severity="HIGH",
        score_delta=30,
    )
    await session.commit()
    player = await _user_row(session, PLAYER_TG)
    assert player.suspicion_score == 30

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/reset-score",
        json={"reason": "разбор: false positive"},
        headers=admin["headers"],
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["suspicion_score"] == 0
    assert data["suspicion_level"] == "NORMAL"

    player = await _user_row(session, PLAYER_TG)
    assert player.suspicion_score == 0
    assert player.suspicion_level == "NORMAL"
    assert player.is_restricted is False

    # Журнал: MANUAL_REVIEW с фактическим уменьшением.
    await session.rollback()
    event = (
        await session.execute(
            select(AntiCheatEvent)
            .where(AntiCheatEvent.user_id == player_id)
            .order_by(AntiCheatEvent.id.desc())
        )
    ).scalars().first()
    assert event.event_type == "MANUAL_REVIEW"
    assert event.total_score == 0
    assert event.score == -30
    assert event.metadata_json["reset"] is True


async def test_reset_score_keeps_manual_ban(
    client, login, session, admin_settings
):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/restrict",
        json={"restrictionType": "FULL_BAN", "reason": "доказанная накрутка"},
        headers=admin["headers"],
    )
    assert response.status_code == 200

    response = await client.post(
        f"/api/v1/admin/players/{player_id}/reset-score",
        json={"reason": "сброс автоматических баллов"},
        headers=admin["headers"],
    )
    assert response.status_code == 200

    # Ручной бан переживает сброс счёта.
    player = await _user_row(session, PLAYER_TG)
    assert player.suspicion_score == 0
    assert player.is_restricted is True
    assert player.restricted_reason == "доказанная накрутка"


# ---------------------------------------------------------------- журналы
async def test_events_endpoint_filters(client, login, session, admin_settings):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)
    await AntiCheatService(session).record_event(
        user_id=player_id,
        event_type="DUPLICATE_BATCH",
        severity="MEDIUM",
    )
    await session.commit()

    response = await client.get(
        "/api/v1/admin/events",
        params={"severity": "MEDIUM"},
        headers=admin["headers"],
    )
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["tg_id"] == PLAYER_TG
    assert data["items"][0]["event_type"] == "DUPLICATE_BATCH"

    response = await client.get(
        "/api/v1/admin/events",
        params={"severity": "BOGUS"},
        headers=admin["headers"],
    )
    # Недопустимая серьёзность отклоняется сервисом (ValidationFailed → 400).
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"


async def test_audit_endpoint_lists_actions(client, login, session, admin_settings):
    admin = await login()
    await login(tg_id=PLAYER_TG)
    player_id = await _user_id(session, PLAYER_TG)

    await client.post(
        f"/api/v1/admin/players/{player_id}/adjust",
        json={"amount": 500, "reason": "премия за активность"},
        headers=admin["headers"],
    )

    response = await client.get("/api/v1/admin/audit", headers=admin["headers"])
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    entry = data["items"][0]
    assert entry["action"] == "adjust_balance"
    assert entry["admin_tg_id"] == ADMIN_TG
    assert entry["reason"] == "премия за активность"
    assert entry["transaction_id"] is not None
