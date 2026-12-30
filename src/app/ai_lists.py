"""Prompt-driven AI custom lists with automatic 3-hour rotation.

Inspired by WatchBuddy's natural-language list engine, built directly on
Yamtrack's existing mood_search, taste_model, discover, and impressions modules.
"""

from __future__ import annotations

import logging
import re

from django.db import transaction
from django.utils import timezone, translation

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 30
CANDIDATE_POOL = 120
RECENT_KEEP_RATIO = 0.5  # keep up to ~half of the previous list stable across refreshes
NEGATIVE_SEED_DROP_SIM = 0.58
NEGATIVE_SEED_PENALTY = 0.6
MAX_PER_COLLECTION = 2

# WatchBuddy-inspired hybrid subgenre aliases -> (genre_keys, plot_keywords)
SUBGENRE_ALIASES = {
    "buddy cop": (
        ("action", "comedy", "crime"),
        ("buddy", "cop", "partner", "detective"),
    ),
    "cop comedy": (("action", "comedy", "crime"), ("cop", "police", "partner")),
    "politifilm": (("action", "comedy", "crime"), ("cop", "police", "partner")),
    "makkerfilm": (("action", "comedy", "crime"), ("buddy", "partner")),
    "romcom": (("romance", "comedy"), ("romantic", "comedy")),
    "rom-com": (("romance", "comedy"), ("romantic", "comedy")),
    "romantic comedy": (("romance", "comedy"), ("romantic", "comedy")),
    "romantisk komedie": (("romance", "comedy"), ("romantic", "comedy")),
    "action comedy": (("action", "comedy"), ()),
    "actionkomedie": (("action", "comedy"), ()),
    "heist": (("crime", "thriller", "action"), ("heist", "robbery", "thief")),
    "kupfilm": (("crime", "thriller", "action"), ("heist", "robbery", "thief")),
    "coming of age": (("drama", "comedy"), ("coming of age", "teen")),
    "coming-of-age": (("drama", "comedy"), ("coming of age", "teen")),
    "neo-noir": (("crime", "thriller", "mystery"), ("noir", "detective")),
    "whodunit": (("mystery", "crime"), ("murder", "detective", "mystery")),
    "mordmysterium": (("mystery", "crime"), ("murder", "detective", "mystery")),
    "spy thriller": (("thriller", "action"), ("spy", "espionage", "agent")),
    "spionfilm": (("thriller", "action"), ("spy", "espionage", "agent")),
    "sci-fi horror": (("scifi", "horror"), ()),
    "horror comedy": (("horror", "comedy"), ()),
    "dark comedy": (("comedy", "drama"), ("dark comedy", "satire")),
    "sort komedie": (("comedy", "drama"), ("dark comedy", "satire")),
    "road trip": (("adventure", "comedy"), ("road trip", "journey")),
    "road movie": (("adventure", "drama"), ("road trip", "journey")),
    "slasher": (("horror", "thriller"), ("slasher", "killer")),
    "space opera": (("scifi", "adventure"), ("space", "galaxy")),
    "cyberpunk": (("scifi", "thriller"), ("cyberpunk", "future", "ai")),
    "psychological thriller": (("thriller", "mystery"), ("psychological", "mind")),
    "psykologisk thriller": (("thriller", "mystery"), ("psychological", "mind")),
    "courtroom drama": (("drama", "crime"), ("court", "trial", "lawyer")),
    "retssalsdrama": (("drama", "crime"), ("court", "trial", "lawyer")),
}

SEASONAL_TERMS = {
    "christmas": {
        "triggers": (
            "christmas",
            "xmas",
            "holiday",
            "jul",
            "julefilm",
            "juleserie",
            "jule",
        ),
        "keywords": ("christmas", "holiday", "santa"),
        "label_da": "Jul",
        "label_en": "Christmas",
    },
    "halloween": {
        "triggers": ("halloween", "spooky", "gyseraften", "uhyggelig efterår"),
        "keywords": ("halloween", "haunted", "ghost"),
        "label_da": "Halloween",
        "label_en": "Halloween",
    },
    "summer": {
        "triggers": ("summer", "sommer", "sommerfilm", "feriefilm", "beach"),
        "keywords": ("summer", "vacation", "beach"),
        "label_da": "Sommer",
        "label_en": "Summer",
    },
    "easter": {
        "triggers": ("easter", "påske", "påskefilm"),
        "keywords": ("easter", "spring"),
        "label_da": "Påske",
        "label_en": "Easter",
    },
}

