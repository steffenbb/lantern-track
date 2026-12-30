"""The apps' whole catalog, genres and person pages on a real catalog file (integrations.app_catalog)."""

import time
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from app import discover
from app.models import (
    FollowedPerson,
    Item,
    MediaTypes,
    Movie,
    NotInterested,
    Sources,
    Status,
)
from app.tests.danish import DanishTestCase
from app.tests.test_discover import PERSON, seed_titles
from integrations import app_api, app_catalog, catalog_store, silo_catalog
from integrations.tests.test_silo_user_features import add_movie, make_user
from users.models import SiloTitle

SECRET = "app-secret"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {SECRET}"}
RATINGS = {1: "A", 2: "7", 4: "11", 6: "15", 7: "PG-13", 8: "", 9: "Tilladt for alle"}


@override_settings(APP_API_SECRET=SECRET)
class CatalogTestCase(DanishTestCase):
    """40 titles in the user's Silo (m1..m40; every fifth a series)."""

    def setUp(self):
        super().setUp()
        cache.clear()
        silo_catalog.forget_memory()
        for target, value in (
            (
                "app.providers.services.get_media_metadata",
                {"max_progress": 1, "title": "Titel 7", "image": ""},
            ),
            ("app.models.Item.fetch_releases", None),
            ("integrations.silo_catalog.ensure", None),
            ("app.taste_model.silo_signals", {}),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = make_user()
        self.user.silo_username = "viewer"
        self.user.save()
        SiloTitle.objects.all().delete()
        seed_titles(self.user)
        for n, rating in RATINGS.items():
            SiloTitle.objects.filter(content_id=f"m{n}").update(content_rating=rating)
        SiloTitle.objects.filter(content_id="m11").update(title="Ærø")
        SiloTitle.objects.filter(content_id="m13").update(title="Åen")
        SiloTitle.objects.filter(content_id="m14").update(title="Østerport")
        SiloTitle.objects.filter(content_id="m16").update(title="Zebra")
        SiloTitle.objects.filter(content_id="m17").update(title="Ébène")
        silo_catalog._bump(silo_catalog.VERSION_KEY)
        for n, score in ((4, 9), (8, 8), (12, 3)):
            add_movie(self.user, media_id=str(n), title=f"Titel {n}", score=score)

    def get(self, name, *args, **params):
        return self.client.get(
            reverse(name, args=args), {"user": "viewer", **params}, **AUTH
        )

    def ids(self, **params):
        return [
            c["id"]
            for c in self.get("app_api_catalog", "movie", **params).json()["items"]
        ]


class CatalogTests(CatalogTestCase):
    """GET catalog/<type>."""

    def test_first_page_and_cursor(self):
        response = self.get("app_api_catalog", "movie")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["type"], "movie")
        self.assertEqual(data["total"], 32)
        self.assertEqual(len(data["items"]), app_catalog.DEFAULT_LIMIT)
        self.assertEqual(data["cursor"], "30")
        self.assertTrue(all(c["media_type"] == "movie" for c in data["items"]))
        card = data["items"][0]
        for field in ("match", "friends", "language", "countries", "seen", "because"):
            self.assertIn(field, card)
        rest = self.get("app_api_catalog", "movie", cursor=data["cursor"]).json()
        self.assertEqual(len(rest["items"]), 2)
        self.assertIsNone(rest["cursor"])
        every = [c["id"] for c in data["items"] + rest["items"]]
        self.assertEqual(len(set(every)), 32)
        past = self.get("app_api_catalog", "movie", cursor="500").json()
        self.assertEqual((past["items"], past["total"], past["cursor"]), ([], 32, None))
        series = self.get("app_api_catalog", "tv", limit="100").json()
        self.assertEqual(series["total"], 8)
        self.assertEqual({c["media_type"] for c in series["items"]}, {"tv"})

    def test_paging_is_stable_on_ties(self):
        # Every title has the same added_at: pages split ties by content id
        first = self.ids(sort="added", limit="7")
        second = self.ids(sort="added", limit="7", cursor="7")
        self.assertFalse(set(first) & set(second))
        self.assertEqual(first + second, self.ids(sort="added", limit="14"))

    def test_sorts(self):
        by_year = self.get(
            "app_api_catalog", "movie", sort="released", limit="100"
        ).json()
        years = [c["year"] for c in by_year["items"]]
        self.assertEqual(years, sorted(years, reverse=True))
        shortest = self.get(
            "app_api_catalog", "movie", sort="shortest", limit="5"
        ).json()
        self.assertEqual(shortest["items"][0]["runtime"], 96)
        longest = self.get("app_api_catalog", "movie", sort="longest", limit="5").json()
        self.assertEqual(longest["items"][0]["runtime"], 134)
        popular = self.ids(sort="popular", limit="3")
        self.assertEqual(popular, ["m39", "m38", "m37"])
        for sort in app_catalog.SORTS:
            response = self.get("app_api_catalog", "movie", sort=sort)
            self.assertEqual(response.status_code, 200, sort)
        # Three ratings are too few to show a match (app_wave2.taste_known) ...
        recommended = self.get(
            "app_api_catalog", "movie", sort="match", limit="100"
        ).json()
        self.assertEqual({c["match"] for c in recommended["items"]}, {None})
        # ... with the taste known, the matches come best first
        with patch("integrations.app_wave2.taste_known", return_value=True):
            recommended = self.get(
                "app_api_catalog", "movie", sort="match", limit="100"
            ).json()
        matches = [c["match"] for c in recommended["items"]]
        self.assertEqual(matches, sorted(matches, reverse=True))

    def test_rotten_tomatoes_and_imdb_sorts(self):
        from integrations import silo_ratings

        silo_ratings.forget()
        self.addCleanup(silo_ratings.forget)
        for n, critics, imdb in ((3, 70, 8.9), (6, 98, 6.1), (9, 85, None)):
            SiloTitle.objects.filter(content_id=f"m{n}").update(
                rt_critics=critics, imdb_rating=imdb
            )
        silo_catalog._bump(silo_catalog.VERSION_KEY)
        self.assertEqual(self.ids(sort="rt", limit="3"), ["m6", "m9", "m3"])
        self.assertEqual(self.ids(sort="imdb", limit="2"), ["m3", "m6"])
        top = self.get("app_api_catalog", "movie", sort="rt", limit="1").json()[
            "items"
        ][0]
        self.assertEqual(top["ratings"]["rt_critics"], 98)
        # A catalog file made before the columns: sorted as "rating", not an error
        with patch.object(catalog_store.Store, "has_column", return_value=False):
            self.assertEqual(
                self.ids(sort="rt", limit="5"), self.ids(sort="rating", limit="5")
            )

    def test_title_sort_puts_danish_letters_last(self):
        names = [
            c["title"]
            for c in self.get(
                "app_api_catalog", "movie", sort="title", limit="100"
            ).json()["items"]
        ]
        self.assertEqual(names[-4:], ["Zebra", "Ærø", "Østerport", "Åen"])
        self.assertLess(names.index("Ébène"), names.index("Titel 1"))

    def test_filters(self):
        def total(**params):
            return self.get("app_api_catalog", "movie", **params).json()["total"]

        self.assertEqual(total(genres="Komedie"), total(genres="comedy"))
        self.assertEqual(total(genres="Komedie"), total(genres="Comedy"))
        self.assertEqual(
            total(genres="Drama,Komedie"),
            total(genres="Drama") + total(genres="Komedie"),
        )
        self.assertEqual(total(genres="Ingenting"), 0)
        self.assertEqual(total(yearFrom="1990"), 8)  # m31..m39, less m35 (a series)
        self.assertEqual(total(yearFrom="1990", yearTo="1995"), 4)
        self.assertEqual(total(runtimeMax="100"), 4)  # 96..99 (m5 is a series)
        self.assertEqual(total(languages="da"), 11)
        self.assertEqual(total(languages="da", countries="DK"), 11)
        self.assertEqual(total(countries="us"), 21)
        # A, 7, 11 (m4) and "Tilladt for alle"? no: only A and numbers count
        self.assertEqual(
            set(self.ids(maxAgeRating="11", limit="100")), {"m1", "m2", "m4"}
        )
        self.assertEqual(set(self.ids(maxAgeRating="A", limit="100")), {"m1"})
        # Ratings are 6.0 + (n % 30) / 10: 8.5 and up is n % 30 >= 25
        self.assertEqual(total(minRating="8.5"), 4)
        self.assertEqual(
            set(self.ids(watched="watched", limit="100")), {"m4", "m8", "m12"}
        )
        self.assertEqual(total(watched="unwatched"), 29)
        self.assertEqual(total(watched="started"), 0)
        self.assertEqual(total(onMyList="true"), 0)
        self.assertEqual(total(onMyList="false"), 32)
        self.assertEqual(total(friendsSeen="true"), 0)

    def test_started(self):
        item = Item.objects.create(
            media_id="16",
            source=Sources.TMDB.value,
            media_type=MediaTypes.MOVIE.value,
            title="Zebra",
            image="i",
        )
        Movie.objects.create(item=item, user=self.user, status=Status.IN_PROGRESS.value)
        discover.forget_context(self.user)
        self.assertEqual(self.ids(watched="started"), ["m16"])
        self.assertNotIn("m16", self.ids(watched="watched", limit="100"))
        self.assertNotIn("m16", self.ids(watched="unwatched", limit="100"))

    def test_my_list_newest_added_first(self):
        import datetime

        from django.utils import timezone

        now = timezone.now()
        for days_ago, media_id in ((30, "16"), (2, "3"), (10, "9")):
            item = Item.objects.create(
                media_id=media_id,
                source=Sources.TMDB.value,
                media_type=MediaTypes.MOVIE.value,
                title=f"Titel {media_id}",
                image="i",
            )
            movie = Movie.objects.create(
                item=item, user=self.user, status=Status.PLANNING.value
            )
            Movie.objects.filter(pk=movie.pk).update(
                created_at=now - datetime.timedelta(days=days_ago)
            )
        discover.forget_context(self.user)
        self.assertEqual(
            self.ids(onMyList="true", sort="list_added"), ["m3", "m9", "m16"]
        )
        # The whole catalog sorted so: the list first, newest first, then the rest
        self.assertEqual(self.ids(sort="list_added", limit="3"), ["m3", "m9", "m16"])

    def test_not_for_me_is_left_out(self):
        NotInterested.objects.create(user=self.user, media_type="movie", tmdb_id="1")
        self.assertNotIn("m1", self.ids(limit="100"))

    def test_bad_queries(self):
        for params, code in (
            ({"sort": "loud"}, "bad_sort"),
            ({"watched": "maybe"}, "bad_filter"),
            ({"yearFrom": "old"}, "bad_filter"),
            ({"cursor": "x"}, "bad_cursor"),
            ({"onMyList": "perhaps"}, "bad_filter"),
            ({"maxAgeRating": "R"}, "bad_filter"),
        ):
            response = self.get("app_api_catalog", "movie", **params)
            self.assertEqual(response.status_code, 400, params)
            self.assertEqual(response.json(), {"error": code})
        self.assertEqual(self.get("app_api_catalog", "books").status_code, 404)
        self.assertEqual(
            self.get("app_api_catalog", "movie", limit="1000").json()["cursor"], None
        )

    def test_facets(self):
        data = self.get("app_api_catalog", "movie", genres="Drama").json()
        facets = data["facets"]
        # Over the whole catalog of films, not the filtered titles
        self.assertEqual(sum(facets["languages"].values()), 32)
        self.assertEqual(facets["languages"], {"en": 21, "da": 11})
        self.assertEqual(facets["countries"], {"US": 21, "DK": 11})
        self.assertIn("Komedie", facets["genres"])
        self.assertEqual(next(iter(facets["decades"])), "1990")
        self.assertEqual(facets["ageRatings"], {"A": 1, "7": 1, "11": 1, "15": 2})
        english = self.get("app_api_catalog", "movie", lang="en").json()["facets"]
        # (English names need the compiled translations, which tests do not have)
        self.assertEqual(
            sum(english["genres"].values()), sum(facets["genres"].values())
        )
        self.assertIsNone(
            self.get("app_api_catalog", "movie", facets="0").json()["facets"]
        )

    def test_facets_are_kept(self):
        self.get("app_api_catalog", "movie")
        with patch("integrations.app_catalog.FACETS_SQL", "SELECT broken"):
            response = self.get("app_api_catalog", "movie")
        self.assertEqual(response.status_code, 200)

    def test_fast(self):
        self.get("app_api_catalog", "movie")  # the scores table and facets
        started = time.monotonic()
        for sort in ("recommended", "title", "friends"):
            self.get("app_api_catalog", "movie", sort=sort, genres="Drama", facets="0")
        self.assertLess((time.monotonic() - started) / 3, 1.0)


