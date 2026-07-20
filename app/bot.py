"""
Application entry point.

Wires together:
  - aiogram Bot + Dispatcher
  - aiohttp shared session (injected via middleware data)
  - FSM MemoryStorage
  - All routers
  - Logging setup
"""
from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import get_settings
from app.handlers import admin, control, drop_monitoring, menu
from app.parser import build_session, ensure_tce_login

settings = get_settings()


def configure_logging() -> None:
    """Configure root logger with level from settings."""
    logging.basicConfig(
        level=settings.numeric_log_level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    # Suppress overly verbose third-party loggers
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.WARNING)


async def main() -> None:
    configure_logging()
    logger = logging.getLogger(__name__)
    logger.info("Starting Ticket Monitor Bot...")

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)

    # Shared aiohttp session — created once, closed on shutdown
    session = build_session(timeout_sec=settings.request_timeout_sec)

    # Authenticate on tce.by if credentials are configured
    await ensure_tce_login(session)

    # Inject session into handler context via workflow_data
    dp["session"] = session

    # Register routers (order matters: more specific first)
    dp.include_router(admin.router)
    dp.include_router(menu.router)
    dp.include_router(drop_monitoring.router)
    dp.include_router(control.router)

    logger.info(
        "Bot initialised | admins=%s | interval=%ds",
        settings.admin_ids_list,
        settings.parse_interval_sec,
    )

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Shutting down — closing aiohttp session...")
        await session.close()
        await bot.session.close()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
