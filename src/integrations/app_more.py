"""The apps' waves 1-3 on Lantern Track: film series, brands, tracking and more.

Routes under /api/app/v1/ (bearer APP_API_SECRET, ``user=`` as in
integrations.app_api; JSON bodies name the user ``silo_username``):

``GET collections/<tmdb collection id>?user=[&current=<content id>]``
    A film series (discover.collection_box) as ``collection_box_json``:
    ``{"id", "name", "poster", "backdrop", "seen", "total", "next_id",
    "parts": [{"card", "number", "seen", "current", "in_silo"}]}``. Films
    not in the user's Silo come as request cards (``"id":
    "request-movie-<tmdb id>"``). 404 ``unknown_collection``.
``GET brands/<company-N|network-N>?user=[&lang=]``
    A studio's or network's page: ``{"brand": {"id", "kind", "name", "logo",
    "country", "count", "backdrop"}, "rows": [row]}`` with rows popular,
    new and one per big genre. 404 ``unknown_brand``.
``GET brands?user=&type=movie|tv``
    The brands of the user's catalog, most titles first (the Film and Serier
    pages' "Netværk og studier" row is built from these).
``POST tracking`` ``{"silo_username", "content_id", "status"?, "score"?,
    "progress"?, "start_date"?, "end_date"?, "notes"?, "clear"?: [...],
    "delete"?: true}``
    The website's tracking form for one title: ``tracking_json``.
``POST watched`` ``{"silo_username", "content_id", "watched", "season"?,
    "episode"?, "date"?}``
    Mark a film, an episode, a season or a whole series (un)watched.
``POST continue/remove`` ``{"silo_username", "content_id", "mode"}``
    Out of "Fortsæt" (and the stalled card) for a while; ``mode=stop``
    also drops the series.
``POST follow-title`` ``{"silo_username", "content_id", "follow"}``
    Calendar reminders: an untracked title is planned; a finished series
    gets a new-season alert. ``{"ok", "following"}``.
``GET friends?user=`` / ``POST recommend`` ``{"silo_username",
    "content_id", "friend", "message"?}`` (friends.views.recommend's way).
``GET lists?user=[&contains=<content id>]`` / ``POST lists``
    ``{"silo_username", "name", "description"?}`` / ``GET
    lists/<id>?user=[&offset=][&limit=]`` / ``POST lists/<id>/items``
    ``{"silo_username", "content_id", "add"}`` (``content_id`` may be a
    request card's, "request-movie-77"). Smart lists ("smart-planning",
    "smart-watching", "smart-paused", "smart-completed") fill themselves.
    A list's titles come in its own order (``ordered_entries``: by hand in
    the apps, newer titles first). A list is ``{"id", "name", "description",
    "smart", "editable", "owner", "count", "posters", "role", "members",
    "can_delete", "can_manage", "contains"?}``; a friend's list the user may
    see (friends.services.can_see_list) reads as ``role`` "viewer". Editing,
    ordering and collaborators: integrations.app_social.
``GET calendar?user=[&days=30][&days_back=0]``
    Upcoming episodes and releases of what the user tracks (the website's
    calendar): ``{"days": [{"date", "items": [card], "entries": [entry]}]}``.
    ``items`` has one card per title and day (as before); ``entries`` has
    one per episode or release: ``{"kind": "episode"|"movie", "card",
    "date", "time_known", "season", "episode", "episode_title",
    "episode_type", "premiere", "still", "runtime", "aired", "play_id"}``.
    Episode titles and stills come from the cached TMDB seasons (never
    fetched here); ``play_id`` is the Silo episode (or film) to play, for
    what has aired and is on the server. ``days_back`` (0-7) also gives
    the days just gone.
``GET surprise?user=[&type=][&max_minutes=]``
    One pick ("Overrask mig"): ``{"card", "reason"}``.
``GET stats?user=[&range=year|month|all]``, ``GET diary?user=[&offset=]``,
``GET wrapped?user=[&year=]``, ``GET taste?user=`` / ``POST taste``.
"""

import logging
import random
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from integrations import app_api, silo_catalog

logger = logging.getLogger(__name__)

STATUSES = {
    "watching": "In progress",
    "completed": "Completed",
    "paused": "Paused",
    "dropped": "Dropped",
    "planning": "Planning",
}
WIRE_STATUS = {v: k for k, v in STATUSES.items()}
NOTES_MOST = 5000
MESSAGE_MOST = 200  # as the website's recommend form
CALENDAR_DAYS = 30
CALENDAR_MOST_DAYS = 90
CALENDAR_MOST_DAYS_BACK = 7
CALENDAR_PLAY_SECONDS = 10 * 60
TMDB_STILL = "https://image.tmdb.org/t/p/w300"
LIST_PAGE = 60
LIST_MOST = 200
SMART_LISTS = {
    "smart-planning": ("Planning", gettext_noop("Min liste")),
    "smart-watching": ("In progress", gettext_noop("I gang")),
    "smart-paused": ("Paused", gettext_noop("På pause")),
    "smart-completed": ("Completed", gettext_noop("Set")),
}
STALLED_PROMPT_KIND = "app-continue-removed"


def _err(code, status):
    return app_api._error(code, status)


def _user_or_error(request, body=None):
    return app_api.body_user(body) if body is not None else app_api._user(request)


def _title_for(content_id):
    return silo_catalog.get(str(content_id or ""))


# Title extras (on titles/<id>) ---------------------------------------------------


def request_card(part):
    """A film not in the user's Silo as a card the apps open as a request."""
    return {
        "id": f"request-movie-{part['tmdb_id']}",
        "media_type": "movie",
        "tmdb_id": str(part["tmdb_id"]),
        "title": part.get("title") or "",
        "original_title": part.get("title") or "",
        "year": part.get("year"),
        "overview": "",
        "genres": [],
        "runtime": None,
        "rating": None,
        "content_rating": None,
        "poster": part.get("image") or None,
        "backdrop": None,
        "added_at": None,
        "language": None,
        "countries": [],
        "match": None,
        "seen": bool(part.get("seen")),
        "planned": False,
        "because": None,
        "friends": [],
    }


def collection_box_json(user, collection_id, current_tmdb_id=None, ctx=None):
    """discover.collection_box for the apps, or None (no series, or a series of one)."""
    from app import discover, people

    box = discover.collection_box(user, collection_id, current_tmdb_id)
    if not box:
        return None
    ctx = ctx or app_api._context(user)
    in_silo = {
        p["silo"].content_id: p for p in box["parts"] if p.get("silo") is not None
    }
    cards = {c["id"]: c for c in app_api._cards_for(list(in_silo), ctx) if c.get("id")}
    parts = []
    for part in box["parts"]:
        silo = part.get("silo")
        card = cards.get(silo.content_id) if silo is not None else None
        parts.append(
            {
                "card": card or request_card(part),
                "number": part["number"],
                "seen": bool(part["seen"]),
                "current": bool(part["current"]),
                "in_silo": card is not None,
            }
        )
    upcoming = box.get("next")
    next_id = None
    if upcoming:
        silo = upcoming.get("silo")
        next_id = (
            silo.content_id
            if silo is not None and silo.content_id in cards
            else f"request-movie-{upcoming['tmdb_id']}"
        )
    info = people.collection(collection_id) or {}
    return {
        "id": str(box["id"]),
        "name": box["name"],
        "poster": info.get("image") or None,
        "backdrop": info.get("backdrop") or None,
        "seen": box["seen"],
        "total": box["total"],
        "next_id": next_id,
        "parts": parts,
    }


