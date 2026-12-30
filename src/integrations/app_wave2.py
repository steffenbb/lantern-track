"""The apps' wave 2 rows and the rules around them (integrations.app_api's pages).

Rows only the apps show, beside silo_collections.HOME_ROWS and
app_rows.APP_ROWS. Each maker gives ``(title, [content id], {content id:
discover.Card}, extra)`` as app_rows.app_row does, or a whole row dict, or
None when it has nothing now. ``extra`` may hold ``reason`` ({"kind",
"text", "key"}), ``subtitle``, ``seed`` (a card), ``person``, ``style``,
``action``, ``callout`` (one text on every card) and ``_because`` ({content
id: text}: a card's own line).

Time: rows that depend on the hour use Danish dayparts (daypart()):
morning 06-12, day 12-17, early evening 17-20, prime 20-23, late 23-06,
worked out for the time the page will be shown (a page built ahead of its
window, taste_model.building_for, uses the window's start).
"""

import datetime
import logging
import random

from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from integrations import silo_catalog

logger = logging.getLogger(__name__)

MORNING, DAY, EARLY, PRIME, LATE = "morning", "day", "early", "prime", "late"
EVENING = (EARLY, PRIME)
TASTE_KNOWN = 5  # taste signals before match and "til dig" are shown

# The apps' home rows of this wave, in the order they are worked out
HOME_ROWS = (
    "new_episodes",
    "finish_season",
    "tonight",
    "just_watched",
    "stopped_film",
    "taste_test",
    "moods",
    "from_list",
    "friend_five",
    "directors_loved",
    "actor_deep",
    "collection_next",
    "critics",
    "divided",
    "new_this_week",
    "docs_love",
    "genre_now",
    "long_waiting",
    "danish_favourites",
    "followed_people",
)
MOVIE_ROWS = (
    "movie.critics",
    "movie.collection_next",
    "movie.stopped_film",
    "movie.moods",
    "movie.divided",
    "movie.friend_five",
    "movie.trailers",
    "movie.followed_people",
)
TV_ROWS = (
    "tv.new_episodes",
    "tv.finish_season",
    "tv.moods",
    "tv.critics",
    "tv.divided",
    "tv.friend_five",
    "tv.trailers",
    "tv.followed_people",
)
NEW_ROWS = ("trailers",)
KINDS = tuple(
    dict.fromkeys(
        r.rpartition(".")[2] for r in (*HOME_ROWS, *MOVIE_ROWS, *TV_ROWS, *NEW_ROWS)
    )
)
STYLES = {
    "new_episodes": "landscape",
    "finish_season": "continue",
    "tonight": "spotlight",
    "just_watched": "because",
    "stopped_film": "continue",
    "taste_test": "poster",
    "moods": "mood",
    "from_list": "poster",
    "friend_five": "friends",
    "directors_loved": "poster",
    "actor_deep": "poster",
    "collection_next": "collection",
    "critics": "spotlight",
    "divided": "landscape",
    "new_this_week": "landscape",
    "docs_love": "poster",
    "genre_now": "poster",
    "long_waiting": "poster",
    "danish_favourites": "landscape",
    "followed_people": "people",
    "trailers": "trailers",
}
# Rows that show even for one card (a prompt or a spotlight)
ONE_IS_ENOUGH = (
    "new_episodes",
    "finish_season",
    "tonight",
    "stopped_film",
    "collection_next",
    "moods",
    "followed_people",
)
LIFETIME_HOURS = {
    "new_episodes": 3,
    "finish_season": 3,
    "tonight": 3,
    "just_watched": 3,
    "stopped_film": 3,
    "moods": 3,
    "taste_test": 3,
    "trailers": 12,
    "followed_people": 12,
}

