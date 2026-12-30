"""The apps' "Nyt og kommende" page (page=new), from the website's own pieces.

Rows, each left out when it has nothing:

- new_episodes: series the user watches with an unwatched next episode in
  Silo (integrations.silo_home.new_episodes), with the episode's numbers.
- upcoming ("Kommer snart"): one card per title, by date: new seasons and
  premieres of series the user follows or watches, films the user follows
  (both from the calendar's events, the next 90 days), then a few coming
  films and series that fit the user's taste (TMDB, their liked genres).
  Titles not in Silo are request cards. Week-to-week episodes are left to
  the calendar (calendar?days_back=), and a series in "Nye afsnit" is
  not repeated here.
- new_seasons: finished series with a new season in Silo
  (integrations.silo_seasons.alerts), dated when it was found.
- people_new: titles by people the user follows that came to Silo
  (PersonTitleAlert, not closed), dated.
- new_for_you / released: the start screen's "Nyt på Silo til dig" and
  "Senest udgivet" rows (app_api.build_row of "new" and "released").
- requests: the user's Silo requests and how far they are
  (integrations.silo_title.my_requests), dated.

Cards are app_api.card_json's plus "date" (ISO 8601) and, for episodes,
"season", "episode" and "episode_title"; request cards carry
"request_state" and "request_state_label" and, for a title Silo does not
have yet, are made from the request alone (id "request-<type>-<tmdb id>").
"""

import logging

from django.utils.translation import gettext as _

from integrations import silo_catalog

logger = logging.getLogger(__name__)

ROWS = (
    "new_episodes",
    "upcoming",
    "new_seasons",
    "people_new",
    "new_for_you",
    "released",
    "trailers",
    "requests",
)
STYLES = {
    "new_episodes": "landscape",
    "upcoming": "coming",
    "new_seasons": "landscape",
    "people_new": "poster",
    "new_for_you": "landscape",
    "released": "landscape",
    "trailers": "trailers",
    "requests": "poster",
}
LIFETIMES = {  # hours
    "new_episodes": 6,
    "upcoming": 6,
    "new_seasons": 12,
    "people_new": 12,
    "new_for_you": 24,
    "released": 24,
    "trailers": 12,
    "requests": 1,
}
MOST = 30
PEOPLE_DAYS = 60


def _iso(when):
    if when is None:
        return None
    return when.isoformat() if hasattr(when, "isoformat") else str(when)


def _cards(ctx, titles, extras):
    """card_json of the titles, in order, each with extras[i] laid over."""
    from app import discover
    from integrations import app_api

    made = discover.cards(titles, ctx) if titles else []
    return [
        {**app_api.card_json(c.title, c, ctx), **extra}
        for c, extra in zip(made, extras, strict=True)
    ]


def _by_tmdb(user, wanted):
    """[(Title, extra)] for [(media_type, tmdb id, extra)] the user can see in Silo, once each."""
    found = silo_catalog.find_many(user, [(m, t) for m, t, _e in wanted])
    result, seen = [], set()
    for media_type, tmdb_id, extra in wanted:
        title = found.get((media_type, str(tmdb_id)))
        if title is not None and title.content_id not in seen:
            seen.add(title.content_id)
            result.append((title, extra))
    return result


def _row(ctx, kind, title, pairs):
    pairs = pairs[:MOST]
    if not pairs:
        return None
    blocked = ctx.blocked
    pairs = [(t, e) for t, e in pairs if (t.media_type, t.tmdb_id) not in blocked]
    items = _cards(ctx, [t for t, _e in pairs], [e for _t, e in pairs])
    return _finish(kind, title, items)


def _finish(kind, title, items):
    if not items:
        return None
    return {
        "id": kind,
        "kind": kind,
        "title": str(title),
        "style": STYLES[kind],
        "items": items,
        "lifetime_seconds": LIFETIMES[kind] * 3600,
    }


