"""
Two-stage parser:
  Stage 1 — Fetch theatre poster (afisha) via BeautifulSoup4.
  Stage 2 — Try JSON API endpoints first, fall back to HTML scraping.

Available seats via JSON API:
  GET https://tce.by/tcews/get_seats.html?base={BASE_ID}&data={EVENT_ID}
  Returns: {"data": [...], "pzone": [...]}

HTML fallback searches for <td class="place zone..."> with data-cost.

Note: tce.by employs Anubis PoW bot-protection.
We counter this by:
  - Sending a realistic browser User-Agent header.
  - Using aiohttp with a shared session (keep-alive + cookie jar).
  - Solving Anubis PoW when challenged.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlparse

import aiohttp
from bs4 import BeautifulSoup

from app.anubis import ensure_passed, is_anubis_page
from app.parsers import newtheatre as newtheatre_parser
from app.parsers import bgmteatr as bgmteatr_parser
from app.parsers import kupalauski as kupalauski_parser
from app.parsers import beltuz as beltuz_parser
from app.parsers import rustheatre as rustheatre_parser
from app.parsers import musicaltheatre as musicaltheatre_parser
from app.parsers import puppetminsk as puppetminsk_parser
from app.storage import ShowInfo

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
THEATRES: Dict[str, Dict[str, str]] = {
    "РТБД": {
        "afisha_url": "https://rtbd.by/afisha/",
        "display_name": "Республиканский театр белорусской драматургии (РТБД)",
    },
    **newtheatre_parser.THEATRES,
    **bgmteatr_parser.THEATRES,
    **kupalauski_parser.THEATRES,
    **beltuz_parser.THEATRES,
    **rustheatre_parser.THEATRES,
    **musicaltheatre_parser.THEATRES,
    **puppetminsk_parser.THEATRES,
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
# tce.by authentication
# ---------------------------------------------------------------------------
async def ensure_tce_login(session: aiohttp.ClientSession) -> None:
    """Authenticate on tce.by if credentials are configured in .env."""
    from app.config import get_settings
    settings = get_settings()

    if not settings.tce_login or not settings.tce_password:
        return

    logger.info("Authenticating on tce.by as '%s'...", settings.tce_login)

    # Fetch login page to get CSRF token (if any)
    login_page_url = "https://tce.by/login"
    csrf_token = ""

    try:
        async with session.get(login_page_url) as resp:
            if resp.status == 200:
                html = await resp.text()
                soup = BeautifulSoup(html, "html.parser")

                # Look for CSRF token in common meta/form fields
                meta = soup.find("meta", attrs={"name": re.compile(r"csrf|_token", re.I)})
                if meta and meta.get("content"):
                    csrf_token = meta["content"]

                hidden = soup.find("input", attrs={"name": re.compile(r"csrf|_token", re.I)})
                if hidden and hidden.get("value"):
                    csrf_token = hidden["value"]
    except Exception as exc:
        logger.warning("Could not fetch login page (may not exist): %s", exc)

    # Post credentials
    form_data = {"login": settings.tce_login, "password": settings.tce_password}
    if csrf_token:
        form_data["_token"] = csrf_token

    try:
        async with session.post(
            "https://tce.by/login",
            data=form_data,
            allow_redirects=True,
        ) as resp:
            if resp.status in (200, 302, 303):
                logger.info(
                    "tce.by login %s (HTTP %d)",
                    "succeeded" if resp.status == 200 else "redirected",
                    resp.status,
                )
            else:
                logger.warning("tce.by login returned HTTP %d", resp.status)
    except Exception as exc:
        logger.error("tce.by login request failed: %s", exc)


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

    Dispatches to the appropriate parser module based on theatre_key.
    """
    # Dispatch to theatre-specific parsers
    if theatre_key == newtheatre_parser.THEATRE_KEY:
        return await newtheatre_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == bgmteatr_parser.THEATRE_KEY:
        return await bgmteatr_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == kupalauski_parser.THEATRE_KEY:
        return await kupalauski_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == beltuz_parser.THEATRE_KEY:
        return await beltuz_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == rustheatre_parser.THEATRE_KEY:
        return await rustheatre_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == musicaltheatre_parser.THEATRE_KEY:
        return await musicaltheatre_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )
    if theatre_key == puppetminsk_parser.THEATRE_KEY:
        return await puppetminsk_parser.fetch_afisha(
            session=session,
            theatre_key=theatre_key,
            year=year,
            month=month,
        )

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
        title, date_str, time_str = _extract_show_meta(link, year)

        # Filter out shows from adjacent months (site sometimes includes
        # a tail of the previous month in the listing).
        if date_str != "—":
            parts = date_str.split(".")
            if len(parts) == 3:
                try:
                    if int(parts[1]) != month:
                        continue
                except ValueError:
                    pass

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


