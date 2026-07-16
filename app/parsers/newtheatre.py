"""
Parser module for "Новый драматический театр" (newtheatre.by).

Ticket system: 24afisha.by / 24guru.by (Arcom Group)
Data source: webgate.24guru.by API (sync/performances)
  - Returns all performances with sessions (dates, times, prices, sale status)
  - No individual seat-level data available via public API

Stage 1 — Afisha: Fetch performance list from webgate API, filter by month.
Stage 2 — Seats: Check session sale status via webgate API.
  - isSaleOpen=True → tickets on sale, return synthetic seat with price range
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

import aiohttp

from app.storage import ShowInfo

logger = logging.getLogger(__name__)

THEATRE_KEY = "Новый драматический"
THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": "https://newtheatre.by/events",
        "display_name": "Новый драматический театр",
        "api_sync_url": (
            "https://webgate.24guru.by/api/v3/sync/data/performances"
            "?key=YKPujgY8DSDofjRUvsyktd5FsK5xWUEVWkOteuaqXtY"
        ),
    },
}


async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    config = THEATRES[theatre_key]
    api_url = config["api_sync_url"]
    theatre_name = config["display_name"]
    theatre_url = config["afisha_url"]

    logger.info("Fetching afisha: %s (month=%d/%02d)", theatre_name, year, month)

    try:
        async with session.get(api_url) as resp:
            if resp.status != 200:
                logger.warning("API returned HTTP %d for %s", resp.status, api_url)
                return []
            payload = await resp.json()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching afisha from %s: %s", api_url, exc)
        return []

    data: List[dict] = payload.get("data", [])
    if not data:
        logger.warning("Empty data from API for %s", theatre_name)
        return []

    shows: List[ShowInfo] = []

    for item in data:
        performance: dict = item.get("performance", {})
        sessions: List[dict] = item.get("sessions", [])

        perf_name = performance.get("name", "").strip()
        perf_id = str(performance.get("id", ""))

        if not perf_name or not sessions:
            continue

        for session_item in sessions:
            if session_item.get("deletedAt") is not None:
                continue

            sid = session_item.get("id")
            date_str = session_item.get("timeSpendingDateStr", "")
            time_str = session_item.get("timeSpendingTimeStr", "")
            is_sale_open = session_item.get("isSaleOpen", False)

            if not sid or not date_str:
                continue

            session_month = _extract_month_from_date(date_str)
            if session_month is None or session_month != month:
                continue

            buy_url = (
                f"https://saleframe.24afisha.by/"
                f"?sid={sid}&distributor_company_id=233"
            )

            shows.append(ShowInfo(
                title=perf_name,
                date_str=date_str,
                time_str=time_str or "—",
                buy_url=buy_url,
                event_id=str(sid),
                base_id=perf_id,
                theatre_name=theatre_name,
                theatre_url=theatre_url,
            ))

            logger.debug(
                "Found show: %s | %s %s | sid=%s | sale=%s",
                perf_name, date_str, time_str, sid, is_sale_open,
            )

    logger.info("Parsed %d shows for %s %d/%02d", len(shows), theatre_name, year, month)
    return shows


def _extract_month_from_date(date_str: str) -> Optional[int]:
    try:
        parts = date_str.split(".")
        if len(parts) == 3:
            return int(parts[1])
    except (ValueError, IndexError):
        pass
    return None


# ---------------------------------------------------------------------------
# Month detection for keyboard builder
# ---------------------------------------------------------------------------
async def detect_available_months(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> set[int]:
    config = THEATRES[theatre_key]
    api_url = config["api_sync_url"]
    months_found: set[int] = set()

    try:
        async with session.get(api_url) as resp:
            if resp.status != 200:
                return months_found
            payload = await resp.json()
    except Exception:
        return months_found

    data: List[dict] = payload.get("data", [])
    for item in data:
        sessions: List[dict] = item.get("sessions", [])
        for s in sessions:
            if s.get("deletedAt") is not None:
                continue
            date_str = s.get("timeSpendingDateStr", "")
            m = _extract_month_from_date(date_str)
            if m:
                months_found.add(m)

    return months_found


# ---------------------------------------------------------------------------
# Stage 2: Seat availability check
# ---------------------------------------------------------------------------
async def fetch_seats(
    session: aiohttp.ClientSession,
    show: ShowInfo,
) -> Optional[List[dict]]:
    logger.info(
        "Checking seats for '%s' | sid=%s", show.title, show.event_id,
    )

    session_data = await _fetch_session_by_sid(session, show.event_id)
    if session_data is None:
        logger.warning("Session not found for sid=%s", show.event_id)
        return None

    is_sale_open = session_data.get("isSaleOpen", False)
    is_booking = session_data.get("isBooking", False)
    min_price_cents = session_data.get("minPrice", 0)
    max_price_cents = session_data.get("maxPrice", 0)

    min_price = min_price_cents / 100.0 if min_price_cents else 0
    max_price = max_price_cents / 100.0 if max_price_cents else 0

    if not is_sale_open and not is_booking:
        logger.info("No seats for sid=%s (sale closed)", show.event_id)
        return []

    logger.info(
        "Seats available for '%s': price %.0f-%.0f BYN, sale=%s, booking=%s",
        show.title, min_price, max_price, is_sale_open, is_booking,
    )

    return [
        {
            "price": max_price if max_price > min_price else min_price,
            "zone": "Основной зал",
            "id": show.event_id,
            "seat_number": "",
            "min_price": min_price,
            "max_price": max_price,
        },
    ]


async def _fetch_session_by_sid(
    session: aiohttp.ClientSession,
    sid: str,
) -> Optional[dict]:
    config = THEATRES[THEATRE_KEY]
    api_url = config["api_sync_url"]

    try:
        async with session.get(api_url) as resp:
            if resp.status != 200:
                return None
            payload = await resp.json()
    except Exception as exc:
        logger.error("Error fetching session by sid=%s: %s", sid, exc)
        return None

    data: List[dict] = payload.get("data", [])
    for item in data:
        sessions: List[dict] = item.get("sessions", [])
        for s in sessions:
            if str(s.get("id", "")) == sid:
                return s

    return None


# ---------------------------------------------------------------------------
# Notification text builder
# ---------------------------------------------------------------------------
def build_notification_text(show: ShowInfo, seats: List[dict]) -> str:
    min_prices = [s.get("min_price", 0) for s in seats if s.get("min_price")]
    max_prices = [s.get("max_price", 0) for s in seats if s.get("max_price")]

    if min_prices and max_prices:
        price_range = f"{min(min_prices):.0f} — {max(max_prices):.0f} BYN"
    else:
        prices = [s.get("price", 0) for s in seats if s.get("price")]
        price_range = (
            f"{min(prices):.0f} — {max(prices):.0f} BYN" if prices else "цена уточняется"
        )

    date_time = show.date_str
    if show.time_str and show.time_str != "—":
        date_time = f"{show.date_str} в {show.time_str}"

    return (
        "📌 <b>Появились билеты</b>\n\n"
        f"<b>Театр:</b> {show.theatre_name}\n"
        f"<b>Спектакль:</b> {show.title}\n"
        f"<b>Дата и время:</b> {date_time}\n"
        f"<b>Цена:</b> {price_range}\n"
        f"<b>Статус:</b> в продаже\n\n"
        f'<a href="{show.buy_url}">Перейти к оформлению</a>'
    )
