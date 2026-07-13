"""
Common utilities: access control filter, FSM states.
"""
from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message

from app.config import get_settings

settings = get_settings()


class IsAdmin(BaseFilter):
    """Filter that passes only if the sender is in ADMIN_IDS."""

    async def __call__(self, message: Message) -> bool:  # type: ignore[override]
        return message.from_user is not None and (
            message.from_user.id in settings.admin_ids_list
        )


class MonitorFSM(StatesGroup):
    """Finite-state machine states for the monitoring setup flow."""

    choose_theatre = State()
    choose_month = State()
    choose_mode = State()
    choose_show = State()   # only in 'single show' mode
