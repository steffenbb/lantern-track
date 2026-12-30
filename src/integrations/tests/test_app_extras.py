"""The apps' wave 4 extras on Lantern Track (integrations.app_extras)."""

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from app.models import TV, Episode, Item, MediaTypes, Movie, Season, Sources, Status
from integrations import app_extras
from integrations.tests.test_app_api import AppApiTestCase, title


def movie_item(tmdb_id, name="A film"):
    return Item.objects.create(
        media_id=str(tmdb_id),
        source=Sources.TMDB.value,
        media_type=MediaTypes.MOVIE.value,
        title=name,
        image=f"https://img/{tmdb_id}.jpg",
    )


def watch_episode(user, tmdb_id, season, episode, when, name="Borgen"):
    series = Item.objects.get_or_create(
        media_id=str(tmdb_id),
        source=Sources.TMDB.value,
        media_type=MediaTypes.TV.value,
        defaults={"title": name, "image": "i"},
    )[0]
    season_item = Item.objects.get_or_create(
        media_id=str(tmdb_id),
        source=Sources.TMDB.value,
        media_type=MediaTypes.SEASON.value,
        season_number=season,
        defaults={"title": name, "image": "i"},
    )[0]
    episode_item = Item.objects.create(
        media_id=str(tmdb_id),
        source=Sources.TMDB.value,
        media_type=MediaTypes.EPISODE.value,
        season_number=season,
        episode_number=episode,
        title=name,
        image="i",
    )
    tv = TV.objects.get_or_create(
        item=series, user=user, defaults={"status": Status.IN_PROGRESS.value}
    )[0]
    season_entry = Season.objects.get_or_create(
        item=season_item,
        user=user,
        related_tv=tv,
        defaults={"status": Status.IN_PROGRESS.value},
    )[0]
    # bulk_create: saving one asks TMDB about the season
    return Episode.objects.bulk_create(
        [Episode(item=episode_item, related_season=season_entry, end_date=when)]
    )[0]


class KnownFromTests(AppApiTestCase):
    def test_people_get_the_titles_they_were_seen_in(self):
        self.ctx.seen = {("movie", "1"), ("tv", "3")}
        rows = [
            ("20", "f1", "movie", "1", 2019),
            ("20", "t3", "tv", "3", 2022),
            ("20", "f2", "movie", "2", 2024),  # the one being watched
            ("30", "f1", "movie", "1", 2019),
        ]
        with patch("integrations.app_extras._known_rows", return_value=rows) as asked:
            data = self.get(
                "app_api_known_from",
                user="Steffen",
                people="20,30,abc,20",
                exclude="f2",
            ).json()
        self.assertEqual(asked.call_args[0][1], ["20", "30"])
        self.assertEqual([t["content_id"] for t in data["people"]["20"]], ["t3", "f1"])
        self.assertEqual(data["people"]["20"][0]["title"], "Title t3")
        self.assertEqual(data["people"]["20"][0]["year"], 2022)
        self.assertEqual(data["people"]["30"][0]["media_type"], "movie")

    def test_nobody_asked_for(self):
        data = self.get("app_api_known_from", user="Steffen", people="").json()
        self.assertEqual(data, {"people": {}})
        self.assertEqual(
            self.get("app_api_known_from", user="Nobody", people="1").status_code, 404
        )


class RecapPointTests(AppApiTestCase):
    def test_the_newest_episode_watched(self):
        now = timezone.now()
        watch_episode(self.me, 3, 1, 4, now - timedelta(days=40))
        watch_episode(self.me, 3, 2, 1, now - timedelta(days=20))
        watch_episode(self.kid, 3, 2, 6, now)
        data = self.get("app_api_recap_point", user="Steffen", content_id="t3").json()
        self.assertEqual((data["season"], data["episode"]), (2, 1))
        self.assertIsNotNone(data["at"])
        self.assertEqual(
            self.get(
                "app_api_recap_point", user="Steffen", content_id="f3"
            ).status_code,
            404,
        )

    def test_nothing_watched(self):
        data = self.get("app_api_recap_point", user="Steffen", content_id="t4").json()
        self.assertEqual(data, {"season": None, "episode": None, "at": None})