def brands_of(content_id):
    """(studios, networks) of a title as [{"id", "name", "logo"}] (SiloTitle.brands)."""
    from django.core.cache import cache

    from users.models import SiloTitle

    key = f"title-brands:v2:{content_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    found = (
        SiloTitle.objects.filter(content_id=content_id)
        .values_list("brands", flat=True)
        .first()
    )
    studios, networks = [], []
    for entry in found or ():
        if not isinstance(entry, list | tuple) or len(entry) < 2:
            continue
        brand = {
            "id": str(entry[0]),
            "name": str(entry[1]),
            "logo": (entry[2] if len(entry) > 2 else "") or None,
            "country": (entry[3] if len(entry) > 3 else "") or None,
        }
        (networks if brand["id"].startswith("network-") else studios).append(brand)
    result = (studios, networks)
    cache.set(key, result, 30 * 60)
    return result


def _tv_progress_total(tv):
    try:
        from django.core.cache import cache

        cached = cache.get(f"tmdb-tv-meta-{tv.item.media_id}")
        if isinstance(cached, dict):
            return cached.get("max_progress")
        if hasattr(tv.item, "season_count") and tv.item.season_count:
            return None
        return None
    except Exception:  # noqa: BLE001 - the total is a nicety
        return None


def tracking_json(user, title, entry=None, total=False):
    """The user's tracking of a title as the apps take it ({"tracked": False} when untracked)."""
    from lists.models import CustomList

    if entry is None:
        entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if entry is None:
        return {"tracked": False, "lists": []}
    count = (
        type(entry)
        .objects.filter(user=user, item=entry.item, status="Completed")
        .count()
    )
    lists = [
        str(i)
        for i in CustomList.objects.filter(
            Q(owner=user) | Q(collaborators=user), items=entry.item
        )
        .values_list("id", flat=True)
        .distinct()
    ]
    found = {
        "tracked": True,
        "status": WIRE_STATUS.get(entry.status),
        "score": float(entry.score) if entry.score is not None else None,
        "progress": entry.progress,
        "progress_total": None,
        "start_date": entry.start_date.isoformat() if entry.start_date else None,
        "end_date": entry.end_date.isoformat() if entry.end_date else None,
        "notes": entry.notes or None,
        "rewatches": max(count - 1, 0),
        "lists": lists,
    }
    if total and title.media_type == "tv":
        found["progress_total"] = _tv_progress_total(entry)
    return found


def following(user, title, entry=None):
    """Whether the title's releases are on the user's calendar (tracked and active, or alerted)."""
    from users.models import NewSeasonAlert

    if entry is None:
        entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if entry is not None and entry.status not in ("Completed", "Dropped"):
        return True
    if entry is not None and title.media_type == "tv":
        return NewSeasonAlert.objects.filter(
            user=user, item=entry.item, dismissed=False
        ).exists()
    return False


def book_json(title):
    """The book a title is based on (app.models.Adaptation), or None."""
    from app.models import Adaptation

    found = (
        Adaptation.objects.filter(
            tmdb_id=str(title.tmdb_id), kind=title.media_type, confidence__gte=0.5
        )
        .order_by("-confidence")
        .first()
    )
    if found is None or not found.book_title:
        return None
    return {
        "title": found.book_title,
        "author": found.book_author or None,
        "year": None,
        "cover": None,
        "work_id": found.work_key.rpartition("/")[2] or None,
    }


def title_extras(user, title, ctx, entry=None):
    """What titles/<id> adds for waves 1-3; each part on its own, failures left out."""
    found = {}
    studios, networks = [], []
    try:
        studios, networks = brands_of(title.content_id)
    except Exception:
        logger.warning("Brands of %s", title.content_id, exc_info=True)
    found["studios"], found["networks"] = studios, networks
    found["collection_box"] = None
    if title.collection_id and title.media_type == "movie":
        try:
            found["collection_box"] = collection_box_json(
                user, title.collection_id, title.tmdb_id, ctx
            )
        except Exception:
            logger.warning("Collection of %s", title.content_id, exc_info=True)
    for name, make in (
        ("tracking", lambda: tracking_json(user, title, entry=entry, total=True)),
        ("following", lambda: following(user, title, entry=entry)),
        ("book", lambda: book_json(title)),
    ):
        try:
            found[name] = make()
        except Exception:
            logger.warning("%s of %s", name, title.content_id, exc_info=True)
            found[name] = None
    found["following"] = bool(found.get("following"))
    return found


# Views helpers -------------------------------------------------------------------


def _forget(user):
    """After the user changed something: their pages and discovery context anew."""
    from app import discover

    discover.forget_context(user)
    app_api.forget_pages(user)


def _date(value):
    """An ISO 8601 date or date-time as an aware datetime; None for nothing; ValueError if bad."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(text) from None
    if timezone.is_naive(when):
        when = timezone.make_aware(when)
    return when


@app_api._guarded
@require_GET
def collection_view(request, collection_id):
    """A film series with the user's state."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    current = _title_for(request.GET.get("current"))
    found = collection_box_json(
        user, collection_id, current.tmdb_id if current else None
    )
    if found is None:
        return _err("unknown_collection", 404)
    return JsonResponse(found)


# Tracking ------------------------------------------------------------------------


def apply_tracking(user, title, body):
    """Change the user's tracking of a title as the website's form does; an error code or None."""
    from app import tracking

    entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if body.get("delete"):
        if entry is not None:
            type(entry).objects.filter(user=user, item=entry.item).delete()
        return None
    fields = {}
    status = body.get("status")
    if status is not None:
        if status not in STATUSES:
            return "bad_value"
        fields["status"] = STATUSES[status]
    if body.get("score") is not None:
        score = app_api._score(body["score"])
        if score is None:
            return "bad_value"
        fields["score"] = score or None
    if body.get("progress") is not None:
        try:
            fields["progress"] = max(int(body["progress"]), 0)
        except (TypeError, ValueError):
            return "bad_value"
    for name in ("start_date", "end_date"):
        if body.get(name) is not None:
            try:
                fields[name] = _date(body[name])
            except ValueError:
                return "bad_value"
    if body.get("notes") is not None:
        fields["notes"] = str(body["notes"])[:NOTES_MOST]
    for name in body.get("clear") or ():
        if name in ("score", "start_date", "end_date"):
            fields[name] = None
        elif name == "notes":
            fields["notes"] = ""
    if title.media_type == "tv":
        # A series' dates and progress follow its episodes
        for name in ("start_date", "end_date", "progress"):
            fields.pop(name, None)
    if entry is None:
        if not fields:
            return None
        data = {"status": fields.pop("status", STATUSES["planning"])}
        for name, value in fields.items():
            data[name] = "" if value is None else value
        tracking.track_media(user, title.media_type, title.tmdb_id, "tmdb", data)
        return None
    if not fields:
        return None
    for name, value in fields.items():
        setattr(entry, name, value)
    entry.save()
    return None


@app_api._guarded
@require_http_methods(["POST"])
def tracking_view(request):
    """The website's tracking form for one title, from the apps."""
    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    title = _title_for(body.get("content_id"))
    if title is None:
        return _err("unknown_title", 404)
    try:
        with transaction.atomic():
            problem = apply_tracking(user, title, body)
    except Exception:
        logger.exception("App tracking of %s for %s", title, user.id)
        return _err("failed", 502)
    if problem:
        return _err(problem, 400 if problem == "bad_value" else 502)
    _forget(user)
    return JsonResponse(tracking_json(user, title, total=True))


