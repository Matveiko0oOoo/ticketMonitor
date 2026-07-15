"""
Anubis Proof-of-Work bypass for tce.by bot protection (v1.22+).

Anubis embeds the challenge in the HTML response instead of a separate
make-challenge API.  The "fast" algorithm hashes SHA-256(randomData + nonce)
and checks raw-byte leading zeros (not hex-string prefix).

The pass-challenge submission URL is extracted *dynamically* from the
JSON payload (<script id="anubis_challenge">) or from the HTML itself
(<form action>, meta refresh).  Hardcoded fallback is used only as a
last resort and may 404 if the endpoint has changed.

Flow:
  1. GET protected URL → HTML challenge page.
  2. Parse <script id="anubis_challenge"> JSON + extract submit URL.
  3. Brute-force nonce (CPU-bound, runs in thread pool).
  4. GET extracted pass-challenge URL with solution → cookie set via redirect.
  5. Verify cookie: re-fetch protected URL, confirm JSON (not challenge page).
  6. Subsequent requests from the same session carry the cookie.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlparse

import aiohttp

logger = logging.getLogger(__name__)

_MAX_NONCE = 20_000_000
_PASS_PATH_FALLBACK = "/.within.website/x/cmd/anubis/api/pass-challenge"

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="anubis-pow")

_anubis_lock = asyncio.Lock()
_passed_domains: set[str] = set()


def is_anubis_page(html: str) -> bool:
    """Return True if the response body is an Anubis challenge page."""
    html_lower = html.lower()
    return (
        "anubis_challenge" in html
        or ("within.website" in html and "не бот" in html_lower)
        or ("within.website" in html and "проверяем" in html_lower)
        or "cachebuster=1.22" in html
        or ("/xess/xess.min.css" in html and "бот" in html_lower)
    )



def _parse_challenge(html: str) -> Optional[Dict[str, Any]]:
    """
    Parse the full challenge payload from <script id="anubis_challenge">.

    Returns the parsed JSON dict (may include keys: rules, challenge,
    pass_challenge, action, etc.) or None on failure.
    """
    match = re.search(
        r'<script[^>]+id="anubis_challenge"[^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        return None
    try:
        payload: Dict[str, Any] = json.loads(match.group(1).strip())
    except json.JSONDecodeError:
        return None
    if "rules" not in payload or "challenge" not in payload:
        return None
    return payload


def _extract_pass_url(
    html: str,
    payload: Optional[Dict[str, Any]],
    base: str,
) -> Optional[str]:
    """
    Extract the pass-challenge submission URL from multiple sources.

    Priority:
      1. JSON payload under keys: pass_challenge, action, submit, endpoint.
      2. HTML <form> action attribute.
      3. HTML meta refresh / redirect.
      4. Anchor tag with known Anubis CSS class.
      5. Hardcoded fallback (may fail with 404 if path changed).
    """
    # ── 1. JSON payload ────────────────────────────────────────────────────────
    if payload:
        for key in ("pass_challenge", "action", "submit", "endpoint", "pass_url", "redirect", "url"):
            path = payload.get(key)
            if path and isinstance(path, str):
                if path.startswith("http"):
                    return path
                return f"{base}{path}" if path.startswith("/") else f"{base}/{path}"
        # Also search any string value in the payload for "/pass-" or "challenge" pattern
        for key, val in payload.items():
            if isinstance(val, str) and ("pass-" in val or "pass_" in val or "challenge" in val):
                if val.startswith("http"):
                    return val
                return f"{base}{val}" if val.startswith("/") else f"{base}/{val}"

    # ── 2. HTML <form> action ──────────────────────────────────────────────────
    form_match = re.search(
        r'<form[^>]+action\s*=\s*["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    )
    if form_match:
        action = form_match.group(1)
        if "pass" in action.lower() or "challenge" in action.lower() or "anubis" in action.lower():
            if action.startswith("http"):
                return action
            return f"{base}{action}" if action.startswith("/") else f"{base}/{action}"

    # ── 3. Meta refresh / redirect ─────────────────────────────────────────────
    meta_match = re.search(
        r'<meta[^>]+url\s*=\s*([^"\'\s>]+)',
        html,
        re.IGNORECASE,
    )
    if meta_match:
        url = meta_match.group(1)
        if "pass" in url.lower() or "challenge" in url.lower():
            if url.startswith("http"):
                return url
            return f"{base}{url}" if url.startswith("/") else f"{base}/{url}"

    # ── 4. Broad HTML scan for any action/endpoint URL containing "pass" or "challenge" ──
    for match in re.finditer(
        r'(?:action|href|src|data-url|endpoint)\s*=\s*["\']([^"\']*(?:pass|challenge|anubis)[^"\']*)["\']',
        html,
        re.IGNORECASE,
    ):
        url = match.group(1)
        if url.startswith("http") or url.startswith("/"):
            full = url if url.startswith("http") else f"{base}{url}"
            if "pass" in full.lower() or "challenge" in full.lower():
                return full

    # ── 5. Hardcoded fallback ──────────────────────────────────────────────────
    logger.warning(
        "Could not extract pass-challenge URL from HTML — using fallback path. "
        "This may result in 404 if the endpoint has changed."
    )
    return f"{base}{_PASS_PATH_FALLBACK}"


def _solve_fast(random_data: str, difficulty: int) -> Optional[Tuple[str, int]]:
    """
    Find nonce where SHA-256(randomData + nonce) meets the byte-level difficulty.

    Mirrors the Anubis sha256-purejs worker logic:
      - first floor(difficulty/2) bytes must be 0x00
      - if difficulty is odd, high nibble of the next byte must be 0
    """
    zero_bytes = difficulty // 2
    check_nibble = difficulty % 2 == 1

    for nonce in range(_MAX_NONCE):
        digest = hashlib.sha256(f"{random_data}{nonce}".encode()).digest()
        if any(digest[i] != 0 for i in range(zero_bytes)):
            continue
        if check_nibble and (digest[zero_bytes] >> 4) != 0:
            continue
        return digest.hex(), nonce
    return None


def _solve_sync(random_data: str, difficulty: int, algorithm: str) -> Optional[Tuple[str, int]]:
    """Dispatch to the correct PoW algorithm (only 'fast' is used by tce.by)."""
    if algorithm in ("fast", "slow"):
        return _solve_fast(random_data, difficulty)
    logger.error("Unsupported Anubis algorithm: %s", algorithm)
    return None


async def ensure_passed(
    session: aiohttp.ClientSession,
    protected_url: str,
) -> bool:
    """
    Ensure Anubis PoW is solved for the domain of *protected_url*.

    Multiple concurrent callers share one lock and a passed-domain cache so
    only the first request per domain runs the expensive PoW solve.
    """
    domain = urlparse(protected_url).netloc
    if domain in _passed_domains:
        return True

    async with _anubis_lock:
        if domain in _passed_domains:
            return True
        if await solve_for_url(session, protected_url):
            _passed_domains.add(domain)
            return True
    return False


async def solve_for_url(
    session: aiohttp.ClientSession,
    protected_url: str,
) -> bool:
    """
    Fetch *protected_url*, solve embedded Anubis challenge, store session cookie.

    Returns True on success, False on any failure.
    """
    parsed = urlparse(protected_url)
    base = f"{parsed.scheme}://{parsed.netloc}"

    logger.info("Anubis PoW triggered at %s", base)

    # ── Step 1: fetch challenge page ───────────────────────────────────────────
    try:
        async with session.get(
            protected_url,
            headers={"Referer": base + "/"},
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                logger.warning("Challenge page HTTP %d for %s", resp.status, protected_url)
                return False
            html = await resp.text()
    except Exception as exc:
        logger.error("Error fetching Anubis challenge page: %s", exc)
        return False

    if not is_anubis_page(html):
        logger.debug("URL %s did not return an Anubis page — may already be passed.", protected_url)
        return True

    # ── Step 2: parse challenge payload & extract pass-challenge URL ──────────
    payload = _parse_challenge(html)
    if payload is None:
        logger.error("Failed to parse anubis_challenge from HTML")
        return False

    logger.debug("Anubis payload keys: %s", list(payload.keys()))

    rules: Dict[str, Any] = payload["rules"]
    challenge: Dict[str, Any] = payload["challenge"]

    pass_submit_url = _extract_pass_url(html, payload, base)
    if not pass_submit_url:
        # Save the HTML for manual analysis
        try:
            with open("/tmp/anubis_debug.html", "w", encoding="utf-8") as f:
                f.write(html)
        except OSError:
            pass
        try:
            with open("/tmp/anubis_payload.json", "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except OSError:
            pass
        logger.error(
            "Could not determine pass-challenge URL. "
            "Payload=%s HTML saved to /tmp/anubis_debug.html",
            {k: v for k, v in payload.items() if k != "challenge"},
        )
        return False

    challenge_id: str = challenge.get("id", "")
    random_data: str = challenge.get("randomData", "")
    difficulty: int = int(rules.get("difficulty", 2))
    algorithm: str = rules.get("algorithm", "fast")

    if not challenge_id or not random_data:
        logger.error("Incomplete Anubis challenge: %s", challenge)
        return False

    logger.info(
        "Solving Anubis %s PoW: difficulty=%d id=%.8s...  submit→%s",
        algorithm, difficulty, challenge_id, pass_submit_url,
    )

    # ── Step 3: solve PoW in thread pool ──────────────────────────────────────
    loop = asyncio.get_running_loop()
    t0 = time.monotonic()
    try:
        result = await loop.run_in_executor(
            _executor, _solve_sync, random_data, difficulty, algorithm
        )
    except Exception as exc:
        logger.error("PoW solver exception: %s", exc, exc_info=True)
        return False

    elapsed_ms = int((time.monotonic() - t0) * 1000)

    if result is None:
        logger.error("PoW: no solution found in %d attempts", _MAX_NONCE)
        return False

    response_hash, nonce = result
    logger.info("PoW solved: nonce=%d elapsed=%dms hash=%.16s...", nonce, elapsed_ms, response_hash)

    # ── Step 4: submit solution (try GET, fallback POST) ─────────────────────
    separator = "&" if "?" in pass_submit_url else "?"
    query_params = {
        "id": challenge_id,
        "response": response_hash,
        "nonce": str(nonce),
        "redir": protected_url,
        "elapsedTime": str(elapsed_ms),
    }
    qs = "&".join(f"{k}={quote(v)}" for k, v in query_params.items())
    pass_url = f"{pass_submit_url}{separator}{qs}"

    async def _try_submit(method: str) -> Optional[bool]:
        try:
            if method == "GET":
                async with session.get(
                    pass_url,
                    headers={"Referer": protected_url},
                    allow_redirects=True,
                ) as resp:
                    body = await resp.text()
                    if resp.status in (200, 204, 302, 303):
                        logger.info("Anubis passed (HTTP %d) — cookie stored.", resp.status)
                        return True
                    logger.warning("pass-challenge GET HTTP %d: %.200s", resp.status, body)
                    return False
            else:
                async with session.post(
                    pass_submit_url,
                    data=query_params,
                    headers={"Referer": protected_url, "Content-Type": "application/x-www-form-urlencoded"},
                    allow_redirects=True,
                ) as resp:
                    body = await resp.text()
                    if resp.status in (200, 204, 302, 303):
                        logger.info("Anubis passed via POST (HTTP %d) — cookie stored.", resp.status)
                        return True
                    logger.warning("pass-challenge POST HTTP %d: %.200s", resp.status, body)
                    return False
        except Exception as exc:
            logger.debug("%s submission error: %s", method, exc)
            return None

    result = await _try_submit("GET")
    if result is None:
        result = await _try_submit("POST")

    if not result:
        return False

    # Verify the cookie works
    try:
        async with session.get(protected_url, headers={"Referer": base + "/"}) as verify_resp:
            verify_body = await verify_resp.text()
            if is_anubis_page(verify_body):
                logger.error("PoW cookie did not stick — still seeing challenge page")
                return False
            logger.info("Cookie verified — protected content accessible")
            return True
    except Exception as exc:
        logger.error("Error verifying cookie: %s", exc)
        return False