_NEG_SEED_RE = re.compile(
    r"(?:,\s*)?\b(?:not\s+like|nothing\s+like|unlike|except|ikke\s+som|ikke\s+ligesom|uden\s+som)\s+"
    r"(?P<title>[^,.;!?]+?)(?=(?:\s*[,.;!?]|$|\s+\b(?:from|since|after|before|until|fra|efter|før|and\s+newer|og\s+nyere)\b))",
    re.IGNORECASE,
)

_POS_SEED_RE = re.compile(
    r"(?:,\s*)?\b(?:like|similar\s+to|som|ligesom)\s+"
    r"(?P<title>[^,.;!?]+?)(?=(?:\s*[,.;!?]|$|\s+\b(?:from|since|after|before|until|fra|efter|før|not\s+like|ikke\s+som|unlike|and\s+newer|og\s+nyere)\b))",
    re.IGNORECASE,
)

_YEAR_AND_NEWER_RE = re.compile(
    r"\b(?:from|since|after|fra|efter)\s+(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)(?!\s*(?:[-–]|to|til|and|og)\s*(?:19|20)\d{2}\b)(?:\s+(?:and\s+newer|and\s+later|onwards?|og\s+nyere|og\s+frem))?\b",
    re.IGNORECASE,
)
_YEAR_PLUS_RE = re.compile(
    r"\b(19\d{2}|20\d{2})\s*(?:\+|and\s+newer|and\s+later|onwards?|og\s+nyere|og\s+frem)\b",
    re.IGNORECASE,
)
_YEAR_BEFORE_RE = re.compile(
    r"\b(?:before|until|up\s+to|prior\s+to|før|indtil|op\s+til)\s+(19\d{2}|20\d{2})(?!['’]?(?:erne|s)\b)\b",
    re.IGNORECASE,
)


def _is_danish() -> bool:
    return (translation.get_language() or "da").lower().startswith("da")


def _genre_label(key: str) -> str:
    from app import discover

    entry = discover.GENRES.get(str(key).lower())
    if entry:
        return str(entry[0])
    return str(key).replace("_", " ").capitalize()


def _split_titles(raw: str) -> list[str]:
    parts = re.split(
        r"\s+(?:and|og|/)\s+", (raw or "").strip(" \"'.,!?"), flags=re.IGNORECASE
    )
    return [p.strip(" \"'.,!?") for p in parts if p.strip(" \"'.,!?")][:4]


def _resolve_seed_titles(
    names: list[str], media_type: str = ""
) -> tuple[list[str], list[str]]:
    from app import mood_search

    ids: list[str] = []
    titles: list[str] = []
    for name in names:
        resolved = mood_search.resolve_seed(name, media_type=media_type)
        if resolved is None:
            continue
        cid, display_title, _idx = resolved
        if cid not in ids:
            ids.append(cid)
            titles.append(display_title)
    return ids, titles


