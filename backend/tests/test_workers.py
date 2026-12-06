"""Тесты фоновых воркеров: пассивный доход, затухание, очистка, уведомления."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from app.bot.notifier import Notifier
from app.core.config import get_settings
from app.database.models import (
    AntiCheatEvent,
    EconomyTransaction,
    SystemSetting,
    User,
    UserRestriction,
    UserSession,
)
from app.database.models.base import utcnow
from app.services.user_service import UserService
from app.workers.runner import (
    NOTICE_WATERMARK_KEY,
    WorkerRunner,
    _loop,
    run_cleanup_once,
    run_decay_once,
    run_notice_once,
    run_passive_once,
)
from sqlalchemy import select


async def _register(session, tg_id: int) -> User:
    result = await UserService(session).register(tg_id=tg_id, first_name="Воркер")
    return result.user


# ------------------------------------------------------------- passive worker
async def test_passive_worker_accrues_income(session, settings):
    user = await _register(session, 6001)
    user.passive_income_rate = 500  # 5.00 DATS в минуту
    user.last_passive_income_at = utcnow() - timedelta(minutes=10)
    session.add(user)
    await session.commit()

    handled = await run_passive_once()
    assert handled >= 1

    await session.refresh(user)
    # 500/мин × 10 мин = 5000 минимальных единиц (целочисленно, без float).
    assert user.balance == settings.START_BALANCE + 5000

    rows = (
        (
            await session.execute(
                select(EconomyTransaction).where(
                    EconomyTransaction.source == "passive_worker"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].amount == 5000


async def test_passive_worker_skips_users_without_rate(session, settings):
    user = await _register(session, 6002)  # ставка 0
    user.last_passive_income_at = utcnow() - timedelta(hours=5)
    session.add(user)
    await session.commit()

    handled = await run_passive_once()
    assert handled == 0

    await session.refresh(user)
    assert user.balance == settings.START_BALANCE


# -------------------------------------------------------------- decay worker
async def test_decay_worker_reduces_score_over_time(session):
    user = await _register(session, 6003)
    old = utcnow() - timedelta(hours=5)
    user.suspicion_score = 30
    user.suspicion_level = "WATCH"
    session.add(user)
    session.add(
        AntiCheatEvent(
            user_id=user.id,
            event_type="TAP_RATE_EXCEEDED",
            severity="HIGH",
            score=30,
            total_score=30,
            suspicion_level="WATCH",
            metadata_json={},
            created_at=old,
        )
    )
    await session.commit()

    changed = await run_decay_once()
    assert changed >= 1

    await session.refresh(user)
    # 30 − 5 ч × 5/час = 5 → уровень снова NORMAL.
    assert user.suspicion_score == 5
    assert user.suspicion_level == "NORMAL"
    assert user.is_restricted is False


async def test_decay_worker_leaves_clean_players_alone(session):
    user = await _register(session, 6004)
    await session.commit()

    changed = await run_decay_once()
    assert changed == 0
    await session.refresh(user)
    assert user.suspicion_score == 0


# ----------------------------------------------------------- cleanup worker
async def test_cleanup_removes_expired_sessions(session):
    user = await _register(session, 6005)
    session.add(
        UserSession(
            id="sess-expired",
            user_id=user.id,
            refresh_token_hash="a" * 64,
            expires_at=utcnow() - timedelta(days=1),
        )
    )
    session.add(
        UserSession(
            id="sess-active",
            user_id=user.id,
            refresh_token_hash="b" * 64,
            expires_at=utcnow() + timedelta(days=10),
        )
    )
    await session.commit()

    await run_cleanup_once()

    ids = (await session.execute(select(UserSession.id))).scalars().all()
    assert ids == ["sess-active"]


async def test_cleanup_lifts_expired_restrictions_and_flags(session):
    banned = await _register(session, 6006)
    session.add(
        UserRestriction(
            user_id=banned.id,
            restriction_type="FULL_BAN",
            reason="истёкший бан",
            expires_at=utcnow() - timedelta(hours=1),
        )
    )
    banned.is_restricted = True
    banned.restricted_reason = "истёкший бан"
    session.add(banned)

    # Действующее бессрочное ограничение другого игрока не трогается.
    watched = await _register(session, 6007)
    session.add(
        UserRestriction(
            user_id=watched.id,
            restriction_type="READ_ONLY",
            reason="постоянное",
            expires_at=None,
        )
    )
    watched.is_restricted = True
    watched.restricted_reason = "постоянное"
    session.add(watched)
    await session.commit()

    await run_cleanup_once()

    await session.refresh(banned)
    await session.refresh(watched)

    # Флаг снят, ограничение помечено снятым по истечении срока.
    assert banned.is_restricted is False
    assert banned.restricted_reason is None
    expired = (
        await session.execute(
            select(UserRestriction).where(UserRestriction.user_id == banned.id)
        )
    ).scalars().one()
    assert expired.lifted_at is not None

    # У второго игрока всё ещё действует ограничение.
    assert watched.is_restricted is True
    active = (
        await session.execute(
            select(UserRestriction).where(UserRestriction.user_id == watched.id)
        )
    ).scalars().one()
    assert active.lifted_at is None


# ------------------------------------------------------------ notice worker
async def test_notice_worker_notifies_each_restriction_once(session):
    user = await _register(session, 6008)
    session.add(
        UserRestriction(
            user_id=user.id,
            restriction_type="TAP_LIMIT",
            reason="слишком быстрые тапы",
        )
    )
    await session.commit()

    notifier = Notifier()
    assert await run_notice_once(notifier) == 1
    assert notifier.history[0][0] == user.tg_id
    assert "ограничение нажатий" in notifier.history[0][1]
    assert "слишком быстрые тапы" in notifier.history[0][1]

    # Повторный проход и новый экземпляр (рестарт) не дублируют уведомление.
    assert await run_notice_once(notifier) == 0
    fresh = Notifier()
    assert await run_notice_once(fresh) == 0
    assert len(fresh.history) == 0

    # Водяной знак сохранён в system_settings.
    watermark = await session.get(SystemSetting, NOTICE_WATERMARK_KEY)
    assert watermark is not None

    # Новое ограничение — уведомление уходит.
    session.add(
        UserRestriction(user_id=user.id, restriction_type="FULL_BAN", reason="бан")
    )
    await session.commit()
    assert await run_notice_once(notifier) == 1
    assert len(notifier.history) == 2
    assert "полный бан" in notifier.history[-1][1]


# --------------------------------------------------------------- runner/loop
async def test_worker_runner_start_and_stop():
    runner = WorkerRunner(get_settings())
    await runner.start(notifier=None)
    try:
        assert runner.running
        names = runner.task_names
        assert names == [
            "worker-passive",
            "worker-decay",
            "worker-cleanup",
        ]
        # Первая итерация уже выполняется без ошибок (пустая БД).
        await asyncio.sleep(0.05)
        assert runner.running
    finally:
        await runner.stop()
    assert runner.running is False
    assert runner.task_names == []


async def test_worker_runner_includes_notice_task_when_notifier_given():
    runner = WorkerRunner(get_settings())
    notifier = Notifier()
    await runner.start(notifier=notifier)
    try:
        assert "worker-notice" in runner.task_names
    finally:
        await runner.stop()


async def test_worker_loop_survives_iteration_error():
    calls = 0

    async def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("сбой первой итерации")

    stop = asyncio.Event()
    task = asyncio.create_task(_loop("flaky", 0.05, stop, flaky))
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 2.0
        while calls < 2:
            if loop.time() > deadline:
                raise AssertionError("цикл не пережил ошибку итерации")
            await asyncio.sleep(0.01)
    finally:
        stop.set()
        await task
    assert calls >= 2
