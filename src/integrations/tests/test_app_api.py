"""The JSON API lantern-tv-api reads for the Android apps (integrations.app_api)."""

import itertools
from datetime import datetime, timedelta
from unittest.mock import ANY, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from app import discover
from app.models import (
    HomeDismissal,
    Item,
    MediaTypes,
    Movie,
    NotInterested,
    Sources,
    Status,
)
from integrations import app_api, silo_collections
from integrations.silo_catalog import Title

SECRET = "app-secret"
MORNING = timezone.make_aware(datetime(2026, 12, 22, 9, 0))  # a Tuesday
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {SECRET}"}


def title(cid, media_type="movie", **extra):
    """A catalog title with content id cid (tmdb id: its digits)."""
    fields = {
        "content_id": cid,
        "media_type": media_type,
        "tmdb_id": "".join(ch for ch in cid if ch.isdigit()) or "1",
        "title_en": f"Title {cid}",
        "year": 2020,
        "genres": ("Drama",),
        "keywords": ("dogs",),
        "language": "en",
        "runtime": 100,
        "rating": 7.5,
        "content_rating": "15",
        "added_at": timezone.now(),
        "image": f"https://img/{cid}.jpg",
        "backdrop": f"https://img/{cid}-b.jpg",
        "vote_count": 500,
        "popularity": 10.0,
        "collection_id": "",
        "collection_name": "",
        "countries": ("US",),
        "directors": (("10", "Jane Director"),),
        "cast": (("20", "Joe Actor"),),
        "overview_en": "An English plot.",
        "title_da": "",
        "overview_da": "",
    }
    fields.update(extra)
    return Title(**fields)


class Catalog:
    """A stand-in for silo_catalog's lookups over a few titles."""

    def __init__(self):
        self.titles = {}

    def add(self, *titles):
        for t in titles:
            self.titles[t.content_id] = t

    def get_many(self, ids):
        return {str(c): self.titles[str(c)] for c in ids if str(c) in self.titles}

    def get(self, cid):
        return self.titles.get(str(cid))


def fake_cards(titles, ctx, extra="", known=None):
    """discover.cards without the catalog file: a match of 80, friends from ctx."""
    result = []
    for t in titles:
        key = (t.media_type, t.tmdb_id)
        result.append(
            discover.Card(
                title=t,
                match=80,
                friends=[n for n, _s in ctx.friends.get(key, [])],
                seen=key in ctx.seen,
                planned=key in ctx.planned,
                because_done=True,
            )
        )
    return result


def ids(prefix, count):
    return [f"{prefix}{n}" for n in range(count)]


@override_settings(APP_API_SECRET=SECRET)
class AppApiTestCase(TestCase):
    """Users, a small catalog and the discovery engine mocked."""

    def setUp(self):
        cache.clear()
        translation.activate("da")
        self.addCleanup(translation.deactivate_all)
        users = get_user_model()
        self.me = users.objects.create_user(
            username="sb",
            password="x",
            silo_username="Steffen",
            silo_profile_name="Steffen",
        )
        self.kid = users.objects.create_user(
            username="kid",
            password="x",
            silo_username="family",
            silo_profile_name="Kid",
        )
        self.parent = users.objects.create_user(
            username="parent",
            password="x",
            silo_username="family",
            silo_profile_name="Parent",
        )
        self.catalog = Catalog()
        for prefix, media_type in (
            ("f", "movie"),
            ("b", "movie"),
            ("t", "tv"),
            ("n", "movie"),
            ("r", "movie"),
            ("o", "movie"),
            ("x", "movie"),
        ):
            self.catalog.add(*(title(c, media_type) for c in ids(prefix, 60)))
        self.ctx = discover.Context()
        self.ctx.friends = {("movie", "0"): [("Anna", 8.5)]}
        self.ctx.seen = {("movie", "1")}
        # Enough is known of the user's taste (app_wave2.taste_known)
        self.ctx.signals = [(f"s{n}", 1.0) for n in range(6)]
        patches = [
            patch(
                "integrations.silo_catalog.get_many", side_effect=self.catalog.get_many
            ),
            patch("integrations.silo_catalog.get", side_effect=self.catalog.get),
            patch("integrations.silo_catalog.has_index", return_value=True),
            patch("integrations.silo_catalog.visible_among", return_value={"f1"}),
            patch("app.discover.context", side_effect=lambda _u: self.ctx),
            patch("app.discover.cards", side_effect=fake_cards),
            patch("app.discover_more.after_row", return_value=None),
            patch("app.discover_more.daily_pick", return_value=None),
            patch("app.tasks.not_interested_to_silo.delay"),
            # Saving a Completed title reads its length from TMDB
            patch(
                "app.providers.services.get_media_metadata",
                return_value={"max_progress": 1, "title": "T", "image": "i"},
            ),
            patch("app.models.Item.fetch_releases"),
            # A Tuesday morning: no evening rows (app_wave2.daypart)
            patch(
                "integrations.app_wave2.local_now",
                side_effect=lambda now=None: timezone.localtime(now or MORNING),
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def get(self, name, *args, **params):
        return self.client.get(reverse(name, args=args), params, **AUTH)

    def post(self, name, body):
        return self.client.post(
            reverse(name), data=body, content_type="application/json", **AUTH
        )


# Rows the fake wanted() gives: row -> (name, ids)
ROWS = {
    "foryou": ("Til dig", ids("f", 50)),
    "because": None,  # filled from the memo, like the real one (see fake_wanted)
    "new": ("Nyt på Silo til dig", ids("n", 20)),
    "released": ("Senest udgivet", ids("r", 20)),
    "binge": ("Serier at binge", ids("t", 20)),
    "occasion": ("Fredagsfilm", ids("o", 20)),
    "top10": ("Top 10 i dag", ids("x", 10)),
    "popular": ("Populært på Silo denne uge", ids("x", 20)[10:]),
}


def fake_wanted(calls):
    def wanted(user, row, previous=(), skip=(), memo=None):
        calls.append(row)
        if row == "because":
            seed = title("s9", title_da="Frøet", language="da")
            cards = fake_cards([title(c) for c in ids("b", 20)], discover.Context())
            memo["rated"] = [{"seed": seed, "score": 9, "cards": cards}]
            return "Fordi du så Seed", [c.title.content_id for c in cards]
        if row == "theme:1":
            msg = "boom"
            raise RuntimeError(msg)
        found = ROWS.get(row)
        if found is None:
            return None
        name, row_ids = found
        return name, [c for c in row_ids if c not in skip] or row_ids

    return wanted


class AuthTests(AppApiTestCase):
    """The secret and the user."""

    def test_no_secret_is_404(self):
        with override_settings(APP_API_SECRET=""):
            response = self.get("app_api_page", user="Steffen")
        self.assertEqual(response.status_code, 404)

    def test_missing_token_is_401(self):
        response = self.client.get(reverse("app_api_page"), {"user": "Steffen"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "unauthorized"})

    def test_wrong_token_is_403(self):
        response = self.client.get(
            reverse("app_api_page"),
            {"user": "Steffen"},
            HTTP_AUTHORIZATION="Bearer nope",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "forbidden"})

    def test_unknown_user_is_404(self):
        response = self.get("app_api_page", user="nobody")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "unknown_user"})
        response = self.post(
            "app_api_feedback", {"silo_username": "nobody", "action": "seen"}
        )
        self.assertEqual(response.json(), {"error": "unknown_user"})

    def test_users_by_silo_login_and_profile(self):
        self.assertEqual(app_api.find_user("steffen"), self.me)
        self.assertEqual(app_api.find_user("family#Parent"), self.parent)
        self.assertEqual(app_api.find_user("family#kid"), self.kid)
        # A login with one account: an unknown profile name is still that account
        self.assertEqual(app_api.find_user("Steffen#Nobody"), self.me)
        # ... but never one of a shared login's accounts (rule changed: was a fallback)
        self.assertIsNone(app_api.find_user("family#Nobody"))
        self.assertIsNone(app_api.find_user(""))

    def test_users_by_silo_profile_id(self):
        for user, profile in ((self.kid, "p-kid"), (self.parent, "p-parent")):
            user.silo_profile_id = profile
            user.save(update_fields=["silo_profile_id"])
        self.assertEqual(app_api.find_user("family", "p-kid"), self.kid)
        self.assertEqual(app_api.find_user("family#Parent", "p-kid"), self.kid)
        self.assertEqual(app_api.find_user("", "p-parent"), self.parent)
        # A given profile id never falls back to the login's main account
        self.assertIsNone(app_api.find_user("family", "p-unknown"))
        self.assertIsNone(app_api.find_user("Steffen", "p-unknown"))
        # An account linked before profile ids were stored: its exact
        # login and profile name, never an account that has another id
        self.assertEqual(app_api.find_user("Steffen#Nobody", "p-new"), None)
        self.me.silo_profile_name = "Steffen"
        self.me.save(update_fields=["silo_profile_name"])
        self.assertEqual(app_api.find_user("steffen#steffen", "p-new"), self.me)
        self.assertIsNone(app_api.find_user("family#kid", "p-other"))
        self.parent.is_active = False
        self.parent.save(update_fields=["is_active"])
        self.assertIsNone(app_api.find_user("family", "p-parent"))
        # Through the API: query and body
        response = self.get("app_api_page_version", user="family", profile_id="p-kid")
        self.assertEqual(response.status_code, 200)
        response = self.get("app_api_page_version", user="family", profile_id="nope")
        self.assertEqual(response.json(), {"error": "unknown_user"})
        response = self.post(
            "app_api_feedback",
            {"silo_username": "family", "profile_id": "nope", "action": "seen"},
        )
        self.assertEqual(response.json(), {"error": "unknown_user"})

    def test_shared_login_main_account(self):
        users = get_user_model()
        # Without a profile the shared login's main account: the one named like the login ...
        main = users.objects.create_user(
            username="family", password="x", silo_username="family"
        )
        self.assertEqual(app_api.find_user("family"), main)
        main.is_active = False
        main.save(update_fields=["is_active"])
        # ... else the oldest active one
        self.assertEqual(app_api.find_user("FAMILY"), self.kid)
        self.kid.is_active = False
        self.kid.save(update_fields=["is_active"])
        self.assertEqual(app_api.find_user("family"), self.parent)

    def test_post_only_routes(self):
        response = self.client.get(reverse("app_api_feedback"), **AUTH)
        self.assertEqual(response.status_code, 405)

    def test_unknown_page_is_400(self):
        response = self.get("app_api_page", user="Steffen", page="books")
        self.assertEqual(response.status_code, 400)