def parse_prompt(prompt: str, *, resolve_seeds: bool = True) -> dict:
    """Parse a natural-language prompt into structured filters and seed IDs."""
    from app import mood_search

    raw = " ".join((prompt or "").strip().split())
    work = raw

    # 1. Negative seeds ("not like Rush Hour", "ikke som Rush Hour")
    neg_seed_names: list[str] = []
    for match in list(_NEG_SEED_RE.finditer(work)):
        neg_seed_names.extend(_split_titles(match.group("title")))
    work = _NEG_SEED_RE.sub(" ", work)

    # 2. Positive seeds ("like 21 Jump Street", "som Dune og Arrival")
    pos_seed_names: list[str] = []
    for match in list(_POS_SEED_RE.finditer(work)):
        pos_seed_names.extend(_split_titles(match.group("title")))
    work = _POS_SEED_RE.sub(" ", work)

    # 3. Extended year patterns ("from 2000 and newer", "2000+", "fra 2000 og nyere")
    extra_year_min = None
    extra_year_max = None
    m_newer = _YEAR_AND_NEWER_RE.search(work) or _YEAR_PLUS_RE.search(work)
    if m_newer:
        extra_year_min = int(m_newer.group(1))
        work = work[: m_newer.start()] + " " + work[m_newer.end() :]
    m_before = _YEAR_BEFORE_RE.search(work)
    if m_before:
        extra_year_max = int(m_before.group(1))
        work = work[: m_before.start()] + " " + work[m_before.end() :]

    # 4. Hybrid subgenre aliases
    lowered = work.lower()
    subgenre_label = ""
    alias_genres: list[str] = []
    alias_keywords: list[str] = []
    for alias, (gkeys, kws) in SUBGENRE_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", lowered):
            if not subgenre_label:
                subgenre_label = alias
            for g in gkeys:
                if g not in alias_genres:
                    alias_genres.append(g)
            for kw in kws:
                if kw not in alias_keywords:
                    alias_keywords.append(kw)

    # 5. Seasonal themes
    seasonal_key = ""
    seasonal_keywords: list[str] = []
    for skey, spec in SEASONAL_TERMS.items():
        if any(re.search(rf"\b{re.escape(tr)}\b", lowered) for tr in spec["triggers"]):
            seasonal_key = skey
            seasonal_keywords = list(spec["keywords"])
            break

    # 6. Core Yamtrack mood_search.understand()
    work = " ".join(work.split())
    try:
        base = mood_search.understand(work) or {}
        rest = base.get("rest", "")
    except Exception:
        logger.warning(
            "ai_lists.parse_prompt: understand() failed for %r", work, exc_info=True
        )
        base, rest = {}, work

    media_type = base.get("type") if base.get("type") in ("movie", "tv") else ""
    year_min = (
        base.get("year_min") if base.get("year_min") is not None else extra_year_min
    )
    year_max = (
        base.get("year_max") if base.get("year_max") is not None else extra_year_max
    )

    genres: list[str] = []
    if base.get("genre"):
        genres.append(str(base["genre"]))
    for g in base.get("extra_genres") or ():
        if str(g) not in genres:
            genres.append(str(g))
    for g in alias_genres:
        if g not in genres:
            genres.append(g)

    # Resolve seed titles against catalog when available
    if not pos_seed_names and base.get("seed_title"):
        pos_seed_names.append(str(base["seed_title"]))

    pos_seed_ids: list[str] = []
    pos_seed_titles: list[str] = []
    neg_seed_ids: list[str] = []
    neg_seed_titles: list[str] = []
    if resolve_seeds:
        if pos_seed_names:
            pos_seed_ids, pos_seed_titles = _resolve_seed_titles(
                pos_seed_names, media_type=media_type
            )
        if neg_seed_names:
            neg_seed_ids, neg_seed_titles = _resolve_seed_titles(
                neg_seed_names, media_type=media_type
            )
    else:
        pos_seed_titles = pos_seed_names
        neg_seed_titles = neg_seed_names

    mood_parts = [p for p in (rest or "").strip().split() if p]
    for kw in (*alias_keywords, *seasonal_keywords):
        if kw not in mood_parts:
            mood_parts.append(kw)
    mood_query = " ".join(mood_parts)[:120]
    matched_tags = mood_search.match_tag_keys(raw)

    return {
        "prompt": raw,
        "media_type": media_type or "both",
        "genres": genres,
        "subgenre": subgenre_label,
        "seasonal": seasonal_key,
        "tags": matched_tags,
        "decade": base.get("decade"),
        "year_min": year_min,
        "year_max": year_max,
        "max_minutes": base.get("max_minutes"),
        "length": base.get("length") or "",
        "lang": base.get("lang") or "",
        "country": base.get("country") or "",
        "min_rating": base.get("min_rating"),
        "obscurity": base.get("obscurity") or "",
        "exclude_genres": list(base.get("exclude_genres") or ()),
        "exclude_words": list(base.get("exclude_words") or ()),
        "positive_seed_ids": pos_seed_ids,
        "positive_seed_titles": pos_seed_titles or pos_seed_names,
        "negative_seed_ids": neg_seed_ids,
        "negative_seed_titles": neg_seed_titles or neg_seed_names,
        "mood_query": mood_query,
    }


