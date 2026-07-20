from __future__ import annotations

import calendar
from datetime import date

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.handlers.common import CalendarNavCallback

MONTH_NAMES_RU = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]

WEEKDAYS_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def _ignore_cb(year: int, month: int) -> str:
    return CalendarNavCallback(action="ignore", year=year, month=month).pack()


def build_main_menu_markup(year: int, month: int) -> InlineKeyboardMarkup:
    today = date.today()
    rows: list[list[InlineKeyboardButton]] = []

    # Month/year header
    header = f"{MONTH_NAMES_RU[month - 1]} {year}"
    rows.append([
        InlineKeyboardButton(text=header, callback_data=_ignore_cb(year, month))
    ])

    # Weekday headers
    rows.append([
        InlineKeyboardButton(text=d, callback_data=_ignore_cb(year, month))
        for d in WEEKDAYS_RU
    ])

    # Day numbers
    cal = calendar.monthcalendar(year, month)
    for week in cal:
        row: list[InlineKeyboardButton] = []
        for day in week:
            if day == 0:
                row.append(InlineKeyboardButton(text=" ", callback_data=_ignore_cb(year, month)))
            else:
                text = str(day)
                if day == today.day and month == today.month and year == today.year:
                    text = f"【{day}】"
                row.append(InlineKeyboardButton(text=text, callback_data=_ignore_cb(year, month)))
        rows.append(row)

    # Navigation row (arrows only)
    rows.append([
        InlineKeyboardButton(
            text="⬅️",
            callback_data=CalendarNavCallback(action="prev", year=year, month=month).pack(),
        ),
        InlineKeyboardButton(
            text="➡️",
            callback_data=CalendarNavCallback(action="next", year=year, month=month).pack(),
        ),
    ])

    # Action buttons
    rows.append([InlineKeyboardButton(text="🎭 Новый мониторинг", callback_data="main:monitor")])
    rows.append([InlineKeyboardButton(text="📅 Старт продаж", callback_data="main:drop")])
    rows.append([InlineKeyboardButton(text="📋 Активные задачи", callback_data="main:status")])
    rows.append([InlineKeyboardButton(text="⛔ Остановить задачи", callback_data="main:stop")])

    return InlineKeyboardMarkup(inline_keyboard=rows)
