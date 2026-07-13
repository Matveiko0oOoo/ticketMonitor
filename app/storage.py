"""
In-memory storage for monitoring tasks and their states.
Thread-safe via asyncio (single-threaded event loop).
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

    task_id: str                    # unique identifier
    show: ShowInfo
    asyncio_task: Optional[asyncio.Task] = field(default=None, repr=False)
    notified: bool = False          # True after first successful notification
    active: bool = True


class TaskStorage:
    """Central in-memory registry of all active monitoring tasks."""

    def __init__(self) -> None:
        self._tasks: Dict[str, MonitorTask] = {}

    def add(self, task: MonitorTask) -> None:
        self._tasks[task.task_id] = task

    def get(self, task_id: str) -> Optional[MonitorTask]:
        return self._tasks.get(task_id)

    def remove(self, task_id: str) -> None:
        self._tasks.pop(task_id, None)

    def list_active(self) -> List[MonitorTask]:
        return [t for t in self._tasks.values() if t.active]

    def all_task_ids(self) -> List[str]:
        return list(self._tasks.keys())

    def clear(self) -> None:
        self._tasks.clear()


# Global singleton
task_storage = TaskStorage()