def new_episodes(user, ctx):
    from integrations import silo_home

    found = silo_home.new_episodes(user)
    wanted = [c for c in found if c.get("content_id") or c.get("tmdb_id")]
    by_id = silo_catalog.get_many(
        [c["content_id"] for c in wanted if c.get("content_id")]
    )
    by_tmdb = _by_tmdb(
        user,
        [("tv", c["tmdb_id"], None) for c in wanted if c.get("tmdb_id")],
    )
    tmdb_titles = {t.tmdb_id: t for t, _e in by_tmdb}
    pairs = []
    for card in wanted:
        title = by_id.get(card.get("content_id")) or tmdb_titles.get(
            str(card.get("tmdb_id"))
        )
        if title is None:
            continue
        pairs.append(
            (
                title,
                {
                    "season": card.get("season"),
                    "episode": card.get("episode"),
                    "episode_title": card.get("episode_title") or None,
                    "unplayed": card.get("unplayed"),
                    "date": None,
                },
            )
        )
    return _row(ctx, "new_episodes", _("Nye afsnit"), pairs)


UPCOMING_DAYS = 90
TASTE_DAYS = 60
TASTE_MOST = 8
TASTE_GENRES = 2
TASTE_CACHE_SECONDS = 12 * 60 * 60
TMDB_POSTER = "https://image.tmdb.org/t/p/w500"
TMDB_BACKDROP = "https://image.tmdb.org/t/p/w780"


def _followed_upcoming(user, taken):
    """[(media_type, tmdb id, extra, name, poster)] of new seasons and films the user follows."""
    from datetime import timedelta

    from django.utils import timezone

    from events.models import Event

    today = timezone.localdate()
    since = timezone.now() - timedelta(hours=12)
    events = Event.objects.get_user_events(
        user, today, today + timedelta(days=UPCOMING_DAYS)
    )
    found = []
    for event in events:
        item = event.item
        if not event.datetime or item.source != "tmdb" or event.is_max_datetime:
            continue
        if event.datetime < since:
            continue
        if item.media_type == "season":
            # Only what starts: a season's first episode, not every week's
            if event.content_number != 1:
                continue
            kind = "tv"
            extra = {
                "season": item.season_number,
                "because": _("Ny serie")
                if item.season_number == 1
                else _("Sæson %(number)s") % {"number": item.season_number},
            }
        elif item.media_type == "movie":
            kind = "movie"
            extra = {"because": _("Du følger den")}
        else:
            continue
        key = (kind, str(item.media_id))
        if key in taken:
            continue
        taken.add(key)
        extra["date"] = _iso(event.datetime)
        found.append((kind, str(item.media_id), extra, item.title, item.image))
    return found


def _liked_genres(ctx):
    from app import discover

    liked = sorted(
        (k for k, v in (ctx.genres or {}).items() if v > 0.2 and k in discover.GENRES),
        key=lambda k: -ctx.genres[k],
    )
    return liked[:TASTE_GENRES]


def _tmdb_coming(kind, genre_ids):
    """TMDB's most popular titles of the genres coming in the next TASTE_DAYS (cached)."""
    from datetime import timedelta

    from django.core.cache import cache
    from django.utils import timezone

    from app.providers import services, tmdb

    field = "primary_release_date" if kind == "movie" else "first_air_date"
    today = timezone.localdate()
    params = {
        f"{field}.gte": (today + timedelta(days=1)).isoformat(),
        f"{field}.lte": (today + timedelta(days=TASTE_DAYS)).isoformat(),
        "with_genres": "|".join(genre_ids),
        "sort_by": "popularity.desc",
        "page": 1,
    }
    import hashlib

    raw_params = str(sorted(params.items())).encode("utf-8")
    p_hash = hashlib.sha1(raw_params, usedforsecurity=False).hexdigest()[:20]
    key = f"app-upcoming-taste-{kind}-{p_hash}"
    answer = cache.get(key)
    if answer is None:
        ttl = TASTE_CACHE_SECONDS
        try:
            answer = services.api_request(
                "tmdb",
                "GET",
                f"{tmdb.base_url}/discover/{kind}",
                params={**tmdb.base_params, **params},
            )
        except Exception as error:  # noqa: BLE001
            logger.info("TMDB coming %s: %s", kind, error)
            answer = {}
            ttl = 300
        cache.set(key, answer, ttl)
    return [(field, entry) for entry in answer.get("results") or []]


