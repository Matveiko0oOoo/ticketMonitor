"""
Parser module for Белорусский государственный молодёжный театр (bgmteatr.by).

Ticket system: tce.by (same provider as RTBD)
Afisha source: https://bgmteatr.by/afisha-i-bilety/
Tce.by base URL: https://tce.by/?base=OUMzMjg2NzUtMjhCNC00MzFBLUExMzYtMDAzREU5MTgzQTdF

Flow:
  1. Parse the theatre's afisha page for show metadata (title, date, time).
  2. Fetch tce.by show listing for the base_id to extract event_ids.
  3. Match shows by title and date, build ShowInfo objects.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional
from urllib.parse import urlencode, urlparse, parse_qs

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

THEATRE_KEY = "БГМТ"
_TCE_BASE_ID = "OUMzMjg2NzUtMjhCNC00MzFBLUExMzYtMDAzREU5MTgzQTdF"
_TCE_BASE_URL = f"https://tce.by/?base={_TCE_BASE_ID}"

_AFISHA_URL = "https://bgmteatr.by/afisha-i-bilety/"
_DISPLAY_NAME = "Белорусский государственный молодёжный театр (БГМТ)"

THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": _AFISHA_URL,
        "display_name": _DISPLAY_NAME,
    },
}

_MONTH_MAP_RU: Dict[str, str] = {
    "января": "01", "февраля": "02", "марта": "03",
    "апреля": "04", "мая": "05", "июня": "06",
    "июля": "07", "августа": "08", "сентября": "09",
    "октября": "10", "ноября": "11", "декабря": "12",
}


async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    logger.info("Fetching afisha: %s (month=%d/%02d)", _DISPLAY_NAME, year, month)

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return []

    shows = _parse_afisha_html(html, month, year)
    if not shows:
        logger.info("No shows found for %s %d/%02d", _DISPLAY_NAME, year, month)
        return []

    await _enrich_with_event_ids(session, shows)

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
                "Referer": "https://bgmteatr.by/",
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
    target_month: int,
    year: int,
) -> List[ShowInfo]:
    soup = BeautifulSoup(html, "html.parser")
    shows: List[ShowInfo] = []

    # Each show is an elementor-top-section with two 50% columns:
    #   left  = date + poster image
    #   right = author, title, genre, time, hall, age
    for section in soup.find_all("section", class_="elementor-top-section"):
        container = section.find("div", class_="elementor-container")
        if not container:
            continue
        columns = container.find_all(
            "div", class_="elementor-column", recursive=False,
        )
        if len(columns) < 2:
            continue

        left = columns[0]
        right = columns[1]

        # ── Parse date from left column ─────────────────────────────────
        text_els = left.find_all(
            "div", class_="elementor-widget-text-editor",
        )
        day_str = ""
        month_name = ""
        for el in text_els:
            raw = el.get_text(strip=True)
            if raw.isdigit():
                day_str = raw
            elif any(m in raw.lower() for m in _MONTH_MAP_RU):
                month_name = raw.lower()

        if not day_str or not month_name:
            continue

        month_clean = ""
        for m_name in _MONTH_MAP_RU:
            if m_name in month_name:
                month_clean = m_name
                break
        if not month_clean:
            continue

        month_num = int(_MONTH_MAP_RU[month_clean])
        if month_num != target_month:
            continue

        date_str = f"{int(day_str):02d}.{_MONTH_MAP_RU[month_clean]}.{year}"

        # ── Parse title + time from right column ───────────────────────
        title = ""
        time_str = ""
        for el in right.find_all(
            "div", class_="elementor-widget-text-editor",
        ):
            raw = el.get_text(strip=True)
            if not raw:
                continue
            if re.match(r"^\d{1,2}:\d{2}$", raw):
                time_str = raw
            link = el.find("a", href=True)
            if link and "bgmteatr.by" in link["href"]:
                title = link.get_text(strip=True)

        if not title:
            continue

        shows.append(ShowInfo(
            title=title,
            date_str=date_str,
            time_str=time_str or "—",
            buy_url="",
            event_id="",
            base_id=_TCE_BASE_ID,
            theatre_name=_DISPLAY_NAME,
            theatre_url=_AFISHA_URL,
        ))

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


async def _enrich_with_event_ids(
    session: aiohttp.ClientSession,
    shows: List[ShowInfo],
) -> None:
    """Fetch tce.by theatre page and match shows by title to get event_ids."""
    if not shows:
        return

    unknown_shows = {
        _normalize_title(s.title): s
        for s in shows if not s.event_id
    }
    if not unknown_shows:
        return

    logger.info(
        "Fetching tce.by theatre page for event_id lookup (%d shows)...",
        len(unknown_shows),
    )

    # Ensure tce.by session is ready (solve PoW if needed)
    if not await _ensure_tce_session(session):
        logger.warning("Could not establish tce.by session for event_id lookup")
        return

    total = len(unknown_shows)
    found = await _match_via_api(session, unknown_shows)
    if found == total:
        return

    await _match_via_html(session, unknown_shows)


async def _match_via_api(
    session: aiohttp.ClientSession,
    unknown: Dict[str, ShowInfo],
) -> int:
    """Try listing shows via tce.by index.php?view=shows&action=find API."""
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
        return 0

    data = payload.get("data", []) if isinstance(payload, dict) else []
    if not data:
        return 0

    found = 0
    for item in data:
        show_name_raw = item.get("show_name", "") or item.get("name", "") or ""
        show_name = _normalize_title(show_name_raw)
        bk_date_raw = item.get("bk_date", "") or ""
        event_id_raw = str(item.get("bk_id", "") or item.get("id", "") or item.get("event_id", ""))

        if show_name in unknown:
            show = unknown.pop(show_name)
            if event_id_raw:
                show.event_id = event_id_raw
                show.buy_url = (
                    f"https://tce.by/shows.html"
                    f"?base={_TCE_BASE_ID}&data={event_id_raw}"
                )
                found += 1
                continue

        # Try matching by date if title match fails
        if not event_id_raw:
            continue

    if found:
        logger.info("Matched %d/%d shows via tce.by API", found, len(unknown) + found)
    return found


async def _match_via_html(
    session: aiohttp.ClientSession,
    unknown: Dict[str, ShowInfo],
) -> None:
    """Fallback: scrape tce.by theatre page for show links with event_ids."""
    html = await _fetch_page(session, _TCE_BASE_URL)
    if not html or is_anubis_page(html):
        return

    soup = BeautifulSoup(html, "html.parser")
    found = 0

    for link in soup.find_all("a", href=re.compile(r"shows\.html")):
        href = link.get("href", "")
        event_id = _extract_param(href, "data")
        title = _normalize_title(link.get_text(strip=True))

        if event_id and title in unknown:
            show = unknown.pop(title)
            show.event_id = event_id
            show.buy_url = (
                f"https://tce.by/shows.html"
                f"?base={_TCE_BASE_ID}&data={event_id}"
            )
            found += 1

    if found:
        logger.info("Matched %d/%d shows via HTML parsing", found, len(unknown) + found)
    else:
        logger.warning("Could not match any shows on tce.by — event_ids missing")


def _extract_param(url: str, param: str) -> str:
    try:
        qs = parse_qs(urlparse(url).query)
        return qs.get(param, [""])[0]
    except Exception:
        return ""


def _normalize_title(title: str) -> str:
    cleaned = re.sub(r'\s+', ' ', title).strip().strip('"\'')
    cleaned = re.sub(r'[.\s]+$', '', cleaned)
    return cleaned.strip().lower()


async def _fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
) -> Optional[dict]:
    try:
        async with session.get(url, headers=headers) as resp:
            if resp.status != 200:
                return None
            text = await resp.text()
            if is_anubis_page(text):
                return None
            import json
            return json.loads(text)
    except Exception:
        return None


async def detect_available_months(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> set[int]:
    months_found: set[int] = set()

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return months_found

    soup = BeautifulSoup(html, "html.parser")

    for section in soup.find_all("section", class_="elementor-top-section"):
        container = section.find("div", class_="elementor-container")
        if not container:
            continue
        columns = container.find_all(
            "div", class_="elementor-column", recursive=False,
        )
        if len(columns) < 2:
            continue

        left = columns[0]
        for el in left.find_all("div", class_="elementor-widget-text-editor"):
            raw = el.get_text(strip=True).lower()
            for m_name, m_num in _MONTH_MAP_RU.items():
                if m_name in raw:
                    months_found.add(int(m_num))

    return months_found