def _extract_show_meta(
    link_tag: BeautifulSoup,
    year: int = 0,
) -> tuple[str, str, str]:
    """
    Walk up the DOM from a ticket link to extract title, date, time.

    Uses 4 sequential strategies, each more permissive than the last:

    Strategy 1 — CSS class hints:
      Searches up to 12 ancestor levels for elements whose class names
      contain afisha/event/performance/card/spectacle keywords.

    Strategy 2 — Heading tags (h1–h4):
      Inside the found container, looks for any heading tag.
      On most theatre sites the show name IS the heading.

    Strategy 3 — <time> datetime attribute:
      Parses ISO datetime="YYYY-MM-DDTHH:MM" for exact date+time.

    Strategy 4 — Regex scan of raw text:
      Searches the full text of the container for date patterns
      like "15 июля 2026" or "15.07.2026" and HH:MM time patterns.

    This approach tolerates unknown or changing CSS class names (e.g. when
    a site returns "Набыць квіткі" — Buy Tickets in Belarusian — as the
    link text and the real show name lives in a sibling/ancestor node).
    """
    # ── Strategy 1: find nearest meaningful ancestor container ────────────────
    # Keywords that typically appear in the CSS class of a show card/block
    _CONTAINER_HINTS = re.compile(
        r"afisha|performance|spectacle|event|show|card|poster|schedule|item",
        re.I,
    )

    container = None
    node = link_tag.parent
    for _ in range(12):
        if node is None or node.name in (None, "[document]", "body", "html"):
            break
        css_classes = " ".join(node.get("class", []))
        if _CONTAINER_HINTS.search(css_classes):
            container = node
            break
        node = node.parent

    # If nothing matched, use the closest <div>/<article>/<li> ancestor (≥3 levels up)
    if container is None:
        node = link_tag.parent
        for _ in range(12):
            if node is None:
                break
            if node.name in ("div", "article", "li", "section", "tr"):
                # Skip containers that are too shallow (likely just a <div> wrapper)
                depth = sum(1 for _ in link_tag.parents if _ is node)
                if depth >= 2:
                    container = node
                    break
            node = node.parent

    # Absolute fallback — nothing found at all
    if container is None:
        logger.debug(
            "No container found for link: %s — using link siblings scan",
            link_tag.get("href", "")[:80],
        )
        return _scan_siblings_for_meta(link_tag)

    # ── Strategy 2: extract title ─────────────────────────────────────────────
    title = ""

    # 2a. Look for elements with title-hinting class names
    _TITLE_HINTS = re.compile(r"title|name|заголовок|назв", re.I)
    for elem in container.find_all(class_=_TITLE_HINTS):
        text = elem.get_text(strip=True)
        if text and text != link_tag.get_text(strip=True):
            title = text
            break

    # 2b. Look for heading tags (h1–h4) — most theatre sites put the show name there
    if not title:
        for tag in ("h1", "h2", "h3", "h4"):
            elem = container.find(tag)
            if elem:
                text = elem.get_text(strip=True)
                if text:
                    title = text
                    break

    # 2c. Look for <strong> or <b> — sometimes used for the show name
    if not title:
        for tag in ("strong", "b"):
            elem = container.find(tag)
            if elem:
                text = elem.get_text(strip=True)
                if text and text != link_tag.get_text(strip=True):
                    title = text
                    break

    # ── Strategy 3: extract date & time ──────────────────────────────────────
    date_str = ""
    time_str = ""

    # 3a. RTBD-specific: tce-event-day + tce-event-month in structural classes
    _MONTH_ABBR: Dict[str, str] = {
        "сту": "01", "лют": "02", "сак": "03", "кра": "04",
        "тра": "05", "чэр": "06", "ліп": "07", "жні": "08",
        "вер": "09", "кас": "10", "ліс": "11", "сне": "12",
    }
    day_el = container.find(class_="tce-event-day")
    month_el = container.find(class_="tce-event-month")
    time_el = container.find(class_="tce-event-time")
    if day_el and month_el:
        day = day_el.get_text(strip=True)
        mon = _MONTH_ABBR.get(month_el.get_text(strip=True).lower()[:3])
        if day and mon:
            date_str = f"{day.zfill(2)}.{mon}.{year or 2026}"
    if time_el and not time_str:
        time_str = _normalize_time(time_el.get_text(strip=True))

    # 3b. Class-hinted elements (fallback)
    if not date_str:
        _DATE_HINTS = re.compile(r"date|дата|day|число", re.I)
        for elem in container.find_all(class_=_DATE_HINTS):
            raw = elem.get_text(strip=True)
            if raw:
                date_str = _normalize_date(raw)
                break

    if not time_str:
        _TIME_HINTS = re.compile(r"\btime\b|время|час", re.I)
        for elem in container.find_all(class_=_TIME_HINTS):
            raw = elem.get_text(strip=True)
            if raw:
                time_str = _normalize_time(raw)
                break

    # 3b. <time> tag with datetime attribute
    if not date_str:
        time_elem = container.find("time")
        if time_elem:
            if time_elem.get("datetime"):
                date_str, time_str = _parse_datetime_attr(time_elem["datetime"])
            elif not date_str:
                date_str = _normalize_date(time_elem.get_text(strip=True))

    # 3c. Regex scan of the full container text
    if not date_str or not time_str:
        container_text = container.get_text(separator=" ", strip=True)
        if not date_str:
            date_str = _scan_date_in_text(container_text)
        if not time_str:
            m = re.search(r"\b(\d{1,2}:\d{2})\b", container_text)
            if m:
                time_str = m.group(1)

    return (
        title or "Спектакль",
        date_str or "—",
        time_str or "—",
    )