class RuleTests(TestCase):
    """Styles, their spacing and one title per row at the top."""

    def test_styles_by_kind(self):
        self.assertEqual(app_api.style_of("foryou"), "poster")
        self.assertEqual(app_api.style_of("foryou-movie"), "poster")
        self.assertEqual(app_api.style_of("because:2"), "because")
        self.assertEqual(app_api.style_of("movie.because:1"), "because")
        self.assertEqual(app_api.style_of("top10"), "top10")
        self.assertEqual(app_api.style_of("tv.unfinished"), "continue")
        self.assertEqual(app_api.style_of("occasion"), "spotlight")
        # Only a single film series with its seed is a collection row (on title pages)
        self.assertEqual(app_api.style_of("series"), "poster")
        self.assertEqual(app_api.style_of("season"), "landscape")
        self.assertEqual(app_api.style_of("two"), "friends")
        self.assertEqual(app_api.style_of("listed"), "because")
        self.assertEqual(app_api.style_of("klassikere"), "landscape")
        self.assertEqual(app_api.base_kind("movie.theme:3"), "theme")

    def test_lifetimes(self):
        self.assertEqual(app_api.lifetime_seconds("top10"), 6 * 3600)
        self.assertEqual(app_api.lifetime_seconds("movie.theme:2"), 8 * 3600)
        self.assertEqual(app_api.lifetime_seconds("occasion"), 3600)
        self.assertGreater(app_api.lifetime_seconds("foryou-tv"), 0)

    def test_no_two_neighbours_share_a_style(self):
        rows = [
            {"id": n, "style": s}
            for n, s in enumerate(
                [
                    "landscape",
                    "landscape",
                    "poster",
                    "poster",
                    "top10",
                    "top10",
                    "because",
                ]
            )
        ]
        spread = app_api.spread_styles(rows)
        styles = [r["style"] for r in spread]
        self.assertEqual(
            styles,
            ["landscape", "poster", "landscape", "poster", "top10", "because", "top10"],
        )
        self.assertEqual(len(spread), len(rows))

    def test_posters_may_be_neighbours_and_lone_repeats_stay(self):
        rows = [{"id": n, "style": s} for n, s in enumerate(["poster", "poster"])]
        self.assertEqual(app_api.spread_styles(rows), rows)
        rows = [{"id": n, "style": s} for n, s in enumerate(["top10", "top10"])]
        self.assertEqual([r["id"] for r in app_api.spread_styles(rows)], [0, 1])

    def test_dedupe_first_rows(self):
        def row(*cids):
            return {"items": [{"id": c} for c in cids]}

        rows = [
            row(*"abcdefghij"),
            row(*"abcdefghijklmnop"),
            row(*"abcd"),
            row(*"ab"),
            row("z"),
            row(*"abcdefghij"),
        ]
        out = app_api.dedupe(rows, first=5, keep=8)
        self.assertEqual([c["id"] for c in out[1]["items"]], list("klmnopab"))
        # Too short to lose them all: it keeps up to its length in repeats
        self.assertEqual([c["id"] for c in out[2]["items"]], list("abcd"))
        self.assertEqual([c["id"] for c in out[4]["items"]], ["z"])
        # Rows below the first five are left as they are
        self.assertEqual(len(out[5]["items"]), 10)


