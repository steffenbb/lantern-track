"""Silo's ratings of its titles for the apps: IMDb, TMDB, Rotten Tomatoes (critics and audience).

Silo's catalog cards carry ``rating_imdb``, ``rating_tmdb``,
``rating_rt_critic`` and ``rating_rt_audience``; the catalog read
(integrations.silo_catalog) keeps them on SiloTitle, and the catalog file
has the IMDb and Rotten Tomatoes ones for its sorts (app_catalog "rt",
"imdb"). No other service and no key: what Silo knows is what is shown.
Trakt's rating comes along when Lantern Track's own Trakt read has one
(integrations.trakt).

Cards (integrations.app_api.card_json) read the compact numbers from one
map of every rated title, kept in the cache (compact_map()) and dropped
when the catalog read changes titles, so a page of cards costs no query.
A title's page gets them in full (detail()): with Rotten Tomatoes' state
worked out from the score (60 % and up is fresh, else rotten; audience
upright or spilled). Silo does not say whether a title is Certified
Fresh, so neither do we.
"""

import contextlib
import contextvars
import logging
import time

from django.core.cache import cache
from django.db.models import Q

logger = logging.getLogger(__name__)

MAP_KEY = "silo-ratings:map:{version}"
MAP_SECONDS = 6 * 60 * 60
LOCAL_SECONDS = (
    5 * 60
)  # a process keeps its map this long before asking the cache again
FRESH = 60  # Rotten Tomatoes: 60 % and up is fresh (critics) or upright (audience)
TRAKT_MIN_VOTES = 5  # fewer votes on Trakt say nothing (as integrations.trakt)

_local = {"map": None, "at": 0.0, "version": None}
# The map one page build reads all its cards from (one_map), so a page of
# cards does not ask the cache for the catalog's version card by card
_BUILD_MAP = contextvars.ContextVar("silo_ratings_build_map", default=None)


@contextlib.contextmanager
def one_map():
    """Within this block every compact() reads one map, looked up once."""
    if _BUILD_MAP.get() is not None:
        yield
        return
    token = _BUILD_MAP.set(compact_map())
    try:
        yield
    finally:
        _BUILD_MAP.reset(token)


def _trakt_pct(rating, votes):
    if rating and (votes or 0) >= TRAKT_MIN_VOTES:
        return round(float(rating) * 10)
    return None


def _build_map():
    from users.models import SiloTitle

    found = {}
    rows = SiloTitle.objects.filter(
        Q(imdb_rating__isnull=False)
        | Q(tmdb_rating__isnull=False)
        | Q(rt_critics__isnull=False)
        | Q(rt_audience__isnull=False)
        | Q(trakt_rating__isnull=False)
    ).values_list(
        "content_id",
        "imdb_rating",
        "rt_critics",
        "rt_audience",
        "tmdb_rating",
        "trakt_rating",
        "trakt_votes",
    )
    for cid, imdb, critics, audience, tmdb, trakt, votes in rows.iterator(
        chunk_size=5000
    ):
        one = (imdb, critics, audience, tmdb, _trakt_pct(trakt, votes))
        if any(v is not None for v in one):
            found[cid] = one
    return found


def _catalog_version():
    from integrations import silo_catalog

    return silo_catalog._version(silo_catalog.VERSION_KEY)


def compact_map():
    """{content id: (imdb, rt critics, rt audience, tmdb, trakt %)} of every rated title."""
    now = time.monotonic()
    version = _catalog_version()
    if (
        _local["map"] is not None
        and _local["version"] == version
        and now - _local["at"] < LOCAL_SECONDS
    ):
        return _local["map"]
    key = MAP_KEY.format(version=version)
    found = cache.get(key)
    if found is None:
        try:
            found = _build_map()
        except Exception:
            logger.warning("Silo ratings map", exc_info=True)
            return _local["map"] or {}
        cache.set(key, found, MAP_SECONDS)
    _local.update(map=found, at=now, version=version)
    return found


def forget():
    """Drop this process's map (tests; the cache's follows the catalog version)."""
    _local.update(map=None, at=0.0, version=None)


def _compact(one):
    imdb, critics, audience, tmdb, trakt = one
    return {
        "imdb": imdb,
        "rt_critics": critics,
        "rt_audience": audience,
        "tmdb": tmdb,
        "trakt": trakt,
    }


def compact(content_id):
    """A card's {"imdb", "rt_critics", "rt_audience", "tmdb", "trakt"}, or None when none is known."""
    found = _BUILD_MAP.get()
    one = (found if found is not None else compact_map()).get(str(content_id))
    return _compact(one) if one else None


def detail(content_id):
    """A title page's ratings: {source: {"value", "votes", "state"?}} for those known."""
    from users.models import SiloTitle

    row = (
        SiloTitle.objects.filter(content_id=content_id)
        .values_list(
            "imdb_rating",
            "rt_critics",
            "rt_audience",
            "tmdb_rating",
            "trakt_rating",
            "trakt_votes",
        )
        .first()
    )
    if row is None:
        return {}
    imdb, critics, audience, tmdb, trakt, trakt_votes = row
    found = {}
    if critics is not None:
        found["rt_critics"] = {
            "value": critics,
            "votes": None,
            "state": "fresh" if critics >= FRESH else "rotten",
        }
    if audience is not None:
        found["rt_audience"] = {
            "value": audience,
            "votes": None,
            "state": "upright" if audience >= FRESH else "spilled",
        }
    if imdb is not None:
        found["imdb"] = {"value": imdb, "votes": None}
    if tmdb is not None:
        found["tmdb"] = {"value": tmdb, "votes": None}
    pct = _trakt_pct(trakt, trakt_votes)
    if pct is not None:
        found["trakt"] = {"value": pct, "votes": trakt_votes}
    return found
