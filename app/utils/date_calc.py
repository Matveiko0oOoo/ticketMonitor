from __future__ import annotations

import datetime
from typing import Tuple


def next_month(year: int, month: int) -> Tuple[int, int]:
    """Return (next_year, next_month) — the calendar month after (year, month).

    Edge cases handled:
      - month=12 → next year, month=1
      - any valid 1..12 input
    """
    if month < 1 or month > 12:
        raise ValueError(f"month must be 1..12, got {month}")
    if month == 12:
        return year + 1, 1
    return year, month + 1


def next_month_from_latest(
    latest_year: int, latest_month: int,
) -> Tuple[int, int]:
    """Given the latest available year/month on the afisha,
    return the next calendar month to monitor for ticket drops.

    If latest_month is the current month, still returns the next one
    (not the current one — we monitor the *future* month).
    """
    return next_month(latest_year, latest_month)


def next_month_name_ru(month: int) -> str:
    names = [
        "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
        "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
    ]
    return names[month - 1]


def next_month_name_ru_genitive(month: int) -> str:
    names = [
        "января", "февраля", "марта", "апреля", "мая", "июня",
        "июля", "августа", "сентября", "октября", "ноября", "декабря",
    ]
    return names[month - 1]
