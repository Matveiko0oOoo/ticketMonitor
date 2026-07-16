"""
Parser module for Нацыянальны акадэмічны драматычны тэатр імя М.Горкага (rustheatre.by).

Ticket system: tce.by (primary), 24afisha.by (secondary), ticketpro.by (secondary)
Afisha source: https://www.rustheatre.by/afisha.html (+ month-specific articles)
Tce.by base URL: https://tce.by/?base=RkQ5NUE2MkEtQzQ1NS00NTY5LTg5RkEtNThBMDUzNDVCNkJG

Architecture note:
  The afisha is a static HTML table on a Joomla site.  Each month is a separate
  article linked from the main afisha page.  Show titles and times are NOT
  present in the afisha HTML — only a transliterated image alt-text.  Proper
  show names and times are obtained from the tce.by "find" API (by matching
  event_id), which also serves as the primary ticket provider.

Flow:
  1. Fetch the afisha page (main or month-specific article).
  2. Parse the show table: extract date, venue, tce.by event_id from ticket links.
  3. Fetch tce.by "find" API to get proper show names + times.
  4. Match by event_id, build ShowInfo objects.
  5. Reuse existing tce.by monitoring for seat checking.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode, urlparse, parse_qs

import aiohttp
from bs4 import BeautifulSoup

from app.storage import ShowInfo
from app.anubis import is_anubis_page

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

THEATRE_KEY = "Горкага"
_TCE_BASE_ID = "RkQ5NUE2MkEtQzQ1NS00NTY5LTg5RkEtNThBMDUzNDVCNkJG"
_TCE_BASE_URL = f"https://tce.by/?base={_TCE_BASE_ID}"

_AFISHA_URL = "https://www.rustheatre.by/afisha.html"
_DISPLAY_NAME = "Нацыянальны акадэмічны драматычны тэатр імя М. Горкага (Горкага)"

THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": _AFISHA_URL,
        "display_name": _DISPLAY_NAME,
    },
}

_MONTH_GENITIVE: Dict[str, int] = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

_MONTH_NOMINATIVE: Dict[str, int] = {
    "январь": 1, "февраль": 2, "март": 3, "апрель": 4,
    "май": 5, "июнь": 6, "июль": 7, "август": 8,
    "сентябрь": 9, "октябрь": 10, "ноябрь": 11, "декабрь": 12,
}


async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    logger.info("Fetching afisha: %s (month=%d/%02d)", _DISPLAY_NAME, year, month)

    afisha_url = await _resolve_month_url(session, month)
    if not afisha_url:
        logger.warning("Could not find afisha URL for month %d", month)
        return []

    html = await _fetch_page(session, afisha_url)
    if not html:
        return []

    shows = _parse_afisha_html(html, month, year)
    if not shows:
        return []

    await _enrich_with_tce_names(session, shows)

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
                "Referer": "https://www.rustheatre.by/",
            },
        ) as resp:
            if resp.status != 200:
                logger.warning("HTTP %d for %s", resp.status, url)
                return None
            return await resp.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching %s: %s", url, exc)
        return None


async def _resolve_month_url(
    session: aiohttp.ClientSession,
    target_month: int,
) -> Optional[str]:
    """Find the afisha article URL for the given month.

    The main afisha page (/afisha.html) shows the current month by default.
    Other months have separate article links like
    /afisha/27-afisha/1611-afisha2.html.
    """
    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return None

    soup = BeautifulSoup(html, "html.parser")
    # Find month navigation links
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(strip=True).lower()
        # Navigation links look like: СЕНТЯБРЬ 2026
        for m_name, m_num in _MONTH_NOMINATIVE.items():
            if m_name in text and m_num == target_month:
                full_url = href if href.startswith("http") else f"https://www.rustheatre.by{href}"
                return full_url

    # If target month is the default (first in nav = current), use main URL
    first_month = _find_first_month(soup)
    if first_month == target_month:
        return _AFISHA_URL

    return None


def _find_first_month(soup: BeautifulSoup) -> Optional[int]:
    """Return the month number of the first month mentioned in document order."""
    for el in soup.find_all(["strong", "span", "a"]):
        text = el.get_text(strip=True).lower()
        for m_name, m_num in _MONTH_NOMINATIVE.items():
            if m_name in text and re.search(r'\d{4}', text):
                return m_num
    return None


def _parse_afisha_html(
    html: str,
    target_month: int,
    year: int,
) -> List[ShowInfo]:
    soup = BeautifulSoup(html, "html.parser")
    content = soup.find("div", class_="art-postcontent")
    if not content:
        logger.warning("Could not find art-postcontent div")
        return []

    table = content.find("table")
    if not table:
        logger.warning("Could not find show table in afisha")
        return []

    shows: List[ShowInfo] = []

    for row in table.find_all("tr"):
        for cell in row.find_all("td"):
            try:
                show = _parse_show_cell(cell, target_month, year)
                if show:
                    shows.append(show)
            except Exception:
                logger.debug("Skipping malformed show cell", exc_info=True)

    return shows


def _parse_show_cell(
    cell: BeautifulSoup,
    target_month: int,
    year: int,
) -> Optional[ShowInfo]:
    """Parse a single table cell (one show) into a ShowInfo."""

    # ── Date ────────────────────────────────────────────────────────────
    strong = cell.find("strong")
    if not strong:
        return None
    date_text = strong.get_text(strip=True)
    dm_match = re.match(r"(\d{1,2})\s+([А-Яа-яёЁ]+)", date_text)
    if not dm_match:
        return None

    day = int(dm_match.group(1))
    month_name = dm_match.group(2).lower()
    card_month = _MONTH_GENITIVE.get(month_name)
    if not card_month or card_month != target_month:
        return None

    date_str = f"{day:02d}.{card_month:02d}.{year}"

    # ── Ticket links ────────────────────────────────────────────────────
    ticket_links: Dict[str, str] = {}
    for a in cell.find_all("a", href=True):
        href = a["href"]
        if "tce.by" in href:
            ticket_links["tce"] = href
        elif "24afisha.by" in href:
            ticket_links["24afisha"] = href
        elif "ticketpro.by" in href:
            ticket_links["ticketpro"] = href

    tce_url = ticket_links.get("tce", "")
    event_id = ""
    base_id = _TCE_BASE_ID
    buy_url = ""

    if tce_url:
        parsed = urlparse(tce_url)
        qs = parse_qs(parsed.query)
        event_id = qs.get("data", [""])[0]
        buy_url = tce_url
    elif ticket_links:
        buy_url = next(iter(ticket_links.values()))
        logger.debug("No tce.by link for show on %s — using %s", date_str, buy_url)

    # ── Title (placeholder — will be enriched via tce.by API) ────────────
    img = cell.find("img")
    title = (img.get("alt") or "").strip() if img else ""

    return ShowInfo(
        title=title,
        date_str=date_str,
        time_str="—",
        buy_url=buy_url,
        event_id=event_id,
        base_id=base_id,
        theatre_name=_DISPLAY_NAME,
        theatre_url=_AFISHA_URL,
    )


async def _enrich_with_tce_names(
    session: aiohttp.ClientSession,
    shows: List[ShowInfo],
) -> None:
    """Fetch proper show names + times from tce.by find API and match by event_id."""
    known_ids = {s.event_id for s in shows if s.event_id}
    if not known_ids:
        return

    tce_shows = await _fetch_tce_catalog(session)
    if not tce_shows:
        return

    id_map: Dict[str, Dict[str, Any]] = {}
    for item in tce_shows:
        eid = str(item.get("bk_id", ""))
        if eid:
            id_map[eid] = item

    enriched = 0
    for show in shows:
        if show.event_id in id_map:
            item = id_map[show.event_id]
            raw_title = item.get("show_name") or ""
            # Clean tce.by title: strip age suffix, then quotes
            title = raw_title.strip()
            title = re.sub(r'\s*\(\d+\+\)\s*$', '', title)
            title = re.sub(r'^[«"„\s]+|[»"“\s]+$', '', title).strip()
            if title:
                show.title = title

            bk_date = item.get("bk_date") or ""
            time_match = re.search(r"(\d{1,2}:\d{2})", bk_date)
            if time_match:
                show.time_str = time_match.group(1)

            enriched += 1

    if enriched:
        logger.info("Enriched %d shows with tce.by names/times", enriched)


async def _fetch_tce_catalog(
    session: aiohttp.ClientSession,
) -> List[Dict[str, Any]]:
    """Fetch all shows for this base via tce.by find API (kind=text)."""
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

    payload = await _fetch_json_with_pow(session, api_url, headers)
    if payload is None:
        return []

    data = payload.get("data", []) if isinstance(payload, dict) else []
    return data if isinstance(data, list) else []


async def _fetch_json_with_pow(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
) -> Optional[dict]:
    """Fetch JSON, solving Anubis PoW if needed."""
    from app.anubis import ensure_passed

    # Ensure session can access tce.by
    await ensure_passed(session, _TCE_BASE_URL)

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
    """Scan afisha page navigation tabs for available months."""
    months_found: set[int] = set()

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return months_found

    soup = BeautifulSoup(html, "html.parser")

    # Check the tabs on the afisha page
    for a in soup.find_all("a", href=True):
        text = a.get_text(strip=True).lower()
        for m_name, m_num in _MONTH_NOMINATIVE.items():
            if m_name in text:
                months_found.add(m_num)

    # The currently-shown month may not have a link (just a <span>)
    for el in soup.find_all(["span", "strong"]):
        text = el.get_text(strip=True).lower()
        for m_name, m_num in _MONTH_GENITIVE.items():
            if m_name in text:
                months_found.add(m_num)

    return months_found
