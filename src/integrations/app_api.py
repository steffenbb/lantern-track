"""The JSON API lantern-tv-api reads to build the Android phone and TV apps' screens.

lantern-tv-api (the Kotlin service behind the apps) asks Lantern Track for the
rows of a page, a title's details, why a title is suggested, searches and the
titles a user can see in Silo, and sends back what the user did (ratings,
"Ikke noget for mig", the watchlist, cards seen and opened). The rows are the
same rows Lantern Track puts on the user's Silo start screen and library pages
(integrations.silo_collections), but with the card data kept: match, friends'
ratings, the title a card is like, the seed of a "Fordi du så X" row.

Guarded by APP_API_SECRET, sent as ``Authorization: Bearer <secret>``; every
route answers 404 while the secret is unset, 401 without a bearer token and 403
with a wrong one. Users are named by their Silo login, ``user=`` in queries and
``silo_username`` in JSON bodies, and by their Silo profile: ``profile_id=``
in queries and ``profile_id`` in bodies, matched to User.silo_profile_id and
never falling back to another account of the login (find_user). Older apps
without it: ``login#profile`` picks the account of one Silo profile by name
when a login has several, a bare login its main account. An unknown user is
404 ``{"error": "unknown_user"}``. Texts are Danish; ``lang=en`` gives English.

Routes (all under /api/app/v1/):

``GET page?user=&page=home|movie|tv|new[&lang=][&refresh=1]``
    ``{"page", "lang", "catalog_ready", "generated_at", "hero": [card],
    "rows": [row]}``. A row is ``{"id": "because:2", "kind": "because",
    "title": "Fordi du så Dune", "subtitle"?, "reason"?: {"kind", "text"},
    "seed"?: card, "person"?: {"tmdb_id"}, "style", "items": [card],
    "lifetime_seconds"}``. ``style`` suggests how to draw the row: poster,
    landscape, because, top10, spotlight, continue, collection, friends (no
    two neighbouring rows share a style, poster apart). The page is kept for
    the "Til dig" window (taste_model.ROTATION_HOURS); ``refresh=1`` builds it
    anew. Titles marked not for me or "not now" leave cached pages at once.
``GET rows/<row_id>?user=&page=&lang=``
    One row with up to 200 cards, for full-screen browsing (lantern-tv-api sorts
    and filters them itself). The page's cards come first, in the same order.
    A person's row (``person:<tmdb id>:actor|director|writer``, kept 30
    minutes) comes whole; a row of the "new" page is the page's own.
``GET titles/<content_id>?user=&lang=``
    The card plus cast, directors, collection, countries, keywords, friends
    who watched or rated it, the user's own score and status, ``in_silo`` and
    ``more_like_this`` (up to 20 cards).
``GET titles/<content_id>/why?user=&lang=[&ai=1]``
    discover_more.why made JSON-safe: match, points, like, also, friends,
    rating, votes, picked; ``sentence`` (ai_text.why_sentence) with ``ai=1``.
``POST feedback`` ``{"silo_username", "action", "content_id", "value"?}``
    action: ``not_for_me`` / ``undo_not_for_me`` (not_interested.mark/unmark,
    also in Silo); ``rate`` (value 0-10, 0 clears; untracked titles are
    tracked as Completed with the score, as the title page's form does);
    ``watchlist_add`` (discover.plan, Planning, sent on to Silo's watchlist);
    ``watchlist_remove`` (a Planning entry is deleted, and taken off Silo's
    watchlist so the next pull does not add it again); ``seen`` (Completed,
    as "Markér som set"); ``not_now`` (a HomeDismissal of kind
    ``app-notnow``: left out of the app's rows for NOT_NOW_DAYS). ``{"ok":
    true}``.
``POST events`` ``{"silo_username", "impressions": [{"row", "ids"}],
    "opened"?: {"row", "id"}}``
    Cards that came into view and a card opened, as Opdag reports them
    (impressions.record/opened in impression_slot()): titles shown often and
    never opened sink in the rows.
``GET search?user=&q=[&lang=]``
    Titles the user can see in Silo by name (Danish names too, misspellings
    within reason), ``{"query", "results": [card], "suggestion"}``.
``GET mood?user=&q=[&type=movie|tv][&lang=]``
    Opdag's mood search ("noget hyggeligt med hunde"), ``{"query", "simple",
    "total", "results": [card]}``.
``GET catalog/visible?user=``
    ``{"version", "ids": [content id]}``: every title the user can see in
    Silo, with an ETag; ``If-None-Match`` with it answers 304.
``GET catalog/<movie|tv>?user=[&lang=][&sort=][&cursor=][&limit=][&facets=0]`` + filters
    Every film or series the user can see in Silo (less "not for me" and
    genres they never want), a page at a time (integrations.app_catalog):
    ``{"type", "sort", "total", "items": [card], "cursor", "facets"}``.
    sort: recommended (the user's score), match, popular, added, released,
    rating, rt (Rotten Tomatoes' critics, then audience), imdb, friends
    (friends' average), shortest, longest, title (Danish
    order: ... z, æ, ø, å). limit: 30 by default, at most 100; ``cursor``
    is the answer's (an offset over an order made stable by content id),
    null on the last page. Filters: ``genres`` (keys, Danish or English
    names), ``yearFrom``, ``yearTo``, ``runtimeMin``, ``runtimeMax``,
    ``languages`` (``nordic`` too), ``countries``, ``maxAgeRating``
    (A/7/11/15; titles without one are left out), ``minRating``,
    ``watched=any|unwatched|watched|started``, ``onMyList``, ``friendsSeen``
    (a friend rated it); lists comma separated or repeated. Facets
    (``genres`` by name, ``decades``, ``languages``, ``countries``,
    ``ageRatings``) count the user's whole catalog of the type, not narrowed
    by the filters, and are kept 10 minutes; ``facets=0`` leaves them out
    (null). 400 ``bad_sort`` / ``bad_filter`` / ``bad_cursor``.
``GET catalog/<movie|tv>/genres?user=[&lang=]``
    ``{"type", "genres": [{"name", "count", "backdrop", "color"}]}``, most
    titles first; the backdrop is the genre's most popular title's (one no
    genre above took).
``GET people/<tmdb person id>?user=[&lang=][&limit=]``
    ``{"id", "name", "photo", "biography", "known_for", "birth_year",
    "following", "rows": [{"id": "person:<id>:actor|director|writer",
    "kind": "person", "title", "total", "items": [card]}]}``: the person's
    titles (TMDB's credits, as the website's person page) the user can see
    in Silo, newest first, up to limit (20, at most 100) cards a row. 404
    ``unknown_person`` when TMDB does not know them.

``page=new`` is "Nyt og kommende" (integrations.app_new): rows
new_episodes, upcoming (style coming), new_seasons, people_new, new_for_you,
released and requests, each only when it has something (one card is
enough); no hero. Its cards add ``date`` (ISO 8601), episodes ``season``,
``episode`` and ``episode_title``, requests ``request_state`` and
``request_state_label``.

``POST people/<tmdb person id>/follow`` ``{"silo_username", "follow": true|false}``
    Follow a person or stop, as the website's button (app.people
    .set_following; their new titles in Silo become alerts):
    ``{"ok": true, "following"}``. 404 ``unknown_person`` when following
    someone TMDB does not know, 400 ``bad_value`` without a true or false.

The Film and Serier pages carry ``"catalog": {"type", "total"}`` and, third,
a genres row (``{"id": "genres", "kind": "genres", "style": "mood"}``) whose
cards are ``{"id": "genre:<name>", "media_type": "genre", "title", "genre",
"type", "backdrop", "count", "color"}``.

``POST feedback`` also takes ``{"action": "fewer_row" | "undo_fewer_row",
"row_id", "row_key"?}``: fewer rows like that one for 30 days (a
HomeDismissal of kind ``app-fewer-row``, keyed "kind:key" by the row's
``reason.key``, looked up in the kept pages without row_key): that row is
left out and the kind's other rows go to the bottom; asked on two different
keys of a kind (a kind without keys: twice), every row of the kind is left
out (fewer_rows). "Til dig" and "continue" are refused (400
``row_not_adjustable``). The user's pages of the window are dropped; the
last ones are answered with the change laid over them while new ones are
built. A rating of 8 or more or 4 or less, "not for me" and a finished
playback (``events``) also rebuild the pages at once (react).

Wave 2 (integrations.app_wave2, docs-app-contract-notes.md): rows carry
``reason`` ``{"kind", "text", "key"?}`` (text a sentence, key the machine
key) and evidence ``subtitle`` lines; the hero's cards come from several
sources, each with a ``callout``; row cards' plots are cut (hero and title
pages have them whole); the page says ``taste_known`` (no match and no
"til dig" before it); the apps' pages pin their own rows (APP_PINNED).

A card is ``{"id", "media_type", "tmdb_id", "title", "original_title",
"year", "overview", "genres", "runtime", "rating", "content_rating",
"poster", "backdrop", "match", "friends": [{"name", "rating"}], "because",
"seen", "planned", "added_at", "language", "countries", "ratings"}``; Danish title and plot text on Danish
answers when TMDB has them. ``ratings`` is Silo's own ratings (integrations
.silo_ratings), null when none is known: ``{"imdb" (0-10), "rt_critics"
(%), "rt_audience" (%), "tmdb" (0-10), "trakt" (%)}``, each null when
unknown. A title's page adds ``ratings_detail``: ``{source: {"value",
"votes", "state"}}`` for those known; ``state`` on ``rt_critics`` is
``fresh`` (60 % and up) or ``rotten``, on ``rt_audience`` ``upright`` or
``spilled`` (Silo does not say "Certified Fresh").
"""

import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from integrations import (
    app_catalog,
    app_new,
    app_rows,
    app_wave2,
    book_bridge,
    silo_catalog,
    silo_collections,
    silo_layout,
    silo_ratings,
)

logger = logging.getLogger(__name__)

PAGES = {
    # The start screen's rows, then the apps' own (integrations.app_rows.APP_ROWS,
    # app_wave2): the rows Hjem shows first come first, so they keep their titles
    "home": app_wave2.HOME_ROWS[:4]
    + silo_collections.HOME_ROWS
    + app_rows.APP_ROWS
    + app_wave2.HOME_ROWS[4:],
    "movie": silo_collections.LIBRARY_PAGES["movie"] + app_wave2.MOVIE_ROWS,
    "tv": app_wave2.TV_ROWS + silo_collections.LIBRARY_PAGES["tv"],
    "new": app_new.ROWS,
}
# The apps' pages pin these kinds at the top, in this order (Silo's screens keep
# silo_layout.PINNED): "Fortsæt" (added by lantern-tv-api), new episodes, tonight's
# pick (17-23), "Til dig", then what follows the title just finished
APP_PINNED = {
    "home": (
        "continue",
        "watchlist",
        "new_episodes",
        "finish_season",
        "tonight",
        "foryou",
        "just_watched",
        "after",
    ),
    "movie": ("continue", "watchlist", "stopped_film", "foryou"),
    "tv": ("continue", "watchlist", "new_episodes", "finish_season", "foryou"),
}
# Before the user's taste is known: the taste test leads, then what is popular
COLD_PINNED = ("continue", "watchlist", "taste_test", "popular", "danish_favourites")
COLD_LEFT_OUT = ("season", "tonight", "just_watched", "genre_now", "directors_loved")
HOME_MOST_ROWS = 24  # enough room for varied row types without duplicate clutter
SMALL_ROW_FROM = (
    6  # below this many rows, a row of fewer than SMALL_ROW cards is left out
)
SMALL_ROW = 8
KEYWORD_KINDS = ("theme", "truestory", "books", "awards", "klassikere", "boble")
KEYWORD_TOP = 12  # in the first rows of a page ...
KEYWORD_MOST = 2  # ... at most this many keyword rows without an evidence line
TOP10_SIZE = 10
LANGUAGES = ("da", "en")
# Cards in a row of a page; the whole row (rows/<id>) has up to FULL_ITEMS
PAGE_ITEMS = 30
FULL_ITEMS = 200
HERO_SIZE = 5
DEDUPE_ROWS = 24  # keep rows across the full page clear of each other's titles (like discover_more.claim)
CLAIM_MIN = 8  # ... but a row keeps repeats rather than drop under this many
NOT_NOW_KIND = "app-notnow"
NOT_NOW_DAYS = 30
FEWER_ROW_KIND = "app-fewer-row"
FEWER_ROW_DAYS = 30
FEWER_ROW_AGAIN = "#2"  # the key of a second ask (HomeDismissal keeps one per key)
FEWER_ROW_DROP = 2  # asks that leave a kind's rows out
GENRES_ROW_POSITION = 2  # the Film / Serier pages' genre row: third
BRANDS_ROW_POSITION = 6  # and "Netværk og studier" a little further down
SEARCH_RESULTS = 40
SEARCH_ALIKE = 0.88  # jaro-winkler closeness that lets a misspelt name find a title
EVENTS_MOST = 200  # card ids one events report may hold
VISIBLE_SECONDS = 60 * 60
PAGE_KEY = "app-api:page:{user_id}:{page}:{lang}:{slot}"
LAST_PAGE_KEY = "app-api:page-last:{user_id}:{page}:{lang}"
LAST_PAGE_SECONDS = 3 * 24 * 60 * 60
BUILD_LOCK_KEY = "app-api:page-build:{user_id}:{page}:{lang}"
BUILD_LOCK_SECONDS = 5 * 60
BUILD_WAIT_STEPS = 20
BUILD_WAIT_SECONDS = 1.5
ROW_KEY = "app-api:row:{user_id}:{row}:{lang}:{slot}"
# Who used the apps lately ({user id: [last page fetch (epoch s), languages]}):
# their next window's pages are built ahead of it (prebuild_next_window)
ACTIVE_KEY = "app-api:active-users"  # the index: {user id}
ACTIVE_USER_KEY = "app-api:active:{user_id}"  # (last page fetch, [languages])
ACTIVE_DAYS = 3
ACTIVE_NOTE_SECONDS = 30 * 60  # how often one user's entry is written again
PREBUILD_PAGES = ("home", "movie", "tv", "new")
MARKS_KEY = "app-api:marks:{user_id}"  # changes whenever the user's served pages change
PERSON_ROW_SECONDS = 30 * 60

# How a row is drawn, by its kind (silo_collections' row kinds; a library
# page's "movie.theme" is a "theme" row). Anything else is a poster row.
STYLES = {
    "foryou": "poster",
    "after": "landscape",
    "because": "because",
    "taste": "poster",
    "theme": "poster",
    "new": "landscape",
    "top10": "top10",
    "hot": "poster",
    "occasion": "spotlight",
    "unfinished": "continue",
    "actor": "poster",
    "director": "poster",
    # Next films across several series: no seed, so not a collection row
    "series": "poster",
    "two": "friends",
    "friends": "friends",
    "people": "poster",
    "custom_list": "poster",
    "season": "landscape",
    "popular": "top10",
    "released": "landscape",
    "listed": "because",
    "rewatch": "poster",
    "binge": "landscape",
    "mini": "landscape",
    "awards": "spotlight",
    "gems": "landscape",
    "truestory": "landscape",
    "books": "landscape",
    "danish": "landscape",
    "klassikere": "landscape",
    "boble": "landscape",
    **app_new.STYLES,
    **app_rows.APP_STYLES,
    **app_wave2.STYLES,
}
# Rows shown even for one card (prompts, spotlights)
ONE_IS_ENOUGH = (*app_rows.ONE_IS_ENOUGH, *app_wave2.ONE_IS_ENOUGH)
DEFAULT_STYLE = "poster"
REPEATABLE_STYLE = "poster"  # the one style two rows next to each other may share
# Rows of titles to watch again: a title finished since the page was built stays there
KEEPS_FINISHED = ("rewatch", "comfort")
COMPLETED = "Completed"


