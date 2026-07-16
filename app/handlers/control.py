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
from app.monitor import (
    stop_all_drop_tasks,
    stop_all_tasks,
    stop_drop_monitor_task,
    stop_monitor_task,
)
from app.storage import drop_task_storage, task_storage
from app.utils.date_calc import next_month_name_ru

logger = logging.getLogger(__name__)
router = Router()


# ---------------------------------------------------------------------------
# /status
# ---------------------------------------------------------------------------

@router.message(Command("status"), IsAdmin())
async def cmd_status(message: Message) -> None:
    """List all active monitoring tasks."""
    tasks = task_storage.list_active()
    drop_tasks = drop_task_storage.list_active()

    lines: list[str] = []

    if tasks:
        lines.append("<b>Активные задачи мониторинга билетов:</b>\n")
        for t in tasks:
            notified_mark = " [уведомлено]" if t.notified else ""
            lines.append(
                f"• <code>{t.task_id}</code>{notified_mark}\n"
                f"  {t.show.theatre_name}\n"
                f"  <b>{t.show.title}</b>\n"
                f"  {t.show.date_str} {t.show.time_str}"
            )

    if drop_tasks:
        if lines:
            lines.append("")
        lines.append("<b>Активные задачи отслеживания продаж:</b>\n")
        for t in drop_tasks:
            month_name = next_month_name_ru(t.target_month)
            lines.append(
                f"• <code>{t.task_id}</code>\n"
                f"  {t.theatre_name}\n"
                f"  Цель: {month_name} {t.target_year}"
            )

    if not lines:
        await message.answer(
            "Активных задач нет.",
            parse_mode="HTML",
        )
        return

    await message.answer("\n\n".join(lines), parse_mode="HTML")


# ---------------------------------------------------------------------------
# /stop
# ---------------------------------------------------------------------------

@router.message(Command("stop"), IsAdmin())
async def cmd_stop(message: Message) -> None:
    """Show stop options: stop all or pick a specific task."""
    tasks = task_storage.list_active()
    drop_tasks = drop_task_storage.list_active()

    if not tasks and not drop_tasks:
        await message.answer("Нет активных задач для остановки.", parse_mode="HTML")
        return

    buttons: list[list[InlineKeyboardButton]] = []
    has_any = bool(tasks) or bool(drop_tasks)

    if has_any:
        buttons.append(
            [InlineKeyboardButton(text="⛔ Остановить все задачи", callback_data="stopall")]
        )

    for t in tasks[:20]:
        short_title = t.show.title[:30]
        label = f"✕ {short_title} ({t.show.date_str})"
        buttons.append(
            [InlineKeyboardButton(text=label, callback_data=f"stoptask:{t.task_id}")]
        )

    for t in drop_tasks[:10]:
        month_name = next_month_name_ru(t.target_month)
        label = f"✕ Drop: {t.theatre_name} ({month_name})"
        buttons.append(
            [InlineKeyboardButton(
                text=label, callback_data=f"stopdrop:{t.task_id}",
            )]
        )

    total = len(tasks) + len(drop_tasks)
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(
        f"Активных задач: <b>{total}</b>. Выберите действие:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "stopall", IsAdmin())
async def cb_stop_all(callback: CallbackQuery) -> None:
    await callback.answer()
    count1 = await stop_all_tasks()
    count2 = await stop_all_drop_tasks()
    total = count1 + count2
    await callback.message.edit_text(
        f"Остановлено задач: <b>{total}</b>.",
        parse_mode="HTML",
    )
    logger.info(
        "All %d tasks stopped by user %d.", total, callback.from_user.id,
    )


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
        logger.info("Task %s stopped by user %d.", task_id, callback.from_user.id)
    else:
        await callback.message.edit_text(
            f"Задача <code>{task_id}</code> не найдена (возможно, уже остановлена).",
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("stopdrop:"), IsAdmin())
async def cb_stop_drop_task(callback: CallbackQuery) -> None:
    await callback.answer()
    task_id = callback.data.split(":", 1)[1]
    task = drop_task_storage.get(task_id)
    title = task.theatre_name if task else task_id

    success = await stop_drop_monitor_task(task_id)
    if success:
        await callback.message.edit_text(
            f"Задача отслеживания продаж остановлена: <b>{title}</b>\n"
            f"ID: <code>{task_id}</code>",
            parse_mode="HTML",
        )
        logger.info(
            "Drop task %s stopped by user %d.", task_id, callback.from_user.id,
        )
    else:
        await callback.message.edit_text(
            f"Задача <code>{task_id}</code> не найдена (возможно, уже завершена).",
            parse_mode="HTML",
        )