JUST_DAYS = 2  # "Fordi du lige så X": finished this lately
FINISH_LEFT = 3  # "Gør sæsonen færdig": this many episodes left at most ...
FINISH_DAYS = 14  # ... and watched this lately
STOPPED_FROM, STOPPED_TO = 0.10, 0.80  # a film stopped between these shares ...
STOPPED_DAYS = (1, 21)  # ... this many days ago
STOPPED_SECONDS = 30 * 60
FRIEND_FIVE = 9  # a friend's score this high is "5 stjerner"
DIRECTORS_LOVED = 6  # directors of the user's best liked titles
CRITICS_MIN, CRITICS_MATCH = 90, 60
DIVIDED_GAP, DIVIDED_MATCH = 25, 55
NEW_WEEK_DAYS, NEW_WEEK_MATCH = 7, 55
GEM_VOTES_SHOWN = 2000  # "kun N stemmer" on hidden gems below this many
WAITING_DAYS = 90  # on the watchlist this long: "Har ventet længe"
ACTOR_DEEP_MIN = 8
TONIGHT_MATCH = 65
MOODS = (
    ("hyggeligt", gettext_noop("Noget hyggeligt"), "noget hyggeligt"),
    ("sjovt", gettext_noop("Noget sjovt"), "noget sjovt"),
    ("spaendende", gettext_noop("Noget spændende"), "noget spændende"),
    ("roerende", gettext_noop("Noget rørende"), "noget rørende"),
    ("tankevaekkende", gettext_noop("Noget tankevækkende"), "noget tankevækkende"),
    ("kort", gettext_noop("Noget kort"), "noget kort"),
    ("familie", gettext_noop("For hele familien"), "noget for hele familien"),
    ("uhyggeligt", gettext_noop("Noget uhyggeligt"), "noget uhyggeligt"),
)
PRIZES = (
    (
        ("oscar winner", "academy award winner", "oscar (award)", "academy award"),
        gettext_noop("Vandt en Oscar"),
    ),
    (("palme d'or",), gettext_noop("Vandt Guldpalmen")),
    (("golden lion",), gettext_noop("Vandt Guldløven")),
    (("golden bear",), gettext_noop("Vandt Guldbjørnen")),
    (("golden globe winner",), gettext_noop("Vandt en Golden Globe")),
    (("bafta winner",), gettext_noop("Vandt en BAFTA")),
    (("cannes film festival",), gettext_noop("Vist i Cannes")),
)


# Time --------------------------------------------------------------------------------


def local_now(now=None):
    """Danish local time the page is for: now, or the start of the window being built."""
    from app import taste_model

    building = taste_model._BUILDING_FOR.get()
    return timezone.localtime(now or building or timezone.now())


def daypart(now=None):
    """(daypart, weekday 0-6) in Danish time; the late part belongs to the day it started."""
    local = local_now(now)
    hour = local.hour
    if hour < 6:
        return LATE, (local - datetime.timedelta(days=1)).weekday()
    if hour < 12:
        return MORNING, local.weekday()
    if hour < 17:
        return DAY, local.weekday()
    if hour < 20:
        return EARLY, local.weekday()
    if hour < 23:
        return PRIME, local.weekday()
    return LATE, local.weekday()


WEEKDAY_NAMES = (
    gettext_noop("mandag"),
    gettext_noop("tirsdag"),
    gettext_noop("onsdag"),
    gettext_noop("torsdag"),
    gettext_noop("fredag"),
    gettext_noop("lørdag"),
    gettext_noop("søndag"),
)


def occasion_title(name, ctx=None, now=None):
    """The evening row's title in the apps, for the daypart: "Udvalgt til din fredag" ..."""
    part, weekday = daypart(now)
    family = (
        ctx is not None
        and max(
            (ctx.genres or {}).get("family", 0), (ctx.genres or {}).get("animation", 0)
        )
        > 0.2
    )
    if weekday == 4 and part == EARLY and family:
        return _("Fredag aften med familien")
    if weekday == 6 and part == DAY:
        return _("Til en stille søndag")
    if weekday == 6 and part in EVENING:
        return _("Søndagsfilm")
    if part in EVENING and weekday in (4, 5):
        return _("Udvalgt til din %(day)s") % {"day": _(WEEKDAY_NAMES[weekday])}
    return name


def occasion_reason(now=None):
    part, weekday = daypart(now)
    day = _(WEEKDAY_NAMES[weekday])
    texts = {
        MORNING: _("Udvalgt til din %(day)smorgen"),
        DAY: _("Udvalgt til din %(day)seftermiddag"),
        EARLY: _("Udvalgt til din %(day)saften"),
        PRIME: _("Udvalgt til din %(day)saften"),
        LATE: _("Til sent om aftenen"),
    }
    return texts[part] % {"day": day}


def comfort_time(now=None):
    """Sundays, December and late at night: "Gensyn med favoritter"."""
    part, weekday = daypart(now)
    return weekday == 6 or part == LATE or local_now(now).month == 12


