"""
Two-stage parser:
  Stage 1 — Fetch theatre poster (afisha) via BeautifulSoup4.
  Stage 2 — Poll the hidden tce.by JSON API for seat availability.

The tce.by widget loads seat data from:
  GET https://tce.by/tcews/get_seats.html?base={BASE_ID}&data={EVENT_ID}
Response JSON shape:
  {
    "data": [
      {"id": 1234, "pzone_id": 5, "x": 10, "y": 20, "price": 25.0, ...},
      ...
    ]
  }
An empty "data" array means no seats are available.

Note: Both rtbd.by and tce.by employ bot-protection (Cloudflare / Anubis PoW).
We counter this by:
  - Sending a realistic browser User-Agent header.
  - Sending Referer and Accept-Language headers.
  - Using aiohttp with a shared session (keep-alive + cookie jar).
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import aiohttp
from bs4 import BeautifulSoup

from app.storage import ShowInfo

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
TCE_SEATS_API = "https://tce.by/tcews/get_seats.html"

THEATRES: Dict[str, Dict[str, str]] = {
    "РТБД": {
        "afisha_url": "https://rtbd.by/afisha/",
        "display_name": "Республиканский театр белорусской драматургии (РТБД)",
    },
}

# Realistic browser headers to avoid bot-protection blocks
_BASE_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


# ---------------------------------------------------------------------------
# HTTP session factory (call once, reuse across the lifetime of the app)
# ---------------------------------------------------------------------------
def build_session(timeout_sec: int = 30) -> aiohttp.ClientSession:
    """Create a shared aiohttp session with browser-like defaults."""
    connector = aiohttp.TCPConnector(ssl=True)
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    return aiohttp.ClientSession(
        headers=_BASE_HEADERS,
        connector=connector,
        timeout=timeout,
        cookie_jar=aiohttp.CookieJar(),
        raise_for_status=False,
    )


# ---------------------------------------------------------------------------
# Stage 1: Parse theatre poster (afisha)
# ---------------------------------------------------------------------------
async def fetch_afisha(
    session: aiohttp.ClientSession,
    theatre_key: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    """
    Fetch and parse the theatre's afisha page for a given month.

    Returns a list of ShowInfo objects for shows that have a tce.by buy link.
    The afisha URL is constructed with month/year query parameters:
      https://rtbd.by/afisha/?month=YYYY-MM
    """
    config = THEATRES[theatre_key]
    afisha_url = config["afisha_url"]
    theatre_name = config["display_name"]

    month_param = f"{year}-{month:02d}"
    url = f"{afisha_url}?month={month_param}"

    logger.info("Fetching afisha: %s", url)

    try:
        async with session.get(
            url,
            headers={"Referer": "https://rtbd.by/"},
        ) as resp:
            if resp.status != 200:
                logger.warning(
                    "Afisha fetch returned HTTP %d for %s", resp.status, url
                )
                return []
            html = await resp.text()
    except aiohttp.ClientError as exc:
        logger.error("ClientError fetching afisha %s: %s", url, exc)
        return []
    except TimeoutError as exc:
        logger.error("Timeout fetching afisha %s: %s", url, exc)
        return []

    return _parse_afisha_html(
        html=html,
        theatre_name=theatre_name,
        theatre_url=afisha_url,
        year=year,
        month=month,
    )


def _parse_afisha_html(
    html: str,
    theatre_name: str,
    theatre_url: str,
    year: int,
    month: int,
) -> List[ShowInfo]:
    """
    Parse RTBD afisha HTML.

    RTBD renders each event as an article/div inside the afisha listing.
    We look for <a> elements whose href points to tce.by/shows.html.
    For each such link we walk up the DOM to find the show title, date and time.

    CSS selectors are intentionally broad so minor markup changes do not break
    the parser completely — it degrades gracefully.
    """
    soup = BeautifulSoup(html, "html.parser")
    shows: List[ShowInfo] = []

    # Find all tce.by ticket-purchase links
    ticket_links = soup.find_all("a", href=re.compile(r"tce\.by/shows\.html"))

    if not ticket_links:
        logger.warning(
            "No tce.by ticket links found on afisha page. "
            "The page markup may have changed."
        )
        return []

    for link in ticket_links:
        buy_url: str = link.get("href", "")
        if not buy_url.startswith("http"):
            buy_url = "https:" + buy_url if buy_url.startswith("//") else buy_url

        event_id, base_id = _extract_tce_params(buy_url)
        if not event_id or not base_id:
            logger.debug("Skipping link with missing params: %s", buy_url)
            continue

        # Walk up the DOM to find the nearest ancestor with show metadata
        title, date_str, time_str = _extract_show_meta(link)

        shows.append(
            ShowInfo(
                title=title,
                date_str=date_str,
                time_str=time_str,
                buy_url=buy_url,
                event_id=event_id,
                base_id=base_id,
                theatre_name=theatre_name,
                theatre_url=theatre_url,
            )
        )
        logger.debug(
            "Found show: %s | %s %s | event_id=%s",
            title, date_str, time_str, event_id,
        )

    logger.info(
        "Parsed %d shows for %s %d/%02d", len(shows), theatre_name, year, month
    )
    return shows


def _extract_tce_params(url: str) -> tuple[str, str]:
    """Extract `data` (event_id) and `base` (base_id) from a tce.by URL."""
    try:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        event_id = params.get("data", [""])[0]
        base_id = params.get("base", [""])[0]
        return event_id, base_id
    except Exception as exc:
        logger.debug("Failed to parse tce.by URL %s: %s", url, exc)
        return "", ""


def _extract_show_meta(link_tag: BeautifulSoup) -> tuple[str, str, str]:
    """
    Walk up the DOM from a ticket link to extract title, date, time.

    RTBD afisha cards typically look like:
      <div class="afisha-item">
        <div class="afisha-item__title">Название спектакля</div>
        <div class="afisha-item__date">15 июля</div>
        <div class="afisha-item__time">19:00</div>
        <a href="https://tce.by/...">Купить билет</a>
      </div>

    We try several selector patterns and fall back to text extraction.
    """
    # Patterns to try for ancestor container
    ancestor_classes = [
        "afisha-item",
        "afisha__item",
        "performance",
        "event",
        "card",
    ]

    container = None
    parent = link_tag.parent
    for _ in range(8):  # walk up max 8 levels
        if parent is None:
            break
        css_classes = parent.get("class", [])
        if any(cls.startswith(ac) for ac in ancestor_classes for cls in css_classes):
            container = parent
            break
        parent = parent.parent

    if container is None:
        # Fallback: use link text and extract nothing meaningful
        return link_tag.get_text(strip=True) or "Спектакль", "", ""

    # Extract title
    title = ""
    for sel in [
        "afisha-item__title",
        "afisha__title",
        "performance__title",
        "event__title",
        "card__title",
        "title",
        "name",
    ]:
        elem = container.find(class_=re.compile(sel, re.I))
        if elem:
            title = elem.get_text(strip=True)
            break

    # Extract date
    date_str = ""
    for sel in ["date", "afisha-item__date", "afisha__date", "event__date"]:
        elem = container.find(class_=re.compile(sel, re.I))
        if elem:
            date_str = _normalize_date(elem.get_text(strip=True))
            break

    # Extract time
    time_str = ""
    for sel in ["time", "afisha-item__time", "afisha__time", "event__time"]:
        elem = container.find(class_=re.compile(sel, re.I))
        if elem:
            time_str = _normalize_time(elem.get_text(strip=True))
            break

    # If no date found, try datetime attributes
    if not date_str:
        time_elem = container.find("time")
        if time_elem and time_elem.get("datetime"):
            raw = time_elem["datetime"]
            date_str, time_str = _parse_datetime_attr(raw)

    return (
        title or "Спектакль",
        date_str or "—",
        time_str or "—",
    )


_MONTH_MAP: Dict[str, str] = {
    "января": "01", "февраля": "02", "марта": "03",
    "апреля": "04", "мая": "05", "июня": "06",
    "июля": "07", "августа": "08", "сентября": "09",
    "октября": "10", "ноября": "11", "декабря": "12",
    # short forms
    "янв": "01", "фев": "02", "мар": "03",
    "апр": "04", "май": "05", "июн": "06",
    "июл": "07", "авг": "08", "сен": "09",
    "окт": "10", "ноя": "11", "дек": "12",
}


def _normalize_date(raw: str) -> str:
    """Convert 'DD месяц[ YYYY]' → 'DD.MM.YYYY'."""
    import datetime
    raw = raw.strip().lower()
    parts = raw.split()
    if len(parts) >= 2:
        day = parts[0].zfill(2)
        month_name = parts[1].rstrip(".")
        month = _MONTH_MAP.get(month_name, "")
        year = parts[2] if len(parts) >= 3 else str(datetime.date.today().year)
        if month:
            return f"{day}.{month}.{year}"
    # Try numeric format already
    match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", raw)
    if match:
        return match.group(0)
    return raw


def _normalize_time(raw: str) -> str:
    """Extract HH:MM from arbitrary string."""
    match = re.search(r"\d{1,2}:\d{2}", raw)
    return match.group(0) if match else raw.strip()


def _parse_datetime_attr(raw: str) -> tuple[str, str]:
    """Parse ISO datetime attribute '2026-07-15T19:00' → ('15.07.2026', '19:00')."""
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2}))?", raw)
    if match:
        y, m, d = match.group(1), match.group(2), match.group(3)
        t = match.group(4) or ""
        return f"{d}.{m}.{y}", t
    return "", ""


# ---------------------------------------------------------------------------
# Stage 2: Poll tce.by seats JSON API
# ---------------------------------------------------------------------------
async def fetch_seats(
    session: aiohttp.ClientSession,
    show: ShowInfo,
) -> Optional[List[dict]]:
    """
    Query the tce.by hidden seats API for a given show.

    Returns:
        List of seat dicts if available (may be empty list → no seats).
        None on network/parsing errors.

    API endpoint (reverse-engineered from tce.by widget JS):
      GET https://tce.by/tcews/get_seats.html?base={BASE_ID}&data={EVENT_ID}

    Response JSON:
      {
        "data": [ {"id": ..., "pzone_id": ..., "x": ..., "y": ..., "price": ...} ],
        "pzone": [ {"id": ..., "name": ..., "price": ...} ]
      }
    """
    params = {"base": show.base_id, "data": show.event_id}
    url = f"{TCE_SEATS_API}?{urlencode(params)}"

    logger.debug("Polling seats: %s", url)

    try:
        async with session.get(
            url,
            headers={
                "Referer": show.buy_url,
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
            },
        ) as resp:
            if resp.status != 200:
                logger.warning(
                    "Seats API returned HTTP %d for event_id=%s",
                    resp.status, show.event_id,
                )
                return None

            try:
                payload = await resp.json(content_type=None)
            except Exception as exc:
                # May return HTML on bot-detection; log and return None
                text = await resp.text()
                logger.warning(
                    "Failed to decode seats JSON for event_id=%s: %s | body[:200]=%s",
                    show.event_id, exc, text[:200],
                )
                return None

    except aiohttp.ClientError as exc:
        logger.error("ClientError polling seats event_id=%s: %s", show.event_id, exc)
        return None
    except TimeoutError as exc:
        logger.error("Timeout polling seats event_id=%s: %s", show.event_id, exc)
        return None

    seats: List[dict] = payload.get("data", [])
    pzones: List[dict] = payload.get("pzone", [])

    # Attach price-zone info to each seat for richer notifications
    pzone_price_map: Dict[str, float] = {
        str(pz.get("id", "")): float(pz.get("price", 0))
        for pz in pzones
    }
    for seat in seats:
        pz_id = str(seat.get("pzone_id", ""))
        if pz_id in pzone_price_map:
            seat.setdefault("price", pzone_price_map[pz_id])

    logger.debug(
        "Seats result for event_id=%s: %d seats found",
        show.event_id, len(seats),
    )
    return seats


def build_notification_text(show: ShowInfo, seats: List[dict]) -> str:
    """
    Render the Telegram HTML notification message.

    Template (strict, no joy-emoji, HTML parse mode):
      📌 Появились билеты
      Театр: ...
      Спектакль: ...
      Дата и время: DD.MM.YYYY в HH:MM
      Свободных мест: N шт.
      Диапазон цен: Min - Max BYN
      <a href="...">Перейти к оформлению</a>
    """
    prices = [
        float(s["price"])
        for s in seats
        if "price" in s and s["price"] is not None
    ]
    price_range = (
        f"{min(prices):.0f} — {max(prices):.0f} BYN"
        if prices
        else "цена уточняется"
    )

    date_time = show.date_str
    if show.time_str and show.time_str != "—":
        date_time = f"{show.date_str} в {show.time_str}"

    return (
        "📌 <b>Появились билеты</b>\n\n"
        f"<b>Театр:</b> {show.theatre_name}\n"
        f"<b>Спектакль:</b> {show.title}\n"
        f"<b>Дата и время:</b> {date_time}\n"
        f"<b>Свободных мест:</b> {len(seats)} шт.\n"
        f"<b>Диапазон цен:</b> {price_range}\n\n"
        f'<a href="{show.buy_url}">Перейти к оформлению</a>'
    )
