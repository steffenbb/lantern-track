"""The apps' waves 1-3 on Lantern Track (integrations.app_more and app_api's freshness)."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from app.models import (
    TV,
    Episode,
    HomeDismissal,
    Item,
    MediaTypes,
    Movie,
    Season,
    Sources,
    Status,
)
from friends.models import Friendship, Recommendation
from integrations import app_api, app_more
from integrations.tests.test_app_api import AUTH, AppApiTestCase, title
from lists.models import CustomList
from users.models import NewSeasonAlert, SiloTitle


def movie_item(tmdb_id, name="A film"):
    return Item.objects.create(
        media_id=str(tmdb_id),
        source=Sources.TMDB.value,
        media_type=MediaTypes.MOVIE.value,
        title=name,
        image=f"https://img/{tmdb_id}.jpg",
    )


class MoreTestCase(AppApiTestCase):
    def post_json(self, name, body, *args):
        return self.client.post(
            reverse(name, args=args),
            data=body,
            content_type="application/json",
            **AUTH,
        )


class TitleExtrasTests(MoreTestCase):
    """titles/<id> gains the film series, brands, tracking, following and the book."""

    def test_title_extras(self):
        self.catalog.add(title("f7", collection_id="99", collection_name="Saga"))
        SiloTitle.objects.create(
            content_id="f7",
            media_type="movie",
            tmdb_id="7",
            title="Title f7",
            brands=[
                [
                    "company-923",
                    "Legendary",
                    "https://image.tmdb.org/t/p/w300/l.png",
                    "US",
                ],
                ["network-1", "HBO", "", "US"],
            ],
        )
        box = {
            "id": "99",
            "name": "Saga",
            "parts": [
                {
                    "tmdb_id": "7",
                    "title": "Title f7",
                    "year": 2020,
                    "image": "i7",
                    "number": 1,
                    "seen": True,
                    "current": True,
                    "silo": title("f7"),
                },
                {
                    "tmdb_id": "8",
                    "title": "Part two",
                    "year": 2022,
                    "image": "i8",
                    "number": 2,
                    "seen": False,
                    "current": False,
                    "silo": None,
                },
            ],
            "seen": 1,
            "total": 2,
            "percent": 50,
            "next": {"tmdb_id": "8", "silo": None},
        }
        with (
            patch("app.discover.more_like_this", return_value=[]),
            patch("app.discover.collection_box", return_value=box),
            patch(
                "app.people.collection", return_value={"image": "p", "backdrop": "b"}
            ),
        ):
            data = self.get("app_api_title", "f7", user="Steffen").json()
        self.assertEqual(data["studios"][0]["id"], "company-923")
        self.assertEqual(
            data["studios"][0]["logo"], "https://image.tmdb.org/t/p/w300/l.png"
        )
        self.assertEqual(
            data["networks"],
            [{"id": "network-1", "name": "HBO", "logo": None, "country": "US"}],
        )
        series = data["collection_box"]
        self.assertEqual(series["seen"], 1)
        self.assertEqual(series["next_id"], "request-movie-8")
        self.assertEqual(
            [p["card"]["id"] for p in series["parts"]], ["f7", "request-movie-8"]
        )
        self.assertFalse(series["parts"][1]["in_silo"])
        self.assertTrue(series["parts"][0]["current"])
        self.assertEqual(data["tracking"], {"tracked": False, "lists": []})
        self.assertFalse(data["following"])
        self.assertIsNone(data["book"])

    def test_tracking_and_following_of_a_tracked_title(self):
        item = movie_item(5)
        Movie.objects.create(
            item=item, user=self.me, status=Status.PLANNING.value, notes="Snart"
        )
        with patch("app.discover.more_like_this", return_value=[]):
            data = self.get("app_api_title", "f5", user="Steffen").json()
        self.assertEqual(data["tracking"]["status"], "planning")
        self.assertEqual(data["tracking"]["notes"], "Snart")
        self.assertTrue(data["following"])


class TrackingTests(MoreTestCase):
    """POST tracking and watched."""

    def test_track_an_untracked_title_with_a_status_and_score(self):
        response = self.post_json(
            "app_api_tracking",
            {
                "silo_username": "Steffen",
                "content_id": "f5",
                "status": "paused",
                "score": 7.5,
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["status"], "paused")
        self.assertEqual(data["score"], 7.5)
        entry = Movie.objects.get(user=self.me, item__media_id="5")
        self.assertEqual(entry.status, Status.PAUSED.value)

    def test_change_notes_dates_and_clear(self):
        item = movie_item(5)
        Movie.objects.create(
            item=item, user=self.me, status=Status.COMPLETED.value, score=6
        )
        response = self.post_json(
            "app_api_tracking",
            {
                "silo_username": "Steffen",
                "content_id": "f5",
                "notes": "Godt gensyn",
                "end_date": "2026-12-01T20:00:00+00:00",
                "clear": ["score"],
            },
        )
        data = response.json()
        self.assertEqual(data["notes"], "Godt gensyn")
        self.assertIsNone(data["score"])
        self.assertTrue(data["end_date"].startswith("2026-12-01"))

    def test_bad_values(self):
        for body in ({"status": "binging"}, {"score": 11}, {"start_date": "i går"}):
            response = self.post_json(
                "app_api_tracking",
                {"silo_username": "Steffen", "content_id": "f5", **body},
            )
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json(), {"error": "bad_value"})

    def test_delete(self):
        Movie.objects.create(
            item=movie_item(5), user=self.me, status=Status.PLANNING.value
        )
        data = self.post_json(
            "app_api_tracking",
            {"silo_username": "Steffen", "content_id": "f5", "delete": True},
        ).json()
        self.assertFalse(data["tracked"])
        self.assertFalse(Movie.objects.filter(user=self.me).exists())

    def test_film_watched_and_unwatched(self):
        data = self.post_json(
            "app_api_watched",
            {"silo_username": "Steffen", "content_id": "f5", "watched": True},
        ).json()
        self.assertEqual(data["status"], "completed")
        data = self.post_json(
            "app_api_watched",
            {"silo_username": "Steffen", "content_id": "f5", "watched": False},
        ).json()
        self.assertEqual(data["status"], "planning")
        self.assertIsNone(data["end_date"])

    def test_episode_on_a_film_is_refused(self):
        response = self.post_json(
            "app_api_watched",
            {"silo_username": "Steffen", "content_id": "f5", "season": 1, "episode": 2},
        )
        self.assertEqual(response.status_code, 400)

    def test_episode_watched(self):
        with patch("app.tracking.watch_episode") as watch:
            response = self.post_json(
                "app_api_watched",
                {
                    "silo_username": "Steffen",
                    "content_id": "t3",
                    "season": 2,
                    "episode": 5,
                },
            )
        self.assertEqual(response.status_code, 200, response.content)
        args = watch.call_args[0]
        self.assertEqual(args[1:5], ("3", "tmdb", 2, 5))

    def test_series_unwatched_forgets_its_episodes(self):
        tv_item = Item.objects.create(
            media_id="3",
            source="tmdb",
            media_type=MediaTypes.TV.value,
            title="S",
            image="i",
        )
        season_item = Item.objects.create(
            media_id="3",
            source="tmdb",
            media_type=MediaTypes.SEASON.value,
            season_number=1,
            title="S",
            image="i",
        )
        episode_item = Item.objects.create(
            media_id="3",
            source="tmdb",
            media_type=MediaTypes.EPISODE.value,
            season_number=1,
            episode_number=1,
            title="S",
            image="i",
        )
        tv = TV.objects.create(
            item=tv_item, user=self.me, status=Status.IN_PROGRESS.value
        )
        season = Season.objects.create(
            item=season_item,
            user=self.me,
            related_tv=tv,
            status=Status.IN_PROGRESS.value,
        )
        # bulk_create: saving one asks TMDB about the season
        Episode.objects.bulk_create(
            [Episode(item=episode_item, related_season=season, end_date=timezone.now())]
        )
        response = self.post_json(
            "app_api_watched",
            {"silo_username": "Steffen", "content_id": "t3", "watched": False},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Episode.objects.filter(related_season=season).exists())

    def test_continue_remove(self):
        response = self.post_json(
            "app_api_continue_remove", {"silo_username": "Steffen", "content_id": "f5"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            HomeDismissal.objects.filter(
                user=self.me, kind=app_api.NOT_NOW_KIND, key="f5"
            ).exists()
        )

    def test_follow_title(self):
        with patch("app.discover.plan", return_value=True) as plan:
            data = self.post_json(
                "app_api_follow_title",
                {"silo_username": "Steffen", "content_id": "f5", "follow": True},
            ).json()
        plan.assert_called_once()
        self.assertTrue(data["ok"])
        bad = self.post_json(
            "app_api_follow_title",
            {"silo_username": "Steffen", "content_id": "f5", "follow": "yes"},
        )
        self.assertEqual(bad.status_code, 400)

    def test_follow_a_finished_series_alerts_new_seasons(self):
        tv_item = Item.objects.create(
            media_id="3",
            source="tmdb",
            media_type=MediaTypes.TV.value,
            title="S",
            image="i",
        )
        # bulk_create: saving a finished series asks TMDB for its seasons
        TV.objects.bulk_create(
            [TV(item=tv_item, user=self.me, status=Status.COMPLETED.value)]
        )
        data = self.post_json(
            "app_api_follow_title",
            {"silo_username": "Steffen", "content_id": "t3", "follow": True},
        ).json()
        self.assertTrue(data["following"])
        self.assertTrue(
            NewSeasonAlert.objects.filter(user=self.me, item=tv_item).exists()
        )


class FriendsAndListsTests(MoreTestCase):
    def setUp(self):
        super().setUp()
        Friendship.objects.create(
            from_user=self.me, to_user=self.parent, status=Friendship.Status.ACCEPTED
        )

    def test_friends_and_recommend(self):
        data = self.get("app_api_friends", user="Steffen").json()
        self.assertEqual([f["username"] for f in data["items"]], ["parent"])
        movie_item(5)
        with patch("users.push.notify") as notify:
            response = self.post_json(
                "app_api_recommend",
                {
                    "silo_username": "Steffen",
                    "content_id": "f5",
                    "friend": "parent",
                    "message": "Se den!",
                },
            )
        self.assertEqual(response.status_code, 200, response.content)
        found = Recommendation.objects.get(from_user=self.me, to_user=self.parent)
        self.assertEqual(found.note, "Se den!")
        notify.assert_called_once()
        stranger = self.post_json(
            "app_api_recommend",
            {"silo_username": "Steffen", "content_id": "f5", "friend": "kid"},
        )
        self.assertEqual(stranger.status_code, 404)
        self.assertEqual(stranger.json(), {"error": "unknown_friend"})

    def test_lists(self):
        created = self.post_json(
            "app_api_lists", {"silo_username": "Steffen", "name": "Jul"}
        ).json()
        self.assertEqual(created["name"], "Jul")
        list_id = created["id"]
        movie_item(5)
        response = self.post_json(
            "app_api_list_items",
            {"silo_username": "Steffen", "content_id": "f5", "add": True},
            list_id,
        )
        self.assertEqual(response.status_code, 200, response.content)
        lists = self.get("app_api_lists", user="Steffen", contains="f5").json()["items"]
        mine = next(entry for entry in lists if entry["id"] == list_id)
        self.assertTrue(mine["contains"])
        self.assertEqual(mine["count"], 1)
        self.assertIn("smart-planning", [entry["id"] for entry in lists])
        with patch(
            "integrations.silo_catalog.find_many",
            return_value={("movie", "5"): title("f5")},
        ):
            row = self.get("app_api_list", list_id, user="Steffen").json()
        self.assertEqual([c["id"] for c in row["items"]], ["f5"])
        self.assertEqual(row["total"], 1)
        # A film not in Silo is a request card
        CustomList.objects.get(id=list_id).add_item(movie_item(77, "Gone"))
        with patch("integrations.silo_catalog.find_many", return_value={}):
            row = self.get("app_api_list", list_id, user="Steffen").json()
        self.assertIn("request-movie-77", [c["id"] for c in row["items"]])
        smart = self.post_json(
            "app_api_list_items",
            {"silo_username": "Steffen", "content_id": "f5"},
            "smart-planning",
        )
        self.assertEqual(smart.status_code, 403)

    def test_someone_elses_list_is_unknown(self):
        other = CustomList.objects.create(owner=self.kid, name="Mine")
        response = self.get("app_api_list", str(other.id), user="Steffen")
        self.assertEqual(response.status_code, 404)


class BrandTests(MoreTestCase):
    def test_brand_id_must_be_a_brand(self):
        response = self.get("app_api_brand", "studio-1", user="Steffen")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "unknown_brand"})

    def test_brand_row_needs_four_brands(self):
        found = [
            {
                "id": f"network-{n}",
                "kind": "network",
                "name": f"N{n}",
                "logo": None,
                "count": 5,
            }
            for n in range(4)
        ]
        with patch.object(app_more, "brands", return_value=found):
            row = app_more.brand_row(self.me, "tv")
        self.assertEqual(row["style"], "logo")
        self.assertEqual(row["items"][0]["media_type"], "brand")
        with patch.object(app_more, "brands", return_value=found[:3]):
            self.assertIsNone(app_more.brand_row(self.me, "tv"))

    def test_brands_on_the_catalog_file(self):
        """SiloTitle.brands reaches the catalog file's title_brands."""
        from integrations import catalog_build

        self.assertIn("brands", catalog_build.TITLE_COLUMNS)

    def test_tmdb_brands(self):
        found = app_more.silo_catalog._brands(
            {
                "networks": [
                    {
                        "id": 213,
                        "name": "Netflix",
                        "logo_path": "/n.png",
                        "origin_country": "",
                    }
                ]
            },
            "tv",
        )
        self.assertEqual(
            found,
            [["network-213", "Netflix", "https://image.tmdb.org/t/p/w300/n.png", ""]],
        )


