"""The apps' wave 4 extras on Lantern Track: "Hvor kender jeg hende fra?", the recap
point, the screensaver's picks and the year's / month's recap ("Wrapped").

Routes under /api/app/v1/ (bearer APP_API_SECRET, ``user=`` as in
integrations.app_api), kept apart from the other app modules so they can grow
without touching them (``urlpatterns`` here, added to integrations.urls):

``GET known-from?user=&people=<tmdb id>,<tmdb id>…[&exclude=<content id>]``
    ``{"people": {"<tmdb person id>": [{"content_id", "media_type", "tmdb_id",
    "title", "year"}]}}``: for each person, up to three titles the user has
    seen with them in it (cast within the first 15 billed, or directing),
    newest first; the title being watched (``exclude``) left out. People
    without one are left out of ``people``.
``GET recap-point?user=&content_id=<series>``
    ``{"season", "episode", "at"}``: the newest episode of the series the
    user has watched and when (ISO 8601), or nulls.
``GET screensaver?user=[&family=1][&limit=]``
    ``{"items": [card]}``: titles in the user's Silo they have not seen, best
    match first, each with a backdrop; ``family=1`` keeps titles rated for
    everyone up to 11 years (Danish A/7/11, G/PG, TV-Y/TV-Y7/TV-G/TV-PG).
``GET wrapup?user=&year=[&month=]``
    ``{"year", "month", "slides": [{"kind", "title", "text", "value",
    "cards"}]}``: with ``month`` (1-12) that month on its own ("Din
    november"); without, the year's Wrapped (integrations.app_wave3) with more
    slides: ``weekday``, ``first``, ``last``, ``person`` (the actor seen most),
    ``director``, ``friend`` ("Du og Mette var enige 87 %"), ``milestone``.
"""

import logging
import random
from collections import Counter
from datetime import datetime, timedelta

from django.http import JsonResponse
from django.urls import path
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET

from integrations import app_api, silo_catalog

logger = logging.getLogger(__name__)

KNOWN_PER_PERSON = 3
KNOWN_PEOPLE_MOST = 60
KNOWN_BILLING = 15
SCREENSAVER_MOST = 40
SCREENSAVER_DEFAULT = 24
FAMILY_RATINGS = (
    "A",
    "7",
    "11",
    "G",
    "PG",
    "TV-Y",
    "TV-Y7",
    "TV-G",
    "TV-PG",
    "U",
    "0",
    "6",
)
MILESTONES = (10, 25, 50, 100, 250, 500, 1000)
FRIEND_COMMON_LEAST = 5


# "Hvor kender jeg hende fra?" ---------------------------------------------------

KNOWN_SQL = """
SELECT p.person, t.content_id, t.media_type, t.tmdb_id, t.year
FROM c.title_people p JOIN c.titles t ON t.idx = p.idx
WHERE p.person IN (SELECT unnest(strs($people)))
  AND t.mkey IN (SELECT unnest(strs($seen)))
  AND (p.role = 'd' OR p.pos <= $billing)
"""


def _known_rows(user, people, seen):
    """[(person, content id, media type, tmdb id, year)] from the catalog file."""
    from integrations import catalog_store

    store = catalog_store.get(user)
    if store is None or not people or not seen:
        return []
    return store.rows(
        KNOWN_SQL,
        {
            "people": list(people),
            "seen": [f"{m}:{t}" for m, t in seen],
            "billing": KNOWN_BILLING,
        },
    )