class PageTests(AppApiTestCase):
    """GET page."""

    def setUp(self):
        super().setUp()
        self.calls = []
        for target, kw in (
            (
                "integrations.silo_collections.wanted",
                {"side_effect": fake_wanted(self.calls)},
            ),
            ("integrations.app_rows.app_row", {"return_value": None}),
        ):
            p = patch(target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def test_home_page(self):
        response = self.get("app_api_page", user="Steffen", page="home")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["page"], "home")
        self.assertEqual(data["lang"], "da")
        self.assertTrue(data["catalog_ready"])
        rows = {r["id"]: r for r in data["rows"]}
        self.assertEqual(
            set(rows),
            {
                "foryou",
                "because",
                "new",
                "released",
                "binge",
                "occasion",
                "top10",
            },
        )
        # Every HOME_ROWS row was asked for, and the failing one was left out
        self.assertIn("theme:1", self.calls)
        self.assertNotIn("theme:1", rows)
        for row in data["rows"]:
            self.assertEqual(
                set(row) - {"subtitle", "reason", "seed", "person"},
                {"id", "kind", "title", "style", "items", "lifetime_seconds"},
            )
            self.assertLessEqual(len(row["items"]), app_api.PAGE_ITEMS)
            self.assertNotIn("_key", row)
        # The apps' pinned rows lead: "Til dig" (no new episodes, no evening pick
        # in the morning); "Senest udgivet" is no longer pinned in the apps
        self.assertEqual(data["rows"][0]["id"], "foryou")
        because = rows["because"]
        self.assertEqual(because["style"], "because")
        self.assertEqual(
            because["reason"],
            {"kind": "because", "text": "Fordi du så Seed", "key": "s9"},
        )
        self.assertEqual(because["seed"]["id"], "s9")
        self.assertEqual(because["seed"]["title"], "Frøet")
        self.assertEqual(because["subtitle"], "Du gav den 9")
        self.assertEqual(rows["top10"]["style"], "top10")
        self.assertEqual(rows["occasion"]["style"], "spotlight")
        self.assertEqual(rows["foryou"]["lifetime_seconds"], 3 * 3600)
        # No two neighbours share a style but poster
        styles = [r["style"] for r in data["rows"]]
        for above, below in itertools.pairwise(styles):
            if above == below:
                self.assertEqual(above, "poster")
        # The hero: "Til dig"'s best with a backdrop
        self.assertEqual(len(data["hero"]), app_api.HERO_SIZE)
        self.assertTrue(all(h["backdrop"] for h in data["hero"]))

    def test_cards(self):
        data = self.get("app_api_page", user="Steffen").json()
        foryou = next(r for r in data["rows"] if r["id"] == "foryou")
        card = next(c for c in foryou["items"] if c["id"] == "f0")
        self.assertEqual(
            set(card),
            {
                "id",
                "media_type",
                "tmdb_id",
                "title",
                "original_title",
                "year",
                "overview",
                "genres",
                "runtime",
                "rating",
                "content_rating",
                "poster",
                "backdrop",
                "logo",
                "match",
                "friends",
                "because",
                "seen",
                "planned",
                "added_at",
                "language",
                "countries",
                "ratings",
            },
        )
        self.assertEqual((card["language"], card["countries"]), ("en", ["US"]))
        self.assertEqual(card["media_type"], "movie")
        self.assertEqual(card["match"], 80)
        self.assertEqual(card["friends"], [{"name": "Anna", "rating": 8.5}])
        self.assertEqual(card["poster"], "https://img/f0.jpg")
        seen = next(c for c in foryou["items"] if c["id"] == "f1")
        self.assertTrue(seen["seen"])

    def test_titles_are_not_repeated_in_the_first_rows(self):
        data = self.get("app_api_page", user="Steffen").json()
        taken = set()
        for row in data["rows"][: app_api.DEDUPE_ROWS]:
            got = [c["id"] for c in row["items"]]
            fresh = [c for c in got if c not in taken]
            self.assertGreaterEqual(len(fresh), min(app_api.CLAIM_MIN, len(got)))
            taken |= set(got)

    def test_kept_for_the_window_and_refresh(self):
        self.get("app_api_page", user="Steffen")
        asked = len(self.calls)
        self.get("app_api_page", user="Steffen")
        self.assertEqual(len(self.calls), asked)
        self.get("app_api_page", user="Steffen", lang="en")
        self.assertEqual(len(self.calls), asked * 2)
        self.get("app_api_page", user="Steffen", refresh="1")
        self.assertEqual(len(self.calls), asked * 3)

    def test_marks_leave_a_kept_page(self):
        self.get("app_api_page", user="Steffen")
        NotInterested.objects.create(user=self.me, media_type="movie", tmdb_id="0")
        HomeDismissal.objects.create(user=self.me, kind=app_api.NOT_NOW_KIND, key="f2")
        old = HomeDismissal.objects.create(
            user=self.me, kind=app_api.NOT_NOW_KIND, key="f3"
        )
        HomeDismissal.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=app_api.NOT_NOW_DAYS + 1)
        )
        data = self.get("app_api_page", user="Steffen").json()
        shown = {c["id"] for r in data["rows"] for c in r["items"]}
        self.assertNotIn("f0", shown)  # tmdb 0, not for me
        self.assertNotIn("b0", shown)  # ... any title with that key
        self.assertNotIn("f2", shown)  # not now
        self.assertIn("f3", shown)  # not now ran out

    def test_library_page(self):
        found = {
            "foryou-movie": ("Film til dig", ids("f", 40)),
            "movie.top10": ("Top 10 film i dag", ids("x", 10)),
            "movie.because:1": ("Fordi du så X", ids("b", 20)),
        }

        def wanted(user, row, previous=(), skip=(), memo=None):
            self.calls.append(row)
            return found.get(row)

        with patch("integrations.silo_collections.wanted", side_effect=wanted):
            data = self.get("app_api_page", user="Steffen", page="movie").json()
        self.assertEqual(
            list(dict.fromkeys(self.calls)),
            list(silo_collections.LIBRARY_PAGES["movie"]),
        )
        rows = {r["id"]: r for r in data["rows"]}
        self.assertEqual(set(rows), set(found))
        self.assertEqual(rows["movie.because:1"]["reason"]["kind"], "because")
        self.assertEqual(data["rows"][0]["id"], "foryou-movie")

    def test_daily_pick_leads_the_hero(self):
        pick = fake_cards([title("x5")], self.ctx)[0]
        with patch("app.discover_more.daily_pick", return_value={"card": pick}):
            data = self.get("app_api_page", user="Steffen", refresh="1").json()
        self.assertEqual(data["hero"][0]["id"], "x5")
        self.assertEqual(len(data["hero"]), app_api.HERO_SIZE)


class RowTests(AppApiTestCase):
    """GET rows/<id>."""

    def setUp(self):
        super().setUp()
        self.calls = []
        p = patch(
            "integrations.silo_collections.wanted", side_effect=fake_wanted(self.calls)
        )
        p.start()
        self.addCleanup(p.stop)

    def test_full_row_starts_with_the_page(self):
        page = self.get("app_api_page", user="Steffen").json()
        first = [
            c["id"] for r in page["rows"] if r["id"] == "foryou" for c in r["items"]
        ]
        with patch(
            "app.taste_model.rotation", return_value=ids("f", 60) + ids("x", 20)
        ) as rotation:
            response = self.get("app_api_row", "foryou", user="Steffen")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        rotation.assert_called_once()
        got = [c["id"] for c in data["items"]]
        self.assertEqual(got[: len(first)], first)
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual(len(got), 80)
        self.assertEqual(data["total"], 80)
        self.assertEqual(data["style"], "poster")

    def test_full_because_row_from_its_seed(self):
        self.catalog.add(title("s9", title_da="Frøet", language="da"))
        self.get("app_api_page", user="Steffen")
        with patch(
            "app.discover_more._alike_titles",
            return_value=[title(c) for c in ids("b", 50)],
        ) as alike:
            data = self.get("app_api_row", "because", user="Steffen").json()
        self.assertEqual(alike.call_args[0][2].content_id, "s9")
        self.assertEqual(len(data["items"]), 50)
        self.assertEqual(data["seed"]["id"], "s9")

    def test_unknown_row(self):
        response = self.get("app_api_row", "nothing", user="Steffen")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "unknown_row"})

    def test_row_not_on_the_page_now(self):
        response = self.get("app_api_row", "gems", user="Steffen")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "empty_row"})


