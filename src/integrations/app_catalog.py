"""The apps' whole catalog, genre tiles and person pages (integrations.app_api's helpers).

catalog(): every film or series the user can see in Silo, filtered and sorted
in the catalog file (one DuckDB query for the page asked for: the titles of
that slice and the count of all that match) and paged with an offset cursor
over a stable order (ties broken by content id). Only the slice is made into
cards. Facets (genres, decades, languages, countries, age ratings) count the
user's whole catalog of that type, not narrowed by the other filters; they
are worked out in one query of their own and kept FACETS_SECONDS per user,
type and language, so a page with them cached costs nothing more and
``facets=0`` leaves them out.

genres(): the genres of one type with how many titles each has and the
backdrop of a popular title in it, for genre tiles and the Film / Serier
pages' genre row.

person(): an actor's or director's titles the user can see in Silo, from
TMDB's credits (app.people, cached a day) matched against the catalog file.
"""

import logging

from django.core.cache import cache
from django.utils import translation
from django.utils.translation import gettext as _

from integrations import catalog_store, silo_catalog

logger = logging.getLogger(__name__)

TYPES = ("movie", "tv")
SORTS = (
    "recommended",
    "match",
    "popular",
    "added",
    "released",
    "rating",
    "rt",
    "imdb",
    "friends",
    "shortest",
    "longest",
    "title",
    "list_added",
)
WATCHED = ("any", "unwatched", "watched", "started")
DEFAULT_LIMIT = 30
MOST = 100
FACETS_SECONDS = 10 * 60
FACETS_KEY = "app-api:facets:{user_id}:{type}:{lang}:{store}:{stamp}"
GENRES_KEY = "app-api:genres:{user_id}:{type}:{lang}:{store}:{stamp}"
PERSON_ITEMS = 20
TILE_BACKDROPS = 6  # backdrops looked at per genre, so tiles side by side differ

# The title the card shows (silo_catalog.Title.title), as SQL
TITLE_SQL = (
    "CASE WHEN $danish AND t.language = 'da' AND coalesce(t.title_da, '') <> '' "
    "THEN t.title_da ELSE t.title END"
)
# Danish order: ... z, æ, ø, å (ä and ö with them); other accents as their letters
COLLATED_SQL = (
    "strip_accents(replace(replace(replace(replace(replace(lower("
    + TITLE_SQL
    + "), 'æ', 'z{'), 'ä', 'z{'), 'ø', 'z|'), 'ö', 'z|'), 'å', 'z}'))"
)
RUNTIME_SQL = "CASE WHEN coalesce(t.runtime, 0) > 0 THEN t.runtime END"
# Danish age ratings as years (lantern-tv-api's BrowseService.ageOf): A is 0
AGE_SQL = (
    "CASE WHEN upper(trim(coalesce(t.content_rating, ''))) IN "
    "('A', 'T', 'U', 'G', 'TP', 'ALLE', '0', 'L', 'AL') THEN 0 "
    "ELSE TRY_CAST(nullif(regexp_extract(t.content_rating, '\\d+'), '') AS INTEGER) END"
)
AGE_BUCKET_SQL = (
    f"CASE WHEN ({AGE_SQL}) IS NULL THEN NULL WHEN ({AGE_SQL}) <= 0 THEN 'A' "
    f"WHEN ({AGE_SQL}) <= 7 THEN '7' WHEN ({AGE_SQL}) <= 11 THEN '11' ELSE '15' END"
)
ORDERS = {
    "recommended": "s.exact DESC, t.popularity DESC",
    "match": "s.match DESC, t.quality DESC",
    "popular": "coalesce(t.popularity, 0) DESC",
    "added": "t.added_at DESC NULLS LAST",
    "released": "coalesce(t.year, 0) DESC, coalesce(t.popularity, 0) DESC",
    "rating": "t.quality DESC NULLS LAST, coalesce(t.vote_count, 0) DESC",
    # Silo's Rotten Tomatoes and IMDb ratings (SiloTitle): titles without one last
    "rt": "t.rt_critics DESC NULLS LAST, t.rt_audience DESC NULLS LAST, t.quality DESC NULLS LAST",
    "imdb": "t.imdb_rating DESC NULLS LAST, coalesce(t.vote_count, 0) DESC",
    "friends": "s.friends_avg DESC NULLS LAST, s.exact DESC",
    "shortest": f"{RUNTIME_SQL} ASC NULLS LAST",
    "longest": f"{RUNTIME_SQL} DESC NULLS LAST",
    "title": f"{COLLATED_SQL} ASC",
    # Min liste: newest on the list first ($list_order: _list_order), then the rest
    "list_added": (
        "coalesce(list_position(strs($list_order), t.mkey), 1000000000) ASC, "
        "t.added_at DESC NULLS LAST"
    ),
}
# The column a sort needs; a catalog file made before it was added sorts by "rating"
SORT_COLUMNS = {"rt": "rt_critics", "imdb": "imdb_rating"}
# Genre tiles' colours, by genre key (app.discover.GENRES)
COLORS = {
    "action": "#C2410C",
    "adventure": "#B45309",
    "animation": "#0E7490",
    "comedy": "#CA8A04",
    "crime": "#334155",
    "documentary": "#4D7C0F",
    "drama": "#9F1239",
    "family": "#0F766E",
    "fantasy": "#6D28D9",
    "history": "#78350F",
    "horror": "#7F1D1D",
    "music": "#BE185D",
    "mystery": "#3730A3",
    "romance": "#DB2777",
    "scifi": "#1D4ED8",
    "thriller": "#1F2937",
    "war": "#57534E",
    "western": "#92400E",
}


