from unittest import mock

from django.test import SimpleTestCase

from integrations import catalog_build


class ColdCowatchTests(SimpleTestCase):
    """Titles nobody links to are placed on the co-watch map by their plots."""

    def _con(self, related):
        import duckdb
        import numpy as np

        rng = np.random.default_rng(3)
        con = duckdb.connect()
        con.execute(
            f"CREATE TABLE title_plot (idx INTEGER, v FLOAT[{catalog_build.PLOT_DIMS}])"
        )
        con.execute(
            f"CREATE TABLE title_cw (idx INTEGER, v FLOAT[{catalog_build.CW_DIMS}])"
        )
        mapping = rng.normal(size=(catalog_build.PLOT_DIMS, catalog_build.CW_DIMS))
        for idx in range(400):
            x = rng.normal(size=catalog_build.PLOT_DIMS)
            con.execute("INSERT INTO title_plot VALUES (?, ?)", [idx, x.tolist()])
            if idx < 300:  # the last hundred have no links
                y = x @ mapping if related else rng.normal(size=catalog_build.CW_DIMS)
                con.execute(
                    "INSERT INTO title_cw VALUES (?, ?)",
                    [idx, (y / np.linalg.norm(y)).tolist()],
                )
        return con

    def test_placed_by_plot_when_plots_say_where(self):
        con = self._con(related=True)
        with mock.patch.object(catalog_build, "COLD_MIN", 100):
            catalog_build._cold_cowatch(con)
        self.assertEqual(catalog_build.NOTES["cold"]["placed"], 100)
        self.assertGreater(catalog_build.NOTES["cold"]["held_out_fit"], 0.5)
        norm = con.execute(
            "SELECT max(sqrt(list_sum(list_transform(v, lambda x: x * x)))) FROM title_cw WHERE idx >= 300"
        ).fetchone()[0]
        self.assertAlmostEqual(norm, catalog_build.COLD_TRUST, places=3)

    def test_left_out_when_plots_say_nothing(self):
        con = self._con(related=False)
        with mock.patch.object(catalog_build, "COLD_MIN", 100):
            catalog_build._cold_cowatch(con)
        self.assertEqual(catalog_build.NOTES["cold"]["placed"], 0)
        self.assertEqual(
            con.execute("SELECT count(*) FROM title_cw").fetchone()[0], 300
        )

    def test_broadcf_beats_linear_on_nonlinear_q8(self):
        import duckdb
        import numpy as np

        rng = np.random.default_rng(7)
        dim = 64
        con = duckdb.connect()
        con.execute(
            f"CREATE TABLE title_plot (idx INTEGER, v FLOAT[{catalog_build.PLOT_DIMS}])"
        )
        con.execute(
            "CREATE TABLE title_plot_q8 (idx INTEGER, scale FLOAT, q BLOB, bits BLOB)"
        )
        con.execute(
            f"CREATE TABLE title_cw (idx INTEGER, v FLOAT[{catalog_build.CW_DIMS}])"
        )
        # Low-rank symmetric nonlinear teacher (zero-mean) so linear projection is ~0.
        w1 = rng.normal(0.0, 1.0, size=(dim, 16)).astype(np.float32)
        w2 = rng.normal(0.0, 1.0, size=(16, catalog_build.CW_DIMS)).astype(np.float32)
        xs = rng.normal(size=(900, dim)).astype(np.float32)
        xs /= np.maximum(np.linalg.norm(xs, axis=1, keepdims=True), 1e-6)
        nl = np.abs(xs @ w1)
        nl_centered = nl - nl[:800].mean(axis=0, keepdims=True)
        for idx in range(900):
            x = xs[idx]
            scale = float(max(np.max(np.abs(x)), 1e-8) / 127.0)
            q = np.clip(np.rint(x / scale), -127, 127).astype(np.int8)
            bits = np.packbits((x >= 0).astype(np.uint8)).tobytes()
            con.execute(
                "INSERT INTO title_plot_q8 VALUES (?, ?, ?, ?)",
                [idx, scale, q.tobytes(), bits],
            )
            if idx < 800:
                y = nl_centered[idx] @ w2
                y /= max(float(np.linalg.norm(y)), 1e-6)
                con.execute("INSERT INTO title_cw VALUES (?, ?)", [idx, y.tolist()])
        with (
            mock.patch.object(catalog_build, "COLD_MIN", 100),
            mock.patch.object(catalog_build, "COLD_FIT", 0.08),
            mock.patch.object(catalog_build, "BROADCF_ENH", 256),
        ):
            catalog_build._cold_cowatch(con)
        note = catalog_build.NOTES["cold"]
        self.assertEqual(note["mode"], "broadcf_q8")
        self.assertGreater(note["fit_broadcf"], note["fit_1024"] + 0.05)
        self.assertEqual(note["placed"], 100)
