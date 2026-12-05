"""Тесты экономических маршрутов: магазин, задания, ежедневка, комбо, рефералы."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from app.core.config import DATS_SCALE
from app.database.models import (
    ComboCode,
    ConditionType,
    Task,
    TaskType,
    User,
)
from app.database.models.base import utcnow
from sqlalchemy import select

from tests.conftest import seed_catalog


async def _seed_task(session, *, code: str = "TAP10", target: int = 10, reward: int = 5000):
    session.add(
        Task(
            code=code,
            title="Сделай 10 тапов",
            description="Нажми 10 раз",
            icon="👆",
            task_type=TaskType.ONETIME,
            condition_type=ConditionType.TAPS_TOTAL,
            condition_value=target,
            reward_amount=reward,
        )
    )
    await session.commit()


async def _seed_combo(
    session,
    *,
    code: str = "COMBO777",
    bonus_amount: int = 777,
    expired: bool = False,
):
    now = utcnow()
    session.add(
        ComboCode(
            code=code,
            description="Тестовое комбо",
            bonus_multiplier=Decimal("2"),
            bonus_amount=bonus_amount,
            valid_from=now - timedelta(hours=2),
            valid_until=now - timedelta(minutes=1) if expired else now + timedelta(hours=2),
        )
    )
    await session.commit()


async def test_upgrades_catalog_and_purchase(client, login, session, settings):
    await seed_catalog(session)
    await session.commit()
    auth = await login(tg_id=3001)

    catalog = await client.get("/api/v1/upgrades", headers=auth["headers"])
    assert catalog.status_code == 200
    items = catalog.json()
    assert {item["code"] for item in items} == {"ssd", "cooling", "psu"}
    ssd = next(item for item in items if item["code"] == "ssd")
    assert ssd["level"] == 0
    assert ssd["next_cost"] == 100 * DATS_SCALE
    assert ssd["can_afford"] is True
    assert ssd["is_maxed"] is False

    purchase = await client.post(
        "/api/v1/upgrades/ssd/purchase", headers=auth["headers"]
    )
    assert purchase.status_code == 200, purchase.text
    body = purchase.json()
    assert body["level"] == 1
    assert body["cost"] == 100 * DATS_SCALE
    assert body["balance"] == settings.START_BALANCE - body["cost"]
    assert body["tap_power"] == settings.TAP_POWER_BASE + 1

    state = await client.get("/api/v1/game/state", headers=auth["headers"])
    assert state.json()["user"]["balance"] == body["balance"]
    assert state.json()["user"]["tap_power"] == body["tap_power"]

    # Дорогое улучшение: средств не хватает.
    expensive = await client.post(
        "/api/v1/upgrades/psu/purchase", headers=auth["headers"]
    )
    assert expensive.status_code == 409
    assert expensive.json()["error"]["code"] == "insufficient_balance"

    missing = await client.post(
        "/api/v1/upgrades/nope/purchase", headers=auth["headers"]
    )
    assert missing.status_code == 404


async def test_task_flow_requires_completion(client, login, session, settings):
    await _seed_task(session)
    auth = await login(tg_id=3002)

    tasks = await client.get("/api/v1/tasks", headers=auth["headers"])
    assert tasks.status_code == 200
    items = tasks.json()
    assert len(items) == 1
    assert items[0]["code"] == "TAP10"
    assert items[0]["claimable"] is False
    assert items[0]["progress"] == 0

    too_early = await client.post(
        "/api/v1/tasks/TAP10/claim", headers=auth["headers"]
    )
    assert too_early.status_code == 400
    assert too_early.json()["error"]["code"] == "validation_error"

    tap = await client.post(
        "/api/v1/game/tap",
        json={"batchId": "task-batch", "taps": 10},
        headers=auth["headers"],
    )
    assert tap.status_code == 200
    tap_reward = tap.json()["reward"]

    tasks = await client.get("/api/v1/tasks", headers=auth["headers"])
    item = tasks.json()[0]
    assert item["progress"] == 10
    assert item["percent"] == 100
    assert item["completed"] is True
    assert item["claimable"] is True

    claim = await client.post("/api/v1/tasks/TAP10/claim", headers=auth["headers"])
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["reward"] == 5000
    assert body["claims_count"] == 1
    assert body["balance"] == settings.START_BALANCE + tap_reward + 5000

    second = await client.post("/api/v1/tasks/TAP10/claim", headers=auth["headers"])
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"

    unknown = await client.post(
        "/api/v1/tasks/NOPE/claim", headers=auth["headers"]
    )
    assert unknown.status_code == 404


async def test_daily_reward_is_idempotent_per_day(client, login, settings):
    auth = await login(tg_id=3003)

    status = await client.get("/api/v1/daily", headers=auth["headers"])
    assert status.status_code == 200
    assert status.json()["claimed_today"] is False
    assert status.json()["next_amount"] == settings.DAILY_REWARD_BASE

    claim = await client.post("/api/v1/daily/claim", headers=auth["headers"])
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["amount"] == settings.DAILY_REWARD_BASE
    assert body["streak_day"] == 1
    assert body["replayed"] is False
    assert body["balance"] == settings.START_BALANCE + settings.DAILY_REWARD_BASE

    repeat = await client.post("/api/v1/daily/claim", headers=auth["headers"])
    assert repeat.status_code == 200
    repeated = repeat.json()
    assert repeated["replayed"] is True
    assert repeated["balance"] == body["balance"]  # второго начисления нет

    status = await client.get("/api/v1/daily", headers=auth["headers"])
    assert status.json()["claimed_today"] is True
    assert status.json()["next_amount"] == 0


async def test_combo_code_pays_once_per_player(client, login, session, settings):
    await _seed_combo(session)
    auth = await login(tg_id=3004)

    claim = await client.post(
        "/api/v1/combo/claim", json={"code": "COMBO777"}, headers=auth["headers"]
    )
    assert claim.status_code == 200, claim.text
    body = claim.json()
    assert body["reward"] == 777
    assert body["balance"] == settings.START_BALANCE + 777

    repeat = await client.post(
        "/api/v1/combo/claim", json={"code": "COMBO777"}, headers=auth["headers"]
    )
    assert repeat.status_code == 200
    assert repeat.json()["replayed"] is True
    assert repeat.json()["balance"] == body["balance"]

    missing = await client.post(
        "/api/v1/combo/claim", json={"code": "NOPE"}, headers=auth["headers"]
    )
    assert missing.status_code == 404


async def test_expired_combo_is_rejected(client, login, session):
    await _seed_combo(session, code="OLD", expired=True)
    auth = await login(tg_id=3005)

    response = await client.post(
        "/api/v1/combo/claim", json={"code": "OLD"}, headers=auth["headers"]
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_referral_link_pays_inviter_once(
    client, login, settings, session
):
    inviter = await login(tg_id=3006)
    invited = await login(tg_id=3007)
    code = inviter["user"]["referral_code"]

    link = await client.post(
        "/api/v1/referral/link", json={"code": code}, headers=invited["headers"]
    )
    assert link.status_code == 200, link.text
    assert link.json()["referrer_reward"] == settings.REFERRAL_BONUS_FIXED
    assert link.json()["replayed"] is False

    inviter_state = await client.get(
        "/api/v1/game/state", headers=inviter["headers"]
    )
    assert (
        inviter_state.json()["user"]["balance"]
        == settings.START_BALANCE + settings.REFERRAL_BONUS_FIXED
    )

    repeat = await client.post(
        "/api/v1/referral/link", json={"code": code}, headers=invited["headers"]
    )
    assert repeat.status_code == 200
    assert repeat.json()["replayed"] is True

    inviter_state = await client.get(
        "/api/v1/game/state", headers=inviter["headers"]
    )
    # Повторная привязка не платит второй раз.
    assert (
        inviter_state.json()["user"]["balance"]
        == settings.START_BALANCE + settings.REFERRAL_BONUS_FIXED
    )

    stats = await client.get("/api/v1/referral", headers=inviter["headers"])
    assert stats.json()["referred_count"] == 1
    assert (
        stats.json()["earned_total"] == settings.REFERRAL_BONUS_FIXED
    )

    own = await client.get("/api/v1/referral", headers=invited["headers"])
    assert own.json()["referred_count"] == 0
    assert own.json()["earned_total"] == 0


async def test_referral_unknown_code_is_rejected(client, login):
    invited = await login(tg_id=3008)
    response = await client.post(
        "/api/v1/referral/link", json={"code": "ZZZZZZZZ"}, headers=invited["headers"]
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_referral_self_link_is_rejected(client, login):
    auth = await login(tg_id=3009)
    response = await client.post(
        "/api/v1/referral/link",
        json={"code": auth["user"]["referral_code"]},
        headers=auth["headers"],
    )
    assert response.status_code == 400


async def test_balance_never_goes_below_zero_through_api(
    client, login, session, settings
):
    await seed_catalog(session)
    await session.commit()
    auth = await login(tg_id=3010)

    # Тратим почти всё на SSD, затем пытаемся купить ещё.
    for _ in range(5):
        response = await client.post(
            "/api/v1/upgrades/ssd/purchase", headers=auth["headers"]
        )
        if response.status_code != 200:
            break
    assert response.status_code in (200, 409)

    state = await client.get("/api/v1/game/state", headers=auth["headers"])
    balance = state.json()["user"]["balance"]
    assert balance >= 0

    user = (
        await session.execute(select(User).where(User.id == auth["user"]["id"]))
    ).scalar_one()
    assert user.balance == balance
    assert user.total_spent == settings.START_BALANCE - balance