def apply_watched(user, title, body):
    """Mark a film, episode, season or series (un)watched; an error code or None."""
    from app import tracking
    from app.models import TV, Episode, Season

    watched = body.get("watched", True) is not False
    season, episode = body.get("season"), body.get("episode")
    try:
        when = _date(body.get("date")) or timezone.now()
        season = int(season) if season is not None else None
        episode = int(episode) if episode is not None else None
    except (TypeError, ValueError):
        return "bad_value"
    entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if title.media_type == "movie":
        if season is not None or episode is not None:
            return "bad_value"
        if watched:
            if entry is None:
                tracking.track_media(
                    user,
                    "movie",
                    title.tmdb_id,
                    "tmdb",
                    {"status": "Completed", "end_date": when},
                )
            elif entry.status != "Completed":
                entry.status = "Completed"
                entry.end_date = entry.end_date or when
                entry.save()
        elif entry is not None and entry.status == "Completed":
            entry.status = "Planning"
            entry.end_date = None
            entry.progress = 0
            entry.save()
        return None
    if episode is not None and season is None:
        return "bad_value"
    if episode is not None:
        if watched:
            tracking.watch_episode(
                user, title.tmdb_id, "tmdb", season, episode, end_date=when
            )
            return None
        found = Season.objects.filter(
            user=user,
            item__media_id=str(title.tmdb_id),
            item__source="tmdb",
            item__season_number=season,
        ).first()
        if found is None:
            return None
        found.unwatch(episode)
        return None
    if watched:
        if season is None:  # the whole series
            if entry is None:
                tracking.track_media(
                    user, "tv", title.tmdb_id, "tmdb", {"status": "Completed"}
                )
            elif entry.status != "Completed":
                entry.status = "Completed"
                entry.save()
            return None
        found = Season.objects.filter(
            user=user,
            item__media_id=str(title.tmdb_id),
            item__source="tmdb",
            item__season_number=season,
        ).first()
        if found is None:
            tracking.track_media(
                user,
                "season",
                title.tmdb_id,
                "tmdb",
                {"status": "Completed"},
                season_number=season,
            )
        elif found.status != "Completed":
            found.status = "Completed"
            found.save()
        return None
    # Unwatched: the episodes' watches go, the tracking stays
    episodes = Episode.objects.filter(
        related_season__user=user,
        related_season__item__media_id=str(title.tmdb_id),
        related_season__item__source="tmdb",
    )
    if season is not None:
        episodes = episodes.filter(related_season__item__season_number=season)
    episodes.delete()
    if season is None:
        TV.objects.filter(
            user=user, item__media_id=str(title.tmdb_id), item__source="tmdb"
        ).exclude(status="Planning").update(status="In progress")
    return None


@app_api._guarded
@require_POST
def watched_view(request):
    """Mark a film, an episode, a season or a series (un)watched."""
    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    title = _title_for(body.get("content_id"))
    if title is None:
        return _err("unknown_title", 404)
    try:
        with transaction.atomic():
            problem = apply_watched(user, title, body)
    except Exception:
        logger.exception("App watched mark of %s for %s", title, user.id)
        return _err("failed", 502)
    if problem:
        return _err(problem, 400 if problem == "bad_value" else 502)
    _forget(user)
    return JsonResponse(tracking_json(user, title, total=True))


@app_api._guarded
@require_POST
def continue_remove_view(request):
    """Leave a title out of "Fortsæt" and the stalled card for a while (stop: also drop it)."""
    from app import home_cards
    from app.models import HomeDismissal

    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    title = _title_for(body.get("content_id"))
    if title is None:
        return _err("unknown_title", 404)
    HomeDismissal.objects.update_or_create(
        user=user,
        kind=app_api.NOT_NOW_KIND,
        key=title.content_id[:120],
        defaults={"created_at": timezone.now()},
    )
    entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if entry is not None and title.media_type == "tv":
        if body.get("mode") == "stop":
            entry.status = "Dropped"
            entry.save()
        else:
            home_cards.snooze(user, entry.id)
    _forget(user)
    return JsonResponse({"ok": True})


@app_api._guarded
@require_POST
def follow_title_view(request):
    """Follow a title's releases (the calendar and its reminders), or stop."""
    from app import discover
    from users.models import NewSeasonAlert

    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    title = _title_for(body.get("content_id"))
    if title is None:
        return _err("unknown_title", 404)
    follow = body.get("follow")
    if not isinstance(follow, bool):
        return _err("bad_value", 400)
    entry = app_api._tracked(user, title.media_type, title.tmdb_id)
    if follow:
        if entry is None:
            if not discover.plan(user, title.media_type, title.tmdb_id):
                return _err("tmdb_failed", 502)
        elif title.media_type == "tv" and entry.status in ("Completed", "Dropped"):
            NewSeasonAlert.objects.update_or_create(
                user=user, item=entry.item, defaults={"dismissed": False}
            )
    elif entry is not None:
        if entry.status == "Planning":
            type(entry).objects.filter(
                user=user, item=entry.item, status="Planning"
            ).delete()
        NewSeasonAlert.objects.filter(user=user, item=entry.item).update(dismissed=True)
    _forget(user)
    return JsonResponse({"ok": True, "following": following(user, title)})


# Friends -------------------------------------------------------------------------


@app_api._guarded
@require_GET
def friends_view(request):
    """The user's friends, for "Anbefal til en ven"."""
    from friends import services

    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    return JsonResponse(
        {
            "items": [
                {
                    "username": friend.username,
                    "name": services.display_name(friend),
                    "avatar": None,
                }
                for friend in services.friends_of(user)
            ]
        }
    )


@app_api._guarded
@require_POST
def recommend_view(request):
    """Recommend a title to a friend, as the website's form does."""
    from django.urls import reverse

    from friends import services
    from friends.models import Recommendation
    from users import push

    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    title = _title_for(body.get("content_id"))
    if title is None:
        return _err("unknown_title", 404)
    name = str(body.get("friend") or "").strip()
    friend = next(
        (f for f in services.friends_of(user) if f.username == name),
        None,
    )
    if friend is None:
        return _err("unknown_friend", 404)
    item = services.item_for(title.media_type, title.tmdb_id, "tmdb")
    if item is None:
        return _err("tmdb_failed", 502)
    note = str(body.get("message") or "").strip()[:MESSAGE_MOST]
    recommendation, created = Recommendation.objects.get_or_create(
        from_user=user, to_user=friend, item=item, defaults={"note": note}
    )
    if not created:
        recommendation.note = note or recommendation.note
        recommendation.created_at = timezone.now()
        recommendation.dismissed_at = None
        recommendation.save(update_fields=["note", "created_at", "dismissed_at"])
    sender = services.display_name(user)
    try:
        with translation.override(friend.ui_language):
            push.notify(
                friend,
                "friends",
                _("%(name)s anbefaler %(title)s")
                % {"name": sender, "title": item.title},
                note or _("Se den på din startside i Lantern Track."),
                reverse("home"),
            )
    except Exception:
        logger.warning("Recommendation push to %s", friend.id, exc_info=True)
    return JsonResponse({"ok": True})


# Lists ---------------------------------------------------------------------------


def _items_titles(user, items):
    """{item id: silo Title} of Items (films and series from TMDB) in the user's Silo."""
    keys = {
        i.id: (i.media_type, str(i.media_id))
        for i in items
        if i.source == "tmdb" and i.media_type in ("movie", "tv")
    }
    found = silo_catalog.find_many(user, keys.values()) if keys else {}
    return {iid: found[key] for iid, key in keys.items() if key in found}


