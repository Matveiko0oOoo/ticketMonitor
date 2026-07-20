"""
In-memory storage for monitoring tasks and their states.

The dataclasses carry a `user_id` field for per-user isolation.
Persistence is handled by database.py — this module is the runtime
registry that holds live asyncio.Task references.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class ShowInfo:
    """Metadata about a single theatre show."""

    title: str
    date_str: str       # e.g. "15.07.2026"
    time_str: str       # e.g. "19:00"
    buy_url: str        # full tce.by URL
    event_id: str       # extracted `data` param from buy_url
    base_id: str        # extracted `base` param from buy_url
    theatre_name: str
    theatre_url: str


@dataclass
class MonitorTask:
    """State for a single background monitoring task."""

    task_id: str
    user_id: int
    show: ShowInfo
    monitor_id: int = 0            # DB primary key (monitors.id)
    asyncio_task: Optional[asyncio.Task] = field(default=None, repr=False)
    notified: bool = False
    active: bool = True


@dataclass
class DropMonitorTask:
    """State for a drop-monitoring background task."""

    task_id: str
    user_id: int
    theatre_key: str
    theatre_name: str
    afisha_url: str
    target_year: int
    target_month: int
    monitor_id: int = 0            # DB primary key (monitors.id)
    asyncio_task: Optional[asyncio.Task] = field(default=None, repr=False)
    notified: bool = False
    active: bool = True


class TaskStorage:
    """Central in-memory registry of all active seat-monitoring tasks."""

    def __init__(self) -> None:
        self._tasks: Dict[str, MonitorTask] = {}

    def add(self, task: MonitorTask) -> None:
        self._tasks[task.task_id] = task

    def get(self, task_id: str) -> Optional[MonitorTask]:
        return self._tasks.get(task_id)

    def get_by_monitor_id(self, monitor_id: int) -> Optional[MonitorTask]:
        for t in self._tasks.values():
            if t.monitor_id == monitor_id:
                return t
        return None

    def remove(self, task_id: str) -> None:
        self._tasks.pop(task_id, None)

    def list_active(self) -> List[MonitorTask]:
        return [t for t in self._tasks.values() if t.active]

    def list_active_for_user(self, user_id: int) -> List[MonitorTask]:
        return [t for t in self._tasks.values() if t.active and t.user_id == user_id]

    def all_task_ids(self) -> List[str]:
        return list(self._tasks.keys())

    def clear(self) -> None:
        self._tasks.clear()


class DropTaskStorage:
    """Registry of all active drop-monitoring tasks."""

    def __init__(self) -> None:
        self._tasks: Dict[str, DropMonitorTask] = {}

    def add(self, task: DropMonitorTask) -> None:
        self._tasks[task.task_id] = task

    def get(self, task_id: str) -> Optional[DropMonitorTask]:
        return self._tasks.get(task_id)

    def get_by_monitor_id(self, monitor_id: int) -> Optional[DropMonitorTask]:
        for t in self._tasks.values():
            if t.monitor_id == monitor_id:
                return t
        return None

    def remove(self, task_id: str) -> None:
        self._tasks.pop(task_id, None)

    def list_active(self) -> List[DropMonitorTask]:
        return [t for t in self._tasks.values() if t.active]

    def list_active_for_user(self, user_id: int) -> List[DropMonitorTask]:
        return [t for t in self._tasks.values() if t.active and t.user_id == user_id]

    def all_task_ids(self) -> List[str]:
        return list(self._tasks.keys())

    def clear(self) -> None:
        self._tasks.clear()


# Global singletons
task_storage = TaskStorage()
drop_task_storage = DropTaskStorage()
