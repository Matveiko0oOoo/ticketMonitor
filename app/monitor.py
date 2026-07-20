"""
Background monitoring engine.

Each monitoring task is an asyncio.Task that:
   1. Polls tce.by seats API every PARSE_INTERVAL_SEC seconds.
   2. Sends a Telegram notification when seats appear.
   3. Pauses further notifications for that show after the first alert.

Task metadata is persisted in PostgreSQL via database.py.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import List

import aiohttp
from aiogram import Bot

from app.config import get_settings
from app.database import (
    add_drop_monitor,
    add_seat_monitor,
    set_monitor_status,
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
    admin_ids: List[int],
    theatre_key: str,
) -> MonitorTask:
    """
    Register and launch a background asyncio.Task for monitoring `show`.

    Persists the task in PostgreSQL before returning.
    """
    task_id = _make_task_id(show)
    monitor = MonitorTask(task_id=task_id, user_id=user_id, show=show)

    await add_seat_monitor(
        user_id=user_id,
        task_id=task_id,
        show=show,
        theatre_key=theatre_key,
    )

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
    admin_ids: List[int],
) -> DropMonitorTask:
    task_id = _make_drop_task_id(theatre_key)
    monitor = DropMonitorTask(
        task_id=task_id,
        user_id=user_id,
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        afisha_url=afisha_url,
        target_year=target_year,
        target_month=target_month,
    )

    await add_drop_monitor(
        user_id=user_id,
        task_id=task_id,
        theatre_key=theatre_key,
        theatre_name=theatre_name,
        target_year=target_year,
        target_month=target_month,
    )

    asyncio_task = asyncio.create_task(
        _drop_monitor_loop(
            bot=bot,
            session=session,
            monitor=monitor,
            admin_ids=admin_ids,
        ),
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


# ---------------------------------------------------------------------------
# Drop-monitoring loop
# ---------------------------------------------------------------------------

async def _drop_monitor_loop(
    bot: Bot,
    session: aiohttp.ClientSession,
    monitor: DropMonitorTask,
    admin_ids: List[int],
) -> None:
    interval = settings.parse_interval_sec

    logger.info(
        "[%s] Drop-monitoring loop started for '%s' | target=%d-%02d | interval=%ds",
        monitor.task_id, monitor.theatre_name,
        monitor.target_year, monitor.target_month, interval,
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
                    admin_ids=admin_ids,
                    monitor=monitor,
                    shows=shows,
                )
                monitor.active = False
                break

            logger.debug(
                "[%s] No shows yet for %d-%02d",
                monitor.task_id, monitor.target_year, monitor.target_month,
            )

            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            logger.info("[%s] Drop-monitoring task cancelled.", monitor.task_id)
            break
        except Exception as exc:
            logger.error(
                "[%s] Unexpected error in drop-monitor loop: %s",
                monitor.task_id, exc, exc_info=True,
            )
            await asyncio.sleep(interval)

    monitor.active = False
    drop_task_storage.remove(monitor.task_id)
    await set_monitor_status(monitor.task_id, "notified" if monitor.notified else "stopped")
    logger.info("[%s] Drop-monitoring loop exited.", monitor.task_id)


async def _send_drop_notification(
    bot: Bot,
    admin_ids: List[int],
    monitor: DropMonitorTask,
    shows: List[ShowInfo],
) -> None:
    month_name = next_month_name_ru(monitor.target_month)

    text = (
        "\U0001F4CC <b>Открыты продажи на новый месяц</b>\n\n"
        f"<b>Театр:</b> {monitor.theatre_name}\n"
        f"<b>Месяц:</b> {month_name} {monitor.target_year}\n\n"
        "Афиша опубликована. На сайте появились первые доступные мероприятия.\n"
        f'<a href="{monitor.afisha_url}">Перейти к афише</a>'
    )

    for admin_id in admin_ids:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            logger.info(
                "Drop notification sent to admin %d | %s | %d-%02d",
                admin_id, monitor.theatre_name,
                monitor.target_year, monitor.target_month,
            )
        except Exception as exc:
            logger.error(
                "Failed to send drop notification to admin %d: %s",
                admin_id, exc,
            )

    monitor.notified = True


# ---------------------------------------------------------------------------
# Core monitoring loop (existing)
# ---------------------------------------------------------------------------

async def _monitor_loop(
    bot: Bot,
    session: aiohttp.ClientSession,
    monitor: MonitorTask,
    admin_ids: List[int],
) -> None:
    show = monitor.show
    interval = settings.parse_interval_sec

    logger.info(
        "[%s] Monitoring loop started for '%s' (event_id=%s, interval=%ds)",
        monitor.task_id, show.title, show.event_id, interval,
    )

    await asyncio.sleep(10)

    while monitor.active:
        try:
            seats = await fetch_seats(session=session, show=show)

            if seats is None:
                logger.debug(
                    "[%s] Seats fetch returned None (error), retrying in %ds",
                    monitor.task_id, interval,
                )
            elif seats:
                logger.info(
                    "[%s] Seats available for '%s': %d seats",
                    monitor.task_id, show.title, len(seats),
                )
                await _send_notification(
                    bot=bot,
                    admin_ids=admin_ids,
                    show=show,
                    seats=seats,
                )
            else:
                logger.debug(
                    "[%s] No seats for '%s' yet.", monitor.task_id, show.title
                )

            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            logger.info("[%s] Monitoring task cancelled.", monitor.task_id)
            break
        except Exception as exc:
            logger.error(
                "[%s] Unexpected error in monitor loop: %s\n%s",
                monitor.task_id, exc, exc_info=True,
            )
            await asyncio.sleep(interval)

    monitor.active = False
    await set_monitor_status(monitor.task_id, "notified" if monitor.notified else "stopped")
    logger.info("[%s] Monitoring loop exited for '%s'.", monitor.task_id, show.title)


async def _send_notification(
    bot: Bot,
    admin_ids: List[int],
    show: ShowInfo,
    seats: list,
) -> None:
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
