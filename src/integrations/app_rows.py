"""The apps' own rows on their start screen (integrations.app_api's home page).

Beside silo_collections.HOME_ROWS, which also feed Silo's own screens, these
only the apps show: "Under 100 minutter", the user's decade and country,
"Fordi du følger <navn>" and "Blev du færdig?" (series stalled for months, as
the website's card). Hidden gems, award winners, comfort rewatches ("rewatch")
and the next film of a series under way ("series") are HOME_ROWS already.
The decade and country rows take turns daily among the user's top three;
app_wave2's rows are made through app_row too.
"""

from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from integrations import silo_catalog

# Beside silo_collections.HOME_ROWS (which also feed Silo's screens): rows only the
# apps show. Each gives (title, [content id], {content id: match}) or None.

APP_ROWS = ("short", "decade", "country", "follow:1", "follow:2", "did_you_finish")
APP_KINDS = tuple(dict.fromkeys(r.partition(":")[0] for r in APP_ROWS))
APP_STYLES = {
    "short": "poster",
    "decade": "poster",
    "country": "poster",
    "follow": "poster",
    "did_you_finish": "landscape",
}
ONE_IS_ENOUGH = ("did_you_finish",)  # a prompt row shows even for one series
SHORT_MINUTES = 100
DECADE_LEAST = 0.12  # share of the user's taste a decade needs for its own row
COUNTRY_LEAST = 0.08
COUNTRY_NAMES = {
    "DK": gettext_noop("Fra Danmark"),
    "SE": gettext_noop("Fra Sverige"),
    "NO": gettext_noop("Fra Norge"),
    "IS": gettext_noop("Fra Island"),
    "FI": gettext_noop("Fra Finland"),
    "GB": gettext_noop("Fra Storbritannien"),
    "IE": gettext_noop("Fra Irland"),
    "FR": gettext_noop("Fra Frankrig"),
    "DE": gettext_noop("Fra Tyskland"),
    "ES": gettext_noop("Fra Spanien"),
    "IT": gettext_noop("Fra Italien"),
    "KR": gettext_noop("Fra Sydkorea"),
    "JP": gettext_noop("Fra Japan"),
    "IN": gettext_noop("Fra Indien"),
    "AU": gettext_noop("Fra Australien"),
    "NZ": gettext_noop("Fra New Zealand"),
    "CA": gettext_noop("Fra Canada"),
    "MX": gettext_noop("Fra Mexico"),
    "BE": gettext_noop("Fra Belgien"),
    "NL": gettext_noop("Fra Holland"),
    "PL": gettext_noop("Fra Polen"),
}


def _scored(user, ctx, where, params, size, order="s.exact DESC"):
    from app import discover

    found = discover.scored_titles(user, ctx, where, params, order=order, limit=size)
    return (
        [t.content_id for t, _m in found],
        {
            c.title.content_id: c
            for c in discover.cards(
                [t for t, _m in found], ctx, known={t.content_id: m for t, m in found}
            )
        },
    )


TOP_TURNS = 3  # the decade and country rows take turns among the user's top few


def _top(weights, least, skip=(), turn=None):
    """The best key of weights over least; with turn (a seed), one of the best TOP_TURNS by day."""
    ranked = sorted(
        ((k, v) for k, v in (weights or {}).items() if k not in skip and v >= least),
        key=lambda kv: (-kv[1], str(kv[0])),
    )
    if not ranked:
        return None
    if turn is None:
        return ranked[0][0]
    import random

    from integrations import app_wave2

    day = app_wave2.local_now().date().isoformat()
    return random.Random(f"{turn}|{day}").choice(ranked[:TOP_TURNS])[0]


def _decade_name(decade):
    short = str(decade)[2:]
    if decade < 2000:
        return _("%(decade)s'erne") % {"decade": short}
    return _("%(decade)s'erne") % {"decade": decade}


def _stalled(user, size):
    """Series stalled for months, as the website's "Blev du færdig?" card has them."""
    from app import home_cards

    entries = home_cards.stalled(user)[:size]
    found = silo_catalog.find_many(
        user, {("tv", str(e["tv"].item.media_id)) for e in entries}
    )
    return [
        found[("tv", str(e["tv"].item.media_id))].content_id
        for e in entries
        if ("tv", str(e["tv"].item.media_id)) in found
    ]


