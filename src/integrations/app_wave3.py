"""The apps' wave 3 on Lantern Track: numbers, diary, Wrapped, the taste test, recaps.

Routes under /api/app/v1/ (bearer APP_API_SECRET, ``user=`` as in
integrations.app_api):

``GET stats?user=[&range=year|month|all]``
    ``{"range", "movies", "episodes", "minutes", "top_genres": {name: n},
    "average_score"}``: films finished and episodes watched in the range
    (this calendar year, the last 30 days, or ever); minutes from the
    catalog's runtimes where known.
``GET diary?user=[&offset=][&limit=]``
    Viewings newest first, as the website's journal: ``{"items": [{"card",
    "date", "score", "episode", "rewatch"}], "cursor"}``.
``GET wrapped?user=[&year=]``
    app.wrapped.build as slides: ``{"year", "slides": [{"kind", "title",
    "text", "value", "cards"}]}``.
``GET taste?user=`` / ``POST taste`` ``{"silo_username", "answers":
    [{"content_id", "verdict"}]}``
    Well-known titles in the user's Silo to rate quickly; love/like/meh/
    dislike track them as Completed with 9/7/5/3 (a title tracked already
    only gets the score), "unseen" is skipped; love is also a taste pick.
``GET recap?user=&content_id=&season=&upto=``
    "Hvad skete der sidst?" (app.ai_text.recap): ``{"text"}`` (null when
    there is none).
"""

import logging
import random
from datetime import timedelta

from django.db.models import Avg
from django.http import JsonResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods

from integrations import app_api, app_more, silo_catalog

logger = logging.getLogger(__name__)

DIARY_PAGE = 30
DIARY_MOST = 100
TASTE_TITLES = 20
TASTE_POOL = 120
VERDICT_SCORES = {"love": 9, "like": 7, "meh": 5, "dislike": 3}


def _range(name):
    now = timezone.now()
    if name == "month":
        return now - timedelta(days=30), now
    if name == "all":
        return None, now
    start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, now


def stats(user, name):
    """The user's numbers for a range (see the module's docstring)."""
    from app.models import Episode, Movie

    start, end = _range(name)
    movies = Movie.objects.filter(user=user, status="Completed", end_date__lte=end)
    episodes = Episode.objects.filter(related_season__user=user, end_date__lte=end)
    if start is not None:
        movies = movies.filter(end_date__gte=start)
        episodes = episodes.filter(end_date__gte=start)
    movie_ids = list(movies.values_list("item__media_id", flat=True))
    series_ids = list(episodes.values_list("related_season__item__media_id", flat=True))
    titles = silo_catalog.lookup_many(
        [("movie", str(m)) for m in set(movie_ids)]
        + [("tv", str(s)) for s in set(series_ids)]
    )
    minutes = 0
    from integrations import app_catalog

    genres = {}
    for media_type, ids in (("movie", movie_ids), ("tv", series_ids)):
        for media_id in ids:
            title = titles.get((media_type, str(media_id)))
            if title is None:
                continue
            minutes += title.runtime or (45 if media_type == "tv" else 0)
            for genre in app_catalog.card_genres(title.genres)[:2]:
                genres[genre] = genres.get(genre, 0) + 1
    movie_scores = list(movies.filter(score__isnull=False).values_list("score", flat=True))
    from app.models import TV

    tv_qs = TV.objects.filter(user=user, end_date__lte=end, score__isnull=False)
    if start is not None:
        tv_qs = tv_qs.filter(end_date__gte=start)
    tv_scores = list(tv_qs.values_list("score", flat=True))
    all_scores = movie_scores + tv_scores
    average = (sum(all_scores) / len(all_scores)) if all_scores else None
    return {
        "range": name,
        "movies": len(movie_ids),
        "episodes": len(series_ids),
        "minutes": minutes,
        "top_genres": dict(sorted(genres.items(), key=lambda kv: -kv[1])[:6]),
        "average_score": round(float(average), 1) if average is not None else None,
    }


