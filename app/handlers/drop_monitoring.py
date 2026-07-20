from __future__ import annotations

import datetime
import logging
from typing import List, Set, Tuple

import aiohttp
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import get_settings
from app.handlers.common import DropMonitorFSM, IsAllowedUser
from app.monitor import start_drop_monitor_task, stop_drop_monitor_task
from app.parser import THEATRES
from app.parsers import (
    beltuz as beltuz_parser,
    bgmteatr as bgmteatr_parser,
    kupalauski as kupalauski_parser,
    musicaltheatre as musicaltheatre_parser,
    newtheatre as newtheatre_parser,
    puppetminsk as puppetminsk_parser,
    rustheatre as rustheatre_parser,
)
from app.storage import drop_task_storage
from app.utils.date_calc import (
    next_month,
    next_month_name_ru,
    next_month_name_ru_genitive,
)

logger = logging.getLogger(__name__)
router = Router()
settings = get_settings()


# ---------------------------------------------------------------------------
# /dropMonitoring
# ---------------------------------------------------------------------------

@router.message(Command("drop_monitoring"), IsAllowedUser())
async def cmd_drop_monitoring(message: Message, state: FSMContext) -> None:
    await state.clear()
    await _show_theatre_menu(message, state)


@router.message(Command("dropMonitoring"), IsAllowedUser())
async def cmd_drop_monitoring_alias(message: Message, state: FSMContext) -> None:
    await cmd_drop_monitoring(message, state)


async def _show_theatre_menu(message: Message, state: FSMContext) -> None:
    buttons = [
        [InlineKeyboardButton(
            text=THEATRES[key]["display_name"],
            callback_data=f"drop_theatre:{key}",
        )]
        for key in THEATRES
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    await message.answer(
        "Выберите театр для отслеживания старта продаж:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await state.set_state(DropMonitorFSM.choose_theatre)


# ---------------------------------------------------------------------------
# Theatre selection → smart month detection
# ---------------------------------------------------------------------------

@router.callback_query(
    DropMonitorFSM.choose_theatre, F.data.startswith("drop_theatre:"),
)
async def cb_drop_choose_theatre(
    callback: CallbackQuery,
    state: FSMContext,
    session: aiohttp.ClientSession,
) -> None:
    await callback.answer()
    theatre_key = callback.data.split(":", 1)[1]

    if theatre_key not in THEATRES:
        await callback.message.edit_text(
            "Театр не найден. Используйте /dropMonitoring.",
            parse_mode="HTML",
        )
        await state.clear()
        return

    config = THEATRES[theatre_key]
    theatre_name = config["display_name"]
    afisha_url = config["afisha_url"]

    await callback.message.edit_text(
        f"Театр: <b>{theatre_name}</b>\n\n"
        "Определяю целевой месяц...",
        parse_mode="HTML",
    )

    latest_year, latest_month = await _detect_latest_month(
        session=session, theatre_key=theatre_key,
    )

    if latest_year is None or latest_month is None:
        await callback.message.edit_text(
            f"Театр: <b>{theatre_name}</b>\n\n"
            "Не удалось определить доступные месяцы на сайте. "
            "Попробуйте позже или выберите другой театр.\n"
            "/dropMonitoring",
            parse_mode="HTML",
        )
        await state.clear()
        return

    target_year, target_month = next_month(latest_year, latest_month)
    month_name = next_month_name_ru(target_month)

    await state.update_data(
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        afisha_url=afisha_url,
        target_year=target_year,
        target_month=target_month,
    )

    await _confirm_and_launch(
        callback=callback,
        state=state,
        bot=callback.bot,
        session=session,
    )


async def _detect_latest_month(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> Tuple[Optional[int], Optional[int]]:
    months_found: Set[int] = set()

    try:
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
            months_found = await _detect_months_via_afisha(
                session=session, theatre_key=theatre_key,
            )
    except Exception as exc:
        logger.error(
            "Error detecting months for %s: %s", theatre_key, exc,
        )
        return None, None

    if not months_found:
        return None, None

    today = datetime.date.today()
    latest_month = max(months_found)
    latest_year = today.year if latest_month >= today.month else today.year + 1

    return latest_year, latest_month


async def _detect_months_via_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> Set[int]:
    from bs4 import BeautifulSoup

    config = THEATRES[theatre_key]
    afisha_url = config["afisha_url"]
    months_found: Set[int] = set()

    try:
        async with session.get(
            afisha_url,
            headers={"Referer": "https://rtbd.by/"},
        ) as resp:
            if resp.status != 200:
                return months_found
            html = await resp.text()
    except Exception:
        return months_found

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

    return months_found


# ---------------------------------------------------------------------------
# Confirmation and launch
# ---------------------------------------------------------------------------

async def _confirm_and_launch(
    callback: CallbackQuery,
    state: FSMContext,
    bot: Bot,
    session: aiohttp.ClientSession,
) -> None:
    data = await state.get_data()
    theatre_name: str = data["theatre_name"]
    theatre_key: str = data["theatre_key"]
    afisha_url: str = data["afisha_url"]
    target_year: int = data["target_year"]
    target_month: int = data["target_month"]
    user_id = callback.from_user.id if callback.from_user else 0
    month_name = next_month_name_ru(target_month)

    existing = _find_existing_drop_task(theatre_key)
    if existing:
        await callback.message.edit_text(
            f"<b>Мониторинг уже запущен</b>\n\n"
            f"Театр: {theatre_name}\n"
            f"Месяц: {month_name} {target_year}\n"
            f"ID задачи: <code>{existing.task_id}</code>\n\n"
            f"Используйте /status для просмотра активных задач.",
            parse_mode="HTML",
        )
        await state.clear()
        return

    monitor = await start_drop_monitor_task(
        bot=bot,
        session=session,
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        afisha_url=afisha_url,
        target_year=target_year,
        target_month=target_month,
        user_id=user_id,
        admin_ids=settings.admin_ids_list,
    )

    await callback.message.edit_text(
        f"Запущен мониторинг старта продаж.\n"
        f"<b>Целевой месяц:</b> {month_name} {target_year}\n\n"
        f"ID задачи: <code>{monitor.task_id}</code>\n\n"
        "Как только на сайте появится афиша на этот месяц, "
        "вы получите уведомление.",
        parse_mode="HTML",
    )

    logger.info(
        "Drop-monitoring launched | user=%d | theatre=%s | target=%d-%02d | task=%s",
        user_id, theatre_key, target_year, target_month, monitor.task_id,
    )

    await state.clear()


def _find_existing_drop_task(theatre_key: str):
    for t in drop_task_storage.list_active():
        if t.theatre_key == theatre_key:
            return t
    return None
