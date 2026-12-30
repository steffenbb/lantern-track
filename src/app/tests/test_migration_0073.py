import datetime
import importlib
import json

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from app.models import Episode, Item, MediaTypes, Movie, Season, Sources, Status

migration = importlib.import_module("app.migrations.0073_remove_duplicate_watches")

T0 = datetime.datetime(2025, 3, 1, 20, 0, tzinfo=datetime.UTC)


class RemoveDuplicateWatchesTests(TestCase):
    """Data migration 0073 deletes only reviewed repeats that still check out."""

    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(username="a", password="x")
        self.other = users.create_user(username="b", password="x")
        self.film = Item.objects.create(
            media_id="1",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Film",
        )
        self.film2 = Item.objects.create(
            media_id="2",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Film 2",
        )

    def _movie(self, user, item, minutes, score=None):
        # bulk_create skips Movie.save's runtime lookup, which would call TMDB
        return Movie.objects.bulk_create(
            [
                Movie(
                    user=user,
                    item=item,
                    status=Status.COMPLETED.value,
                    score=score,
                    end_date=T0 + datetime.timedelta(minutes=minutes),
                ),
            ],
        )[0]

    def _run(self, plan):
        migration.remove_duplicate_watches(apps, None, plan=plan)

    def test_repeats_go_and_the_viewing_stays(self):
        """A reviewed repeat is deleted; the kept record and its rating stay."""
        kept = self._movie(self.user, self.film, 0, score=8)
        repeat = self._movie(self.user, self.film, 15, score=8)

        self._run({"movie": [[repeat.pk, kept.pk]]})

        self.assertFalse(Movie.objects.filter(pk=repeat.pk).exists())
        kept.refresh_from_db()
        self.assertEqual(kept.score, 8)
        gone = Movie.history.model.objects.filter(id=repeat.pk, history_type="-")
        self.assertEqual(gone.count(), 1)
        self.assertEqual(gone.get().history_change_reason, migration.REASON)

    def test_pairs_that_no_longer_check_out_are_skipped(self):
        """Other user, other title, outside the window, or a lost rating: kept."""
        kept = self._movie(self.user, self.film, 0)
        other_user = self._movie(self.other, self.film, 10)
        other_title = self._movie(self.user, self.film2, 10)
        rewatch = self._movie(self.user, self.film, 5 * 60)
        rated = self._movie(self.user, self.film, 20, score=7)
        plan = {
            "movie": [
                [other_user.pk, kept.pk],
                [other_title.pk, kept.pk],
                [rewatch.pk, kept.pk],
                [rated.pk, kept.pk],
                [kept.pk, 999999],
            ],
        }

        self._run(plan)

        for record in (kept, other_user, other_title, rewatch, rated):
            self.assertTrue(Movie.objects.filter(pk=record.pk).exists())

    def test_episode_repeats(self):
        """An episode repeat within two hours goes; a later rewatch stays."""
        season_item = Item.objects.create(
            media_id="9",
            source=Sources.TMDB.value,
            media_type=MediaTypes.SEASON.value,
            title="Show",
            season_number=1,
        )
        season = Season.objects.create(
            item=season_item,
            user=self.user,
            status=Status.IN_PROGRESS.value,
        )
        episode_item = Item.objects.create(
            media_id="9",
            source=Sources.TMDB.value,
            media_type=MediaTypes.EPISODE.value,
            title="Show",
            season_number=1,
            episode_number=1,
        )

        def watch(minutes):
            return Episode.objects.create(
                item=episode_item,
                related_season=season,
                end_date=T0 + datetime.timedelta(minutes=minutes),
            )

        kept, repeat, rewatch = watch(0), watch(30), watch(3 * 60)

        self._run({"episode": [[repeat.pk, kept.pk], [rewatch.pk, kept.pk]]})

        remaining = set(Episode.objects.values_list("pk", flat=True))
        self.assertEqual(remaining, {kept.pk, rewatch.pk})

    def test_shipped_plan_is_well_formed(self):
        """The shipped plan holds id pairs for films and episodes only."""
        plan = json.loads(migration.PLAN.read_text())
        self.assertEqual(set(plan), {"movie", "episode"})
        for pairs in plan.values():
            for delete_id, keep_id in pairs:
                self.assertNotEqual(delete_id, keep_id)