class BadQuery(ValueError):
    """A parameter the catalog cannot take: bad_sort, bad_filter, bad_cursor."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# Genres -----------------------------------------------------------------------------


def genre_label(key):
    """A genre key's name in the active language ("comedy" -> "Komedie")."""
    from app import discover

    found = discover.GENRES.get(key)
    return str(found[0]) if found else key


def card_genres(names):
    """A title's TMDB genres as our genre labels in the active language.

    "Comedy" -> "Komedie", "Action & Adventure" -> "Action", "Eventyr";
    names we have no genre for are kept as they are, so nothing is lost.
    Cards then use the same names as the genre filters and tiles.
    """
    from app import discover

    lowered = {name.lower(): keys for name, keys in discover.GENRE_KEYS_OF_NAME.items()}
    found = []
    for name in names or ():
        keys = lowered.get(str(name).lower())
        if keys:
            found += [genre_label(key) for key in keys]
        else:
            found.append(str(name))
    return list(dict.fromkeys(found))


def genre_keys(names):
    """The genre keys the apps' genre names stand for.

    A name is a key ("comedy"), its Danish or English label ("Komedie",
    "Comedy") or a TMDB genre ("Sci-Fi & Fantasy"); case does not matter.
    Names none of these: [] (the filter then matches nothing).
    """
    from app import discover

    known = {}
    for lang in ("da", "en"):
        with translation.override(lang):
            for key, (label, _names, _m, _t) in discover.GENRES.items():
                known.setdefault(str(label).lower(), [key])
    keys = []
    for name in names:
        low = name.strip().lower()
        if low in discover.GENRES:
            keys.append(low)
        elif low in known:
            keys += known[low]
        else:
            for tmdb_name, found in discover.GENRE_KEYS_OF_NAME.items():
                if tmdb_name.lower() == low:
                    keys += found
    return list(dict.fromkeys(keys))


# Reading the query ----------------------------------------------------------------------


def _list(query, name):
    found = []
    for value in (
        query.getlist(name) if hasattr(query, "getlist") else [query.get(name)]
    ):
        found += [v.strip() for v in str(value or "").split(",") if v.strip()]
    return found