class TitleTests(AppApiTestCase):
    """GET titles/<id> and titles/<id>/why."""

    def test_title(self):
        self.catalog.add(
            title(
                "f7",
                collection_id="99",
                collection_name="Saga",
                title_da="Dansk titel",
                overview_da="Et dansk plot.",
            )
        )
        item = Item.objects.create(
            media_id="7",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Title f7",
            image="img",
        )
        Movie.objects.create(
            item=item, user=self.me, status=Status.COMPLETED.value, score=8
        )
        with patch(
            "app.discover.more_like_this",
            return_value=fake_cards([title("x1"), title("x2")], self.ctx),
        ) as alike:
            response = self.get("app_api_title", "f7", user="Steffen")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        # Like the website: the Danish title only for Danish-language titles
        self.assertEqual(data["title"], "Title f7")
        self.assertEqual(data["overview"], "Et dansk plot.")
        self.assertEqual(data["original_title"], "Title f7")
        self.assertEqual(data["collection"], {"id": "99", "name": "Saga"})
        self.assertEqual(data["cast"], [{"tmdb_id": "20", "name": "Joe Actor"}])
        self.assertEqual(
            data["directors"], [{"tmdb_id": "10", "name": "Jane Director"}]
        )
        self.assertEqual(data["mine"], {"score": 8.0, "status": "Completed"})
        self.assertEqual([c["id"] for c in data["more_like_this"]], ["x1", "x2"])
        self.assertFalse(data["in_silo"])
        self.assertEqual(alike.call_args.kwargs["limit"], 20)
        english = self.get("app_api_title", "f7", user="Steffen", lang="en").json()
        self.assertEqual(english["title"], "Title f7")
        self.assertEqual(english["overview"], "An English plot.")

    def test_silo_ratings(self):
        from integrations import silo_ratings
        from users.models import SiloTitle

        silo_ratings.forget()
        self.addCleanup(silo_ratings.forget)
        SiloTitle.objects.create(
            content_id="f7",
            media_type="movie",
            tmdb_id="7",
            title="Title f7",
            imdb_rating=7.8,
            tmdb_rating=7.6,
            rt_critics=92,
            rt_audience=55,
        )
        self.catalog.add(title("f7"))
        with patch(
            "app.discover.more_like_this",
            return_value=fake_cards([title("x1")], self.ctx),
        ):
            data = self.get("app_api_title", "f7", user="Steffen").json()
        self.assertEqual(
            data["ratings"],
            {
                "imdb": 7.8,
                "rt_critics": 92,
                "rt_audience": 55,
                "tmdb": 7.6,
                "trakt": None,
            },
        )
        self.assertEqual(
            data["ratings_detail"]["rt_critics"],
            {"value": 92, "votes": None, "state": "fresh"},
        )
        self.assertEqual(data["ratings_detail"]["rt_audience"]["state"], "spilled")
        self.assertNotIn("trakt", data["ratings_detail"])
        # Titles Silo has no rating for: null on the card, nothing on the page
        self.assertIsNone(data["more_like_this"][0]["ratings"])
        other = self.get("app_api_title", "f8", user="Steffen").json()
        self.assertIsNone(other["ratings"])
        self.assertEqual(other["ratings_detail"], {})

    def test_unknown_title(self):
        response = self.get("app_api_title", "nope", user="Steffen")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "unknown_title"})

    def test_why(self):
        why = {
            "also": title("x1"),
            "match": 91,
            "points": ["genren drama"],
            "like": title("x2"),
            "friends": {"avg": 8.5, "names": ["Anna"]},
            "rating": 7.5,
            "votes": 500,
            "picked": False,
        }
        with (
            patch("app.discover_more.why", return_value=why),
            patch("app.ai_text.why_sentence", return_value="Du vil elske den.") as ai,
        ):
            data = self.get("app_api_why", "f3", user="Steffen").json()
            self.assertNotIn("sentence", data)
            ai.assert_not_called()
            with_ai = self.get("app_api_why", "f3", user="Steffen", ai="1").json()
        self.assertEqual(data["match"], 91)
        self.assertEqual(data["points"], ["genren drama"])
        self.assertEqual(data["like"]["id"], "x2")
        self.assertEqual(data["also"]["id"], "x1")
        self.assertEqual(data["friends"], {"avg": 8.5, "names": ["Anna"]})
        self.assertEqual(with_ai["sentence"], "Du vil elske den.")