class SearchMoreTests(MoreTestCase):
    def test_fold(self):
        self.assertEqual(
            app_more.fold("  Søren  Kragh-Jacobsen "), "soeren kragh-jacobsen"
        )
        self.assertEqual(app_more.fold("Blå mænd"), "blaa maend")
        self.assertEqual(app_more.fold("Amélie"), "amelie")

    def test_sections_with_a_strong_person(self):
        person = {
            "tmdb_id": "1019",
            "name": "Mads Mikkelsen",
            "count": 9,
            "score": 0.97,
        }
        with (
            patch(
                "integrations.app_api._search_titles_fast", return_value=[title("f1")]
            ),
            patch.object(app_more, "search_people", return_value=[person]),
            patch.object(
                app_more,
                "search_collections",
                return_value=[
                    {
                        "id": "9",
                        "name": "Pusher",
                        "count": 3,
                        "poster": None,
                        "backdrop": None,
                    }
                ],
            ),
            patch.object(app_more, "search_genres", return_value=[]),
            patch.object(
                app_more, "_photos_cached", return_value={"1019": "https://img/p.jpg"}
            ),
            patch(
                "integrations.silo_catalog.by_person",
                return_value=[title("f2"), title("f3")],
            ),
        ):
            data = self.get("app_api_search", user="Steffen", q="mads mikelsen").json()
        self.assertEqual(data["top"]["kind"], "person")
        self.assertEqual(data["people"][0]["photo"], "https://img/p.jpg")
        self.assertEqual(data["person_titles"]["title"], "Film med Mads Mikkelsen")
        self.assertEqual(
            [c["id"] for c in data["person_titles"]["items"]], ["f2", "f3"]
        )
        self.assertEqual(data["collections"][0]["name"], "Pusher")
        self.assertEqual([c["id"] for c in data["results"]], ["f1"])

    def test_an_exact_title_wins_over_a_person(self):
        person = {"tmdb_id": "1", "name": "Title f1", "count": 1, "score": 1.0}
        with (
            patch(
                "integrations.app_api._search_titles_fast", return_value=[title("f1")]
            ),
            patch.object(app_more, "search_people", return_value=[person]),
            patch.object(app_more, "search_collections", return_value=[]),
            patch.object(app_more, "search_genres", return_value=[]),
            patch.object(app_more, "_photos_cached", return_value={}),
        ):
            data = self.get("app_api_search", user="Steffen", q="title f1").json()
        self.assertEqual(data["top"]["kind"], "title")
        self.assertEqual(data["top"]["card"]["id"], "f1")
        self.assertIsNone(data["person_titles"])


