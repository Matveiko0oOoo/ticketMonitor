from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from app.config import get_settings
from app.database import get_monitor_stats
from app.handlers.common import IsAdmin

logger = logging.getLogger(__name__)
router = Router()
settings = get_settings()


class BroadcastFSM(StatesGroup):
    waiting_for_text = State()


@router.message(Command("admin_text"), IsAdmin())
async def cmd_admin_text(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id if message.from_user else 0
    if user_id != settings.admin_id:
        await message.answer(
            "\u26A0\uFE0F Команда доступна только главному администратору.",
            parse_mode="HTML",
        )
        return

    await state.set_state(BroadcastFSM.waiting_for_text)
    await message.answer(
        "\u2709\uFE0F Введите текст для рассылки всем пользователям.\n"
        "Поддерживается HTML-разметка.\n"
        "Чтобы отменить рассылку, отправьте /cancel.",
        parse_mode="HTML",
    )


@router.message(BroadcastFSM.waiting_for_text, F.text)
async def cb_broadcast_text(message: Message, state: FSMContext, bot: Bot) -> None:
    admin_text = message.text or ""
    await state.clear()

    users = settings.user_ids_list
    if not users:
        await message.answer(
            "\u26A0\uFE0F Список пользователей пуст. "
            "Укажите USER_IDS в .env.",
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"\u25B6\uFE0F Начинаю рассылку <b>{len(users)}</b> пользователям...",
        parse_mode="HTML",
    )

    prefix = "\u203C\uFE0F <b>Сообщение от администратора:</b>\n\n"
    full_text = prefix + admin_text
    sent = 0
    failed = 0

    for uid in users:
        try:
            await bot.send_message(
                chat_id=uid,
                text=full_text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            sent += 1
        except Exception as exc:
            logger.warning("Broadcast failed for user %d: %s", uid, exc)
            failed += 1

        await asyncio.sleep(0.05)

    await message.answer(
        f"\u2705 <b>Рассылка завершена.</b>\n"
        f"\u2705 Отправлено: <b>{sent}</b>\n"
        f"\u274C Ошибок: <b>{failed}</b>",
        parse_mode="HTML",
    )

    logger.info("Broadcast finished: sent=%d, failed=%d", sent, failed)


@router.message(BroadcastFSM.waiting_for_text, Command("cancel"))
async def cb_broadcast_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "\u274C Рассылка отменена.",
        parse_mode="HTML",
    )


# ---------------------------------------------------------------------------
# /stats
# ---------------------------------------------------------------------------

@router.message(Command("stats"), IsAdmin())
async def cmd_stats(message: Message) -> None:
    """Show system statistics for the admin."""
    stats = await get_monitor_stats()
    text = (
        "\U0001F4CA <b>Статистика системы</b>\n\n"
        f"\U0001F7E2 Активных мониторингов: <b>{stats['active_monitors']}</b>\n"
        f"\U0001F464 Пользователей в поиске: <b>{stats['active_users']}</b>"
    )
    await message.answer(text, parse_mode="HTML")
