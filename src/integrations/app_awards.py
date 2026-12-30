"""Fetch and long-cache structured awards for a person from Wikidata SPARQL.

No API key is required. Matches TMDB person ID (P4985) and reads P166 (award
received) with optional P1686 (for work) and P585 (point in time).
All errors fail open to [] so person pages never block or break.
"""

from __future__ import annotations

import logging
import re

from django.core.cache import cache

logger = logging.getLogger(__name__)

SPARQL_URL = "https://query.wikidata.org/sparql"
USER_AGENT = "Lantern Track/1.0 (https://github.com/steffenbb/yamtrack)"
TIMEOUT_SECONDS = 4
HIT_CACHE_SECONDS = 30 * 86400
EMPTY_CACHE_SECONDS = 3600
ERROR_CACHE_SECONDS = 300
DEFAULT_BACKOFF_SECONDS = 60
MAX_BACKOFF_SECONDS = 900
COOLDOWN_KEY = "wikidata-awards:cooldown"
MAX_AWARDS = 12


def _parse_retry_after(header_value: str | None) -> int:
    """Parse HTTP Retry-After header (seconds or HTTP-date) clamped to [DEFAULT, MAX]."""
    if not header_value:
        return DEFAULT_BACKOFF_SECONDS
    raw = str(header_value).strip()
    if raw.isdigit():
        return max(10, min(MAX_BACKOFF_SECONDS, int(raw)))
    try:
        import time
        from email.utils import parsedate_to_datetime

        target = parsedate_to_datetime(raw).timestamp()
        delta = int(target - time.time())
        return max(10, min(MAX_BACKOFF_SECONDS, delta))
    except Exception:  # noqa: BLE001
        return DEFAULT_BACKOFF_SECONDS


def _in_cooldown() -> bool:
    return bool(cache.get(COOLDOWN_KEY))


def _trip_cooldown(seconds: int) -> None:
    cache.set(COOLDOWN_KEY, 1, max(10, min(MAX_BACKOFF_SECONDS, int(seconds))))


# Priority keywords so major awards always surface first.
_MAJOR_AWARDS = (
    "academy award",
    "oscar",
    "emmy",
    "golden globe",
    "bafta",
    "palme d'or",
    "golden lion",
    "golden bear",
    "screen actors guild",
    "sag award",
    "bodil",
    "robert",
    "cannes",
    "critics' choice",
    "tony award",
    "grammy",
)

_YEAR_RE = re.compile(r"(\d{4})")


def _priority(award_name: str) -> int:
    low = award_name.lower()
    for idx, needle in enumerate(_MAJOR_AWARDS):
        if needle in low:
            return idx
    return len(_MAJOR_AWARDS)


def _extract_year(raw: str | None) -> int | None:
    if not raw:
        return None
    match = _YEAR_RE.search(raw)
    if not match:
        return None
    year = int(match.group(1))
    return year if 1900 <= year <= 2100 else None


def _query(tmdb_person_id: str, lang: str) -> str:
    safe_id = "".join(ch for ch in str(tmdb_person_id) if ch.isdigit())
    lang_code = "da" if str(lang).startswith("da") else "en"
    return f"""
SELECT DISTINCT ?awardLabel ?workLabel ?date WHERE {{
  ?person wdt:P4985 "{safe_id}" .
  ?person p:P166 ?stmt .
  ?stmt ps:P166 ?award .
  OPTIONAL {{ ?stmt pq:P1686 ?work . }}
  OPTIONAL {{ ?stmt pq:P585 ?date . }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "{lang_code},en" . }}
}}
ORDER BY DESC(?date) ?awardLabel ?workLabel
LIMIT 60
""".strip()