def _scan_siblings_for_meta(link_tag: BeautifulSoup) -> tuple[str, str, str]:
    """
    Last-resort: scan the link's siblings and parent text for any useful info.
    Returns whatever can be found, or generic placeholders.
    """
    title = ""
    date_str = ""
    time_str = ""

    parent = link_tag.parent
    if parent is None:
        return "Спектакль", "—", "—"

    for sibling in parent.children:
        if sibling is link_tag:
            continue
        text = sibling.get_text(strip=True) if hasattr(sibling, "get_text") else str(sibling).strip()
        if not text:
            continue
        if not title and len(text) > 4:
            title = text
        if not date_str:
            date_str = _scan_date_in_text(text)
        if not time_str:
            m = re.search(r"\b(\d{1,2}:\d{2})\b", text)
            if m:
                time_str = m.group(1)

    return title or "Спектакль", date_str or "—", time_str or "—"


def _scan_date_in_text(text: str) -> str:
    """
    Find a date pattern in arbitrary text.

    Tries (in order):
      - DD.MM.YYYY
      - DD месяц [YYYY]   (Russian month names)
      - DD/MM/YYYY
    """
    # Numeric: 15.07.2026  or  15/07/2026
    m = re.search(r"\b(\d{1,2})[./](\d{2})[./](\d{4})\b", text)
    if m:
        return f"{m.group(1).zfill(2)}.{m.group(2)}.{m.group(3)}"

    # Russian month name: "15 июля 2026" or "15 июля"
    pattern = (
        r"\b(\d{1,2})\s+"
        r"(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря|"
        r"студзеня|лютага|сакавіка|красавіка|траўня|чэрвеня|ліпеня|жніўня|верасня|кастрычніка|"
        r"лістапада|снежня)"  # Belarusian months too
        r"(?:\s+(\d{4}))?\b"
    )
    import datetime as _dt
    m = re.search(pattern, text, re.I)
    if m:
        day = m.group(1).zfill(2)
        month_raw = m.group(2).lower()
        year = m.group(3) or str(_dt.date.today().year)

        # Merge Belarusian → Russian for lookup
        _BY_MONTH = {
            "студзеня": "01", "лютага": "02", "сакавіка": "03",
            "красавіка": "04", "траўня": "05", "чэрвеня": "06",
            "ліпеня": "07", "жніўня": "08", "верасня": "09",
            "кастрычніка": "10", "лістапада": "11", "снежня": "12",
        }
        month = _MONTH_MAP.get(month_raw) or _BY_MONTH.get(month_raw, "")
        if month:
            return f"{day}.{month}.{year}"

    return ""