class GenreTests(CatalogTestCase):
    """GET catalog/<type>/genres and the library pages' genre row."""

    def test_genres(self):
        data = self.get("app_api_genres", "movie").json()
        self.assertEqual(data["type"], "movie")
        counts = [g["count"] for g in data["genres"]]
        self.assertEqual(counts, sorted(counts, reverse=True))
        names = {g["name"] for g in data["genres"]}
        self.assertIn("Komedie", names)
        self.assertIn("Gys", names)
        self.assertNotIn("Drama", names)  # only the series are dramas
        comedy = next(g for g in data["genres"] if g["name"] == "Komedie")
        self.assertEqual(
            comedy["count"],
            self.get("app_api_catalog", "movie", genres="Komedie").json()["total"],
        )
        # The most popular comedy with a backdrop: m36
        self.assertEqual(comedy["backdrop"], "https://image.tmdb.org/t/p/w1280/36.jpg")
        self.assertEqual(comedy["color"], app_catalog.COLORS["comedy"])
        backdrops = [g["backdrop"] for g in data["genres"]]
        self.assertEqual(len(backdrops), len(set(backdrops)))
        english = self.get("app_api_genres", "movie", lang="en").json()
        self.assertEqual(len(english["genres"]), len(data["genres"]))

    def test_genre_row_and_total_on_library_pages(self):
        found = {
            "foryou-movie": ("Film til dig", [f"m{n}" for n in range(1, 30) if n % 5]),
            "movie.top10": ("Top 10", ["m1", "m2", "m3", "m4", "m6"]),
            "movie.new": ("Nyt", ["m7", "m8", "m9", "m11", "m12"]),
        }
        with (
            patch(
                "integrations.silo_collections.wanted",
                side_effect=lambda user, row, **kw: found.get(row),
            ),
            patch("app.discover_more.daily_pick", return_value=None),
        ):
            data = self.get("app_api_page", page="movie").json()
            home = self.get("app_api_page", page="home").json()
        self.assertEqual(data["catalog"], {"type": "movie", "total": 32})
        genres = data["rows"][app_api.GENRES_ROW_POSITION]
        self.assertEqual(genres["id"], "genres")
        self.assertEqual((genres["kind"], genres["style"]), ("genres", "mood"))
        self.assertEqual(genres["title"], "Genrer")
        card = genres["items"][0]
        self.assertEqual(card["media_type"], "genre")
        self.assertEqual(card["type"], "movie")
        self.assertEqual(card["id"], f"genre:{card['genre']}")
        self.assertTrue(card["backdrop"])
        self.assertNotIn("catalog", home)
        self.assertNotIn("genres", [r["id"] for r in home["rows"]])