class FeedbackTests(AppApiTestCase):
    """POST feedback."""

    def send(self, action, content_id="f5", **extra):
        return self.post(
            "app_api_feedback",
            {
                "silo_username": "Steffen",
                "action": action,
                "content_id": content_id,
                **extra,
            },
        )

    def movie(self, status, score=None):
        item = Item.objects.create(
            media_id="5",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Title f5",
            image="img",
        )
        return Movie.objects.create(item=item, user=self.me, status=status, score=score)

    def test_not_for_me_and_undo(self):
        response = self.send("not_for_me")
        self.assertEqual(response.json(), {"ok": True})
        self.assertTrue(
            NotInterested.objects.filter(user=self.me, tmdb_id="5").exists()
        )
        self.send("undo_not_for_me")
        self.assertFalse(NotInterested.objects.filter(user=self.me).exists())

    def test_rate_a_tracked_title(self):
        entry = self.movie(Status.COMPLETED.value)
        self.assertEqual(self.send("rate", value=8.5).json(), {"ok": True})
        entry.refresh_from_db()
        self.assertEqual(float(entry.score), 8.5)
        self.send("rate", value=0)
        entry.refresh_from_db()
        self.assertIsNone(entry.score)

    def test_rate_an_untracked_title_tracks_it(self):
        with patch("app.tracking.track_media") as track:
            self.send("rate", value="9")
        args = track.call_args[0]
        self.assertEqual(args[:4], (self.me, "movie", "5", "tmdb"))
        self.assertEqual(args[4], {"status": "Completed", "score": 9.0})

    def test_bad_values(self):
        self.assertEqual(self.send("rate", value="lots").status_code, 400)
        self.assertEqual(self.send("rate", value=11).status_code, 400)
        self.assertEqual(self.send("dance").status_code, 400)
        self.assertEqual(self.send("seen", content_id="nope").status_code, 404)
        response = self.client.post(
            reverse("app_api_feedback"),
            data="{",
            content_type="application/json",
            **AUTH,
        )
        self.assertEqual(response.status_code, 400)

    def test_watchlist(self):
        with patch("app.discover.plan", return_value=True) as plan:
            self.assertEqual(self.send("watchlist_add").json(), {"ok": True})
        plan.assert_called_once_with(self.me, "movie", "5")
        with patch("app.discover.plan", return_value=False):
            self.assertEqual(self.send("watchlist_add").status_code, 502)

        entry = self.movie(Status.PLANNING.value)
        with (
            patch("integrations.silo.client_for", return_value=None) as client,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.send("watchlist_remove")
        self.assertFalse(Movie.objects.filter(pk=entry.pk).exists())
        client.assert_called_once_with(self.me)

    def test_watchlist_remove_leaves_watched_titles(self):
        entry = self.movie(Status.COMPLETED.value)
        self.send("watchlist_remove")
        self.assertTrue(Movie.objects.filter(pk=entry.pk).exists())

    def test_seen(self):
        entry = self.movie(Status.PLANNING.value)
        self.send("seen")
        entry.refresh_from_db()
        self.assertEqual(entry.status, Status.COMPLETED.value)

    def test_seen_untracked(self):
        with patch("app.tracking.track_media") as track:
            self.send("seen")
        self.assertEqual(track.call_args[0][4], {"status": "Completed"})

    def test_not_now(self):
        self.send("not_now")
        self.send("not_now")
        self.assertEqual(
            HomeDismissal.objects.filter(
                user=self.me, kind=app_api.NOT_NOW_KIND, key="f5"
            ).count(),
            1,
        )


class FewerRowTests(AppApiTestCase):
    """POST feedback fewer_row / undo_fewer_row, and the pages after."""

    def setUp(self):
        super().setUp()
        self.calls = []
        p = patch(
            "integrations.silo_collections.wanted", side_effect=fake_wanted(self.calls)
        )
        p.start()
        self.addCleanup(p.stop)

    def send(self, action, row_id="new"):
        return self.post(
            "app_api_feedback",
            {"silo_username": "Steffen", "action": action, "row_id": row_id},
        )

    def marks(self):
        return set(
            HomeDismissal.objects.filter(
                user=self.me, kind=app_api.FEWER_ROW_KIND
            ).values_list("key", flat=True)
        )

    def test_marks_count_and_undo(self):
        self.assertEqual(self.send("fewer_row", "movie.theme:3").json(), {"ok": True})
        self.assertEqual(self.marks(), {"theme"})
        self.assertEqual(app_api.fewer_rows(self.me), {"theme": 1})
        self.send("fewer_row", "theme:1")
        self.assertEqual(self.marks(), {"theme", "theme#2"})
        self.assertEqual(app_api.fewer_rows(self.me), {"theme": 2})
        self.send("undo_fewer_row", "theme:7")
        self.assertEqual(self.marks(), set())

    def test_marks_by_row_key(self):
        def send(action, row_id, key):
            return self.post(
                "app_api_feedback",
                {
                    "silo_username": "Steffen",
                    "action": action,
                    "row_id": row_id,
                    "row_key": key,
                },
            )

        send("fewer_row", "theme:3", "dogs")
        self.assertEqual(self.marks(), {"theme:dogs"})
        self.assertEqual(app_api.fewer_rows(self.me), {"theme": 1, "theme:dogs": 1})
        # The same row again: still one ask
        send("fewer_row", "theme:1", "dogs")
        self.assertEqual(app_api.fewer_rows(self.me)["theme"], 1)
        rows = [
            {"id": "theme:1", "kind": "theme", "reason": {"key": "dogs"}},
            {"id": "theme:2", "kind": "theme", "reason": {"key": "cats"}},
            {"id": "new", "kind": "new"},
        ]
        fewer = app_api.fewer_rows(self.me)
        self.assertEqual(
            [r["id"] for r in app_api.with_fewer(rows, fewer)], ["new", "theme:2"]
        )
        # A second key of the kind: every row of the kind is left out
        send("fewer_row", "theme:2", "cats")
        fewer = app_api.fewer_rows(self.me)
        self.assertEqual([r["id"] for r in app_api.with_fewer(rows, fewer)], ["new"])
        send("undo_fewer_row", "theme:2", "cats")
        self.assertEqual(self.marks(), {"theme:dogs"})

    def test_the_key_comes_from_the_kept_page(self):
        data = self.get("app_api_page", user="Steffen").json()
        because = next(r for r in data["rows"] if r["kind"] == "because")
        self.assertEqual(because["reason"]["key"], "s9")
        self.send("fewer_row", because["id"])
        self.assertEqual(self.marks(), {"because:s9"})

    def test_til_dig_can_not_be_asked_for_less(self):
        for row in ("foryou", "foryou-movie", "continue"):
            response = self.send("fewer_row", row)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"error": "row_not_adjustable"})
        self.assertEqual(self.marks(), set())

    def test_an_old_mark_starts_again(self):
        self.send("fewer_row", "because:2")
        HomeDismissal.objects.filter(user=self.me).update(
            created_at=timezone.now() - timedelta(days=app_api.FEWER_ROW_DAYS + 1)
        )
        self.assertEqual(app_api.fewer_rows(self.me), {})
        self.send("fewer_row", "because:1")
        self.assertEqual(self.marks(), {"because"})
        self.assertEqual(app_api.fewer_rows(self.me), {"because": 1})

    def test_needs_a_row(self):
        response = self.send("fewer_row", "")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "missing_row_id"})

    def test_kept_page_changes_at_once(self):
        first = [
            r["id"] for r in self.get("app_api_page", user="Steffen").json()["rows"]
        ]
        self.assertNotEqual(first[-1], "new")
        asked = len(self.calls)
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            self.send("fewer_row", "new")
            once = [
                r["id"] for r in self.get("app_api_page", user="Steffen").json()["rows"]
            ]
            # The last page answered with the mark laid over, a new one built in a job
            delay.assert_called_once_with(self.me.id, "home", "da", ANY)
            self.assertEqual(len(self.calls), asked)
            self.assertEqual(once[-1], "new")
            self.assertEqual(sorted(once), sorted(first))
            self.send("fewer_row", "new")
            twice = [
                r["id"] for r in self.get("app_api_page", user="Steffen").json()["rows"]
            ]
            self.assertNotIn("new", twice)
            self.send("undo_fewer_row", "new")
        rebuilt = self.get("app_api_page", user="Steffen", refresh="1").json()
        self.assertIn("new", [r["id"] for r in rebuilt["rows"]])

    def test_a_built_page_puts_the_kind_last(self):
        self.send("fewer_row", "top10")
        self.send("fewer_row", "popular")
        self.send("fewer_row", "popular")
        rows = [
            r["id"]
            for r in self.get("app_api_page", user="Steffen", refresh="1").json()[
                "rows"
            ]
        ]
        self.assertEqual(rows[-1], "top10")
        self.assertNotIn("popular", rows)

    def test_with_fewer(self):
        rows = [{"id": i, "kind": k} for i, k in enumerate(["a", "b", "a", "c"])]
        self.assertEqual(
            [r["id"] for r in app_api.with_fewer(rows, {"a": 1})], [1, 3, 0, 2]
        )
        self.assertEqual([r["id"] for r in app_api.with_fewer(rows, {"a": 2})], [1, 3])
        self.assertEqual(app_api.with_fewer(rows, {}), rows)


