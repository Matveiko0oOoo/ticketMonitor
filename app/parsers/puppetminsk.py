from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

from app.storage import ShowInfo

logger = logging.getLogger(__name__)

THEATRE_KEY = "Белорусский театр кукол"
_AFISHA_URL = "https://puppet-minsk.by/afisha"
_DISPLAY_NAME = "Белорусский государственный театр кукол"

THEATRES: Dict[str, Dict[str, str]] = {
    THEATRE_KEY: {
        "afisha_url": _AFISHA_URL,
        "display_name": _DISPLAY_NAME,
    },
}

_BROWSER_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_RU_MONTH_GENITIVE: Dict[str, int] = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}

_RU_MONTH_NOMINATIVE: Dict[str, int] = {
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

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return []

    raw_items = _parse_afisha_items(html, year, month)
    if not raw_items:
        logger.info("No shows found for %s %d/%02d", _DISPLAY_NAME, year, month)
        return []

    await _enrich_with_tce_links(session, raw_items)

    shows: List[ShowInfo] = []
    for item in raw_items:
        if item.get("buy_url") and item.get("event_id"):
            shows.append(ShowInfo(
                title=item["title"],
                date_str=item["date_str"],
                time_str=item["time_str"],
                buy_url=item["buy_url"],
                event_id=item["event_id"],
                base_id=item["base_id"],
                theatre_name=_DISPLAY_NAME,
                theatre_url=_AFISHA_URL,
            ))

    logger.info(
        "Parsed %d shows for %s %d/%02d",
        len(shows), _DISPLAY_NAME, year, month,
    )
    return shows


async def _fetch_page(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    try:
        async with session.get(
            url,
            headers={**_BROWSER_HEADERS, "Referer": "https://puppet-minsk.by/"},
        ) as resp:
            if resp.status != 200:
                logger.warning("HTTP %d for %s", resp.status, url)
                return None
            return await resp.text()
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Error fetching %s: %s", url, exc)
        return None


def _parse_afisha_items(
    html: str,
    target_year: int,
    target_month: int,
) -> List[dict]:
    soup = BeautifulSoup(html, "html.parser")
    items: List[dict] = []

    for card in soup.find_all("div", class_="afisha_item"):
        classes = " ".join(card.get("class", []))
        month_match = re.search(r"item_mounth-(\d{4})-(\d{2})", classes)
        card_year = int(month_match.group(1)) if month_match else target_year
        card_month = int(month_match.group(2)) if month_match else None

        if card_month is not None and card_month != target_month:
            continue

        info_div = card.find("div", class_="afisha-info")
        if not info_div:
            continue
        raw_text = info_div.get_text(strip=True)

        title, day, card_month_num, time_str = _parse_info_text(
            raw_text, target_month,
        )
        if not title or day is None:
            continue

        if card_month_num is not None and card_month_num != target_month:
            continue

        date_str = f"{day:02d}.{target_month:02d}.{target_year}"

        buy_link = card.find("a", href=re.compile(
            r"/spektakli/.+item/\d+", re.I,
        ))
        show_page_url = ""
        if buy_link:
            href = buy_link.get("href", "")
            show_page_url = urljoin("https://puppet-minsk.by", href)

        items.append({
            "title": title,
            "date_str": date_str,
            "time_str": time_str,
            "day": day,
            "target_month": target_month,
            "show_page_url": show_page_url,
            "buy_url": "",
            "event_id": "",
            "base_id": "",
        })

    return items


def _parse_info_text(
    text: str,
    fallback_month: int,
) -> Tuple[Optional[str], Optional[int], Optional[int], str]:
    m = re.match(
        r"(\d{1,2})\s+(%s)" % "|".join(_RU_MONTH_GENITIVE),
        text, re.I,
    )
    if not m:
        return None, None, None, "—"
    day = int(m.group(1))
    month_name = m.group(2).lower()
    month_num = _RU_MONTH_GENITIVE.get(month_name)

    remaining = text[m.end():]

    time_str = "—"
    time_m = re.search(r"(\d{1,2}:\d{2})", remaining)
    if time_m:
        time_str = time_m.group(1)

    title = remaining
    if time_m:
        title = title[time_m.end():]
    title = re.sub(r"\s+", " ", title).strip()
    if not title:
        title = "Спектакль"

    return title, day, month_num, time_str


async def _enrich_with_tce_links(
    session: aiohttp.ClientSession,
    items: List[dict],
) -> None:
    seen_urls: Dict[str, List[Tuple[int, int, dict]]] = {}
    for item in items:
        page_url = item.get("show_page_url", "")
        if not page_url:
            continue
        key = page_url.split("#")[0]
        seen_urls.setdefault(key, []).append(
            (item["day"], item["time_str"], item),
        )

    for page_url, date_items in seen_urls.items():
        try:
            tce_map = await _fetch_tce_date_map(session, page_url)
        except Exception as exc:
            logger.warning(
                "Failed to fetch tce links from %s: %s", page_url, exc,
            )
            continue

        for day, time_str, item in date_items:
            key = (day, time_str)
            tce_info = tce_map.get(key)
            if tce_info:
                item["buy_url"] = tce_info["buy_url"]
                item["event_id"] = tce_info["event_id"]
                item["base_id"] = tce_info["base_id"]


async def _fetch_tce_date_map(
    session: aiohttp.ClientSession,
    page_url: str,
) -> Dict[Tuple[int, str], dict]:
    html = await _fetch_page(session, page_url)
    if not html:
        return {}

    soup = BeautifulSoup(html, "html.parser")
    result: Dict[Tuple[int, str], dict] = {}

    dates_section = soup.find("div", class_="dates-wrapper")
    if not dates_section:
        return result

    for date_item in dates_section.find_all("div", class_="date-item"):
        date_p = date_item.find("p")
        if not date_p:
            continue
        date_text = date_p.get_text(strip=True)

        m = re.match(
            r"(\d{1,2})\s+(%s)" % "|".join(_RU_MONTH_GENITIVE),
            date_text, re.I,
        )
        if not m:
            continue
        day = int(m.group(1))

        time_m = re.search(r"(\d{1,2}:\d{2})", date_text)
        time_str = time_m.group(1) if time_m else "—"

        tce_link = date_item.find("a", href=re.compile(r"tce\.by/shows\.html", re.I))
        if not tce_link:
            continue

        buy_url = tce_link.get("href", "")
        parsed = urlparse(buy_url)
        qs = parse_qs(parsed.query)
        event_id = qs.get("data", [""])[0]
        base_id = qs.get("base", [""])[0]

        if event_id and base_id:
            result[(day, time_str)] = {
                "buy_url": buy_url,
                "event_id": event_id,
                "base_id": base_id,
            }

    return result


async def detect_available_months(
    session: aiohttp.ClientSession,
    theatre_key: str,
) -> Set[int]:
    months_found: Set[int] = set()

    html = await _fetch_page(session, _AFISHA_URL)
    if not html:
        return months_found

    # Try to extract month from container CSS classes
    soup = BeautifulSoup(html, "html.parser")
    for item in soup.find_all("div", class_=re.compile(r"item_mounth-\d{4}-\d{2}")):
        classes = " ".join(item.get("class", []))
        m = re.search(r"item_mounth-(\d{4})-(\d{2})", classes)
        if m:
            months_found.add(int(m.group(2)))

    # Fallback: parse the month button text
    if not months_found:
        month_btn = soup.find("button", class_=re.compile(r"btn-month", re.I))
        if month_btn:
            btn_text = month_btn.get_text(strip=True).lower()
            for name, num in _RU_MONTH_NOMINATIVE.items():
                if name in btn_text:
                    months_found.add(num)
                    break

    return months_found


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", title).strip().lower()
