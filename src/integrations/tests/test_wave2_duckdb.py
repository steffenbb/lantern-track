"""Wave 2 tests: DuckDB 2.0 COPY migration, local model cleanup, BM25 lexical hybrid, GenPage."""

import tempfile
from pathlib import Path
from unittest import mock

import duckdb
from django.test import SimpleTestCase

from app import impressions, mood_search
from integrations import catalog_build, duckdb_compat, local_embed


class DuckDbV2UpgradeTests(SimpleTestCase):
    def test_copy_from_database_upgrades_v14_file_and_cleans_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.duckdb"
            con = duckdb.connect(
                str(db_path), config={"storage_compatibility_version": "v1.4.0"}
            )
            con.execute("CREATE TABLE items (id INTEGER, title VARCHAR)")
            con.execute(
                "INSERT INTO items VALUES (1, 'Dune'), (2, 'Arrival'), (3, 'Blade Runner')"
            )
            con.execute("CHECKPOINT")
            con.close()

            self.assertFalse(duckdb_compat.is_v2_storage(str(db_path)))
            result = duckdb_compat.upgrade_to_v2(str(db_path), min_spare_bytes=0)
            self.assertTrue(result["upgraded"])
            self.assertTrue(duckdb_compat.is_v2_storage(str(db_path)))
            self.assertFalse(Path(f"{db_path}{duckdb_compat.BACKUP_SUFFIX}").exists())

            con2 = duckdb.connect(str(db_path), read_only=True)
            rows = con2.execute("SELECT id, title FROM items ORDER BY id").fetchall()
            con2.close()
            self.assertEqual(rows, [(1, "Dune"), (2, "Arrival"), (3, "Blade Runner")])

            # Second call is a no-op
            again = duckdb_compat.upgrade_to_v2(str(db_path), min_spare_bytes=0)
            self.assertFalse(again["upgraded"])
            self.assertTrue(str(again["version"]).startswith("v2."))


class LocalModelCleanupTests(SimpleTestCase):
    def test_cleanup_removes_disabled_models_when_forced(self):
        with tempfile.TemporaryDirectory() as tmp:
            models = Path(tmp) / "models"
            bge = models / "bge-m3"
            granite = models / "granite-micro"
            bge.mkdir(parents=True)
            granite.mkdir(parents=True)
            (bge / "pytorch_model.bin").write_bytes(b"a" * 1024)
            (granite / "model.gguf").write_bytes(b"b" * 2048)

            with mock.patch.object(local_embed, "folder", return_value=bge):
                res = local_embed.cleanup_disabled_local_models(force=True)

            self.assertEqual(res["freed_bytes"], 3072)
            self.assertFalse(bge.exists())
            self.assertFalse(granite.exists())


class LexicalBm25Tests(SimpleTestCase):
    def test_lexical_tables_and_mood_search_plan(self):
        con = duckdb.connect(":memory:")
        con.execute("ATTACH ':memory:' AS scratch")
        con.execute(
            "CREATE TABLE titles (idx INTEGER, title VARCHAR, title_da VARCHAR, "
            "original_title VARCHAR, keywords VARCHAR[], ml_tags VARCHAR[], "
            "genres VARCHAR[], overview VARCHAR, overview_da VARCHAR)"
        )
        con.execute("CREATE TABLE title_tags (idx INTEGER, tag VARCHAR, keep BOOLEAN)")
        con.execute(
            "CREATE TABLE title_people (idx INTEGER, role VARCHAR, pos INTEGER, name VARCHAR)"
        )
        con.executemany(
            "INSERT INTO titles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    0,
                    "Dark Detectives",
                    "Mørke Detektiver",
                    "Dark Detectives",
                    ["investigation", "noir"],
                    ["atmospheric"],
                    ["Crime", "Thriller"],
                    "A detective hunts criminals in Copenhagen.",
                    "En detektiv jager forbrydere i København.",
                ),
                (
                    1,
                    "Sunny Beach",
                    "Solrig Strand",
                    "Sunny Beach",
                    ["vacation"],
                    [],
                    ["Comedy"],
                    "A fun trip to the seaside.",
                    "En sjov tur til stranden.",
                ),
            ],
        )
        con.execute("INSERT INTO title_tags VALUES (0, 'krimi', true)")
        con.execute("INSERT INTO title_people VALUES (0, 'd', 1, 'Denis Villeneuve')")
        catalog_build._lexical(con)

        self.assertGreater(
            con.execute("SELECT count(*) FROM lexical_idf").fetchone()[0], 0
        )
        # Verify stemmed Danish/English matching works
        det_hits = con.execute(
            "SELECT idx, tf FROM title_lexical WHERE term = ?",
            [mood_search._stem_term("detectives")],
        ).fetchall()
        self.assertEqual([r[0] for r in det_hits], [0])
        con.close()

        fake_store = mock.Mock()
        fake_store.has_table.side_effect = lambda name: (
            name
            in {
                "title_lexical",
                "lexical_idf",
                "title_tags",
            }
        )
        fake_store.memo.side_effect = lambda _k, fn: fn()
        with (
            mock.patch.object(
                mood_search.catalog_store, "get", return_value=fake_store
            ),
            mock.patch.object(mood_search, "_nearest_q8", return_value=None),
            mock.patch.object(mood_search, "_vector", return_value=None),
            mock.patch.object(
                mood_search.catalog_store,
                "has_table_in",
                side_effect=lambda _s, n: n in {"title_lexical", "lexical_idf"},
            ),
        ):
            planned = mood_search.plan("detektiver i københavn")
        self.assertIn("title_lexical", planned["join"])
        self.assertIn("lex_terms", planned["params"])
        self.assertIn("lx.rk", planned["order"])
        self.assertFalse(planned["simple"])


class GenPageSequenceTests(SimpleTestCase):
    def _row(self, rid, style, kind, items, seed=None):
        row = {
            "id": rid,
            "style": style,
            "kind": kind,
            "title": rid,
            "items": [{"id": f"m{i}"} for i in items],
        }
        if seed:
            row["seed"] = {"id": seed}
            row["reason"] = {"key": seed}
        return row

    def test_separates_non_poster_styles_and_preserves_custom_lists(self):
        rows = [
            self._row("foryou", "poster", "foryou", [1, 2, 3]),
            self._row("land1", "landscape", "gems", [4, 5, 6]),
            self._row("land2", "landscape", "hot", [7, 8, 9]),
            self._row("b1", "because", "because", [10, 11], seed="s1"),
            self._row("b2", "because", "because", [12, 13], seed="s1"),
            self._row("p1", "poster", "custom_list", [14, 15]),
            self._row("p2", "poster", "custom_list", [16, 17]),
            self._row("p3", "poster", "theme", [18, 19]),
        ]
        out = impressions.optimize_page_sequence(
            rows, pinned_kinds=("foryou",), pinned_head=1, visible_k=10
        )
        self.assertEqual(len(out), len(rows))
        self.assertEqual(out[0]["id"], "foryou")
        self.assertEqual(
            {r["id"] for r in out if r["kind"] == "custom_list"}, {"p1", "p2"}
        )
        import itertools

        for prev, cur in itertools.pairwise(out):
            if prev["style"] == cur["style"]:
                self.assertEqual(prev["style"], "poster")