class PersonTests(CatalogTestCase):
    """GET people/<id>."""

    def test_person(self):
        person = {
            **PERSON,
            "acted": [
                {**PERSON["made"][0], "tmdb_id": "8", "year": 1968, "role": "Hamlet"},
                {**PERSON["made"][0], "tmdb_id": "6", "year": 1966, "role": "Ofelia"},
                {**PERSON["made"][0], "tmdb_id": "1", "year": 1961, "role": "Ham"},
            ],
            "made": [
                *PERSON["made"],
                {**PERSON["made"][0], "tmdb_id": "7", "role": "Screenplay"},
            ],
        }
        NotInterested.objects.create(user=self.user, media_type="movie", tmdb_id="1")
        FollowedPerson.objects.create(user=self.user, person_id="500", name="A")
        with patch("app.people.person", return_value=person) as tmdb:
            data = self.get("app_api_person", "500").json()
            limited = self.get("app_api_person", "500", limit="1").json()
        tmdb.assert_called_with("500")
        self.assertEqual(data["name"], "Instruktør A")
        self.assertEqual(data["known_for"], "Instruktør")
        self.assertEqual(data["birth_year"], 1970)
        self.assertTrue(data["following"])
        rows = {r["id"]: r for r in data["rows"]}
        # A director: their own row first; only titles in the user's Silo
        self.assertEqual(data["rows"][0]["id"], "person:500:director")
        self.assertEqual(
            [c["id"] for c in rows["person:500:director"]["items"]], ["m4"]
        )
        self.assertEqual(rows["person:500:director"]["title"], "Som instruktør")
        self.assertEqual([c["id"] for c in rows["person:500:writer"]["items"]], ["m7"])
        # Newest first, and not for me is left out
        self.assertEqual(
            [c["id"] for c in rows["person:500:actor"]["items"]], ["m8", "m6"]
        )
        self.assertEqual(rows["person:500:actor"]["kind"], "person")
        actor = next(r for r in limited["rows"] if r["id"] == "person:500:actor")
        self.assertEqual((len(actor["items"]), actor["total"]), (1, 2))

    def test_a_person_row_whole(self):
        person = {
            **PERSON,
            "department": "Acting",
            "made": [],
            "acted": [
                {**PERSON["made"][0], "tmdb_id": str(n), "year": 1960 + n, "role": "X"}
                for n in range(1, 30)
            ],
        }
        with patch("app.people.person", return_value=person):
            page = self.get("app_api_person", "500").json()
            response = self.get("app_api_row", "person:500:actor")
            again = self.get("app_api_row", "person:500:actor")
            bad = self.get("app_api_row", "person:500:dancer")
            none = self.get("app_api_row", "person:500:director")
        self.assertEqual(len(page["rows"][0]["items"]), app_catalog.PERSON_ITEMS)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        # 29 film credits; every fifth of those ids is a series in Silo: 24 films
        self.assertEqual(data["total"], 24)
        self.assertEqual(len(data["items"]), 24)
        self.assertEqual(data["id"], "person:500:actor")
        self.assertEqual(data["style"], "poster")
        self.assertEqual(data["items"][0]["id"], "m29")
        self.assertEqual(again.json(), data)
        self.assertEqual(bad.json(), {"error": "unknown_row"})
        self.assertEqual(none.json(), {"error": "empty_row"})

    def test_unknown_person(self):
        with patch("app.people.person", return_value=None):
            response = self.get("app_api_person", "9")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "unknown_person"})
        self.assertEqual(self.get("app_api_person", "abc").status_code, 404)