def short_evening(now=None):
    """Sunday to Thursday, 18-22: "Kort til i aften"."""
    local = local_now(now)
    return local.weekday() in (6, 0, 1, 2, 3) and 18 <= local.hour < 22


def weekend(now=None):
    return local_now(now).weekday() in (4, 5, 6)


# Taste -------------------------------------------------------------------------------


def taste_signals(ctx):
    """How much is known of the user's taste: liked and disliked titles and ratings."""
    return max(
        len(getattr(ctx, "signals", None) or ()),
        len(getattr(ctx, "scores", None) or {}),
    )


def taste_known(ctx):
    return taste_signals(ctx) >= TASTE_KNOWN


def plain_name(name):
    """A row name without "til dig" (before the user's taste is known)."""
    text = str(name)
    lowered = text.casefold()
    plain = {
        "til dig": _("Populært i Silo"),
        "film til dig": _("Populære film"),
        "serier til dig": _("Populære serier"),
        "for you": _("Populært i Silo"),
    }
    if lowered in plain:
        return str(plain[lowered])
    for ending in (" til dig", " for you"):
        if lowered.endswith(ending):
            return text[: -len(ending)]
    return text.replace(", udvalgt til dig", "")


# Helpers -----------------------------------------------------------------------------


def _scored(user, ctx, where, params=None, order="s.exact DESC", size=30):
    from app import discover

    found = discover.scored_titles(
        user, ctx, where, params or {}, order=order, limit=size
    )
    known = {
        c.title.content_id: c
        for c in discover.cards(
            [t for t, _m in found], ctx, known={t.content_id: m for t, m in found}
        )
    }
    return [t for t, _m in found], known


def _genitive(name):
    return f"{name}'" if name[-1:].lower() in ("s", "x", "z") else f"{name}s"


def _day_rng(user, what):
    return random.Random(f"{user.id}|{what}|{local_now().date().isoformat()}")


def _has_columns(*columns):
    from integrations import catalog_store

    store = catalog_store.get()
    if store is None:
        return False
    try:
        return all(store.has_column("titles", c) for c in columns)
    except Exception:  # noqa: BLE001 - an older catalog file
        return False


def prize(title):
    """The prize a title won, in words ("Vandt en Oscar"), or None."""
    words = {k.lower() for k in (title.keywords or ())}
    for keys, text in PRIZES:
        if words & set(keys):
            return _(text)
    return None


def seen_count(user, ctx, where, params=None):
    """How many titles the user saw that match where (for a row's evidence line)."""
    from app import discover

    try:
        return discover.scored_count(user, ctx, f"s.seen AND ({where})", params or {})
    except Exception:
        logger.info("Seen count for %s", user.id, exc_info=True)
        return 0


# Rows --------------------------------------------------------------------------------


def new_episodes(user, ctx, scope=None):
    """ "Nye afsnit af dine serier": the series with an unwatched next episode in Silo."""
    from integrations import app_new

    row = app_new.new_episodes(user, ctx)
    if row is None:
        return None
    left = _finishing(user)
    items = [c for c in row["items"] if c["id"] not in left] or row["items"]
    return {
        **row,
        "id": f"{scope}.new_episodes" if scope else "new_episodes",
        "kind": "new_episodes",
        "title": _("Nye afsnit af dine serier"),
        "items": [{**c, "unplayed": c.get("unplayed")} for c in items],
        "reason": {
            "kind": "new_episodes",
            "text": _("Der er kommet nye afsnit af serier, du følger"),
        },
        "lifetime_seconds": LIFETIME_HOURS["new_episodes"] * 3600,
    }


def _finishing(user):
    """{content id: episodes left} of series with FINISH_LEFT or fewer left, watched lately."""
    from app.models import Episode
    from integrations import silo_home

    cards = [
        c
        for c in silo_home.new_episodes(user)
        if c.get("content_id") and 0 < (c.get("unplayed") or 0) <= FINISH_LEFT
    ]
    if not cards:
        return {}
    since = timezone.now() - datetime.timedelta(days=FINISH_DAYS)
    recent = set(
        Episode.objects.filter(
            related_season__user=user,
            end_date__gte=since,
            related_season__related_tv__item__media_id__in=[
                str(c.get("tmdb_id")) for c in cards
            ],
        ).values_list("related_season__related_tv__item__media_id", flat=True)
    )
    return {
        c["content_id"]: c["unplayed"] for c in cards if str(c.get("tmdb_id")) in recent
    }


