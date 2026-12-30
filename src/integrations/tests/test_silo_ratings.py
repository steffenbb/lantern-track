"""Silo's IMDb, TMDB and Rotten Tomatoes ratings, kept from its catalog (integrations.silo_ratings)."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from integrations import silo_catalog, silo_ratings
from integrations.tests.test_silo_catalog import FakeCatalogClient, card
from integrations.tests.test_silo_user_features import make_user
from users.models import SiloTitle


class SiloRatingsTests(TestCase):
    def setUp(self):
        cache.clear()
        silo_catalog.forget_memory()
        silo_ratings.forget()
        self.addCleanup(silo_ratings.forget)
        self.user = make_user()

    def read(self, *cards):
        with patch(
            "integrations.silo.client_for", return_value=FakeCatalogClient(list(cards))
        ):
            silo_catalog.refresh_user(self.user)

    def test_the_catalog_read_keeps_silos_ratings(self):
        self.read(
            card(
                "movie-tmdb-1",
                "1",
                rating_imdb=7.84,
                rating_rt_critic=92,
                rating_rt_audience=0,
            ),
            card("movie-tmdb-2", "2", rating_imdb=0, rating_rt_critic="junk"),
            card("movie-tmdb-3", "3", rating_tmdb=None, rating_imdb=11),
        )
        one = SiloTitle.objects.get(pk="movie-tmdb-1")
        self.assertEqual(
            (one.imdb_rating, one.tmdb_rating, one.rt_critics, one.rt_audience),
            (7.8, 7.4, 92, 0),
        )
        two = SiloTitle.objects.get(pk="movie-tmdb-2")
        self.assertEqual((two.imdb_rating, two.rt_critics), (None, None))
        self.assertEqual(
            silo_ratings.compact("movie-tmdb-1"),
            {
                "imdb": 7.8,
                "rt_critics": 92,
                "rt_audience": 0,
                "tmdb": 7.4,
                "trakt": None,
            },
        )
        self.assertIsNone(silo_ratings.compact("movie-tmdb-3"))

    def test_a_changed_rating_shows_after_the_next_catalog_read(self):
        self.read(card("movie-tmdb-1", "1", rating_rt_critic=55))
        self.assertEqual(silo_ratings.compact("movie-tmdb-1")["rt_critics"], 55)
        self.read(card("movie-tmdb-1", "1", rating_rt_critic=61))
        self.assertEqual(silo_ratings.compact("movie-tmdb-1")["rt_critics"], 61)

    def test_detail_with_rotten_tomatoes_state_and_trakt(self):
        SiloTitle.objects.create(
            content_id="m1",
            media_type="movie",
            tmdb_id="1",
            title="A",
            rt_critics=59,
            rt_audience=60,
            imdb_rating=6.5,
            trakt_rating=8.1,
            trakt_votes=40,
        )
        detail = silo_ratings.detail("m1")
        self.assertEqual(detail["rt_critics"]["state"], "rotten")
        self.assertEqual(detail["rt_audience"]["state"], "upright")
        self.assertEqual(detail["imdb"], {"value": 6.5, "votes": None})
        self.assertEqual(detail["trakt"], {"value": 81, "votes": 40})
        self.assertNotIn("tmdb", detail)
        self.assertEqual(silo_ratings.detail("nope"), {})
        # Too few Trakt votes say nothing
        SiloTitle.objects.filter(pk="m1").update(trakt_votes=2)
        self.assertNotIn("trakt", silo_ratings.detail("m1"))

    def test_the_map_is_kept(self):
        SiloTitle.objects.create(
            content_id="m1", media_type="movie", tmdb_id="1", title="A", imdb_rating=7.0
        )
        silo_ratings.compact("m1")
        with self.assertNumQueries(0):
            self.assertEqual(silo_ratings.compact("m1")["imdb"], 7.0)

    def test_one_map_for_a_build(self):
        SiloTitle.objects.create(
            content_id="m1", media_type="movie", tmdb_id="1", title="A", imdb_rating=7.0
        )
        with silo_ratings.one_map():
            # Looked up once: no cache read per card
            with patch.object(silo_ratings, "_catalog_version") as version:
                for _n in range(5):
                    self.assertEqual(silo_ratings.compact("m1")["imdb"], 7.0)
                self.assertIsNone(silo_ratings.compact("m2"))
            version.assert_not_called()
        self.assertEqual(silo_ratings.compact("m1")["imdb"], 7.0)
