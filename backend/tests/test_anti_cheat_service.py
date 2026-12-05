"""Тесты Anti-Cheat: события, score, уровни, ограничения, затухание."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import AntiCheatBlocked, NotFound, ValidationFailed
from app.database.models import (
    AntiCheatEvent,
    AntiCheatEventType,
    Severity,
    SuspicionLevel,
    User,
    UserRestriction,
)
from app.database.models.base import utcnow
from app.services.anti_cheat_service import (
    RESTRICTION_FULL_BAN,
    RESTRICTION_READ_ONLY,
    RESTRICTION_TAP_LIMIT,
    AntiCheatService,
    apply_decay,
    blocks_actions,
    level_for_score,
)
from app.services.economy_service import EconomyService
from app.database.models import OperationType


async def _create_user(session: AsyncSession, tg_id: int) -> User:
    user = User(tg_id=tg_id, referral_code=f"AC{tg_id}", balance=0)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


class TestPureFunctions:
    def test_levels_by_threshold(self):
        s = get_settings()
        assert level_for_score(0) == SuspicionLevel.NORMAL
        assert level_for_score(s.ANTICHEAT_WATCH_SCORE - 1) == SuspicionLevel.NORMAL
        assert level_for_score(s.ANTICHEAT_WATCH_SCORE) == SuspicionLevel.WATCH
        assert level_for_score(s.ANTICHEAT_SUSPICIOUS_SCORE) == SuspicionLevel.SUSPICIOUS
        assert level_for_score(s.ANTICHEAT_RESTRICTED_SCORE) == SuspicionLevel.RESTRICTED
        assert level_for_score(s.ANTICHEAT_BANNED_SCORE) == SuspicionLevel.BANNED

    def test_decay_reduces_proportionally(self):
        now = utcnow()
        assert apply_decay(100, now - timedelta(hours=2), now, 5) == 90
        assert apply_decay(100, now, now, 5) == 100

    def test_decay_never_negative(self):
        now = utcnow()
        assert apply_decay(4, now - timedelta(hours=100), now, 5) == 0

    def test_decay_without_history(self):
        now = utcnow()
        assert apply_decay(50, None, now, 5) == 50

    def test_blocks_actions(self):
        assert blocks_actions(SuspicionLevel.NORMAL) is False
        assert blocks_actions(SuspicionLevel.WATCH) is False
        assert blocks_actions(SuspicionLevel.RESTRICTED) is True
        assert blocks_actions(SuspicionLevel.BANNED) is True
        assert blocks_actions(SuspicionLevel.NORMAL, RESTRICTION_READ_ONLY) is True
        assert blocks_actions(SuspicionLevel.NORMAL, RESTRICTION_TAP_LIMIT) is False


class TestRecordEvent:
    async def test_event_written(self, session: AsyncSession):
        user = await _create_user(session, 1)
        svc = AntiCheatService(session)

        result = await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.TAP_RATE_EXCEEDED,
            severity=Severity.MEDIUM,
            metadata={"requested": 999},
            ip_address="1.2.3.4",
        )
        await session.commit()

        event = await session.get(AntiCheatEvent, result.event_id)
        assert event.event_type == AntiCheatEventType.TAP_RATE_EXCEEDED
        assert event.ip_address == "1.2.3.4"
        assert event.metadata_json["requested"] == 999

    async def test_score_accumulates(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 2)
        svc = AntiCheatService(session)

        await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.TAP_RATE_EXCEEDED,
            severity=Severity.MEDIUM,
        )
        await session.commit()
        assert int(user.suspicion_score) == 15
        assert user.suspicion_level == SuspicionLevel.NORMAL

        await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.TAP_RATE_EXCEEDED,
            severity=Severity.MEDIUM,
        )
        await session.commit()
        assert int(user.suspicion_score) == 30
        assert user.suspicion_level == SuspicionLevel.WATCH

    async def test_info_event_adds_no_score(self, session: AsyncSession):
        user = await _create_user(session, 3)
        svc = AntiCheatService(session)

        result = await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.DUPLICATE_BATCH,
            severity=Severity.INFO,
        )
        await session.commit()

        assert result.score_delta == 0
        assert int(user.suspicion_score) == 0

    async def test_restriction_at_threshold(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 4)
        svc = AntiCheatService(session)

        # Дважды CRITICAL (60+60=120) -> BANNED.
        for _ in range(2):
            await svc.record_event(
                user_id=user.id,
                event_type=AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA,
                severity=Severity.CRITICAL,
            )
            await session.commit()

        assert int(user.suspicion_score) >= settings.ANTICHEAT_BANNED_SCORE
        assert user.suspicion_level == SuspicionLevel.BANNED
        assert user.is_restricted is True
        assert user.restricted_reason is not None

    async def test_unknown_event_type_rejected(self, session: AsyncSession):
        user = await _create_user(session, 5)
        svc = AntiCheatService(session)
        with pytest.raises(ValidationFailed):
            await svc.record_event(
                user_id=user.id, event_type="HACKED", severity=Severity.LOW
            )
        await session.rollback()

    async def test_unknown_severity_rejected(self, session: AsyncSession):
        user = await _create_user(session, 6)
        svc = AntiCheatService(session)
        with pytest.raises(ValidationFailed):
            await svc.record_event(
                user_id=user.id,
                event_type=AntiCheatEventType.RATE_LIMIT_HIT,
                severity="LETHAL",
            )
        await session.rollback()

    async def test_event_without_user(self, session: AsyncSession):
        svc = AntiCheatService(session)
        result = await svc.record_event(
            user_id=None,
            event_type=AntiCheatEventType.AUTH_FAILURE,
            severity=Severity.MEDIUM,
            ip_address="5.6.7.8",
        )
        await session.commit()
        assert result.total_score == 0
        event = await session.get(AntiCheatEvent, result.event_id)
        assert event.user_id is None

    async def test_unknown_user_rejected(self, session: AsyncSession):
        svc = AntiCheatService(session)
        with pytest.raises(NotFound):
            await svc.record_event(
                user_id=999_999,
                event_type=AntiCheatEventType.RATE_LIMIT_HIT,
            )
        await session.rollback()


class TestDecay:
    async def _backdate_last_event(
        self, session: AsyncSession, user_id: int, hours: int
    ) -> None:
        """Сдвигает created_at последнего события назад (имитация прошедшего
        времени): БД ставит created_at сама, поэтому меняем его явно."""
        from sqlalchemy import update as sa_update

        event = (
            await session.execute(
                select(AntiCheatEvent)
                .where(AntiCheatEvent.user_id == user_id)
                .order_by(AntiCheatEvent.id.desc())
                .limit(1)
            )
        ).scalar_one()
        await session.execute(
            sa_update(AntiCheatEvent)
            .where(AntiCheatEvent.id == event.id)
            .values(created_at=utcnow() - timedelta(hours=hours))
        )
        await session.commit()

    async def test_decay_reduces_score(self, session: AsyncSession):
        settings = get_settings()
        user = await _create_user(session, 10)
        svc = AntiCheatService(session)

        await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.TAP_RATE_EXCEEDED,
            severity=Severity.HIGH,  # +30
        )
        await session.commit()
        assert int(user.suspicion_score) == 30

        # Событие 4 часа назад: счёт должен погаснуть.
        await self._backdate_last_event(session, user.id, hours=4)
        changed = await svc.decay_scores()
        await session.commit()

        score = await session.scalar(
            select(User.suspicion_score).where(User.id == user.id)
        )
        expected = max(
            0, 30 - settings.ANTICHEAT_DECAY_PER_HOUR * 4
        )
        assert changed >= 1
        assert int(score) == expected

    async def test_full_decay_returns_to_normal(self, session: AsyncSession):
        user = await _create_user(session, 11)
        svc = AntiCheatService(session)

        await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.SEQUENCE_OUT_OF_ORDER,
            severity=Severity.LOW,  # +5
        )
        await session.commit()
        await self._backdate_last_event(session, user.id, hours=100)

        await svc.decay_scores()
        await session.commit()

        score = await session.scalar(
            select(User.suspicion_score).where(User.id == user.id)
        )
        level = await session.scalar(
            select(User.suspicion_level).where(User.id == user.id)
        )
        assert int(score) == 0
        assert level == SuspicionLevel.NORMAL

    async def test_decay_leaves_clean_users_alone(self, session: AsyncSession):
        await _create_user(session, 12)
        svc = AntiCheatService(session)
        changed = await svc.decay_scores()
        assert changed == 0


class TestRestrictions:
    async def test_restrict_read_only(self, session: AsyncSession):
        user = await _create_user(session, 20)
        svc = AntiCheatService(session)

        restriction = await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_READ_ONLY,
            reason="мультиаккаунт",
            admin_tg_id=999,
        )
        await session.commit()

        assert restriction.lifted_at is None
        assert user.is_restricted is True
        assert user.restricted_reason == "мультиаккаунт"

    async def test_tap_limit_does_not_block_everything(
        self, session: AsyncSession
    ):
        user = await _create_user(session, 21)
        svc = AntiCheatService(session)

        await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_TAP_LIMIT,
            reason="подозрительная частота",
        )
        await session.commit()

        # TAP_LIMIT не блокирует чтение/игру целиком.
        await svc.ensure_can_play(user.id)

    async def test_full_ban_blocks_play(self, session: AsyncSession):
        user = await _create_user(session, 22)
        svc = AntiCheatService(session)

        await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_FULL_BAN,
            reason="накрутка",
            admin_tg_id=999,
        )
        await session.commit()
        user_id = user.id

        with pytest.raises(AntiCheatBlocked):
            await svc.ensure_can_play(user_id)
        # Событие зафиксировано — фиксируем его до отката.
        await session.commit()

        events = await session.scalar(
            select(func.count())
            .select_from(AntiCheatEvent)
            .where(
                AntiCheatEvent.user_id == user_id,
                AntiCheatEvent.event_type
                == AntiCheatEventType.RESTRICTED_USER_ACTION,
            )
        )
        assert events == 1, "Попытка игры под баном не записана"

    async def test_restrict_requires_reason(self, session: AsyncSession):
        user = await _create_user(session, 23)
        svc = AntiCheatService(session)
        with pytest.raises(ValidationFailed):
            await svc.restrict(
                user_id=user.id, restriction_type=RESTRICTION_READ_ONLY, reason=""
            )
        await session.rollback()

    async def test_unknown_restriction_type(self, session: AsyncSession):
        user = await _create_user(session, 24)
        svc = AntiCheatService(session)
        with pytest.raises(ValidationFailed):
            await svc.restrict(
                user_id=user.id, restriction_type="NUKE", reason="test"
            )
        await session.rollback()

    async def test_lift_restriction_unblocks(self, session: AsyncSession):
        user = await _create_user(session, 25)
        svc = AntiCheatService(session)

        restriction = await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_FULL_BAN,
            reason="временный бан",
        )
        await session.commit()
        user_id = user.id

        with pytest.raises(AntiCheatBlocked):
            await svc.ensure_can_play(user_id)

        await svc.lift_restriction(
            restriction_id=restriction.id, admin_tg_id=999
        )
        await session.commit()

        # Снятие не должно падать.
        await svc.ensure_can_play(user_id)

        refreshed = await session.get(User, user_id)
        assert refreshed.is_restricted is False

    async def test_lift_twice_rejected(self, session: AsyncSession):
        user = await _create_user(session, 26)
        svc = AntiCheatService(session)
        restriction = await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_READ_ONLY,
            reason="test",
        )
        await session.commit()

        await svc.lift_restriction(restriction_id=restriction.id, admin_tg_id=1)
        await session.commit()

        with pytest.raises(ValidationFailed):
            await svc.lift_restriction(restriction_id=restriction.id, admin_tg_id=1)
        await session.rollback()

    async def test_expired_restriction_ignored(self, session: AsyncSession):
        user = await _create_user(session, 27)
        svc = AntiCheatService(session)

        await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_FULL_BAN,
            reason="24 часа",
            expires_at=utcnow() - timedelta(minutes=1),
        )
        await session.commit()

        # Истёкшее ограничение не блокирует.
        await svc.ensure_can_play(user.id)

    async def test_stale_flag_cleared_when_restriction_expires(
        self, session: AsyncSession
    ):
        """Ограничение истекло, а флаг остался — проверка это исправляет."""
        from sqlalchemy import update as sa_update

        user = await _create_user(session, 29)
        svc = AntiCheatService(session)

        await svc.restrict(
            user_id=user.id,
            restriction_type=RESTRICTION_FULL_BAN,
            reason="временно",
            expires_at=utcnow() + timedelta(hours=1),
        )
        flag_before = user.is_restricted
        await session.commit()
        assert flag_before is True

        # Время прошло: переносим срок ограничения в прошлое.
        await session.execute(
            sa_update(UserRestriction)
            .where(UserRestriction.user_id == user.id)
            .values(expires_at=utcnow() - timedelta(minutes=1))
        )
        await session.commit()

        await svc.ensure_can_play(user.id)

        refreshed = await session.get(User, user.id)
        assert refreshed.is_restricted is False, "Устаревший флаг не снят"

    async def test_auto_restriction_at_banned_level(self, session: AsyncSession):
        user = await _create_user(session, 28)
        svc = AntiCheatService(session)

        result = await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA,
            severity=Severity.CRITICAL,
        )
        await svc.record_event(
            user_id=user.id,
            event_type=AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA,
            severity=Severity.CRITICAL,
        )
        await session.commit()

        assert result.restricted or user.is_restricted
        with pytest.raises(AntiCheatBlocked):
            await svc.ensure_can_play(user.id)
        await session.rollback()


class TestAuditLedger:
    async def test_consistent_ledger_passes(self, session: AsyncSession):
        user = await _create_user(session, 30)
        await EconomyService(session).credit(
            user_id=user.id,
            amount=1000,
            operation_type=OperationType.TAP_REWARD,
            source="test",
            idempotency_key="audit-1",
        )
        await session.commit()

        svc = AntiCheatService(session)
        assert await svc.audit_ledger(user.id) is True

        events = await session.scalar(
            select(func.count())
            .select_from(AntiCheatEvent)
            .where(
                AntiCheatEvent.event_type
                == AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA
            )
        )
        assert events == 0

    async def test_mismatched_ledger_flags_critical(self, session: AsyncSession):
        user = await _create_user(session, 31)
        await EconomyService(session).credit(
            user_id=user.id,
            amount=1000,
            operation_type=OperationType.TAP_REWARD,
            source="test",
            idempotency_key="audit-2",
        )
        await session.commit()

        # Ломаем инвариант напрямую (в проде такого пути нет — тест
        # моделирует рассинхрон, например после ручного вмешательства).
        user.balance = int(user.balance) + 500
        session.add(user)
        await session.commit()

        svc = AntiCheatService(session)
        assert await svc.audit_ledger(user.id) is False
        await session.commit()

        event = (
            await session.execute(
                select(AntiCheatEvent).where(
                    AntiCheatEvent.event_type
                    == AntiCheatEventType.IMPOSSIBLE_BALANCE_DELTA
                )
            )
        ).scalar_one()
        assert event.severity == Severity.CRITICAL


class TestTapIntegration:
    """Античит внутри игрового цикла (Tap Engine)."""

    async def _make_player(self, session: AsyncSession, tg_id: int) -> User:
        from app.database.models.base import utcnow as _utcnow

        user = User(
            tg_id=tg_id,
            referral_code=f"TPI{tg_id}",
            balance=0,
            energy=100_000,
            last_energy_at=_utcnow(),
            last_tap_at=_utcnow() - timedelta(seconds=3600),
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user

    async def test_restricted_player_cannot_tap(self, session: AsyncSession):
        from app.services.tap_service import TapService

        user = await self._make_player(session, 50)
        user_id = user.id
        svc = AntiCheatService(session)
        await svc.restrict(
            user_id=user_id,
            restriction_type=RESTRICTION_FULL_BAN,
            reason="накрутка",
        )
        await session.commit()

        with pytest.raises(AntiCheatBlocked):
            await TapService(session).process_batch(
                user_id=user_id, batch_id="b1", requested_taps=10,
            )
        # Событие о заблокированной попытке фиксируем до отката.
        await session.commit()

        events = await session.scalar(
            select(func.count())
            .select_from(AntiCheatEvent)
            .where(
                AntiCheatEvent.user_id == user_id,
                AntiCheatEvent.event_type
                == AntiCheatEventType.RESTRICTED_USER_ACTION,
            )
        )
        assert events == 1
        balance = await session.scalar(
            select(User.balance).where(User.id == user_id)
        )
        assert int(balance) == 0, "Заблокированный игрок получил деньги"

    async def test_oversized_batch_raises_event(self, session: AsyncSession):
        from app.services.tap_service import TapService

        user = await self._make_player(session, 51)
        user_id = user.id
        settings = get_settings()

        # Лимит частоты не мешаем: метка тапа давно в прошлом.
        result = await TapService(session).process_batch(
            user_id=user_id,
            batch_id="huge",
            requested_taps=settings.TAP_BATCH_MAX + 100,
        )
        await session.commit()
        assert result.accepted_taps == settings.TAP_BATCH_MAX

        event = (
            await session.execute(
                select(AntiCheatEvent).where(
                    AntiCheatEvent.user_id == user_id,
                    AntiCheatEvent.event_type
                    == AntiCheatEventType.BATCH_TOO_LARGE,
                )
            )
        ).scalar_one()
        assert event.score > 0

    async def test_rate_limited_batch_raises_event(self, session: AsyncSession):
        from app.services.tap_service import TapService

        user = await self._make_player(session, 52)
        user_id = user.id
        # Свежий тап: бюджет почти нулевой, пакет упрётся в rate-limit.
        from app.database.models.base import utcnow as _utcnow

        user.last_tap_at = _utcnow()
        session.add(user)
        await session.commit()

        result = await TapService(session).process_batch(
            user_id=user_id, batch_id="spam", requested_taps=500,
        )
        await session.commit()

        # Допустимо меньше запроса (burst) или полный отказ — событие есть.
        events = await session.scalar(
            select(func.count())
            .select_from(AntiCheatEvent)
            .where(
                AntiCheatEvent.user_id == user_id,
                AntiCheatEvent.event_type
                == AntiCheatEventType.TAP_RATE_EXCEEDED,
            )
        )
        assert events >= 1
        assert result.accepted_taps <= 500

    async def test_out_of_order_sequence_recorded(self, session: AsyncSession):
        from app.services.tap_service import TapService

        user = await self._make_player(session, 53)
        user_id = user.id
        tap_svc = TapService(session)

        await tap_svc.process_batch(
            user_id=user_id, batch_id="s1", requested_taps=1, sequence=100,
        )
        await session.commit()

        await tap_svc.process_batch(
            user_id=user_id, batch_id="s2", requested_taps=1, sequence=3,
        )
        await session.commit()

        events = await session.scalar(
            select(func.count())
            .select_from(AntiCheatEvent)
            .where(
                AntiCheatEvent.user_id == user_id,
                AntiCheatEvent.event_type
                == AntiCheatEventType.SEQUENCE_OUT_OF_ORDER,
            )
        )
        assert events == 1

    async def test_duplicate_batch_recorded_as_info(self, session: AsyncSession):
        from app.services.tap_service import TapService

        user = await self._make_player(session, 54)
        user_id = user.id
        tap_svc = TapService(session)

        await tap_svc.process_batch(
            user_id=user_id, batch_id="dup", requested_taps=5,
        )
        await session.commit()
        await tap_svc.process_batch(
            user_id=user_id, batch_id="dup", requested_taps=5,
        )
        await session.commit()

        event = (
            await session.execute(
                select(AntiCheatEvent).where(
                    AntiCheatEvent.user_id == user_id,
                    AntiCheatEvent.event_type == AntiCheatEventType.DUPLICATE_BATCH,
                )
            )
        ).scalar_one()
        assert event.severity == Severity.INFO
        # INFO не наказывает.
        score = await session.scalar(
            select(User.suspicion_score).where(User.id == user_id)
        )
        assert int(score) == 0


class TestConcurrency:
    async def test_concurrent_events_do_not_lose_score(
        self, session_factory: async_sessionmaker
    ) -> None:
        async with session_factory() as setup:
            user = await _create_user(setup, 40)
            user_id = user.id

        async def emit(i: int) -> None:
            async with session_factory() as s:
                await AntiCheatService(s).record_event(
                    user_id=user_id,
                    event_type=AntiCheatEventType.TAP_RATE_EXCEEDED,
                    severity=Severity.LOW,
                )
                await s.commit()

        await asyncio.gather(*(emit(i) for i in range(10)))

        async with session_factory() as s:
            score = int(
                await s.scalar(
                    select(User.suspicion_score).where(User.id == user_id)
                )
            )
            events = await s.scalar(
                select(func.count())
                .select_from(AntiCheatEvent)
                .where(AntiCheatEvent.user_id == user_id)
            )

        assert events == 10, "Часть событий потеряна"
        assert score == 10 * 5, f"Счёт {score} != 50 — часть баллов потеряна"