def _item_cards(user, items, ctx=None):
    """Cards for Items, in order: Silo cards, else request cards."""
    ctx = ctx or app_api._context(user)
    titles = _items_titles(user, items)
    cards = {
        c["id"]: c
        for c in app_api._cards_for([t.content_id for t in titles.values()], ctx)
    }
    result = []
    for item in items:
        title = titles.get(item.id)
        card = cards.get(title.content_id) if title is not None else None
        if card is None:
            if item.source != "tmdb" or item.media_type not in ("movie", "tv"):
                continue
            card = request_card(
                {"tmdb_id": item.media_id, "title": item.title, "image": item.image}
            )
            card["id"] = f"request-{item.media_type}-{item.media_id}"
            card["media_type"] = item.media_type
        result.append(card)
    return result


def _smart_items(user, status):
    from app.models import TV, Movie

    items = []
    for model in (Movie, TV):
        items += [
            m.item
            for m in model.objects.filter(user=user, status=status)
            .select_related("item")
            .order_by("-created_at")
        ]
    return items


def ordered_entries(custom_list):
    """A list's entries in the list's order: hand-ordered ones by position, newer ones first."""
    from django.db.models import F

    return custom_list.customlistitem_set.order_by(
        F("position").asc(nulls_first=True), "-date_added", "-id"
    )


def member_json(member, owner=False):
    """A user as the apps draw them next to a list or a friend."""
    from friends import services

    return {
        "username": member.username,
        "name": services.display_name(member),
        "avatar": None,
        "owner": owner,
    }


def _role(user, custom_list):
    if custom_list.owner_id == user.id:
        return "owner"
    if any(member.id == user.id for member in custom_list.collaborators.all()):
        return "collaborator"
    return "viewer"


def _list_json(user, custom_list=None, smart=None, item=None):
    if smart is not None:
        status, name = SMART_LISTS[smart]
        items = _smart_items(user, status)
        found = {
            "id": smart,
            "name": _(name),
            "description": None,
            "smart": True,
            "editable": False,
            "owner": None,
            "count": len(items),
            "posters": [i.image for i in items if i.image][:4],
            "role": "smart",
            "members": [],
            "can_delete": False,
            "can_manage": False,
        }
        if item is not None:
            found["contains"] = any(i.id == item.id for i in items)
        return found
    entries = list(ordered_entries(custom_list).select_related("item")[:4])
    role = _role(user, custom_list)
    collaborators = sorted(
        custom_list.collaborators.all(), key=lambda member: member.username.lower()
    )
    from app import ai_lists

    found = {
        "id": str(custom_list.id),
        "name": custom_list.name,
        "description": custom_list.description or None,
        "smart": False,
        "editable": role in ("owner", "collaborator"),
        "owner": custom_list.owner.username
        if custom_list.owner_id != user.id
        else None,
        "count": custom_list.customlistitem_set.count(),
        "posters": [e.item.image for e in entries if e.item.image][:4],
        "role": role,
        "members": [member_json(custom_list.owner, owner=True)]
        + [member_json(member) for member in collaborators],
        "can_delete": custom_list.user_can_delete(user),
        "can_manage": custom_list.user_can_manage_collaborators(user),
        "show_on_home": bool(getattr(custom_list, "show_on_home", False)),
        "is_ai": bool(getattr(custom_list, "is_ai", False)),
        "ai_prompt": getattr(custom_list, "ai_prompt", "") or None,
        "ai_chips": ai_lists.filter_chips(custom_list.ai_filters or {})
        if getattr(custom_list, "is_ai", False)
        else [],
        "ai_media_type": (custom_list.ai_filters or {}).get("media_type")
        if getattr(custom_list, "is_ai", False)
        else None,
        "ai_last_refreshed": custom_list.ai_last_refreshed.isoformat()
        if getattr(custom_list, "ai_last_refreshed", None)
        else None,
    }
    if item is not None:
        found["contains"] = custom_list.customlistitem_set.filter(item=item).exists()
    return found


def _title_item(title, create=False):
    from app.models import Item
    from friends import services

    if create:
        return services.item_for(title.media_type, str(title.tmdb_id), "tmdb")
    return Item.objects.filter(
        media_type=title.media_type,
        media_id=str(title.tmdb_id),
        source="tmdb",
        season_number__isnull=True,
        episode_number__isnull=True,
    ).first()


@app_api._guarded
@require_http_methods(["GET", "POST"])
def lists_view(request):
    """The user's lists (GET), or a new one (POST {"silo_username", "name", "description"})."""
    from lists.models import CustomList

    if request.method == "POST":
        body = app_api._body(request)
        if body is None:
            return _err("invalid_json", 400)
        user = _user_or_error(request, body)
        if user is None:
            return _err("unknown_user", 404)
        name = str(body.get("name") or "").strip()[:255]
        if not name:
            return _err("bad_value", 400)
        created = CustomList.objects.create(
            owner=user,
            name=name,
            description=str(body.get("description") or "").strip()[:2000],
        )
        return JsonResponse(_list_json(user, created))
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    item = None
    if request.GET.get("contains"):
        title = _title_for(request.GET["contains"])
        item = _title_item(title) if title is not None else None
    own = (
        CustomList.objects.filter(Q(owner=user) | Q(collaborators=user))
        .select_related("owner")
        .prefetch_related("collaborators")
        .distinct()
    )
    found = [_list_json(user, c, item=item) for c in own.order_by("name")]
    found += [_list_json(user, smart=key, item=item) for key in SMART_LISTS]
    if item is None and request.GET.get("contains"):
        for entry in found:
            entry["contains"] = False
    return JsonResponse({"items": found})


@app_api._guarded
@require_POST
def ai_list_create_view(request):
    """Create an AI list from a natural-language prompt and populate up to 30 titles."""
    from app import ai_lists
    from lists.models import CustomList

    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    prompt = str(body.get("prompt") or "").strip()[:400]
    if not prompt:
        return _err("bad_value", 400)
    parsed = ai_lists.parse_prompt(prompt, resolve_seeds=True)
    name = str(body.get("name") or "").strip()[:255] or ai_lists.generate_title(
        parsed, prompt
    )
    show_on_home = bool(body.get("show_on_home", False))
    created = CustomList.objects.create(
        owner=user,
        name=name,
        description=prompt,
        is_ai=True,
        ai_prompt=prompt,
        ai_filters=parsed,
        ai_limit=ai_lists.DEFAULT_LIMIT,
        show_on_home=show_on_home,
    )
    try:
        ai_lists.refresh_ai_list(created, user=user, reparse=False)
    except Exception:
        logger.warning(
            "Initial AI list refresh failed for %s", created.id, exc_info=True
        )
    if show_on_home:
        app_api.react(user)
    return JsonResponse(_list_json(user, created))


@app_api._guarded
@require_POST
def ai_list_refresh_view(request, list_id):
    """Manually refresh an AI list (with short cooldown)."""
    from django.core.cache import cache

    from app import ai_lists

    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    custom_list = _custom_list(user, list_id)
    if custom_list is None:
        return _err("unknown_list", 404)
    if not custom_list.user_can_edit(user):
        return _err("not_editable", 403)
    if not custom_list.is_ai:
        return _err("bad_value", 400)
    cooldown_key = f"ai-list-refresh-cd:{custom_list.id}"
    if not cache.add(cooldown_key, 1, 20):
        return JsonResponse(_list_json(user, custom_list))
    try:
        ai_lists.refresh_ai_list(custom_list, user=user, reparse=False)
    except Exception:
        logger.warning(
            "Manual AI list refresh failed for %s", custom_list.id, exc_info=True
        )
    if custom_list.show_on_home:
        app_api.react(user)
    return JsonResponse(_list_json(user, custom_list))


