"""Тесты Telegram-бота: регистрация через /start, рефералы, профиль, сборка."""

from __future__ import annotations

from datetime import UTC, datetime

from aiogram.client.session.base import BaseSession
from aiogram.filters import Command, CommandStart
from aiogram.types import Chat, Message, Update
from aiogram.types import User as TgUser
from app.bot.bot import create_bot_stack
from app.bot.handlers import (
    create_dispatcher,
    format_dats,
    help_text,
    process_profile,
    process_start,
    webapp_keyboard,
)
from app.database.models import ReferralRelationship, User
from sqlalchemy import func, select


async def _user_by_tg(session, tg_id: int) -> User:
    result = await session.execute(select(User).where(User.tg_id == tg_id))
    return result.scalars().one()


async def test_start_registers_new_user(session, settings):
    reply = await process_start(
        session, tg_id=5001, username="player", first_name="Игрок"
    )

    assert "Добро пожаловать" in reply.text
    assert format_dats(settings.START_BALANCE) in reply.text

    user = await _user_by_tg(session, 5001)
    assert user.referral_code
    assert user.balance == settings.START_BALANCE
    # Кнопка Mini App скрыта, пока URL не настроен.
    assert reply.keyboard is None


async def test_start_is_idempotent(session, settings):
    first = await process_start(session, tg_id=5002, first_name="A")
    second = await process_start(session, tg_id=5002, first_name="A")

    assert "Добро пожаловать" in first.text
    assert "С возвращением" in second.text

    count = await session.scalar(
        select(func.count()).select_from(User).where(User.tg_id == 5002)
    )
    assert count == 1


async def test_start_with_referral_code_pays_inviter(session, settings):
    await process_start(session, tg_id=5003, first_name="Inviter")
    inviter = await _user_by_tg(session, 5003)

    reply = await process_start(
        session,
        tg_id=5004,
        first_name="Friend",
        start_param=inviter.referral_code,
    )
    assert "Реферальный бонус" in reply.text

    await session.refresh(inviter)
    assert (
        inviter.balance
        == settings.START_BALANCE + settings.REFERRAL_BONUS_FIXED
    )

    link = (await session.execute(select(ReferralRelationship))).scalars().one()
    assert link.referrer_user_id == inviter.id


async def test_start_with_unknown_referral_code_still_registers(session):
    reply = await process_start(
        session, tg_id=5005, first_name="Friend", start_param="ZZZZZZZZ"
    )

    assert "Добро пожаловать" in reply.text
    user = await _user_by_tg(session, 5005)
    assert user.balance > 0
    links = (await session.execute(select(ReferralRelationship))).scalars().all()
    assert links == []


async def test_start_self_referral_is_ignored(session, settings):
    reply = await process_start(session, tg_id=5006, first_name="Solo")
    assert "Добро пожаловать" in reply.text
    user = await _user_by_tg(session, 5006)

    # Повторный /start со своим кодом: вход проходит, связь не создаётся.
    again = await process_start(
        session, tg_id=5006, start_param=user.referral_code
    )
    assert "С возвращением" in again.text

    links = (await session.execute(select(ReferralRelationship))).scalars().all()
    assert links == []
    await session.refresh(user)
    assert user.balance == settings.START_BALANCE


async def test_profile_shows_stats(session, settings):
    await process_start(session, tg_id=5007, username="pro", first_name="Pro")

    reply = await process_profile(session, tg_id=5007)
    assert "Профиль DataTap" in reply.text
    assert format_dats(settings.START_BALANCE) in reply.text
    assert "Нажатий: 0" in reply.text
    assert "Приглашено друзей: 0" in reply.text
    assert "Статус античита: NORMAL" in reply.text
    assert reply.keyboard is not None  # кнопка приглашения всегда есть


async def test_profile_for_unknown_user(session):
    reply = await process_profile(session, tg_id=5999)
    assert "не в игре" in reply.text


async def test_webapp_keyboard_appears_when_url_configured(settings):
    original = settings.MINI_APP_URL
    try:
        assert webapp_keyboard() is None  # по умолчанию URL не задан

        settings.MINI_APP_URL = "https://t.me/datatap_bot/app"
        keyboard = webapp_keyboard()
        assert keyboard is not None
        button = keyboard.inline_keyboard[0][0]
        assert button.web_app is not None
        assert button.web_app.url == "https://t.me/datatap_bot/app"
    finally:
        settings.MINI_APP_URL = original


async def test_help_text_lists_commands():
    text = help_text()
    for command in ("/start", "/profile", "/help"):
        assert command in text


async def test_dispatcher_registers_all_commands():
    dp = create_dispatcher()
    handlers = dp.message.handlers
    # /start, /help, /profile + подсказка на неизвестный текст.
    assert len(handlers) == 4
    assert isinstance(handlers[0].filters[0].callback, CommandStart)
    command_filters = [
        h.filters[0].callback
        for h in handlers[1:3]
        if isinstance(h.filters[0].callback, Command)
    ]
    assert len(command_filters) == 2
    commands = {c for f in command_filters for c in f.commands}
    assert commands == {"help", "profile"}


async def test_create_bot_stack_uses_configured_token(settings):
    bot, dp = create_bot_stack()
    try:
        assert bot.token == settings.BOT_TOKEN
        assert len(dp.message.handlers) == 4
    finally:
        await bot.session.close()


