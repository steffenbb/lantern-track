"""The apps' wave 2 rows and page rules (integrations.app_wave2, integrations.app_api)."""

from collections import Counter
from datetime import datetime, timedelta
from unittest.mock import ANY, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.utils import timezone, translation

from app import discover, impressions, taste_model
from integrations import app_api, app_rows, app_wave2, silo_layout, silo_rows_more
from integrations.tests.test_app_api import (
    ROWS,
    AppApiTestCase,
    fake_cards,
    fake_wanted,
    ids,
    title,
)
from lists.models import CustomList


def at(day, hour, minute=0):
    """Danish local time on a day of December 2026 (the 21st is a Monday)."""
    return timezone.make_aware(datetime(2026, 12, day, hour, minute))


def scored(titles):
    """discover.scored_titles giving these titles (match 80), whatever is asked."""
    return patch(
        "app.discover.scored_titles",
        return_value=[(t, 80) for t in titles],
    )


def in_silo(*titles):
    known = {(t.media_type, t.tmdb_id): t for t in titles}
    return patch(
        "integrations.silo_catalog.find_many",
        side_effect=lambda _user, keys: {
            (m, str(i)): known[(m, str(i))] for m, i in keys if (m, str(i)) in known
        },
    )


class DaypartTests(SimpleTestCase):
    def test_dayparts(self):
        cases = {
            at(22, 7): (app_wave2.MORNING, 1),
            at(22, 12): (app_wave2.DAY, 1),
            at(22, 18): (app_wave2.EARLY, 1),
            at(22, 21): (app_wave2.PRIME, 1),
            at(22, 23, 30): (app_wave2.LATE, 1),
            # The small hours belong to the evening before
            at(23, 2): (app_wave2.LATE, 1),
        }
        for when, expected in cases.items():
            self.assertEqual(app_wave2.daypart(when), expected, when)

    def test_a_window_built_ahead_uses_its_start(self):
        start = at(25, 17, 1)  # Friday evening
        with taste_model.building_for(start):
            self.assertEqual(app_wave2.daypart(), (app_wave2.EARLY, 4))
            self.assertIs(silo_rows_more.occasion_for(), silo_rows_more.OCCASIONS[4])

    def test_occasion_titles(self):
        with translation.override("da"):
            ctx = discover.Context()
            self.assertEqual(
                app_wave2.occasion_title("X", ctx, at(25, 21)), "Udvalgt til din fredag"
            )
            ctx.genres = {"family": 0.5}
            self.assertEqual(
                app_wave2.occasion_title("X", ctx, at(25, 18)),
                "Fredag aften med familien",
            )
            self.assertEqual(
                app_wave2.occasion_title("X", ctx, at(27, 14)), "Til en stille søndag"
            )
            self.assertEqual(
                app_wave2.occasion_title("X", ctx, at(27, 20)), "Søndagsfilm"
            )
            self.assertEqual(app_wave2.occasion_title("X", ctx, at(22, 20)), "X")
            self.assertEqual(
                app_wave2.occasion_reason(at(25, 21)), "Udvalgt til din fredagaften"
            )

    def test_short_comfort_and_weekend(self):
        self.assertTrue(app_wave2.short_evening(at(22, 19)))
        self.assertFalse(app_wave2.short_evening(at(25, 19)))  # Friday
        self.assertTrue(app_wave2.comfort_time(at(22, 12)))  # December
        self.assertTrue(app_wave2.weekend(at(26, 12)))

    def test_late_rows_last_until_six(self):
        self.assertIs(silo_rows_more.occasion_for(at(23, 5)), silo_rows_more.LATE)
        self.assertIs(silo_rows_more.occasion_for(at(22, 16)), silo_rows_more.DAYTIME)

    def test_plain_names_before_the_taste_is_known(self):
        with translation.override("da"):
            self.assertEqual(app_wave2.plain_name("Til dig"), "Populært i Silo")
            self.assertEqual(app_wave2.plain_name("Film til dig"), "Populære film")
            self.assertEqual(app_wave2.plain_name("Nyt på Silo til dig"), "Nyt på Silo")
            self.assertEqual(app_wave2.plain_name("Top 10 i dag"), "Top 10 i dag")