class EventTests(AppApiTestCase):
    """POST events."""

    def test_impressions_and_opened(self):
        with (
            patch("app.impressions.record") as record,
            patch("app.impressions.opened") as opened,
            patch("app.discover_more.impression_slot", return_value="slot-1"),
        ):
            response = self.post(
                "app_api_events",
                {
                    "silo_username": "Steffen",
                    "impressions": [
                        {"row": "because:2", "ids": ["f1", "f2"]},
                        {"row": "", "ids": ["f3"]},
                        "junk",
                    ],
                    "opened": {"row": "movie.theme:3", "id": "f2"},
                },
            )
        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(record.call_count, 2)
        # Counted by the row's kind, as the apps' rows (app_api.app_learned_points)
        record.assert_any_call(self.me, ["f1", "f2"], "slot-1", row="app:because")
        record.assert_any_call(self.me, ["f3"], "slot-1", row=None)
        opened.assert_called_once_with(self.me, "f2", row="app:theme")

    def test_capped(self):
        with patch("app.impressions.record") as record:
            self.post(
                "app_api_events",
                {
                    "silo_username": "Steffen",
                    "impressions": [
                        {"row": "a", "ids": ids("f", 150)},
                        {"row": "b", "ids": ids("x", 150)},
                    ],
                },
            )
        counted = sum(len(c[0][1]) for c in record.call_args_list)
        self.assertEqual(counted, app_api.EVENTS_MOST)


class SearchTests(AppApiTestCase):
    """GET search and mood."""

    def test_search(self):
        with (
            patch("integrations.search_index.get_snapshot", return_value=None),
            patch(
                "integrations.app_api.search_titles",
                return_value=[title("f1"), title("t2", "tv")],
            ) as search,
        ):
            data = self.get("app_api_search", user="Steffen", q="title").json()
        self.assertEqual(search.call_args[0][1], "title")
        self.assertEqual([c["id"] for c in data["results"]], ["f1", "t2"])
        self.assertIsNone(data["suggestion"])

    def test_search_suggests_a_name(self):
        with (
            patch("integrations.search_index.get_snapshot", return_value=None),
            patch("integrations.app_api.search_titles", return_value=[]),
            patch(
                "app.mood_search.closest_title",
                side_effect=lambda _q, media_type=None, **_kw: (
                    "Breaking Bad" if media_type in ("tv", None) else ""
                ),
            ),
        ):
            data = self.get("app_api_search", user="Steffen", q="braking bad").json()
        self.assertEqual(data["results"], [])
        self.assertEqual(data["suggestion"], "Breaking Bad")

    def test_search_titles_needs_a_query(self):
        self.assertEqual(app_api.search_titles(self.me, "a"), [])

    def test_mood(self):
        cards = fake_cards([title("f4")], self.ctx)
        with (
            patch("app.discover.results", return_value=(cards, 1)) as results,
            patch("app.discover.mood_plan", return_value={"simple": False}),
        ):
            data = self.get(
                "app_api_mood", user="Steffen", q="noget med hunde", type="tv"
            ).json()
        filters = results.call_args[0][1]
        self.assertEqual(filters.type, "tv")
        self.assertTrue(filters.mood)
        self.assertEqual(data["total"], 1)
        self.assertFalse(data["simple"])
        self.assertEqual(data["results"][0]["id"], "f4")

    def test_empty_mood(self):
        data = self.get("app_api_mood", user="Steffen", q="  ").json()
        self.assertEqual(data["results"], [])


class FakeStore:
    """The catalog file, for the visible titles."""

    name = "catalog-1.duckdb"

    def __init__(self, ids):
        self.ids = ids
        self.asked = 0

    def rows(self, sql, params):
        self.asked += 1
        return [(cid,) for cid in self.ids]


class VisibleTests(AppApiTestCase):
    """GET catalog/visible."""

    def test_etag(self):
        store = FakeStore(["a", "b", "c"])
        with patch("integrations.catalog_store.get", return_value=store):
            response = self.get("app_api_visible", user="Steffen")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["ids"], ["a", "b", "c"])
            self.assertEqual(response["ETag"], f'"{data["version"]}"')
            again = self.client.get(
                reverse("app_api_visible"),
                {"user": "Steffen"},
                HTTP_IF_NONE_MATCH=response["ETag"],
                **AUTH,
            )
            self.assertEqual(again.status_code, 304)
            self.assertEqual(again["ETag"], response["ETag"])
            self.assertEqual(store.asked, 1)  # kept while the catalog is the same
            # Silo's catalog changed for the user: a new version
            cache.set(f"silo-visible-version-{self.me.id}", 5)
            store.ids = ["a", "b"]
            changed = self.client.get(
                reverse("app_api_visible"),
                {"user": "Steffen"},
                HTTP_IF_NONE_MATCH=response["ETag"],
                **AUTH,
            )
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], response["ETag"])

    def test_no_catalog_yet(self):
        with patch("integrations.silo_catalog.has_index", return_value=False):
            data = self.get("app_api_visible", user="Steffen").json()
        self.assertEqual(data["ids"], [])


@override_settings(APP_API_SECRET=SECRET)
class UnmockedTests(TestCase):
    """The real row functions for a user whose Silo catalog is not read yet."""

    def setUp(self):
        cache.clear()
        get_user_model().objects.create_user(
            username="sb", password="x", silo_username="Steffen"
        )

    def test_pages_answer_without_a_catalog(self):
        with patch("integrations.app_new._tmdb_coming", return_value=[]):
            for page in app_api.PAGES:
                response = self.client.get(
                    reverse("app_api_page"), {"user": "Steffen", "page": page}, **AUTH
                )
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertFalse(data["catalog_ready"])
                self.assertEqual(data["rows"], [])

    def test_visible_without_a_catalog(self):
        response = self.client.get(
            reverse("app_api_visible"), {"user": "Steffen"}, **AUTH
        )
        self.assertEqual(response.json()["ids"], [])


class PageCacheTests(TestCase):
    """cached_page: first page built in the request, later windows from the last page."""

    def setUp(self):
        cache.clear()
        language = translation.override("da")
        language.__enter__()
        self.addCleanup(language.__exit__, None, None, None)
        self.user = get_user_model().objects.create_user(username="c", password="x")
        self.built = []

        def fake_build(user, page):
            self.built.append(page)
            return {"page": page, "n": len(self.built), "hero": [], "rows": []}

        patcher = patch.object(app_api, "build_page", side_effect=fake_build)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_first_page_is_built_and_kept(self):
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            first = app_api.cached_page(self.user, "home")
            again = app_api.cached_page(self.user, "home")
        self.assertEqual(first, again)
        self.assertEqual(self.built, ["home"])
        delay.assert_not_called()

    def test_new_window_answers_last_page_and_queues_one_build(self):
        with patch("app.taste_model.slot", return_value="w1"):
            app_api.cached_page(self.user, "home")
        with (
            patch("app.taste_model.slot", return_value="w2"),
            patch("integrations.tasks.app_api_build_page.delay") as delay,
        ):
            stale = app_api.cached_page(self.user, "home")
            app_api.cached_page(self.user, "home")
        self.assertEqual(stale["n"], 1)
        self.assertEqual(self.built, ["home"])
        delay.assert_called_once_with(self.user.id, "home", "da", ANY)

    def test_background_build_stores_the_page_and_frees_the_lock(self):
        from integrations import tasks

        lock = app_api.BUILD_LOCK_KEY.format(
            user_id=self.user.id, page="home", lang="da"
        )
        cache.set(lock, 1)
        tasks.app_api_build_page(self.user.id, "home", "da")
        self.assertIsNone(cache.get(lock))
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            found = app_api.cached_page(self.user, "home")
        self.assertEqual(found["n"], 1)
        delay.assert_not_called()

    def test_refresh_builds_again(self):
        app_api.cached_page(self.user, "home")
        app_api.cached_page(self.user, "home", refresh=True)
        self.assertEqual(self.built, ["home", "home"])