def _custom_list(user, list_id, read=False):
    """The list if the user is on it; with read, also a friend's list they may look at."""
    from friends import services
    from lists.models import CustomList

    if not str(list_id).isdigit():
        return None
    found = CustomList.objects.filter(id=int(list_id)).first()
    if found is None:
        return None
    if found.user_can_view(user):
        return found
    if read and services.can_see_list(user, found):
        return found
    return None


@app_api._guarded
@require_GET
def list_view(request, list_id):
    """A list's titles as a row: {"id", "kind", "title", "items", "total", "cursor"}."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    try:
        offset = max(int(request.GET.get("offset") or 0), 0)
        limit = min(max(int(request.GET.get("limit") or LIST_PAGE), 1), LIST_MOST)
    except ValueError:
        return _err("bad_cursor", 400)
    if list_id in SMART_LISTS:
        status, name = SMART_LISTS[list_id]
        items = _smart_items(user, status)
        title = _(name)
    else:
        custom_list = _custom_list(user, list_id, read=True)
        if custom_list is None:
            return _err("unknown_list", 404)
        items = [e.item for e in ordered_entries(custom_list).select_related("item")]
        title = custom_list.name
    page = items[offset : offset + limit]
    cards = _item_cards(user, page)
    following_offset = offset + len(page)
    return JsonResponse(
        {
            "id": f"list:{list_id}",
            "kind": "list",
            "title": title,
            "style": "poster",
            "items": cards,
            "total": len(items),
            "cursor": str(following_offset) if following_offset < len(items) else None,
        }
    )


@app_api._guarded
@require_POST
def list_items_view(request, list_id):
    """Add a title to a list or take it off: {"silo_username", "content_id", "add"}."""
    body = app_api._body(request)
    if body is None:
        return _err("invalid_json", 400)
    user = _user_or_error(request, body)
    if user is None:
        return _err("unknown_user", 404)
    if list_id in SMART_LISTS:
        return _err("not_editable", 403)
    custom_list = _custom_list(user, list_id)
    if custom_list is None:
        return _err("unknown_list", 404)
    if not custom_list.user_can_edit(user):
        return _err("not_editable", 403)
    add = body.get("add", True) is not False
    key = content_key(body.get("content_id"))
    if key is None:
        return _err("unknown_title", 404)
    if not add:
        entry = list_entry(custom_list, key)
        if entry is not None:
            entry.delete()
        return JsonResponse({"ok": True})
    from friends import services

    item = services.item_for(key[0], key[1], "tmdb")
    if item is None:
        return _err("tmdb_failed", 502)
    if not custom_list.customlistitem_set.filter(item=item).exists():
        custom_list.add_item(item)
    return JsonResponse({"ok": True})


def content_key(content_id):
    """(media type, TMDB id) of a Silo title or a request card's id ("request-movie-77"), or None."""
    content_id = str(content_id or "")
    if content_id.startswith("request-"):
        media_type, _sep, tmdb_id = content_id.removeprefix("request-").partition("-")
        if media_type in ("movie", "tv") and tmdb_id.isdigit():
            return media_type, tmdb_id
        return None
    title = _title_for(content_id)
    if title is None or not title.tmdb_id:
        return None
    return title.media_type, str(title.tmdb_id)


def list_entry(custom_list, key):
    """The list's entry for (media type, TMDB id), or None."""
    return (
        custom_list.customlistitem_set.filter(
            item__media_type=key[0],
            item__media_id=str(key[1]),
            item__source="tmdb",
            item__season_number__isnull=True,
            item__episode_number__isnull=True,
        )
        .select_related("item")
        .first()
    )


# Calendar ------------------------------------------------------------------------


def _cached_episodes(media_id, season_number):
    """{episode number: TMDB episode} of a season TMDB already gave us, else {}."""
    from app.providers import tmdb

    found, _missing = tmdb.get_cached_seasons(media_id, [season_number])
    season = found.get(f"season/{season_number}") or {}
    return {
        e.get("episode_number"): e
        for e in season.get("episodes") or []
        if e.get("episode_number") is not None
    }


def _silo_episodes(client, user, content_id, season_number):
    """{episode number: Silo content id} of a season of a series in Silo (cached)."""
    from django.core.cache import cache

    from integrations import silo

    key = f"app-calendar-episodes-{user.id}-{content_id}-{season_number}"
    found = cache.get(key)
    if found is None:
        try:
            episodes = client.season_episodes(content_id, season_number)
        except silo.SiloError as error:
            logger.info("Calendar episodes of %s: %s", content_id, error)
            return {}
        found = {
            e.get("episode_number"): str(e.get("content_id") or e.get("id"))
            for e in episodes
            if e.get("episode_number") is not None
            and (e.get("content_id") or e.get("id"))
        }
        cache.set(key, found, CALENDAR_PLAY_SECONDS)
    return found


def _calendar_entry(event, kind, card, episodes, now):
    """One episode or release of the calendar."""
    item = event.item
    aired = event.datetime <= now
    entry = {
        "kind": "episode" if kind == "tv" else "movie",
        "card": card,
        "date": event.datetime.isoformat(),
        "time_known": not event.is_sentinel_time,
        "season": None,
        "episode": None,
        "episode_title": None,
        "episode_type": None,
        "premiere": False,
        "still": None,
        "runtime": card.get("runtime") if kind == "movie" else None,
        "aired": aired,
        "play_id": None,
    }
    if item.media_type != "season":
        return entry
    number = event.content_number
    tmdb = episodes.get(number) or {}
    entry.update(
        {
            "season": item.season_number,
            "episode": number,
            "episode_title": (tmdb.get("name") or "").strip() or None,
            "episode_type": tmdb.get("episode_type") or None,
            "premiere": number == 1,
            "still": f"{TMDB_STILL}{tmdb['still_path']}"
            if tmdb.get("still_path")
            else None,
            "runtime": tmdb.get("runtime") or None,
        }
    )
    return entry


