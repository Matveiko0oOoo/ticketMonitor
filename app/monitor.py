"""
Background monitoring engine.

Each monitoring task is an asyncio.Task that:
   1. Polls tce.by seats API every PARSE_INTERVAL_SEC seconds.
   2. Sends a Telegram notification when seats appear, ONLY to the task owner.
   3. Stops after the first notification (avoids spamming).

Task metadata is persisted in PostgreSQL via database.py.
"""
from __future__ import annotations

import asyncio
import logging
import random
import uuid
from typing import List

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError

from app.config import get_settings
from app.database import (
    add_drop_monitor,
    add_seat_monitor,
    set_monitor_status,
    set_monitor_status_by_id,
)
from app.parser import ShowInfo, build_notification_text, fetch_afisha, fetch_seats
from app.storage import DropMonitorTask, MonitorTask, drop_task_storage, task_storage
from app.utils.date_calc import next_month_name_ru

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
    user_id: int,
    theatre_key: str,
) -> MonitorTask:
    """
    Register and launch a background asyncio.Task for monitoring `show`.

    Persists the task in PostgreSQL, then starts the polling loop.
    Returns the created MonitorTask (already added to task_storage).
    """
    task_id = _make_task_id(show)
    monitor_id = await add_seat_monitor(
        user_id=user_id,
        task_id=task_id,
        show=show,
        theatre_key=theatre_key,
    )
    monitor = MonitorTask(
        task_id=task_id,
        user_id=user_id,
        show=show,
        monitor_id=monitor_id,
    )

    asyncio_task = asyncio.create_task(
        _monitor_loop(bot=bot, session=session, monitor=monitor),
        name=f"monitor-{task_id}",
    )
    monitor.asyncio_task = asyncio_task

    task_storage.add(monitor)
    logger.info(
        "Started monitoring task %s | user=%d | %s [%s %s]",
        task_id, user_id, show.title, show.date_str, show.time_str,
    )
    return monitor