def _fetch_and_cache(pid: str, lang_code: str, key: str) -> list[dict]:
    if _in_cooldown():
        return []
    found: list[dict] = []
    try:
        import requests

        resp = requests.get(
            SPARQL_URL,
            params={"query": _query(pid, lang_code), "format": "json"},
            headers={
                "Accept": "application/sparql-results+json",
                "User-Agent": USER_AGENT,
            },
            timeout=TIMEOUT_SECONDS,
        )
        if resp.status_code == 429:
            delay = _parse_retry_after((resp.headers or {}).get("Retry-After"))
            _trip_cooldown(delay)
            logger.warning(
                "Wikidata awards 429 rate-limited; cooling down %ss (person %s)",
                delay,
                pid,
            )
            cache.set(key, [], min(ERROR_CACHE_SECONDS, delay))
            return []
        if resp.status_code >= 500:
            delay = _parse_retry_after((resp.headers or {}).get("Retry-After"))
            _trip_cooldown(min(delay, 120))
            logger.info(
                "Wikidata awards HTTP %s; short cooldown (person %s)",
                resp.status_code,
                pid,
            )
            cache.set(key, [], ERROR_CACHE_SECONDS)
            return []
        if resp.status_code != 200:
            logger.debug("Wikidata awards HTTP %s for person %s", resp.status_code, pid)
            cache.set(key, [], EMPTY_CACHE_SECONDS)
            return []
        bindings = resp.json().get("results", {}).get("bindings") or []
        seen: set[tuple[str, str | None, int | None]] = set()
        for row in bindings:
            award_label = (row.get("awardLabel") or {}).get("value") or ""
            # Skip raw Wikidata entity IDs like Q12345 when no label exists.
            if not award_label or re.fullmatch(r"Q\d+", award_label):
                continue
            work_label = (row.get("workLabel") or {}).get("value") or None
            if work_label and re.fullmatch(r"Q\d+", work_label):
                work_label = None
            year = _extract_year((row.get("date") or {}).get("value"))
            sig = (
                award_label.lower(),
                work_label.lower() if work_label else None,
                year,
            )
            if sig in seen:
                continue
            seen.add(sig)
            found.append({"award": award_label, "work": work_label, "year": year})
        found.sort(
            key=lambda item: (
                _priority(item["award"]),
                -(item["year"] or 0),
                item["award"],
            )
        )
        found = found[:MAX_AWARDS]
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, TimeoutError) or type(exc).__name__ in {
            "Timeout",
            "ReadTimeout",
            "ConnectTimeout",
            "ConnectionError",
        }:
            _trip_cooldown(DEFAULT_BACKOFF_SECONDS)
        logger.debug("Wikidata awards lookup failed for person %s: %s", pid, exc)
        cache.set(key, [], ERROR_CACHE_SECONDS)
        return []

    cache.set(key, found, HIT_CACHE_SECONDS if found else EMPTY_CACHE_SECONDS)
    return found


_executor = None


def _warm_async(pid: str, lang_code: str, key: str) -> None:
    global _executor  # noqa: PLW0603
    from concurrent.futures import ThreadPoolExecutor

    if _in_cooldown():
        return
    inflight_key = f"{key}:warming"
    if not cache.add(inflight_key, 1, 60):
        return
    if _executor is None:
        _executor = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="wikidata-awards"
        )

    def _run():
        try:
            _fetch_and_cache(pid, lang_code, key)
        finally:
            cache.delete(inflight_key)

    try:
        _executor.submit(_run)
    except Exception:  # noqa: BLE001
        cache.delete(inflight_key)


def awards(
    tmdb_person_id: str | int,
    lang: str = "da",
    blocking: bool = False,  # noqa: FBT001
) -> list[dict]:
    """Return a list of {award, work, year} dicts for a TMDB person ID.

    When blocking=False (default), returns [] immediately on cache miss and
    warms the cache in a background thread so person pages never stall on Wikidata.
    """
    pid = str(tmdb_person_id).strip()
    if not pid.isdigit():
        return []
    lang_code = "da" if str(lang).startswith("da") else "en"
    key = f"person-awards:v1:{pid}:{lang_code}"
    cached = cache.get(key)
    if cached is not None:
        return [dict(item) for item in cached]
    if _in_cooldown():
        return []
    if blocking:
        return [dict(item) for item in _fetch_and_cache(pid, lang_code, key)]
    _warm_async(pid, lang_code, key)
    return []