def finish_season(user, _ctx):
    left = _finishing(user)
    if not left:
        return None
    because = {
        cid: (
            _("Kun ét afsnit tilbage")
            if n == 1
            else _("Kun %(n)s afsnit tilbage") % {"n": n}
        )
        for cid, n in left.items()
    }
    return (
        _("Gør sæsonen færdig"),
        list(left),
        {},
        {
            "reason": {
                "kind": "finish_season",
                "text": _("Du er næsten færdig med dem"),
            },
            "_because": because,
            "_facts": {cid: {"unplayed": n} for cid, n in left.items()},
        },
    )


def tonight(user, ctx):
    """ "I aften: <titel>": one strong pick for the evening (17-23), then a few more."""
    from app import discover, discover_more

    part, _weekday = daypart()
    if part not in EVENING or not taste_known(ctx):
        return None
    lift, params, _label = discover.moment(ctx, local_now())
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND NOT s.planned AND t.backdrop <> '' AND coalesce(t.vote_count, 0) >= 200 "
        f"AND s.match >= {TONIGHT_MATCH}",
        params,
        order=f"s.exact + 100 * ({lift}) DESC, t.popularity DESC",
        size=15,
    )
    if not titles:
        return None
    rng = _day_rng(user, "tonight")
    lead = rng.choice(titles[:5])
    rest = [t for t in titles if t.content_id != lead.content_id][:4]
    extra = {
        "reason": {
            "kind": "tonight",
            "text": _("Vores bud på i aften, ud fra din smag"),
            "key": lead.content_id,
        }
    }
    try:
        points = discover_more.why(user, lead, ctx, limit=2).get("points") or ()
    except Exception:  # noqa: BLE001
        points = ()
    if points:
        extra["subtitle"] = ", ".join(str(p) for p in points)
    return (
        _("I aften: %(title)s") % {"title": lead.title},
        [lead.content_id] + [t.content_id for t in rest],
        known,
        extra,
    )


JUST_KEY = "app-just-finished:{user_id}"


def note_finished(user, content_id):
    """The app reported a title played to the end: it seeds "Fordi du lige så X" at once,
    before Silo's history reaches Lantern Track."""
    cache.set(
        JUST_KEY.format(user_id=user.id),
        (str(content_id)[:100], timezone.now()),
        JUST_DAYS * 24 * 3600,
    )


def just_finished(user, now=None):
    """(Title, when) of the film or series the user finished last, within JUST_DAYS, or None."""
    from app import discover_more
    from app.models import Status

    now = now or timezone.now()
    since = now - datetime.timedelta(days=JUST_DAYS)
    reported = cache.get(JUST_KEY.format(user_id=user.id))
    if reported and reported[1] >= since:
        found = silo_catalog.get(reported[0])
        if found is not None:
            return found, reported[1]
    for when, key, status, score in discover_more.recent_watches(user):
        if when < since:
            break
        if status != Status.COMPLETED.value or (
            score is not None and score < discover_more.BECAUSE_FROM
        ):
            continue
        found = silo_catalog.lookup_many([key]).get(key)
        if found is not None:
            return found, when
    return None


def just_watched(user, ctx, size=30):
    """ "Fordi du lige så X": the first visits after finishing a film or a series."""
    from app import discover_more

    found = just_finished(user)
    if found is None:
        return None
    seed, _when = found
    picked = discover_more._alike_titles(user, ctx, seed, limit=size)
    if len(picked) < 4:
        return None
    from integrations import app_api

    return (
        _("Fordi du lige så %(title)s") % {"title": seed.title},
        [t.content_id for t in picked],
        {},
        {
            "seed": app_api.card_json(seed, ctx=ctx),
            "reason": {
                "kind": "just_watched",
                "text": _("Fordi du lige så %(title)s") % {"title": seed.title},
                "key": seed.content_id,
            },
        },
    )