def _taste_upcoming(ctx, taken):
    """[(media_type, tmdb id, extra, name, poster)] of coming titles that fit the user's taste."""
    from app import discover

    liked = _liked_genres(ctx)
    found = []
    for kind, slot in (("movie", 2), ("tv", 3)):
        genre_ids = (
            [str(discover.GENRES[k][slot]) for k in liked if discover.GENRES[k][slot]]
            if liked
            else []
        )
        for field, entry in _tmdb_coming(kind, genre_ids):
            tmdb_id = str(entry.get("id") or "")
            key = (kind, tmdb_id)
            if not tmdb_id or key in taken or key in ctx.seen or key in ctx.blocked:
                continue
            if not entry.get(field) or not entry.get("poster_path"):
                continue
            taken.add(key)
            extra = {
                "date": entry[field],
                "because": _("Passer til din smag"),
                "backdrop": f"{TMDB_BACKDROP}{entry['backdrop_path']}"
                if entry.get("backdrop_path")
                else None,
            }
            name = entry.get("title") or entry.get("name") or ""
            found.append(
                (kind, tmdb_id, extra, name, f"{TMDB_POSTER}{entry['poster_path']}")
            )
            if sum(1 for f in found if f[0] == kind) >= TASTE_MOST // 2:
                break
    return found


def _request_card(media_type, tmdb_id, name, poster, extra):
    """A title not in Silo, which the apps open as a request."""
    from integrations import app_more

    card = app_more.request_card({"tmdb_id": tmdb_id, "title": name, "image": poster})
    return {
        **card,
        **{k: v for k, v in extra.items() if v is not None},
        "id": f"request-{media_type}-{tmdb_id}",
        "media_type": media_type,
    }


def upcoming(user, ctx):
    """ "Kommer snart": one card per coming title, by date (see the module's doc)."""
    taken = set(ctx.blocked)
    wanted = _followed_upcoming(user, taken)
    try:
        wanted += _taste_upcoming(ctx, taken)
    except Exception:
        logger.warning("Taste of coming titles for %s", user.id, exc_info=True)
    if not wanted:
        return None
    wanted.sort(key=lambda row: str((row[2] or {}).get("date") or "9999-99-99"))
    wanted = wanted[:MOST]
    found = silo_catalog.find_many(user, [(m, t) for m, t, _e, _n, _p in wanted])
    titles, extras, keys = [], [], []
    others = {}
    for media_type, tmdb_id, extra, name, poster in wanted:
        title = found.get((media_type, tmdb_id))
        if title is not None:
            # Silo's own art is better than TMDB's backdrop
            titles.append(title)
            extras.append({k: v for k, v in extra.items() if k != "backdrop"})
            keys.append(title.content_id)
        else:
            card = _request_card(media_type, tmdb_id, name, poster, extra)
            others[card["id"]] = card
            keys.append(card["id"])
    made = {c["id"]: c for c in _cards(ctx, titles, extras)}
    items = [made.get(k) or others.get(k) for k in keys]
    items = [c for c in items if c is not None]
    items.sort(key=lambda c: str(c.get("date") or ""))
    return _finish("upcoming", _("Kommer snart"), items)


def new_seasons(user, ctx):
    from integrations import silo_seasons

    wanted = [
        (
            "tv",
            str(found["row"].item.media_id),
            {"season": found["row"].season, "date": _iso(found["row"].alerted_at)},
        )
        for found in silo_seasons.alerts(user)
        if found["row"].item.source == "tmdb"
    ]
    return _row(ctx, "new_seasons", _("Nye sæsoner"), _by_tmdb(user, wanted))


def people_new(user, ctx):
    from datetime import timedelta

    from django.utils import timezone

    from app.models import PersonTitleAlert

    alerts = list(
        PersonTitleAlert.objects.filter(
            user=user,
            dismissed=False,
            created_at__gte=timezone.now() - timedelta(days=PEOPLE_DAYS),
        ).order_by("-created_at")[:MOST]
    )
    titles = silo_catalog.get_many([a.content_id for a in alerts])
    visible = silo_catalog.visible_among(user, list(titles))
    pairs = [
        (
            titles[a.content_id],
            {
                "date": _iso(a.created_at),
                "person": {"tmdb_id": a.person_id, "name": a.person_name},
                "because": _("Med %(name)s") % {"name": a.person_name},
            },
        )
        for a in alerts
        if a.content_id in titles and a.content_id in visible
    ]
    return _row(ctx, "people_new", _("Nyt med folk, du følger"), pairs)


