"""
Control command handlers: /status and /stop.
"""
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.handlers.common import IsAdmin
from app.monitor import stop_all_tasks, stop_monitor_task
from app.storage import task_storage

logger = logging.getLogger(__name__)
router = Router()


# ---------------------------------------------------------------------------
# /status
# ---------------------------------------------------------------------------

@router.message(Command("status"), IsAdmin())
async def cmd_status(message: Message) -> None:
    """List all active monitoring tasks."""
    tasks = task_storage.list_active()

    if not tasks:
        await message.answer(
            "Активных задач мониторинга нет.",
            parse_mode="HTML",
        )
        return

    lines = ["<b>Активные задачи мониторинга:</b>\n"]
    for t in tasks:
        notified_mark = " [уведомлено]" if t.notified else ""
        lines.append(
            f"• <code>{t.task_id}</code>{notified_mark}\n"
            f"  {t.show.theatre_name}\n"
            f"  <b>{t.show.title}</b>\n"
            f"  {t.show.date_str} {t.show.time_str}"
        )

    await message.answer("\n\n".join(lines), parse_mode="HTML")


# ---------------------------------------------------------------------------
# /stop
# ---------------------------------------------------------------------------

@router.message(Command("stop"), IsAdmin())
async def cmd_stop(message: Message) -> None:
    """Show stop options: stop all or pick a specific task."""
    tasks = task_storage.list_active()

    if not tasks:
        await message.answer("Нет активных задач для остановки.", parse_mode="HTML")
        return

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="⛔ Остановить все задачи", callback_data="stopall")]
    ]
    for t in tasks[:20]:  # Cap to avoid oversized keyboards
        short_title = t.show.title[:30]
        label = f"✕ {short_title} ({t.show.date_str})"
        buttons.append(
            [InlineKeyboardButton(text=label, callback_data=f"stoptask:{t.task_id}")]
        )

    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(
        f"Активных задач: <b>{len(tasks)}</b>. Выберите действие:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "stopall", IsAdmin())
async def cb_stop_all(callback: CallbackQuery) -> None:
    await callback.answer()
    count = await stop_all_tasks()
    await callback.message.edit_text(
        f"Остановлено задач: <b>{count}</b>.",
        parse_mode="HTML",
    )
    logger.info("All %d monitoring tasks stopped by user %d.", count, callback.from_user.id)


@router.callback_query(F.data.startswith("stoptask:"), IsAdmin())
async def cb_stop_task(callback: CallbackQuery) -> None:
    await callback.answer()
    task_id = callback.data.split(":", 1)[1]
    task = task_storage.get(task_id)
    title = task.show.title if task else task_id

    success = await stop_monitor_task(task_id)
    if success:
        await callback.message.edit_text(
            f"Задача остановлена: <b>{title}</b>\n"
            f"ID: <code>{task_id}</code>",
            parse_mode="HTML",
        )
        logger.info(
            "Task %s stopped by user %d.", task_id, callback.from_user.id
        )
    else:
        await callback.message.edit_text(
            f"Задача <code>{task_id}</code> не найдена (возможно, уже остановлена).",
            parse_mode="HTML",
        )