# ------------------------------------------------------------------- e2e
class FakeSession(BaseSession):
    """Сессия `Bot`, перехватывающая API-вызовы без сети."""

    def __init__(self) -> None:
        super().__init__()
        self.methods: list[object] = []

    async def close(self) -> None:  # pragma: no cover - совместимость
        return None

    async def stream_content(self, *args, **kwargs):  # pragma: no cover
        raise NotImplementedError

    async def make_request(self, bot, method, timeout=None):
        from aiogram.methods import SendMessage

        self.methods.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=1,
                date=datetime.now(UTC),
                chat=Chat(id=method.chat_id, type="private"),
                text=method.text,
            )
        raise AssertionError(f"неожиданный API-метод: {method!r}")


async def test_webhook_update_start_registers_user_and_replies(session, settings):
    """Полный путь: JSON обновления → диспетчер → /start → БД → ответ."""
    from aiogram import Bot
    from app.bot.bot import handle_webhook_update

    fake = FakeSession()
    bot = Bot(token=settings.BOT_TOKEN, session=fake)  # type: ignore[arg-type]
    dp = create_dispatcher()

    update_json = (
        Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=datetime.now(UTC),
                chat=Chat(id=5100, type="private"),
                from_user=TgUser(id=5100, is_bot=False, first_name="E2E"),
                text="/start",
            ),
        ).model_dump_json()
    ).encode()

    try:
        await handle_webhook_update(bot, dp, update_json)
    finally:
        await bot.session.close()

    user = await _user_by_tg(session, 5100)
    assert user.first_name == "E2E"

    from aiogram.methods import SendMessage

    sent = [m for m in fake.methods if isinstance(m, SendMessage)]
    assert len(sent) == 1
    assert "Добро пожаловать" in sent[0].text
    assert sent[0].chat_id == 5100


# --------------------------------------------------- интеграция с приложением
async def test_webhook_route_registered_and_protected_without_bot(
    settings, monkeypatch
):
    """Маршрут webhook появляется при настройке и требует запущенного бота."""
    import httpx
    from app.main import create_app

    monkeypatch.setattr(settings, "ENABLE_BOT", True)
    monkeypatch.setattr(
        settings, "BOT_WEBHOOK_URL", "https://example.com/hook"
    )
    app = create_app()
    # app.routes может содержать ленивые _IncludedRouter без атрибута path.
    paths = [getattr(route, "path", None) for route in app.routes]
    assert settings.BOT_WEBHOOK_PATH in paths

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        response = await client.post(
            settings.BOT_WEBHOOK_PATH, json={"update_id": 1}
        )
    # Бот в тестовом приложении не запущен — приёмник отвечает 503.
    assert response.status_code == 503


async def test_lifespan_starts_and_stops_workers(settings, monkeypatch):
    """Lifespan запускает воркеры и корректно останавливает их на выходе."""
    from app.main import create_app

    monkeypatch.setattr(settings, "WORKER_ENABLED", True)
    app = create_app()

    assert app.state.workers is None
    async with app.router.lifespan_context(app):
        runner = app.state.workers
        assert runner is not None
        assert runner.running
        assert app.state.notifier.running is False  # бот выключен
    assert app.state.workers is None


async def test_webhook_route_validates_secret_and_processes_update(
    settings, monkeypatch, session
):
    """Приёмник webhook: неверный секрет → 403, верный → обновление в БД."""
    import httpx
    from aiogram import Bot
    from aiogram.methods import SendMessage
    from app.main import create_app

    monkeypatch.setattr(settings, "ENABLE_BOT", True)
    monkeypatch.setattr(
        settings, "BOT_WEBHOOK_URL", "https://example.com/hook"
    )
    app = create_app()
    fake = FakeSession()
    app.state.webhook_secret = "s3cret-webhook"
    app.state.bot = Bot(token=settings.BOT_TOKEN, session=fake)  # type: ignore[arg-type]
    app.state.dispatcher = create_dispatcher()

    update = Update(
        update_id=2,
        message=Message(
            message_id=11,
            date=datetime.now(UTC),
            chat=Chat(id=5200, type="private"),
            from_user=TgUser(id=5200, is_bot=False, first_name="Hook"),
            text="/start",
        ),
    ).model_dump(mode="json")
    path = settings.BOT_WEBHOOK_PATH

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            # Без заголовка и с неверным секретом — 403.
            no_secret = await client.post(path, json=update)
            wrong = await client.post(
                path,
                json=update,
                headers={"x-telegram-bot-api-secret-token": "nope"},
            )
            assert no_secret.status_code == 403
            assert wrong.status_code == 403

            # Правильный секрет — обновление принято и обработано.
            ok = await client.post(
                path,
                json=update,
                headers={"x-telegram-bot-api-secret-token": "s3cret-webhook"},
            )
    finally:
        await app.state.bot.session.close()

    assert ok.status_code == 200
    assert ok.json() == {"ok": True}

    user = await _user_by_tg(session, 5200)
    assert user.first_name == "Hook"
    sent = [m for m in fake.methods if isinstance(m, SendMessage)]
    assert len(sent) == 1
    assert "Добро пожаловать" in sent[0].text