def generate_title(parsed: dict, prompt: str = "") -> str:
    """Generate a concise localized title from parsed AI list filters."""
    da = _is_danish()
    parts: list[str] = []

    if parsed.get("seasonal") in SEASONAL_TERMS:
        spec = SEASONAL_TERMS[parsed["seasonal"]]
        parts.append(spec["label_da"] if da else spec["label_en"])
    elif parsed.get("subgenre"):
        parts.append(parsed["subgenre"].capitalize())
    elif parsed.get("genres"):
        parts.append(_genre_label(str(parsed["genres"][0])))

    media_type = parsed.get("media_type") or "both"
    if media_type == "movie":
        parts.append("film" if da else "Movies")
    elif media_type == "tv":
        parts.append("serier" if da else "Shows")
    elif not parts:
        parts.append("AI-liste" if da else "AI Picks")

    pos_titles = parsed.get("positive_seed_titles") or []
    if pos_titles:
        like_word = "som" if da else "like"
        parts.append(f"{like_word} {pos_titles[0]}")

    year_min = parsed.get("year_min")
    year_max = parsed.get("year_max")
    decade = parsed.get("decade")
    if year_min and year_max:
        parts.append(f"({year_min}–{year_max})")
    elif year_min:
        parts.append(f"({'fra' if da else 'from'} {year_min})")
    elif year_max:
        parts.append(f"({'før' if da else 'before'} {year_max})")
    elif decade:
        try:
            d = int(decade)
            parts.append(f"({str(d)[-2:]}'erne)" if da else f"({d}s)")
        except (TypeError, ValueError):
            pass

    title = " ".join(parts).strip()
    if not title:
        title = (prompt or "").strip()[:80] or ("AI-liste" if da else "AI Picks")
    if len(title) > 80:
        title = title[:77].rstrip() + "..."
    return title