def app_row(user, row, ctx, size, memo=None):
    """One of APP_ROWS (or app_wave2's): (title, [content id], {content id: Card}, extra), a row dict, or None."""
    from app.models import FollowedPerson
    from integrations import app_wave2

    kind, _sep, key = row.partition(":")
    if kind.rpartition(".")[2] in app_wave2.KINDS:
        return app_wave2.row(user, row, ctx, size, memo)
    seen_sql = "t.suggestable AND NOT s.seen"
    if kind == "short":
        ids, known = _scored(
            user,
            ctx,
            f"{seen_sql} AND t.media_type = 'movie' AND t.runtime BETWEEN 60 AND {SHORT_MINUTES - 1}",
            {},
            size,
        )
        from integrations import app_wave2

        if app_wave2.short_evening():
            return (
                _("Kort til i aften"),
                ids,
                known,
                {
                    "reason": {
                        "kind": "short",
                        "text": _("Film under 100 minutter til en hverdagsaften"),
                    }
                },
            )
        return _("Under 100 minutter"), ids, known, {}
    if kind == "decade":
        decades = {
            int(k): v for k, v in (ctx.decades or {}).items() if str(k).isdigit()
        }
        now = timezone.localdate().year // 10 * 10
        decade = _top(
            decades, DECADE_LEAST, skip=(now, now - 10), turn=f"{user.id}-decade"
        )
        if decade is None:
            return None
        ids, known = _scored(
            user,
            ctx,
            f"{seen_sql} AND t.year BETWEEN $low AND $high AND coalesce(t.vote_count, 0) >= 300",
            {"low": decade, "high": decade + 9},
            size,
            order="s.exact + least(coalesce(t.vote_count, 0), 20000) / 2000.0 DESC",
        )
        name = _decade_name(decade)
        return (
            _("Klassikere fra %(decade)s") % {"decade": name},
            ids,
            known,
            {
                "reason": {
                    "kind": "decade",
                    "text": _("Du ser mange film og serier fra %(decade)s")
                    % {"decade": name},
                    "key": str(decade),
                }
            },
        )
    if kind == "country":
        country = _top(
            {k: v for k, v in (ctx.countries or {}).items() if k in COUNTRY_NAMES},
            COUNTRY_LEAST,
            skip=("US",),
            turn=f"{user.id}-country",
        )
        if country not in COUNTRY_NAMES:
            return None
        ids, known = _scored(
            user,
            ctx,
            f"{seen_sql} AND list_contains(t.countries, $country)",
            {"country": country},
            size,
        )
        name = _(COUNTRY_NAMES[country])
        return (
            name,
            ids,
            known,
            {
                "reason": {
                    "kind": "country",
                    "text": _("Fordi du ofte ser titler %(origin)s")
                    % {"origin": name[:1].lower() + name[1:]},
                    "key": country,
                }
            },
        )
    if kind == "follow":
        number = int(key or 1)
        followed = list(
            FollowedPerson.objects.filter(user=user).order_by("-created_at")[
                number - 1 : number
            ]
        )
        if not followed:
            return None
        person = followed[0]
        titles = [
            t
            for t in silo_catalog.by_person(user, person.person_id)
            if (t.media_type, t.tmdb_id) not in ctx.seen
        ][:size]
        return (
            _("Fordi du følger %(name)s") % {"name": person.name},
            [t.content_id for t in titles],
            {},
            {
                "reason": {
                    "kind": "follow",
                    "text": _("Du følger %(name)s") % {"name": person.name},
                    "key": str(person.person_id),
                },
                "person": {"tmdb_id": person.person_id},
            },
        )
    if kind == "did_you_finish":
        ids = _stalled(user, size)
        return (
            _("Blev du færdig?"),
            ids,
            {},
            {
                "callout": _("Blev du færdig?"),
                "reason": {
                    "kind": "did_you_finish",
                    "text": _("Serier du ikke har set i flere måneder"),
                },
            },
        )
    return None
