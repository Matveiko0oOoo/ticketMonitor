"""
Common utilities: access control filter, FSM states.
"""
from __future__ import annotations

from typing import Union

from aiogram.filters import BaseFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from app.config import get_settings

settings = get_settings()


class IsAdmin(BaseFilter):
    """
    Access-control filter: passes only if the sender's ID is in ADMIN_IDS.

    Works for both Message and CallbackQuery update types so it can be
    applied uniformly across command handlers and inline-button callbacks.

    Multiple admins are supported via a comma-separated ADMIN_IDS env var:
      ADMIN_IDS=111111111,222222222,333333333
    """

    async def __call__(
        self, event: Union[Message, CallbackQuery]
    ) -> bool:  # type: ignore[override]
        user = event.from_user
        return user is not None and user.id in settings.admin_ids_list


class MonitorFSM(StatesGroup):
    """Finite-state machine states for the monitoring setup flow."""

    choose_theatre = State()
    choose_month = State()
    choose_mode = State()
    choose_show = State()   # only in 'single show' mode


class DropMonitorFSM(StatesGroup):
    """FSM states for the /dropMonitoring flow."""

    choose_theatre = State()