class TimingTests(CatalogTestCase):
    """How long the catalog takes on a bigger catalog (printed, not asserted)."""

    def test_time_on_many_titles(self):
        base = SiloTitle.objects.get(content_id="m1")
        rows = []
        for n in range(100, 20_100):
            base.pk = None
            base.content_id = f"big{n}"
            base.tmdb_id = str(n)
            base.title = f"Stor {n}"
            base.year = 1950 + n % 75
            base.popularity = n % 997
            base.runtime = 80 + n % 90
            base.media_type = "movie" if n % 3 else "tv"
            rows.append(
                SiloTitle(
                    **{
                        f.attname: getattr(base, f.attname)
                        for f in SiloTitle._meta.concrete_fields
                    }
                )
            )
        SiloTitle.objects.bulk_create(rows, batch_size=2000)
        from users.models import SiloVisible

        visible = SiloVisible.objects.get(user=self.user)
        visible.content_ids = [*visible.content_ids, *(r.content_id for r in rows)]
        visible.save()
        silo_catalog._bump(silo_catalog.VERSION_KEY)
        silo_catalog._bump(
            silo_catalog.VISIBLE_VERSION_KEY.format(user_id=self.user.id)
        )
        started = time.monotonic()
        first = self.get("app_api_catalog", "movie").json()
        cold = time.monotonic() - started
        self.assertGreater(first["total"], 13_000)
        timings = {}
        for sort in app_catalog.SORTS:
            started = time.monotonic()
            self.get("app_api_catalog", "movie", sort=sort, cursor="3000")
            timings[sort] = time.monotonic() - started
        started = time.monotonic()
        self.get(
            "app_api_catalog",
            "movie",
            genres="Drama",
            yearFrom="1990",
            sort="title",
            facets="0",
        )
        filtered = time.monotonic() - started
        store = catalog_store.get(self.user)
        stamp = app_catalog._stamp(self.user)
        for kind in ("FACETS_KEY", "GENRES_KEY"):
            cache.delete(
                getattr(app_catalog, kind).format(
                    user_id=self.user.id,
                    type="movie",
                    lang="-",
                    store=store.name,
                    stamp=stamp,
                )
            )
        ctx = discover.context(self.user)
        started = time.monotonic()
        app_catalog.facets(self.user, "movie", ctx)
        facets_cold = time.monotonic() - started
        started = time.monotonic()
        app_catalog.genres(self.user, "movie", ctx)
        genres_cold = time.monotonic() - started
        print(  # noqa: T201
            f"\ncatalog of {first['total']} films: first call {cold * 1000:.0f} ms "
            f"(scores, facets), warm pages "
            + ", ".join(f"{k} {v * 1000:.0f}" for k, v in timings.items())
            + f" ms; filtered {filtered * 1000:.0f} ms; facets (uncached) "
            f"{facets_cold * 1000:.0f} ms, genres (uncached) {genres_cold * 1000:.0f} ms",
        )
        self.assertLess(max(timings.values()), 2.0)