def calendar_days(user, days=CALENDAR_DAYS, days_back=0):
    """[{"date", "items": [card], "entries": [entry]}] of what the user tracks, by day.

    ``items`` keeps one card per title and day (older apps draw it as a
    row); ``entries`` are the episodes and releases themselves.
    """
    from events.models import Event
    from integrations import silo

    today = timezone.localdate()
    now = timezone.now()
    first = today - timedelta(days=days_back)
    events = Event.objects.get_user_events(user, first, today + timedelta(days=days))
    wanted = []
    for event in events:
        item = event.item
        if not event.datetime or item.source != "tmdb" or event.is_max_datetime:
            continue
        # Without days back: what aired more than 12 hours ago is gone
        if not days_back and event.datetime < now - timedelta(hours=12):
            continue
        kind = "tv" if item.media_type in ("season", "tv") else item.media_type
        if kind not in ("movie", "tv"):
            continue
        wanted.append((event, kind, str(item.media_id)))
    in_silo = silo_catalog.find_many(user, {(k, m) for _e, k, m in wanted})
    ctx = app_api._context(user)
    cards = {
        c["id"]: c
        for c in app_api._cards_for([t.content_id for t in in_silo.values()], ctx)
    }
    client = None
    if any(e.datetime <= now and (k, m) in in_silo for e, k, m in wanted):
        client = silo.client_for(user)
    seasons = {}
    by_day, entries_by_day = {}, {}
    shown = set()
    for event, kind, media_id in wanted:
        title = in_silo.get((kind, media_id))
        base = cards.get(title.content_id) if title is not None else None
        if base is None:
            base = request_card(
                {
                    "tmdb_id": media_id,
                    "title": event.item.title,
                    "image": event.item.image,
                }
            )
            base["id"] = f"request-{kind}-{media_id}"
            base["media_type"] = kind
        day = timezone.localtime(event.datetime).date().isoformat()
        card = {**base, "date": event.datetime.isoformat()}
        episodes = {}
        if event.item.media_type == "season":
            card["season"] = event.item.season_number
            card["episode"] = event.content_number
            key = (media_id, event.item.season_number)
            if key not in seasons:
                seasons[key] = _cached_episodes(media_id, event.item.season_number)
            episodes = seasons[key]
        entry = _calendar_entry(event, kind, base, episodes, now)
        if entry["aired"] and title is not None:
            if kind == "movie":
                entry["play_id"] = title.content_id
            elif client is not None and entry["episode"] is not None:
                entry["play_id"] = _silo_episodes(
                    client, user, title.content_id, entry["season"]
                ).get(entry["episode"])
        entries_by_day.setdefault(day, []).append(entry)
        if (day, base["id"]) in shown:
            continue
        shown.add((day, base["id"]))
        by_day.setdefault(day, []).append(card)
    return [
        {"date": day, "items": by_day.get(day, []), "entries": entries}
        for day, entries in sorted(entries_by_day.items())
    ]


@app_api._guarded
@require_GET
def calendar_view(request):
    """Episodes and releases of what the user tracks, by day."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    try:
        days = min(
            max(int(request.GET.get("days") or CALENDAR_DAYS), 1), CALENDAR_MOST_DAYS
        )
        days_back = min(
            max(int(request.GET.get("days_back") or 0), 0), CALENDAR_MOST_DAYS_BACK
        )
    except ValueError:
        return _err("bad_value", 400)
    return JsonResponse({"days": calendar_days(user, days, days_back)})


# Overrask mig --------------------------------------------------------------------


SURPRISE_POOL = 25


@app_api._guarded
@require_GET
def surprise_view(request):
    """One title picked for the user, a little differently each time."""
    from app import discover, taste_model

    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    media_type = request.GET.get("type")
    if media_type not in ("movie", "tv"):
        media_type = None
    try:
        most = int(request.GET.get("max_minutes") or 0)
    except ValueError:
        return _err("bad_value", 400)
    ids = taste_model.rotation(user, media_type, SURPRISE_POOL * 4)
    titles = silo_catalog.get_many(ids)
    ctx = app_api._context(user)
    hidden = app_api._hidden(user)
    pool = [
        titles[c]
        for c in ids
        if c in titles
        and c not in hidden
        and (not most or (titles[c].runtime and titles[c].runtime <= most))
        and (titles[c].media_type, titles[c].tmdb_id) not in ctx.seen
    ][:SURPRISE_POOL]
    if not pool:
        return _err("nothing", 404)
    scored_cards = discover.cards(pool, ctx)
    weights = [(max(getattr(c, "match", 50) or 50, 41) - 40) ** 2 for c in scored_cards]
    card = random.choices(scored_cards, weights=weights, k=1)[0]
    found = app_api.card_json(card.title, card, ctx)
    return JsonResponse({"card": found, "reason": found.get("because")})


# Universal search ----------------------------------------------------------------

PEOPLE_SHOWN = 10
COLLECTIONS_SHOWN = 6
GENRES_SHOWN = 6
PERSON_TITLES_SHOWN = 20
SEARCH_ALIKE = 0.88
STRONG_PERSON = 0.93
FOLDS = (("æ", "ae"), ("ø", "oe"), ("å", "aa"), ("ä", "ae"), ("ö", "oe"))


def fold(text):
    """Lower case, æ/ø/å written out ("ae", "oe", "aa") and accents gone: how names are compared."""
    import unicodedata

    text = " ".join(str(text or "").lower().split())
    for letter, written in FOLDS:
        text = text.replace(letter, written)
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def fold_sql(expression):
    """fold() in DuckDB."""
    sql = f"lower({expression})"
    for letter, written in FOLDS:
        sql = f"replace({sql}, '{letter}', '{written}')"
    return f"strip_accents({sql})"


def search_people(user, query, limit=PEOPLE_SHOWN):
    """[{"tmdb_id", "name", "count", "score"}] of people in the user's catalog by name, best first."""
    from integrations import catalog_store, search_index

    q = fold(query)
    if len(q) < 3 or not silo_catalog.has_index(user):
        return []
    snap = search_index.get_snapshot(user)
    if snap is not None:
        return snap.search_people(query, limit=limit)
    store = catalog_store.get(user)
    if store is None:
        return []
    name = fold_sql("p.name")
    fast_sql = f"""
        SELECT p.person, any_value(p.name), count(DISTINCT p.idx) AS n,
               max(CASE WHEN {name} = $q THEN 1.0
                        WHEN starts_with({name}, $q) OR contains({name}, ' ' || $q) THEN 0.97
                        ELSE 0.94 END) AS score
        FROM c.title_people p JOIN c.titles t ON t.idx = p.idx
        WHERE {silo_catalog.VISIBLE_SQL}
          AND contains({name}, $q)
        GROUP BY p.person
        ORDER BY score DESC, n DESC, p.person LIMIT {int(limit)}
    """
    rows = store.rows(fast_sql, {"q": q, "user_id": user.id})
    # Short-circuit expensive full-join jaro_winkler_similarity scan when Phase 1 already matched.
    if not rows and len(q) >= 4:
        fuzzy_sql = f"""
            SELECT p.person, any_value(p.name), count(DISTINCT p.idx) AS n,
                   max(jaro_winkler_similarity({name}, $q)) AS score
            FROM c.title_people p JOIN c.titles t ON t.idx = p.idx
            WHERE {silo_catalog.VISIBLE_SQL}
              AND jaro_winkler_similarity({name}, $q) >= {SEARCH_ALIKE}
            GROUP BY p.person
            ORDER BY score DESC, n DESC, p.person LIMIT {int(limit)}
        """
        rows = store.rows(fuzzy_sql, {"q": q, "user_id": user.id})
    return [
        {"tmdb_id": str(r[0]), "name": r[1], "count": int(r[2]), "score": float(r[3])}
        for r in rows
    ]


def search_collections(user, query, limit=COLLECTIONS_SHOWN):
    """[{"id", "name", "count", "poster", "backdrop"}] of film series in the user's Silo by name."""
    from integrations import catalog_store, search_index

    q = fold(query)
    if len(q) < 3 or not silo_catalog.has_index(user):
        return []
    snap = search_index.get_snapshot(user)
    if snap is not None:
        return snap.search_collections(query, limit=limit)
    store = catalog_store.get(user)
    if store is None:
        return []
    name = fold_sql("t.collection_name")
    base_select = (
        "SELECT t.collection_id, any_value(t.collection_name), count(*) AS n, "
        "arg_min(t.image, coalesce(t.year, 9999)), arg_min(t.backdrop, coalesce(t.year, 9999)) "
        f"FROM c.titles t WHERE {silo_catalog.VISIBLE_SQL} AND t.collection_id <> '' "
    )
    fast_sql = (
        f"{base_select} AND contains({name}, $q) "
        f"GROUP BY t.collection_id ORDER BY max(CASE WHEN starts_with({name}, $q) THEN 1 ELSE 0 END) DESC, n DESC LIMIT {int(limit)}"
    )
    rows = store.rows(fast_sql, {"q": q, "user_id": user.id})
    if not rows and len(q) >= 4:
        fuzzy_sql = (
            f"{base_select} AND jaro_winkler_similarity({name}, $q) >= {SEARCH_ALIKE} "
            f"GROUP BY t.collection_id ORDER BY n DESC LIMIT {int(limit)}"
        )
        rows = store.rows(fuzzy_sql, {"q": q, "user_id": user.id})
    return [
        {
            "id": str(r[0]),
            "name": r[1],
            "count": int(r[2]),
            "poster": r[3] or None,
            "backdrop": r[4] or None,
        }
        for r in rows
    ]