@app_api._guarded
@require_GET
def stats_view(request):
    """The user's numbers."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    name = request.GET.get("range") or "year"
    if name not in ("year", "month", "all"):
        return app_api._error("bad_value", 400)
    return JsonResponse(stats(user, name))


def _cards_by_key(user, keys, ctx):
    """{(type, tmdb id): card} for titles, Silo cards where the user has them, else request cards."""
    found = silo_catalog.find_many(user, keys) if keys else {}
    cards = {
        c["id"]: c
        for c in app_api._cards_for([t.content_id for t in found.values()], ctx)
    }
    result = {}
    for key in keys:
        title = found.get(key)
        card = cards.get(title.content_id) if title is not None else None
        result[key] = card
    return result


def diary(user, offset=0, limit=DIARY_PAGE):
    """Viewings newest first: films finished and episodes watched."""
    from app.models import Episode, Movie

    wanted = offset + limit + 1
    films = list(
        Movie.objects.filter(user=user, end_date__isnull=False)
        .select_related("item")
        .order_by("-end_date")[:wanted]
    )
    episodes = list(
        Episode.objects.filter(related_season__user=user, end_date__isnull=False)
        .select_related("item", "related_season__item")
        .order_by("-end_date")[:wanted]
    )
    rows = sorted(
        [("movie", f.end_date, f) for f in films]
        + [("tv", e.end_date, e) for e in episodes],
        key=lambda r: r[1],
        reverse=True,
    )
    page = rows[offset : offset + limit]
    keys = {
        (
            kind,
            str(
                entry.item.media_id
                if kind == "movie"
                else entry.related_season.item.media_id
            ),
        )
        for kind, _when, entry in page
    }
    ctx = app_api._context(user)
    cards = _cards_by_key(user, keys, ctx)
    items = []
    for kind, when, entry in page:
        if kind == "movie":
            key = ("movie", str(entry.item.media_id))
            item = entry.item
            label = None
            score = float(entry.score) if entry.score is not None else None
        else:
            item = entry.related_season.item
            key = ("tv", str(item.media_id))
            label = f"S{entry.item.season_number}:E{entry.item.episode_number}"
            score = None
        card = cards.get(key)
        if card is None:
            card = app_more.request_card(
                {"tmdb_id": item.media_id, "title": item.title, "image": item.image}
            )
            card["id"] = f"request-{kind}-{item.media_id}"
            card["media_type"] = kind
        items.append(
            {
                "card": card,
                "date": when.isoformat(),
                "score": score,
                "episode": label,
                "rewatch": False,
            }
        )
    # A viewing is a rewatch when an older one of the same film or episode is there too
    counts = {}
    for entry in reversed(items):
        key = (entry["card"]["id"], entry["episode"])
        counts[key] = counts.get(key, 0) + 1
        entry["rewatch"] = counts[key] > 1
    following = offset + len(page)
    return {
        "items": items,
        "cursor": str(following) if len(rows) > following else None,
    }


@app_api._guarded
@require_GET
def diary_view(request):
    """The user's viewings, newest first."""
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    try:
        offset = max(int(request.GET.get("offset") or 0), 0)
        limit = min(max(int(request.GET.get("limit") or DIARY_PAGE), 1), DIARY_MOST)
    except ValueError:
        return app_api._error("bad_cursor", 400)
    return JsonResponse(diary(user, offset, limit))


def wrapped_slides(user, year):
    """app.wrapped.build for the apps, as slides."""
    from app import wrapped

    w = wrapped.build(user, year)
    ctx = app_api._context(user)
    slides = [
        {
            "kind": "total",
            "title": _("Dit år på Lantern Track"),
            "text": _("%(movies)s film og %(episodes)s afsnit")
            % {"movies": w["movies"], "episodes": w["episodes"]},
            "value": str(w["hours"]),
            "cards": [],
        }
    ]
    for kind, entries, media_type in (
        ("top_movies", w.get("top_movies") or (), "movie"),
        ("top_series", w.get("top_series") or (), "tv"),
    ):
        names = [e["title"] for e in entries]
        titles = silo_catalog.lookup_many(
            [
                (media_type, str(e.get("media_id") or ""))
                for e in entries
                if e.get("media_id")
            ]
        )
        cards = app_api._cards_for([t.content_id for t in titles.values()], ctx)
        slides.append(
            {
                "kind": kind,
                "title": _("Årets film")
                if media_type == "movie"
                else _("Årets serier"),
                "text": ", ".join(names[:5]) or None,
                "value": None,
                "cards": cards,
            }
        )
    if w.get("top_genres"):
        slides.append(
            {
                "kind": "genres",
                "title": _("Dine genrer"),
                "text": ", ".join(w["top_genres"]),
                "value": None,
                "cards": [],
            }
        )
    if w.get("best_month"):
        slides.append(
            {
                "kind": "best_month",
                "title": _("Din bedste måned"),
                "text": str(w["best_month"]),
                "value": None,
                "cards": [],
            }
        )
    if w.get("binge_title"):
        slides.append(
            {
                "kind": "binge",
                "title": _("Største binge"),
                "text": w["binge_title"],
                "value": str(w.get("binge_count") or ""),
                "cards": [],
            }
        )
    if w.get("best_streak"):
        slides.append(
            {
                "kind": "streak",
                "title": _("Længste stime"),
                "text": None,
                "value": str(w["best_streak"]),
                "cards": [],
            }
        )
    return {"year": year, "slides": slides}