_MONTH_MAP: Dict[str, str] = {
    # Russian
    "января": "01", "февраля": "02", "марта": "03",
    "апреля": "04", "мая": "05", "июня": "06",
    "июля": "07", "августа": "08", "сентября": "09",
    "октября": "10", "ноября": "11", "декабря": "12",
    # Belarusian
    "студзеня": "01", "лютага": "02", "сакавіка": "03",
    "красавіка": "04", "траўня": "05", "чэрвеня": "06",
    "ліпеня": "07", "жніўня": "08", "верасня": "09",
    "кастрычніка": "10", "лістапада": "11", "снежня": "12",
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
# Stage 2: Fetch seats from tce.by
# ---------------------------------------------------------------------------

_TCE_API_URLS = [
    "https://tce.by/tcews/get_seats.html",
    "https://tce.by/tcews/get_seats",
    "https://tce.by/api/v1/seats",
    "https://tce.by/api/seats",
]

_TCE_INDEX_API = "https://tce.by/index.php"


async def _fetch_tickets_via_index(
    session: aiohttp.ClientSession,
    show: ShowInfo,
) -> Optional[List[dict]]:
    """
    Fetch seat data via main.js API: index.php?view=shows&action=ticket&kind=json

    Returns list of seat dicts with price/zone filled in.
    """
    params = urlencode({
        "view": "shows",
        "action": "ticket",
        "kind": "json",
        "base": show.base_id,
        "data": show.event_id,
    })
    url = f"{_TCE_INDEX_API}?{params}"
    headers = {
        "Referer": show.buy_url,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }

    payload = await _fetch_json_api(session, url, headers)
    if payload is None:
        return None
    if not payload.get("success"):
        return None

    tickets: List[dict] = payload.get("data", [])
    if not tickets:
        return None

    # Collect unique zone IDs
    zone_ids = sorted({str(t["pzone_id"]) for t in tickets if "pzone_id" in t})
    zone_map: Dict[str, dict] = {}

    if zone_ids:
        zone_params = urlencode({
            "view": "shows",
            "action": "zone",
            "kind": "json",
            "base": show.base_id,
            "data": ",".join(zone_ids),
        })
        zone_url = f"{_TCE_INDEX_API}?{zone_params}"
        zone_payload = await _fetch_json_api(session, zone_url, headers)
        if zone_payload and zone_payload.get("success"):
            for z in zone_payload.get("data", []):
                zid = str(z.get("id", ""))
                zone_map[zid] = z

    seats: List[dict] = []
    for t in tickets:
        zid = str(t.get("pzone_id", ""))
        zone = zone_map.get(zid, {})
        try:
            price = float(zone.get("cost", 0))
        except (ValueError, TypeError):
            price = 0.0
        zone_name = zone.get("name", "—")
        seats.append({
            "price": price,
            "zone": zone_name,
            "id": str(t.get("id", "")),
            "seat_number": f"ряд {t.get('y','')} место {t.get('x','')}",
        })

    return seats


async def _ensure_tce_session(
    session: aiohttp.ClientSession,
    show_url: str,
) -> bool:
    """
    Ensure the session can access tce.by without Anubis challenge.

    Fetches the actual show URL to trigger Anubis, solves PoW if needed,
    then returns True once the cookie is set.
    """
    headers = {
        "Referer": "https://rtbd.by/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    try:
        async with session.get(show_url, headers=headers) as resp:
            html = await resp.text()
    except Exception:
        return False

    if not is_anubis_page(html):
        return True

    logger.info("Solving Anubis PoW for %s ...", show_url)
    return await ensure_passed(session, show_url)


async def _fetch_json_api(
    session: aiohttp.ClientSession,
    url: str,
    headers: dict,
) -> Optional[dict]:
    """Make a GET request, return parsed JSON or None."""
    try:
        resp = await session.get(url, headers=headers)
    except (aiohttp.ClientError, TimeoutError):
        return None
    if resp.status != 200:
        return None
    text = await resp.text()
    if is_anubis_page(text):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


async def fetch_seats(
    session: aiohttp.ClientSession,
    show: ShowInfo,
) -> Optional[List[dict]]:
    """
    Fetch seat availability for a show.

    Dispatches to the appropriate parser module based on theatre name.
    """
    # Dispatch to theatre-specific parsers
    if show.theatre_name == newtheatre_parser.THEATRES[newtheatre_parser.THEATRE_KEY]["display_name"]:
        return await newtheatre_parser.fetch_seats(session=session, show=show)

    # ── Step 0: ensure Anubis cookie is set using the actual show URL ────────
    await _ensure_tce_session(session, show.buy_url)

    params = urlencode({"base": show.base_id, "data": show.event_id})
    json_headers = {
        "Referer": show.buy_url,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }

    # ── Step 1: try the main.js API (index.php?view=shows&action=ticket) ────
    logger.info("Trying main.js ticket API (index.php)...")
    seats = await _fetch_tickets_via_index(session, show)
    if seats is not None and len(seats) > 0:
        logger.info("main.js API returned %d seats for event_id=%s", len(seats), show.event_id)
        return seats
    if seats is not None:
        logger.info("main.js API returned 0 seats (sold out?) for event_id=%s", show.event_id)
        return []

    # ── Step 2: try old JSON API endpoints (legacy) ─────────────────────────
    params = urlencode({"base": show.base_id, "data": show.event_id})
    json_headers = {
        "Referer": show.buy_url,
        "Accept": "application/json, text/plain, */*",
        "X-Requested-With": "XMLHttpRequest",
    }
    for api_base in _TCE_API_URLS:
        api_url = f"{api_base}?{params}"
        logger.info("Trying JSON API: %s", api_url)
        payload = await _fetch_json_api(session, api_url, json_headers)
        if payload is None:
            continue
        seats = payload.get("data", [])
        pzones: List[dict] = payload.get("pzone", [])
        pzone_price_map: Dict[str, float] = {
            str(pz.get("id", "")): float(pz.get("price", 0))
            for pz in pzones
        }
        for seat in seats:
            pz_id = str(seat.get("pzone_id", ""))
            if pz_id in pzone_price_map:
                seat.setdefault("price", pzone_price_map[pz_id])
        logger.info("JSON API returned %d seats for event_id=%s", len(seats), show.event_id)
        return seats

    # ── Step 2: HTML scraping fallback ───────────────────────────────────────
    logger.info("All JSON APIs failed — falling back to HTML scraping")
    url = show.buy_url
    headers = {
        "Referer": "https://rtbd.by/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    try:
        resp = await session.get(url, headers=headers)
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching show page event_id=%s: %s", show.event_id, exc)
        return None

    if resp.status != 200:
        return None

    html = await resp.text()

    if is_anubis_page(html):
        return None

    # Save HTML for debugging + discover JS widget API URL
    soup = BeautifulSoup(html, "html.parser")
    if "/tmp/show_page.html" not in str(html):
        try:
            with open("/tmp/show_page.html", "w", encoding="utf-8") as f:
                f.write(html)
        except OSError:
            pass

    # Parse seat data from HTML (may be empty if JS hasn't rendered yet)
    seats = _parse_seats_from_html(html)
    if seats:
        return seats

    # Try to discover the API URL from page scripts
    api_url = await _discover_api_from_scripts(session, soup, show)
    if api_url:
        logger.info("Discovered API URL from page scripts: %s", api_url)
        json_headers = {
            "Referer": show.buy_url,
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
        }
        payload = await _fetch_json_api(session, api_url, json_headers)
        if payload:
            seats = _process_seats_payload(payload)
            if seats:
                return seats

    logger.info("No available seats found on show page")
    return []


async def _discover_api_from_scripts(
    session: aiohttp.ClientSession,
    soup: BeautifulSoup,
    show: ShowInfo,
) -> Optional[str]:
    """Fetch page's JS files and search for API endpoint patterns."""
    script_srcs = [
        s.get("src") for s in soup.find_all("script")
        if s.get("src")
    ]
    if script_srcs:
        logger.info("Checking %d script sources for API URL...", len(script_srcs))

    for src in script_srcs:
        if not src.startswith("http"):
            parsed = urlparse(show.buy_url)
            src = f"{parsed.scheme}://{parsed.netloc}{src}" if src.startswith("/") else src

        try:
            async with session.get(src) as resp:
                if resp.status != 200:
                    continue
                js_text = await resp.text()
        except Exception:
            continue

        # Search for patterns like "get_seats", "fetch(", "api/", "/tcews/"
        patterns = [
            r'(https?://[^"\'\s]*get_seats[^"\'\s]*)',
            r'["\'](/tcews/[^"\']*)["\']',
            r'["\'](/api/[^"\']*)["\']',
            r'fetch\(["\']([^"\']+)["\']',
            r'axios\.(?:get|post)\(["\']([^"\']+)["\']',
            r'\burl\s*:\s*["\']([^"\']*seats[^"\']*)["\']',
        ]
        for pattern in patterns:
            matches = re.findall(pattern, js_text)
            for match in matches:
                url = match if match.startswith("http") else f"https://tce.by{match}"
                if "seats" in url.lower():
                    params = urlencode({"base": show.base_id, "data": show.event_id})
                    logger.info("Found candidate API URL in script: %s", url)
                    return f"{url}?{params}" if "?" not in url else f"{url}&{params}"
    return None


def _process_seats_payload(payload: dict) -> Optional[List[dict]]:
    """Convert JSON API payload to seat list matching notification format."""
    seats = payload.get("data", [])
    pzones = payload.get("pzone", [])
    if not seats:
        return None
    pzone_price_map = {
        str(pz.get("id", "")): float(pz.get("price", 0))
        for pz in pzones
    }
    for seat in seats:
        pz_id = str(seat.get("pzone_id", ""))
        if pz_id in pzone_price_map:
            seat.setdefault("price", pzone_price_map[pz_id])
    return seats


def _parse_seats_from_html(html: str) -> Optional[List[dict]]:
    """Parse available seats from show page HTML.

    Strategy:
      1. Look for <td class="place zone..."> with data-cost (available seats).
      2. If none found, search <script> tags for embedded JSON (seating data).
    """
    soup = BeautifulSoup(html, "html.parser")
    seats: List[dict] = []

    # ── Strategy 1: parsed <td> elements (static or after JS render) ────────
    for td in soup.find_all("td", class_=True):
        classes = " ".join(td.get("class", []))
        if "place" not in classes:
            continue

        has_zone = any(c.startswith("zone") for c in td.get("class", []))
        if not has_zone:
            continue

        cost_raw = td.get("data-cost")
        if cost_raw is None:
            continue

        try:
            price = float(cost_raw)
        except (ValueError, TypeError):
            continue

        zone_name = td.get("data-name", "").strip()
        seat_id = td.get("id", "")
        seat_number = td.get_text(strip=True)

        seats.append({
            "price": price,
            "zone": zone_name,
            "id": seat_id,
            "seat_number": seat_number,
        })

    if seats:
        logger.info("Found %d available seats via HTML parsing", len(seats))
        return seats

    # ── Strategy 2: embedded JSON in <script> tags ──────────────────────────
    for script in soup.find_all("script"):
        script_text = script.string or ""
        if "get_seats" in script_text or "places" in script_text.lower():
            # Look for JSON-like patterns with pricing info
            price_matches = re.finditer(
                r'data-cost["\']\s*:\s*["\']?(\d+\.?\d*)["\']?',
                script_text,
            )
            for m in price_matches:
                try:
                    price = float(m.group(1))
                    seats.append({"price": price, "zone": "—", "id": "", "seat_number": ""})
                except ValueError:
                    continue
            if seats:
                logger.info("Found %d seats via embedded script data", len(seats))
                return seats

    logger.info("No available seats found on show page")
    logger.debug("HTML preview (first 1500 chars): %s", html[:1500])
    return []


def build_notification_text(show: ShowInfo, seats: List[dict]) -> str:
    """
    Render the Telegram HTML notification message.

    Dispatches to theatre-specific builder if available.
    """
    # Dispatch to theatre-specific parsers
    ndt_display = newtheatre_parser.THEATRES[newtheatre_parser.THEATRE_KEY]["display_name"]
    if show.theatre_name == ndt_display:
        return newtheatre_parser.build_notification_text(show=show, seats=seats)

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