async def stop_monitor_task(task_id: str) -> bool:
    """
    Cancel and remove a monitoring task by ID.
    Updates status in PostgreSQL.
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
    await set_monitor_status(task_id, "stopped")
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


async def stop_all_tasks_for_user(user_id: int) -> int:
    """Cancel all active monitoring tasks for a specific user."""
    tasks = task_storage.list_active_for_user(user_id)
    stopped = 0
    for t in tasks:
        if await stop_monitor_task(t.task_id):
            stopped += 1
    return stopped


# ---------------------------------------------------------------------------
# Drop-monitoring lifecycle
# ---------------------------------------------------------------------------

def _make_drop_task_id(theatre_key: str) -> str:
    suffix = uuid.uuid4().hex[:8]
    return f"drop-{suffix}"


async def start_drop_monitor_task(
    bot: Bot,
    session: aiohttp.ClientSession,
    theatre_key: str,
    theatre_name: str,
    afisha_url: str,
    target_year: int,
    target_month: int,
    user_id: int,
) -> DropMonitorTask:
    task_id = _make_drop_task_id(theatre_key)
    monitor_id = await add_drop_monitor(
        user_id=user_id,
        task_id=task_id,
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        target_year=target_year,
        target_month=target_month,
    )
    monitor = DropMonitorTask(
        task_id=task_id,
        user_id=user_id,
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        afisha_url=afisha_url,
        target_year=target_year,
        target_month=target_month,
        monitor_id=monitor_id,
    )

    asyncio_task = asyncio.create_task(
        _drop_monitor_loop(bot=bot, session=session, monitor=monitor),
        name=f"drop-monitor-{task_id}",
    )
    monitor.asyncio_task = asyncio_task

    drop_task_storage.add(monitor)
    logger.info(
        "Started drop-monitoring task %s | user=%d | %s | target=%d-%02d",
        task_id, user_id, theatre_name, target_year, target_month,
    )
    return monitor


async def stop_drop_monitor_task(task_id: str) -> bool:
    monitor = drop_task_storage.get(task_id)
    if monitor is None:
        return False

    monitor.active = False
    if monitor.asyncio_task and not monitor.asyncio_task.done():
        monitor.asyncio_task.cancel()
        try:
            await monitor.asyncio_task
        except asyncio.CancelledError:
            pass

    drop_task_storage.remove(task_id)
    await set_monitor_status(task_id, "stopped")
    logger.info(
        "Stopped drop-monitoring task %s | %s", task_id, monitor.theatre_name,
    )
    return True


async def stop_all_drop_tasks() -> int:
    task_ids = drop_task_storage.all_task_ids()
    stopped = 0
    for tid in task_ids:
        if await stop_drop_monitor_task(tid):
            stopped += 1
    return stopped


async def stop_all_drop_tasks_for_user(user_id: int) -> int:
    """Cancel all active drop-monitoring tasks for a specific user."""
    tasks = drop_task_storage.list_active_for_user(user_id)
    stopped = 0
    for t in tasks:
        if await stop_drop_monitor_task(t.task_id):
            stopped += 1
    return stopped


async def cancel_monitor_by_id(monitor_id: int, monitor_type: str) -> bool:
    """Cancel a monitoring task by its DB primary key.

    Looks up the task in the in-memory storage by monitor_id,
    cancels its asyncio task, removes it from storage, and sets
    status to 'stopped' in PostgreSQL.

    Returns True if a task was found and cancelled.
    """
    if monitor_type == "seat":
        monitor = task_storage.get_by_monitor_id(monitor_id)
        if monitor is None:
            return False
        await stop_monitor_task(monitor.task_id)
        return True
    elif monitor_type == "drop":
        monitor = drop_task_storage.get_by_monitor_id(monitor_id)
        if monitor is None:
            return False
        await stop_drop_monitor_task(monitor.task_id)
        return True
    return False


# ---------------------------------------------------------------------------
# Randomized delay helper
# ---------------------------------------------------------------------------

def _randomized_sleep_time() -> int:
    jitter = random.randint(-settings.parse_interval_jitter, settings.parse_interval_jitter)
    sleep_time = settings.parse_interval_sec + jitter
    return max(sleep_time, settings.min_parse_interval)


async def _randomized_delay() -> None:
    sleep_time = _randomized_sleep_time()
    logger.debug("Sleeping for %d seconds...", sleep_time)
    await asyncio.sleep(sleep_time)


# ---------------------------------------------------------------------------
# Drop-monitoring loop
# ---------------------------------------------------------------------------

async def _drop_monitor_loop(
    bot: Bot,
    session: aiohttp.ClientSession,
    monitor: DropMonitorTask,
) -> None:
    """Poll the afisha page until shows appear for the target month, then
    notify only the task owner and exit."""
    logger.info(
        "[%s] Drop-monitoring loop started for '%s' | target=%d-%02d | base_interval=%ds",
        monitor.task_id, monitor.theatre_name,
        monitor.target_year, monitor.target_month,
        settings.parse_interval_sec,
    )

    await asyncio.sleep(10)

    while monitor.active:
        try:
            shows = await fetch_afisha(
                session=session,
                theatre_key=monitor.theatre_key,
                year=monitor.target_year,
                month=monitor.target_month,
            )

            if shows:
                logger.info(
                    "[%s] Shows appeared for %d-%02d: %d shows",
                    monitor.task_id, monitor.target_year,
                    monitor.target_month, len(shows),
                )
                await _send_drop_notification(
                    bot=bot,
                    user_id=monitor.user_id,
                    monitor=monitor,
                    shows=shows,
                )
                monitor.active = False
                break

            logger.debug(
                "[%s] No shows yet for %d-%02d",
                monitor.task_id, monitor.target_year, monitor.target_month,
            )

            await _randomized_delay()

        except asyncio.CancelledError:
            logger.info("[%s] Drop-monitoring task cancelled.", monitor.task_id)
            break
        except Exception as exc:
            logger.error(
                "[%s] Unexpected error in drop-monitor loop: %s",
                monitor.task_id, exc, exc_info=True,
            )
            await _randomized_delay()

    monitor.active = False
    drop_task_storage.remove(monitor.task_id)
    if monitor.notified:
        await set_monitor_status_by_id(monitor.monitor_id, "notified")
    logger.info("[%s] Drop-monitoring loop exited.", monitor.task_id)


async def _send_drop_notification(
    bot: Bot,
    user_id: int,
    monitor: DropMonitorTask,
    shows: List[ShowInfo],
) -> None:
    """Send a drop-notification to the single user who owns this task."""
    month_name = next_month_name_ru(monitor.target_month)

    text = (
        "\U0001F4CC <b>Открыты продажи на новый месяц</b>\n\n"
        f"<b>Театр:</b> {monitor.theatre_name}\n"
        f"<b>Месяц:</b> {month_name} {monitor.target_year}\n\n"
        "Афиша опубликована. На сайте появились первые доступные мероприятия.\n"
        f'<a href="{monitor.afisha_url}">Перейти к афише</a>'
    )

    try:
        await bot.send_message(
            chat_id=user_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        logger.info(
            "Drop notification sent to user %d | %s | %d-%02d",
            user_id, monitor.theatre_name,
            monitor.target_year, monitor.target_month,
        )
    except TelegramForbiddenError:
        logger.warning(
            "User %d blocked the bot — drop notification skipped.", user_id,
        )
    except Exception as exc:
        logger.error(
            "Failed to send drop notification to user %d: %s", user_id, exc,
        )

    monitor.notified = True


# ---------------------------------------------------------------------------
# Core monitoring loop
# ---------------------------------------------------------------------------

async def _monitor_loop(
    bot: Bot,
    session: aiohttp.ClientSession,
    monitor: MonitorTask,
) -> None:
    """Poll seat availability for a single show.  When seats appear,
    notify only the task owner, then stop."""
    show = monitor.show

    logger.info(
        "[%s] Monitoring loop started for '%s' (event_id=%s, base_interval=%ds)",
        monitor.task_id, show.title, show.event_id, settings.parse_interval_sec,
    )

    await asyncio.sleep(10)

    while monitor.active:
        try:
            seats = await fetch_seats(session=session, show=show)

            if seats is None:
                logger.debug(
                    "[%s] Seats fetch returned None (error), retrying...",
                    monitor.task_id,
                )
            elif seats:
                logger.info(
                    "[%s] Seats available for '%s': %d seats",
                    monitor.task_id, show.title, len(seats),
                )
                monitor.notified = True
                await _send_notification(
                    bot=bot,
                    user_id=monitor.user_id,
                    show=show,
                    seats=seats,
                )
                await set_monitor_status_by_id(monitor.monitor_id, "notified")
                monitor.active = False
                break
            else:
                logger.debug(
                    "[%s] No seats for '%s' yet.", monitor.task_id, show.title
                )

            await _randomized_delay()

        except asyncio.CancelledError:
            logger.info("[%s] Monitoring task cancelled.", monitor.task_id)
            break
        except Exception as exc:
            logger.error(
                "[%s] Unexpected error in monitor loop: %s\n%s",
                monitor.task_id, exc, exc_info=True,
            )
            await _randomized_delay()

    monitor.active = False
    logger.info("[%s] Monitoring loop exited for '%s'.", monitor.task_id, show.title)


async def _send_notification(
    bot: Bot,
    user_id: int,
    show: ShowInfo,
    seats: list,
) -> None:
    """Send a seat-availability notification to the single user who owns this task."""
    text = build_notification_text(show=show, seats=seats)

    try:
        await bot.send_message(
            chat_id=user_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        logger.info(
            "Notification sent to user %d for show '%s'",
            user_id, show.title,
        )
    except TelegramForbiddenError:
        logger.warning(
            "User %d blocked the bot — notification skipped.", user_id,
        )
    except Exception as exc:
        logger.error(
            "Failed to send notification to user %d: %s", user_id, exc,
        )


# ---------------------------------------------------------------------------
# Cleanup scheduler — runs once per day
# ---------------------------------------------------------------------------

async def _cleanup_loop(interval_sec: int = 86400) -> None:
    """Background loop that runs cleanup_expired_monitors() every interval.

    Default interval is 86400 seconds (24 hours).
    """
    from app.database import cleanup_expired_monitors

    while True:
        await asyncio.sleep(interval_sec)
        try:
            cleaned = await cleanup_expired_monitors()
            if cleaned:
                logger.info("Cleanup scheduler: %d monitors stopped.", cleaned)
        except Exception as exc:
            logger.exception("Cleanup scheduler error: %s", exc)


def start_cleanup_scheduler() -> asyncio.Task:
    """Launch the background cleanup loop and return its asyncio.Task."""
    loop = asyncio.get_running_loop()
    task = loop.create_task(_cleanup_loop())
    task.set_name("cleanup-scheduler")
    logger.info("Cleanup scheduler started (runs every 24h).")
    return task