class NewPageTests(AppApiTestCase):
    """GET page?page=new: "Nyt og kommende"."""

    def setUp(self):
        super().setUp()
        self.calls = []
        when = timezone.now() + timedelta(days=2)
        self.when = when
        by_tmdb = {
            ("tv", "1"): title("t1", "tv"),
            ("tv", "3"): title("t3", "tv"),
            ("tv", "4"): title("t4", "tv"),
            ("movie", "5"): title("f5"),
        }
        for target, kwargs in (
            (
                "integrations.silo_collections.wanted",
                {"side_effect": fake_wanted(self.calls)},
            ),
            (
                "integrations.silo_home.new_episodes",
                {
                    "return_value": [
                        {
                            "title": "Serie",
                            "content_id": "t1",
                            "tmdb_id": "1",
                            "season": 2,
                            "episode": 5,
                            "episode_title": "Fem",
                            "unplayed": 3,
                        },
                        {
                            "title": "Gammel",
                            "season": 1,
                            "episode": 1,
                        },  # kept from before: no ids
                    ]
                },
            ),
            (
                "events.models.EventManager.get_user_events",
                {"return_value": self.events(when)},
            ),
            ("integrations.app_new._tmdb_coming", {"return_value": []}),
            (
                "integrations.silo_catalog.find_many",
                {
                    "side_effect": lambda _u, keys: {
                        k: by_tmdb[k] for k in keys if k in by_tmdb
                    }
                },
            ),
            ("integrations.silo_seasons.alerts", {"return_value": []}),
            (
                "integrations.silo_title.my_requests",
                {
                    "return_value": [
                        {
                            "title": "Ønsket",
                            "year": 2024,
                            "media_type": "movie",
                            "tmdb_id": 777,
                            "state": "pending",
                            "state_label": "Venter",
                            "created_at": "2026-12-01T10:00:00Z",
                            "poster": "https://image.tmdb.org/t/p/w185/p.jpg",
                        },
                        {
                            "title": "Kendt",
                            "media_type": "movie",
                            "tmdb_id": 5,
                            "state": "available",
                            "state_label": "Klar",
                            "created_at": "2026-11-01T10:00:00Z",
                        },
                    ]
                },
            ),
            (
                "integrations.silo_catalog.lookup_many",
                {
                    "side_effect": lambda keys: {
                        k: title("f5") for k in keys if k == ("movie", "5")
                    }
                },
            ),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def events(when):
        """Calendar events: premieres, a week's episode, a title in "Nye afsnit"."""
        from events.models import Event

        def season(tmdb_id, number, name):
            return Item(
                media_id=tmdb_id,
                source=Sources.TMDB.value,
                media_type=MediaTypes.SEASON.value,
                title=name,
                image=f"https://img/s{tmdb_id}.jpg",
                season_number=number,
            )

        return [
            Event(item=season("3", 4, "T3"), content_number=1, datetime=when),
            Event(item=season("3", 4, "T3"), content_number=2, datetime=when),
            Event(item=season("4", 1, "T4"), content_number=1, datetime=when),
            Event(item=season("5", 2, "Weekly"), content_number=6, datetime=when),
            # Already in "Nye afsnit": not again
            Event(item=season("1", 3, "Serie"), content_number=1, datetime=when),
            Event(
                item=season("99", 2, "Not in Silo"),
                content_number=1,
                datetime=when + timedelta(days=1),
            ),
        ]

    def test_new_page(self):
        response = self.get("app_api_page", user="Steffen", page="new")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["page"], "new")
        self.assertEqual(data["hero"], [])
        rows = {r["id"]: r for r in data["rows"]}
        self.assertEqual(
            set(rows),
            {"new_episodes", "upcoming", "new_for_you", "released", "requests"},
        )
        episodes = rows["new_episodes"]
        self.assertEqual(
            (episodes["kind"], episodes["style"]), ("new_episodes", "landscape")
        )
        card = episodes["items"][0]
        self.assertEqual(
            (card["id"], card["season"], card["episode"], card["episode_title"]),
            ("t1", 2, 5, "Fem"),
        )
        coming = rows["upcoming"]
        self.assertEqual(coming["style"], "coming")
        # One card per title: premieres only, not the week's episodes, not t1
        self.assertEqual(
            [c["id"] for c in coming["items"]], ["t3", "t4", "request-tv-99"]
        )
        self.assertEqual(coming["items"][0]["date"], self.when.isoformat())
        self.assertEqual(coming["items"][0]["season"], 4)
        self.assertEqual(coming["items"][0]["because"], "Sæson 4")
        self.assertEqual(coming["items"][1]["because"], "Ny serie")
        self.assertEqual(coming["items"][2]["media_type"], "tv")
        self.assertEqual(coming["items"][2]["poster"], "https://img/s99.jpg")
        new = rows["new_for_you"]
        self.assertEqual(new["kind"], "new_for_you")
        self.assertEqual(new["items"][0]["date"], new["items"][0]["added_at"])
        self.assertIn("new", self.calls)
        asked = rows["requests"]["items"]
        self.assertEqual([c["id"] for c in asked], ["request-movie-777", "f5"])
        self.assertEqual(asked[0]["request_state"], "pending")
        self.assertEqual(asked[0]["poster"], "https://image.tmdb.org/t/p/w500/p.jpg")
        self.assertEqual(asked[1]["request_state_label"], "Klar")
        self.assertEqual(asked[0]["date"], "2026-12-01T10:00:00Z")
        styles = [r["style"] for r in data["rows"]]
        for above, below in itertools.pairwise(styles):
            if above == below:
                self.assertEqual(above, "poster")

    def test_rows_of_the_new_page(self):
        response = self.get("app_api_row", "upcoming", user="Steffen")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 3)
        self.assertEqual(
            self.get("app_api_row", "new_seasons", user="Steffen").status_code, 404
        )

    def test_coming_titles_that_fit_the_users_taste(self):
        soon = (timezone.localdate() + timedelta(days=10)).isoformat()
        later = (timezone.localdate() + timedelta(days=40)).isoformat()
        self.ctx.genres = {"drama": 1.0, "comedy": 0.1}

        def coming(kind, genre_ids):
            self.assertEqual(genre_ids, ["18"])
            if kind == "tv":
                return []
            field = "primary_release_date"
            return [
                (
                    field,
                    {"id": 1, "title": "Seen", field: soon, "poster_path": "/s.jpg"},
                ),
                (
                    field,
                    {
                        "id": 70,
                        "title": "Ny film",
                        field: later,
                        "poster_path": "/p.jpg",
                        "backdrop_path": "/b.jpg",
                    },
                ),
                (field, {"id": 71, "title": "No poster", field: soon}),
            ]

        with patch("integrations.app_new._tmdb_coming", side_effect=coming):
            data = self.get("app_api_page", user="Steffen", page="new").json()
        coming_row = next(r for r in data["rows"] if r["id"] == "upcoming")
        cards = {c["id"]: c for c in coming_row["items"]}
        self.assertNotIn("request-movie-1", cards)  # seen
        self.assertNotIn("request-movie-71", cards)  # no poster
        film = cards["request-movie-70"]
        self.assertEqual(film["because"], "Passer til din smag")
        self.assertEqual(film["date"], later)
        self.assertEqual(film["poster"], "https://image.tmdb.org/t/p/w500/p.jpg")
        self.assertEqual(film["backdrop"], "https://image.tmdb.org/t/p/w780/b.jpg")
        # By date: the followed premieres come first, the film later
        self.assertEqual(coming_row["items"][-1]["id"], "request-movie-70")

    def test_people_new(self):
        from app.models import PersonTitleAlert

        PersonTitleAlert.objects.create(
            user=self.me, content_id="f1", person_id="500", person_name="Mads"
        )
        PersonTitleAlert.objects.create(
            user=self.me, content_id="f2", person_id="500", person_name="Mads"
        )
        data = self.get("app_api_page", user="Steffen", page="new").json()
        row = next(r for r in data["rows"] if r["id"] == "people_new")
        # Only what the user can see in Silo (visible_among gives f1)
        self.assertEqual([c["id"] for c in row["items"]], ["f1"])
        self.assertEqual(row["items"][0]["person"], {"tmdb_id": "500", "name": "Mads"})
        self.assertEqual(row["items"][0]["because"], "Med Mads")

    def test_a_failing_source_leaves_its_row_out(self):
        with patch(
            "integrations.silo_home.new_episodes", side_effect=RuntimeError("boom")
        ):
            data = self.get(
                "app_api_page", user="Steffen", page="new", refresh="1"
            ).json()
        self.assertNotIn("new_episodes", [r["id"] for r in data["rows"]])
        self.assertIn("upcoming", [r["id"] for r in data["rows"]])