def known_from(user, people, exclude=None):
    """{person: [title dict]} of seen titles each person is in (see the docstring)."""
    from app import discover

    people = [p for p in dict.fromkeys(str(p).strip() for p in people) if p.isdigit()]
    if not people:
        return {}
    ctx = discover.context(user)
    rows = _known_rows(user, people[:KNOWN_PEOPLE_MOST], ctx.seen)
    excluded = {str(exclude)} if exclude else set()
    if exclude:
        found = silo_catalog.get(exclude)
        if found is not None:
            excluded |= {
                c.content_id
                for c in silo_catalog.lookup_many(
                    [(found.media_type, found.tmdb_id)]
                ).values()
            }
    by_person = {}
    for person, content_id, media_type, tmdb_id, year in rows:
        if content_id in excluded:
            continue
        entries = by_person.setdefault(str(person), {})
        entries.setdefault(content_id, (media_type, str(tmdb_id), year))
    titles = silo_catalog.get_many(
        [cid for entries in by_person.values() for cid in entries]
    )
    result = {}
    for person, entries in by_person.items():
        found = []
        for content_id, (media_type, tmdb_id, year) in sorted(
            entries.items(), key=lambda kv: -(kv[1][2] or 0)
        ):
            title = titles.get(content_id)
            if title is None:
                continue
            found.append(
                {
                    "content_id": content_id,
                    "media_type": media_type,
                    "tmdb_id": tmdb_id,
                    "title": app_api._title_text(title),
                    "year": year or title.year,
                }
            )
            if len(found) >= KNOWN_PER_PERSON:
                break
        if found:
            result[person] = found
    return result


@app_api._guarded
@require_GET
def known_from_view(request):
    """Where the user has seen people before."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    people = (request.GET.get("people") or "").split(",")
    return JsonResponse(
        {"people": known_from(user, people, request.GET.get("exclude") or None)}
    )


# The recap point --------------------------------------------------------------


def recap_point(user, tmdb_id):
    """{"season", "episode", "at"} of the newest episode of the series the user watched."""
    from app.models import Episode

    last = (
        Episode.objects.filter(
            related_season__user=user,
            related_season__item__media_id=str(tmdb_id),
            end_date__isnull=False,
        )
        .select_related("item")
        .order_by("-end_date", "-item__season_number", "-item__episode_number")
        .first()
    )
    if last is None:
        return {"season": None, "episode": None, "at": None}
    return {
        "season": last.item.season_number,
        "episode": last.item.episode_number,
        "at": last.end_date.isoformat(),
    }


@app_api._guarded
@require_GET
def recap_point_view(request):
    """Where the user stopped in a series, for "Hvad skete der sidst?"."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    title = silo_catalog.get(request.GET.get("content_id") or "")
    if title is None or title.media_type != "tv":
        return app_api._error("unknown_title", 404)
    return JsonResponse(recap_point(user, title.tmdb_id))


# The screensaver ----------------------------------------------------------------