def filter_chips(parsed: dict) -> list[dict]:
    """Structured chips for Phone/TV display, localized to the active language."""
    da = _is_danish()
    chips: list[dict] = []
    if not isinstance(parsed, dict):
        return chips

    media_type = parsed.get("media_type")
    if media_type == "movie":
        chips.append(
            {"key": "type", "label": "Film" if da else "Movies", "value": "movie"}
        )
    elif media_type == "tv":
        chips.append({"key": "type", "label": "Serier" if da else "TV", "value": "tv"})

    if parsed.get("seasonal") in SEASONAL_TERMS:
        spec = SEASONAL_TERMS[parsed["seasonal"]]
        chips.append(
            {
                "key": "seasonal",
                "label": spec["label_da"] if da else spec["label_en"],
                "value": parsed["seasonal"],
            }
        )

    for title in parsed.get("positive_seed_titles") or ():
        chips.append(
            {
                "key": "seed",
                "label": f"{'Som' if da else 'Like'} {title}",
                "value": title,
            }
        )

    for title in parsed.get("negative_seed_titles") or ():
        chips.append(
            {
                "key": "exclude_seed",
                "label": f"{'Ikke som' if da else 'Not like'} {title}",
                "value": title,
            }
        )

    if parsed.get("year_min") and parsed.get("year_max"):
        chips.append(
            {
                "key": "year_range",
                "label": f"{parsed['year_min']}–{parsed['year_max']}",
                "value": f"{parsed['year_min']}-{parsed['year_max']}",
            }
        )
    elif parsed.get("year_min"):
        chips.append(
            {
                "key": "year_min",
                "label": f"{'Fra' if da else 'From'} {parsed['year_min']}",
                "value": str(parsed["year_min"]),
            }
        )
    elif parsed.get("year_max"):
        chips.append(
            {
                "key": "year_max",
                "label": f"{'Før' if da else 'Before'} {parsed['year_max']}",
                "value": str(parsed["year_max"]),
            }
        )
    elif parsed.get("decade"):
        try:
            d = int(parsed["decade"])
            chips.append(
                {
                    "key": "decade",
                    "label": f"{str(d)[-2:]}'erne" if da else f"{d}s",
                    "value": str(d),
                }
            )
        except (TypeError, ValueError):
            pass

    if parsed.get("max_minutes"):
        chips.append(
            {
                "key": "max_minutes",
                "label": f"Under {parsed['max_minutes']} min",
                "value": str(parsed["max_minutes"]),
            }
        )

    for g in (parsed.get("genres") or ())[:3]:
        chips.append({"key": "genre", "label": _genre_label(str(g)), "value": str(g)})

    for g in parsed.get("exclude_genres") or ():
        chips.append(
            {
                "key": "exclude_genre",
                "label": f"{'Ikke' if da else 'No'} {_genre_label(str(g)).lower()}",
                "value": str(g),
            }
        )

    for w in parsed.get("exclude_words") or ():
        chips.append(
            {
                "key": "exclude_word",
                "label": f"{'Ikke' if da else 'No'} {w}",
                "value": str(w),
            }
        )

    if parsed.get("min_rating"):
        chips.append(
            {
                "key": "min_rating",
                "label": f"Min. {parsed['min_rating']}/10",
                "value": str(parsed["min_rating"]),
            }
        )

    if parsed.get("obscurity") == "hidden":
        chips.append(
            {
                "key": "obscurity",
                "label": "Skjulte perler" if da else "Hidden gems",
                "value": "hidden",
            }
        )
    elif parsed.get("obscurity") == "mainstream":
        chips.append(
            {
                "key": "obscurity",
                "label": "Kendte" if da else "Popular",
                "value": "mainstream",
            }
        )

    return chips


def _negative_scores(neg_seed_ids: list[str]) -> dict[str, float]:
    from app import taste_model

    penalties: dict[str, float] = {}
    for neg_id in neg_seed_ids or ():
        try:
            sims = taste_model.similar(neg_id, limit=120) or []
        except (OSError, RuntimeError, ValueError, TypeError):
            sims = []
        penalties[neg_id] = 1.0
        for cid, sc in sims:
            penalties[cid] = max(penalties.get(cid, 0.0), float(sc))
    return penalties


def _positive_scores(pos_seed_ids: list[str]) -> dict[str, float]:
    """Blend similarity across all positive seeds so multi-seed prompts honor every seed."""
    if len(pos_seed_ids) <= 1:
        return {}
    from app import taste_model

    per_seed: dict[str, list[float]] = {}
    for sid in pos_seed_ids:
        try:
            sims = taste_model.similar(sid, limit=150) or []
        except (OSError, RuntimeError, ValueError, TypeError):
            sims = []
        for cid, sc in sims:
            per_seed.setdefault(cid, []).append(float(sc))
    n = len(pos_seed_ids)
    # Favor candidates echoed by multiple positive seeds while still rewarding strong single-seed matches.
    return {cid: max(vals) + 0.5 * (sum(vals) / n) for cid, vals in per_seed.items()}


def _matches_hard_filters(title, parsed: dict) -> bool:
    media_type = parsed.get("media_type") or "both"
    if media_type in ("movie", "tv") and getattr(title, "media_type", "") != media_type:
        return False
    year = getattr(title, "year", None)
    if parsed.get("year_min") and (year is None or int(year) < int(parsed["year_min"])):
        return False
    return not (
        parsed.get("year_max") and (year is None or int(year) > int(parsed["year_max"]))
    )