def _progress(user):
    """[(content id, share watched, days since)] of films in progress in Silo (kept 30 minutes)."""
    from django.utils.dateparse import parse_datetime

    from integrations import silo

    key = f"app-stopped-films:{user.id}"
    found = cache.get(key)
    if found is not None:
        return found
    found = []
    client = silo.client_for(user)
    if client is not None:
        try:
            body = client.get("/progress", status="in_progress", limit=100) or {}
        except silo.SiloError as error:
            logger.info("Silo progress for %s: %s", user.id, error)
            body = {}
        now = timezone.now()
        for entry in body.get("items") or ():
            if entry.get("completed"):
                continue
            duration = float(entry.get("duration_seconds") or 0)
            when = parse_datetime(entry.get("updated_at") or "")
            if duration <= 0 or when is None:
                continue
            found.append(
                (
                    str(entry.get("media_item_id")),
                    float(entry.get("position_seconds") or 0) / duration,
                    (now - when).days,
                )
            )
    cache.set(key, found, STOPPED_SECONDS)
    return found


def stopped_film(user, _ctx):
    """ "Du stoppede midt i X": films stopped between 10 and 80 %, 1 to 21 days ago."""
    entries = [
        (cid, share, days)
        for cid, share, days in _progress(user)
        if STOPPED_FROM <= share <= STOPPED_TO
        and STOPPED_DAYS[0] <= days <= STOPPED_DAYS[1]
    ]
    titles = silo_catalog.get_many([cid for cid, _s, _d in entries])
    entries = [
        e for e in entries if e[0] in titles and titles[e[0]].media_type == "movie"
    ]
    if not entries:
        return None
    entries.sort(key=lambda e: e[2])
    first = titles[entries[0][0]]
    return (
        _("Du stoppede midt i %(title)s") % {"title": first.title},
        [cid for cid, _s, _d in entries],
        {},
        {
            "reason": {
                "kind": "stopped_film",
                "text": _("Film du ikke så færdig"),
            },
            "_because": {
                cid: _("Du nåede %(share)s %%") % {"share": round(share * 100)}
                for cid, share, _d in entries
            },
        },
    )


def from_list(user, ctx, size=30):
    """ "Fra din liste": titles on the user's lists that are in Silo now, unseen, newest added first."""
    from django.db.models import Q

    from lists.models import CustomListItem

    entries = list(
        CustomListItem.objects.filter(
            Q(custom_list__owner=user) | Q(custom_list__collaborators=user),
            item__source="tmdb",
            item__media_type__in=("movie", "tv"),
        )
        .order_by("-date_added")
        .values_list("item__media_type", "item__media_id", "custom_list__name")[:200]
    )
    keys = [(m, str(i)) for m, i, _n in entries if (m, str(i)) not in ctx.seen]
    found = silo_catalog.find_many(user, keys)
    ids = list(dict.fromkeys(found[k].content_id for k in keys if k in found))[:size]
    if not ids:
        return None
    names = list(dict.fromkeys(n for m, i, n in entries if (m, str(i)) in found))
    title = (
        _("Fra din liste %(name)s") % {"name": names[0]}
        if len(names) == 1
        else _("Fra dine lister")
    )
    return (
        title,
        ids,
        {},
        {
            "reason": {
                "kind": "from_list",
                "text": _("Du har gemt dem på en liste, og nu er de i Silo"),
            }
        },
    )


def friend_five(user, ctx, size=30):
    """ "<Ven> gav dem 5 stjerner": a friend's top scores in the user's Silo, unseen."""
    loved = {}
    for key, entries in (ctx.friends or {}).items():
        if key in ctx.seen or key in ctx.blocked:
            continue
        for name, score in entries:
            if score is not None and float(score) >= FRIEND_FIVE:
                loved.setdefault(name, []).append(key)
    candidates = sorted(
        (name for name, keys in loved.items() if len(keys) >= 4),
        key=lambda n: (-len(loved[n]), n),
    )[:3]
    if not candidates:
        return None
    name = _day_rng(user, "friend-five").choice(candidates)
    found = silo_catalog.find_many(user, loved[name])
    ids = [found[k].content_id for k in loved[name] if k in found][:size]
    return (
        _("%(name)s gav dem 5 stjerner") % {"name": name},
        ids,
        {},
        {
            "reason": {
                "kind": "friend",
                "text": _("Din ven %(name)s gav dem topkarakter") % {"name": name},
                "key": name,
            }
        },
    )