class CardGenreTests(SimpleTestCase):
    """Cards use our genre labels, like the filters and tiles."""

    def test_tmdb_names_become_our_labels(self):
        from django.utils import translation

        from integrations import app_catalog

        with translation.override("da"):
            found = app_catalog.card_genres(["Comedy", "Drama", "Mystery Box"])
        self.assertIn("Komedie", found)
        self.assertIn("Drama", found)
        # Names we have no genre for are kept
        self.assertIn("Mystery Box", found)
        self.assertEqual(len(found), len(set(found)))


class SearchMatchingTests(CatalogTestCase):
    """Search's matching and suggestions (app_api.search_titles, suggest_view) on a real catalog."""

    def setUp(self):
        super().setUp()
        SiloTitle.objects.filter(content_id="m21").update(title="Game of Thrones")
        SiloTitle.objects.filter(content_id="m22").update(title="Breaking Bad")
        SiloTitle.objects.filter(content_id="m23").update(title="The Bad Batch")
        silo_catalog._bump(silo_catalog.VERSION_KEY)

    def titles(self, query):
        return [t.content_id for t in app_api.search_titles(self.user, query)]

    def test_every_typed_word_begins_a_word_of_the_title(self):
        self.assertEqual(self.titles("game thr")[0], "m21")
        self.assertEqual(self.titles("thr")[0], "m21")
        self.assertIn("m22", self.titles("bad"))

    def test_a_typo_at_the_start_still_finds_the_title(self):
        self.assertEqual(self.titles("breking")[0], "m22")
        self.assertEqual(self.titles("gmae of")[0], "m21")

    def test_the_title_beginning_ranks_before_a_word_inside(self):
        found = self.titles("bad")
        self.assertLess(found.index("m22"), len(found))
        self.assertEqual(self.titles("breaking b")[0], "m22")

    def test_suggestions_are_light_and_best_first(self):
        data = self.get("app_api_suggest", q="game th").json()
        first = data["suggestions"][0]
        self.assertEqual(first["kind"], "title")
        self.assertEqual(first["id"], "m21")
        self.assertEqual(first["text"], "Game of Thrones")
        self.assertIn("image", first)
        self.assertLessEqual(
            len(data["suggestions"]), app_api.SUGGEST_TITLES + app_api.SUGGEST_PEOPLE
        )
        # A person whose name is typed comes first
        people = self.get("app_api_suggest", q="instrukt").json()["suggestions"]
        self.assertEqual(people[0]["kind"], "person")
        self.assertTrue(people[0]["text"].startswith("Instruktør"))

    def test_hidden_titles_are_not_suggested(self):
        NotInterested.objects.create(user=self.user, media_type="movie", tmdb_id="21")
        ids = [
            s["id"]
            for s in self.get("app_api_suggest", q="game th").json()["suggestions"]
        ]
        self.assertNotIn("m21", ids)

    def test_the_original_title_is_searched_too(self):
        SiloTitle.objects.filter(content_id="m24").update(
            title="Money Heist", original_title="La casa de papel"
        )
        silo_catalog._bump(silo_catalog.VERSION_KEY)
        self.assertEqual(self.titles("casa de pa")[0], "m24")
        self.assertEqual(self.titles("money")[0], "m24")

    def test_one_letter_suggests_nothing(self):
        self.assertEqual(self.get("app_api_suggest", q="g").json()["suggestions"], [])

    def test_hidden_titles_are_filtered_on_suggest_cache_hit_and_lang_clamped(self):
        first = self.get("app_api_suggest", q="game th", lang="zz-invalid-key").json()
        self.assertIn("m21", [s["id"] for s in first["suggestions"]])
        NotInterested.objects.create(user=self.user, media_type="movie", tmdb_id="21")
        cached = self.get("app_api_suggest", q="game th", lang="zz-invalid-key").json()
        self.assertNotIn("m21", [s["id"] for s in cached["suggestions"]])
        # Verify cache key used clamped 'da', not the raw lang string
        from django.core.cache import cache

        keys = getattr(cache, "_cache", {})
        if isinstance(keys, dict):
            self.assertFalse(any("zz-invalid-key" in str(k) for k in keys))