# Guarding ----------------------------------------------------------------------------


class _Refused(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


def _check_token(request, *, admin=False):
    """404 while the secret is unset, 401 without a bearer token, 403 with a wrong one."""
    expected = (
        (getattr(settings, "ADMIN_API_SECRET", "") or settings.APP_API_SECRET)
        if admin
        else settings.APP_API_SECRET
    )
    if not expected:
        raise _Refused(404)
    scheme, _sep, token = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not token:
        raise _Refused(401)
    if not hmac.compare_digest(token.encode(), expected.encode()):
        raise _Refused(403)


def _error(code, status):
    return JsonResponse({"error": code}, status=status)


def _guarded(view):
    """Bearer secret, the answer's language, and JSON errors."""
    return _guarded_with(view, admin=False)


def _guarded_admin(view):
    """Admin bearer secret (ADMIN_API_SECRET, falling back to APP_API_SECRET)."""
    return _guarded_with(view, admin=True)


def _guarded_with(view, *, admin=False):
    def wrapped(request, *args, **kwargs):
        try:
            _check_token(request, admin=admin)
        except _Refused as refused:
            if refused.status == 404:
                return HttpResponse(status=404)
            return _error(
                "unauthorized" if refused.status == 401 else "forbidden",
                refused.status,
            )
        with translation.override(_lang(request)):
            try:
                return view(request, *args, **kwargs)
            except Exception as exc:
                from integrations import catalog_store

                if isinstance(exc, catalog_store.Busy):
                    logger.warning("Catalog busy during %s: %s", request.path, exc)
                    resp = _error("catalog_busy", 503)
                    resp["Retry-After"] = "2"
                    return resp
                raise

    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return login_not_required(csrf_exempt(wrapped))


def _lang(request):
    lang = (request.GET.get("lang") or "").lower()[:2]
    return lang if lang in LANGUAGES else "da"


def _main_account(login):
    """The account a Silo login names when no profile is given (older apps).

    A login several accounts share (a family's) is ambiguous: the account
    whose username or profile name is the login itself wins, then the oldest;
    only active accounts count. Without an account of that login, the loose
    match of book_bridge.find_user (one account only).
    """
    from users.models import User

    login = (login or "").strip()
    if not login:
        return None
    accounts = list(
        User.objects.filter(silo_username__iexact=login, is_active=True).order_by(
            "date_joined", "id"
        )
    )
    if not accounts:
        found = book_bridge.find_user(login)
        return found if found is not None and found.is_active else None
    folded = login.casefold()
    for account in accounts:
        if folded in {
            (account.username or "").casefold(),
            (account.silo_profile_name or "").casefold(),
        }:
            return account
    return accounts[0]


def find_user(name, profile_id=None):
    """The account of a Silo profile.

    profile_id: the Silo profile's id (lantern-tv-api sends it as
    ``profile_id``), matched to User.silo_profile_id; when given it decides
    first: an unknown profile is no user (never the login's main account),
    except an account with no profile id yet whose login and profile name
    are exactly "login#profile".
    The login narrows it when two accounts share a profile id. Without it
    (older apps), "login#profile" names one profile of a login several
    accounts share by its name (an unknown name is no user unless the login
    has one account only), and a bare login its main account (_main_account).
    """
    from users.models import User

    name = (name or "").strip()
    login, _sep, profile = name.partition("#")
    login, profile = login.strip(), profile.strip()
    profile_id = str(profile_id or "").strip()[:64]
    if profile_id:
        found = User.objects.filter(silo_profile_id=profile_id, is_active=True)
        if login:
            of_login = found.filter(silo_username__iexact=login)
            if of_login.exists():
                found = of_login
        by_id = found.order_by("date_joined", "id").first()
        if by_id is not None or not (login and profile):
            return by_id
        # An account linked before profile ids were stored: only the exact
        # login and profile name, never the login's main account
        return (
            User.objects.filter(
                silo_username__iexact=login,
                silo_profile_name__iexact=profile,
                silo_profile_id="",
                is_active=True,
            )
            .order_by("date_joined", "id")
            .first()
        )
    if login and profile:
        found = (
            User.objects.filter(
                silo_username__iexact=login,
                silo_profile_name__iexact=profile,
                is_active=True,
            )
            .order_by("date_joined", "id")
            .first()
        )
        if found is not None:
            return found
        # A profile name the login does not have: only a login with one
        # account is unambiguous (never another family member's account)
        accounts = list(
            User.objects.filter(silo_username__iexact=login, is_active=True)[:2]
        )
        return accounts[0] if len(accounts) == 1 else None
    return _main_account(login or profile)


def _user(request):
    return find_user(request.GET.get("user"), request.GET.get("profile_id"))


def body_user(body):
    """The user a POST body names: ``silo_username`` and, from newer apps, ``profile_id``."""
    return find_user(
        body.get("silo_username"),
        body.get("profile_id") or body.get("silo_profile_id"),
    )


def _body(request):
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


# Cards ---------------------------------------------------------------------------------


def _danish():
    return (translation.get_language() or "da").startswith("da")


def _title_text(title):
    # The same rule as the website: the Danish title only for Danish titles.
    return title.title


def _original_title(title):
    if title.language == "da" and title.title_da:
        return title.title_da
    return title.title_en


def _overview(title):
    if _danish() and title.overview_da:
        return title.overview_da
    return title.overview_en


def _because_text(liked):
    if liked is None:
        return None
    return _("Fordi du kunne lide %(title)s") % {"title": _title_text(liked)}


OVERVIEW_SHORT = 240  # a row card's plot is cut to about this many characters


def short_overview(text, most=OVERVIEW_SHORT):
    """text cut at a word near most characters, with an ellipsis; None stays None."""
    if not text or len(text) <= most:
        return text
    cut = text[:most].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return f"{cut}…"


def card_json(title, card=None, ctx=None, short=False):
    """A title (silo_catalog.Title) as the apps show it; card: its discover.Card.

    short: a row's card, whose plot is cut (short_overview); a hero card and
    a title's page have it whole. Before the user's taste is known
    (app_wave2.taste_known) the card has no match.
    """
    from integrations import app_wave2

    overview = _overview(title)
    found = {
        "id": title.content_id,
        "media_type": title.media_type,
        "tmdb_id": title.tmdb_id,
        "title": _title_text(title),
        "original_title": _original_title(title),
        "year": title.year,
        "overview": short_overview(overview) if short else overview,
        "genres": app_catalog.card_genres(title.genres),
        "runtime": title.runtime,
        "rating": title.rating,
        "content_rating": title.content_rating or None,
        "poster": title.image or None,
        "backdrop": title.backdrop or None,
        # A Danish title's own Danish logo (TMDB), over Silo's
        "logo": getattr(title, "logo", "") or None,
        "added_at": title.added_at.isoformat() if title.added_at else None,
        "language": title.language or None,
        "countries": list(title.countries or ()),
        "ratings": silo_ratings.compact(title.content_id),
    }
    key = (title.media_type, title.tmdb_id)
    if card is not None:
        found["match"] = card.match
        found["seen"] = bool(card.seen)
        found["planned"] = bool(card.planned)
        try:
            found["because"] = _because_text(card.because)
        except Exception:
            logger.warning("Reason for %s", title.content_id, exc_info=True)
            found["because"] = None
    elif ctx is not None:
        found["match"] = None
        found["seen"] = key in ctx.seen
        found["planned"] = key in ctx.planned
        found["because"] = None
    if ctx is not None:
        found["friends"] = [
            {"name": name, "rating": score}
            for name, score in (ctx.friends.get(key) or [])
        ]
    elif card is not None:
        found["friends"] = [{"name": name, "rating": None} for name in card.friends]
    if ctx is not None and "match" in found and not app_wave2.taste_known(ctx):
        found["match"] = None
        found["because"] = None
    return found


def _cards_for(ids, ctx, known=None, short=False, because=None):
    """Card dicts for content ids, in their order; known: {content id: discover.Card}.

    short: row cards (card_json). because: a function of a title giving the
    card's own line (or None to keep the card's).
    """
    from app import discover

    known = known or {}
    ids = list(dict.fromkeys(i for i in ids if i))
    missing = [cid for cid in ids if cid not in known]
    titles = silo_catalog.get_many(missing) if missing else {}
    made = {}
    if titles:
        for card in discover.cards([titles[c] for c in missing if c in titles], ctx):
            made[card.title.content_id] = card
    result = []
    for cid in ids:
        card = known.get(cid) or made.get(cid)
        if card is not None:
            found = card_json(card.title, card, ctx, short=short)
            line = because(card.title) if because is not None else None
            if line:
                found["because"] = str(line)
            result.append(found)
    return result


def _context(user):
    from app import discover

    return discover.context(user)


# Rows ----------------------------------------------------------------------------------


def base_kind(row):
    """The kind a row is drawn and timed by: "movie.theme:2" -> "theme", "foryou-tv" -> "foryou"."""
    kind = row.partition(":")[0].rpartition(".")[2]
    return "foryou" if kind.startswith("foryou") else kind


def style_of(row):
    """The suggested style of a row."""
    return STYLES.get(base_kind(row), DEFAULT_STYLE)


def lifetime_seconds(row):
    """How long the row is meant to stay as it is."""
    from app import taste_model

    kind = base_kind(row)
    if kind == "foryou":
        return taste_model.ROTATION_HOURS * 3600
    if kind in app_wave2.LIFETIME_HOURS:
        return app_wave2.LIFETIME_HOURS[kind] * 3600
    hours = silo_collections.ROW_LIFETIME.get(
        kind, silo_collections.ROW_LIFETIME_DEFAULT
    )
    return int((hours or 1) * 3600)


MAX_POSTER_RUN = 2


def spread_styles(rows):
    """rows with no two neighbours of the same style (at most MAX_POSTER_RUN poster rows together)."""
    rows = list(rows)
    for i in range(1, len(rows)):
        cur = rows[i]["style"]
        above = rows[i - 1]["style"]
        same_non_poster = cur == above and above != REPEATABLE_STYLE
        long_poster_run = (
            cur == REPEATABLE_STYLE
            and i >= MAX_POSTER_RUN
            and all(
                rows[k]["style"] == REPEATABLE_STYLE
                for k in range(i - MAX_POSTER_RUN, i)
            )
        )
        if not (same_non_poster or long_poster_run):
            continue
        for j in range(i + 1, len(rows)):
            if rows[j]["style"] != cur:
                rows.insert(i, rows.pop(j))
                break
    return rows


# Mutual-exclusion groups: if an earlier (higher-ranked) row of the first kind
# is present on the page, drop the later twin.
ROW_EXCLUDES = {
    "stopped_film": ("unfinished",),
    "collection_next": ("series",),
    "top10": ("popular",),
    "follow": ("people",),
}
OVERLAP_DROP_RATIO = 0.60
OVERLAP_EXEMPT_STYLES = ("mood", "logo", "people")


# Per-kind caps so the same row archetype never feels repetitive on one page.
MAX_PER_KIND = {
    "because": 1,
    "after": 1,
    "just_watched": 1,
}


def dedupe_rows(rows):
    """Remove duplicate or near-duplicate rows while preserving the highest-ranked one."""
    kept = []
    seen_titles = set()
    seen_kinds = set()
    kind_counts = {}
    seen_seeds = set()
    seen_card_sets = []

    for row in rows:
        kind = base_kind(row.get("id", ""))
        style = row.get("style", DEFAULT_STYLE)

        # Pinned user custom lists (AI or manual) are permanent and exempt from overlap/caps.
        if kind == "custom_list":
            kept.append(row)
            continue

        # Per-kind repetition cap (keep highest-ranked row).
        cap = MAX_PER_KIND.get(kind)
        if cap is not None and kind_counts.get(kind, 0) >= cap:
            continue

        # Mutual-exclusion groups (keep higher-ranked row).
        if any(kind in ROW_EXCLUDES.get(k, ()) for k in seen_kinds):
            continue
        title_norm = " ".join(str(row.get("title") or "").lower().split())
        if title_norm and title_norm in seen_titles:
            continue

        # Same seed title across just_watched / after / because.
        reason = row.get("reason") or {}
        seed = row.get("seed") or {}
        seed_key = str(reason.get("key") or seed.get("id") or "").strip()
        if kind in ("just_watched", "after", "because"):
            dedupe_seed = seed_key or title_norm
            if dedupe_seed and dedupe_seed in seen_seeds:
                continue
            if dedupe_seed:
                seen_seeds.add(dedupe_seed)

        # High card-ID overlap between two title rows.
        ids = {c["id"] for c in row.get("items") or () if c.get("id")}
        if style not in OVERLAP_EXEMPT_STYLES and len(ids) >= 3:
            too_similar = False
            for other_ids in seen_card_sets:
                smaller = min(len(ids), len(other_ids))
                if (
                    smaller >= 3
                    and (len(ids & other_ids) / smaller) > OVERLAP_DROP_RATIO
                ):
                    too_similar = True
                    break
            if too_similar:
                continue
            seen_card_sets.append(ids)

        if title_norm:
            seen_titles.add(title_norm)
        seen_kinds.add(kind)
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        kept.append(row)
    if any(base_kind(r.get("id", "")) == "danish_favourites" for r in kept):
        kept = [
            r
            for r in kept
            if not (
                base_kind(r.get("id", "")) == "country"
                and any(
                    w in " ".join(str(r.get("title") or "").lower().split())
                    for w in ("danmark", "denmark")
                )
            )
        ]
    return kept


def dedupe(rows, first=DEDUPE_ROWS, keep=CLAIM_MIN):
    """The first rows less titles a row above shows already (discover_more.claim's rule)."""
    taken = set()
    for row in rows[:first]:
        items = row["items"]
        clear = [c for c in items if c["id"] not in taken]
        if len(clear) < min(keep, len(items)):
            clear += [c for c in items if c["id"] in taken][
                : min(keep, len(items)) - len(clear)
            ]
        row["items"] = clear
        taken |= {c["id"] for c in clear}
    return rows


def _rich(row, ids, memo):
    """The cards and seed a "Fordi du så", taste or theme row of the start screen came with.

    silo_collections.wanted keeps those rows whole in its memo and hands out
    their ids; the row whose ids these are gives back its cards.
    """
    kind = row.partition(":")[0]
    source = {"because": "rated", "taste": "taste", "theme": "themes"}.get(kind)
    if source is None:
        return None
    for found in memo.get(source) or ():
        cards = found.get("cards") or ()
        if silo_collections._ids(cards) == list(ids):
            return found
    return None


def _empty_link(row):
    kind, _sep, key = row.partition(":")
    return SimpleNamespace(
        kind=kind,
        key=key,
        members=[],
        shown_recent=0.0,
        started_recent=0.0,
        started_count=0,
        shown_count=0,
    )


def _links(user, rows):
    """{row id: a link silo_layout can rank}: the row's Silo collection's counts when it has one."""
    from users.models import SiloCollection

    found = {
        silo_collections._link_row(link): link
        for link in SiloCollection.objects.filter(
            user=user,
            kind__in={r.partition(":")[0] for r in rows},
        )
    }
    links = {}
    for row in rows:
        link = _empty_link(row)
        real = found.get(row)
        if real is not None:
            link.shown_recent = real.shown_recent
            link.started_recent = real.started_recent
            link.started_count = real.started_count
            link.shown_count = real.shown_count
        links[row] = link
    return links


APP_LEARNED_POINTS = (
    12  # the most a row kind moves for how the user opens from it in the apps
)
APP_LEARNED_ENOUGH = 10  # cards shown from a kind before it counts
APP_LEARNED_PRIOR = 20.0  # showings the shared rate counts as


def app_learned_points(user):
    """{row kind: points} from what the user opened in the apps' rows (impressions "app:<kind>").

    A kind opened from more than the user's other kinds moves up, one passed
    over moves down; each kind's rate is drawn towards the rate of every
    user's rows of that kind until it has been shown enough.
    """
    from app import impressions

    stats = {
        row.removeprefix(impressions.APP_ROW_PREFIX): (shown, opened)
        for row, (shown, opened) in impressions.row_stats(user).items()
        if row.startswith(impressions.APP_ROW_PREFIX) and shown >= APP_LEARNED_ENOUGH
    }
    if len(stats) < 2:
        return {}
    pooled = impressions.pooled_row_rates()
    rates = {}
    for kind, (shown, opened) in stats.items():
        prior = pooled.get(impressions.APP_ROW_PREFIX + kind, 0.05)
        rates[kind] = (min(opened, shown) + APP_LEARNED_PRIOR * prior) / (
            shown + APP_LEARNED_PRIOR
        )
    average = sum(rates.values()) / len(rates)
    if average <= 0:
        return {}
    return {
        kind: max(
            -APP_LEARNED_POINTS,
            min(APP_LEARNED_POINTS, APP_LEARNED_POINTS * (rate / average - 1)),
        )
        for kind, rate in rates.items()
    }


def arrange(user, page, rows, pinned=None):
    """The rows in the order silo_layout gives the Silo screens: pinned first, kinds taking turns.

    pinned: the kinds pinned at the top (APP_PINNED); how the user opens
    from each kind in the apps (app_learned_points) moves it up or down.
    """
    from collections import Counter

    if len(rows) < 2:
        return rows
    links = _links(user, [r["id"] for r in rows])
    for r in rows:
        links[r["id"]].members = [c["id"] for c in r["items"]]
    layout = [
        {"title": r["title"], "position": n, "config": {"user_collection_id": r["id"]}}
        for n, r in enumerate(rows)
    ]
    try:
        facts = silo_layout.row_facts(user, layout, links)
    except Exception:
        logger.warning("Row facts for the app's %s page", page, exc_info=True)
        facts = {}
    try:
        learned = app_learned_points(user)
    except Exception:
        logger.warning("Learned app rows for %s", user.id, exc_info=True)
        learned = {}
    for r in rows:
        points = learned.get(r["kind"])
        if points:
            fact = facts.setdefault(
                r["id"], {"points": 0, "ids": set(), "genres": Counter()}
            )
            fact["points"] = fact.get("points", 0) + points
    by_id = {r["id"]: r for r in rows}
    ordered = silo_layout.order(
        layout,
        links,
        seed=f"{user.id}|app-{page}",
        facts=facts,
        pinned=pinned or APP_PINNED.get(page),
    )
    return [by_id[r["config"]["user_collection_id"]] for r in ordered]


def tidy(rows, page):
    """The variety rules of an arranged page.

    A top10 row is ten cards (fewer: a poster row); below SMALL_ROW_FROM a
    row needs SMALL_ROW cards (prompts and spotlights apart); in the first
    KEYWORD_TOP rows at most KEYWORD_MOST keyword rows without an evidence
    line (the rest move down); Hjem keeps HOME_MOST_ROWS rows.
    """
    result = []
    for row in rows:
        if row.get("style") == "top10":
            if len(row["items"]) >= TOP10_SIZE:
                row["items"] = row["items"][:TOP10_SIZE]
            else:
                row["style"] = DEFAULT_STYLE
        result.append(row)
    result = [
        r
        for n, r in enumerate(result)
        if n < SMALL_ROW_FROM
        or len(r["items"]) >= SMALL_ROW
        or r.get("kind") in ONE_IS_ENOUGH
        or r.get("kind") in app_new.ROWS
        or r.get("kind") == "custom_list"
    ]
    top, later, count = [], [], 0
    for n, row in enumerate(result):
        bare = row.get("kind") in KEYWORD_KINDS and not row.get("subtitle")
        if n < KEYWORD_TOP and bare:
            count += 1
            if count > KEYWORD_MOST:
                later.append(row)
                continue
        top.append(row)
    result = top[:KEYWORD_TOP] + later + top[KEYWORD_TOP:]
    if page == "home":
        trimmed = []
        counted = 0
        for row in result:
            if row.get("kind") == "custom_list":
                trimmed.append(row)
            elif counted < HOME_MOST_ROWS:
                trimmed.append(row)
                counted += 1
        result = trimmed
    return result


# Rows whose reason speaks of the user's taste: none before it is known
TASTE_REASONS = (
    "new",
    "hot",
    "gems",
    "critics",
    "divided",
    "new_this_week",
    "docs_love",
    "trailers",
    "taste",
    "theme",
)


def cold(rows):
    """A page before the user's taste is known: no "til dig" in the titles, rows that need a taste out."""
    result = []
    for row in rows:
        if row.get("kind") in COLD_LEFT_OUT:
            continue
        row = {**row, "title": app_wave2.plain_name(row["title"])}
        if row.get("kind") in TASTE_REASONS:
            row.pop("reason", None)
        result.append(row)
    return result


def _not_now(user):
    from app.models import HomeDismissal

    since = timezone.now() - timedelta(days=NOT_NOW_DAYS)
    return set(
        HomeDismissal.objects.filter(
            user=user, kind=NOT_NOW_KIND, created_at__gte=since
        ).values_list("key", flat=True)
    )


def _hidden(user):
    """(blocked (type, tmdb id), content ids put off) the apps must not show now."""
    from app import not_interested

    return set(not_interested.keys(user)), _not_now(user)


def _visible_cards(cards, hidden):
    blocked, later = hidden
    return [
        c
        for c in cards
        if c["id"] not in later
        and (c["media_type"], str(c.get("tmdb_id"))) not in blocked
    ]


# "Færre som denne række": rows of a kind the user asked for less of ------------------


def _fewer_mark(stored):
    """(kind, key) of a stored "fewer rows" mark: "theme:dogs", "top10", "top10#2" (keyless)."""
    kind, sep, key = stored.partition(":")
    if sep:
        return kind, key
    kind, again, _rest = stored.partition(FEWER_ROW_AGAIN)
    return kind, again


def fewer_rows(user):
    """{base kind: asks, "kind:key": 1} of the user's "fewer rows like this" in FEWER_ROW_DAYS.

    An ask names a row by its kind and key (the theme, the seed, the person,
    the country, the decade: the row's ``reason.key``): that row is left out.
    Once for a kind, its other rows go to the bottom of the app's pages;
    asked on two different keys of a kind (or twice for a row without a
    key), every row of the kind is left out (FEWER_ROW_DROP).
    """
    from app.models import HomeDismissal

    since = timezone.now() - timedelta(days=FEWER_ROW_DAYS)
    found = {}
    for stored in HomeDismissal.objects.filter(
        user=user, kind=FEWER_ROW_KIND, created_at__gte=since
    ).values_list("key", flat=True):
        kind, key = _fewer_mark(stored)
        found[kind] = found.get(kind, 0) + 1
        if key and key != FEWER_ROW_AGAIN:
            found[f"{kind}:{key}"] = 1
    return found


# Rows the user can not ask for less of: what they asked for themselves
NOT_ADJUSTABLE = ("foryou", "continue")


def row_key(user, row):
    """The key of a row the user was shown (its reason.key), from their kept pages, or ""."""
    from app import taste_model

    keys = []
    for page in PAGES:
        for lang in LANGUAGES:
            keys.append(LAST_PAGE_KEY.format(user_id=user.id, page=page, lang=lang))
            keys.append(
                PAGE_KEY.format(
                    user_id=user.id, page=page, lang=lang, slot=taste_model.slot()
                )
            )
    for found in cache.get_many(keys).values():
        for kept in (found or {}).get("rows") or ():
            if kept.get("id") == row:
                return str((kept.get("reason") or {}).get("key") or "")
    return ""


def mark_fewer_row(user, row, key=None):
    """Ask for fewer rows like this one (by kind and key); see fewer_rows."""
    from app.models import HomeDismissal

    kind = base_kind(row)[:60]
    key = str(row_key(user, row) if key is None else key or "")[:59]
    now = timezone.now()
    since = now - timedelta(days=FEWER_ROW_DAYS)
    marks = HomeDismissal.objects.filter(user=user, kind=FEWER_ROW_KIND)
    if key:
        stored = f"{kind}:{key}"
    else:
        earlier = marks.filter(key=kind, created_at__gte=since).exists()
        if not earlier:
            marks.filter(key=kind + FEWER_ROW_AGAIN).delete()
        stored = kind + FEWER_ROW_AGAIN if earlier else kind
    HomeDismissal.objects.update_or_create(
        user=user, kind=FEWER_ROW_KIND, key=stored, defaults={"created_at": now}
    )
    # Only refresh active (non-expired) asks for this kind
    marks.filter(
        (Q(key=kind) | Q(key__startswith=f"{kind}:")) & Q(created_at__gte=since)
    ).update(created_at=now)


def unmark_fewer_row(user, row, key=None):
    """Undo: the row's own ask (keyless: both of the kind's)."""
    from app.models import HomeDismissal

    kind = base_kind(row)[:60]
    key = str(row_key(user, row) if key is None else key or "")[:59]
    stored = [f"{kind}:{key}"] if key else [kind, kind + FEWER_ROW_AGAIN]
    HomeDismissal.objects.filter(
        user=user, kind=FEWER_ROW_KIND, key__in=stored
    ).delete()


def with_fewer(rows, fewer):
    """rows with the kinds asked for less of at the bottom (in their order), or left out."""
    if not fewer:
        return rows
    kept, last = [], []
    for row in rows:
        kind = row.get("kind") or base_kind(row["id"])
        key = (row.get("reason") or {}).get("key")
        if key and fewer.get(f"{kind}:{key}"):
            continue
        asked = fewer.get(kind, 0)
        if asked >= FEWER_ROW_DROP:
            continue
        (last if asked else kept).append(row)
    return kept + last


def forget_pages(user):
    """Drop the user's kept pages of this window, so the next look builds them anew.

    The last pages (LAST_PAGE_KEY) stay: they are answered meanwhile, with
    the user's marks laid over them (_shown), while a job builds the new one.
    """
    from app import taste_model

    note_marks(user)
    slot = taste_model.slot()
    cache.delete_many(
        [
            PAGE_KEY.format(user_id=user.id, page=page, lang=lang, slot=slot)
            for page in PAGES
            for lang in LANGUAGES
        ]
    )


# The reason of rows whose title says nothing of why (kind -> sentence)
REASONS = {
    "new": gettext_noop("Nyt i Silo, udvalgt efter din smag"),
    "hot": gettext_noop("Populært lige nu, og det passer til din smag"),
    "gems": gettext_noop("Godt bedømt, men overset, og tæt på din smag"),
    "unfinished": gettext_noop("Du startede på dem, men så dem ikke færdig"),
    "series": gettext_noop("Næste film i filmserier, du er i gang med"),
    "people": gettext_noop("Nye titler med folk, du følger"),
    "friends": gettext_noop("Dine venner gav dem høje karakterer"),
    "rewatch": gettext_noop("Titler du elskede for et stykke tid siden"),
    "binge": gettext_noop("Afsluttede serier, du kan se fra start til slut"),
    "mini": gettext_noop("Serier med én sæson"),
    "truestory": gettext_noop("Bygget på virkelige begivenheder"),
    "books": gettext_noop("Bygget på bøger"),
    "awards": gettext_noop("Film der har vundet store priser"),
    "klassikere": gettext_noop("Klassikere du ikke har set endnu"),
    "boble": gettext_noop("Uden for det du plejer, men tæt nok på"),
}
# Evidence lines of keyword rows: how many such titles the user has seen
EVIDENCE = {
    "books": gettext_noop("Du har set %(n)s film og serier bygget på bøger"),
    "truestory": gettext_noop("Du har set %(n)s bygget på virkelige begivenheder"),
    "awards": gettext_noop("Du har set %(n)s prisvindere"),
    "theme": gettext_noop("Du har set %(n)s titler som disse"),
}
EVIDENCE_LEAST = 3  # seen fewer than this: no evidence line
PERSON_EVIDENCE = {
    "actor": gettext_noop("Med i %(n)s af dine film og serier"),
    "director": gettext_noop("Instruktør på %(n)s af dine film og serier"),
}


def _evidence(user, ctx, base, key):
    """ "Du har set 6 film og serier bygget på bøger" for a keyword or theme row, or None."""
    from app import discover, discover_more
    from integrations import app_wave2, silo_rows_extra

    if base in silo_rows_extra.KEYWORD_ROWS:
        where = "list_has_any(coalesce(t.keywords, []::VARCHAR[]), strs($words))"
        params = {"words": list(silo_rows_extra.KEYWORD_ROWS[base])}
    elif base == "theme" and key:
        filters = discover_more._filters_for(key)
        filters.seen = True
        where, params = discover._where(filters)
    else:
        return None
    n = app_wave2.seen_count(user, ctx, where, params)
    if n < EVIDENCE_LEAST:
        return None
    return _(EVIDENCE[base]) % {"n": n}


PREVIOUS_KEY = "app-api:previous:{user_id}:{page}:{row}:{slot}"


def _previous(user, page, row):
    """The ids a "Til dig" row held in the last window (taste_model.rotation's previous).

    Taken from the user's last page when it was built in an earlier window,
    and kept for this window, so a page built again within the window (a
    refresh, a rating) gets the same mix.
    """
    from app import taste_model

    slot = taste_model.slot()
    key = PREVIOUS_KEY.format(user_id=user.id, page=page, row=row, slot=slot)
    kept = cache.get(key)
    if kept is not None:
        return kept
    found = (
        cache.get(
            LAST_PAGE_KEY.format(
                user_id=user.id, page=page, lang=translation.get_language()
            )
        )
        or {}
    )
    built = _since(found)
    ids = []
    if built is not None and taste_model.slot(built) < slot:
        for row_found in found.get("rows") or ():
            if row_found.get("id") == row:
                ids = [c["id"] for c in row_found.get("items") or ()]
                break
    cache.set(key, ids, taste_model.ROTATION_HOURS * 3600)
    return ids


def _retitled(ctx, base, name):
    """The app's own title of a start screen row, for the time it is: (title, reason text) or None."""
    from integrations import app_wave2

    if base == "occasion":
        return (
            app_wave2.occasion_title(str(name), ctx),
            app_wave2.occasion_reason(),
        )
    if base == "rewatch" and app_wave2.comfort_time():
        return _("Gensyn med favoritter"), _("Gamle favoritter til en hyggelig stund")
    if base == "mini" and app_wave2.weekend():
        return (
            _("Serier du kan se færdig i weekenden"),
            _("Korte serier med én sæson"),
        )
    if base == "gems":
        return _("Skjulte perler du vil elske"), None
    return None


def _card_line(base):
    """A function giving a card's own line on rows of the kind, or None."""
    from integrations import app_wave2

    if base == "awards":
        return app_wave2.prize
    if base == "gems":

        def votes(title):
            n = title.vote_count or 0
            if 0 < n < app_wave2.GEM_VOTES_SHOWN:
                return _("Kun %(n)s stemmer") % {"n": n}
            return None

        return votes
    return None


def build_row(user, row, memo, ctx, skip=(), home=True, size=PAGE_ITEMS, page=None):
    """One row of a page as a dict, or None when there is nothing for it now."""
    from app import discover_more, impressions, taste_model
    from integrations import app_wave2

    kind = row.partition(":")[0]
    base = base_kind(row)
    if kind in app_rows.APP_KINDS or base in app_wave2.KINDS:
        return _app_row(user, row, ctx, skip, size, memo)
    scope = kind.partition(".")[0] if "." in kind else None
    rotating = kind in silo_collections.ROTATING
    extra = {}
    known = {}
    scoped = memo.setdefault(f"scope-{scope}", {}) if scope else memo
    people_before = set(scoped.get("people") or ())
    previous = _previous(user, page or page_of(row), row) if base == "foryou" else ()
    if kind == "after":
        found = discover_more.after_row(user, size=silo_collections.ROW_SIZE)
        if found is None:
            return None
        name = _("Efter %(title)s") % {"title": _title_text(found["seed"])}
        ids = silo_collections._ids(found["cards"])
        known = {c.title.content_id: c for c in found["cards"]}
        extra["seed"] = card_json(found["seed"], ctx=ctx)
        extra["reason"] = {
            "kind": "after",
            "text": _("Fordi du så %(title)s færdig")
            % {"title": _title_text(found["seed"])},
            "key": found["seed"].content_id,
        }
    else:
        if base in silo_collections.SHARED_TITLES:
            skip = ()
        found = silo_collections.wanted(
            user, row, previous=previous, skip=skip, memo=memo
        )
        if (
            (found is None or len(found[1]) < silo_collections.MIN_ITEMS)
            and skip
            and (rotating or not home)
        ):
            found = silo_collections.wanted(
                user, row, previous=previous, skip=(), memo=memo
            )
        if found is None:
            return None
        name, ids = found
        rich = _rich(row, ids, memo) if "." not in kind else None
        ids = list(dict.fromkeys(ids))
        clear = [cid for cid in ids if cid not in skip]
        # Rather a repeat than a row too short to keep (as the Silo rows)
        ids = (
            clear
            if len(clear) >= silo_collections.MIN_ROW_CLEAR
            else clear + [c for c in ids if c in skip]
        )
        local = row.partition(".")[2] if scope else row
        if rich is not None:
            known = {c.title.content_id: c for c in rich["cards"]}
            if kind == "because":
                extra["seed"] = card_json(rich["seed"], ctx=ctx)
                extra["reason"] = {
                    "kind": "because",
                    "text": str(name),
                    "key": rich["seed"].content_id,
                }
                if rich.get("score"):
                    extra["subtitle"] = _("Du gav den %(score)s") % {
                        "score": rich["score"]
                    }
            elif kind == "theme":
                label = str(rich.get("label") or "")
                extra["reason"] = {
                    "kind": "theme",
                    "text": str(name)
                    if not label or str(name).startswith(_("Fordi"))
                    else _("Fordi du kan lide %(theme)s") % {"theme": label.lower()},
                    "key": rich.get("key"),
                }
                extra["_key"] = rich.get("key")
            else:
                extra["reason"] = {
                    "kind": "taste",
                    "text": str(name),
                    "key": rich.get("key"),
                }
                extra["_key"] = rich.get("key")
        elif base == "because":
            seed = (scoped.get("seed-of") or {}).get(local)
            extra["reason"] = {
                "kind": "because",
                "text": str(name),
                "key": getattr(seed, "content_id", None),
            }
            if seed is not None:
                extra["seed"] = card_json(seed, ctx=ctx)
        elif base == "theme":
            key = (scoped.get("theme-of") or {}).get(local)
            extra["reason"] = {"kind": "theme", "text": str(name), "key": key}
            extra["_key"] = key
        elif base == "taste":
            key = (scoped.get("taste-of") or {}).get(local)
            extra["reason"] = {"kind": "taste", "text": str(name), "key": key}
            extra["_key"] = key
        elif base in ("listed", "two"):
            extra["reason"] = {
                "kind": {"two": "friend"}.get(base, base),
                "text": str(name),
            }
        elif base in REASONS:
            extra["reason"] = {"kind": base, "text": _(REASONS[base])}
        if base in ("actor", "director"):
            person = set(scoped.get("people") or ()) - people_before
            if person:
                person_id = str(next(iter(person)))
                extra["person"] = {"tmdb_id": person_id}
                about = (scoped.get("person-of") or {}).get(
                    "c" if base == "actor" else "d"
                )
                text = (
                    _(PERSON_EVIDENCE[base]) % {"n": about[2]}
                    if about and about[0] == person_id and about[2]
                    else str(name)
                )
                extra["reason"] = {"kind": base, "text": text, "key": person_id}
                if about and about[2]:
                    extra["subtitle"] = text
        if base in EVIDENCE:
            try:
                line = _evidence(
                    user, ctx, base, (extra.get("reason") or {}).get("key")
                )
            except Exception:
                logger.info("Evidence for %s", row, exc_info=True)
                line = None
            if line and "subtitle" not in extra:
                extra["subtitle"] = line
        retitled = _retitled(ctx, base, name)
        if retitled is not None:
            name, why = retitled
            if why:
                prev_key = (extra.get("reason") or {}).get("key")
                extra["reason"] = {"kind": base, "text": str(why)}
                if prev_key:
                    extra["reason"]["key"] = prev_key
    if not rotating and base not in silo_collections.KEEP_ORDER:
        # The first screen turns every hour, as on the Silo rows
        ids = impressions.freshen(user, row, ids, taste_model.slot())
    items = _cards_for(ids[:size], ctx, known, short=True, because=_card_line(base))
    if len(items) < silo_collections.MIN_ITEMS:
        return None
    if extra.get("reason") is not None and not extra["reason"].get("key"):
        extra["reason"].pop("key", None)
    return {
        "id": row,
        "kind": base,
        "title": str(name),
        "style": style_of(row),
        "items": items,
        "lifetime_seconds": lifetime_seconds(row),
        **extra,
    }


def _app_row(user, row, ctx, skip=(), size=PAGE_ITEMS, memo=None):
    """One of the apps' own rows (app_rows.app_row, app_wave2) as a dict, or None."""
    found = app_rows.app_row(user, row, ctx, size, memo)
    if found is None:
        return None
    base = base_kind(row)
    if isinstance(found, dict):
        # A whole row (new episodes, the taste test, mood chips): its own cards
        items = found.get("items") or ()
        clear = [c for c in items if c["id"] not in skip]
        if len(clear) >= min(len(items), silo_collections.MIN_ROW_CLEAR):
            items = clear
        least = 1 if base in ONE_IS_ENOUGH else silo_collections.MIN_ITEMS
        if len(items) < least:
            return None
        return {
            "style": style_of(row),
            "lifetime_seconds": lifetime_seconds(row),
            **found,
            "id": row,
            "kind": base,
            "items": list(items)[:size],
        }
    name, ids, known, extra = found
    callout = extra.pop("callout", None)
    because = extra.pop("_because", None) or {}
    facts = extra.pop("_facts", None) or {}
    by_ratings = extra.pop("_because_ratings", False)
    every = list(dict.fromkeys(ids))
    # The row's own titles before those other rows show (as build_row)
    clear = [cid for cid in every if cid not in skip]
    if len(clear) < silo_collections.MIN_ROW_CLEAR:
        clear += [cid for cid in every if cid in skip]
    items = _cards_for(clear[:size], ctx, known, short=True)
    if callout:
        items = [{**c, "because": callout} for c in items]
    if because or facts:
        items = [
            {
                **c,
                **facts.get(c["id"], {}),
                "because": str(because[c["id"]])
                if c["id"] in because
                else c["because"],
            }
            for c in items
        ]
    if by_ratings:
        for c in items:
            ratings = c.get("ratings") or {}
            if (
                ratings.get("rt_critics") is not None
                and ratings.get("rt_audience") is not None
            ):
                c["because"] = _(
                    "Kritikerne %(critics)s %%, publikum %(audience)s %%"
                ) % {
                    "critics": ratings["rt_critics"],
                    "audience": ratings["rt_audience"],
                }
    least = 1 if base in ONE_IS_ENOUGH else silo_collections.MIN_ITEMS
    if len(items) < least:
        return None
    if extra.get("reason") is not None and not extra["reason"].get("key"):
        extra["reason"].pop("key", None)
    return {
        "id": row,
        "kind": base,
        "title": str(name),
        "style": extra.pop("style", None) or style_of(row),
        "items": items,
        "lifetime_seconds": lifetime_seconds(row),
        **{k: v for k, v in extra.items() if v is not None},
    }


HERO_FIRST_SCREEN = (
    10  # a hero title leaves the first this many cards of the rows below
)


def _with_backdrop(items):
    return next((c for c in items or () if c.get("backdrop")), None)


def _hero(user, rows, ctx, page="home"):
    """The top of the screen: a few strong picks from different places, each with its callout.

    Today's pick (for the page's type), the newest new title for the user, a
    friend's 9 or 10, what follows the title just finished, a new episode;
    then the best of "Til dig" with a backdrop not shown last window.
    """
    from app import discover, discover_more
    from integrations import app_wave2

    hero = []
    taken = set()

    def add(card, callout, **more):
        if card is None or card["id"] in taken or len(hero) >= HERO_SIZE:
            return
        taken.add(card["id"])
        points = more.pop("why", None)
        if points is None:
            points = []
            if callout:
                points.append(str(callout))
            because = card.get("because")
            if because and str(because) not in points:
                points.append(str(because))
        hero.append(
            {
                **card,
                "callout": str(callout) if callout else None,
                "why": points,
                **more,
            }
        )

    scope = page if page in ("movie", "tv") else None
    try:
        with discover.media_scope(scope):
            pick = discover_more.daily_pick(user)
    except Exception:
        logger.warning("Daily pick for the app", exc_info=True)
        pick = None
    if pick is not None:
        why = pick.get("why") or {}
        points = [str(p) for p in why.get("points") or ()]
        add(
            card_json(pick["card"].title, pick["card"], ctx),
            points[0] if points else _("Dagens bud til dig"),
            why=points,
        )
    by_kind = {}
    for row in rows:
        by_kind.setdefault(row.get("kind"), row)
    new = by_kind.get("new") or by_kind.get("new_this_week")
    if new is not None:
        newest = sorted(
            (c for c in new["items"] if c.get("backdrop")),
            key=lambda c: c.get("added_at") or "",
            reverse=True,
        )
        add(newest[0] if newest else None, _("Nyt i Silo til dig"))
    loved = None
    for row in rows:
        for card in row["items"]:
            best = max(
                (f for f in card.get("friends") or () if (f.get("rating") or 0) >= 9),
                key=lambda f: f["rating"],
                default=None,
            )
            if best is not None and card.get("backdrop") and not card.get("seen"):
                loved = (card, best)
                break
        if loved:
            break
    if loved is not None:
        add(
            loved[0],
            _("%(name)s gav den %(score)s")
            % {"name": loved[1]["name"], "score": loved[1]["rating"]},
        )
    follow = by_kind.get("just_watched") or by_kind.get("after")
    if follow is not None and follow.get("seed"):
        add(
            _with_backdrop(follow["items"]),
            _("Fordi du lige så %(title)s") % {"title": follow["seed"]["title"]},
        )
    episodes = by_kind.get("new_episodes")
    if episodes is not None:
        add(_with_backdrop(episodes["items"]), _("Nyt afsnit"))
    foryou = by_kind.get("foryou")
    for item in (foryou or {}).get("items") or ():
        if item.get("backdrop"):
            add(
                item,
                _("Udvalgt til dig")
                if app_wave2.taste_known(ctx)
                else _("Populært i Silo"),
            )
    hero = hero[:HERO_SIZE]
    # The hero's plots whole (row cards have them cut)
    titles = silo_catalog.get_many([h["id"] for h in hero]) if hero else {}
    for card in hero:
        title = titles.get(card["id"])
        if title is not None:
            card["overview"] = _overview(title)
    return hero


def _clear_of_hero(rows, hero):
    """Hero titles leave the first screen of the rows below.

    A long row moves them to its end; a short one leaves them out while it
    keeps enough cards. A Top 10 keeps its ranking.
    """
    ids = {h["id"] for h in hero}
    if not ids:
        return rows
    for row in rows:
        items = row["items"]
        moved = [c for c in items[:HERO_FIRST_SCREEN] if c["id"] in ids]
        if not moved or row.get("style") == "top10":
            continue
        kept = [c for c in items if c["id"] not in ids]
        if len(items) > HERO_FIRST_SCREEN + len(moved):
            row["items"] = kept + moved
        elif len(kept) >= (
            1 if row.get("kind") in ONE_IS_ENOUGH else silo_collections.MIN_ITEMS
        ):
            row["items"] = kept
    return rows


def build_new_page(user):
    """The "Nyt og kommende" page (integrations.app_new)."""
    ctx = _context(user)
    rows = app_new.build_rows(user, ctx)
    rows = dedupe(spread_styles(with_fewer(rows, fewer_rows(user))), first=0)
    return {
        "page": "new",
        "lang": translation.get_language(),
        "catalog_ready": silo_catalog.has_index(user),
        "taste_known": app_wave2.taste_known(ctx),
        "generated_at": timezone.now().isoformat(),
        "hero": [],
        "rows": rows,
    }


def _custom_list_rows(user, page, ctx):  # noqa: ARG001
    """Build poster rows for the user's show_on_home custom lists matching [page]."""
    from django.db.models import Q

    from integrations import app_more
    from lists.models import CustomList

    if page not in ("home", "movie", "tv"):
        return []
    lists = (
        CustomList.objects.filter(
            Q(owner=user) | Q(collaborators=user), show_on_home=True
        )
        .distinct()
        .order_by("name")
    )
    out = []
    for cl in lists:
        entries = list(app_more.ordered_entries(cl).select_related("item")[:30])
        if not entries:
            continue
        items = [e.item for e in entries]
        if page in ("movie", "tv"):
            ai_mt = (cl.ai_filters or {}).get("media_type") if cl.is_ai else None
            if ai_mt in ("movie", "tv") and ai_mt != page:
                continue
            items = [i for i in items if i.media_type == page]
            if not items:
                continue
        cards = app_more._item_cards(user, items)
        if not cards:
            continue
        out.append(
            {
                "id": f"custom_list:{cl.id}",
                "kind": "custom_list",
                "title": cl.name,
                "subtitle": str(_("AI-liste")) if cl.is_ai else None,
                "style": "poster",
                "items": cards,
                "lifetime_seconds": 3 * 3600,
                "browsable": True,
            }
        )
    return out


def build_page(user, page):
    """The whole page (a JSON-ready dict) in the active language."""
    from integrations import app_more

    if page == "new":
        return build_new_page(user)
    started = time.monotonic()
    ctx = _context(user)
    memo = {}
    home = page == "home"
    rows = []
    shown = set()
    timings = []
    with silo_ratings.one_map():
        for row in PAGES[page]:
            row_started = time.monotonic()
            try:
                found = build_row(
                    user, row, memo, ctx, skip=shown, home=home, page=page
                )
            except Exception:
                logger.warning(
                    "App row %s for %s could not be worked out",
                    row,
                    user.id,
                    exc_info=True,
                )
                continue
            finally:
                timings.append((time.monotonic() - row_started, row))
            if found is None:
                continue
            rows.append(found)
            shown |= {c["id"] for c in found["items"]}
        try:
            rows.extend(_custom_list_rows(user, page, ctx))
        except Exception:
            logger.warning("Custom list rows for %s failed", user.id, exc_info=True)
        known = app_wave2.taste_known(ctx)
        if not known:
            rows = cold(rows)
        try:
            rows = arrange(user, page, rows, pinned=None if known else COLD_PINNED)
        except Exception:
            logger.warning("App row order for %s", user.id, exc_info=True)
        rows = dedupe_rows(with_fewer(rows, fewer_rows(user)))
        tidied = tidy(rows, page)
        if page in ("home", "movie", "tv"):
            from app import impressions

            rows = impressions.optimize_page_sequence(
                tidied,
                user=user,
                pinned_kinds=APP_PINNED.get(page, ()) if known else COLD_PINNED,
                pinned_head=1,
                visible_k=10,
            )
        else:
            rows = spread_styles(tidied)
        rows = dedupe(rows)
        extra = {}
        if page in app_catalog.TYPES:
            try:
                extra["catalog"] = {
                    "type": page,
                    "total": app_catalog.total(user, page, ctx),
                }
                genres = app_catalog.genres_row(user, page, ctx)
            except Exception:
                logger.warning("App genre row for %s", user.id, exc_info=True)
                genres = None
            if genres is not None:
                rows.insert(min(GENRES_ROW_POSITION, len(rows)), genres)
            try:
                brand_row = app_more.brand_row(user, page)
            except Exception:
                logger.warning("App brand row for %s", user.id, exc_info=True)
                brand_row = None
            if brand_row is not None:
                rows.insert(min(BRANDS_ROW_POSITION, len(rows)), brand_row)
        hero = _hero(user, rows, ctx, page)
        if not known:
            hero = [
                {**h, "callout": app_wave2.plain_name(h["callout"])}
                if h.get("callout")
                else h
                for h in hero
            ]
        rows = _clear_of_hero(rows, hero)
    slowest = ", ".join(
        f"{row} {seconds:.2f}" for seconds, row in sorted(timings, reverse=True)[:5]
    )
    logger.info(
        "App page %s for %s: %d rows in %.1f s (slowest: %s)",
        page,
        user.id,
        len(rows),
        time.monotonic() - started,
        slowest,
    )
    return {
        "page": page,
        "lang": translation.get_language(),
        "catalog_ready": silo_catalog.has_index(user),
        "taste_known": known,
        "generated_at": timezone.now().isoformat(),
        "hero": hero,
        "rows": rows,
        **extra,
    }


def _public(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


def finished_since(user, since):
    """{(media type, tmdb id)} of films and series the user finished after since (a datetime)."""
    from django.db.models import Max

    from app.models import TV, Movie

    if since is None:
        return set()
    films = Movie.objects.filter(
        user=user, item__source="tmdb", status=COMPLETED
    ).filter(Q(end_date__gte=since) | Q(end_date__isnull=True, created_at__gte=since))
    found = {("movie", str(m)) for m in films.values_list("item__media_id", flat=True)}
    series = (
        TV.objects.filter(user=user, item__source="tmdb", status=COMPLETED)
        .annotate(last=Max("seasons__episodes__end_date"))
        .filter(Q(last__gte=since) | Q(last__isnull=True, created_at__gte=since))
    )
    found |= {("tv", str(m)) for m in series.values_list("item__media_id", flat=True)}
    return found


def _since(found):
    """When a cached page or row was built (an aware datetime), or None."""
    try:
        return datetime.fromisoformat(
            found.get("generated_at") or found.get("_built") or ""
        )
    except (TypeError, ValueError):
        return None


def _without_finished(items, finished, kind):
    if not finished or kind in KEEPS_FINISHED:
        return items
    return [
        c for c in items if (c.get("media_type"), str(c.get("tmdb_id"))) not in finished
    ]


def _shown(found, hidden, fewer=None, finished=None):
    """A cached page or row with what the user put away (or finished) since left out.

    fewer: fewer_rows(), laid over a kept page (rows asked for less of go down or out).
    finished: finished_since() the page was built: those titles leave its rows
    (rows of titles to watch again keep them).
    """
    if "rows" in found:
        rows = []
        for row in with_fewer(found["rows"], fewer):
            items = _without_finished(
                _visible_cards(row["items"], hidden), finished, row.get("kind")
            )
            # "Nyt og kommende" shows a row of one new episode; others need a few
            least = (
                1
                if row.get("kind") in app_new.ROWS or row.get("kind") in ONE_IS_ENOUGH
                else silo_collections.MIN_ITEMS
            )
            if len(items) >= least:
                rows.append(_public({**row, "items": items}))
        hero = _without_finished(
            _visible_cards(found["hero"], hidden), finished, "hero"
        )
        return {**found, "hero": hero, "rows": rows}
    items = _without_finished(
        _visible_cards(found["items"], hidden), finished, found.get("kind")
    )
    return _public({**found, "items": items, "total": len(items)})


def note_marks(user):
    """The user's served pages changed (a mark, a title finished): page_version moves on."""
    import uuid

    cache.set(MARKS_KEY.format(user_id=user.id), uuid.uuid4().hex[:12], None)


def page_version(user, page, lang):
    """A short version of the page the user would be served now, without building it.

    It changes when a new window's page is kept, when the user marks or
    finishes something, and when the page would be built anew.
    """
    current, last = _page_keys(user, page, lang)
    found = cache.get(current) or cache.get(last) or {}
    marks = cache.get(MARKS_KEY.format(user_id=user.id)) or ""
    finished = sorted(finished_since(user, _since(found))) if found else []
    text = f"{found.get('generated_at') or ''}|{marks}|{finished}|{bool(cache.get(current))}"
    if page == "home":
        from integrations import app_social

        text += f"|{app_social.recs_marker(user)}"
    return {
        "page": page,
        "version": hashlib.sha1(text.encode()).hexdigest()[:16],  # noqa: S324 - not for security
        "generated_at": found.get("generated_at"),
    }


def note_active(user, lang):
    """Remember that the user fetched an app page (for prebuild_next_window).

    Each user has a key of their own (ACTIVE_USER_KEY), written at most every
    ACTIVE_NOTE_SECONDS; the shared index of user ids (ACTIVE_KEY) is only
    written when the user is not in it, so concurrent requests of different
    users do not overwrite each other's entries.
    """
    now = time.time()
    key = ACTIVE_USER_KEY.format(user_id=user.id)
    seen, langs = cache.get(key) or (0, [])
    if now - seen < ACTIVE_NOTE_SECONDS and lang in langs:
        return
    cache.set(key, (now, sorted({*langs, lang})), ACTIVE_DAYS * 24 * 3600)
    index = cache.get(ACTIVE_KEY) or set()
    if user.id not in index:
        cache.set(ACTIVE_KEY, {*index, user.id}, None)


def active_users():
    """{user id: (last page fetch, [languages])} of the users active in ACTIVE_DAYS."""
    index = cache.get(ACTIVE_KEY) or set()
    if not index:
        return {}
    keys = {ACTIVE_USER_KEY.format(user_id=uid): uid for uid in index}
    found = cache.get_many(list(keys))
    cutoff = time.time() - ACTIVE_DAYS * 24 * 3600
    return {keys[k]: tuple(v) for k, v in found.items() if v and v[0] >= cutoff}


def prebuild_next_window(minutes_ahead=15):
    """Build the next window's pages of users active lately, before the window starts.

    Run ~10 minutes before a window flips (Celery beat). Returns how many
    pages were built. A user whose page is kept already is skipped. The
    pages are built as at the window's start (taste_model.building_for):
    "Til dig"'s mix and the time-of-day rows are the window's.
    """
    from django.contrib.auth import get_user_model

    from app import taste_model

    now = timezone.now()
    window = taste_model.ROTATION_HOURS * 3600
    start = (int(now.timestamp()) // window + 1) * window
    if start - now.timestamp() > minutes_ahead * 60:
        return 0
    when = datetime.fromtimestamp(start + 60, tz=UTC)
    active = active_users()
    index = cache.get(ACTIVE_KEY) or set()
    quiet = index - set(active)
    if quiet:
        # Users gone quiet leave the index (read again: one may have come back meanwhile)
        cache.set(ACTIVE_KEY, (cache.get(ACTIVE_KEY) or set()) - quiet, None)
    users = get_user_model().objects.filter(id__in=list(active), is_active=True)
    built = 0
    for user in users:
        for lang in active[user.id][1] or ["da"]:
            for page in PREBUILD_PAGES:
                with translation.override(lang), taste_model.building_for(when):
                    current, _last = _page_keys(user, page, lang)
                    if cache.get(current) is not None:
                        continue
                    try:
                        found = build_page(user, page)
                    except Exception:
                        logger.warning(
                            "Prebuilding app page %s for %s",
                            page,
                            user.id,
                            exc_info=True,
                        )
                        continue
                    cache.set(current, found, window + 15 * 60)
                    last_key = LAST_PAGE_KEY.format(
                        user_id=user.id, page=page, lang=lang
                    )
                    cache.set(last_key, found, LAST_PAGE_SECONDS)
                    built += 1
    return built


def _page_keys(user, page, lang):
    from app import taste_model

    current = PAGE_KEY.format(
        user_id=user.id, page=page, lang=lang, slot=taste_model.slot()
    )
    last = LAST_PAGE_KEY.format(user_id=user.id, page=page, lang=lang)
    return current, last


def store_page(user, page):
    """Build the page in the active language and keep it for the window and as the last one."""
    from app import taste_model

    current, last = _page_keys(user, page, translation.get_language())
    found = build_page(user, page)
    cache.set(current, found, taste_model.ROTATION_HOURS * 3600)
    cache.set(last, found, LAST_PAGE_SECONDS)
    return found


def take_lock(user, page, lang):
    """The page's build lock with a token of this build's own, or None when another holds it."""
    import uuid

    token = uuid.uuid4().hex
    lock = BUILD_LOCK_KEY.format(user_id=user.id, page=page, lang=lang)
    return token if cache.add(lock, token, BUILD_LOCK_SECONDS) else None


def release_lock(user_id, page, lang, token):
    """Free the page's build lock, only when this build still holds it (token)."""
    lock = BUILD_LOCK_KEY.format(user_id=user_id, page=page, lang=lang)
    held = cache.get(lock)
    # A job queued before locks had tokens (token None) frees only an old lock (1)
    mine = held == token if token is not None else held in (1, "1")
    if mine:
        cache.delete(lock)


def rebuild_soon(user, pages=PREBUILD_PAGES):
    """Build the user's pages again in the background, Hjem first (their current window's)."""
    from integrations import tasks

    langs = (active_users().get(user.id) or (0, []))[1] or [
        translation.get_language() or "da"
    ]
    for page in pages:
        for lang in langs:
            token = take_lock(user, page, lang)
            if token is not None:
                transaction.on_commit(
                    lambda page=page, lang=lang, token=token: (
                        tasks.app_api_build_page.delay(user.id, page, lang, token)
                    )
                )


def react(user):
    """Something that changes the user's taste happened: their pages are made anew now.

    The kept pages of the window are dropped (the last ones are answered
    meanwhile, with the change laid over them) and page_version moves on.
    """
    forget_pages(user)
    rebuild_soon(user)


def cached_page(user, page, refresh=False):
    """The page from the cache.

    A user's first page is built while they wait. After that, when a new
    "Til dig" window starts, the last page is answered at once and a Celery
    job builds the new one; a lock keeps one build per user and page at a
    time, so a cold start never runs several heavy builds side by side.
    The lock holds a token: only the build that took it frees it.
    """
    from integrations import tasks

    lang = translation.get_language()
    current, last = _page_keys(user, page, lang)
    found = None if refresh else cache.get(current)
    if found is not None:
        return found
    stale = None if refresh else cache.get(last)
    if stale is not None:
        token = take_lock(user, page, lang)
        if token is not None:
            tasks.app_api_build_page.delay(user.id, page, lang, token)
        return stale
    token = take_lock(user, page, lang)
    if token is None:
        # Another request is building this user's first page: wait briefly for it.
        for _attempt in range(BUILD_WAIT_STEPS):
            time.sleep(BUILD_WAIT_SECONDS)
            found = cache.get(current)
            if found is not None:
                return found
    try:
        return store_page(user, page)
    finally:
        if token is not None:
            release_lock(user.id, page, lang, token)


def page_of(row):
    """The page a row id belongs to."""
    if row in app_new.ROWS:
        return "new"
    kind = row.partition(":")[0]
    scope = kind.partition(".")[0] if "." in kind else ""
    if scope in ("movie", "tv"):
        return scope
    if kind in silo_collections.LIBRARY_ROWS:
        return silo_collections.LIBRARY_ROWS[kind][0]
    return "home"


def _more_ids(user, row, page_row, ctx, size):
    """Content ids beyond a page row's own, for the full row: ([ids], {content id: Card})."""
    from app import discover, discover_more, taste_model

    kind = row.partition(":")[0]
    scope, _sep, base = kind.rpartition(".")
    scope = scope or None
    if kind in app_rows.APP_KINDS or base in app_wave2.KINDS:
        found = app_rows.app_row(user, row, ctx, size)
        if isinstance(found, dict):
            return [c["id"] for c in found.get("items") or ()], {}
        return (found[1], found[2]) if found else ([], {})
    with discover.media_scope(scope):
        if base.startswith("foryou"):
            media_type = silo_collections.LIBRARY_ROWS.get(kind, (None,))[0]
            return taste_model.rotation(user, media_type, size), {}
        if base == "after":
            found = discover_more.after_row(user, size=size)
            return _with_cards(found["cards"] if found else ())
        if base == "because" and page_row.get("seed") and not scope:
            seed = silo_catalog.get(page_row["seed"]["id"])
            if seed is None:
                return [], {}
            picked = discover_more._alike_titles(user, ctx, seed, limit=size)
            return _with_cards(discover.cards(picked, ctx))
        if base in ("taste", "theme") and not scope and page_row.get("_key"):
            made = (
                discover_more.taste_rows(user, size=size)
                if base == "taste"
                else discover_more.theme_rows(user, size=size)
            )
            for found in made:
                if found.get("key") == page_row["_key"]:
                    return _with_cards(found["cards"])
            return [], {}
        if base == "gems":
            return _with_cards(discover.hidden_gems(user, limit=size))
        if base in silo_collections.OPDAG_PRESETS:
            return _with_cards(discover_more.preset_row(user, base, limit=size))
        if base == "friends":
            return [
                r["silo"].content_id
                for r in discover.friends_favourites(user, limit=size)
                if r.get("silo")
            ], {}
        if base == "top":
            return [
                r["silo"].content_id
                for r in discover.server_top(user, "all", limit=size)
                if r.get("silo")
            ], {}
    found = silo_collections.wanted(user, row, memo={})
    return (list(found[1]) if found else []), {}


def _with_cards(cards):
    cards = list(cards or ())
    return silo_collections._ids(cards), {c.title.content_id: c for c in cards}


def build_full_row(user, row):
    """One row with up to FULL_ITEMS cards: the page's cards first, then the rest of the row."""
    ctx = _context(user)
    page = page_of(row)
    page_row = next(
        (r for r in cached_page(user, page)["rows"] if r["id"] == row),
        None,
    )
    if page_row is None:
        # Not on the page now (too few titles there, or not a row of the page)
        if row not in PAGES[page]:
            return None
        page_row = build_row(user, row, {}, ctx, size=FULL_ITEMS)
        if page_row is None:
            return None
    try:
        more, known = _more_ids(user, row, page_row, ctx, FULL_ITEMS)
    except Exception:
        logger.warning("Full app row %s for %s", row, user.id, exc_info=True)
        more, known = [], {}
    have = [c["id"] for c in page_row["items"]]
    have_set = set(have)
    rest = [cid for cid in dict.fromkeys(more) if cid not in have_set]
    items = page_row["items"] + _cards_for(rest[: FULL_ITEMS - len(have)], ctx, known)
    return {**page_row, "items": items[:FULL_ITEMS], "total": len(items[:FULL_ITEMS])}


# Views -------------------------------------------------------------------------------


def _flag(request, name):
    return request.GET.get(name) in ("1", "true", "yes")


@_guarded
@require_GET
def page_view(request):
    """The rows of the start screen ("home") or a library page ("movie", "tv")."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    page = request.GET.get("page") or "home"
    if page not in PAGES:
        return _error("unknown_page", 400)
    note_active(user, translation.get_language())
    found = cached_page(user, page, refresh=_flag(request, "refresh"))
    finished = finished_since(user, _since(found))
    shown = _shown(found, _hidden(user), fewer_rows(user), finished)
    if page == "home":
        from integrations import app_social

        shown = app_social.with_friend_recs(user, shown)
    return JsonResponse(shown)


@_guarded
@require_GET
def page_version_view(request):
    """A cheap version of a page, for the apps to poll on resume: {"page", "version", "generated_at"}."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    page = request.GET.get("page") or "home"
    if page not in PAGES:
        return _error("unknown_page", 400)
    return JsonResponse(page_version(user, page, translation.get_language()))


@_guarded
@require_GET
def row_view(request, row_id):
    """One row of a page with up to FULL_ITEMS cards, for full-screen browsing."""
    from app import taste_model

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    if row_id.startswith("person:"):
        return _person_row(request, user, row_id)
    if row_id.startswith("brand:"):
        from integrations import app_more

        found = app_more.brand_full_row(user, row_id)
        if found is None:
            return _error("empty_row", 404)
        return JsonResponse(_shown(found, _hidden(user)))
    if row_id.startswith("custom_list:"):
        from integrations import app_more
        from lists.models import CustomList

        try:
            list_id = int(row_id.split(":", 1)[1])
        except (ValueError, IndexError):
            return _error("unknown_row", 404)
        cl = (
            CustomList.objects.filter(pk=list_id)
            .filter(Q(owner=user) | Q(collaborators=user))
            .distinct()
            .first()
        )
        if cl is None:
            return _error("unknown_row", 404)
        entries = list(app_more.ordered_entries(cl).select_related("item")[:120])
        items = [e.item for e in entries]
        cards = app_more._item_cards(user, items) if items else []
        if not cards:
            return _error("empty_row", 404)
        found = {
            "id": row_id,
            "kind": "custom_list",
            "title": cl.name,
            "subtitle": str(_("AI-liste")) if cl.is_ai else None,
            "style": "poster",
            "items": cards,
            "total": len(cards),
            "browsable": True,
        }
        return JsonResponse(_shown(found, _hidden(user)))
    page = request.GET.get("page") or page_of(row_id)
    if page not in PAGES or row_id not in PAGES[page]:
        return _error("unknown_row", 404)
    if page == "new":
        # The page's rows are whole already (up to app_new.MOST cards)
        found = next(
            (r for r in cached_page(user, "new")["rows"] if r["id"] == row_id), None
        )
        if found is None:
            return _error("empty_row", 404)
        return JsonResponse(
            _shown({**found, "total": len(found["items"])}, _hidden(user))
        )
    key = ROW_KEY.format(
        user_id=user.id,
        row=row_id,
        lang=translation.get_language(),
        slot=taste_model.slot(),
    )
    found = None if _flag(request, "refresh") else cache.get(key)
    if found is None:
        found = build_full_row(user, row_id)
        if found is None:
            return _error("empty_row", 404)
        found["_built"] = timezone.now().isoformat()
        cache.set(key, found, taste_model.ROTATION_HOURS * 3600)
    finished = finished_since(user, _since(found))
    return JsonResponse(_shown(found, _hidden(user), finished=finished))


def _tracked(user, media_type, tmdb_id):
    from app.models import TV, Movie

    model = Movie if media_type == "movie" else TV
    return (
        model.objects.filter(
            user=user,
            item__source="tmdb",
            item__media_type=media_type,
            item__media_id=str(tmdb_id),
        )
        .order_by("-created_at")
        .first()
    )


def _people(pairs):
    return [{"tmdb_id": str(p[0]), "name": p[1]} for p in pairs or () if len(p) >= 2]


def _recommends(title):
    from users.models import SiloTitle

    key = f"title-recommends:v1:{title.content_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    found = (
        SiloTitle.objects.filter(content_id=title.content_id)
        .values_list("recommends", flat=True)
        .first()
    )
    result = []
    for entry in found or ():
        media_type, _sep, tmdb_id = str(entry).partition(":")
        if media_type in ("movie", "tv") and tmdb_id:
            result.append({"media_type": media_type, "media_id": tmdb_id})
    cache.set(key, result, 30 * 60)
    return result


@_guarded
@require_GET
def title_view(request, content_id):
    """A title's page in the apps."""
    from app import discover
    from friends import services as friend_services
    from integrations import app_more

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    title = silo_catalog.get(content_id)
    if title is None:
        return _error("unknown_title", 404)
    ctx = _context(user)
    card = discover.cards([title], ctx)[0]
    found = card_json(title, card, ctx)
    found.update(
        {
            "cast": _people(title.cast),
            "directors": _people(title.directors),
            "collection": {"id": title.collection_id, "name": title.collection_name}
            if title.collection_id
            else None,
            "countries": list(title.countries or ()),
            "keywords": list(title.keywords or ()),
            "in_silo": content_id in silo_catalog.visible_among(user, [content_id]),
            "not_for_me": (title.media_type, title.tmdb_id) in ctx.blocked,
            "ratings_detail": silo_ratings.detail(content_id),
        }
    )
    try:
        friends = friend_services.friends_on_title(
            user, title.media_type, title.tmdb_id, "tmdb"
        )
    except Exception:
        logger.warning("Friends on %s", content_id, exc_info=True)
        friends = []
    found["friends_activity"] = [
        {
            "name": f["name"],
            "rating": float(f["score"]) if f["score"] is not None else None,
            "status": str(f["status"]),
        }
        for f in friends
    ]
    mine = _tracked(user, title.media_type, title.tmdb_id)
    found["mine"] = {
        "score": float(mine.score) if mine and mine.score is not None else None,
        "status": mine.status if mine else None,
    }
    try:
        alike = discover.more_like_this(
            user, title.media_type, title.tmdb_id, _recommends(title), limit=20
        )
    except Exception:
        logger.warning("More like %s for the app", content_id, exc_info=True)
        alike = []
    found["more_like_this"] = [card_json(c.title, c, ctx) for c in alike][:20]
    found.update(app_more.title_extras(user, title, ctx, entry=mine))
    return JsonResponse(found)


def _small(title):
    if title is None:
        return None
    return {
        "id": title.content_id,
        "media_type": title.media_type,
        "tmdb_id": title.tmdb_id,
        "title": _title_text(title),
        "year": title.year,
        "poster": title.image or None,
    }


@_guarded
@require_GET
def why_view(request, content_id):
    """Why a title is suggested to the user."""
    from app import ai_text, discover_more

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    title = silo_catalog.get(content_id)
    if title is None:
        return _error("unknown_title", 404)
    why = discover_more.why(user, title)
    found = {
        "id": content_id,
        "match": why.get("match"),
        "points": [str(p) for p in why.get("points") or ()],
        "like": _small(why.get("like")),
        "also": _small(why.get("also")),
        "friends": why.get("friends"),
        "rating": why.get("rating"),
        "votes": why.get("votes"),
        "picked": bool(why.get("picked")),
    }
    if _flag(request, "ai"):
        try:
            found["sentence"] = ai_text.why_sentence(user, title, why)
        except Exception:
            logger.warning("Why sentence for %s", content_id, exc_info=True)
            found["sentence"] = None
    return JsonResponse(found)


# Feedback ----------------------------------------------------------------------------

ACTIONS = (
    "not_for_me",
    "undo_not_for_me",
    "rate",
    "watchlist_add",
    "watchlist_remove",
    "not_now",
    "seen",
)
ROW_ACTIONS = ("fewer_row", "undo_fewer_row")


def _score(value):
    try:
        score = round(float(value), 1)
    except (TypeError, ValueError):
        return None
    if not 0 <= score <= 10:
        return None
    return score


def _track(user, title, **fields):
    """Track a title not tracked yet, through the same form the title page posts."""
    from app import tracking

    tracking.track_media(user, title.media_type, title.tmdb_id, "tmdb", fields)


def _unwatch_in_silo(user, content_id):
    """Take a title off the user's Silo watchlist; quietly nothing without Silo."""
    from integrations import silo

    client = silo.client_for(user)
    if client is None:
        return
    try:
        client.delete(f"/watchlist/{content_id}")
    except silo.SiloError as error:
        logger.info("Silo watchlist removal of %s: %s", content_id, error)


def apply_feedback(user, action, title, value=None):
    """Do what the user did in the app; returns an error code or None."""
    from app import discover, not_interested
    from app.models import HomeDismissal, Status

    media_type, tmdb_id = title.media_type, title.tmdb_id
    if action == "not_for_me":
        not_interested.mark(
            user, media_type, tmdb_id, title.title_en, title.image or ""
        )
    elif action == "undo_not_for_me":
        not_interested.unmark(user, media_type, tmdb_id)
    elif action == "not_now":
        HomeDismissal.objects.update_or_create(
            user=user,
            kind=NOT_NOW_KIND,
            key=title.content_id[:120],
            defaults={"created_at": timezone.now()},
        )
    elif action == "watchlist_add":
        if not discover.plan(user, media_type, tmdb_id):
            return "tmdb_failed"
    elif action == "watchlist_remove":
        entry = _tracked(user, media_type, tmdb_id)
        if entry is not None and entry.status == Status.PLANNING.value:
            entry.delete()
            discover.forget_context(user)
            transaction.on_commit(lambda: _unwatch_in_silo(user, title.content_id))
    elif action == "rate":
        score = _score(value)
        if score is None:
            return "bad_value"
        entry = _tracked(user, media_type, tmdb_id)
        if entry is not None:
            entry.score = score or None
            entry.save()
        elif score:
            _track(user, title, status=Status.COMPLETED.value, score=score)
        discover.forget_context(user)
    elif action == "seen":
        entry = _tracked(user, media_type, tmdb_id)
        if entry is None:
            _track(user, title, status=Status.COMPLETED.value)
        elif entry.status != Status.COMPLETED.value:
            entry.status = Status.COMPLETED.value
            entry.save()
        discover.forget_context(user)
    return None


@_guarded
@require_POST
def feedback_view(request):
    """What the user did with a title in the app."""
    body = _body(request)
    if body is None:
        return _error("invalid_json", 400)
    user = body_user(body)
    if user is None:
        return _error("unknown_user", 404)
    action = body.get("action")
    if action in ROW_ACTIONS:
        row = str(body.get("row_id") or "").strip()[:100]
        if not row:
            return _error("missing_row_id", 400)
        if base_kind(row) in NOT_ADJUSTABLE:
            return _error("row_not_adjustable", 400)
        key = body.get("row_key")
        key = str(key) if key not in (None, "") else None
        if action == "fewer_row":
            mark_fewer_row(user, row, key)
        else:
            unmark_fewer_row(user, row, key)
        forget_pages(user)
        return JsonResponse({"ok": True})
    if action not in ACTIONS:
        return _error("unknown_action", 400)
    title = silo_catalog.get(str(body.get("content_id") or ""))
    if title is None:
        return _error("unknown_title", 404)
    try:
        problem = apply_feedback(user, action, title, body.get("value"))
    except Exception:
        logger.exception("App feedback %s on %s for %s", action, title, user.id)
        return _error("failed", 502)
    if problem == "bad_value":
        return _error(problem, 400)
    if problem:
        return _error(problem, 502)
    note_marks(user)
    if _changes_taste(action, body.get("value")):
        react(user)
    return JsonResponse({"ok": True})


REACT_LOVED = 8  # a rating this high or ...
REACT_DISLIKED = 4  # ... this low makes the pages anew at once


def _changes_taste(action, value):
    """Whether feedback says enough about the user's taste to rebuild their pages now."""
    if action == "not_for_me":
        return True
    if action == "rate":
        score = _score(value)
        return bool(score) and (score >= REACT_LOVED or score <= REACT_DISLIKED)
    return False


@_guarded
@require_POST
def events_view(request):
    """Cards that came into view, and a card opened (app.impressions)."""
    from app import discover_more, impressions

    body = _body(request)
    if body is None:
        return _error("invalid_json", 400)
    user = body_user(body)
    if user is None:
        return _error("unknown_user", 404)
    slot = discover_more.impression_slot()
    left = EVENTS_MOST
    for entry in body.get("impressions") or ():
        if not isinstance(entry, dict) or left <= 0:
            continue
        ids = [str(i)[:100] for i in entry.get("ids") or () if i][:left]
        left -= len(ids)
        if ids:
            impressions.record(user, ids, slot, row=_learned_row(entry.get("row")))
    opened = body.get("opened")
    if isinstance(opened, dict) and opened.get("id"):
        impressions.opened(
            user, str(opened["id"])[:100], row=_learned_row(opened.get("row"))
        )
    played = [
        p for p in body.get("playback") or () if isinstance(p, dict) and p.get("id")
    ]
    if played:
        # Watched in the app: Silo's history is read for the user within a minute
        # (the bridge's queue), and the page's version moves on
        from integrations import tasks

        cache.set(tasks.silo_sync_queued_key(user.id), "1", timeout=10 * 60)
        note_marks(user)
        finished = [p for p in played if p.get("state") == "finished"]
        if finished:
            # A title finished: the pages are made anew ("Fordi du lige så X" leads)
            app_wave2.note_finished(user, finished[-1]["id"])
            react(user)
    return JsonResponse({"ok": True})


def _learned_row(row):
    """The impressions row an app row counts for: "app:<kind>" ("because:2" -> "app:because")."""
    from app import impressions

    row = str(row or "").strip()[:100]
    if not row:
        return None
    return (impressions.APP_ROW_PREFIX + base_kind(row))[:40]


# Search ---------------------------------------------------------------------------------


def _title_match(query, original=False):
    """(where, rank, params, alike) matching titles to a folded query, best rank first.

    Ranks: 0 the whole title, 1 the title starts with it, 2 every typed word
    starts a word of the title ("game thr" → Game of Thrones), 3 it is in the
    title, 4 the title starts with it but for a typo or two ("breking" →
    Breaking Bad), 5 alike as a whole (jaro-winkler). English and Danish
    titles, and the original title ("La casa de papel") when [original].
    """
    import re

    from integrations import app_more

    names = [
        app_more.fold_sql("t.title"),
        app_more.fold_sql("coalesce(t.title_da, '')"),
    ]
    if original:
        names.append(app_more.fold_sql("coalesce(t.original_title, '')"))

    def any_of(template):
        return "(" + " OR ".join(template.format(n=n) for n in names) + ")"

    words = [w for w in re.split(r"[^a-z0-9]+", query) if w][:6]
    params = {"q": query}
    for n, word in enumerate(words):
        params[f"w{n}"] = rf"(^|[^a-z0-9]){re.escape(word)}"
    by_words = (
        "("
        + " OR ".join(
            "("
            + " AND ".join(f"regexp_matches({name}, $w{n})" for n in range(len(words)))
            + ")"
            for name in names
        )
        + ")"
        if words
        else "false"
    )
    # A typo allowed per 4 letters typed (at most 2), against the title's start
    typos = min(2, len(query) // 4)
    by_typo = (
        any_of(f"damerau_levenshtein(left({{n}}, {len(query)}), $q) <= {typos}")
        if typos
        else "false"
    )
    alike = (
        "greatest("
        + ", ".join(f"jaro_winkler_similarity({n}, $q)" for n in names)
        + ")"
    )
    contains = any_of("contains({n}, $q)")
    where = f"({contains} OR {by_words} OR {by_typo} OR {alike} >= {SEARCH_ALIKE})"
    rank = (
        f"CASE WHEN {any_of('{n} = $q')} THEN 0 "
        f"WHEN {any_of('starts_with({n}, $q)')} THEN 1 "
        f"WHEN {by_words} THEN 2 "
        f"WHEN {contains} THEN 3 "
        f"WHEN {by_typo} THEN 4 ELSE 5 END"
    )
    return where, rank, params, alike


def search_titles(user, query, limit=SEARCH_RESULTS):
    """The user's Silo titles by name: whole, starting with, by words, containing, misspelt, alike."""
    from integrations import app_more, catalog_store

    query = app_more.fold(query)[:100]
    if len(query) < 2 or not silo_catalog.has_index(user):
        return []
    store = catalog_store.get(user)
    if store is None:
        return []
    limit = int(limit)
    original = getattr(store, "has_original_title", False)
    names = [
        app_more.fold_sql("t.title"),
        app_more.fold_sql("coalesce(t.title_da, '')"),
    ]
    if original:
        names.append(app_more.fold_sql("coalesce(t.original_title, '')"))

    def any_of(template):
        return "(" + " OR ".join(template.format(n=n) for n in names) + ")"

    # Phase 1: cheap exact / prefix / substring scan without regex or fuzzy similarity
    fast_match = any_of("contains({n}, $q)")
    fast_rank = (
        f"CASE WHEN {any_of('{n} = $q')} THEN 0 "
        f"WHEN {any_of('starts_with({n}, $q)')} THEN 1 ELSE 2 END"
    )
    fast_where = f"{silo_catalog.VISIBLE_SQL} AND {fast_match}"
    fast_suffix = (
        f"ORDER BY {fast_rank}, coalesce(t.vote_count, 0) DESC, t.content_id "
        f"LIMIT {limit}"
    )
    rows = list(store.titles(fast_where, {"q": query, "user_id": user.id}, fast_suffix))
    # Short-circuit expensive Phase 2 regex/fuzzy scan when Phase 1 already found strong hits.
    if len(rows) >= min(limit, 8) or len(query) < 4:
        return rows

    # Phase 2: full word-prefix / typo / jaro-winkler scan only when more results are needed
    match, rank, params, alike = _title_match(query, original)
    seen_ids = [r.content_id for r in rows]
    extra_params = {**params, "user_id": user.id}
    exclude_sql = ""
    if seen_ids:
        extra_params["seen_ids"] = seen_ids
        exclude_sql = " AND t.content_id NOT IN (SELECT unnest(strs($seen_ids)))"
    where = f"{silo_catalog.VISIBLE_SQL} AND {match}{exclude_sql}"
    remaining = limit - len(rows)
    suffix = (
        f"ORDER BY {rank}, {alike} DESC, coalesce(t.vote_count, 0) DESC, t.content_id "
        f"LIMIT {remaining}"
    )
    rows.extend(store.titles(where, extra_params, suffix))
    return rows


def _search_titles_fast(user, query, limit=SEARCH_RESULTS):
    """Instant in-memory title lookup via search_index, falling back to DuckDB."""
    from integrations import catalog_store, search_index

    snap = search_index.get_snapshot(user)
    if snap is not None:
        hits = snap.search_titles(query, limit=limit)
        if not hits:
            return []
        store = catalog_store.get(user)
        if store is None:
            return []
        ids = [h.content_id for h in hits]
        order = {cid: pos for pos, cid in enumerate(ids)}
        where = f"{silo_catalog.VISIBLE_SQL} AND t.content_id IN (SELECT unnest(strs($ids)))"
        hydrated = list(store.titles(where, {"ids": ids, "user_id": user.id}, ""))
        hydrated.sort(key=lambda t: order.get(t.content_id, len(order)))
        return hydrated
    return search_titles(user, query, limit=limit)


SUGGEST_TITLES = 6
SUGGEST_PEOPLE = 2


@_guarded
@require_GET
def suggest_view(request):
    """Search's suggestions as the person types: a few titles and people, best first.

    ``{"query", "suggestions": [{"kind": "title", "id", "text", "year",
    "media_type", "image"} | {"kind": "person", "id", "text", "image"}]}``.
    Light: no cards, no taste. Served from the warm in-memory search index.
    """
    from integrations import app_more, catalog_store, search_index

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    query = (request.GET.get("q") or "").strip()[:100]
    lang = _lang(request)
    danish = lang != "en"
    folded = app_more.fold(query)
    q_hash = hashlib.sha1(folded.encode("utf-8"), usedforsecurity=False).hexdigest()[
        :20
    ]
    store = catalog_store.get(user)
    store_name = getattr(store, "name", "") if store is not None else ""
    vis_stamp = cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    cache_key = f"app-api:suggest:v3:{user.id}:{store_name}:{vis_stamp}:{lang}:{q_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        blocked, later = _hidden(user)
        payload = cached.get("payload") or {}
        tmdb_ids = cached.get("tmdb_ids") or {}
        filtered = [
            s
            for s in payload.get("suggestions") or ()
            if s.get("kind") != "title"
            or (
                s.get("id") not in later
                and (s.get("media_type"), str(tmdb_ids.get(s.get("id"), "")))
                not in blocked
            )
        ]
        return JsonResponse({**payload, "suggestions": filtered})
    snap = search_index.get_snapshot(user)
    if snap is not None:
        titles = snap.search_titles(query, limit=SUGGEST_TITLES * 2)
    else:
        titles = search_titles(user, query, limit=SUGGEST_TITLES * 2)
    blocked, later = _hidden(user)
    suggestions = []
    tmdb_ids = {}
    for title in titles:
        if (
            title.content_id in later
            or (title.media_type, str(title.tmdb_id)) in blocked
        ):
            continue
        text = (
            title.title_da
            if danish and title.language == "da" and getattr(title, "title_da", "")
            else title.title
        )
        tmdb_ids[title.content_id] = str(title.tmdb_id)
        suggestions.append(
            {
                "kind": "title",
                "id": title.content_id,
                "text": text,
                "year": title.year,
                "media_type": title.media_type,
                "image": title.image or None,
            }
        )
        if len(suggestions) >= SUGGEST_TITLES:
            break
    try:
        people = (
            snap.search_people(query, limit=SUGGEST_PEOPLE)
            if snap is not None
            else app_more.search_people(user, query, limit=SUGGEST_PEOPLE)
        )
    except Exception:
        logger.info("Suggest: people failed for %s", user.id, exc_info=True)
        people = []
    for person in people:
        if person["score"] < 0.97 and len(suggestions) >= 3:
            continue  # only a near name, and titles enough
        entry = {
            "kind": "person",
            "id": person["tmdb_id"],
            "text": person["name"],
            "image": None,
        }
        # A name typed in full or begun goes before loosely matched titles
        first_loose = next(
            (
                n
                for n, s in enumerate(suggestions)
                if not app_more.fold(s["text"]).startswith(folded)
            ),
            len(suggestions),
        )
        if person["score"] >= 0.97:
            suggestions.insert(first_loose, entry)
        else:
            suggestions.append(entry)
    payload = {
        "query": query,
        "suggestions": suggestions[: SUGGEST_TITLES + SUGGEST_PEOPLE],
    }
    cache.set(cache_key, {"payload": payload, "tmdb_ids": tmdb_ids}, 120)
    return JsonResponse(payload)


@_guarded
@require_GET
def search_view(request):
    """Titles in the user's Silo by name."""
    from app import discover, mood_search
    from integrations import app_more, catalog_store, search_index

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    query = (request.GET.get("q") or "").strip()
    lang = _lang(request)
    folded = app_more.fold(query)
    q_hash = hashlib.sha1(folded.encode("utf-8"), usedforsecurity=False).hexdigest()[
        :20
    ]
    store = catalog_store.get(user)
    store_name = getattr(store, "name", "") if store is not None else ""
    vis_stamp = cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    cache_key = f"app-api:search:v2:{user.id}:{store_name}:{vis_stamp}:{lang}:{q_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        hidden = _hidden(user)
        return JsonResponse(
            {**cached, "results": _visible_cards(cached.get("results") or [], hidden)}
        )
    titles = _search_titles_fast(user, query)
    ctx = _context(user)
    cards = discover.cards(titles, ctx) if titles else []
    results = _visible_cards([card_json(c.title, c, ctx) for c in cards], _hidden(user))
    sections = app_more.search_sections(user, query, results, ctx)
    suggestion = ""
    if not titles and not sections["people"] and query:
        snap = search_index.get_snapshot(user)
        suggestion = (
            snap.closest_title(query) if snap is not None else ""
        ) or mood_search.closest_title(query, media_type=None, user=user)
    payload = {
        "query": query,
        "results": results,
        "suggestion": suggestion or None,
        **sections,
    }
    cache.set(cache_key, payload, 60)
    return JsonResponse(payload)


@_guarded
@require_GET
def requestable_search_view(request):
    """TMDB movies & shows not visible in the user's Silo yet (including unreleased), as request cards."""
    from app import search_all
    from integrations import app_more, silo_title

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    query = (request.GET.get("q") or "").strip()
    lang = "en" if (request.GET.get("lang") or "da").lower().startswith("en") else "da"
    if len(query) < 2:
        return JsonResponse({"query": query, "results": []})

    folded = app_more.fold(query)
    q_hash = hashlib.sha1(folded.encode("utf-8"), usedforsecurity=False).hexdigest()[
        :20
    ]
    vis_stamp = cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    cache_key = f"app-api:search-req:v1:{user.id}:{vis_stamp}:{lang}:{q_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse(cached)

    raw = [
        r
        for r in (search_all.search(query).get("results") or [])
        if r.get("kind") in ("movie", "tv") and r.get("media_id")
    ]
    if not raw:
        payload = {"query": query, "results": []}
        cache.set(cache_key, payload, 300)
        return JsonResponse(payload)

    keys = [(r["media_type"], str(r["media_id"])) for r in raw]
    try:
        in_silo = silo_catalog.find_many(user, keys)
    except Exception:
        logger.debug("find_many for requestable search failed", exc_info=True)
        in_silo = {}

    requested = {}
    try:
        for req in silo_title.my_requests(user) or []:
            mt = req.get("media_type")
            tid = req.get("tmdb_id")
            if mt and tid is not None:
                requested[(str(mt), str(tid))] = req
    except Exception:
        logger.debug("my_requests for requestable search failed", exc_info=True)

    today = timezone.localdate().isoformat()
    cards = []
    for r in raw:
        mt = r["media_type"]
        tid = str(r["media_id"])
        if (mt, tid) in in_silo:
            continue
        rel = (r.get("release_date") or "").strip()
        is_future = bool(rel and len(rel) >= 10 and rel[:10] > today)
        req_info = requested.get((mt, tid))
        if req_info:
            state_raw = str(req_info.get("state") or "").lower()
            if lang == "en":
                badge = (
                    "Requested"
                    if state_raw
                    in ("pending", "requested", "approved", "processing", "")
                    else (req_info.get("state_label") or "Requested")
                )
            else:
                badge = req_info.get("state_label") or "Anmodet"
        elif is_future:
            badge = f"Coming {rel[:10]}" if lang == "en" else f"Kommer {rel[:10]}"
        else:
            badge = "Not in Silo" if lang == "en" else "Ikke i Silo"

        base = app_more.request_card(
            {
                "tmdb_id": tid,
                "title": r.get("title") or "",
                "year": r.get("release_year"),
                "image": r.get("image") or "",
            }
        )
        base.update(
            {
                "id": f"request-{mt}-{tid}",
                "media_type": mt,
                "backdrop": r.get("backdrop") or None,
                "overview": r.get("overview") or "",
                "date": rel or None,
                "because": badge,
            }
        )
        cards.append(base)
        if len(cards) >= 20:
            break

    payload = {
        "query": query,
        "title": "Not in Silo yet" if lang == "en" else "Ikke i Silo endnu",
        "results": cards,
    }
    cache.set(cache_key, payload, 600)
    return JsonResponse(payload)


def _mood_chips(text, mood_search, parsed=None, lang="da"):
    if parsed is None:
        try:
            found = mood_search.understand(text) or {}
        except Exception:  # noqa: BLE001
            return []
    else:
        found = parsed
    da = not str(lang or "da").lower().startswith("en")
    chips = []
    if found.get("seed_title"):
        t = found["seed_title"]
        chips.append(
            {"key": "seed", "label": f"{'Som' if da else 'Like'} {t}", "value": t}
        )
    if found.get("type") == "movie":
        chips.append(
            {"key": "type", "label": "Film" if da else "Movies", "value": "movie"}
        )
    elif found.get("type") == "tv":
        chips.append(
            {"key": "type", "label": "Serier" if da else "Shows", "value": "tv"}
        )
    if found.get("decade"):
        try:
            d = int(found["decade"])
            lbl = f"{str(d)[-2:]}'erne" if da else f"{d}s"
            chips.append({"key": "decade", "label": lbl, "value": str(d)})
        except (TypeError, ValueError):
            pass
    if found.get("year_min") and found.get("year_max"):
        chips.append(
            {
                "key": "year_range",
                "label": f"{found['year_min']}–{found['year_max']}",
                "value": f"{found['year_min']}-{found['year_max']}",
            }
        )
    elif found.get("year_min"):
        chips.append(
            {
                "key": "year_min",
                "label": f"{'Efter' if da else 'After'} {found['year_min']}",
                "value": str(found["year_min"]),
            }
        )
    elif found.get("year_max"):
        chips.append(
            {
                "key": "year_max",
                "label": f"{'Før' if da else 'Before'} {found['year_max']}",
                "value": str(found["year_max"]),
            }
        )
    if found.get("max_minutes"):
        try:
            m = int(found["max_minutes"])
            chips.append(
                {"key": "max_minutes", "label": f"Under {m} min", "value": str(m)}
            )
        except (TypeError, ValueError):
            pass
    elif found.get("length"):
        length_labels = (
            {"short": "Kort", "medium": "Mellem", "long": "Lang"}
            if da
            else {"short": "Short", "medium": "Medium", "long": "Long"}
        )
        lbl = length_labels.get(found["length"], found["length"])
        chips.append({"key": "length", "label": lbl, "value": found["length"]})
    if found.get("genre"):
        chips.append(
            {
                "key": "genre",
                "label": str(found["genre"]).capitalize(),
                "value": str(found["genre"]),
            }
        )
    for g in found.get("extra_genres") or ():
        chips.append({"key": "genre", "label": str(g).capitalize(), "value": str(g)})
    for g in found.get("exclude_genres") or ():
        chips.append(
            {
                "key": "exclude_genre",
                "label": f"{'Ikke' if da else 'No'} {str(g).lower()}",
                "value": str(g),
            }
        )
    for w in found.get("exclude_words") or ():
        chips.append(
            {
                "key": "exclude_word",
                "label": f"{'Ikke' if da else 'No'} {w}",
                "value": str(w),
            }
        )
    if found.get("country"):
        chips.append(
            {
                "key": "country",
                "label": str(found["country"]).upper(),
                "value": str(found["country"]),
            }
        )
    if found.get("lang"):
        chips.append(
            {
                "key": "lang",
                "label": str(found["lang"]).upper(),
                "value": str(found["lang"]),
            }
        )
    if found.get("min_rating"):
        chips.append(
            {
                "key": "min_rating",
                "label": f"Min. {found['min_rating']}/10",
                "value": str(found["min_rating"]),
            }
        )
    if found.get("obscurity") == "hidden":
        chips.append(
            {
                "key": "obscurity",
                "label": "Skjulte perler" if da else "Hidden gems",
                "value": "hidden",
            }
        )
    elif found.get("obscurity") == "mainstream":
        chips.append(
            {
                "key": "obscurity",
                "label": "Kendte" if da else "Popular",
                "value": "mainstream",
            }
        )
    return chips


@_guarded
@require_GET
def mood_view(request):
    """Opdag's mood search, in the user's own words."""
    from app import discover, mood_search
    from integrations import catalog_store

    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    text = mood_search.clean(request.GET.get("q", ""))
    if not text or not silo_catalog.has_index(user):
        return JsonResponse(
            {"query": text, "simple": True, "total": 0, "results": [], "understood": []}
        )
    lang = translation.get_language() or "da"
    media_type = (
        request.GET.get("type") if request.GET.get("type") in ("movie", "tv") else ""
    )
    seen = "1" if _flag(request, "seen") else "0"
    store = catalog_store.get(user)
    store_name = getattr(store, "name", "") if store is not None else ""
    vis_stamp = cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    norm_text = " ".join(text.lower().split())
    q_hash = hashlib.sha1(norm_text.encode("utf-8"), usedforsecurity=False).hexdigest()[
        :20
    ]
    cache_key = f"app-api:mood:v3:{user.id}:{store_name}:{vis_stamp}:{lang}:{media_type or 'all'}:{seen}:{q_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        hidden = _hidden(user)
        return JsonResponse(
            {**cached, "results": _visible_cards(cached.get("results") or [], hidden)}
        )
    query = {"stemning": text}
    if media_type:
        query["type"] = media_type
    if seen == "1":
        query["seen"] = "1"
    try:
        found = mood_search.understand(text) or {}
    except Exception:  # noqa: BLE001
        found = {}
    filters = discover.Filters.from_query(query)
    cards, total = discover.results(user, filters)
    simple = discover.mood_plan(
        filters.mood, seed_id=filters.seed_id, obscurity=filters.obscurity
    )["simple"]
    ctx = _context(user)
    payload = {
        "query": text,
        "simple": bool(simple),
        "total": total,
        "understood": _mood_chips(text, mood_search, parsed=found, lang=lang),
        "results": [card_json(c.title, c, ctx) for c in cards],
    }
    cache.set(cache_key, payload, 600)
    return JsonResponse(payload)


# The catalog ----------------------------------------------------------------------------


def visible_ids(user):
    """{"version", "ids"} of every title the user can see in Silo, kept while nothing changes."""
    from integrations import catalog_store

    store = catalog_store.get(user) if silo_catalog.has_index(user) else None
    if store is None:
        return {"version": hashlib.sha1(b"").hexdigest()[:16], "ids": []}  # noqa: S324
    stamp = cache.get(silo_catalog.VISIBLE_VERSION_KEY.format(user_id=user.id)) or 0
    key = f"app-api:visible:{user.id}:{store.name}:{stamp}"
    found = cache.get(key)
    if found is None:
        ids = [
            row[0]
            for row in store.rows(
                f"SELECT t.content_id FROM c.titles t WHERE {silo_catalog.VISIBLE_SQL} "
                "ORDER BY t.content_id",
                {"user_id": user.id},
            )
        ]
        version = hashlib.sha1("\n".join(ids).encode()).hexdigest()[:16]  # noqa: S324
        found = {"version": version, "ids": ids}
        cache.set(key, found, VISIBLE_SECONDS)
    return found


@_guarded
@require_GET
def visible_view(request):
    """Every title the user can see in Silo, with an ETag."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    found = visible_ids(user)
    etag = f'"{found["version"]}"'
    asked = [
        tag.strip()
        for tag in request.headers.get("If-None-Match", "").split(",")
        if tag.strip()
    ]
    if etag in asked or found["version"] in asked or "*" in asked:
        response = HttpResponse(status=304)
    else:
        response = JsonResponse(found)
    response["ETag"] = etag
    return response


@_guarded
@require_GET
def catalog_view(request, media_type):
    """One page of every film or series the user can see in Silo, filtered and sorted."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    if media_type not in app_catalog.TYPES:
        return _error("unknown_type", 404)
    started = time.monotonic()
    try:
        found = app_catalog.catalog(
            user,
            media_type,
            request.GET,
            with_facets=request.GET.get("facets") not in ("0", "false", "no"),
        )
    except app_catalog.BadQuery as bad:
        return _error(bad.code, 400)
    logger.debug(
        "App catalog %s for %s in %.0f ms",
        media_type,
        user.id,
        (time.monotonic() - started) * 1000,
    )
    return JsonResponse(found)


@_guarded
@require_GET
def genres_view(request, media_type):
    """The genres of the user's films or series, with counts and a backdrop each."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    if media_type not in app_catalog.TYPES:
        return _error("unknown_type", 404)
    found = app_catalog.genres(user, media_type)
    return JsonResponse(
        {
            "type": media_type,
            "genres": [
                {k: g[k] for k in ("name", "count", "backdrop", "color")} for g in found
            ],
        }
    )


@_guarded
@require_GET
def person_view(request, person_id):
    """An actor's or director's titles the user can see in Silo."""
    user = _user(request)
    if user is None:
        return _error("unknown_user", 404)
    if not str(person_id).isdigit():
        return _error("unknown_person", 404)
    limit = request.GET.get("limit") or ""
    limit = (
        max(1, min(app_catalog.MOST, int(limit)))
        if limit.isdigit()
        else app_catalog.PERSON_ITEMS
    )
    found = app_catalog.person(user, person_id, limit=limit)
    if found is None:
        return _error("unknown_person", 404)
    return JsonResponse(found)


PERSON_ROLES = (app_catalog.ACTED, app_catalog.DIRECTED, app_catalog.WROTE)


def _person_row(request, user, row_id):
    """A person's row ("person:<tmdb id>:actor|director|writer") whole, up to FULL_ITEMS."""
    _kind, person_id, role = [*row_id.split(":"), "", ""][:3]
    if not person_id.isdigit() or role not in PERSON_ROLES:
        return _error("unknown_row", 404)
    key = ROW_KEY.format(
        user_id=user.id, row=row_id, lang=translation.get_language(), slot="person"
    )
    found = None if _flag(request, "refresh") else cache.get(key)
    if found is None:
        page = app_catalog.person(
            user, person_id, limit=FULL_ITEMS, include_awards=False
        )
        if page is None:
            return _error("unknown_person", 404)
        row = next((r for r in page["rows"] if r["id"] == row_id), None)
        if row is None:
            return _error("empty_row", 404)
        found = {
            **row,
            "style": "poster",
            "lifetime_seconds": PERSON_ROW_SECONDS,
        }
        cache.set(key, found, PERSON_ROW_SECONDS)
    return JsonResponse(_shown(found, _hidden(user)))


@_guarded
@require_POST
def follow_view(request, person_id):
    """Follow a person or stop (app.people.set_following, as the website's button)."""
    from app import people

    body = _body(request)
    if body is None:
        return _error("invalid_json", 400)
    user = body_user(body)
    if user is None:
        return _error("unknown_user", 404)
    if not str(person_id).isdigit():
        return _error("unknown_person", 404)
    wanted = body.get("follow")
    if not isinstance(wanted, bool):
        return _error("bad_value", 400)
    found = people.person(person_id) if wanted else None
    if wanted and not found:
        return _error("unknown_person", 404)
    following = people.set_following(user, person_id, wanted, found=found)
    return JsonResponse({"ok": True, "following": following})


def _cooldown_left(key, seconds):
    """If key is on cooldown return remaining seconds (>0); else reserve it and return 0."""
    now = time.time()
    until = cache.get(key)
    if isinstance(until, int | float) and until > now:
        return max(1, int(until - now))
    if not cache.add(key, now + seconds, seconds):
        until = cache.get(key)
        if isinstance(until, int | float) and until > now:
            return max(1, int(until - now))
        return max(1, int(seconds))
    return 0


@_guarded_admin
@require_POST
def admin_rebuild_view(request):
    """Trigger fresh page rebuilds, Silo collections, plot_build, and/or catalog_build via Celery."""
    from django.contrib.auth import get_user_model

    from integrations import catalog_store, plots, tasks

    body = _body(request)
    if body is None:
        return _error("invalid_json", 400)
    flags = {}
    for field, default in (
        ("collections", True),
        ("pages", True),
        ("plots", False),
        ("catalog", False),
    ):
        value = body.get(field, default)
        if not isinstance(value, bool):
            return _error("bad_value", 400)
        flags[field] = value
    want_collections = flags["collections"]
    want_pages = flags["pages"]
    want_plots = flags["plots"]
    want_catalog = flags["catalog"]

    # Check cooldowns before mutating any state so a rejected call stays atomic.
    checks = []
    if want_collections or want_pages:
        checks.append(("app-api:admin-rebuild-cd", 30))
    if want_plots:
        checks.append(("app-api:admin-plots-cd", 60))
    if want_catalog:
        checks.append(("app-api:admin-catalog-cd", 60))
    now = time.time()
    for key, _seconds in checks:
        until = cache.get(key)
        if isinstance(until, int | float) and until > now:
            retry_after = max(1, int(until - now))
            resp = JsonResponse(
                {"ok": False, "skipped": "cooldown", "retry_after": retry_after},
                status=429,
            )
            resp["Retry-After"] = str(retry_after)
            return resp
    acquired = []
    for key, seconds in checks:
        retry_after = _cooldown_left(key, seconds)
        if retry_after:
            if acquired:
                cache.delete_many(acquired)
            resp = JsonResponse(
                {"ok": False, "skipped": "cooldown", "retry_after": retry_after},
                status=429,
            )
            resp["Retry-After"] = str(retry_after)
            return resp
        acquired.append(key)

    collections_queued = False
    if want_collections:
        tasks.silo_collections_for_you.delay()
        collections_queued = True
    users_rebuilt = 0
    if want_pages:
        active = active_users()
        users = get_user_model().objects.filter(id__in=list(active), is_active=True)
        for user in users:
            react(user)
            users_rebuilt += 1
    plots_result = None
    if want_plots:
        if plots.running():
            plots_result = "already_running"
        elif not plots.configured():
            plots_result = "not_configured"
        else:
            tasks.silo_plot_vectors.delay(force=True)
            plots_result = "queued"
    catalog_result = None
    if want_catalog:
        if cache.get(catalog_store.BUILDING_KEY):
            catalog_result = "already_building"
        else:
            tasks.silo_catalog_store.delay(urgent=True)
            catalog_result = "queued"
    return JsonResponse(
        {
            "ok": True,
            "collections_queued": collections_queued,
            "users_rebuilt": users_rebuilt,
            "plots": plots_result,
            "catalog": catalog_result,
        }
    )


@_guarded_admin
def admin_status_view(request):
    """Read-only status for plots.duckdb (including plots_q8), catalog_store, and mood_search mode."""
    import duckdb

    from integrations import catalog_store, duckdb_compat, plots

    if request.method != "GET":
        return _error("method_not_allowed", 405)

    # Inspect plots.duckdb and work.duckdb
    vec_path = plots.vectors_file()
    work_path = plots.folder() / "work.duckdb"
    plots_info = {
        "running": plots.running(),
        "progress": plots.progress(),
        "last": plots.status(),
        "file_exists": vec_path.exists(),
        "storage_version": duckdb_compat.storage_version(str(vec_path))
        if vec_path.exists()
        else None,
        "work_storage_version": duckdb_compat.storage_version(str(work_path))
        if work_path.exists()
        else None,
        "has_shorten": False,
        "has_plots_q8": False,
        "plots_count": 0,
        "plots_q8_count": 0,
    }
    if vec_path.exists():
        try:
            con = duckdb.connect(str(vec_path), read_only=True)
            try:
                tables = {
                    r[0]
                    for r in con.execute(
                        "SELECT table_name FROM information_schema.tables"
                    ).fetchall()
                }
                plots_info["has_shorten"] = "shorten" in tables
                plots_info["has_plots_q8"] = "plots_q8" in tables
                if "plots" in tables:
                    plots_info["plots_count"] = int(
                        con.execute("SELECT count(*) FROM plots").fetchone()[0]
                    )
                if "plots_q8" in tables:
                    plots_info["plots_q8_count"] = int(
                        con.execute("SELECT count(*) FROM plots_q8").fetchone()[0]
                    )
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            plots_info["error"] = str(exc)[:200]

    # Inspect current catalog DuckDB
    cat_file = catalog_store.current_file()
    cat_info = {
        "building": bool(cache.get(catalog_store.BUILDING_KEY)),
        "file": str(cat_file.name) if cat_file else None,
        "storage_version": duckdb_compat.storage_version(str(cat_file))
        if cat_file
        else None,
        "info": catalog_store.info(),
        "has_title_plot_q8": False,
        "title_plot_count": 0,
        "title_plot_q8_count": 0,
    }
    store = catalog_store.get()
    if store is not None:
        try:
            cat_info["has_title_plot_q8"] = bool(store.has_table("title_plot_q8"))
            if store.has_table("title_plot"):
                cat_info["title_plot_count"] = int(
                    store.rows("SELECT count(*) FROM c.title_plot")[0][0]
                )
            if cat_info["has_title_plot_q8"]:
                cat_info["title_plot_q8_count"] = int(
                    store.rows("SELECT count(*) FROM c.title_plot_q8")[0][0]
                )
        except Exception as exc:  # noqa: BLE001
            cat_info["error"] = str(exc)[:200]

    mode = "q8_full_dim" if cat_info["title_plot_q8_count"] > 0 else "legacy_pca_128"
    return JsonResponse(
        {
            "ok": True,
            "duckdb_version": duckdb.__version__,
            "mood_search_mode": mode,
            "plots": plots_info,
            "catalog": cat_info,
        }
    )