class FreshnessTests(MoreTestCase):
    """Finished titles leave served pages; the page's version moves on."""

    def test_finished_since_leaves_the_rows(self):
        built = timezone.now() - timedelta(hours=1)
        page = {
            "page": "home",
            "generated_at": built.isoformat(),
            "hero": [app_api.card_json(title("f5"))],
            "rows": [
                {
                    "id": "foryou",
                    "kind": "foryou",
                    "items": [
                        app_api.card_json(title(c))
                        for c in ("f5", "f6", "f7", "f8", "f9")
                    ],
                },
                {
                    "id": "rewatch",
                    "kind": "rewatch",
                    "items": [
                        app_api.card_json(title(c))
                        for c in ("f5", "f6", "f7", "f8", "f9")
                    ],
                },
            ],
        }
        Movie.objects.create(
            item=movie_item(5),
            user=self.me,
            status=Status.COMPLETED.value,
            end_date=timezone.now(),
        )
        finished = app_api.finished_since(self.me, built)
        self.assertEqual(finished, {("movie", "5")})
        shown = app_api._shown(page, (set(), set()), finished=finished)
        self.assertEqual(shown["hero"], [])
        rows = {r["id"]: [c["id"] for c in r["items"]] for r in shown["rows"]}
        self.assertNotIn("f5", rows["foryou"])
        self.assertIn("f5", rows["rewatch"])

    def test_watched_before_the_page_stays(self):
        Movie.objects.create(
            item=movie_item(5),
            user=self.me,
            status=Status.COMPLETED.value,
            end_date=timezone.now() - timedelta(days=2),
        )
        self.assertEqual(
            app_api.finished_since(self.me, timezone.now() - timedelta(hours=1)), set()
        )

    def test_page_version_moves_on_with_marks(self):
        cache.set(
            app_api._page_keys(self.me, "home", "da")[0],
            {"generated_at": timezone.now().isoformat(), "hero": [], "rows": []},
        )
        first = self.get("app_api_page_version", user="Steffen", page="home").json()
        again = self.get("app_api_page_version", user="Steffen", page="home").json()
        self.assertEqual(first["version"], again["version"])
        app_api.note_marks(self.me)
        later = self.get("app_api_page_version", user="Steffen", page="home").json()
        self.assertNotEqual(first["version"], later["version"])

    def test_prebuild_builds_the_next_window_for_active_users(self):
        from app import taste_model

        app_api.note_active(self.me, "da")
        window = taste_model.ROTATION_HOURS * 3600
        now = timezone.now()
        flip = (int(now.timestamp()) // window + 1) * window
        before = datetime.fromtimestamp(flip - 600, tz=UTC)
        slots = []

        def fake_build(user, page):
            slots.append(taste_model.slot())
            return {"page": page, "hero": [], "rows": []}

        with (
            patch("django.utils.timezone.now", return_value=before),
            patch.object(app_api, "build_page", side_effect=fake_build),
        ):
            built = app_api.prebuild_next_window()
        # Hjem, Film, Serier and (now) Nyt og kommende
        self.assertEqual(built, 4)
        self.assertEqual(set(slots), {flip // window})
        with patch(
            "django.utils.timezone.now", return_value=before - timedelta(hours=1)
        ):
            self.assertEqual(app_api.prebuild_next_window(), 0)


class AppRowTests(MoreTestCase):
    """The apps' own home rows (integrations.app_rows)."""

    def test_short_films(self):
        found = [(title(c), 80) for c in ("f1", "f2", "f3", "f4", "f5")]
        with patch("app.discover.scored_titles", return_value=found) as scored:
            row = app_api.build_row(self.me, "short", {}, self.ctx)
        self.assertIn("t.runtime BETWEEN 60 AND 99", scored.call_args[0][2])
        self.assertEqual(row["title"], "Under 100 minutter")
        self.assertEqual(row["style"], "poster")
        self.assertEqual(
            [c["id"] for c in row["items"]], ["f1", "f2", "f3", "f4", "f5"]
        )

    def test_decade_and_country_follow_the_taste(self):
        self.ctx.decades = {1990: 0.4, 2020: 0.5}
        self.ctx.countries = {"US": 0.6, "KR": 0.2}
        found = [(title(c), 80) for c in ("f1", "f2", "f3", "f4")]
        with patch("app.discover.scored_titles", return_value=found) as scored:
            decade = app_api.build_row(self.me, "decade", {}, self.ctx)
            country = app_api.build_row(self.me, "country", {}, self.ctx)
        # (Rule changed: a "Klassikere fra" title and a sentence as the reason)
        self.assertEqual(decade["title"], "Klassikere fra 90'erne")
        self.assertEqual(
            decade["reason"],
            {
                "kind": "decade",
                "text": "Du ser mange film og serier fra 90'erne",
                "key": "1990",
            },
        )
        self.assertEqual(scored.call_args_list[0][0][3], {"low": 1990, "high": 1999})
        self.assertEqual(country["title"], "Fra Sydkorea")
        self.assertEqual(
            country["reason"],
            {
                "kind": "country",
                "text": "Fordi du ofte ser titler fra Sydkorea",
                "key": "KR",
            },
        )
        self.ctx.decades = {2020: 1.0}
        self.assertIsNone(app_api.build_row(self.me, "decade", {}, self.ctx))

    def test_because_you_follow(self):
        from app.models import FollowedPerson

        FollowedPerson.objects.create(
            user=self.me, person_id="1019", name="Mads Mikkelsen"
        )
        with patch(
            "integrations.silo_catalog.by_person",
            return_value=[title(c) for c in ("f1", "f2", "f3", "f4", "f5")],
        ):
            row = app_api.build_row(self.me, "follow:1", {}, self.ctx)
        self.assertEqual(row["title"], "Fordi du følger Mads Mikkelsen")
        self.assertEqual(row["person"], {"tmdb_id": "1019"})
        # f1 is seen (ctx.seen): left out
        self.assertEqual([c["id"] for c in row["items"]], ["f2", "f3", "f4", "f5"])
        self.assertIsNone(app_api.build_row(self.me, "follow:2", {}, self.ctx))

    def test_did_you_finish_shows_for_one_series(self):
        class Stalled:
            class item:  # noqa: N801 - stands in for an Item
                media_id = "3"

        with (
            patch("app.home_cards.stalled", return_value=[{"tv": Stalled}]),
            patch(
                "integrations.silo_catalog.find_many",
                return_value={("tv", "3"): title("t3", "tv")},
            ),
        ):
            row = app_api.build_row(self.me, "did_you_finish", {}, self.ctx)
        self.assertEqual(row["style"], "landscape")
        self.assertEqual(row["items"][0]["because"], "Blev du færdig?")
        shown = app_api._shown({"hero": [], "rows": [row]}, (set(), set()))
        self.assertEqual(len(shown["rows"]), 1)

    def test_home_has_the_app_rows(self):
        self.assertIn("did_you_finish", app_api.PAGES["home"])
        self.assertEqual(app_api.style_of("series"), "poster")


class Wave3Tests(MoreTestCase):
    """stats, diary, wrapped, taste and recap (integrations.app_wave3)."""

    def test_stats_and_diary(self):
        now = timezone.now()
        Movie.objects.create(
            item=movie_item(5),
            user=self.me,
            status=Status.COMPLETED.value,
            end_date=now - timedelta(days=2),
            score=8,
        )
        Movie.objects.create(
            item=movie_item(6, "Old"),
            user=self.me,
            status=Status.COMPLETED.value,
            end_date=now - timedelta(days=400),
        )
        with patch(
            "integrations.silo_catalog.lookup_many",
            return_value={("movie", "5"): title("f5"), ("movie", "6"): title("f6")},
        ):
            month = self.get("app_api_stats", user="Steffen", range="month").json()
            ever = self.get("app_api_stats", user="Steffen", range="all").json()
        self.assertEqual(month["movies"], 1)
        self.assertEqual(month["minutes"], 100)
        self.assertEqual(month["average_score"], 8.0)
        self.assertEqual(ever["movies"], 2)
        self.assertEqual(
            self.get("app_api_stats", user="Steffen", range="week").status_code, 400
        )
        with patch(
            "integrations.silo_catalog.find_many",
            return_value={("movie", "5"): title("f5")},
        ):
            diary = self.get("app_api_diary", user="Steffen", limit=1).json()
        self.assertEqual(diary["items"][0]["card"]["id"], "f5")
        self.assertEqual(diary["items"][0]["score"], 8.0)
        self.assertEqual(diary["cursor"], "1")
        with patch("integrations.silo_catalog.find_many", return_value={}):
            rest = self.get("app_api_diary", user="Steffen", offset=1).json()
        self.assertEqual(rest["items"][0]["card"]["id"], "request-movie-6")
        self.assertIsNone(rest["cursor"])

    def test_wrapped(self):
        built = {
            "movies": 3,
            "episodes": 10,
            "hours": 12,
            "top_movies": [{"title": "Title f5", "media_id": "5"}],
            "top_series": [],
            "top_genres": ["Drama"],
            "best_month": "mar",
            "binge_title": None,
            "best_streak": 4,
        }
        with (
            patch("app.wrapped.build", return_value=built),
            patch(
                "integrations.silo_catalog.lookup_many",
                return_value={("movie", "5"): title("f5")},
            ),
        ):
            data = self.get("app_api_wrapped", user="Steffen", year=2026).json()
        kinds = [s["kind"] for s in data["slides"]]
        self.assertEqual(
            kinds,
            ["total", "top_movies", "top_series", "genres", "best_month", "streak"],
        )
        self.assertEqual(data["slides"][1]["cards"][0]["id"], "f5")
        self.assertEqual(data["slides"][0]["value"], "12")

    def test_taste_answers(self):
        response = self.post_json(
            "app_api_taste",
            {
                "silo_username": "Steffen",
                "answers": [
                    {"content_id": "f5", "verdict": "love"},
                    {"content_id": "f6", "verdict": "unseen"},
                    {"content_id": "nope", "verdict": "like"},
                ],
            },
        )
        self.assertEqual(response.json(), {"ok": True, "taken": 1})
        entry = Movie.objects.get(user=self.me, item__media_id="5")
        self.assertEqual(float(entry.score), 9.0)
        from app.models import TastePick

        self.assertTrue(TastePick.objects.filter(user=self.me, tmdb_id="5").exists())

    def test_recap(self):
        with patch("app.ai_text.recap", return_value="De fandt skatten.") as recap:
            data = self.get(
                "app_api_recap", user="Steffen", content_id="t3", season=2, upto=4
            ).json()
        self.assertEqual(data, {"text": "De fandt skatten."})
        self.assertEqual(recap.call_args[0][:3], ("3", 2, 4))
        self.assertEqual(
            self.get(
                "app_api_recap", user="Steffen", content_id="f3", season=1, upto=1
            ).status_code,
            404,
        )


class FakeSiloClient:
    def __init__(self):
        self.asked = []

    def season_episodes(self, series_id, season_number):
        self.asked.append((series_id, season_number))
        return [
            {"episode_number": 4, "content_id": "episode-54"},
            {"episode_number": 5, "content_id": "episode-55"},
        ]


class CalendarTests(MoreTestCase):
    """GET calendar: titles by day (items) and the episodes and releases (entries)."""

    def setUp(self):
        super().setUp()
        from events.models import Event

        now = timezone.now()
        self.aired = (now - timedelta(days=1)).replace(microsecond=0)
        tomorrow = (now + timedelta(days=1)).astimezone(UTC)
        # No known time: the events' sentinel 11:59:59.999999
        self.tomorrow = tomorrow.replace(
            hour=11, minute=59, second=59, microsecond=999999
        )
        self.film_day = (now + timedelta(days=3)).replace(microsecond=0)
        self.premiere = (now + timedelta(days=5)).replace(microsecond=0)

        def season(tmdb_id, number, name):
            return Item(
                media_id=tmdb_id,
                source=Sources.TMDB.value,
                media_type=MediaTypes.SEASON.value,
                title=name,
                image=f"https://img/s{tmdb_id}.jpg",
                season_number=number,
            )

        self.events = [
            Event(item=season("3", 2, "T3"), content_number=5, datetime=self.aired),
            Event(item=season("3", 2, "T3"), content_number=6, datetime=self.tomorrow),
            Event(item=movie_item(5, "Film"), datetime=self.film_day),
            Event(item=season("99", 1, "Ny"), content_number=1, datetime=self.premiere),
        ]
        cache.set(
            "tmdb_season_3_2",
            {
                "episodes": [
                    {
                        "episode_number": 5,
                        "name": "Fem",
                        "still_path": "/st.jpg",
                        "runtime": 44,
                        "episode_type": "standard",
                    },
                    {"episode_number": 6, "name": "Seks", "episode_type": "finale"},
                ]
            },
        )
        self.silo = FakeSiloClient()
        by_tmdb = {("tv", "3"): title("t3", "tv"), ("movie", "5"): title("f5")}
        for target, kwargs in (
            (
                "events.models.EventManager.get_user_events",
                {"return_value": self.events},
            ),
            (
                "integrations.silo_catalog.find_many",
                {
                    "side_effect": lambda _u, keys: {
                        k: by_tmdb[k] for k in keys if k in by_tmdb
                    }
                },
            ),
            ("integrations.silo.client_for", {"return_value": self.silo}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def entries(self, data):
        return [e for d in data["days"] for e in d["entries"]]

    def test_episodes_with_titles_times_stills_and_what_to_play(self):
        with patch(
            "events.models.EventManager.get_user_events", return_value=self.events
        ) as events:
            response = self.get(
                "app_api_calendar", user="Steffen", days=10, days_back=2
            )
        self.assertEqual(response.status_code, 200)
        first, last = events.call_args[0][1:]
        today = timezone.localdate()
        self.assertEqual(
            (first, last), (today - timedelta(days=2), today + timedelta(days=10))
        )
        data = response.json()
        entries = self.entries(data)
        self.assertEqual(len(entries), 4)
        aired, finale, film, premiere = entries
        self.assertEqual(aired["kind"], "episode")
        self.assertEqual(aired["card"]["id"], "t3")
        self.assertEqual((aired["season"], aired["episode"]), (2, 5))
        self.assertEqual(aired["episode_title"], "Fem")
        self.assertEqual(aired["still"], "https://image.tmdb.org/t/p/w300/st.jpg")
        self.assertEqual(aired["runtime"], 44)
        self.assertTrue(aired["aired"])
        self.assertTrue(aired["time_known"])
        self.assertEqual(aired["play_id"], "episode-55")
        self.assertEqual(aired["date"], self.aired.isoformat())
        self.assertFalse(aired["premiere"])
        self.assertEqual(finale["episode_title"], "Seks")
        self.assertEqual(finale["episode_type"], "finale")
        self.assertFalse(finale["time_known"])
        self.assertFalse(finale["aired"])
        self.assertIsNone(finale["play_id"])
        self.assertIsNone(finale["still"])
        self.assertEqual((film["kind"], film["card"]["id"]), ("movie", "f5"))
        self.assertIsNone(film["season"])
        self.assertIsNone(film["play_id"])
        self.assertEqual(premiere["card"]["id"], "request-tv-99")
        self.assertTrue(premiere["premiere"])
        self.assertIsNone(premiere["episode_title"])  # TMDB's season not cached
        # Only aired episodes ask Silo, and a season once
        self.assertEqual(self.silo.asked, [("t3", 2)])
        # items: one card per title and day, as before
        cards = [c["id"] for d in data["days"] for c in d["items"]]
        self.assertEqual(cards, ["t3", "t3", "f5", "request-tv-99"])
        self.assertEqual(data["days"][0]["items"][0]["episode"], 5)

    def test_without_days_back_what_aired_is_left_out(self):
        data = self.get("app_api_calendar", user="Steffen", days=10).json()
        self.assertEqual(
            [(e["card"]["id"], e["episode"]) for e in self.entries(data)],
            [("t3", 6), ("f5", None), ("request-tv-99", 1)],
        )
        self.assertEqual(self.silo.asked, [])

    def test_an_aired_film_on_the_server_plays(self):
        self.events[2].datetime = timezone.now() - timedelta(hours=2)
        data = self.get("app_api_calendar", user="Steffen", days_back=1).json()
        film = next(e for e in self.entries(data) if e["kind"] == "movie")
        self.assertEqual(film["play_id"], "f5")

    def test_bad_values(self):
        self.assertEqual(
            self.get("app_api_calendar", user="Steffen", days_back="x").status_code, 400
        )
        data = self.get("app_api_calendar", user="Steffen", days_back=50).json()
        self.assertEqual(len(self.entries(data)), 4)  # at most 7 days back
