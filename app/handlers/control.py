"""
Control command handlers: /status and /stop.

All listings are filtered by the caller's user_id so each user
only sees their own monitoring tasks.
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

import datetime

from app.calendar_widget import build_main_menu_markup
from app.config import get_settings
from app.handlers.common import CancelMonitorCallback, IsAllowedUser
from app.monitor import (
    cancel_monitor_by_id,
    stop_all_drop_tasks,
    stop_all_drop_tasks_for_user,
    stop_all_tasks,
    stop_all_tasks_for_user,
    stop_drop_monitor_task,
    stop_monitor_task,
)
from app.storage import drop_task_storage, task_storage
from app.utils.date_calc import next_month_name_ru

logger = logging.getLogger(__name__)
router = Router()
settings = get_settings()


# ---------------------------------------------------------------------------
# /info
# ---------------------------------------------------------------------------

INFO_TEXT = (
    "\U0001F539 <b>Инструкция по использованию бота</b>\n\n"
    "Данный бот предназначен для автоматизированного поиска и мониторинга "
    "билетов в театры Минска. Система работает в фоновом режиме, регулярно "
    "опрашивая билетные платформы, и мгновенно присылает уведомление, "
    "как только появляются свободные места или открываются новые продажи.\n\n"
    "Бот поддерживает два основных сценария работы:\n\n"
    "<b>Сценарий 1: Отслеживание билетов на конкретный спектакль</b>\n"
    "Используется, когда афиша на нужный месяц уже опубликована, но билеты "
    "на конкретную постановку распроданы (или их осталось мало), и вы хотите "
    "поймать момент, когда кто-то сдаст билет или театр добавит новые места.\n\n"
    "<b>Как запустить:</b>\n\n"
    "1. Отправьте команду /start или откройте главное меню.\n"
    "2. Выберите нужный театр из предложенного списка.\n"
    "3. Выберите месяц. Бот строго отфильтрует афишу и покажет спектакли "
    "только выбранного месяца.\n"
    "4. Выберите конкретный спектакль из списка.\n"
    "5. Бот запустит фоновую задачу и начнет проверять наличие мест.\n\n"
    "Как только билеты появятся, вы получите уведомление с указанием "
    "количества свободных мест, диапазона цен и прямой ссылкой на покупку. "
    "После отправки уведомления мониторинг этого спектакля автоматически "
    "останавливается.\n\n"
    "<b>Сценарий 2: Мониторинг старта продаж (Drop Monitoring)</b>\n"
    "Используется, когда театр еще не опубликовал афишу на следующий месяц, "
    "и вы хотите узнать об открытии продаж самым первым, чтобы успеть "
    "купить лучшие места.\n\n"
    "<b>Как запустить:</b>\n\n"
    "1. Отправьте команду /dropMonitoring.\n"
    "2. Выберите театр, за которым хотите следить.\n"
    "3. Бот самостоятельно проанализирует текущую афишу сайта, определит, "
    "какой месяц доступен последним, и автоматически вычислит следующий "
    "календарный месяц.\n"
    "4. Запустится фоновая задача, которая будет периодически проверять "
    "сайт театра.\n"
    "5. Как только на сайте появится хотя бы одно мероприятие на целевой "
    "месяц с открытой продажей билетов, бот пришлет уведомление об "
    "открытии продаж и завершит задачу.\n\n"
    "\U0001F4CB <b>Основные команды</b>\n\n"
    "/start — Главное меню и выбор театра для точечного поиска билетов.\n"
    "/dropMonitoring — Запуск умного мониторинга старта продаж на новые "
    "месяцы.\n"
    "/status — Просмотр списка ваших активных задач (какие спектакли или "
    "месяцы сейчас отслеживаются).\n"
    "/stop — Остановка активных задач мониторинга (можно остановить все "
    "сразу или выбрать конкретную).\n"
    "/info — Инструкция пользователя\n\n"
    "\u2699\uFE0F <b>Технические особенности</b>\n\n"
    "Бот работает асинхронно: вы можете запустить сразу несколько задач "
    "на разные спектакли и театры одновременно.\n\n"
    "Проверки осуществляются с безопасным интервалом (обычно раз в "
    "несколько минут), чтобы не создавать излишнюю нагрузку на серверы "
    "театров.\n\n"
    "Система умеет обходить современные защиты от ботов (например, "
    "проверку Anubis) и работает напрямую со скрытыми API билетных систем "
    "(таких как tce.by), что гарантирует максимальную скорость получения "
    "информации."
)


@router.message(Command("info"), IsAllowedUser())
async def cmd_info(message: Message) -> None:
    user_id = message.from_user.id if message.from_user else 0
    is_admin = user_id == settings.admin_id

    extra = ""
    if is_admin:
        extra = (
            "/admin_text — Рассылка сообщения всем пользователям\n"
            "/stats — Статистика системы\n"
        )

    text = INFO_TEXT + (
        "\n\n" + extra if extra else ""
    )
    await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)


# ---------------------------------------------------------------------------
# /status
# ---------------------------------------------------------------------------

@router.message(Command("status"), IsAllowedUser())
async def cmd_status(message: Message) -> None:
    """List active monitoring tasks for the calling user."""
    user_id = message.from_user.id if message.from_user else 0
    tasks = task_storage.list_active_for_user(user_id)
    drop_tasks = drop_task_storage.list_active_for_user(user_id)

    if not tasks and not drop_tasks:
        await message.answer(
            "Активных задач нет.",
            parse_mode="HTML",
        )
        await _show_main_menu(message)
        return

    if tasks:
        await message.answer("<b>Активные задачи мониторинга билетов:</b>", parse_mode="HTML")
        for t in tasks:
            notified_mark = " [уведомлено]" if t.notified else ""
            text = (
                f"<b>{t.show.title}</b>\n"
                f"{t.show.theatre_name}\n"
                f"{t.show.date_str} {t.show.time_str}\n"
                f"ID: <code>{t.task_id}</code>{notified_mark}"
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="❌ Отменить",
                    callback_data=CancelMonitorCallback(
                        monitor_id=t.monitor_id, monitor_type="seat",
                    ).pack(),
                )
            ]])
            await message.answer(text, reply_markup=kb, parse_mode="HTML")

    if drop_tasks:
        await message.answer("<b>Активные задачи отслеживания продаж:</b>", parse_mode="HTML")
        for t in drop_tasks:
            month_name = next_month_name_ru(t.target_month)
            text = (
                f"{t.theatre_name}\n"
                f"Цель: {month_name} {t.target_year}\n"
                f"ID: <code>{t.task_id}</code>"
            )
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="❌ Отменить",
                    callback_data=CancelMonitorCallback(
                        monitor_id=t.monitor_id, monitor_type="drop",
                    ).pack(),
                )
            ]])
            await message.answer(text, reply_markup=kb, parse_mode="HTML")

    await _show_main_menu(message)


# ---------------------------------------------------------------------------
# /stop
# ---------------------------------------------------------------------------

@router.message(Command("stop"), IsAllowedUser())
async def cmd_stop(message: Message) -> None:
    """Show stop options: stop all or pick a specific task (user-scoped)."""
    user_id = message.from_user.id if message.from_user else 0
    tasks = task_storage.list_active_for_user(user_id)
    drop_tasks = drop_task_storage.list_active_for_user(user_id)

    if not tasks and not drop_tasks:
        await message.answer("Нет активных задач для остановки.", parse_mode="HTML")
        await _show_main_menu(message)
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
    buttons.append(
        [InlineKeyboardButton(text="◀ На главную", callback_data="main:back")]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(
        f"Активных задач: <b>{total}</b>. Выберите действие:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "stopall", IsAllowedUser())
async def cb_stop_all(callback: CallbackQuery) -> None:
    await callback.answer()
    user_id = callback.from_user.id
    count1 = await stop_all_tasks_for_user(user_id)
    count2 = await stop_all_drop_tasks_for_user(user_id)
    total = count1 + count2
    await callback.message.edit_text(
        f"Остановлено задач: <b>{total}</b>.",
        parse_mode="HTML",
    )
    logger.info(
        "All %d tasks stopped by user %d.", total, user_id,
    )


@router.callback_query(F.data.startswith("stoptask:"), IsAllowedUser())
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


@router.callback_query(F.data.startswith("stopdrop:"), IsAllowedUser())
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


# ---------------------------------------------------------------------------
# Cancel monitor inline button handler (from /status)
# ---------------------------------------------------------------------------

@router.callback_query(CancelMonitorCallback.filter(), IsAllowedUser())
async def cb_cancel_monitor(callback: CallbackQuery) -> None:
    """Handle the cancel button pressed from a /status task card."""
    data = CancelMonitorCallback.unpack(callback.data)
    success = await cancel_monitor_by_id(data.monitor_id, data.monitor_type)

    if success:
        await callback.answer("✅ Мониторинг отменён!")
        await callback.message.edit_text(
            "<s>❌ Мониторинг отменён</s>",
            parse_mode="HTML",
        )
    else:
        await callback.answer("❌ Задача не найдена", show_alert=True)
        await callback.message.edit_text(
            "Задача не найдена (возможно, уже отменена).",
            parse_mode="HTML",
        )


# ---------------------------------------------------------------------------
# Показать главное меню (для /status, /stop)
# ---------------------------------------------------------------------------

MAIN_MENU_TEXT = (
    "<b>Система мониторинга билетов</b>\n\n"
    "Бот отслеживает наличие билетов в театры и уведомляет при их появлении."
)


def _build_main_keyboard() -> InlineKeyboardMarkup:
    today = datetime.date.today()
    return build_main_menu_markup(today.year, today.month)


async def _show_main_menu(message: Message) -> None:
    await message.answer(MAIN_MENU_TEXT, reply_markup=_build_main_keyboard(), parse_mode="HTML")