def screensaver_ids(user, family=False, limit=SCREENSAVER_DEFAULT):
    """Content ids of unseen, well-matched titles with a backdrop, best first, a little shuffled."""
    from app import discover

    if not silo_catalog.has_index(user):
        return []
    ctx = discover.context(user)
    where = "NOT s.seen AND coalesce(t.backdrop, '') <> ''"
    params = {}
    if family:
        where += " AND t.content_rating IN (SELECT unnest(strs($family)))"
        params["family"] = list(FAMILY_RATINGS)
    found = discover.scored_titles(user, ctx, where, params, limit=SCREENSAVER_MOST)
    ids = [t.content_id for t, _match in found]
    # The best stay first; the rest come in a new order each day
    head, tail = ids[: limit // 2], ids[limit // 2 :]
    random.Random(f"{user.id}-{timezone.localdate()}").shuffle(tail)
    return (head + tail)[:limit]


@app_api._guarded
@require_GET
def screensaver_view(request):
    """Backdrops for the TV's screensaver."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    try:
        limit = min(
            max(int(request.GET.get("limit") or SCREENSAVER_DEFAULT), 1),
            SCREENSAVER_MOST,
        )
    except ValueError:
        return app_api._error("bad_value", 400)
    ids = screensaver_ids(user, request.GET.get("family") == "1", limit)
    ctx = app_api._context(user)
    return JsonResponse({"items": app_api._cards_for(ids, ctx)})


# Wrapped and the month's recap ----------------------------------------------------


def _viewings(user, start, end):
    """[(when, media type, tmdb id, item title, episode item or None)] in [start, end)."""
    from app.models import Episode, Movie

    films = Movie.objects.filter(
        user=user, end_date__gte=start, end_date__lt=end
    ).select_related("item")
    episodes = Episode.objects.filter(
        related_season__user=user, end_date__gte=start, end_date__lt=end
    ).select_related("item", "related_season__item")
    rows = [
        (f.end_date, "movie", str(f.item.media_id), f.item.title, None) for f in films
    ] + [
        (
            e.end_date,
            "tv",
            str(e.related_season.item.media_id),
            e.related_season.item.title,
            e.item,
        )
        for e in episodes
    ]
    rows.sort(key=lambda r: r[0])
    return rows


def _people_counts(user, keys, role):
    """[(person id, name, titles)] of the people (role "c" or "d") in the most of keys."""
    from integrations import catalog_store

    store = catalog_store.get(user)
    if store is None or not keys:
        return []
    sql = """
        SELECT p.person, any_value(p.name), count(DISTINCT p.idx) AS n
        FROM c.title_people p JOIN c.titles t ON t.idx = p.idx
        WHERE t.mkey IN (SELECT unnest(strs($keys))) AND p.role = $role
          AND (p.role = 'd' OR p.pos <= 6)
        GROUP BY p.person ORDER BY n DESC, p.person LIMIT 3
    """
    rows = store.rows(sql, {"keys": [f"{m}:{t}" for m, t in keys], "role": role})
    return [(str(r[0]), r[1], int(r[2])) for r in rows]


def _best_friend(user):
    """(name, percent, common) of the friend whose taste is most like the user's, or None."""
    from friends import services

    best = None
    for friend in services.friends_of(user):
        found = services.taste_match(user, friend)
        if not found or found["common"] < FRIEND_COMMON_LEAST:
            continue
        if best is None or found["percent"] > best[1]:
            name = services.display_name(friend)
            best = (name, found["percent"], found["common"])
    return best


def _slide(kind, title, text=None, value=None, cards=()):
    return {
        "kind": kind,
        "title": title,
        "text": text,
        "value": value,
        "cards": list(cards),
    }


def _person_card(person, name, count):
    """A person as a card (lantern-tv-api draws media_type "person" round, opening their page)."""
    return {
        "id": f"person-{person}",
        "media_type": "person",
        "tmdb_id": str(person),
        "title": name,
        "count": count,
    }


def period_slides(user, start, end, *, base_slides=False):
    """The slides of a period; base_slides adds total, top titles and genres (the month)."""
    from app.wrapped import WEEKDAYS

    rows = _viewings(user, start, end)
    if not rows:
        return []
    ctx = app_api._context(user)
    slides = []
    keys = list(dict.fromkeys((r[1], r[2]) for r in rows))
    titles = silo_catalog.lookup_many(keys)
    if base_slides:
        minutes = 0
        for _when, media_type, tmdb_id, _name, _episode in rows:
            found = titles.get((media_type, tmdb_id))
            minutes += (found.runtime if found and found.runtime else 0) or (
                45 if media_type == "tv" else 0
            )
        films = sum(1 for r in rows if r[1] == "movie")
        episodes = len(rows) - films
        slides.append(
            _slide(
                "total",
                _("Din måned på Silo"),
                _("%(movies)s film og %(episodes)s afsnit")
                % {"movies": films, "episodes": episodes},
                str(round(minutes / 60)),
            )
        )
        counts = Counter((r[1], r[2]) for r in rows)
        top = [k for k, _n in counts.most_common(5)]
        found = silo_catalog.find_many(user, top)
        cards = app_api._cards_for(
            [found[k].content_id for k in top if k in found], ctx
        )
        if cards:
            slides.append(
                _slide(
                    "top_titles",
                    _("Det så du mest"),
                    ", ".join(c["title"] for c in cards[:3]),
                    cards=cards,
                )
            )
        from integrations import app_catalog

        genres = Counter()
        for key, n in counts.items():
            found_title = titles.get(key)
            if found_title is not None:
                for genre in app_catalog.card_genres(found_title.genres)[:2]:
                    genres[genre] += n
        if genres:
            slides.append(
                _slide(
                    "genres",
                    _("Dine genrer"),
                    ", ".join(g for g, _n in genres.most_common(3)),
                )
            )
    weekdays = Counter(timezone.localtime(r[0]).weekday() for r in rows)
    day, count = weekdays.most_common(1)[0]
    slides.append(
        _slide(
            "weekday",
            _("Din yndlingsdag"),
            str(WEEKDAYS[day]),
            str(count),
        )
    )
    for kind, row, heading in (
        ("first", rows[0], _("Det første du så")),
        ("last", rows[-1], _("Det sidste du så")),
    ):
        found = silo_catalog.find_many(user, [(row[1], row[2])])
        title = found.get((row[1], row[2]))
        cards = app_api._cards_for([title.content_id], ctx) if title else []
        episode = row[4]
        text = row[3]
        if episode is not None and episode.season_number and episode.episode_number:
            text = f"{text} · S{episode.season_number}:E{episode.episode_number}"
        slides.append(
            _slide(
                kind,
                heading,
                text,
                timezone.localtime(row[0]).date().isoformat(),
                cards,
            )
        )
    for role, kind, heading in (
        ("c", "person", _("Du så mest til")),
        ("d", "director", _("Din instruktør")),
    ):
        people = _people_counts(user, keys, role)
        if people and people[0][2] >= 2:
            person, name, count = people[0]
            slides.append(
                _slide(
                    kind,
                    heading,
                    name,
                    str(count),
                    [_person_card(person, name, count)],
                )
            )
    return slides


def milestone_slide(user, end):
    """The biggest round number of films or episodes passed before end, or None."""
    from app.models import Episode, Movie

    films = Movie.objects.filter(
        user=user, end_date__lt=end, end_date__isnull=False
    ).count()
    episodes = Episode.objects.filter(
        related_season__user=user, end_date__lt=end, end_date__isnull=False
    ).count()
    best = None
    for count, label in ((films, _("film")), (episodes, _("afsnit"))):
        passed = [m for m in MILESTONES if count >= m]
        if passed and (best is None or passed[-1] > best[0]):
            best = (passed[-1], label)
    if best is None:
        return None
    return _slide(
        "milestone",
        _("Milepæl"),
        _("Du har nu set over %(n)s %(what)s") % {"n": best[0], "what": best[1]},
        str(best[0]),
    )


def wrapup(user, year, month=None):
    """The year's Wrapped with more slides, or one month's recap (see the docstring)."""
    from integrations import app_wave3

    tz = timezone.get_current_timezone()
    if month:
        start = datetime(year, month, 1, tzinfo=tz)
        end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=tz)
        slides = period_slides(user, start, end, base_slides=True)
    else:
        start = datetime(year, 1, 1, tzinfo=tz)
        end = datetime(year + 1, 1, 1, tzinfo=tz)
        slides = list(app_wave3.wrapped_slides(user, year)["slides"])
        slides += period_slides(user, start, end)
    if slides:
        friend = _best_friend(user)
        if friend is not None:
            name, percent, common = friend
            slides.append(
                _slide(
                    "friend",
                    _("Du og %(name)s") % {"name": name},
                    _("I var enige %(percent)s %% af tiden (%(n)s titler)")
                    % {"percent": percent, "n": common},
                    str(percent),
                )
            )
        found = milestone_slide(user, min(end, timezone.now() + timedelta(seconds=1)))
        if found is not None:
            slides.append(found)
    return {"year": year, "month": month, "slides": slides}


@app_api._guarded
@require_GET
def wrapup_view(request):
    """The user's year in review with more slides, or a month's recap."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    try:
        year = int(request.GET.get("year") or timezone.localdate().year)
        month = int(request.GET.get("month") or 0) or None
    except ValueError:
        return app_api._error("bad_value", 400)
    if (month is not None and not 1 <= month <= 12) or not 2000 <= year <= 2100:
        return app_api._error("bad_value", 400)
    return JsonResponse(wrapup(user, year, month))


urlpatterns = [
    path("api/app/v1/known-from", known_from_view, name="app_api_known_from"),
    path("api/app/v1/recap-point", recap_point_view, name="app_api_recap_point"),
    path("api/app/v1/screensaver", screensaver_view, name="app_api_screensaver"),
    path("api/app/v1/wrapup", wrapup_view, name="app_api_wrapup"),
]
