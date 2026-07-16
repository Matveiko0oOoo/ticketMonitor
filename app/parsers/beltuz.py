"""
Parser module for Беларускі дзяржаўны тэатр юнага гледача (beltuz.by).

Ticket system: tce.by (same provider as RTBD, Kupalauski, BGMTeatr, etc.)
Afisha source: https://beltuz.by/ru/afisha?page=N (Next.js SSR)
Tce.by base URL: https://tce.by/?base=RUMxRjFDNzgtRkRDOS00NjI3LTg3QzAtMTlFOTk0MkNEQ0Yy

Architecture note:
  The afisha page is a Next.js application that embeds all show data in a
  __NEXT_DATA__ JSON script tag (CSS-module hashed class names make HTML
  parsing impractical).  Each page has 15 items; total = 32 items across 3
  pages.  No server-side month filter is available, so all pages are fetched
  and filtered in Python.

Flow:
  1. Fetch all pages of the afisha (page 1, 2, 3 …) in a loop.
  2. Extract show data from the __NEXT_DATA__ script tag.
  3. Build ShowInfo objects with tce.by buy_urls using ticketId.
  4. Reuse existing tce.by monitoring for seat checking.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

import aiohttp
from bs4 import BeautifulSoup

from app.storage import ShowInfo

logger = logging.getLogger(__name__)

_BROWSER_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

THEATRE_KEY = "ТЮЗ"
_TCE_BASE_ID = "RUMxRjFDNzgtRkRDOS00NjI3LTg3QzAtMTlFOTk0MkNEQ0Yy"

_AFISHA_URL = "https://beltuz.by/ru/afisha"
_DISPLAY_NAME = "Беларускі дзяржаўны тэатр юнага гледача (ТЮЗ)"

THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": _AFISHA_URL,
        "display_name": _DISPLAY_NAME,
    },
}


async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    logger.info("Fetching afisha: %s (month=%d/%02d)", _DISPLAY_NAME, year, month)

    all_shows: List[ShowInfo] = []
    page = 1

    while True:
        url = f"{_AFISHA_URL}?page={page}"
        html = await _fetch_page(session, url)
        if not html:
            break

        items = _extract_page_items(html)
        if not items:
            logger.info("No more items at page %d — stopping pagination", page)
            break

        logger.info("Page %d: %d items", page, len(items))

        for item in items:
            show = _parse_item(item, year, month)
            if show:
                all_shows.append(show)

        page += 1

        # Safety limit
        if page > 20:
            logger.warning("Pagination safety limit reached (20 pages)")
            break

    logger.info(
        "Parsed %d shows for %s %d/%02d (after filtering)",
        len(all_shows), _DISPLAY_NAME, year, month,
    )
    return all_shows


async def _fetch_page(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    try:
        async with session.get(
            url,
            headers={
                **_BROWSER_HEADERS,
                "Referer": "https://beltuz.by/",
            },
        ) as resp:
            if resp.status != 200:
                logger.warning("HTTP %d for %s", resp.status, url)
                return None
            return await resp.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching %s: %s", url, exc)
        return None


def _extract_page_items(html: str) -> List[Dict[str, Any]]:
    """Parse __NEXT_DATA__ JSON and return the list of afisha items."""
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        logger.warning("No __NEXT_DATA__ script tag found")
        return []

    try:
        payload = json.loads(script.string)
    except json.JSONDecodeError as exc:
        logger.error("Failed to parse __NEXT_DATA__ JSON: %s", exc)
        return []

    afisha = (
        payload
        .get("props", {})
        .get("pageProps", {})
        .get("afisha", {})
    )
    items = afisha.get("items", [])
    if not isinstance(items, list):
        return []
    return items


def _parse_item(
    item: Dict[str, Any],
    year: int,
    month: int,
) -> Optional[ShowInfo]:
    """Convert a single afisha JSON item to ShowInfo, or None if month mismatch."""
    repertoire = item.get("repertoire", {}) or {}
    title = (repertoire.get("title") or "").strip()
    if not title:
        return None

    date_raw = (item.get("date") or "").strip()
    dm_match = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", date_raw)
    if not dm_match:
        return None

    day = int(dm_match.group(1))
    card_month = int(dm_match.group(2))
    card_year = int(dm_match.group(3))

    if card_month != month:
        return None

    date_str = f"{day:02d}.{card_month:02d}.{card_year}"

    times = item.get("time") or []
    time_str = times[0] if times else "—"

    ticket_id = str(item.get("ticketId") or "")
    base_id = _TCE_BASE_ID

    if ticket_id:
        buy_url = (
            f"https://tce.by/shows.html"
            f"?base={base_id}&data={ticket_id}"
        )
        event_id = ticket_id
    else:
        buy_url = ""
        event_id = ""

    return ShowInfo(
        title=title,
        date_str=date_str,
        time_str=time_str,
        buy_url=buy_url,
        event_id=event_id,
        base_id=base_id,
        theatre_name=_DISPLAY_NAME,
        theatre_url=_AFISHA_URL,
    )


async def detect_available_months(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> set[int]:
    """Scan all pages for which months have shows."""
    months_found: set[int] = set()
    page = 1

    while True:
        url = f"{_AFISHA_URL}?page={page}"
        html = await _fetch_page(session, url)
        if not html:
            break

        items = _extract_page_items(html)
        if not items:
            break

        for item in items:
            date_raw = (item.get("date") or "").strip()
            dm_match = re.match(r"\d{1,2}/(\d{1,2})/\d{4}", date_raw)
            if dm_match:
                months_found.add(int(dm_match.group(1)))

        page += 1
        if page > 20:
            break

    return months_found