def search_genres(user, query, limit=GENRES_SHOWN):
    """[{"name", "type", "count", "backdrop", "color"}] of the user's genres by name."""
    from integrations import app_catalog

    q = fold(query)
    if len(q) < 3:
        return []
    found = []
    for media_type in app_catalog.TYPES:
        try:
            genres = app_catalog.genres(user, media_type)
        except Exception:
            logger.warning("Genres for search", exc_info=True)
            continue
        found += [
            {**g, "type": media_type}
            for g in genres
            if fold(g["name"]).startswith(q) or q in fold(g["name"])
        ]
    found.sort(key=lambda g: (not fold(g["name"]).startswith(q), -g["count"]))
    return found[:limit]


_PHOTO_CACHE_PREFIX = "app-more:person-photos:v1:"
_photo_warming: set[str] = set()
_photo_warm_lock = __import__("threading").Lock()
_photo_executor = __import__("concurrent.futures").futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="hyg-person-photos"
)


def _photos_cached(query):
    """Return cached {tmdb person id: photo} immediately; warm missing ones in background."""
    from django.core.cache import cache

    q = fold(query)
    if not q:
        return {}
    key = f"{_PHOTO_CACHE_PREFIX}{q}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    with _photo_warm_lock:
        if q in _photo_warming:
            return {}
        _photo_warming.add(q)

    def _warm():
        try:
            found = _photos(query)
            cache.set(key, found, 6 * 3600 if found else 600)
        finally:
            with _photo_warm_lock:
                _photo_warming.discard(q)

    _photo_executor.submit(_warm)
    return {}


def _photos(query):
    """{tmdb person id: photo} from TMDB's person search (kept a while by app.people)."""
    from app import people

    try:
        return {
            p["id"]: p["image"] for p in people.search_people(query) if p.get("image")
        }
    except Exception:  # noqa: BLE001 - photos are a nicety
        return {}


def search_sections(user, query, titles, ctx):
    """What search adds to its titles: top, people, person_titles, collections, genres."""
    found = {
        "top": None,
        "people": [],
        "person_titles": None,
        "collections": [],
        "genres": [],
    }
    try:
        people_found = search_people(user, query)
    except Exception:
        logger.warning("People search for %s", user.id, exc_info=True)
        people_found = []
    # Never block search response waiting up to 1.5s for TMDB person photos.
    photos = _photos_cached(query) if people_found else {}
    for name, make in (
        ("collections", search_collections),
        ("genres", search_genres),
    ):
        try:
            found[name] = make(user, query)
        except Exception:
            logger.warning("%s search for %s", name, user.id, exc_info=True)
    found["people"] = [{**p, "photo": photos.get(p["tmdb_id"])} for p in people_found]
    q = fold(query)
    title_exact = any(
        fold(c.get("title")) == q or fold(c.get("original_title")) == q
        for c in titles[:3]
    )
    best = found["people"][0] if found["people"] else None
    strong = (
        best is not None
        and best["score"] >= STRONG_PERSON
        and (
            len(found["people"]) == 1
            or found["people"][1]["score"] < best["score"]
            or best["count"] >= found["people"][1]["count"]
        )
    )
    if strong and not title_exact:
        found["top"] = {"kind": "person", "person": best}
        made = silo_catalog.by_person(user, best["tmdb_id"])[:PERSON_TITLES_SHOWN]
        if made:
            found["person_titles"] = {
                "tmdb_id": best["tmdb_id"],
                "name": best["name"],
                "title": _("Film med %(name)s") % {"name": best["name"]},
                "items": app_api._cards_for([t.content_id for t in made], ctx),
            }
    elif titles:
        found["top"] = {"kind": "title", "card": titles[0]}
    elif best is not None:
        found["top"] = {"kind": "person", "person": best}
    return found


# Brands --------------------------------------------------------------------------

BRAND_ROW_SIZE = 30
BRAND_TITLES = 400
BRAND_GENRE_ROWS = 4
BRANDS_SHOWN = 20
BRANDS_LEAST = 3  # titles a brand needs for the "Netværk og studier" row


def _brand_where():
    return f"t.idx IN (SELECT idx FROM c.title_brands WHERE brand = $brand) AND {silo_catalog.VISIBLE_SQL}"


def _store(user):
    from integrations import catalog_store

    if not silo_catalog.has_index(user):
        return None
    store = catalog_store.get(user)
    if store is None or not store.has_table("title_brands"):
        return None
    return store


def brands(user, media_type, limit=BRANDS_SHOWN):
    """[{"id", "kind", "name", "logo", "count"}] of the brands of the user's films or series."""
    store = _store(user)
    if store is None:
        return []
    # For TV, include both networks and production studios (previously dropped company- brands).
    type_filter = (
        "starts_with(b.brand, 'company-')"
        if media_type == "movie"
        else "(starts_with(b.brand, 'network-') OR starts_with(b.brand, 'company-'))"
    )
    rows = store.rows(
        f"""
        SELECT b.brand, any_value(b.name), max(b.logo), count(DISTINCT b.idx) AS n
        FROM c.title_brands b JOIN c.titles t ON t.idx = b.idx
        WHERE t.media_type = $type AND {type_filter} AND {silo_catalog.VISIBLE_SQL}
        GROUP BY b.brand HAVING count(DISTINCT b.idx) >= {BRANDS_LEAST}
        ORDER BY (max(b.logo) <> '') DESC, n DESC LIMIT {int(limit)}
        """,
        {"type": media_type, "user_id": user.id},
    )
    return [
        {
            "id": r[0],
            "kind": r[0].partition("-")[0],
            "name": r[1],
            "logo": r[2] or None,
            "count": int(r[3]),
        }
        for r in rows
    ]


def brand_row(user, media_type):
    """The Film / Serier pages' "Netværk og studier" row, or None."""
    from integrations import silo_collections

    found = brands(user, media_type)
    # As many as any row needs, or a kept page would leave it out (app_api._shown)
    if len(found) < silo_collections.MIN_ITEMS:
        return None
    return {
        "id": "brands",
        "kind": "brands",
        "title": _("Netværk og studier") if media_type == "tv" else _("Studier"),
        "style": "logo",
        "items": [
            {
                "id": b["id"],
                "media_type": "brand",
                "title": b["name"],
                "logo": b["logo"],
                "count": b["count"],
                "type": media_type,
            }
            for b in found
        ],
        "lifetime_seconds": 24 * 3600,
    }


def brand_full_row(user, row_id):
    """One row of a brand's page with up to app_api.FULL_ITEMS cards ("brand:<id>:popular"), or None."""
    brand_id = row_id.split(":")[1] if row_id.count(":") >= 2 else ""
    if not _brand_id_ok(brand_id):
        return None
    found = brand_page(user, brand_id, size=app_api.FULL_ITEMS)
    row = next((r for r in (found or {}).get("rows", ()) if r["id"] == row_id), None)
    if row is None:
        return None
    return {**row, "total": len(row["items"])}