class WaveRowTests(AppApiTestCase):
    def row(self, row_id, **kw):
        return app_api.build_row(self.me, row_id, {}, self.ctx, **kw)

    def test_finish_season_and_new_episodes(self):
        from app.models import TV, Episode, Item, Season

        series = title("t5", "tv")
        cards = [
            {"content_id": "t5", "tmdb_id": "5", "unplayed": 2, "season": 1},
            {"content_id": "t6", "tmdb_id": "6", "unplayed": 7, "season": 2},
        ]
        item = Item.objects.create(
            media_id="5", source="tmdb", media_type="tv", title="T5", image="i"
        )
        season_item = Item.objects.create(
            media_id="5",
            source="tmdb",
            media_type="season",
            title="T5",
            image="i",
            season_number=1,
        )
        episode_item = Item.objects.create(
            media_id="5",
            source="tmdb",
            media_type="episode",
            title="T5",
            image="i",
            season_number=1,
            episode_number=3,
        )
        with (
            patch("app.models.Item.fetch_releases"),
            patch(
                "app.providers.services.get_media_metadata",
                return_value={"max_progress": 1, "title": "T", "image": "i"},
            ),
        ):
            tv = TV.objects.create(item=item, user=self.me, status="In progress")
            season = Season.objects.create(
                item=season_item, user=self.me, related_tv=tv, status="In progress"
            )
            Episode.objects.bulk_create(
                [
                    Episode(
                        item=episode_item,
                        related_season=season,
                        end_date=timezone.now() - timedelta(days=2),
                    )
                ]
            )
        self.catalog.add(series)
        with patch("integrations.silo_home.new_episodes", return_value=cards):
            finish = self.row("finish_season")
            new = self.row("new_episodes")
        self.assertEqual(finish["title"], "Gør sæsonen færdig")
        self.assertEqual(finish["style"], "continue")
        self.assertEqual([c["id"] for c in finish["items"]], ["t5"])
        self.assertEqual(finish["items"][0]["because"], "Kun 2 afsnit tilbage")
        self.assertEqual(finish["items"][0]["unplayed"], 2)
        self.assertEqual(new["title"], "Nye afsnit af dine serier")
        # The series almost done is in its own row
        self.assertEqual([c["id"] for c in new["items"]], ["t6"])
        self.assertEqual(new["items"][0]["unplayed"], 7)
        self.assertTrue(new["reason"]["text"])

    def test_stopped_film(self):
        self.catalog.add(title("f7"))
        progress = [("f7", 0.42, 3), ("f8", 0.95, 3), ("f9", 0.5, 40)]
        with patch("integrations.app_wave2._progress", return_value=progress):
            row = self.row("stopped_film")
        self.assertEqual(row["title"], "Du stoppede midt i Title f7")
        self.assertEqual([c["id"] for c in row["items"]], ["f7"])
        self.assertEqual(row["items"][0]["because"], "Du nåede 42 %")

    def test_from_list(self):
        from integrations.tests.test_app_more import movie_item

        jul = CustomList.objects.create(owner=self.me, name="Jul")
        for n in (2, 3, 4, 5):
            jul.add_item(movie_item(n, f"Film {n}"))
        with in_silo(*(title(f"f{n}") for n in (2, 3, 4, 5))):
            row = self.row("from_list")
        self.assertEqual(row["title"], "Fra din liste Jul")
        self.assertEqual({c["id"] for c in row["items"]}, {"f2", "f3", "f4", "f5"})

    def test_friend_five(self):
        self.ctx.friends = {
            ("movie", str(n)): [("Anna", 10.0), ("Bo", 6.0)] for n in range(2, 8)
        }
        with in_silo(*(title(f"f{n}") for n in range(2, 8))):
            row = self.row("friend_five")
        self.assertEqual(row["title"], "Anna gav dem 5 stjerner")
        self.assertEqual(row["style"], "friends")
        self.assertEqual(len(row["items"]), 6)

    def test_critics_and_divided(self):
        found = [title(f"x{n}") for n in range(6)]
        with (
            scored(found),
            patch("integrations.app_wave2._has_columns", return_value=True),
            patch(
                "integrations.silo_ratings.compact",
                return_value={"rt_critics": 92, "rt_audience": 55},
            ),
        ):
            critics = self.row("critics")
            divided = self.row("divided")
            library = self.row("movie.critics")
        self.assertEqual(critics["title"], "Kritikernes favoritter")
        self.assertEqual(
            critics["reason"]["text"],
            "Kritikerne elsker dem, og de passer til din smag",
        )
        self.assertEqual(
            divided["items"][0]["because"], "Kritikerne 92 %, publikum 55 %"
        )
        self.assertEqual(library["kind"], "critics")
        with patch("integrations.app_wave2._has_columns", return_value=False):
            self.assertIsNone(self.row("critics"))

    def test_long_waiting(self):
        from app.models import Item, Movie

        item = Item.objects.create(
            media_id="3", source="tmdb", media_type="movie", title="F3", image="i"
        )
        planned = Movie.objects.create(item=item, user=self.me, status="Planning")
        Movie.objects.filter(pk=planned.pk).update(
            created_at=timezone.now() - timedelta(days=400)
        )
        with in_silo(title("f3")):
            row = app_wave2.long_waiting(self.me, self.ctx)
        self.assertEqual(row[1], ["f3"])
        self.assertIn("På din liste siden", row[3]["_because"]["f3"])

    def test_tonight_only_in_the_evening(self):
        found = [title(f"x{n}") for n in range(6)]
        with (
            scored(found),
            patch("app.discover_more.why", return_value={"points": ["Krimi"]}),
        ):
            self.assertIsNone(self.row("tonight"))
            with patch(
                "integrations.app_wave2.local_now",
                side_effect=lambda now=None: timezone.localtime(now or at(22, 20)),
            ):
                row = self.row("tonight")
                moods = self.row("moods")
        self.assertTrue(row["title"].startswith("I aften: Title x"))
        self.assertEqual(row["style"], "spotlight")
        self.assertEqual(row["subtitle"], "Krimi")
        self.assertEqual(moods["style"], "mood")
        self.assertEqual(moods["items"][0]["media_type"], "mood")
        self.assertTrue(moods["items"][0]["query"])

    def test_just_watched(self):
        seed = title("s3", title_en="Dune")
        picked = [title(f"x{n}") for n in range(6)]
        with (
            patch(
                "integrations.app_wave2.just_finished",
                return_value=(seed, timezone.now()),
            ),
            patch("app.discover_more._alike_titles", return_value=picked),
        ):
            row = self.row("just_watched")
        self.assertEqual(row["title"], "Fordi du lige så Dune")
        self.assertEqual(row["seed"]["id"], "s3")
        self.assertEqual(row["reason"]["key"], "s3")
        self.assertEqual(row["style"], "because")

    def test_collection_next(self):
        nxt = title("f4")
        parts = [{"tmdb_id": str(n), "year": 2000 + n} for n in (3, 4, 5)]
        progress = [
            {
                "id": "99",
                "name": "Ringenes Herre",
                "seen": 1,
                "total": 3,
                "next_number": 2,
                "silo": nxt,
            }
        ]
        with (
            patch("app.discover.collections_in_progress", return_value=progress),
            patch("app.people.collection", return_value={"parts": parts}),
            in_silo(title("f3"), nxt, title("f5")),
        ):
            row = self.row("collection_next")
        self.assertEqual(row["title"], "Fortsæt Ringenes Herre: del 2 af 3")
        self.assertEqual(row["style"], "collection")
        self.assertEqual(row["seed"]["id"], "f4")
        self.assertEqual([c["id"] for c in row["items"]], ["f3", "f4", "f5"])

    def test_decade_and_country_rotate_with_sentences(self):
        self.ctx.decades = {1990: 0.4, 1980: 0.3, 1970: 0.2, 1960: 0.15}
        self.ctx.countries = {"JP": 0.3, "KR": 0.2, "FR": 0.1, "US": 0.9}
        found = [title(f"x{n}") for n in range(6)]
        seen = set()
        with scored(found):
            for day in range(1, 15):
                with patch(
                    "integrations.app_wave2.local_now",
                    return_value=at(day, 9),
                ):
                    decade = self.row("decade")
                    country = self.row("country")
                seen.add(decade["reason"]["key"])
                self.assertNotIn(decade["reason"]["text"], ("1990", "1980", "1970"))
                self.assertTrue(decade["title"].startswith("Klassikere fra"))
                self.assertIn(country["reason"]["key"], ("JP", "KR", "FR"))
                self.assertTrue(
                    country["reason"]["text"].startswith("Fordi du ofte ser")
                )
        # The top three take turns, the fourth never
        self.assertEqual(seen, {"1990", "1980", "1970"})

    def test_awards_name_the_prize_and_gems_the_votes(self):
        prized = [
            title(f"x{n}", keywords=("oscar winner",), vote_count=300) for n in range(6)
        ]
        for t in prized:
            self.catalog.add(t)
        with patch(
            "integrations.silo_collections.wanted",
            return_value=("Prisvindere", [t.content_id for t in prized]),
        ):
            awards = self.row("awards")
            gems = self.row("gems")
        self.assertEqual(awards["items"][0]["because"], "Vandt en Oscar")
        self.assertEqual(gems["title"], "Skjulte perler du vil elske")
        self.assertEqual(gems["items"][0]["because"], "Kun 300 stemmer")
        self.assertEqual(awards["reason"]["text"], "Film der har vundet store priser")

    def test_evidence_lines(self):
        found = [title(f"x{n}") for n in range(6)]
        for t in found:
            self.catalog.add(t)
        with (
            patch(
                "integrations.silo_collections.wanted",
                return_value=("Baseret på en bog", [t.content_id for t in found]),
            ),
            patch("app.discover.scored_count", return_value=6),
        ):
            row = self.row("books")
        self.assertEqual(row["subtitle"], "Du har set 6 film og serier bygget på bøger")