class FollowTests(AppApiTestCase):
    """POST people/<id>/follow."""

    def follow(self, person_id, follow):
        return self.client.post(
            reverse("app_api_follow", args=[person_id]),
            data={"silo_username": "Steffen", "follow": follow},
            content_type="application/json",
            **AUTH,
        )

    def test_follow_and_unfollow(self):
        from app.models import FollowedPerson

        found = {
            "id": "500",
            "name": "Mads",
            "image": "https://img/m.jpg",
            "department": "Acting",
        }
        with patch("app.people.person", return_value=found):
            self.assertEqual(
                self.follow("500", True).json(), {"ok": True, "following": True}
            )
            self.assertEqual(self.follow("500", True).json()["following"], True)
        follow = FollowedPerson.objects.get(user=self.me, person_id="500")
        self.assertEqual((follow.name, follow.department), ("Mads", "Acting"))
        with patch("app.people.person") as tmdb:
            self.assertEqual(
                self.follow("500", False).json(), {"ok": True, "following": False}
            )
        tmdb.assert_not_called()
        self.assertFalse(FollowedPerson.objects.filter(user=self.me).exists())

    def test_bad_follows(self):
        with patch("app.people.person", return_value=None):
            self.assertEqual(self.follow("9", True).status_code, 404)
        self.assertEqual(self.follow("abc", True).status_code, 404)
        self.assertEqual(self.follow("9", "yes").status_code, 400)


@override_settings(APP_API_SECRET=SECRET, ADMIN_API_SECRET="admin-only-secret")
class AuditV4AppApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.me = get_user_model().objects.create_user(
            username="audit_api_user", password="x", silo_username="Steffen"
        )

    def test_mark_fewer_row_does_not_resurrect_expired_dismissals(self):
        old = HomeDismissal.objects.create(
            user=self.me, kind=app_api.FEWER_ROW_KIND, key="theme:old"
        )
        expired_at = timezone.now() - timedelta(days=app_api.FEWER_ROW_DAYS + 5)
        HomeDismissal.objects.filter(pk=old.pk).update(created_at=expired_at)
        app_api.mark_fewer_row(self.me, "theme:1", key="new")
        old.refresh_from_db()
        self.assertEqual(old.created_at, expired_at)

    def test_admin_rebuild_secret_validation_cooldown_and_celery_enqueue(self):
        url = reverse("app_api_admin_rebuild")
        # Regular APP_API_SECRET is rejected when ADMIN_API_SECRET is configured
        resp = self.client.post(url, data={}, content_type="application/json", **AUTH)
        self.assertEqual(resp.status_code, 403)
        admin_auth = {"HTTP_AUTHORIZATION": "Bearer admin-only-secret"}
        # Non-boolean flag is rejected with 400
        resp = self.client.post(
            url,
            data={"plots": "yes"},
            content_type="application/json",
            **admin_auth,
        )
        self.assertEqual(resp.status_code, 400)
        with (
            patch("integrations.plots.running", return_value=False),
            patch("integrations.plots.configured", return_value=True),
            patch("integrations.plots.start") as start_local,
            patch("integrations.tasks.silo_plot_vectors.delay") as queue_plots,
            patch("integrations.tasks.silo_catalog_store.delay") as queue_catalog,
        ):
            resp = self.client.post(
                url,
                data={
                    "collections": False,
                    "pages": False,
                    "plots": True,
                    "catalog": True,
                },
                content_type="application/json",
                **admin_auth,
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["plots"], "queued")
            self.assertEqual(body["catalog"], "queued")
            start_local.assert_not_called()
            queue_plots.assert_called_once_with(force=True)
            queue_catalog.assert_called_once_with(urgent=True)
            # Immediate repeat triggers 429 cooldown with Retry-After
            again = self.client.post(
                url,
                data={"collections": False, "pages": False, "plots": True},
                content_type="application/json",
                **admin_auth,
            )
            self.assertEqual(again.status_code, 429)
            self.assertIn("Retry-After", again.headers)
            self.assertGreaterEqual(int(again.headers["Retry-After"]), 1)

    def test_hero_populates_why_for_all_items(self):
        from unittest.mock import Mock

        card_a = {
            "id": "m1",
            "media_type": "movie",
            "tmdb_id": "1",
            "title": "A",
            "backdrop": "https://img/a.jpg",
            "added_at": "2026-12-01T00:00:00Z",
            "because": "Fordi du så X",
            "friends": [],
            "seen": False,
        }
        card_b = {
            "id": "m2",
            "media_type": "movie",
            "tmdb_id": "2",
            "title": "B",
            "backdrop": "https://img/b.jpg",
            "added_at": "2026-12-02T00:00:00Z",
            "because": None,
            "friends": [],
            "seen": False,
        }
        rows = [
            {"id": "new", "kind": "new", "items": [card_a]},
            {"id": "foryou", "kind": "foryou", "items": [card_b]},
        ]
        with (
            patch("app.discover_more.daily_pick", return_value=None),
            patch("integrations.silo_catalog.get_many", return_value={}),
            patch("integrations.app_wave2.taste_known", return_value=True),
        ):
            hero = app_api._hero(self.me, rows, Mock(), page="home")
        self.assertEqual(len(hero), 2)
        for item in hero:
            self.assertIsInstance(item.get("why"), list)
            self.assertTrue(item["why"])
