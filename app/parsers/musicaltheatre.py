"""
Parser module for Белорусский государственный академический музыкальный театр (musicaltheatre.by).

Ticket system: tce.by (same provider as RTBD, Kupalauski, BGMTeatr, etc.)
Tce.by base URL: https://tce.by/?base=NzY1ODNDOEEtQjBGNS00OUZCLTg5NjYtQkZEQ0IwRDdBODI2

Architecture note:
  The theatre's own afisha page (/afisha) only shows featured/current shows and
  does not contain a full parseable listing of all performances.  Therefore the
  parser obtains the complete show schedule directly from the tce.by "find" API,
  which returns all shows for this theatre with names, dates, times, and event_ids.

Flow:
  1. Fetch tce.by find API: index.php?view=shows&action=find&kind=text&base=...
  2. Parse the JSON response into ShowInfo objects.
  3. Filter by requested month.
  4. Reuse existing tce.by monitoring for seat checking.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import aiohttp
from bs4 import BeautifulSoup

from app.storage import ShowInfo
from app.anubis import is_anubis_page, ensure_passed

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

THEATRE_KEY = "Музыкальный"
_TCE_BASE_ID = "NzY1ODNDOEEtQjBGNS00OUZCLTg5NjYtQkZEQ0IwRDdBODI2"
_TCE_BASE_URL = f"https://tce.by/?base={_TCE_BASE_ID}"

_AFISHA_URL = "https://musicaltheatre.by/afisha"
_DISPLAY_NAME = "Белорусский государственный академический музыкальный театр (Музыкальный)"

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

    shows = await _fetch_shows_from_tce(session, year, month)
    if not shows:
        logger.info("No shows found for %s %d/%02d", _DISPLAY_NAME, year, month)
        return []

    logger.info(
        "Parsed %d shows for %s %d/%02d",
        len(shows), _DISPLAY_NAME, year, month,
    )
    return shows


async def _ensure_tce_session(
    session: aiohttp.ClientSession,
) -> bool:
    """Ensure the session can access tce.by without Anubis challenge."""
    try:
        async with session.get(
            _TCE_BASE_URL,
            headers=_BROWSER_HEADERS,
        ) as resp:
            html = await resp.text()
    except Exception:
        return False

    if not is_anubis_page(html):
        return True

    logger.info("Solving Anubis PoW for tce.by (base_id=%s) ...", _TCE_BASE_ID)
    return await ensure_passed(session, _TCE_BASE_URL)


async def _fetch_shows_from_tce(
    session: aiohttp.ClientSession,
    year: int,
    month: int,
) -> List[ShowInfo]:
    """Fetch all shows for this base from the tce.by find API and filter by month."""
    api_url = (
        "https://tce.by/index.php"
        f"?{urlencode({'view': 'shows', 'action': 'find', 'kind': 'text', 'base': _TCE_BASE_ID})}"
    )
    headers = {
        **_BROWSER_HEADERS,
        "Referer": _TCE_BASE_URL,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }

    payload = await _fetch_json(session, api_url, headers)
    if payload is None:
        return []

    data = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(data, list):
        return []

    shows: List[ShowInfo] = []
    for item in data:
        show = _parse_tce_item(item, year, month)
        if show:
            shows.append(show)

    return shows


def _parse_tce_item(
    item: Dict[str, Any],
    year: int,
    month: int,
) -> Optional[ShowInfo]:
    """Convert a single tce.by API item to ShowInfo, or None if month mismatch."""
    show_name_raw = item.get("show_name", "") or item.get("name", "") or ""
    title = show_name_raw.strip()
    if not title:
        return None

    event_id = str(item.get("bk_id", "") or item.get("id", "") or item.get("event_id", ""))
    if not event_id:
        return None

    bk_date = item.get("bk_date", "") or ""
    if not bk_date:
        return None

    # Date extraction: tce.by returns dates like "15.07.2026 19:00" or "15.07.2026"
    dm_match = re.match(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", bk_date)
    if not dm_match:
        return None

    day = int(dm_match.group(1))
    card_month = int(dm_match.group(2))
    card_year = int(dm_match.group(3))

    if card_month != month:
        return None

    date_str = f"{day:02d}.{card_month:02d}.{card_year}"

    time_str = "—"
    time_match = re.search(r"(\d{1,2}:\d{2})", bk_date)
    if time_match:
        time_str = time_match.group(1)

    buy_url = f"https://tce.by/shows.html?base={_TCE_BASE_ID}&data={event_id}"

    return ShowInfo(
        title=title,
        date_str=date_str,
        time_str=time_str,
        buy_url=buy_url,
        event_id=event_id,
        base_id=_TCE_BASE_ID,
        theatre_name=_DISPLAY_NAME,
        theatre_url=_AFISHA_URL,
    )


async def _fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
) -> Optional[dict]:
    """Fetch JSON, solving Anubis PoW if needed."""
    if not await _ensure_tce_session(session):
        return None

    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                return None
            text = await resp.text()
            if is_anubis_page(text):
                return None
            return json.loads(text)
    except Exception:
        return None


async def detect_available_months(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> set[int]:
    """Fetch tce.by API and collect months that have shows."""
    months_found: set[int] = set()

    api_url = (
        "https://tce.by/index.php"
        f"?{urlencode({'view': 'shows', 'action': 'find', 'kind': 'text', 'base': _TCE_BASE_ID})}"
    )
    headers = {
        **_BROWSER_HEADERS,
        "Referer": _TCE_BASE_URL,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }

    payload = await _fetch_json(session, api_url, headers)
    if payload is None:
        return months_found

    data = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(data, list):
        return months_found

    for item in data:
        bk_date = item.get("bk_date", "") or ""
        dm_match = re.match(r"\d{1,2}\.(\d{1,2})\.\d{4}", bk_date)
        if dm_match:
            months_found.add(int(dm_match.group(1)))

    return months_found
