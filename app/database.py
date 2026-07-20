"""
PostgreSQL layer for the Ticket Monitor Bot.

Uses SQLAlchemy 2.0 async core (no ORM models needed for this schema).
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import (
    Column,
    Integer,
    BigInteger,
    String,
    Date,
    DateTime,
    Text,
    Index,
    text,
)
from sqlalchemy import Table, MetaData, func, select, insert, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import create_async_engine, AsyncConnection

from app.config import get_settings
from app.storage import (
    DropMonitorTask,
    MonitorTask,
    ShowInfo,
    drop_task_storage,
    task_storage,
)

logger = logging.getLogger(__name__)

metadata = MetaData()

# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

users = Table(
    "users",
    metadata,
    Column("telegram_id", BigInteger, primary_key=True, autoincrement=False),
    Column("created_at", DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)),
)

monitors = Table(
    "monitors",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", BigInteger, nullable=False),
    Column("task_id", String(64), nullable=False, unique=True),
    Column("type", String(16), nullable=False),           # "seat" | "drop"
    Column("theatre_key", String(64)),
    Column("theatre_name", String(128)),
    Column("target_year", Integer),
    Column("target_month", Integer),
    Column("event_id", String(64)),
    Column("show_data", Text),                            # JSON-serialised ShowInfo
    Column("status", String(16), nullable=False, server_default=text("'active'")),
    Column("event_date", Date),                           # show date or 1st of target month
    Column("created_at", DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)),
)

Index("ix_monitors_user_id", monitors.c.user_id)
Index("ix_monitors_status", monitors.c.status)
Index("ix_monitors_task_id", monitors.c.task_id, unique=True)


# ---------------------------------------------------------------------------
# Engine + initialisation
# ---------------------------------------------------------------------------

_engine = None


async def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    return _engine


async def init_db() -> None:
    """Create all tables if they do not exist.

    Also migrates existing tables: adds event_date column and backfills
    it from existing data if missing.
    """
    engine = await get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)

        # Migration: add event_date if the column does not exist yet
        await conn.execute(
            text("ALTER TABLE monitors ADD COLUMN IF NOT EXISTS event_date DATE")
        )

        # Backfill event_date for rows where it is NULL
        await conn.execute(
            text(
                """
                UPDATE monitors
                SET event_date = (
                    CASE
                        WHEN type = 'seat' AND show_data IS NOT NULL
                            THEN TO_DATE(show_data::json ->> 'date_str', 'DD.MM.YYYY')
                        WHEN type = 'drop' AND target_year IS NOT NULL AND target_month IS NOT NULL
                            THEN DATE(
                                CAST(target_year AS TEXT) || '-'
                                || CAST(target_month AS TEXT) || '-01'
                            )
                    END
                )
                WHERE event_date IS NULL
                    AND (
                        (type = 'seat' AND show_data IS NOT NULL)
                        OR (type = 'drop' AND target_year IS NOT NULL AND target_month IS NOT NULL)
                    )
                """
            )
        )

    logger.info("Database tables initialised.")


async def close_db() -> None:
    """Dispose of the engine on shutdown."""
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        logger.info("Database engine disposed.")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------

async def auto_add_users(telegram_ids: List[int]) -> None:
    """INSERT … ON CONFLICT DO NOTHING for every ID in the list."""
    engine = await get_engine()
    async with engine.begin() as conn:
        for uid in telegram_ids:
            await conn.execute(
                pg_insert(users).values(telegram_id=uid).on_conflict_do_nothing()
            )
    logger.info("Auto-added %d user(s) to the database.", len(telegram_ids))


# ---------------------------------------------------------------------------
# Monitors — seat type
# ---------------------------------------------------------------------------

async def add_seat_monitor(
    user_id: int,
    task_id: str,
    show: ShowInfo,
    theatre_key: str,
) -> int:
    """Insert a seat-monitor row and return its primary key (monitors.id)."""
    event_date = _parse_show_date(show.date_str)
    engine = await get_engine()
    async with engine.begin() as conn:
        result = await conn.execute(
            insert(monitors)
            .values(
                user_id=user_id,
                task_id=task_id,
                type="seat",
                theatre_key=theatre_key,
                theatre_name=show.theatre_name,
                target_year=None,
                target_month=None,
                event_id=show.event_id,
                show_data=json.dumps(_show_to_dict(show), ensure_ascii=False),
                event_date=event_date,
                status="active",
            )
            .returning(monitors.c.id)
        )
        return result.scalar_one()


async def add_drop_monitor(
    user_id: int,
    task_id: str,
    theatre_key: str,
    theatre_name: str,
    target_year: int,
    target_month: int,
) -> int:
    """Insert a drop-monitor row and return its primary key (monitors.id)."""
    from datetime import date as date_type
    event_date = date_type(target_year, target_month, 1)
    engine = await get_engine()
    async with engine.begin() as conn:
        result = await conn.execute(
            insert(monitors)
            .values(
                user_id=user_id,
                task_id=task_id,
                type="drop",
                theatre_key=theatre_key,
                theatre_name=theatre_name,
                target_year=target_year,
                target_month=target_month,
                event_id=None,
                show_data=None,
                event_date=event_date,
                status="active",
            )
            .returning(monitors.c.id)
        )
        return result.scalar_one()


async def set_monitor_status_by_id(monitor_id: int, status: str) -> None:
    """Update monitor status by primary key (monitors.id)."""
    engine = await get_engine()
    async with engine.begin() as conn:
        await conn.execute(
            update(monitors)
            .where(monitors.c.id == monitor_id)
            .values(status=status)
        )


async def set_monitor_status(task_id: str, status: str) -> None:
    """Update monitor status by task_id."""
    engine = await get_engine()
    async with engine.begin() as conn:
        await conn.execute(
            update(monitors)
            .where(monitors.c.task_id == task_id)
            .values(status=status)
        )


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

async def get_active_monitors_for_user(user_id: int) -> List[Dict[str, Any]]:
    """Return active monitors (seat + drop) for a single user, ordered by creation."""
    engine = await get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(
            select(monitors)
            .where(monitors.c.user_id == user_id)
            .where(monitors.c.status == "active")
            .order_by(monitors.c.created_at)
        )
        rows = result.mappings().all()
        return [dict(r) for r in rows]


async def get_all_active_monitors() -> List[Dict[str, Any]]:
    """Return ALL active monitors (used during restart recovery)."""
    engine = await get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(
            select(monitors)
            .where(monitors.c.status == "active")
            .order_by(monitors.c.created_at)
        )
        rows = result.mappings().all()
        return [dict(r) for r in rows]


async def get_monitor_stats() -> Dict[str, int]:
    """Return system stats: active monitor count and unique user count."""
    engine = await get_engine()
    async with engine.connect() as conn:
        active = await conn.execute(
            select(func.count())
            .where(monitors.c.status == "active")
        )
        active_count = active.scalar() or 0

        users = await conn.execute(
            select(func.count(func.distinct(monitors.c.user_id)))
            .where(monitors.c.status == "active")
        )
        user_count = users.scalar() or 0

    return {"active_monitors": active_count, "active_users": user_count}


async def get_monitor_by_task_id(task_id: str) -> Optional[Dict[str, Any]]:
    engine = await get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(
            select(monitors).where(monitors.c.task_id == task_id)
        )
        row = result.mappings().one_or_none()
        return dict(row) if row else None


# ---------------------------------------------------------------------------
# Recovery helpers
# ---------------------------------------------------------------------------

async def recover_active_tasks(
    bot, session,
) -> Tuple[List[MonitorTask], List[DropMonitorTask]]:
    """
    Called once on startup.
    Queries all active monitors from the database and re-launches
    background asyncio tasks for each one.

    Returns lists of runtime task objects that have already been added
    to the in-memory stores.
    """
    from app.monitor import _make_task_id, _make_drop_task_id
    from app.monitor import _monitor_loop, _drop_monitor_loop

    rows = await get_all_active_monitors()
    settings = get_settings()

    seat_tasks: List[MonitorTask] = []
    drop_tasks: List[DropMonitorTask] = []

    for row in rows:
        try:
            if row["type"] == "seat":
                show_dict = json.loads(row["show_data"])
                show = _dict_to_show(show_dict)
                task_id = row["task_id"]

                monitor = MonitorTask(
                    task_id=task_id,
                    user_id=row["user_id"],
                    show=show,
                    monitor_id=row["id"],
                )
                asyncio_task = asyncio.create_task(
                    _monitor_loop(
                        bot=bot,
                        session=session,
                        monitor=monitor,
                    ),
                    name=f"monitor-{task_id}",
                )
                monitor.asyncio_task = asyncio_task
                task_storage.add(monitor)
                seat_tasks.append(monitor)
                logger.info(
                    "Recovered seat-monitor task %s | %s",
                    task_id, show.title,
                )

            elif row["type"] == "drop":
                task_id = row["task_id"]

                monitor = DropMonitorTask(
                    task_id=task_id,
                    user_id=row["user_id"],
                    theatre_key=row["theatre_key"],
                    theatre_name=row["theatre_name"],
                    afisha_url="",  # reconstructed below
                    target_year=row["target_year"],
                    target_month=row["target_month"],
                    monitor_id=row["id"],
                )
                # Restore afisha_url from THEATRES config
                from app.parser import THEATRES
                if row["theatre_key"] in THEATRES:
                    monitor.afisha_url = THEATRES[row["theatre_key"]]["afisha_url"]

                asyncio_task = asyncio.create_task(
                    _drop_monitor_loop(
                        bot=bot,
                        session=session,
                        monitor=monitor,
                    ),
                    name=f"drop-monitor-{task_id}",
                )
                monitor.asyncio_task = asyncio_task
                drop_task_storage.add(monitor)
                drop_tasks.append(monitor)
                logger.info(
                    "Recovered drop-monitor task %s | %s",
                    task_id, row["theatre_name"],
                )

        except Exception as exc:
            logger.error(
                "Failed to recover task %s: %s", row.get("task_id"), exc,
            )

    if seat_tasks or drop_tasks:
        logger.info(
            "Recovery complete: %d seat + %d drop tasks resumed.",
            len(seat_tasks), len(drop_tasks),
        )
    else:
        logger.info("No active tasks to recover.")

    return seat_tasks, drop_tasks


# ---------------------------------------------------------------------------
# Cleanup — expire past monitors
# ---------------------------------------------------------------------------

async def cleanup_expired_monitors() -> int:
    """
    Find all active monitors whose event_date is strictly before today,
    cancel their running asyncio tasks, and set status to 'stopped'.

    Returns the number of monitors cleaned up.
    """
    from datetime import date as date_type

    today = date_type.today()
    engine = await get_engine()

    # 1. Fetch expired active monitors
    async with engine.connect() as conn:
        result = await conn.execute(
            select(
                monitors.c.id,
                monitors.c.task_id,
                monitors.c.type,
            )
            .where(monitors.c.status == "active")
            .where(monitors.c.event_date < today)
        )
        expired = result.mappings().all()

    if not expired:
        return 0

    # 2. Cancel in-memory asyncio tasks for each expired monitor
    for row in expired:
        task_id = row["task_id"]
        if row["type"] == "seat":
            monitor = task_storage.get(task_id)
        else:
            monitor = drop_task_storage.get(task_id)

        if monitor is not None:
            monitor.active = False
            if monitor.asyncio_task and not monitor.asyncio_task.done():
                monitor.asyncio_task.cancel()
            if row["type"] == "seat":
                task_storage.remove(task_id)
            else:
                drop_task_storage.remove(task_id)

    # 3. Bulk-update status in DB
    ids = [r["id"] for r in expired]
    async with engine.begin() as conn:
        await conn.execute(
            update(monitors)
            .where(monitors.c.id.in_(ids))
            .values(status="stopped")
        )

    logger.info("Cleaned up %d expired monitor(s).", len(expired))
    return len(expired)


def _parse_show_date(date_str: str):
    """Parse 'DD.MM.YYYY' into a Python date object."""
    from datetime import date as date_type
    parts = date_str.split(".")
    return date_type(int(parts[2]), int(parts[1]), int(parts[0]))


# ---------------------------------------------------------------------------
# Serialisation helpers  (mirror menu.py helpers for self-contained use)
# ---------------------------------------------------------------------------

def _show_to_dict(s: ShowInfo) -> dict:
    return {
        "title": s.title,
        "date_str": s.date_str,
        "time_str": s.time_str,
        "buy_url": s.buy_url,
        "event_id": s.event_id,
        "base_id": s.base_id,
        "theatre_name": s.theatre_name,
        "theatre_url": s.theatre_url,
    }


def _dict_to_show(d: dict) -> ShowInfo:
    return ShowInfo(
        title=d["title"],
        date_str=d["date_str"],
        time_str=d["time_str"],
        buy_url=d["buy_url"],
        event_id=d["event_id"],
        base_id=d["base_id"],
        theatre_name=d["theatre_name"],
        theatre_url=d["theatre_url"],
    )