def directors_loved(user, ctx, size=30):
    """ "Uset fra instruktører du elsker"."""
    directors = sorted(
        ((pid, v) for pid, v in (ctx.directors or {}).items() if v and v[1] > 0),
        key=lambda kv: -kv[1][1],
    )[:DIRECTORS_LOVED]
    if len(directors) < 2:
        return None
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND t.idx IN (SELECT idx FROM c.title_people WHERE role = 'd' "
        "AND person IN (SELECT unnest(strs($people))))",
        {"people": [str(pid) for pid, _v in directors]},
        size=size,
    )
    names = [v[0] for _pid, v in directors[:3] if v and v[0]]
    return (
        _("Uset fra instruktører du elsker"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "directors_loved",
                "text": _("Instruktører bag film og serier, du har elsket"),
            },
            "subtitle": ", ".join(names) or None,
        },
    )


def actor_deep(user, ctx, memo=None, size=30):
    """ "Dybt i <skuespiller>s karriere": an actor's older and lesser known titles."""
    from integrations import silo_rows_more

    taken = set((memo or {}).get("people") or ())
    people = [
        p
        for p in silo_rows_more.recurring_people(user, "c", ctx)[:8]
        if p[0] not in taken
    ]
    if not people:
        return None
    _day_rng(user, "actor-deep").shuffle(people)
    for person, name, _w, count in people:
        titles, known = _scored(
            user,
            ctx,
            "NOT s.seen AND coalesce(t.vote_count, 0) >= 20 AND t.idx IN "
            "(SELECT idx FROM c.title_people WHERE person = $person AND role = 'c')",
            {"person": str(person)},
            order="t.popularity ASC, t.year ASC",
            size=size,
        )
        if len(titles) >= ACTOR_DEEP_MIN:
            if memo is not None:
                memo.setdefault("people", set()).add(person)
            return (
                _("Dybt i %(name)s karriere") % {"name": _genitive(name)},
                [t.content_id for t in titles],
                known,
                {
                    "reason": {
                        "kind": "actor_deep",
                        "text": _("Med i %(n)s af dine film og serier") % {"n": count},
                        "key": str(person),
                    },
                    "person": {"tmdb_id": str(person)},
                },
            )
    return None


def collection_next(user, ctx):
    """ "Fortsæt <filmserien>: del 3 af 5": one film series under way, the next film as its seed."""
    from app import discover, people
    from integrations import app_api

    rows = discover.collections_in_progress(user) or ()
    row = next((r for r in rows if r.get("silo") is not None), None)
    if row is None:
        return None
    found = people.collection(row["id"]) or {}
    parts = found.get("parts") or ()
    keys = [("movie", str(p["tmdb_id"])) for p in parts]
    in_silo = silo_catalog.find_many(user, keys)
    ids = [in_silo[k].content_id for k in keys if k in in_silo]
    seed = row["silo"]
    if not ids:
        ids = [seed.content_id]
    return (
        _("Fortsæt %(name)s: del %(n)s af %(total)s")
        % {"name": row["name"], "n": row["next_number"], "total": row["total"]},
        ids,
        {},
        {
            "seed": app_api.card_json(seed, ctx=ctx),
            "reason": {
                "kind": "collection_next",
                "text": _("Du har set %(seen)s af %(total)s film i serien")
                % {"seen": row["seen"], "total": row["total"]},
                "key": str(row["id"]),
            },
        },
    )


def critics(user, ctx, size=30):
    """ "Kritikernes favoritter": Rotten Tomatoes' critics 90 % and up, and a good match."""
    if not _has_columns("rt_critics"):
        return None
    titles, known = _scored(
        user,
        ctx,
        f"NOT s.seen AND t.rt_critics >= {CRITICS_MIN} AND s.match >= {CRITICS_MATCH}",
        size=size,
    )
    return (
        _("Kritikernes favoritter"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "critics",
                "text": _("Kritikerne elsker dem, og de passer til din smag"),
            }
        },
    )


def divided(user, ctx, size=30):
    """ "Delte vandene": critics and audience far apart (Rotten Tomatoes)."""
    if not _has_columns("rt_critics", "rt_audience"):
        return None
    titles, known = _scored(
        user,
        ctx,
        f"NOT s.seen AND abs(t.rt_critics - t.rt_audience) >= {DIVIDED_GAP} "
        f"AND s.match >= {DIVIDED_MATCH}",
        size=size,
    )
    return (
        _("Delte vandene"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "divided",
                "text": _("Kritikerne og publikum er meget uenige om dem"),
            },
            "_because_ratings": True,
        },
    )


