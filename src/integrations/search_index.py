"""In-memory prefix + RapidFuzz search index for sub-5 ms autocomplete & search.

DuckDB's own performance guide notes that concurrent small OLTP/typeahead queries
are not its strength. This module builds one compact, pre-folded snapshot per
``(user_id, store_name, vis_stamp)`` lazily (single-flight per key) and serves:

- ``suggest_titles`` / ``suggest_people``: O(1) prefix->top-K lookup + RapidFuzz
- ``search_title_ids``: ranked content_ids for fast ``search_view`` hydration
- ``search_people``: O(1) prefix->top-K + substring + RapidFuzz (when 0 hits)
- ``search_collections``: instant in-memory scan over pre-folded franchise names
- ``closest_title``: SIMD RapidFuzz autocorrect over folded title strings

All callers should still re-filter ``_hidden(user)`` (not_for_me / not_now) per
request so feedback takes effect immediately without rebuilding the snapshot.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass

from django.core.cache import cache

from integrations import silo_catalog

logger = logging.getLogger(__name__)

MAX_SNAPSHOTS = 6
TITLE_PREFIX_CAP = 60
PEOPLE_PREFIX_CAP = 40
MAX_PREFIX_LEN = 4
MIN_PREFIX_LEN = 2
FUZZY_CUTOFF = 0.84
_WORD_SPLIT_RE = re.compile(r"[^a-z0-9]+")

try:
    from rapidfuzz import fuzz as _rf_fuzz  # type: ignore[import-not-found]
    from rapidfuzz import process as _rf_process  # type: ignore[import-not-found]
    from rapidfuzz.distance import JaroWinkler as _rf_jw  # type: ignore[import-not-found]  # noqa: N813

    _HAS_RAPIDFUZZ = True
except Exception:  # noqa: BLE001
    _rf_fuzz = None
    _rf_process = None
    _rf_jw = None
    _HAS_RAPIDFUZZ = False


def _fold(text: str | None) -> str:
    from integrations import app_more

    return app_more.fold(text or "")


def _words(folded: str) -> list[str]:
    return [w for w in _WORD_SPLIT_RE.split(folded) if len(w) >= MIN_PREFIX_LEN]


def _add_prefixes(table: dict[str, list[int]], text: str, idx: int, cap: int) -> None:
    if not text:
        return
    seen_local: set[str] = set()
    # Whole-string prefixes
    max_p = min(MAX_PREFIX_LEN, len(text))
    for n in range(MIN_PREFIX_LEN, max_p + 1):
        p = text[:n]
        if p not in seen_local:
            seen_local.add(p)
            bucket = table.setdefault(p, [])
            if len(bucket) < cap:
                bucket.append(idx)
    # Word-start prefixes
    for word in _words(text):
        w_max = min(MAX_PREFIX_LEN, len(word))
        for n in range(MIN_PREFIX_LEN, w_max + 1):
            p = word[:n]
            if p not in seen_local:
                seen_local.add(p)
                bucket = table.setdefault(p, [])
                if len(bucket) < cap:
                    bucket.append(idx)


@dataclass(slots=True)
class _TitleRow:
    content_id: str
    media_type: str
    tmdb_id: str
    title: str
    title_da: str
    language: str
    year: int | None
    image: str
    vote_count: int
    fold_title: str
    fold_da: str
    fold_orig: str


@dataclass(slots=True)
class _PersonRow:
    tmdb_id: str
    name: str
    count: int
    fold_name: str


@dataclass(slots=True)
class _CollectionRow:
    id: str
    name: str
    count: int
    poster: str | None
    backdrop: str | None
    fold_name: str


class SearchSnapshot:
    """Immutable pre-folded in-memory search snapshot for one catalog version."""

    def __init__(
        self,
        titles: list[_TitleRow],
        people: list[_PersonRow],
        collections: list[_CollectionRow],
    ) -> None:
        self.titles = titles
        self.people = people
        self.collections = collections

        self.title_prefixes: dict[str, list[int]] = {}
        self.title_fold_choices: list[str] = []
        self.title_fold_to_idx: list[int] = []
        for idx, t in enumerate(titles):
            seen_folds: set[str] = set()
            for f in (t.fold_title, t.fold_da, t.fold_orig):
                if f:
                    _add_prefixes(self.title_prefixes, f, idx, TITLE_PREFIX_CAP)
                    if f not in seen_folds:
                        seen_folds.add(f)
                        self.title_fold_choices.append(f)
                        self.title_fold_to_idx.append(idx)

        self.people_prefixes: dict[str, list[int]] = {}
        self.people_fold_choices: list[str] = []
        for idx, p in enumerate(people):
            _add_prefixes(self.people_prefixes, p.fold_name, idx, PEOPLE_PREFIX_CAP)
            self.people_fold_choices.append(p.fold_name)

    def _title_rank(self, t: _TitleRow, q: str) -> tuple[int, int] | None:
        folds = [f for f in (t.fold_title, t.fold_da, t.fold_orig) if f]
        if not folds:
            return None
        if any(f == q for f in folds):
            tier = 0
        elif any(f.startswith(q) for f in folds):
            tier = 1
        elif any(f" {q}" in f for f in folds):
            tier = 2
        elif any(q in f for f in folds):
            tier = 3
        else:
            return None
        return (tier, -t.vote_count)

    def _fuzzy_title_indices(self, q: str, exclude: set[int], limit: int) -> list[int]:
        if len(q) < 4 or limit <= 0 or not self.title_fold_choices:
            return []
        if _HAS_RAPIDFUZZ and _rf_process is not None and _rf_jw is not None:
            hits = _rf_process.extract(
                q,
                self.title_fold_choices,
                scorer=_rf_jw.normalized_similarity,
                score_cutoff=FUZZY_CUTOFF,
                limit=limit + len(exclude) + 8,
            )
            out: list[int] = []
            for _text, _score, choice_pos in hits:
                idx = self.title_fold_to_idx[choice_pos]
                if idx not in exclude:
                    exclude.add(idx)
                    out.append(idx)
                    if len(out) >= limit:
                        break
            return out
        return []

    def search_titles(
        self, query: str, limit: int = 40, *, allow_fuzzy: bool = True
    ) -> list[_TitleRow]:
        q = _fold(query)[:100]
        if len(q) < 2:
            return []
        prefix = q[: min(MAX_PREFIX_LEN, len(q))]
        candidate_indices = self.title_prefixes.get(prefix)
        scored: list[tuple[tuple[int, int], int]] = []
        seen: set[int] = set()
        if candidate_indices:
            for idx in candidate_indices:
                rank = self._title_rank(self.titles[idx], q)
                if rank is not None:
                    scored.append((rank, idx))
                    seen.add(idx)
        # If prefix bucket was capped or didn't yield enough hits, scan pre-folded titles in RAM
        # (very fast in CPython compared to DuckDB fold_sql).
        if len(scored) < limit:
            for idx, t in enumerate(self.titles):
                if idx in seen:
                    continue
                rank = self._title_rank(t, q)
                if rank is not None:
                    scored.append((rank, idx))
                    seen.add(idx)
        scored.sort(key=lambda pair: pair[0])
        result_indices = [idx for _rank, idx in scored[:limit]]
        # Short-circuit fuzzy scan when we already have plenty of exact/prefix hits.
        if allow_fuzzy and len(result_indices) < min(limit, 8) and len(q) >= 4:
            result_indices.extend(
                self._fuzzy_title_indices(q, seen, limit - len(result_indices))
            )
        return [self.titles[idx] for idx in result_indices]

    def search_people(self, query: str, limit: int = 12) -> list[dict]:
        q = _fold(query)[:100]
        if len(q) < 3:
            return []
        prefix = q[: min(MAX_PREFIX_LEN, len(q))]
        candidate_indices = self.people_prefixes.get(prefix)
        hits: list[tuple[float, int, str, str]] = []
        seen: set[int] = set()

        def _score_person(idx: int) -> None:
            p = self.people[idx]
            fn = p.fold_name
            if fn == q:
                sc = 1.0
            elif fn.startswith(q) or f" {q}" in fn:
                sc = 0.97
            elif q in fn:
                sc = 0.94
            else:
                return
            hits.append((sc, p.count, p.tmdb_id, p.name))
            seen.add(idx)

        if candidate_indices:
            for idx in candidate_indices:
                _score_person(idx)
        if len(hits) < limit:
            for idx in range(len(self.people)):
                if idx not in seen:
                    _score_person(idx)

        # Short-circuit fuzzy scan whenever exact/prefix/substring already found >= 1 person.
        if (
            not hits
            and len(q) >= 4
            and _HAS_RAPIDFUZZ
            and _rf_process is not None
            and _rf_jw is not None
        ):
            fuzzy = _rf_process.extract(
                q,
                self.people_fold_choices,
                scorer=_rf_jw.normalized_similarity,
                score_cutoff=FUZZY_CUTOFF,
                limit=limit,
            )
            for _text, sc, idx in fuzzy:
                p = self.people[idx]
                hits.append((float(sc), p.count, p.tmdb_id, p.name))

        hits.sort(key=lambda row: (-row[0], -row[1], row[2]))
        return [
            {"tmdb_id": tmdb_id, "name": name, "count": count, "score": sc}
            for sc, count, tmdb_id, name in hits[:limit]
        ]

    def search_collections(self, query: str, limit: int = 8) -> list[dict]:
        q = _fold(query)[:100]
        if len(q) < 3:
            return []
        hits: list[tuple[int, int, _CollectionRow]] = []
        seen: set[str] = set()
        for col in self.collections:
            if q in col.fold_name:
                starts = 0 if col.fold_name.startswith(q) else 1
                hits.append((starts, -col.count, col))
                seen.add(col.id)
        if (
            not hits
            and len(q) >= 4
            and _HAS_RAPIDFUZZ
            and _rf_process is not None
            and _rf_jw is not None
        ):
            choices = [c.fold_name for c in self.collections]
            for _text, _sc, idx in _rf_process.extract(
                q,
                choices,
                scorer=_rf_jw.normalized_similarity,
                score_cutoff=FUZZY_CUTOFF,
                limit=limit,
            ):
                col = self.collections[idx]
                if col.id not in seen:
                    hits.append((2, -col.count, col))
                    seen.add(col.id)
        hits.sort(key=lambda row: (row[0], row[1]))
        return [
            {
                "id": col.id,
                "name": col.name,
                "count": col.count,
                "poster": col.poster,
                "backdrop": col.backdrop,
            }
            for _s, _c, col in hits[:limit]
        ]

    def closest_title(self, query: str) -> str:
        q = _fold(query)[:100]
        if len(q) < 4 or not self.title_fold_choices:
            return ""
        if _HAS_RAPIDFUZZ and _rf_process is not None and _rf_fuzz is not None:
            hit = _rf_process.extractOne(
                q, self.title_fold_choices, scorer=_rf_fuzz.ratio, score_cutoff=70
            )
            if hit is not None:
                idx = self.title_fold_to_idx[hit[2]]
                t = self.titles[idx]
                return t.title or t.title_da
        return ""


_lock = threading.Lock()
_key_locks: dict[tuple[int, str, int], threading.Lock] = {}
_snapshots: OrderedDict[tuple[int, str, int], SearchSnapshot] = OrderedDict()


def _build_snapshot(user, store) -> SearchSnapshot:
    original = getattr(store, "has_original_title", False)
    orig_expr = "coalesce(t.original_title, '')" if original else "''"
    title_sql = f"""
        SELECT t.content_id, t.media_type, t.tmdb_id, t.title,
               coalesce(t.title_da, ''), coalesce(t.language, ''),
               t.year, coalesce(t.image, ''), coalesce(t.vote_count, 0),
               {orig_expr}
        FROM c.titles t
        WHERE {silo_catalog.VISIBLE_SQL}
        ORDER BY coalesce(t.vote_count, 0) DESC, t.content_id
    """
    titles: list[_TitleRow] = []
    for r in store.rows(title_sql, {"user_id": user.id}):
        title = str(r[3] or "")
        title_da = str(r[4] or "")
        orig = str(r[9] or "")
        titles.append(
            _TitleRow(
                content_id=str(r[0]),
                media_type=str(r[1]),
                tmdb_id=str(r[2]),
                title=title,
                title_da=title_da,
                language=str(r[5] or ""),
                year=int(r[6]) if r[6] is not None else None,
                image=str(r[7] or ""),
                vote_count=int(r[8] or 0),
                fold_title=_fold(title),
                fold_da=_fold(title_da),
                fold_orig=_fold(orig),
            )
        )

    people_sql = f"""
        SELECT p.person, any_value(p.name), count(DISTINCT p.idx) AS n
        FROM c.title_people p JOIN c.titles t ON t.idx = p.idx
        WHERE {silo_catalog.VISIBLE_SQL}
        GROUP BY p.person
        ORDER BY n DESC, p.person
    """
    people: list[_PersonRow] = []
    for r in store.rows(people_sql, {"user_id": user.id}):
        name = str(r[1] or "")
        if not name:
            continue
        people.append(
            _PersonRow(
                tmdb_id=str(r[0]),
                name=name,
                count=int(r[2] or 0),
                fold_name=_fold(name),
            )
        )

    col_sql = f"""
        SELECT t.collection_id, any_value(t.collection_name), count(*) AS n,
               arg_min(t.image, coalesce(t.year, 9999)),
               arg_min(t.backdrop, coalesce(t.year, 9999))
        FROM c.titles t
        WHERE {silo_catalog.VISIBLE_SQL} AND t.collection_id <> ''
        GROUP BY t.collection_id
        ORDER BY n DESC
    """
    collections: list[_CollectionRow] = []
    for r in store.rows(col_sql, {"user_id": user.id}):
        name = str(r[1] or "")
        if not name:
            continue
        collections.append(
            _CollectionRow(
                id=str(r[0]),
                name=name,
                count=int(r[2] or 0),
                poster=str(r[3]) if r[3] else None,
                backdrop=str(r[4]) if r[4] else None,
                fold_name=_fold(name),
            )
        )

    return SearchSnapshot(titles, people, collections)


def get_snapshot(user) -> SearchSnapshot | None:
    """Return the warm in-memory snapshot for ``user``, building it once per catalog version."""
    from integrations import catalog_store

    if not silo_catalog.has_index(user):
        return None
    store = catalog_store.get(user)
    if store is None:
        return None
    store_name = getattr(store, "name", "") or ""
    vis_stamp = int(
        cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    )
    key = (int(user.id), store_name, vis_stamp)

    with _lock:
        snap = _snapshots.get(key)
        if snap is not None:
            _snapshots.move_to_end(key)
            return snap
        key_lock = _key_locks.setdefault(key, threading.Lock())

    with key_lock:
        with _lock:
            snap = _snapshots.get(key)
            if snap is not None:
                _snapshots.move_to_end(key)
                return snap
        try:
            built = _build_snapshot(user, store)
        except Exception:
            logger.warning(
                "search_index build failed for user %s", user.id, exc_info=True
            )
            with _lock:
                _key_locks.pop(key, None)
            return None
        with _lock:
            _snapshots[key] = built
            _snapshots.move_to_end(key)
            while len(_snapshots) > MAX_SNAPSHOTS:
                _snapshots.popitem(last=False)
            _key_locks.pop(key, None)
        return built