def _int(query, name):
    value = (query.get(name) or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError as error:
        raise BadQuery("bad_filter") from error


def _bool(query, name):
    value = (query.get(name) or "").strip().lower()
    if value in ("", "any"):
        return None
    if value in ("1", "true", "yes"):
        return True
    if value in ("0", "false", "no"):
        return False
    raise BadQuery("bad_filter")


def read_query(query):
    """(sort, offset, limit, filters) from a request's query; raises BadQuery."""
    sort = (query.get("sort") or "recommended").strip().lower()
    if sort not in SORTS:
        raise BadQuery("bad_sort")
    cursor = (query.get("cursor") or "").strip()
    if cursor and (not cursor.isdigit() or int(cursor) > 1_000_000):
        raise BadQuery("bad_cursor")
    offset = int(cursor or 0)
    limit = _int(query, "limit")
    limit = DEFAULT_LIMIT if limit is None else max(1, min(MOST, limit))
    watched = (query.get("watched") or "any").strip().lower()
    if watched not in WATCHED:
        raise BadQuery("bad_filter")
    min_rating = (query.get("minRating") or "").strip()
    try:
        min_rating = float(min_rating) if min_rating else None
    except ValueError as error:
        raise BadQuery("bad_filter") from error
    max_age = (query.get("maxAgeRating") or "").strip().upper()
    if max_age:
        max_age = 0 if max_age in ("A", "ALLE") else max_age
        if not str(max_age).isdigit():
            raise BadQuery("bad_filter")
        max_age = int(max_age)
    filters = {
        "genres": _list(query, "genres"),
        "year_from": _int(query, "yearFrom"),
        "year_to": _int(query, "yearTo"),
        "runtime_min": _int(query, "runtimeMin"),
        "runtime_max": _int(query, "runtimeMax"),
        "languages": [v.lower() for v in _list(query, "languages")],
        "countries": [v.upper() for v in _list(query, "countries")],
        "max_age": None if max_age == "" else max_age,
        "min_rating": min_rating,
        "watched": watched,
        "on_my_list": _bool(query, "onMyList"),
        "friends_seen": _bool(query, "friendsSeen"),
    }
    return sort, offset, limit, filters


def _started(user):
    """The "movie:1"-style keys of the titles the user has begun and not finished."""
    from app.models import TV, Movie, Status

    begun = (Status.IN_PROGRESS.value, Status.PAUSED.value)
    keys = []
    for model, media_type in ((Movie, "movie"), (TV, "tv")):
        keys += [
            f"{media_type}:{media_id}"
            for media_id in model.objects.filter(
                user=user, item__source="tmdb", status__in=begun
            ).values_list("item__media_id", flat=True)
        ]
    return keys


def _list_order(user):
    """The "movie:1"-style keys on the user's list (planned), newest added first."""
    from app.models import TV, Movie, Status

    dated = []
    for model, media_type in ((Movie, "movie"), (TV, "tv")):
        dated += [
            (created, f"{media_type}:{media_id}")
            for media_id, created in model.objects.filter(
                user=user, item__source="tmdb", status=Status.PLANNING.value
            ).values_list("item__media_id", "created_at")
        ]
    dated.sort(key=lambda pair: pair[0], reverse=True)
    return [key for _created, key in dated]


def where_of(user, filters):
    """(SQL on t and s, params) for the filters."""
    from app import discover

    parts, params = [], {}
    if filters["genres"]:
        params["genre_keys"] = genre_keys(filters["genres"])
        parts.append(
            "t.idx IN (SELECT idx FROM c.title_genres WHERE key IN (SELECT unnest(strs($genre_keys))))"
        )
    if filters["year_from"] is not None:
        parts.append("t.year >= $year_from")
        params["year_from"] = filters["year_from"]
    if filters["year_to"] is not None:
        parts.append("t.year <= $year_to")
        params["year_to"] = filters["year_to"]
    if filters["runtime_min"] is not None:
        parts.append(f"{RUNTIME_SQL} >= $runtime_min")
        params["runtime_min"] = filters["runtime_min"]
    if filters["runtime_max"] is not None:
        parts.append(f"{RUNTIME_SQL} <= $runtime_max")
        params["runtime_max"] = filters["runtime_max"]
    if filters["languages"]:
        languages = []
        for code in filters["languages"]:
            languages += list(discover.NORDIC) if code == "nordic" else [code]
        parts.append("t.language IN (SELECT unnest(strs($languages)))")
        params["languages"] = languages
    if filters["countries"]:
        parts.append("list_has_any(t.countries, strs($countries))")
        params["countries"] = filters["countries"]
    if filters["max_age"] is not None:
        parts.append(f"({AGE_SQL}) <= $max_age")
        params["max_age"] = filters["max_age"]
    if filters["min_rating"] is not None:
        parts.append("coalesce(t.rating, 0) >= $min_rating")
        params["min_rating"] = filters["min_rating"]
    if filters["watched"] != "any":
        params["started"] = _started(user)
        begun = "t.mkey IN (SELECT unnest(strs($started)))"
        parts.append(
            {
                "unwatched": f"NOT s.seen AND NOT {begun}",
                "watched": f"s.seen AND NOT {begun}",
                "started": begun,
            }[filters["watched"]]
        )
    if filters["on_my_list"] is not None:
        parts.append("s.planned" if filters["on_my_list"] else "NOT s.planned")
    if filters["friends_seen"] is not None:
        parts.append(
            "s.friends_avg IS NOT NULL"
            if filters["friends_seen"]
            else "s.friends_avg IS NULL"
        )
    return " AND ".join(parts) or "true", params


# The catalog ------------------------------------------------------------------------------


def _danish():
    return (translation.get_language() or "da").startswith("da")


def _stamp(user):
    return cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0


def _hidden(user, ctx):
    from app import discover

    return discover._hidden_params(user, ctx)


def catalog(user, media_type, query, *, with_facets=True):
    """One page of the user's whole catalog of a type as a JSON-ready dict; raises BadQuery."""
    from app import discover
    from integrations import app_api

    sort, offset, limit, filters = read_query(query)
    empty = {
        "type": media_type,
        "sort": sort,
        "total": 0,
        "items": [],
        "cursor": None,
        "facets": empty_facets() if with_facets else None,
    }
    if not silo_catalog.has_index(user):
        return empty
    ctx = discover.context(user)
    store, table = discover.scores(ctx)
    if store is None:
        return empty
    where, params = where_of(user, filters)
    params |= _hidden(user, ctx) | {"type": media_type}
    ordered = dict(params)
    if sort == "list_added":
        ordered["list_order"] = _list_order(user)
    if sort == "title":
        ordered["danish"] = _danish()
    order = ORDERS[sort]
    if sort in SORT_COLUMNS and not _has_column(store, SORT_COLUMNS[sort]):
        order = ORDERS["rating"]
    picked = (
        f"SELECT t.idx, s.match, count(*) OVER () AS total, "
        f"row_number() OVER (ORDER BY {order}, t.content_id) AS rn "
        f"FROM c.titles t JOIN {table} s USING (idx) "
        f"WHERE {silo_catalog.VISIBLE_SQL} AND {discover.HIDDEN_SQL} AND t.media_type = $type "
        f"AND ({where}) ORDER BY {order}, t.content_id "
        f"LIMIT {int(limit)} OFFSET {int(offset)}"
    )
    sql = (
        f"SELECT {catalog_store.TITLE_COLUMNS}, p.match, p.total FROM ({picked}) p "
        "JOIN c.titles t USING (idx) ORDER BY p.rn"
    )
    rows = store.rows(sql, ordered)
    titles = [catalog_store._as_title(row[:-2]) for row in rows]
    if rows:
        total = rows[0][-1]
    else:
        # Past the end (or nothing matches): the count alone
        total = store.rows(
            f"SELECT count(*) FROM c.titles t JOIN {table} s USING (idx) "
            f"WHERE {silo_catalog.VISIBLE_SQL} AND {discover.HIDDEN_SQL} "
            f"AND t.media_type = $type AND ({where})",
            params,
        )[0][0]
    known = {t.content_id: row[-2] for t, row in zip(titles, rows, strict=True)}
    cards = discover.cards(titles, ctx, known=known) if titles else []
    following = offset + len(titles)
    return {
        "type": media_type,
        "sort": sort,
        "total": total,
        "items": [app_api.card_json(c.title, c, ctx) for c in cards],
        "cursor": str(following) if following < total else None,
        "facets": facets(user, media_type, ctx) if with_facets else None,
    }


def _has_column(store, column):
    try:
        return store.has_column("titles", column)
    except Exception:  # noqa: BLE001
        return False


def empty_facets():
    return {
        "genres": {},
        "decades": {},
        "languages": {},
        "countries": {},
        "ageRatings": {},
    }


FACETS_SQL = """
WITH base AS (
    SELECT t.idx, t.year, t.language, t.countries, t.content_rating FROM c.titles t
    WHERE {visible} AND {hidden} AND t.media_type = $type
)
SELECT 'all', '', count(*) FROM base
UNION ALL SELECT 'g', g.key, count(*) FROM base JOIN c.title_genres g USING (idx) GROUP BY g.key
UNION ALL SELECT 'd', ((year // 10) * 10)::VARCHAR, count(*) FROM base WHERE year IS NOT NULL GROUP BY 2
UNION ALL SELECT 'l', language, count(*) FROM base WHERE coalesce(language, '') <> '' GROUP BY 2
UNION ALL SELECT 'c', c, count(*) FROM (SELECT DISTINCT idx, unnest(countries) AS c FROM base) GROUP BY 2
UNION ALL SELECT 'a', age, count(*) FROM (SELECT {age} AS age FROM base t) WHERE age IS NOT NULL GROUP BY 2
"""


def _facet_counts(user, media_type, ctx):
    """{"all": n, "g": {key: n}, "d": ..., "l": ..., "c": ..., "a": ...}, kept FACETS_SECONDS."""
    store = catalog_store.get(user)
    if store is None:
        return None
    key = FACETS_KEY.format(
        user_id=user.id,
        type=media_type,
        lang="-",
        store=store.name,
        stamp=_stamp(user),
    )
    found = cache.get(key)
    if found is None:
        from app import discover

        sql = FACETS_SQL.format(
            visible=silo_catalog.VISIBLE_SQL,
            hidden=discover.HIDDEN_SQL,
            age=AGE_BUCKET_SQL,
        )
        found = {"all": 0, "g": {}, "d": {}, "l": {}, "c": {}, "a": {}}
        for part, value, count in store.rows(
            sql, {**_hidden(user, ctx), "type": media_type}
        ):
            if part == "all":
                found["all"] = count
            else:
                found[part][value] = count
        cache.set(key, found, FACETS_SECONDS)
    return found


def _by_count(counts):
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def facets(user, media_type, ctx):
    """The filter sheet's counts over the user's whole catalog of the type."""
    found = _facet_counts(user, media_type, ctx)
    if found is None:
        return empty_facets()
    genres = {}
    for key, count in found["g"].items():
        genres[genre_label(key)] = genres.get(genre_label(key), 0) + count
    return {
        "genres": _by_count(genres),
        "decades": dict(sorted(found["d"].items(), key=lambda kv: -int(kv[0]))),
        "languages": _by_count(found["l"]),
        "countries": _by_count(found["c"]),
        "ageRatings": {
            age: found["a"][age] for age in ("A", "7", "11", "15") if age in found["a"]
        },
    }


def total(user, media_type, ctx=None):
    """How many titles of the type the user can see (less those marked not for me)."""
    from app import discover

    if not silo_catalog.has_index(user):
        return 0
    found = _facet_counts(user, media_type, ctx or discover.context(user))
    return found["all"] if found else 0


GENRES_SQL = """
SELECT g.key, count(*) AS n,
       arg_max(t.backdrop, CASE WHEN coalesce(t.backdrop, '') <> '' THEN coalesce(t.popularity, 0) END, {most})
FROM c.titles t JOIN c.title_genres g USING (idx)
WHERE {visible} AND {hidden} AND t.media_type = $type
GROUP BY g.key ORDER BY n DESC, g.key
"""


def genres(user, media_type, ctx=None):
    """[{"key", "name", "count", "backdrop", "color"}] of the type's genres, most titles first.

    A genre's backdrop is that of its most popular title with one, unless a
    genre above already took it (then the next): tiles side by side differ.
    """
    from app import discover

    if not silo_catalog.has_index(user):
        return []
    store = catalog_store.get(user)
    if store is None:
        return []
    ctx = ctx or discover.context(user)
    key = GENRES_KEY.format(
        user_id=user.id,
        type=media_type,
        lang="-",
        store=store.name,
        stamp=_stamp(user),
    )
    rows = cache.get(key)
    if rows is None:
        sql = GENRES_SQL.format(
            visible=silo_catalog.VISIBLE_SQL,
            hidden=discover.HIDDEN_SQL,
            most=TILE_BACKDROPS,
        )
        rows = [
            (g, n, list(found or ()))
            for g, n, found in store.rows(
                sql, {**_hidden(user, ctx), "type": media_type}
            )
        ]
        cache.set(key, rows, FACETS_SECONDS)
    used = set()
    result = []
    for genre, count, backdrops in rows:
        backdrops = [b for b in backdrops if b]
        backdrop = next((b for b in backdrops if b not in used), None) or (
            backdrops[0] if backdrops else None
        )
        used.add(backdrop)
        result.append(
            {
                "key": genre,
                "name": genre_label(genre),
                "count": count,
                "backdrop": backdrop,
                "color": COLORS.get(genre),
            }
        )
    return result


def genre_card(genre, media_type):
    """A genre as a card of the Film / Serier pages' genre row (lantern-tv-api maps it)."""
    return {
        "id": f"genre:{genre['name']}",
        "media_type": "genre",
        "title": genre["name"],
        "backdrop": genre["backdrop"],
        "genre": genre["name"],
        "type": media_type,
        "count": genre["count"],
        "color": genre["color"],
    }


def genres_row(user, media_type, ctx=None):
    """The genre row of a library page, or None without genres."""
    found = genres(user, media_type, ctx)
    if not found:
        return None
    return {
        "id": "genres",
        "kind": "genres",
        "title": _("Genrer"),
        "style": "mood",
        "items": [genre_card(g, media_type) for g in found],
        "lifetime_seconds": FACETS_SECONDS,
    }


# People ----------------------------------------------------------------------------------

ACTED = "actor"
DIRECTED = "director"
WROTE = "writer"
WRITING_JOBS = {"Screenplay", "Writer", "Novel"}


def known_for(department):
    """TMDB's department as the apps show it."""
    return {
        "Acting": _("Skuespiller"),
        "Directing": _("Instruktør"),
        "Writing": _("Manuskriptforfatter"),
        "Production": _("Producer"),
        "Creator": _("Skaber"),
    }.get(department, department) or None


def person(user, person_id, limit=PERSON_ITEMS, include_awards=True):
    """A person's page as a JSON-ready dict, or None when TMDB does not know them.

    Rows of the titles the user can see in Silo, newest first (TMDB's credits,
    app.people, matched against the catalog file), up to limit cards each with
    the row's "total".
    """
    from app import discover, people
    from app.models import FollowedPerson
    from integrations import app_api

    found = people.person(person_id)
    if not found:
        return None
    ctx = discover.context(user)
    by_role = {
        ACTED: list(found.get("acted") or ()),
        # Directed or created (and any other directing job); writing has a row of its own
        DIRECTED: [
            c for c in found.get("made") or () if c.get("role") not in WRITING_JOBS
        ],
        WROTE: [c for c in found.get("made") or () if c.get("role") in WRITING_JOBS],
    }
    # Newest first (app.people sorts them so; kept so whatever gave them)
    by_role = {
        role: sorted(every, key=lambda c: c.get("year") or 0, reverse=True)
        for role, every in by_role.items()
    }
    keys = [
        (c["media_type"], str(c["tmdb_id"]))
        for every in by_role.values()
        for c in every
    ]
    visible = silo_catalog.find_many(user, keys) if silo_catalog.has_index(user) else {}
    titles = {
        role: [
            visible[key]
            for key in dict.fromkeys(
                (c["media_type"], str(c["tmdb_id"])) for c in every
            )
            if key in visible and key not in ctx.blocked
        ]
        for role, every in by_role.items()
    }
    names = {
        ACTED: _("Som skuespiller"),
        DIRECTED: _("Som instruktør"),
        WROTE: _("Som forfatter"),
    }
    order = [ACTED, DIRECTED, WROTE]
    if found.get("department") in ("Directing", "Writing", "Creator"):
        order = [DIRECTED, WROTE, ACTED]
    # Group titles that belong to a TMDB movie collection/franchise before building cards,
    # so older franchise entries outside the first `limit` titles per role are included too.
    all_titles_seen = {}
    for role in order:
        for t in titles[role]:
            if t.collection_id and t.content_id not in all_titles_seen:
                all_titles_seen[t.content_id] = t
    by_collection = {}
    for t in all_titles_seen.values():
        col_id = str(t.collection_id)
        if col_id not in by_collection:
            by_collection[col_id] = {
                "id": col_id,
                "name": t.collection_name or "",
                "titles": [],
            }
        by_collection[col_id]["titles"].append(t)
    chosen_collections = sorted(
        (c for c in by_collection.values() if len(c["titles"]) >= 2),
        key=lambda c: (-len(c["titles"]), c["name"]),
    )[:12]
    card_targets = {}
    for role in order:
        for t in titles[role][:limit]:
            card_targets.setdefault(t.content_id, t)
    for col in chosen_collections:
        for t in col["titles"]:
            card_targets.setdefault(t.content_id, t)
    made = {
        c.title.content_id: c for c in discover.cards(list(card_targets.values()), ctx)
    }
    rows = []
    for role in order:
        if not titles[role]:
            continue
        rows.append(
            {
                "id": f"person:{found['id']}:{role}",
                "kind": "person",
                "title": names[role],
                "total": len(titles[role]),
                "items": [
                    app_api.card_json(made[t.content_id].title, made[t.content_id], ctx)
                    for t in titles[role][:limit]
                    if t.content_id in made
                ],
            }
        )
    collections = []
    for col in chosen_collections:
        ordered_titles = sorted(col["titles"], key=lambda t: t.year or 9999)
        items = [
            app_api.card_json(made[t.content_id].title, made[t.content_id], ctx)
            for t in ordered_titles
            if t.content_id in made
        ]
        if not items:
            continue
        backdrop = next(
            (
                getattr(t, "backdrop", None)
                for t in ordered_titles
                if getattr(t, "backdrop", None)
            ),
            None,
        ) or (items[0].get("backdrop") if items else None)
        poster = next(
            (
                getattr(t, "image", None) or getattr(t, "poster", None)
                for t in ordered_titles
                if getattr(t, "image", None) or getattr(t, "poster", None)
            ),
            None,
        ) or (items[0].get("poster") if items else None)
        seen_in_col = sum(1 for it in items if it.get("seen"))
        collections.append(
            {
                "id": col["id"],
                "name": col["name"],
                "total": len(ordered_titles),
                "seen": seen_in_col,
                "poster": poster or None,
                "backdrop": backdrop or None,
                "items": items,
            }
        )
    person_awards = []
    if include_awards:
        from integrations import app_awards

        raw_awards = app_awards.awards(
            found["id"], lang=translation.get_language() or "da", blocking=False
        )
        # Copy dicts before attaching per-user content_id so shared cache entries never leak across users.
        person_awards = [dict(a) for a in raw_awards] if raw_awards else []
        if person_awards:
            title_map = {}
            for role in order:
                for t in titles[role]:
                    for cand in (t.title, getattr(t, "original_title", "")):
                        key = (cand or "").strip().lower()
                        if key and key not in title_map:
                            title_map[key] = (t.content_id, t.media_type)
            for item in person_awards:
                work_key = (item.get("work") or "").strip().lower()
                if work_key and work_key in title_map:
                    cid, mtype = title_map[work_key]
                    item["content_id"] = cid
                    item["media_type"] = mtype
        major_awards_count = sum(
            1
            for item in person_awards
            if app_awards._priority(item.get("award") or "")
            < len(app_awards._MAJOR_AWARDS)
        )
    else:
        major_awards_count = 0
    birthday = found.get("birthday") or ""
    deathday = found.get("deathday") or ""
    all_unique = {}
    for role in order:
        for t in titles[role]:
            all_unique.setdefault(t.content_id, t)
    seen_count = sum(
        1 for t in all_unique.values() if (t.media_type, str(t.tmdb_id)) in ctx.seen
    )

    # Frequent collaborators ("Often works with") and requestable credits, cached 15 min per user/person/lang.
    lang_key = translation.get_language() or "da"
    extras_cache_key = f"person-extras:v1:{user.id}:{found['id']}:{lang_key}"
    cached_extras = cache.get(extras_cache_key)
    if cached_extras is not None:
        collaborators, requestable = cached_extras
    else:
        self_id = str(found["id"])
        collab_counts = {}
        collab_info = {}
        for t in all_unique.values():
            seen_on_title = set()
            for p in (
                *(getattr(t, "directors", None) or ()),
                *(getattr(t, "cast", None) or ())[:8],
            ):
                if not isinstance(p, dict | list | tuple):
                    continue
                if isinstance(p, dict):
                    pid, pname, pphoto = (
                        str(p.get("id") or ""),
                        p.get("name") or "",
                        p.get("image") or p.get("photo"),
                    )
                elif len(p) >= 2:
                    pid, pname = str(p[0] or ""), str(p[1] or "")
                    pphoto = p[2] if len(p) > 2 else None
                else:
                    continue
                if not pid or pid == self_id or not pname or pid in seen_on_title:
                    continue
                seen_on_title.add(pid)
                collab_counts[pid] = collab_counts.get(pid, 0) + 1
                if pid not in collab_info or (pphoto and not collab_info[pid][1]):
                    collab_info[pid] = (pname, pphoto or None)
        collaborators = [
            {
                "id": pid,
                "name": collab_info[pid][0],
                "photo": collab_info[pid][1],
                "character": _("%(n)d sammen") % {"n": cnt},
            }
            for pid, cnt in sorted(
                collab_counts.items(), key=lambda kv: (-kv[1], collab_info[kv[0]][0])
            )
            if cnt >= 2
        ][:10]

        have_tmdb = {(t.media_type, str(t.tmdb_id)) for t in all_unique.values()}
        requestable = []
        seen_req = set()
        all_credits = list(found.get("made") or ()) + list(found.get("acted") or ())
        all_credits.sort(
            key=lambda c: (-(c.get("year") or 0), -(c.get("popularity") or 0))
        )
        for c in all_credits:
            mtype = c.get("media_type")
            tid = str(c.get("tmdb_id") or "")
            if (
                mtype not in ("movie", "tv")
                or not tid
                or (mtype, tid) in have_tmdb
                or (mtype, tid) in seen_req
            ):
                continue
            seen_req.add((mtype, tid))
            title_text = c.get("title") or ""
            if not title_text:
                continue
            requestable.append(
                {
                    "id": f"request-{mtype}-{tid}",
                    "media_type": mtype,
                    "tmdb_id": tid,
                    "title": title_text,
                    "year": c.get("year"),
                    "poster": c.get("image") or None,
                    "available": False,
                    "in_silo": False,
                    "action": {"type": "request", "media_type": mtype, "tmdb_id": tid},
                }
            )
            if len(requestable) >= 12:
                break
        cache.set(extras_cache_key, (collaborators, requestable), 15 * 60)

    return {
        "id": str(found["id"]),
        "name": found.get("name") or "",
        "photo": found.get("image") or None,
        "biography": found.get("biography") or None,
        "known_for": known_for(found.get("department") or ""),
        "birth_year": int(birthday[:4]) if birthday[:4].isdigit() else None,
        "death_year": int(deathday[:4]) if deathday[:4].isdigit() else None,
        "place_of_birth": found.get("place_of_birth") or None,
        "seen_count": seen_count,
        "total_in_silo": len(all_unique),
        "following": FollowedPerson.objects.filter(
            user=user, person_id=str(found["id"])
        ).exists(),
        "awards": person_awards,
        "awards_count": len(person_awards),
        "major_awards_count": major_awards_count,
        "collections": collections,
        "collaborators": collaborators,
        "requestable": requestable,
        "rows": rows,
    }