class PageRuleTests(AppApiTestCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        p = patch(
            "integrations.silo_collections.wanted", side_effect=fake_wanted(self.calls)
        )
        p.start()
        self.addCleanup(p.stop)

    def test_til_dig_gets_the_last_windows_mix(self):
        asked = []

        def wanted(user, row, previous=(), skip=(), memo=None):
            asked.append((row, tuple(previous)))
            return ROWS.get(row)

        earlier = timezone.now() - timedelta(hours=taste_model.ROTATION_HOURS)
        cache.set(
            app_api.LAST_PAGE_KEY.format(user_id=self.me.id, page="home", lang="da"),
            {
                "generated_at": earlier.isoformat(),
                "rows": [{"id": "foryou", "items": [{"id": "f3"}, {"id": "f4"}]}],
            },
        )
        with (
            patch("integrations.silo_collections.wanted", side_effect=wanted),
            translation.override("da"),
        ):
            app_api.build_page(self.me, "home")
        self.assertIn(("foryou", ("f3", "f4")), asked)
        # Built again in the same window (its own page is now the last one): the same mix
        asked.clear()
        with (
            patch("integrations.silo_collections.wanted", side_effect=wanted),
            translation.override("da"),
        ):
            app_api.store_page(self.me, "home")
            app_api.build_page(self.me, "home")
        self.assertEqual(
            [p for r, p in asked if r == "foryou"], [("f3", "f4"), ("f3", "f4")]
        )

    def test_hero_sources_and_callouts(self):
        pick = fake_cards([title("x5")], self.ctx)[0]
        self.ctx.friends = {("movie", "33"): [("Anna", 9.5)]}
        with patch(
            "app.discover_more.daily_pick",
            return_value={"card": pick, "why": {"points": ["Mørk krimi"]}},
        ):
            data = self.get("app_api_page", user="Steffen", refresh="1").json()
        hero = data["hero"]
        self.assertEqual(hero[0]["id"], "x5")
        self.assertEqual(hero[0]["callout"], "Mørk krimi")
        self.assertEqual(hero[0]["why"], ["Mørk krimi"])
        # The newest new title is the second
        self.assertEqual(hero[1]["callout"], "Nyt i Silo til dig")
        self.assertTrue(all(h["callout"] for h in hero))
        self.assertEqual(len({h["id"] for h in hero}), len(hero))
        # Hero titles are not on the first screen of the rows below
        ids_ = {h["id"] for h in hero}
        for row in data["rows"]:
            first = [c["id"] for c in row["items"][: app_api.HERO_FIRST_SCREEN]]
            if row["style"] != "top10":
                self.assertFalse(ids_ & set(first), row["id"])

    def test_daily_pick_for_the_page_type(self):
        scopes = []

        def pick(user):
            scopes.append(discover.MEDIA_SCOPE.get())

        with patch("app.discover_more.daily_pick", side_effect=pick):
            app_api.build_page(self.me, "movie")
            app_api.build_page(self.me, "home")
        self.assertEqual(scopes, ["movie", None])

    def test_row_cards_have_short_plots(self):
        long = "Ord " * 200
        for cid in ids("f", 50):
            self.catalog.titles[cid] = title(cid, overview_en=long)
        data = app_api.build_page(self.me, "home")
        foryou = next(r for r in data["rows"] if r["kind"] == "foryou")
        self.assertLessEqual(len(foryou["items"][0]["overview"]), 245)
        self.assertTrue(foryou["items"][0]["overview"].endswith("…"))
        hero = next(h for h in data["hero"] if h["id"].startswith("f"))
        self.assertEqual(hero["overview"], long)

    def test_cold_start(self):
        self.ctx.signals = []
        data = self.get("app_api_page", user="Steffen", refresh="1").json()
        self.assertFalse(data["taste_known"])
        for hero in data["hero"]:
            self.assertNotIn("til dig", (hero["callout"] or "").casefold())
        for row in data["rows"]:
            self.assertNotIn("til dig", row["title"].casefold(), row["id"])
            self.assertNotIn("smag", (row.get("reason") or {}).get("text", ""))
            for card in row["items"]:
                self.assertIsNone(card.get("match"))
        rows = [r["id"] for r in data["rows"]]
        # Popular leads (no taste test titles in this catalog)
        self.assertEqual(rows[0], "popular")

    def test_tidy(self):
        def row(kind, n, **extra):
            return {
                "id": kind,
                "kind": kind,
                "style": extra.pop("style", "poster"),
                "items": [{"id": f"{kind}{i}"} for i in range(n)],
                **extra,
            }

        rows = [
            row("top10", 12, style="top10"),
            row("popular", 6, style="top10"),
            row("theme", 20),
            row("books", 20),
            row("awards", 20),
            row("truestory", 20, subtitle="Du har set 4"),
            row("small", 5),
            row("finish_season", 1),
        ]
        out = app_api.tidy([dict(r) for r in rows], "home")
        by = {r["id"]: r for r in out}
        self.assertEqual(len(by["top10"]["items"]), 10)
        self.assertEqual(by["popular"]["style"], "poster")
        self.assertNotIn("small", by)  # below row six with five cards
        self.assertIn("finish_season", by)  # a prompt row shows for one
        # Two bare keyword rows at the top, the third moved down
        order = [r["id"] for r in out]
        self.assertLess(order.index("truestory"), order.index("awards"))
        many = [row(f"r{n}", 10) for n in range(30)]
        self.assertEqual(len(app_api.tidy(many, "home")), app_api.HOME_MOST_ROWS)
        self.assertEqual(len(app_api.tidy([dict(r) for r in many], "movie")), 30)

    def test_app_pinned_order(self):
        rows = [
            {"id": r, "kind": app_api.base_kind(r), "title": r, "items": []}
            for r in (
                "released",
                "season",
                "foryou",
                "new_episodes",
                "theme:1",
                "just_watched",
            )
        ]
        ordered = [r["id"] for r in app_api.arrange(self.me, "home", rows)]
        self.assertEqual(ordered[:3], ["new_episodes", "foryou", "just_watched"])
        # The Silo screens keep theirs
        layout = [
            {"title": r, "position": n, "config": {"user_collection_id": r}}
            for n, r in enumerate(("theme:1", "foryou", "released"))
        ]
        links = {r: app_api._empty_link(r) for r in ("theme:1", "foryou", "released")}
        order = [
            r["config"]["user_collection_id"] for r in silo_layout.order(layout, links)
        ]
        self.assertEqual(order[:2], ["released", "foryou"])

    def test_learned_app_rows_move_a_kind(self):
        impressions._count_row(self.me, "app:theme", shown=200, opened=60)
        impressions._count_row(self.me, "app:books", shown=200, opened=0)
        points = app_api.app_learned_points(self.me)
        self.assertGreater(points["theme"], 0)
        self.assertLess(points["books"], 0)
        self.assertLessEqual(max(points.values()), app_api.APP_LEARNED_POINTS)
        # Opdag's own rows ignore them
        self.assertNotIn("app:theme", impressions.row_order(self.me, "s"))


class ReactionTests(AppApiTestCase):
    def setUp(self):
        super().setUp()
        p = patch("integrations.silo_collections.wanted", side_effect=fake_wanted([]))
        p.start()
        self.addCleanup(p.stop)
        self.get("app_api_page", user="Steffen")

    def version(self):
        return self.get("app_api_page_version", user="Steffen", page="home").json()[
            "version"
        ]

    def feedback(self, action, value=None):
        body = {"silo_username": "Steffen", "action": action, "content_id": "f2"}
        if value is not None:
            body["value"] = value
        return self.post("app_api_feedback", body)

    def test_strong_ratings_and_not_for_me_rebuild_the_pages(self):
        before = self.version()
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.feedback("rate", 9)
            delay.assert_any_call(self.me.id, "home", "da", ANY)
            self.assertEqual(delay.call_args_list[0].args[1], "home")
        self.assertNotEqual(self.version(), before)
        for page in app_api.PAGES:
            app_api.release_lock(
                self.me.id,
                page,
                "da",
                cache.get(
                    app_api.BUILD_LOCK_KEY.format(
                        user_id=self.me.id, page=page, lang="da"
                    )
                ),
            )
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.feedback("rate", 6)
            delay.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                self.feedback("not_for_me")
            self.assertTrue(delay.called)

    def test_a_finished_title_rebuilds_the_pages(self):
        with patch("integrations.tasks.app_api_build_page.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.post(
                    "app_api_events",
                    {
                        "silo_username": "Steffen",
                        "playback": [{"id": "f2", "state": "progress"}],
                    },
                )
            delay.assert_not_called()
            with self.captureOnCommitCallbacks(execute=True):
                self.post(
                    "app_api_events",
                    {
                        "silo_username": "Steffen",
                        "playback": [{"id": "f2", "state": "finished"}],
                    },
                )
            delay.assert_any_call(self.me.id, "home", "da", ANY)
        # The finished title seeds "Fordi du lige så X" before Silo's history arrives
        found, _when = app_wave2.just_finished(self.me)
        self.assertEqual(found.content_id, "f2")


class LockAndActiveTests(TestCase):
    def setUp(self):
        cache.clear()
        from django.contrib.auth import get_user_model

        self.user = get_user_model().objects.create_user(username="a", password="x")
        self.other = get_user_model().objects.create_user(username="b", password="x")

    def test_only_the_owner_frees_the_lock(self):
        key = app_api.BUILD_LOCK_KEY.format(
            user_id=self.user.id, page="home", lang="da"
        )
        token = app_api.take_lock(self.user, "home", "da")
        self.assertIsNone(app_api.take_lock(self.user, "home", "da"))
        app_api.release_lock(self.user.id, "home", "da", "someone-else")
        self.assertEqual(cache.get(key), token)
        app_api.release_lock(self.user.id, "home", "da", None)  # an old job
        self.assertEqual(cache.get(key), token)
        app_api.release_lock(self.user.id, "home", "da", token)
        self.assertIsNone(cache.get(key))

    def test_active_users_have_keys_of_their_own(self):
        app_api.note_active(self.user, "da")
        app_api.note_active(self.other, "en")
        app_api.note_active(self.user, "en")
        found = app_api.active_users()
        self.assertEqual(found[self.user.id][1], ["da", "en"])
        self.assertEqual(found[self.other.id][1], ["en"])
        cache.delete(app_api.ACTIVE_USER_KEY.format(user_id=self.other.id))
        self.assertEqual(set(app_api.active_users()), {self.user.id})

    def test_prebuild_builds_the_new_page_too(self):
        app_api.note_active(self.user, "da")
        built = []
        window = taste_model.ROTATION_HOURS * 3600
        start = (int(timezone.now().timestamp()) // window + 1) * window
        before = datetime.fromtimestamp(start - 300, tz=timezone.get_current_timezone())
        with (
            patch(
                "integrations.app_api.build_page",
                side_effect=lambda user, page: built.append(page) or {"rows": []},
            ),
            patch("django.utils.timezone.now", return_value=before),
        ):
            app_api.prebuild_next_window()
        self.assertEqual(sorted(built), sorted(app_api.PREBUILD_PAGES))
        self.assertIn("new", built)


class LearnedRowTests(SimpleTestCase):
    def test_app_rows_are_counted_by_kind(self):
        self.assertTrue(app_api._learned_row("theme:3").startswith("app:"))
        self.assertEqual(app_api._learned_row("movie.because:1"), "app:because")
        self.assertIsNone(app_api._learned_row(""))


class RuleUnitTests(SimpleTestCase):
    def test_short_overview(self):
        self.assertEqual(app_api.short_overview("Kort."), "Kort.")
        self.assertIsNone(app_api.short_overview(None))
        cut = app_api.short_overview("ord " * 100)
        self.assertTrue(cut.endswith("…"))
        self.assertLessEqual(len(cut), app_api.OVERVIEW_SHORT + 1)

    def test_genitive(self):
        self.assertEqual(app_wave2._genitive("Meryl Streep"), "Meryl Streeps")
        self.assertEqual(app_wave2._genitive("Chris Evans"), "Chris Evans'")

    def test_keys(self):
        self.assertEqual(app_rows.TOP_TURNS, 3)
        self.assertIn("finish_season", app_api.ONE_IS_ENOUGH)
        self.assertEqual(Counter(app_api.PAGES["home"]).most_common(1)[0][1], 1)
        self.assertEqual(app_api.style_of("collection_next"), "collection")
        self.assertEqual(app_api.page_of("trailers"), "new")
        self.assertIn("trailers", app_api.PAGES["new"])


class QueryBudgetTests(AppApiTestCase):
    """The database queries one answer costs (the page and rows come from the cache)."""

    def setUp(self):
        super().setUp()
        p = patch("integrations.silo_collections.wanted", side_effect=fake_wanted([]))
        p.start()
        self.addCleanup(p.stop)
        self.get("app_api_page", user="Steffen")
        self.get("app_api_row", "foryou", user="Steffen")

    def assert_budget(self, budget, name, *args, **params):
        with self.assertNumQueries(budget):
            response = self.get(name, *args, **params)
        self.assertEqual(response.status_code, 200, response.content)

    def test_page_and_row_from_the_cache(self):
        # The user, finished titles (films, series), not for me, not now, fewer rows,
        # friends' recommendations
        self.assert_budget(7, "app_api_page", user="Steffen")
        self.assert_budget(5, "app_api_row", "foryou", user="Steffen")

    def test_title_and_friend(self):
        from friends.models import Friendship

        Friendship.objects.create(
            from_user=self.me, to_user=self.parent, status=Friendship.Status.ACCEPTED
        )
        self.assert_budget(12, "app_api_title", "f2", user="Steffen")
        self.assert_budget(13, "app_api_friend", "parent", user="Steffen")
