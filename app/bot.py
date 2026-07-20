"""
Application entry point.

Wires together:
  - aiogram Bot + Dispatcher
  - aiohttp shared session (injected via middleware data)
  - FSM MemoryStorage
  - All routers
  - PostgreSQL initialisation + user seeding + task recovery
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
from app.database import auto_add_users, close_db, init_db, recover_active_tasks
from app.handlers import admin, control, drop_monitoring, menu
from app.monitor import start_cleanup_scheduler
from app.parser import build_session, ensure_tce_login

settings = get_settings()


def configure_logging() -> None:
    """Configure root logger with level from settings.

    Writes to stdout (Docker logs) and to a rotating file in /app/logs/
    so logs survive container removal.
    """
    import os
    from logging.handlers import RotatingFileHandler

    log_format = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(settings.numeric_log_level)

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(log_format)
    root.addHandler(stdout_handler)

    log_dir = "/app/logs"
    os.makedirs(log_dir, exist_ok=True)
    file_handler = RotatingFileHandler(
        os.path.join(log_dir, "bot.log"),
        maxBytes=5_242_880,  # 5 MB
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(log_format)
    root.addHandler(file_handler)

    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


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

    # ── Database initialisation ────────────────────────────────────────────
    await init_db()
    await auto_add_users(settings.all_allowed_ids)

    # ── Shared aiohttp session ─────────────────────────────────────────────
    session = build_session(timeout_sec=settings.request_timeout_sec)
    await ensure_tce_login(session)

    dp["session"] = session

    # ── Recover active tasks ───────────────────────────────────────────────
    recovered_seat, recovered_drop = await recover_active_tasks(bot, session)
    if recovered_seat or recovered_drop:
        logger.info(
            "Recovery complete: %d seat + %d drop tasks resumed.",
            len(recovered_seat), len(recovered_drop),
        )

    # ── Start cleanup scheduler ──────────────────────────────────────────
    cleanup_task = start_cleanup_scheduler()

    # ── Register routers ───────────────────────────────────────────────────
    dp.include_router(admin.router)
    dp.include_router(menu.router)
    dp.include_router(drop_monitoring.router)
    dp.include_router(control.router)

    logger.info(
        "Bot initialised | users=%s | interval=%ds",
        settings.admin_ids_list,
        settings.parse_interval_sec,
    )

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        logger.info("Shutting down — stopping cleanup scheduler...")
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass
        logger.info("Shutting down — closing sessions...")
        await session.close()
        await bot.session.close()
        await close_db()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
