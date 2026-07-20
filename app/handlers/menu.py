"""
Main menu flow handlers:
  /start → theatre selection → month selection → mode selection → (optional) show selection.

All inline keyboard callbacks follow a strict prefix scheme to avoid collisions:
  theatre:{key}
  month:{YYYY-MM}
  mode:{single|all}
  show:{event_id}
"""
from __future__ import annotations

import datetime
import logging
from typing import List

import aiohttp
from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import get_settings
from app.calendar_widget import build_main_menu_markup
from app.handlers.common import (
    CalendarNavCallback,
    CancelMonitorCallback,
    DropMonitorFSM,
    IsAllowedUser,
    MonitorFSM,
)
from app.monitor import start_monitor_task
from app.parser import THEATRES, ShowInfo, fetch_afisha
from app.parsers import newtheatre as newtheatre_parser
from app.parsers import bgmteatr as bgmteatr_parser
from app.parsers import kupalauski as kupalauski_parser
from app.parsers import beltuz as beltuz_parser
from app.parsers import rustheatre as rustheatre_parser
from app.parsers import musicaltheatre as musicaltheatre_parser
from app.parsers import puppetminsk as puppetminsk_parser
from bs4 import BeautifulSoup
from app.storage import drop_task_storage, task_storage
from app.utils.date_calc import next_month_name_ru

logger = logging.getLogger(__name__)
router = Router()
settings = get_settings()

# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------

WELCOME_TEXT = (
    "<b>Система мониторинга билетов</b>\n\n"
    "Бот отслеживает наличие билетов в театры и уведомляет при их появлении."
)

ACCESS_DENIED_TEXT = (
    "<b>Доступ запрещён.</b>\n"
    "Данный бот предназначен для авторизованных пользователей."
)


def _build_main_keyboard() -> InlineKeyboardMarkup:
    today = datetime.date.today()
    return build_main_menu_markup(today.year, today.month)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    """Entry point: show welcome and verify access."""
    user_id = message.from_user.id if message.from_user else 0

    if user_id not in settings.all_allowed_ids:
        await message.answer(ACCESS_DENIED_TEXT, parse_mode="HTML")
        logger.warning("Unauthorised access attempt from user_id=%d", user_id)
        return

    await state.clear()
    await message.answer(WELCOME_TEXT, reply_markup=_build_main_keyboard(), parse_mode="HTML")