def new_this_week(user, ctx, size=30):
    """ "Nyt i Silo denne uge, udvalgt til dig"."""
    since = timezone.now() - datetime.timedelta(days=NEW_WEEK_DAYS)
    titles, known = _scored(
        user,
        ctx,
        f"NOT s.seen AND t.added_at >= $since AND s.match >= {NEW_WEEK_MATCH}",
        {"since": since},
        size=size,
    )
    return (
        _("Nyt i Silo denne uge, udvalgt til dig"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "new_this_week",
                "text": _("Kommet i Silo de sidste syv dage"),
            }
        },
    )


def docs_love(user, ctx, size=30):
    """ "Dokumentarer om det du elsker": documentaries by taste."""
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND t.idx IN (SELECT idx FROM c.title_genres WHERE key = 'documentary') "
        "AND s.match >= 55",
        size=size,
    )
    return (
        _("Dokumentarer om det du elsker"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "docs_love",
                "text": _("Dokumentarer om emner, du ofte ser"),
            }
        },
    )


def genre_now(user, ctx, size=30):
    """ "Din genre for tiden: Krimi": the genre the user watched most lately."""
    from app import discover

    recent = {
        k: v
        for k, v in (getattr(ctx, "genres_recent", None) or {}).items()
        if k in discover.GENRES and v > 0
    }
    if not recent:
        return None
    genre = max(recent, key=recent.get)
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND t.idx IN (SELECT idx FROM c.title_genres WHERE key = $genre)",
        {"genre": genre},
        size=size,
    )
    label = str(discover.GENRES[genre][0])
    return (
        _("Din genre for tiden: %(genre)s") % {"genre": label},
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "genre_now",
                "text": _("Du har set meget %(genre)s for nylig")
                % {"genre": label.lower()},
                "key": genre,
            }
        },
    )


def long_waiting(user, _ctx, size=30):
    """ "Har ventet længe på din liste": watchlist titles saved WAITING_DAYS ago or more."""
    from app.models import TV, Movie, Status

    before = timezone.now() - datetime.timedelta(days=WAITING_DAYS)
    entries = []
    for model, kind in ((Movie, "movie"), (TV, "tv")):
        entries += [
            (when, (kind, str(media_id)))
            for media_id, when in model.objects.filter(
                user=user,
                status=Status.PLANNING.value,
                item__source="tmdb",
                created_at__lte=before,
            ).values_list("item__media_id", "created_at")
        ]
    entries.sort()
    found = silo_catalog.find_many(user, [k for _w, k in entries])
    ids = [found[k].content_id for _w, k in entries if k in found][:size]
    because = {
        found[k].content_id: _("På din liste siden %(year)s") % {"year": w.year}
        for w, k in entries
        if k in found
    }
    return (
        _("Har ventet længe på din liste"),
        ids,
        {},
        {
            "reason": {
                "kind": "long_waiting",
                "text": _("Du gemte dem for længe siden"),
            },
            "_because": because,
        },
    )


def taste_test(user, ctx):
    """ "Lær din smag at kende": well known titles to say yes or no to (cold start)."""
    from integrations import app_wave3

    if taste_known(ctx):
        return None
    cards = app_wave3.taste_titles(user, count=12)
    if not cards:
        return None
    return {
        "id": "taste_test",
        "kind": "taste_test",
        "title": _("Lær din smag at kende"),
        "subtitle": _("Sig ja eller nej til et par kendte titler"),
        "reason": {
            "kind": "taste_test",
            "text": _("Jo mere vi ved om din smag, jo bedre bliver forslagene"),
        },
        "action": "taste_test",
        "style": STYLES["taste_test"],
        "items": cards,
        "lifetime_seconds": LIFETIME_HOURS["taste_test"] * 3600,
    }


def moods(user, _ctx):
    """Mood chips on Hjem, Film and Serier: each opens the mood search (GET mood?q=)."""
    from integrations import silo_catalog

    if not silo_catalog.has_index(user):
        return None
    rng = _day_rng(user, "moods")
    chosen = list(MOODS)
    rng.shuffle(chosen)
    items = [
        {
            "id": f"mood:{key}",
            "media_type": "mood",
            "tmdb_id": None,
            "title": _(label),
            "query": query,
        }
        for key, label, query in chosen[:6]
    ]
    return {
        "id": "moods",
        "kind": "moods",
        "title": _("Hvad er du i humør til?"),
        "reason": {"kind": "moods", "text": _("Vælg en stemning, så finder vi noget")},
        "style": STYLES["moods"],
        "items": items,
        "lifetime_seconds": LIFETIME_HOURS["moods"] * 3600,
    }