def _select_candidates(
    user, parsed: dict, limit: int, recent_ids: list[str], list_id=None
) -> list:
    """Rank and rotate up to [limit] titles for an AI list."""
    from app import discover, impressions, taste_model

    # Never fall back to the raw prompt here: re-parsing "not like Star Wars"
    # through mood_search turns negated titles into positive mood terms.
    mood_text = (parsed.get("mood_query") or "").strip()
    query = {"stemning": mood_text} if mood_text else {}
    if parsed.get("media_type") in ("movie", "tv"):
        query["type"] = parsed["media_type"]
    all_genres = [g for g in (parsed.get("genres") or ()) if g in discover.GENRES]
    if all_genres:
        query["genre"] = str(all_genres[0])
    if parsed.get("decade"):
        query["decade"] = str(parsed["decade"])
    if parsed.get("country"):
        query["country"] = str(parsed["country"])
    if parsed.get("lang"):
        query["lang"] = str(parsed["lang"])

    filters = discover.Filters.from_query(query)
    if parsed.get("year_min"):
        filters.year_min = int(parsed["year_min"])
    if parsed.get("year_max"):
        filters.year_max = int(parsed["year_max"])
    if parsed.get("max_minutes"):
        filters.max_minutes = int(parsed["max_minutes"])
    if parsed.get("min_rating"):
        filters.min_rating = float(parsed["min_rating"])
    if parsed.get("obscurity"):
        filters.obscurity = str(parsed["obscurity"])
    if parsed.get("exclude_genres"):
        filters.exclude_genres = tuple(parsed["exclude_genres"])
    if parsed.get("exclude_words"):
        filters.exclude_words = tuple(parsed["exclude_words"])

    pos_ids = list(parsed.get("positive_seed_ids") or ())
    if pos_ids:
        filters.seed_id = pos_ids[0]

    # Query the candidate pool across all positive seeds (not just pos_ids[0]).
    pool_titles = []
    pos_boosts = _positive_scores(pos_ids)
    try:
        ctx = discover.context(user)
        plan = (
            discover.mood_plan(
                filters.mood, seed_id=filters.seed_id, obscurity=filters.obscurity
            )
            if (filters.mood or filters.seed_id)
            else None
        )
        where, params = discover._where(filters, plan=plan)
        title_params = dict(params)
        use_plan_join = plan is not None and filters.sort == "match"
        join = plan["join"] if use_plan_join else ""
        if use_plan_join and plan.get("join_params"):
            title_params.update(plan["join_params"])
        raw_pool = list(
            discover.scored_titles(
                user,
                ctx,
                where,
                title_params,
                order=discover.order_of(filters, plan=plan),
                limit=CANDIDATE_POOL,
                offset=0,
                join=join,
            )
        )
        pool_titles = [
            item[0] if isinstance(item, tuple) else item for item in raw_pool
        ]
        # Pull extra candidates matched by positive seeds 2..N under the same hard filters.
        if len(pos_ids) > 1 and pos_boosts:
            have_cids = {t.content_id for t in pool_titles}
            extra_cids = [
                cid
                for cid, _sc in sorted(pos_boosts.items(), key=lambda kv: -kv[1])
                if cid not in have_cids and cid not in pos_ids
            ][:CANDIDATE_POOL]
            if extra_cids:
                no_seed_filters = discover.Filters.from_query(query)
                no_seed_filters.mood = ""
                no_seed_filters.year_min = filters.year_min
                no_seed_filters.year_max = filters.year_max
                no_seed_filters.max_minutes = filters.max_minutes
                no_seed_filters.min_rating = filters.min_rating
                no_seed_filters.obscurity = filters.obscurity
                no_seed_filters.exclude_genres = filters.exclude_genres
                no_seed_filters.exclude_words = filters.exclude_words
                ex_where, ex_params = discover._where(no_seed_filters)
                ex_where = (
                    f"({ex_where}) AND t.content_id IN (SELECT unnest(strs($extra_seed_ids)))"
                    " AND t.content_id NOT IN (SELECT unnest(strs($pos_seed_ids)))"
                )
                ex_params["extra_seed_ids"] = extra_cids
                ex_params["pos_seed_ids"] = pos_ids
                extra_pool = list(
                    discover.scored_titles(
                        user,
                        ctx,
                        ex_where,
                        ex_params,
                        limit=CANDIDATE_POOL,
                    )
                )
                pool_titles.extend(
                    item[0] if isinstance(item, tuple) else item for item in extra_pool
                )
    except Exception:
        logger.warning(
            "ai_lists filtered scored_titles query failed, falling back to results()",
            exc_info=True,
        )
        try:
            cards, _total = discover.results(user, filters)
            pool_titles = [c.title for c in cards]
        except Exception:
            logger.warning("ai_lists candidate query fallback failed", exc_info=True)

    # Apply multi-seed boost, soft genre boost, title_tags boost, and negative seed penalty.
    soft_genres = set(all_genres[1:])
    parsed_tags = [str(tag) for tag in (parsed.get("tags") or ()) if tag]
    tag_hits: dict[str, int] = {}
    if parsed_tags and pool_titles:
        from integrations import catalog_store

        store = catalog_store.get()
        if store is not None and catalog_store.has_table_in(store, "title_tags"):
            try:
                rows = store.rows(
                    """
                    SELECT t.content_id, count(*) FROM c.titles t
                    JOIN c.title_tags g USING (idx)
                    WHERE g.keep
                      AND g.tag IN (SELECT unnest(strs($tags)))
                      AND t.content_id IN (SELECT unnest(strs($cids)))
                    GROUP BY t.content_id
                    """,
                    {
                        "tags": parsed_tags,
                        "cids": [t.content_id for t in pool_titles],
                    },
                )
                tag_hits = {cid: int(cnt) for cid, cnt in rows}
            except Exception:  # noqa: BLE001 - catalog from before title_tags
                tag_hits = {}
    neg_penalties = _negative_scores(list(parsed.get("negative_seed_ids") or ()))
    scored: list[tuple[float, object]] = []
    seen_cids = set()
    for idx, t in enumerate(pool_titles):
        cid = t.content_id
        if cid in seen_cids or cid in pos_ids or not _matches_hard_filters(t, parsed):
            continue
        seen_cids.add(cid)
        neg_sim = neg_penalties.get(cid, 0.0)
        if neg_sim >= NEGATIVE_SEED_DROP_SIM:
            continue
        base_score = 1.0 - idx * 0.004
        if pos_boosts:
            base_score += pos_boosts.get(cid, 0.0) * 0.25
        if soft_genres:
            raw_g = getattr(t, "genres", None) or ()
            t_genres = {str(g).lower() for g in raw_g}
            if hasattr(discover, "genre_keys"):
                try:
                    t_genres |= {str(g).lower() for g in discover.genre_keys(t)}
                except (AttributeError, TypeError, ValueError):
                    logger.debug("genre_keys failed for %s", cid, exc_info=True)
            hits = len(t_genres & soft_genres)
            if hits:
                base_score += hits * 0.08
        if tag_hits.get(cid):
            base_score += min(0.24, tag_hits[cid] * 0.12)
        score = base_score - (neg_sim * NEGATIVE_SEED_PENALTY)
        scored.append((score, t))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    by_cid = {t.content_id: t for _sc, t in scored}
    ranked_ids = [t.content_id for _sc, t in scored]

    # Rolling 3-hour rotation: fresh candidates lead positions 1..(limit - keep_n),
    # while up to ~half of the previous refresh's items slide down and cycle out
    # cleanly on the next refresh instead of pinning positions 1-15 forever.
    slot = taste_model.slot()
    rotation_key = (
        f"ai-list:{list_id}"
        if list_id is not None
        else f"ai-list:{parsed.get('prompt', '')[:40]}"
    )
    freshened = impressions.freshen(user, rotation_key, ranked_ids, slot)
    recent_set = set(recent_ids or ())
    keep_n = int(limit * RECENT_KEEP_RATIO) if recent_set else 0
    fresh_head_n = max(1, limit - keep_n) if recent_set else limit
    fresh_pool = [cid for cid in freshened if cid not in recent_set]
    recent_order = [cid for cid in freshened if cid in recent_set]
    chosen_ids: list[str] = []
    chosen_set: set[str] = set()
    col_counts: dict[str, int] = {}

    def _can_add(cid: str) -> bool:
        if cid in chosen_set:
            return False
        col_id = str(getattr(by_cid[cid], "collection_id", "") or "")
        return not (col_id and col_counts.get(col_id, 0) >= MAX_PER_COLLECTION)

    def _add(cid: str) -> None:
        chosen_ids.append(cid)
        chosen_set.add(cid)
        col_id = str(getattr(by_cid[cid], "collection_id", "") or "")
        if col_id:
            col_counts[col_id] = col_counts.get(col_id, 0) + 1

    # 1. Lead with fresh slot-rotated picks so top positions turn every 3h refresh.
    for cid in fresh_pool:
        if _can_add(cid):
            _add(cid)
        if len(chosen_ids) >= fresh_head_n:
            break
    # 2. Retain up to keep_n titles from the previous list (in freshened order).
    for cid in recent_order:
        if _can_add(cid):
            _add(cid)
        if len(chosen_ids) >= limit:
            break
    # 3. Fill any remaining slots (e.g. small pools) from freshened.
    for cid in freshened:
        if _can_add(cid):
            _add(cid)
        if len(chosen_ids) >= limit:
            break

    return [by_cid[cid] for cid in chosen_ids]