def brand_page(user, brand_id, size=BRAND_ROW_SIZE):
    """A brand's page (see the module's docstring), or None when the user has none of its titles."""
    from app import discover
    from integrations import app_catalog

    store = _store(user)
    if store is None:
        return None
    info = store.rows(
        "SELECT any_value(name), max(logo) FROM c.title_brands WHERE brand = $brand",
        {"brand": brand_id},
    )
    if not info or info[0][0] is None:
        return None
    total_row = store.rows(
        f"""
        SELECT count(DISTINCT t.idx)
        FROM c.title_brands b JOIN c.titles t ON t.idx = b.idx
        WHERE b.brand = $brand AND {silo_catalog.VISIBLE_SQL}
        """,
        {"brand": brand_id, "user_id": user.id},
    )
    true_total = (
        int(total_row[0][0]) if total_row and total_row[0][0] is not None else 0
    )
    titles = store.titles(
        _brand_where(),
        {"brand": brand_id, "user_id": user.id},
        f"ORDER BY t.popularity DESC NULLS LAST, t.content_id LIMIT {max(BRAND_TITLES, size)}",
    )
    if not titles:
        return None
    ctx = app_api._context(user)
    hidden = app_api._hidden(user)
    titles = [t for t in titles if t.content_id not in hidden]
    if not titles:
        return None
    true_total = max(true_total, len(titles))

    # Studio user stats: seen count and personal average rating.
    seen_titles = [t for t in titles if (t.media_type, str(t.tmdb_id)) in ctx.seen]
    seen_count = len(seen_titles)
    rated_scores = [
        float(ctx.scores[(t.media_type, str(t.tmdb_id))])
        for t in titles
        if (t.media_type, str(t.tmdb_id)) in ctx.scores
        and ctx.scores[(t.media_type, str(t.tmdb_id))]
    ]
    avg_rating = (
        round(sum(rated_scores) / len(rated_scores), 1) if rated_scores else None
    )

    # Build franchise/collection refs (1-click cards straight to each Collection page).
    by_col = {}
    for t in titles:
        cid = getattr(t, "collection_id", None)
        if not cid:
            continue
        col_key = str(cid)
        if col_key not in by_col:
            by_col[col_key] = {
                "id": col_key,
                "name": getattr(t, "collection_name", None) or "",
                "titles": [],
            }
        by_col[col_key]["titles"].append(t)
    collections = []
    for col in sorted(
        (c for c in by_col.values() if len(c["titles"]) >= 2),
        key=lambda c: (-len(c["titles"]), c["name"]),
    )[:12]:
        col_titles = sorted(col["titles"], key=lambda t: t.year or 9999)
        backdrop = next(
            (
                getattr(t, "backdrop", None)
                for t in col_titles
                if getattr(t, "backdrop", None)
            ),
            None,
        )
        poster = next(
            (
                getattr(t, "image", None) or getattr(t, "poster", None)
                for t in col_titles
                if getattr(t, "image", None) or getattr(t, "poster", None)
            ),
            None,
        )
        seen_in_col = sum(
            1 for t in col_titles if (t.media_type, str(t.tmdb_id)) in ctx.seen
        )
        collections.append(
            {
                "id": col["id"],
                "name": col["name"],
                "total": len(col_titles),
                "seen": seen_in_col,
                "poster": poster or None,
                "backdrop": backdrop or None,
            }
        )

    newest = sorted(
        titles,
        key=lambda t: (t.added_at is not None, t.added_at or 0, t.year or 0),
        reverse=True,
    )
    best_rated = sorted(
        titles,
        key=lambda t: (
            float(getattr(t, "rating", 0) or 0),
            float(getattr(t, "popularity", 0) or 0),
        ),
        reverse=True,
    )
    unwatched_gems = [
        t for t in best_rated if (t.media_type, str(t.tmdb_id)) not in ctx.seen
    ]

    row_specs = [
        ("popular", "brand_popular", _("Populært"), titles, "poster"),
        ("new", "brand_new", _("Nyeste"), newest, "landscape"),
    ]
    if len(best_rated) >= 4:
        row_specs.append(
            ("best", "brand_best", _("Bedst bedømt"), best_rated, "poster")
        )
    if len(unwatched_gems) >= 4 and len(unwatched_gems) < len(titles):
        row_specs.append(
            (
                "unwatched",
                "brand_unwatched",
                _("Usete perler"),
                unwatched_gems,
                "poster",
            )
        )

    counts = {}
    for t in titles:
        for name in app_catalog.card_genres(t.genres)[:2]:
            counts[name] = counts.get(name, 0) + 1
    for name, count in sorted(counts.items(), key=lambda kv: -kv[1])[:BRAND_GENRE_ROWS]:
        if count < 4:
            break
        picked = [t for t in titles if name in app_catalog.card_genres(t.genres)]
        slug = name.lower().replace(" ", "-")
        row_specs.append((f"genre:{slug}", "brand_genre", name, picked, "poster"))

    # Only build cards for items actually displayed in the rows instead of all 400 titles.
    needed = {}
    for _rid, _kind, _title, picked, _style in row_specs:
        for t in picked[:size]:
            needed.setdefault(t.content_id, t)
    cards = {c.title.content_id: c for c in discover.cards(list(needed.values()), ctx)}

    rows = []
    for rid, kind, title, picked, style in row_specs:
        items = [
            app_api.card_json(t, cards.get(t.content_id), ctx) for t in picked[:size]
        ]
        if items:
            rows.append(
                {
                    "id": f"brand:{brand_id}:{rid}",
                    "kind": kind,
                    "title": title,
                    "style": style,
                    "items": items,
                    "total": len(picked),
                }
            )

    first = titles[0]
    country = None
    for entry in brands_raw(first.content_id):
        if entry[0] == brand_id and len(entry) > 3:
            country = entry[3] or None
    return {
        "brand": {
            "id": brand_id,
            "kind": brand_id.partition("-")[0],
            "name": info[0][0],
            "logo": info[0][1] or None,
            "country": country,
            "count": true_total,
            "backdrop": next((t.backdrop for t in titles if t.backdrop), None),
        },
        "seen_count": seen_count,
        "avg_rating": avg_rating,
        "collections": collections,
        "rows": rows,
    }


def brands_raw(content_id):
    from users.models import SiloTitle

    return (
        SiloTitle.objects.filter(content_id=content_id)
        .values_list("brands", flat=True)
        .first()
    ) or []


def _brand_id_ok(brand_id):
    kind, _sep, number = str(brand_id).partition("-")
    return kind in ("company", "network") and number.isdigit()


@app_api._guarded
@require_GET
def brand_view(request, brand_id):
    """A studio's or network's page."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    if not _brand_id_ok(brand_id):
        return _err("unknown_brand", 404)
    found = brand_page(user, brand_id)
    if found is None:
        return _err("unknown_brand", 404)
    return JsonResponse(found)


@app_api._guarded
@require_GET
def brands_view(request):
    """The brands of the user's films or series, most titles first."""
    user = app_api._user(request)
    if user is None:
        return _err("unknown_user", 404)
    media_type = request.GET.get("type") or "movie"
    if media_type not in ("movie", "tv"):
        return _err("unknown_type", 404)
    return JsonResponse({"type": media_type, "brands": brands(user, media_type)})
