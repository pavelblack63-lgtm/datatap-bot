"""Обработчики Telegram-бота DataTap 2.0.

Бизнес-логика отделена от aiogram-объектов: `process_*` принимают
`AsyncSession` и простые значения, возвращают `BotReply` — это позволяет
тестировать регистрацию/рефералы без сети. Обёртки `cmd_*` открывают
сессию через `session_scope()` и отвечают через `Message.answer`.
"""

from __future__ import annotations

from dataclasses import dataclass

from aiogram import Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from app.core.config import get_settings
from app.core.dats import format_dats
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.database.session import session_scope
from app.services.referral_service import ReferralService
from app.services.user_service import UserService

logger = get_logger(__name__)


@dataclass(frozen=True)
class BotReply:
    """Текст ответа и (опционально) клавиатура."""

    text: str
    keyboard: InlineKeyboardMarkup | None = None


def webapp_keyboard() -> InlineKeyboardMarkup | None:
    """Кнопка «Играть» с ссылкой на Mini App; None, если URL не настроен."""
    url = get_settings().MINI_APP_URL
    if not url:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎮 Играть", web_app=WebAppInfo(url=url))]
        ]
    )


def referral_keyboard(code: str) -> InlineKeyboardMarkup:
    """Кнопка «Поделиться» — открывает Telegram с готовым текстом приглашения."""
    settings = get_settings()
    bot_username = settings.BOT_TOKEN.split(":", 1)[0] if settings.BOT_TOKEN else ""
    link = f"https://t.me/{bot_username}?start={code}" if bot_username else code
    text = "Приходи в DataTap! Мой реферальный код: " + link
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="👋 Пригласить друга", switch_inline_query=text
                )
            ]
        ]
    )


# --------------------------------------------------------------- бизнес-логика
async def process_start(
    session,
    *,
    tg_id: int,
    username: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    language_code: str | None = None,
    start_param: str | None = None,
) -> BotReply:
    """Регистрирует игрока (идемпотентно) и привязывает реферала по коду."""
    service = UserService(session)
    result = await service.register(
        tg_id=tg_id,
        username=username,
        first_name=first_name,
        last_name=last_name,
        language_code=language_code,
    )
    user = result.user

    linked = False
    if start_param:
        # Конфликт связей не ломает вход: привязка в savepoint.
        linked = await ReferralService(session).try_link(
            user=user, referral_code=start_param, source="bot_start"
        )

    if result.created:
        text = (
            "👋 Добро пожаловать в DataTap!\n\n"
            f"Стартовый баланс: {format_dats(user.balance)} DATS\n"
            "Тапай кластер, копи энергию, покупай апгрейды и получай "
            "пассивный доход."
        )
    else:
        text = (
            "👋 С возвращением в DataTap!\n\n"
            f"Баланс: {format_dats(user.balance)} DATS\n"
            "Энергия восстанавливается сама — заходи чаще."
        )
    if linked:
        text += "\n\n🎁 Реферальный бонус пригласившему начислен."

    return BotReply(text=text, keyboard=webapp_keyboard())


async def process_profile(session, *, tg_id: int) -> BotReply:
    """Профиль: баланс, статистика, реферальный код."""
    user = await UserService(session).get_by_tg_id(tg_id)
    if user is None:
        return BotReply(
            text="Вы ещё не в игре. Нажмите /start, чтобы зарегистрироваться."
        )

    stats = await ReferralService(session).get_referral_stats(user.id)
    level = user.suspicion_level or "NORMAL"
    lines = [
        "👤 Профиль DataTap",
        f"Ник: @{user.username or user.first_name or user.tg_id}",
        f"Баланс: {format_dats(user.balance)} DATS",
        f"Заработано всего: {format_dats(user.total_earned)} DATS",
        f"Потрачено: {format_dats(user.total_spent)} DATS",
        f"Нажатий: {user.tap_count}",
        f"Сила тапа: {user.tap_power}",
        f"Пассивный доход: {format_dats(user.passive_income_rate)} DATS/мин",
        f"Приглашено друзей: {stats['referred_count']}",
        f"Наград за рефералов: {format_dats(stats['earned_total'])} DATS",
        f"Ваш код: {user.referral_code}",
        f"Статус античита: {level}",
    ]
    if user.is_restricted and user.restricted_reason:
        lines.append(f"⚠️ Ограничение: {user.restricted_reason}")

    return BotReply(text="\n".join(lines), keyboard=referral_keyboard(user.referral_code))


def help_text() -> str:
    return (
        "ℹ️ Команды бота:\n"
        "/start — войти в игру (с реферальным кодом: /start КОД)\n"
        "/profile — баланс, статистика и реферальный код\n"
        "/help — эта справка\n\n"
        "Игра открывается кнопкой в Mini App."
    )


# --------------------------------------------------------------- aiogram-обёртки
async def cmd_start(message: Message) -> None:
    """`/start [реферальный код]` — регистрация и привязка пригласившего."""
    parts = (message.text or "").split(maxsplit=1)
    start_param = parts[1].strip() if len(parts) > 1 else None
    sender = message.from_user
    if sender is None:
        return
    try:
        async with session_scope() as session:
            reply = await process_start(
                session,
                tg_id=sender.id,
                username=sender.username,
                first_name=sender.first_name,
                last_name=sender.last_name,
                language_code=sender.language_code,
                start_param=start_param,
            )
        await message.answer(reply.text, reply_markup=reply.keyboard)
    except AppError as exc:
        logger.warning("Ошибка /start tg_id=%s: %s", sender.id, exc.message)
        await message.answer(f"⚠️ {exc.message}")
    except Exception:
        logger.exception("Сбой обработки /start tg_id=%s", sender.id)
        await message.answer("⚠️ Внутренняя ошибка. Попробуйте позже.")


async def cmd_profile(message: Message) -> None:
    sender = message.from_user
    if sender is None:
        return
    try:
        async with session_scope() as session:
            reply = await process_profile(session, tg_id=sender.id)
        await message.answer(reply.text, reply_markup=reply.keyboard)
    except Exception:
        logger.exception("Сбой обработки /profile tg_id=%s", sender.id)
        await message.answer("⚠️ Внутренняя ошибка. Попробуйте позже.")


async def cmd_help(message: Message) -> None:
    await message.answer(help_text(), reply_markup=webapp_keyboard())


async def cmd_unknown(message: Message) -> None:
    """Любой текст без команды — подсказка (бот отвечает только в личке)."""
    if message.chat.type != "private":
        return
    await message.answer(
        "Не понял команду. Нажмите /help, чтобы увидеть список.",
        reply_markup=webapp_keyboard(),
    )


def create_dispatcher() -> Dispatcher:
    """Собирает диспетчер со всеми командами бота."""
    dp = Dispatcher()
    dp.message.register(cmd_start, CommandStart())
    dp.message.register(cmd_help, Command("help"))
    dp.message.register(cmd_profile, Command("profile"))
    # Без фильтра — но только текстовые сообщения без слэш-команд:
    dp.message.register(cmd_unknown, F.text, ~Command(commands=["start", "help", "profile"]))
    return dp


__all__ = [
    "BotReply",
    "cmd_help",
    "cmd_profile",
    "cmd_start",
    "cmd_unknown",
    "create_dispatcher",
    "format_dats",
    "help_text",
    "process_profile",
    "process_start",
    "webapp_keyboard",
]
