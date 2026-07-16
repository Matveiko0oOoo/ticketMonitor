"""
Parser module for Нацыянальны акадэмічны тэатр імя Янкі Купалы (kupalauski.by).

Ticket system: tce.by (same provider as RTBD, BGMTeatr, etc.)
Afisha source: https://kupalauski.by/afisha/ (supports ?month=YYYY-MM filtering)
Tce.by base URL: https://tce.by/?base=QzVDQkNGM0ItQ0U5OC00OUEzLTk2RkUtQkIxRTAyRTczQkI2

Flow:
  1. Fetch afisha page (with month filter if needed).
  2. Parse show cards: title, date (dd.mm), time, tce.by buy URL.
  3. Extract event_id and base_id from the tce.by link.
  4. Return ShowInfo objects — no enrichment needed (event_ids are on-page).
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional
from urllib.parse import urlparse, parse_qs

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
    "Accept-Language": "be-BY,ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

THEATRE_KEY = "Купалаўскі"
_TCE_BASE_ID = "QzVDQkNGM0ItQ0U5OC00OUEzLTk2RkUtQkIxRTAyRTczQkI2"

_AFISHA_URL = "https://kupalauski.by/afisha/"
_DISPLAY_NAME = "Нацыянальны акадэмічны тэатр імя Янкі Купалы (Купалаўскі)"

THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": _AFISHA_URL,
        "display_name": _DISPLAY_NAME,
    },
}

_MONTH_NAMES_BY: Dict[str, int] = {
    "студзень": 1, "люты": 2, "сакавік": 3,
    "красавік": 4, "май": 5, "чэрвень": 6,
    "ліпень": 7, "жнівень": 8, "верасень": 9,
    "кастрычнік": 10, "лістапад": 11, "снежань": 12,
}


async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    logger.info("Fetching afisha: %s (month=%d/%02d)", _DISPLAY_NAME, year, month)

    url = f"{_AFISHA_URL}?month={year}-{month:02d}"
    html = await _fetch_page(session, url)
    if not html:
        return []

    shows = _parse_afisha_html(html, year, month)
    logger.info(
        "Parsed %d shows for %s %d/%02d",
        len(shows), _DISPLAY_NAME, year, month,
    )
    return shows


async def _fetch_page(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    try:
        async with session.get(
            url,
            headers={
                **_BROWSER_HEADERS,
                "Referer": "https://kupalauski.by/",
            },
        ) as resp:
            if resp.status != 200:
                logger.warning("HTTP %d for %s", resp.status, url)
                return None
            return await resp.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching %s: %s", url, exc)
        return None


def _parse_afisha_html(
    html: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    soup = BeautifulSoup(html, "html.parser")
    shows: List[ShowInfo] = []

    for item in soup.find_all("div", class_="afisha__inner-item"):
        try:
            show = _parse_single_card(item, year, month)
            if show:
                shows.append(show)
        except Exception:
            logger.debug("Skipping malformed show card", exc_info=True)

    return shows


def _parse_single_card(
    item: BeautifulSoup,
    year: int,
    month: int,
) -> Optional[ShowInfo]:
    title_el = item.find("div", class_="afisha__item-title")
    if not title_el:
        return None
    title_link = title_el.find("a")
    title = (title_link or title_el).get_text(strip=True)
    if not title:
        return None

    # ── Date ────────────────────────────────────────────────────────────
    dates_el = item.find("div", class_="afisha__dates")
    date_link = dates_el.find("a") if dates_el else None
    if not date_link:
        return None
    date_text = date_link.get_text(strip=True)

    dm_match = re.match(r"(\d{1,2})\.(\d{1,2})", date_text)
    if not dm_match:
        return None
    day = int(dm_match.group(1))
    card_month = int(dm_match.group(2))

    if card_month != month:
        return None

    date_str = f"{day:02d}.{card_month:02d}.{year}"

    # ── Time ────────────────────────────────────────────────────────────
    time_el = item.find("div", class_="afisha__time")
    time_str = time_el.get_text(strip=True) if time_el else "—"

    # ── Ticket URL → event_id + base_id ─────────────────────────────────
    buy_url = date_link.get("href", "")
    event_id = ""
    base_id = _TCE_BASE_ID
    if "tce.by" in buy_url:
        parsed = urlparse(buy_url)
        qs = parse_qs(parsed.query)
        event_id = qs.get("data", [""])[0]
    else:
        logger.debug("Non-tce.by ticket link for '%s': %s", title, buy_url)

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
    months_found: set[int] = set()

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return months_found

    soup = BeautifulSoup(html, "html.parser")
    nav = soup.find("div", class_="afisha__nav")
    if not nav:
        return months_found

    for slide in nav.find_all("li", class_="afisha__nav-item"):
        link = slide.find("a", href=True)
        if not link:
            continue
        href = link.get("href", "")
        m = re.search(r"month=(\d{4})-(\d{2})", href)
        if m:
            months_found.add(int(m.group(2)))

    return months_found