def refresh_ai_list(custom_list, user=None, *, reparse: bool = False) -> int:
    """Populate/rotate an AI CustomList's items (up to ai_limit=30). Returns item count."""
    from friends import services
    from lists.models import CustomListItem

    owner = user or custom_list.owner
    if reparse or not custom_list.ai_filters:
        parsed = parse_prompt(custom_list.ai_prompt, resolve_seeds=True)
        custom_list.ai_filters = parsed
    else:
        parsed = dict(custom_list.ai_filters)

    limit = max(1, min(int(custom_list.ai_limit or DEFAULT_LIMIT), 60))
    titles = _select_candidates(
        owner,
        parsed,
        limit=limit,
        recent_ids=list(custom_list.ai_recent_ids or []),
        list_id=custom_list.pk,
    )
    if not titles:
        custom_list.ai_last_refreshed = timezone.now()
        custom_list.save(update_fields=["ai_filters", "ai_last_refreshed"])
        return 0

    items = []
    new_recent_ids = []
    for title in titles:
        item = services.item_for(title.media_type, str(title.tmdb_id), "tmdb")
        if item is not None:
            items.append(item)
            new_recent_ids.append(title.content_id)

    with transaction.atomic():
        # Diff-update existing CustomListItem rows so retained items keep their id & date_added.
        existing = {
            row.item_id: row
            for row in CustomListItem.objects.filter(custom_list=custom_list)
        }
        wanted_ids = {item.pk for item in items}
        stale_pks = [
            row.pk for item_id, row in existing.items() if item_id not in wanted_ids
        ]
        if stale_pks:
            CustomListItem.objects.filter(pk__in=stale_pks).delete()
        to_update = []
        to_create = []
        for pos, item in enumerate(items, start=1):
            row = existing.get(item.pk)
            if row is not None:
                if row.position != pos:
                    row.position = pos
                    to_update.append(row)
            else:
                to_create.append(
                    CustomListItem(custom_list=custom_list, item=item, position=pos)
                )
        if to_update:
            CustomListItem.objects.bulk_update(to_update, ["position"])
        if to_create:
            CustomListItem.objects.bulk_create(to_create)
        custom_list.ai_filters = parsed
        custom_list.ai_recent_ids = new_recent_ids[:limit]
        custom_list.ai_last_refreshed = timezone.now()
        custom_list.save(
            update_fields=["ai_filters", "ai_recent_ids", "ai_last_refreshed"]
        )

    return len(items)