def followed_people(user, _ctx):
    """Circular portrait row of actors and directors the user follows."""
    from app.models import FollowedPerson

    followed = list(
        FollowedPerson.objects.filter(user=user).order_by("-created_at")[:20]
    )
    if len(followed) < 2:
        return None
    items = [
        {
            "id": f"person-{p.person_id}",
            "media_type": "person",
            "tmdb_id": str(p.person_id),
            "title": p.name,
            "poster": p.image or None,
        }
        for p in followed
        if p.person_id and p.name
    ]
    if len(items) < 2:
        return None
    return {
        "id": "followed_people",
        "kind": "followed_people",
        "title": _("Folk du følger"),
        "style": STYLES["followed_people"],
        "items": items,
        "browsable": False,
        "lifetime_seconds": LIFETIME_HOURS["followed_people"] * 3600,
    }


def trailers(user, ctx, size=20):
    """ "Nye trailere til dig" (Nyt og kommende): new in Silo and a good match;
    lantern-tv-api adds each card's trailer and leaves out those without one."""
    since = timezone.now() - datetime.timedelta(days=30)
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND t.added_at >= $since AND s.match >= 60",
        {"since": since},
        size=size,
    )
    return (
        _("Nye trailere til dig"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "trailers",
                "text": _("Nye titler, der passer til din smag"),
            }
        },
    )


def danish_favourites(user, ctx, size=30):
    """ "Danske favoritter": the most loved Danish films and series in the user's Silo."""
    titles, known = _scored(
        user,
        ctx,
        "NOT s.seen AND t.language = 'da' AND coalesce(t.vote_count, 0) >= 50 "
        "AND coalesce(t.image, '') <> ''",
        order="coalesce(t.vote_count, 0) * coalesce(t.rating, 5) DESC"
        if not taste_known(ctx)
        else "s.exact + least(coalesce(t.vote_count, 0), 2000) / 100.0 DESC",
        size=size,
    )
    return (
        _("Danske favoritter"),
        [t.content_id for t in titles],
        known,
        {
            "reason": {
                "kind": "danish",
                "text": _("Danske film og serier, mange elsker"),
            }
        },
    )


def row(user, row_id, ctx, size, memo=None):
    """One of this module's rows (see the module's docstring), or None."""
    from app import discover

    kind = row_id.partition(":")[0]
    scope, _dot, base = kind.rpartition(".")
    scope = scope or None
    makers = {
        "new_episodes": lambda: new_episodes(user, ctx, scope),
        "finish_season": lambda: finish_season(user, ctx),
        "tonight": lambda: tonight(user, ctx),
        "just_watched": lambda: just_watched(user, ctx, size),
        "stopped_film": lambda: stopped_film(user, ctx),
        "taste_test": lambda: taste_test(user, ctx),
        "moods": lambda: moods(user, ctx),
        "from_list": lambda: from_list(user, ctx, size),
        "friend_five": lambda: friend_five(user, ctx, size),
        "directors_loved": lambda: directors_loved(user, ctx, size),
        "actor_deep": lambda: actor_deep(user, ctx, memo, size),
        "collection_next": lambda: collection_next(user, ctx),
        "critics": lambda: critics(user, ctx, size),
        "divided": lambda: divided(user, ctx, size),
        "new_this_week": lambda: new_this_week(user, ctx, size),
        "docs_love": lambda: docs_love(user, ctx, size),
        "genre_now": lambda: genre_now(user, ctx, size),
        "long_waiting": lambda: long_waiting(user, ctx, size),
        "trailers": lambda: trailers(user, ctx, size),
        "danish_favourites": lambda: danish_favourites(user, ctx, size),
        "followed_people": lambda: followed_people(user, ctx),
    }
    if base not in makers:
        return None
    with discover.media_scope(scope):
        found = makers[base]()
    if found is None or isinstance(found, dict):
        return found
    name, ids, known, extra = found
    if scope:
        keep = {
            t.content_id
            for t in silo_catalog.get_many(ids).values()
            if t.media_type == scope
        }
        ids = [cid for cid in ids if cid in keep]
    return name, ids, known, extra