def from_home(user, ctx, kind, row):
    """The start screen's row as one of this page's (new_for_you from "new")."""
    from integrations import app_api

    found = app_api.build_row(user, row, {}, ctx, home=False, size=MOST)
    if found is None:
        return None
    items = [{**c, "date": c.get("added_at")} for c in found["items"]]
    return {
        **{k: v for k, v in found.items() if not k.startswith("_")},
        "id": kind,
        "kind": kind,
        "style": STYLES[kind],
        "items": items,
        "lifetime_seconds": LIFETIMES[kind] * 3600,
    }


def _poster(path):
    return path.replace("/w185/", "/w500/") if path else None


def requests(user, ctx):
    from integrations import silo_title

    found = silo_title.my_requests(user) or []
    wanted = []
    for entry in found:
        tmdb_id = str(entry.get("tmdb_id") or "")
        if not tmdb_id.isdigit():
            continue
        media_type = "movie" if entry.get("media_type") == "movie" else "tv"
        wanted.append((media_type, tmdb_id, entry))
    known = silo_catalog.find_many(user, [(m, t) for m, t, _e in wanted])
    titles, extras, items = [], [], []
    for media_type, tmdb_id, entry in wanted[:MOST]:
        extra = {
            "date": entry.get("created_at"),
            "request_state": entry.get("state") or None,
            "request_state_label": str(entry.get("state_label") or "") or None,
        }
        title = known.get((media_type, tmdb_id))
        if title is not None:
            titles.append(title)
            extras.append(extra)
            continue
        items.append(
            {
                "id": f"request-{media_type}-{tmdb_id}",
                "media_type": media_type,
                "tmdb_id": tmdb_id,
                "title": entry.get("title") or "",
                "original_title": entry.get("title") or "",
                "year": entry.get("year"),
                "overview": "",
                "genres": [],
                "runtime": None,
                "rating": None,
                "content_rating": None,
                "poster": _poster(entry.get("poster")),
                "backdrop": None,
                "added_at": None,
                "language": None,
                "countries": [],
                "match": None,
                "seen": False,
                "planned": False,
                "because": None,
                "friends": [],
                **extra,
            }
        )
    made = _cards(ctx, titles, extras)
    # In the order Silo gave them (newest first): the known ones, then the rest
    order = {f"{m}-{t}": n for n, (m, t, _e) in enumerate(wanted)}
    every = made + items
    every.sort(key=lambda c: order.get(f"{c['media_type']}-{c['tmdb_id']}", 0))
    return _finish("requests", _("Dine ønsker"), every)


def build_rows(user, ctx):
    """The page's rows, in ROWS' order, before styles are spread."""
    makers = {
        "new_episodes": lambda: new_episodes(user, ctx),
        "upcoming": lambda: upcoming(user, ctx),
        "new_seasons": lambda: new_seasons(user, ctx),
        "people_new": lambda: people_new(user, ctx),
        "new_for_you": lambda: from_home(user, ctx, "new_for_you", "new"),
        "released": lambda: from_home(user, ctx, "released", "released"),
        "requests": lambda: requests(user, ctx),
        "trailers": lambda: _trailers(user, ctx),
    }
    rows = []
    for kind in ROWS:
        try:
            found = makers[kind]()
        except Exception:
            logger.warning("New page row %s for %s", kind, user.id, exc_info=True)
            continue
        if found is not None:
            rows.append(found)
    return _without_repeats(rows)


def _trailers(user, ctx):
    from integrations import app_api

    return app_api._app_row(user, "trailers", ctx, size=MOST)


def _without_repeats(rows):
    """ "Kommer snart" leaves out the titles "Nye afsnit" already shows."""
    shown = {c["id"] for r in rows if r["id"] == "new_episodes" for c in r["items"]}
    result = []
    for row in rows:
        if row["id"] == "upcoming" and shown:
            items = [c for c in row["items"] if c["id"] not in shown]
            if not items:
                continue
            row = {**row, "items": items}
        result.append(row)
    return result
