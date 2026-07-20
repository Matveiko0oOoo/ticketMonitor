"""
Common utilities: access control filters, FSM states.
"""
from __future__ import annotations

from typing import Union

from aiogram.filters import BaseFilter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.config import get_settings

settings = get_settings()


class IsAllowedUser(BaseFilter):
    """
    Access-control filter: passes if the sender's ID is in USER_IDS
    OR equals ADMIN_ID.

    Applied to all user-facing commands (/start, /status, /stop, etc.)
    to ensure only authorised users can interact with the bot.
    """

    async def __call__(
        self, event: Union[Message, CallbackQuery]
    ) -> bool:  # type: ignore[override]
        user = event.from_user
        if user is None:
            return False
        return user.id in settings.all_allowed_ids


class IsAdmin(BaseFilter):
    """
    Admin-only filter: passes only if the sender's ID equals ADMIN_ID.

    Applied to administrative commands (/admin_text) to restrict
    broadcast and other privileged operations to a single admin.
    """

    async def __call__(
        self, event: Union[Message, CallbackQuery]
    ) -> bool:  # type: ignore[override]
        user = event.from_user
        if user is None:
            return False
        return user.id == settings.admin_id


class MonitorFSM(StatesGroup):
    """Finite-state machine states for the monitoring setup flow."""

    choose_theatre = State()
    choose_month = State()
    choose_mode = State()
    choose_show = State()   # only in 'single show' mode


class DropMonitorFSM(StatesGroup):
    """FSM states for the /dropMonitoring flow."""

    choose_theatre = State()


class CancelMonitorCallback(CallbackData, prefix="cancel_mon"):
    monitor_id: int
    monitor_type: str  # "seat" or "drop"


class CalendarNavCallback(CallbackData, prefix="cal_nav"):
    action: str    # "prev", "next", "ignore"
    year: int
    month: int