class ScreensaverTests(AppApiTestCase):
    def test_unseen_picks_with_the_family_filter(self):
        picks = [(title(f"f{n}"), 90 - n) for n in range(10)]
        with patch("app.discover.scored_titles", return_value=picks) as scored:
            data = self.get(
                "app_api_screensaver", user="Steffen", limit=6, family=1
            ).json()
        where, params = scored.call_args[0][2], scored.call_args[0][3]
        self.assertIn("NOT s.seen", where)
        self.assertIn("content_rating", where)
        self.assertIn("11", params["family"])
        ids = [c["id"] for c in data["items"]]
        self.assertEqual(len(ids), 6)
        self.assertEqual(ids[:3], ["f0", "f1", "f2"])
        with patch("app.discover.scored_titles", return_value=picks) as scored:
            self.get("app_api_screensaver", user="Steffen")
        self.assertNotIn("content_rating", scored.call_args[0][2])
        self.assertEqual(
            self.get("app_api_screensaver", user="Steffen", limit="x").status_code, 400
        )


class WrapupTests(AppApiTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.localtime()
        Movie.objects.create(
            item=movie_item(5, "Title f5"),
            user=self.me,
            status=Status.COMPLETED.value,
            end_date=self.now - timedelta(minutes=30),
        )
        watch_episode(self.me, 3, 1, 1, self.now - timedelta(minutes=20))
        watch_episode(self.me, 3, 1, 2, self.now - timedelta(minutes=10))
        self.patches = [
            patch(
                "integrations.silo_catalog.lookup_many",
                return_value={
                    ("movie", "5"): title("f5"),
                    ("tv", "3"): title("t3", "tv"),
                },
            ),
            patch(
                "integrations.silo_catalog.find_many",
                side_effect=lambda _u, keys: {
                    k: title(("f" if k[0] == "movie" else "t") + k[1], k[0])
                    for k in keys
                },
            ),
            patch(
                "integrations.app_extras._people_counts",
                side_effect=lambda _u, _k, role: (
                    [("20", "Birgitte Hjort Sørensen", 2)] if role == "c" else []
                ),
            ),
            patch(
                "integrations.app_extras._best_friend",
                return_value=("Mette", 87, 12),
            ),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_a_month(self):
        data = self.get(
            "app_api_wrapup", user="Steffen", year=self.now.year, month=self.now.month
        ).json()
        kinds = [s["kind"] for s in data["slides"]]
        self.assertEqual(data["month"], self.now.month)
        self.assertEqual(kinds[0], "total")
        self.assertEqual(data["slides"][0]["text"], "1 film og 2 afsnit")
        for kind in ("top_titles", "weekday", "first", "last", "person", "friend"):
            self.assertIn(kind, kinds)
        self.assertNotIn("director", kinds)
        by_kind = {s["kind"]: s for s in data["slides"]}
        self.assertEqual(by_kind["first"]["text"], "Title f5")
        self.assertEqual(by_kind["last"]["text"], "Borgen · S1:E2")
        self.assertEqual(by_kind["person"]["cards"][0]["media_type"], "person")
        self.assertEqual(by_kind["friend"]["value"], "87")
        self.assertEqual(by_kind["top_titles"]["cards"][0]["id"], "t3")

    def test_the_year_adds_to_wrapped(self):
        base = {
            "year": self.now.year,
            "slides": [
                {
                    "kind": "total",
                    "title": "Dit år",
                    "text": None,
                    "value": "1",
                    "cards": [],
                }
            ],
        }
        with patch("integrations.app_wave3.wrapped_slides", return_value=base):
            data = self.get("app_api_wrapup", user="Steffen", year=self.now.year).json()
        kinds = [s["kind"] for s in data["slides"]]
        self.assertEqual(kinds[0], "total")
        self.assertIsNone(data["month"])
        self.assertIn("weekday", kinds)
        self.assertNotIn("top_titles", kinds)

    def test_an_empty_month_and_bad_values(self):
        data = self.get("app_api_wrapup", user="Steffen", year=2001, month=2).json()
        self.assertEqual(data["slides"], [])
        self.assertEqual(
            self.get("app_api_wrapup", user="Steffen", year=2026, month=13).status_code,
            400,
        )

    def test_milestones(self):
        for n in range(10):
            Movie.objects.create(
                item=movie_item(100 + n),
                user=self.me,
                status=Status.COMPLETED.value,
                end_date=self.now - timedelta(days=400 + n),
            )
        found = app_extras.milestone_slide(self.me, self.now + timedelta(days=1))
        self.assertEqual(found["value"], "10")