@app_api._guarded
@require_GET
def wrapped_view(request):
    """The user's year in review."""
    from app import wrapped

    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    try:
        year = int(request.GET.get("year") or wrapped.default_year())
    except ValueError:
        return app_api._error("bad_value", 400)
    return JsonResponse(wrapped_slides(user, year))


def taste_titles(user, count=TASTE_TITLES):
    """Well-known titles in the user's Silo they have not tracked, a few at random."""
    from integrations import catalog_store

    if not silo_catalog.has_index(user):
        return []
    store = catalog_store.get(user)
    if store is None:
        return []
    titles = store.titles(
        f"{silo_catalog.VISIBLE_SQL} AND coalesce(t.image, '') <> ''",
        {"user_id": user.id},
        f"ORDER BY t.vote_count DESC NULLS LAST, t.content_id LIMIT {TASTE_POOL}",
    )
    ctx = app_api._context(user)
    left = [t for t in titles if (t.media_type, t.tmdb_id) not in ctx.tracked]
    random.shuffle(left)
    return app_api._cards_for([t.content_id for t in left[:count]], ctx)


def apply_taste(user, answers):
    """Track the answers of the taste test; how many were taken."""
    from app import discover
    from app.models import TastePick

    batch = answers[:100]
    cids = [
        str(a.get("content_id") or "")
        for a in batch
        if isinstance(a, dict) and a.get("verdict") in VERDICT_SCORES and a.get("content_id")
    ]
    by_cid = silo_catalog.get_many(cids) if cids else {}
    taken = 0
    for answer in batch:
        if not isinstance(answer, dict):
            continue
        verdict = answer.get("verdict")
        if verdict not in VERDICT_SCORES:
            continue
        title = by_cid.get(str(answer.get("content_id") or ""))
        if title is None:
            continue
        score = VERDICT_SCORES[verdict]
        entry = app_api._tracked(user, title.media_type, title.tmdb_id)
        try:
            if entry is None:
                app_api._track(user, title, status="Completed", score=score)
            elif entry.score is None:
                entry.score = score
                entry.save()
            if verdict == "love":
                TastePick.objects.get_or_create(
                    user=user,
                    media_type=title.media_type,
                    tmdb_id=str(title.tmdb_id),
                    defaults={"title": title.title_en[:500]},
                )
        except Exception:
            logger.warning("Taste test answer %s for %s", title, user.id, exc_info=True)
            continue
        taken += 1
    if taken:
        discover.forget_context(user)
        app_api.forget_pages(user)
    return taken


@app_api._guarded
@require_http_methods(["GET", "POST"])
def taste_view(request):
    """The taste test: titles to rate (GET), the answers (POST)."""
    if request.method == "POST":
        body = app_api._body(request)
        if body is None:
            return app_api._error("invalid_json", 400)
        user = app_api.body_user(body)
        if user is None:
            return app_api._error("unknown_user", 404)
        answers = body.get("answers")
        if not isinstance(answers, list):
            return app_api._error("bad_value", 400)
        return JsonResponse({"ok": True, "taken": apply_taste(user, answers)})
    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    return JsonResponse({"items": taste_titles(user)})


@app_api._guarded
@require_GET
def recap_view(request):
    """ "Hvad skete der sidst?" for a series' season up to an episode."""
    from app import ai_text

    user = app_api._user(request)
    if user is None:
        return app_api._error("unknown_user", 404)
    title = silo_catalog.get(request.GET.get("content_id") or "")
    if title is None or title.media_type != "tv":
        return app_api._error("unknown_title", 404)
    try:
        season = int(request.GET.get("season") or 0)
        upto = int(request.GET.get("upto") or 0)
    except ValueError:
        return app_api._error("bad_value", 400)
    if season < 1 or upto < 1:
        return app_api._error("bad_value", 400)
    try:
        text = ai_text.recap(title.tmdb_id, season, upto, app_api._title_text(title))
    except Exception:
        logger.warning("Recap of %s S%s", title, season, exc_info=True)
        text = None
    return JsonResponse({"text": text or None})
