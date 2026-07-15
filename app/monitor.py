"""
Background monitoring engine.

Each monitoring task is an asyncio.Task that:
  1. Polls tce.by seats API every PARSE_INTERVAL_SEC seconds.
  2. Sends a Telegram notification when seats appear.
  3. Pauses further notifications for that show after the first alert.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import List

import aiohttp
from aiogram import Bot

from app.config import get_settings
from app.parser import ShowInfo, build_notification_text, fetch_seats
from app.storage import MonitorTask, task_storage

logger = logging.getLogger(__name__)

settings = get_settings()


# ---------------------------------------------------------------------------
# Task lifecycle helpers
# ---------------------------------------------------------------------------

def _make_task_id(show: ShowInfo) -> str:
    """Generate a short unique task identifier."""
    return f"{show.event_id}-{uuid.uuid4().hex[:6]}"


async def start_monitor_task(
    bot: Bot,
    session: aiohttp.ClientSession,
    show: ShowInfo,
    admin_ids: List[int],
) -> MonitorTask:
    """
    Register and launch a background asyncio.Task for monitoring `show`.

    Returns the created MonitorTask (already added to task_storage).
    """
    task_id = _make_task_id(show)
    monitor = MonitorTask(task_id=task_id, show=show)

    # Schedule the coroutine as a background task
    asyncio_task = asyncio.create_task(
        _monitor_loop(
            bot=bot,
            session=session,
            monitor=monitor,
            admin_ids=admin_ids,
        ),
        name=f"monitor-{task_id}",
    )
    monitor.asyncio_task = asyncio_task

    task_storage.add(monitor)
    logger.info(
        "Started monitoring task %s | %s [%s %s]",
        task_id, show.title, show.date_str, show.time_str,
    )
    return monitor


async def stop_monitor_task(task_id: str) -> bool:
    """
    Cancel and remove a monitoring task by ID.

    Returns True if the task was found and cancelled, False otherwise.
    """
    monitor = task_storage.get(task_id)
    if monitor is None:
        return False

    monitor.active = False
    if monitor.asyncio_task and not monitor.asyncio_task.done():
        monitor.asyncio_task.cancel()
        try:
            await monitor.asyncio_task
        except asyncio.CancelledError:
            pass

    task_storage.remove(task_id)
    logger.info("Stopped monitoring task %s | %s", task_id, monitor.show.title)
    return True


async def stop_all_tasks() -> int:
    """Cancel all active monitoring tasks. Returns count of stopped tasks."""
    task_ids = task_storage.all_task_ids()
    stopped = 0
    for tid in task_ids:
        if await stop_monitor_task(tid):
            stopped += 1
    return stopped


# ---------------------------------------------------------------------------
# Core monitoring loop
# ---------------------------------------------------------------------------

async def _monitor_loop(
    bot: Bot,
    session: aiohttp.ClientSession,
    monitor: MonitorTask,
    admin_ids: List[int],
) -> None:
    """
    Infinite polling loop for a single show.

    Behaviour:
    - Polls the seats API every PARSE_INTERVAL_SEC seconds.
    - On first detection of available seats → sends notification to all admins.
    - After notification is sent, the loop continues but skips further messages
      (monitor.notified = True) to prevent spam.
    - Handles all network exceptions gracefully so the bot process stays up.
    - Exits cleanly on asyncio.CancelledError.
    """
    show = monitor.show
    interval = settings.parse_interval_sec

    logger.info(
        "[%s] Monitoring loop started for '%s' (event_id=%s, interval=%ds)",
        monitor.task_id, show.title, show.event_id, interval,
    )

    # Initial delay before first check — page may still be loading
    await asyncio.sleep(10)

    while monitor.active:
        try:
            seats = await fetch_seats(session=session, show=show)

            if seats is None:
                # Network/parse error — wait and retry
                logger.debug(
                    "[%s] Seats fetch returned None (error), retrying in %ds",
                    monitor.task_id, interval,
                )
            elif seats:
                logger.info(
                    "[%s] Seats available for '%s': %d seats",
                    monitor.task_id, show.title, len(seats),
                )
                if not monitor.notified:
                    await _send_notification(
                        bot=bot,
                        admin_ids=admin_ids,
                        show=show,
                        seats=seats,
                    )
                    monitor.notified = True
                    logger.info(
                        "[%s] Notification sent for '%s'. "
                        "Further notifications suppressed until restart.",
                        monitor.task_id, show.title,
                    )
                else:
                    logger.debug(
                        "[%s] Seats still available, notification already sent.",
                        monitor.task_id,
                    )
            else:
                logger.debug(
                    "[%s] No seats for '%s' yet.", monitor.task_id, show.title
                )
                # Reset notified flag if seats disappeared (re-enable future alerts)
                if monitor.notified:
                    monitor.notified = False
                    logger.info(
                        "[%s] Seats disappeared for '%s'. "
                        "Notification flag reset.",
                        monitor.task_id, show.title,
                    )

            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            logger.info("[%s] Monitoring task cancelled.", monitor.task_id)
            break
        except Exception as exc:
            # Safety net: catch-all so one bad iteration never kills the loop
            logger.error(
                "[%s] Unexpected error in monitor loop: %s", monitor.task_id, exc,
                exc_info=True,
            )
            await asyncio.sleep(interval)

    monitor.active = False
    logger.info("[%s] Monitoring loop exited for '%s'.", monitor.task_id, show.title)


async def _send_notification(
    bot: Bot,
    admin_ids: List[int],
    show: ShowInfo,
    seats: list,
) -> None:
    """Send HTML notification message to all admin users."""
    text = build_notification_text(show=show, seats=seats)

    for admin_id in admin_ids:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            logger.info(
                "Notification sent to admin %d for show '%s'",
                admin_id, show.title,
            )
        except Exception as exc:
            logger.error(
                "Failed to send notification to admin %d: %s", admin_id, exc
            )