async def _show_theatre_menu(message: Message, state: FSMContext) -> None:
    buttons = [
        [InlineKeyboardButton(text=THEATRES[key]["display_name"], callback_data=f"theatre:{key}")]
        for key in THEATRES
    ]
    buttons.append(
        [InlineKeyboardButton(text="◀ На главную", callback_data="main:back")]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer("Выберите театр:", reply_markup=kb, parse_mode="HTML")
    await state.set_state(MonitorFSM.choose_theatre)


async def _show_drop_theatre_menu(message: Message, state: FSMContext) -> None:
    buttons = [
        [InlineKeyboardButton(
            text=THEATRES[key]["display_name"],
            callback_data=f"drop_theatre:{key}",
        )]
        for key in THEATRES
    ]
    buttons.append(
        [InlineKeyboardButton(text="◀ На главную", callback_data="main:back")]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(
        "Выберите театр для отслеживания старта продаж:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await state.set_state(DropMonitorFSM.choose_theatre)


# ---------------------------------------------------------------------------
# Main-action callback handlers
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "main:monitor", IsAllowedUser())
async def cb_main_monitor(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await _show_theatre_menu(callback.message, state)


@router.callback_query(F.data == "main:drop", IsAllowedUser())
async def cb_main_drop(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await _show_drop_theatre_menu(callback.message, state)


@router.callback_query(F.data == "main:status", IsAllowedUser())
async def cb_main_status(callback: CallbackQuery) -> None:
    await callback.answer()
    user_id = callback.from_user.id if callback.from_user else 0
    tasks = task_storage.list_active_for_user(user_id)
    drop_tasks = drop_task_storage.list_active_for_user(user_id)

    if not tasks and not drop_tasks:
        await callback.message.answer(
            "Активных задач нет.",
            parse_mode="HTML",
        )
        await callback.message.answer(WELCOME_TEXT, reply_markup=_build_main_keyboard(), parse_mode="HTML")
        return

    if tasks:
        await callback.message.answer("<b>Активные задачи мониторинга билетов:</b>", parse_mode="HTML")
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
            await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")

    if drop_tasks:
        await callback.message.answer("<b>Активные задачи отслеживания продаж:</b>", parse_mode="HTML")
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
            await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")

    await callback.message.answer(WELCOME_TEXT, reply_markup=_build_main_keyboard(), parse_mode="HTML")


@router.callback_query(F.data == "main:stop", IsAllowedUser())
async def cb_main_stop(callback: CallbackQuery) -> None:
    await callback.answer()
    user_id = callback.from_user.id if callback.from_user else 0
    tasks = task_storage.list_active_for_user(user_id)
    drop_tasks = drop_task_storage.list_active_for_user(user_id)

    if not tasks and not drop_tasks:
        await callback.message.answer(
            "Нет активных задач для остановки.", parse_mode="HTML",
        )
        return

    buttons: list[list[InlineKeyboardButton]] = []
    if tasks or drop_tasks:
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
    await callback.message.answer(
        f"Активных задач: <b>{total}</b>. Выберите действие:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "main:back", IsAllowedUser())
async def cb_main_back(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await state.clear()
    await callback.message.delete()


# ---------------------------------------------------------------------------
# Calendar navigation
# ---------------------------------------------------------------------------

@router.callback_query(CalendarNavCallback.filter(), IsAllowedUser())
async def cb_calendar_nav(callback: CallbackQuery) -> None:
    data = CalendarNavCallback.unpack(callback.data)

    if data.action == "ignore":
        await callback.answer()
        return

    year, month = data.year, data.month
    if data.action == "prev":
        month -= 1
        if month < 1:
            month = 12
            year -= 1
    elif data.action == "next":
        month += 1
        if month > 12:
            month = 1
            year += 1

    await callback.answer()
    await callback.message.edit_reply_markup(
        reply_markup=build_main_menu_markup(year, month),
    )


# ---------------------------------------------------------------------------
# Theatre selection
# ---------------------------------------------------------------------------

@router.callback_query(MonitorFSM.choose_theatre, F.data.startswith("theatre:"))
async def cb_choose_theatre(
    callback: CallbackQuery,
    state: FSMContext,
    session: aiohttp.ClientSession,
) -> None:
    await callback.answer()
    theatre_key = callback.data.split(":", 1)[1]

    if theatre_key not in THEATRES:
        await callback.message.answer("Театр не найден. Начните заново: /start")
        return

    await state.update_data(theatre_key=theatre_key)
    await callback.message.edit_text(
        f"Театр: <b>{theatre_key}</b>\n\nВыберите месяц:",
        parse_mode="HTML",
        reply_markup=await _build_month_keyboard(session, theatre_key),
    )
    await state.set_state(MonitorFSM.choose_month)


async def _build_month_keyboard(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> InlineKeyboardMarkup:
    """Detect months that have shows on the afisha page and build buttons."""

    config = THEATRES[theatre_key]
    afisha_url = config["afisha_url"]

    months_found: set[int] = set()

    if theatre_key == newtheatre_parser.THEATRE_KEY:
        months_found = await newtheatre_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == bgmteatr_parser.THEATRE_KEY:
        months_found = await bgmteatr_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == kupalauski_parser.THEATRE_KEY:
        months_found = await kupalauski_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == beltuz_parser.THEATRE_KEY:
        months_found = await beltuz_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == rustheatre_parser.THEATRE_KEY:
        months_found = await rustheatre_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == musicaltheatre_parser.THEATRE_KEY:
        months_found = await musicaltheatre_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    elif theatre_key == puppetminsk_parser.THEATRE_KEY:
        months_found = await puppetminsk_parser.detect_available_months(
            session=session, theatre_key=theatre_key,
        )
    else:
        try:
            async with session.get(
                afisha_url,
                headers={"Referer": "https://rtbd.by/"},
            ) as resp:
                if resp.status == 200:
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")
                    _MONTH_ABBR = {
                        "сту": 1, "лют": 2, "сак": 3, "кра": 4,
                        "тра": 5, "чэр": 6, "ліп": 7, "жні": 8,
                        "вер": 9, "кас": 10, "ліс": 11, "сне": 12,
                    }
                    for card in soup.find_all(class_="tce-event-month"):
                        abbr = card.get_text(strip=True).lower()[:3]
                        m = _MONTH_ABBR.get(abbr)
                        if m:
                            months_found.add(m)
        except Exception:
            pass

    today = datetime.date.today()
    buttons = []

    if months_found:
        year = today.year
        for m in sorted(months_found):
            if m < today.month and year == today.year:
                continue
            month_name = _month_name_ru(m)
            cb_data = f"month:{year}-{m:02d}"
            buttons.append(
                [InlineKeyboardButton(text=f"{month_name} {year}", callback_data=cb_data)]
            )
    else:
        for i in range(6):
            month = (today.month - 1 + i) % 12 + 1
            year = today.year + ((today.month - 1 + i) // 12)
            month_name = _month_name_ru(month)
            cb_data = f"month:{year}-{month:02d}"
            buttons.append(
                [InlineKeyboardButton(text=f"{month_name} {year}", callback_data=cb_data)]
            )

    buttons.append(
        [InlineKeyboardButton(text="◀ Назад", callback_data="back:theatre")]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _month_name_ru(month: int) -> str:
    names = [
        "Студзень", "Люты", "Сакавік", "Красавік", "Май", "Чэрвень",
        "Ліпень", "Жнівень", "Верасень", "Кастрычнік", "Лістапад", "Снежань",
    ]
    return names[month - 1]


# ---------------------------------------------------------------------------
# Month selection
# ---------------------------------------------------------------------------

@router.callback_query(MonitorFSM.choose_month, F.data.startswith("month:"))
async def cb_choose_month(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    raw = callback.data.split(":", 1)[1]
    year_str, month_str = raw.split("-")
    year, month = int(year_str), int(month_str)

    await state.update_data(year=year, month=month)
    await callback.message.edit_text(
        f"Месяц: <b>{_month_name_ru(month)} {year}</b>\n\nВыберите режим мониторинга:",
        parse_mode="HTML",
        reply_markup=_build_mode_keyboard(),
    )
    await state.set_state(MonitorFSM.choose_mode)


def _build_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Конкретный спектакль",
                    callback_data="mode:single",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Весь месяц",
                    callback_data="mode:all",
                )
            ],
            [InlineKeyboardButton(text="◀ Назад", callback_data="back:month")],
        ]
    )


# ---------------------------------------------------------------------------
# Mode selection
# ---------------------------------------------------------------------------

@router.callback_query(MonitorFSM.choose_mode, F.data.startswith("mode:"))
async def cb_choose_mode(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    session: aiohttp.ClientSession,
) -> None:
    await callback.answer()
    mode = callback.data.split(":", 1)[1]

    data = await state.get_data()
    theatre_key: str = data["theatre_key"]
    year: int = data["year"]
    month: int = data["month"]

    await callback.message.edit_text(
        "⏳ Загружаю афишу...",
        parse_mode="HTML",
    )

    shows: List[ShowInfo] = await fetch_afisha(
        session=session,
        theatre_key=theatre_key,
        year=year,
        month=month,
    )

    if not shows:
        await callback.message.edit_text(
            "Спектакли не найдены или афиша не загрузилась.\n"
            "Попробуйте другой месяц или театр. /start",
            parse_mode="HTML",
        )
        await state.clear()
        return

    await state.update_data(shows=[_show_to_dict(s) for s in shows], mode=mode)

    if mode == "all":
        await _launch_all_shows(
            callback=callback,
            state=state,
            bot=bot,
            session=session,
            shows=shows,
            theatre_key=theatre_key,
        )
    else:
        await _show_show_selector(callback=callback, state=state, shows=shows)


async def _launch_all_shows(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    session: aiohttp.ClientSession,
    shows: List[ShowInfo],
    theatre_key: str,
) -> None:
    """Start monitoring tasks for all shows in the selected month."""
    user_id = callback.from_user.id if callback.from_user else 0
    launched = 0
    for show in shows:
        if len(task_storage.list_active()) >= settings.max_tasks:
            logger.warning("Max tasks (%d) reached, skipping remaining shows.", settings.max_tasks)
            break
        await start_monitor_task(
            bot=bot,
            session=session,
            show=show,
            user_id=user_id,
            theatre_key=theatre_key,
        )
        launched += 1

    data = await state.get_data()
    month = data["month"]
    year = data["year"]

    await callback.message.edit_text(
        f"Запущен мониторинг <b>{launched}</b> спектаклей "
        f"за {_month_name_ru(month)} {year}.\n\n"
        f"Используйте /status для просмотра задач.",
        parse_mode="HTML",
    )
    await state.clear()


async def _show_show_selector(
    callback: CallbackQuery,
    state: FSMContext,
    shows: List[ShowInfo],
) -> None:
    """Present a list of individual shows to monitor."""
    buttons = []
    for show in shows[:30]:
        label = f"{show.date_str} {show.time_str} — {show.title[:40]}"
        buttons.append(
            [InlineKeyboardButton(text=label, callback_data=f"show:{show.event_id}")]
        )
    buttons.append(
        [InlineKeyboardButton(text="◀ Назад", callback_data="back:mode")]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await callback.message.edit_text(
        f"Найдено <b>{len(shows)}</b> спектаклей. Выберите один для мониторинга:",
        parse_mode="HTML",
        reply_markup=kb,
    )
    await state.set_state(MonitorFSM.choose_show)


# ---------------------------------------------------------------------------
# Single show selection
# ---------------------------------------------------------------------------

@router.callback_query(MonitorFSM.choose_show, F.data.startswith("show:"))
async def cb_choose_show(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    session: aiohttp.ClientSession,
) -> None:
    await callback.answer()
    event_id = callback.data.split(":", 1)[1]
    data = await state.get_data()

    shows = [_dict_to_show(d) for d in data.get("shows", [])]
    show = next((s for s in shows if s.event_id == event_id), None)

    if show is None:
        await callback.message.edit_text("Спектакль не найден. /start")
        await state.clear()
        return

    if len(task_storage.list_active()) >= settings.max_tasks:
        await callback.message.edit_text(
            f"Достигнут лимит задач ({settings.max_tasks}). "
            "Остановите часть задач командой /stop и попробуйте снова.",
            parse_mode="HTML",
        )
        await state.clear()
        return

    user_id = callback.from_user.id if callback.from_user else 0
    theatre_key = data.get("theatre_key", "")

    monitor = await start_monitor_task(
        bot=bot,
        session=session,
        show=show,
        user_id=user_id,
        theatre_key=theatre_key,
    )

    await callback.message.edit_text(
        f"Мониторинг запущен.\n\n"
        f"<b>Спектакль:</b> {show.title}\n"
        f"<b>Дата:</b> {show.date_str} {show.time_str}\n"
        f"<b>ID задачи:</b> <code>{monitor.task_id}</code>",
        parse_mode="HTML",
    )
    await state.clear()


# ---------------------------------------------------------------------------
# Back navigation callbacks
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "back:theatre")
async def cb_back_to_theatre(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await callback.message.edit_text(
        "Выберите театр:",
        reply_markup=_build_theatre_keyboard(),
    )
    await state.set_state(MonitorFSM.choose_theatre)


@router.callback_query(F.data == "back:month")
async def cb_back_to_month(
    callback: CallbackQuery,
    state: FSMContext,
    session: aiohttp.ClientSession,
) -> None:
    await callback.answer()
    data = await state.get_data()
    theatre_key = data.get("theatre_key", "")
    await callback.message.edit_text(
        f"Театр: <b>{theatre_key}</b>\n\nВыберите месяц:",
        parse_mode="HTML",
        reply_markup=await _build_month_keyboard(session, theatre_key),
    )
    await state.set_state(MonitorFSM.choose_month)


@router.callback_query(F.data == "back:mode")
async def cb_back_to_mode(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    await callback.message.edit_text(
        "Выберите режим мониторинга:",
        reply_markup=_build_mode_keyboard(),
    )
    await state.set_state(MonitorFSM.choose_mode)


def _build_theatre_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=THEATRES[key]["display_name"], callback_data=f"theatre:{key}")]
        for key in THEATRES
    ]
    buttons.append(
        [InlineKeyboardButton(text="◀ На главную", callback_data="main:back")]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


# ---------------------------------------------------------------------------
# Helpers for ShowInfo ↔ dict serialisation
# ---------------------------------------------------------------------------

def _show_to_dict(s: ShowInfo) -> dict:
    return {
        "title": s.title,
        "date_str": s.date_str,
        "time_str": s.time_str,
        "buy_url": s.buy_url,
        "event_id": s.event_id,
        "base_id": s.base_id,
        "theatre_name": s.theatre_name,
        "theatre_url": s.theatre_url,
    }


def _dict_to_show(d: dict) -> ShowInfo:
    return ShowInfo(
        title=d["title"],
        date_str=d["date_str"],
        time_str=d["time_str"],
        buy_url=d["buy_url"],
        event_id=d["event_id"],
        base_id=d["base_id"],
        theatre_name=d["theatre_name"],
        theatre_url=d["theatre_url"],
    )
