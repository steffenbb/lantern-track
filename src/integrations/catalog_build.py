"""Build the Silo catalog file: one read-only DuckDB database.

Runs in a process of its own (``python catalog_build.py SOURCE OUT``) so
the memory it takes is given back the moment it is done; it needs nothing
but DuckDB. SOURCE holds what Django wrote out (integrations.catalog_store):

- titles-0000.ndjson, titles-0001.ndjson, …: one SiloTitle per line,
  numbered on from 0 ("idx"), plus "wanted" (someone here tracks it);
- visible.ndjson: {"u": user id, "c": content id} per line;
- meta.json: {"genres": {Silo genre name: Opdag genre key}}.

The file holds the titles, who sees which, and the taste model: every
title as a weighted bag of what it is made of (director, lead actors,
film series, genres, keywords, language, country, decade, plot words),
rare parts weighing more (idf) and each bag scaled to length one, so
comparing titles or a taste with every title is one join.
"""

import json
import os
import sys
import time

# How much each part of a title counts before rarity is applied
WEIGHTS = {
    "d": 2.6,  # director or creator
    "s": 2.2,  # film series
    "k": 1.0,  # TMDB keyword
    "g": 1.1,  # genre
    "l": 0.8,  # original language
    "n": 0.45,  # country
    "y": 0.55,  # decade
    "t": 0.35,  # film or series
    "w": 0.32,  # a word from the plot
    "x": 1.2,  # a tag (integrations.tags) the language model confirmed
}
UNCHECKED_TAG = 0.7  # of "x" for a tag kept on the plot vectors alone
CAST_WEIGHTS = (1.7, 1.5, 1.3, 1.1, 0.9, 0.8)  # lead actors, by billing
KEYWORDS_KEPT = 20
WORDS_KEPT = 30
COMMON = 0.5  # parts more than half the catalog has say nothing
# A title needs a poster and this many TMDB votes to be suggested, so a
# rating from three people or a title nothing is known about is left out
# Series ask for few: documentary, factual and reality series get a handful
# of votes however much they are watched (a fifth of one heavy viewer's
# series were never suggested at 20); the rating prior keeps a thin one modest
SUGGEST_MIN_VOTES = {"movie": 40, "tv": 5}
# Danish and Nordic titles get few TMDB votes however much they are watched
# here: this many is enough for them
NORDIC_LANGUAGES = ("da", "sv", "no", "nb", "nn", "fi", "is")
NORDIC_MIN_VOTES = {"movie": 8, "tv": 1}
MODEL_MIN_VOTES = 5
# Titles with few known parts (no cast, no director) would match anything
# on genre alone; their scores are scaled down below this many parts
RICH_PARTS = 14
# Bayesian prior: titles with few votes lean towards an ordinary rating
PRIOR_VOTES = 300
PRIOR_RATING = 6.5
STEM_SUFFIXES = (
    "ernes",
    "erne",
    "ene",
    "ing",
    "ers",
    "er",
    "es",
    "et",
    "en",
    "ed",
    "s",
    "e",
)
WORD_PATTERN = "[a-zæøåäöüéè]{4,}"
STOP = sorted(
    {
        "about",
        "after",
        "again",
        "against",
        "also",
        "among",
        "another",
        "around",
        "away",
        "back",
        "because",
        "been",
        "before",
        "being",
        "between",
        "both",
        "cannot",
        "could",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "even",
        "ever",
        "every",
        "find",
        "finds",
        "first",
        "from",
        "gets",
        "getting",
        "goes",
        "going",
        "have",
        "having",
        "into",
        "just",
        "know",
        "life",
        "lives",
        "made",
        "make",
        "makes",
        "many",
        "more",
        "most",
        "much",
        "must",
        "never",
        "only",
        "other",
        "over",
        "same",
        "should",
        "since",
        "some",
        "still",
        "such",
        "take",
        "takes",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "time",
        "together",
        "turns",
        "under",
        "until",
        "upon",
        "very",
        "want",
        "wants",
        "well",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "within",
        "without",
        "world",
        "would",
        "year",
        "years",
        "young",
        "alle",
        "andre",
        "bliver",
        "blev",
        "blive",
        "både",
        "dette",
        "disse",
        "eller",
        "efter",
        "fordi",
        "fra",
        "frem",
        "første",
        "havde",
        "hele",
        "hendes",
        "hans",
        "hvad",
        "hvem",
        "hvor",
        "hvordan",
        "ikke",
        "imens",
        "kommer",
        "kunne",
        "lige",
        "lille",
        "længe",
        "meget",
        "mellem",
        "mens",
        "mere",
        "nogle",
        "noget",
        "når",
        "også",
        "sammen",
        "selv",
        "sidste",
        "sine",
        "skal",
        "skulle",
        "som",
        "stor",
        "store",
        "sted",
        "stadig",
        "til",
        "unge",
        "ville",
        "være",
        "været",
        "verden",
        "vil",
    }
)
SCHEMA = 3  # bump when the tables change; older files are then not used
KEEP_PCA128 = os.environ.get("KEEP_PCA128", "").strip().lower() in {"1", "true", "yes"}

LINKS_SLICE = 10_000
LINKS_KEPT = 40  # TMDB's, Trakt's and MovieLens', taken in turn
PLOT_DIMS = 128

TITLE_COLUMNS = {
    "idx": "INTEGER",
    "content_id": "VARCHAR",
    "media_type": "VARCHAR",
    "tmdb_id": "VARCHAR",
    "title": "VARCHAR",
    "year": "INTEGER",
    "genres": "VARCHAR[]",
    "keywords": "VARCHAR[]",
    "original_language": "VARCHAR",
    "runtime": "INTEGER",
    "rating": "DOUBLE",
    "content_rating": "VARCHAR",
    "overview": "VARCHAR",
    "title_da": "VARCHAR",
    "overview_da": "VARCHAR",
    "original_title": "VARCHAR",
    "logo": "VARCHAR",
    "added_at": "TIMESTAMPTZ",
    "image": "VARCHAR",
    "backdrop": "VARCHAR",
    "vote_count": "INTEGER",
    "popularity": "DOUBLE",
    "collection_id": "VARCHAR",
    "collection_name": "VARCHAR",
    "countries": "VARCHAR[]",
    "directors": "VARCHAR[][]",
    "cast": "VARCHAR[][]",
    "brands": "VARCHAR[][]",  # [[brand id, name, logo, country]] (SiloTitle.brands)
    "recommends": "VARCHAR[]",
    "trakt_rating": "DOUBLE",
    "trakt_votes": "INTEGER",
    "trakt_watchers": "INTEGER",
    "trakt_plays": "INTEGER",
    "trakt_genres": "VARCHAR[]",
    # Silo's IMDb and Rotten Tomatoes ratings (SiloTitle), for the catalog's sorts
    "imdb_rating": "DOUBLE",
    "rt_critics": "INTEGER",
    "rt_audience": "INTEGER",
    "ml_rating": "DOUBLE",  # MovieLens' mean rating out of 10 (integrations.movielens)
    "ml_votes": "INTEGER",
    "ml_tags": "VARCHAR[]",
    "wanted": "BOOLEAN",
}

# Not SiloTitle's: the dump adds these (integrations.catalog_store)
ADDED_COLUMNS = ("idx", "wanted", "ml_rating", "ml_votes", "ml_tags")
ML_VOTES_MAX = 2000  # MovieLens' ratings count as at most this many votes next to TMDB's and Trakt's
ML_ALIKE_TITLES = 50
ML_ALIKE_VOTES = 200  # titles with this many votes on both set how MovieLens' scale sits against TMDB's


def _stem_sql(word):
    cases = " ".join(
        f"WHEN length({word}) >= {len(s) + 4} AND suffix({word}, '{s}') "
        f"THEN left({word}, length({word}) - {len(s)})"
        for s in STEM_SUFFIXES
    )
    return f"CASE {cases} ELSE {word} END"


def _quote(path):
    return "'" + str(path).replace("'", "''") + "'"


def build(source, out, memory_mb=128, threads=1):
    """Build the catalog file at out from the files in source; return its info."""
    import duckdb

    started = time.monotonic()
    with open(os.path.join(source, "meta.json"), encoding="utf-8") as handle:
        meta = json.load(handle)
    partial = f"{out}.part"
    scratch = f"{out}.scratch"
    for leftover in (partial, f"{partial}.wal", scratch, f"{scratch}.wal"):
        if os.path.exists(leftover):
            os.remove(leftover)
    con = duckdb.connect(
        partial, config={"memory_limit": f"{memory_mb}MB", "threads": threads}
    )
    try:
        _build(con, source, meta, scratch)
        info = {
            "schema": SCHEMA,
            "titles": con.execute("SELECT count(*) FROM titles").fetchone()[0],
            "model": con.execute(
                "SELECT count(*) FROM titles WHERE in_model"
            ).fetchone()[0],
            "terms": con.execute("SELECT count(*) FROM terms").fetchone()[0],
            "users": con.execute(
                "SELECT count(DISTINCT user_id) FROM visible"
            ).fetchone()[0],
            "links": con.execute("SELECT count(*) FROM links").fetchone()[0],
            "plots": con.execute("SELECT count(*) FROM title_plot").fetchone()[0],
            "plots_q8": con.execute("SELECT count(*) FROM title_plot_q8").fetchone()[0],
            "lexical_terms": con.execute("SELECT count(*) FROM lexical_idf").fetchone()[
                0
            ],
            "lexical_postings": con.execute(
                "SELECT count(*) FROM title_lexical"
            ).fetchone()[0],
            "rated": con.execute("SELECT count(*) FROM title_ml").fetchone()[0],
            "cowatch": con.execute("SELECT count(*) FROM title_cw").fetchone()[0],
            "next": con.execute("SELECT count(*) FROM title_next").fetchone()[0],
            "plots_at": meta.get("plots_at") or 0,
            "tags": con.execute(
                "SELECT count(*) FROM title_tags WHERE keep"
            ).fetchone()[0],
            # from the plots: without them, the few tags from keywords alone are no reason to drop the rules
            "plot_tags": con.execute(
                "SELECT count(*) FROM title_tags WHERE keep AND z IS NOT NULL"
            ).fetchone()[0],
            "tag_checks": con.execute(
                "SELECT count(*) FROM title_tags WHERE checked"
            ).fetchone()[0],
        }
        info["seconds"] = round(time.monotonic() - started, 1)
        info |= NOTES
        con.execute("CREATE TABLE info AS SELECT ? AS body", [json.dumps(info)])
        con.execute("CHECKPOINT")
    finally:
        con.close()
        for leftover in (scratch, f"{scratch}.wal"):
            if os.path.exists(leftover):
                os.remove(leftover)
    os.replace(partial, out)
    return info


def _plots(con, path):
    """Plot vectors (integrations.plot_build) of the titles the model uses."""
    con.execute(f"CREATE TABLE title_plot (idx INTEGER, v FLOAT[{PLOT_DIMS}])")
    con.execute(
        "CREATE TABLE title_plot_q8 (idx INTEGER, scale FLOAT, q BLOB, bits BLOB)"
    )
    con.execute(
        "CREATE TABLE plot_shorten (fitted INTEGER, mean BLOB, components BLOB)"
    )
    if not path or not os.path.exists(path):
        return
    con.execute(f"ATTACH {_quote(path)} AS plots (READ_ONLY)")
    try:
        tables = {
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'plots'"
            ).fetchall()
        }
        q8_count = 0
        if "plots_q8" in tables:
            con.execute(
                """
                INSERT INTO title_plot_q8
                SELECT t.idx, p.scale, p.q, p.bits FROM plots.plots_q8 p JOIN titles t USING (content_id)
                WHERE t.in_model ORDER BY t.idx
                """,
            )
            q8_count = con.execute("SELECT count(*) FROM title_plot_q8").fetchone()[0]
        # Retire legacy float32 PCA-128 tables when full-dim q8 is populated unless KEEP_PCA128 is set.
        need_legacy = KEEP_PCA128 or q8_count == 0
        if need_legacy and "plots" in tables:
            con.execute(
                """
                INSERT INTO title_plot
                SELECT t.idx, p.v FROM plots.plots p JOIN titles t USING (content_id)
                WHERE t.in_model ORDER BY t.idx
                """,
            )
        if need_legacy and "shorten" in tables:
            con.execute(
                "INSERT INTO plot_shorten SELECT fitted, mean, components FROM plots.shorten"
            )
    finally:
        con.execute("DETACH plots")


def _neighbours(con, path):
    """The nightly nearest titles by plot (integrations.plot_neighbours); empty before the first night.

    Titles not in it yet (new since) are compared live (discover.ALIKE_SQL).
    """
    con.execute("CREATE TABLE title_alike (idx INTEGER, other INTEGER, a FLOAT)")
    if not path or not os.path.exists(path):
        return
    con.execute(f"ATTACH {_quote(path)} AS near (READ_ONLY)")
    try:
        con.execute(
            """
            INSERT INTO title_alike
            SELECT t.idx, o.idx, n.a FROM near.neighbours n
            JOIN titles t ON t.content_id = n.content_id
            JOIN titles o ON o.content_id = n.other_id
            ORDER BY t.idx
            """,
        )
    finally:
        con.execute("DETACH near")


def _shorten(con, vector):
    """A full plot-model vector made like title_plot's (shortened, unit length); None without the shortening."""
    import numpy as np

    found = con.execute("SELECT mean, components FROM plot_shorten").fetchone()
    if not found:
        return None
    mean = np.frombuffer(found[0], dtype=np.float32)
    components = np.frombuffer(found[1], dtype=np.float32).reshape(len(mean), PLOT_DIMS)
    short = (np.asarray(vector, dtype=np.float32) - mean) @ components
    return (short / max(float(np.linalg.norm(short)), 1e-6)).tolist()


EVIDENCE_Z = 1.0  # one piece of evidence keeps a tag when the plot leans at least this far toward it
EVIDENCE_SURE = 2  # this many pieces keep it whatever the plot says


def _load_q8_matrix(con):
    """Load (idxs, scales, q) from title_plot_q8 in this build connection, or None."""
    import numpy as np

    has_tbl = (
        con.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = 'title_plot_q8'"
        ).fetchone()[0]
        > 0
    )
    if not has_tbl:
        return None
    found = con.execute(
        "SELECT idx, scale, q FROM title_plot_q8 ORDER BY idx"
    ).fetchall()
    if not found:
        return None
    idxs = np.array([row[0] for row in found], dtype=np.int32)
    scales = np.array([row[1] for row in found], dtype=np.float32)
    q = np.stack([np.frombuffer(row[2], dtype=np.int8) for row in found])
    return idxs, scales, q


def _tags(con, path, checks_path, evidence=None):
    """title_tags: titles with a tag (integrations.tags), from their plot and other evidence.

    Uses full-dim ``title_plot_q8`` (exact 1024-dim bge-m3 cosine similarity) when
    available, skipping the PCA-128 ``_shorten()`` loss; otherwise falls back to
    legacy ``title_plot``.

    z is how far above the tag's average a title's plot closeness is (None
    without a plot vector). keep says whether the title has the tag: z over
    the tag's bar, or evidence (TMDB keywords, MovieLens users' tags, Trakt's
    genres: tags.EVIDENCE) -- EVIDENCE_SURE pieces of it, or one with a plot
    leaning that way (or no plot to go by) -- unless the language model was
    asked (checked) and said otherwise.
    """
    import numpy as np

    NOTES.pop("tags_mode", None)
    con.execute(
        "CREATE TABLE title_tags (idx INTEGER, tag VARCHAR, z FLOAT, keep BOOLEAN, checked BOOLEAN,"
        " picked BOOLEAN DEFAULT false)",
    )
    evidence = evidence or {}
    q8_pack = None
    has_legacy = False
    vectors = {}
    if path and os.path.exists(path):
        q8_pack = _load_q8_matrix(con)
        has_legacy = con.execute("SELECT count(*) FROM title_plot").fetchone()[0] > 0
        if q8_pack is not None or has_legacy:
            with open(path, encoding="utf-8") as handle:
                vectors = json.load(handle).get("tags") or {}
    if not vectors and not evidence:
        return
    if vectors:
        NOTES["tags_mode"] = "q8_full_dim" if q8_pack is not None else "pca_128"
    con.execute(
        f"""
        CREATE TEMP TABLE title_words AS
        SELECT idx, list_distinct(list_concat(
            list_transform(keywords[1:{KEYWORDS_KEPT}], lambda x: lower(x)),
            coalesce(ml_tags, []::VARCHAR[]),
            list_transform(coalesce(trakt_genres, []::VARCHAR[]), lambda x: 'trakt:' || lower(x)))) AS words
        FROM titles
        """,
    )
    low = 1.4  # integrations.tags.BORDER[0]: below this a title is far from the tag
    for tag in sorted(set(vectors) | set(evidence)):
        body = vectors.get(tag)
        words = list(evidence.get(tag) or ())
        registered = False
        short = None
        if body and q8_pack is not None and len(body["v"]) == q8_pack[2].shape[1]:
            idxs, scales, q = q8_pack
            tv = np.asarray(body["v"], dtype=np.float32)
            norm = float(np.linalg.norm(tv))
            if norm > 1e-6:
                tv = tv / norm
            sims = np.empty(len(idxs), dtype=np.float32)
            for s in range(0, len(idxs), 8_192):
                e = min(s + 8_192, len(idxs))
                sims[s:e] = (q[s:e].astype(np.float32) @ tv) * scales[s:e]
            mean = float(np.mean(sims))
            sd = float(np.std(sims))
            if sd > 0.0:
                z_vals = ((sims - mean) / sd).astype(np.float32)
                con.register("tag_z", {"idx": idxs, "z": z_vals})
                registered = True
                z_cte = "z AS (SELECT idx, z::DOUBLE AS z FROM tag_z), "
            else:
                z_cte = "z AS (SELECT NULL::INTEGER AS idx, NULL::DOUBLE AS z WHERE false), "
        else:
            short = _shorten(con, body["v"]) if (body and has_legacy) else None
            if short is None:
                z_cte = "z AS (SELECT NULL::INTEGER AS idx, NULL::DOUBLE AS z WHERE false), "
            else:
                z_cte = (
                    f"s AS (SELECT idx, array_inner_product(v, $short::FLOAT[{PLOT_DIMS}]) AS sim FROM title_plot), "
                    "m AS (SELECT avg(sim) AS mean, stddev_pop(sim) AS sd FROM s), "
                    "z AS (SELECT s.idx, (s.sim - m.mean) / m.sd AS z FROM s, m WHERE m.sd > 0), "
                )
        try:
            con.execute(
                f"""
                INSERT INTO title_tags (idx, tag, z, keep, checked)
                WITH {z_cte}
                     e AS (SELECT idx, len(list_intersect(words, $words::VARCHAR[])) AS n FROM title_words
                           WHERE len($words::VARCHAR[]) > 0 AND list_has_any(words, $words::VARCHAR[]))
                SELECT t.idx, $tag, z.z::FLOAT,
                       coalesce(z.z >= $bar, false)
                       OR coalesce(e.n, 0) >= {EVIDENCE_SURE}
                       OR (coalesce(e.n, 0) >= 1 AND (z.z IS NULL OR z.z >= {EVIDENCE_Z})),
                       false
                FROM titles t LEFT JOIN z USING (idx) LEFT JOIN e USING (idx)
                WHERE z.z >= $low OR e.n > 0
                """,
                {
                    **({"short": short} if short is not None else {}),
                    "tag": tag,
                    "words": words,
                    "low": low,
                    "bar": float((body or {}).get("z", 2.0)),
                },
            )
        finally:
            if registered:
                con.unregister("tag_z")
    del q8_pack
    con.execute("DROP TABLE title_words")
    if checks_path and os.path.exists(checks_path):
        with open(checks_path, encoding="utf-8") as handle:
            checks = json.load(handle)
        rows = [
            (cid, tag, bool(yes))
            for cid, verdicts in checks.items()
            for tag, yes in verdicts.items()
        ]
        if rows:
            con.execute(
                "CREATE TEMP TABLE checks (content_id VARCHAR, tag VARCHAR, yes BOOLEAN)"
            )
            getattr(con, "complete", lambda: None)()
            with con.appender("checks") as appender:
                appender.append_rows(rows)
            con.execute(
                """
                UPDATE title_tags SET keep = c.yes, checked = true
                FROM checks c JOIN titles t USING (content_id)
                WHERE title_tags.idx = t.idx AND title_tags.tag = c.tag
                """,
            )
            # Tags the model picked for a title nothing proposed them for (integrations.tags.pick)
            con.execute(
                """
                INSERT INTO title_tags (idx, tag, z, keep, checked, picked)
                SELECT DISTINCT t.idx, c.tag, NULL::FLOAT, true, true, true
                FROM checks c JOIN titles t USING (content_id)
                WHERE c.yes AND c.tag IN (SELECT DISTINCT tag FROM title_tags)
                  AND NOT EXISTS (SELECT 1 FROM title_tags g WHERE g.idx = t.idx AND g.tag = c.tag)
                """,
            )
            con.execute("DROP TABLE checks")
    # Order by (tag, idx) so DuckDB 2.0 min-max zonemaps prune row groups on IN filters
    con.execute(
        "CREATE TEMP TABLE tags_sorted AS SELECT * FROM title_tags ORDER BY tag, idx"
    )
    con.execute("DROP TABLE title_tags")
    con.execute("CREATE TABLE title_tags AS SELECT * FROM tags_sorted")
    con.execute("DROP TABLE tags_sorted")


# TMDB names some series genres as two of the films' ("Action & Adventure"): a
# taste made from films then never meets them. Split, both kinds share terms.
GENRE_PARTS = {
    "Action & Adventure": ["action", "adventure"],
    "Sci-Fi & Fantasy": ["science fiction", "fantasy"],
    "War & Politics": ["war", "politics"],
    "Kids": ["family", "kids"],
}


def _genre_parts_sql():
    """SQL turning a genre name x into the list of its taste terms."""
    cases = " ".join(
        f"WHEN '{name}' THEN [{', '.join(repr(p) for p in parts)}]"
        for name, parts in GENRE_PARTS.items()
    )
    return f"CASE x {cases} ELSE [lower(x)] END"


def _parts_sql(low, high):
    """Everything titles low..high-1 are made of, as (idx, term, weight)."""
    stem = _stem_sql("word")
    w = WEIGHTS
    within = f"idx >= {low} AND idx < {high}"
    return f"""
        SELECT idx, 'd:' || person, {w["d"]} FROM title_people WHERE role = 'd' AND {within}
        GROUP BY idx, person
        UNION ALL
        SELECT idx, 'c:' || person, max({list(CAST_WEIGHTS)}[pos]) FROM title_people
        WHERE role = 'c' AND pos <= {len(CAST_WEIGHTS)} AND {within}
        GROUP BY idx, person
        UNION ALL
        SELECT idx, 's:' || collection_id, {w["s"]} FROM titles WHERE collection_id <> '' AND {within}
        UNION ALL
        SELECT idx, 'g:' || unnest(list_distinct(flatten(list_transform(genres, lambda x: {_genre_parts_sql()})))),
               {w["g"]}
        FROM titles WHERE {within}
        UNION ALL
        SELECT idx, 'k:' || unnest(list_distinct(list_transform(keywords[1:{KEYWORDS_KEPT}], lambda x: lower(x)))),
               {w["k"]}
        FROM titles WHERE {within}
        UNION ALL
        SELECT idx, 'k:' || tag, {w["k"]} FROM (
            SELECT idx, unnest(list_filter(ml_tags,
                lambda x: NOT list_contains(list_transform(keywords[1:{KEYWORDS_KEPT}], lambda y: lower(y)), x))) AS tag
            FROM titles WHERE len(ml_tags) > 0 AND {within})
        UNION ALL
        SELECT idx, 'l:' || language, {w["l"]} FROM titles WHERE language <> '' AND {within}
        UNION ALL
        SELECT idx, 'n:' || unnest(list_distinct(countries[1:2])), {w["n"]} FROM titles WHERE {within}
        UNION ALL
        SELECT idx, 'y:' || (year // 10), {w["y"]} FROM titles WHERE year IS NOT NULL AND year <> 0 AND {within}
        UNION ALL
        SELECT idx, 't:' || media_type, {w["t"]} FROM titles WHERE {within}
        UNION ALL
        SELECT idx, 'w:' || unnest(list_distinct(list_transform(
            list_filter(
                regexp_extract_all(lower(coalesce(overview, '')), '{WORD_PATTERN}'),
                lambda x: NOT list_contains($stop, x)
            )[1:{WORDS_KEPT}],
            lambda word: {stem}
        ))), {w["w"]}
        FROM titles WHERE {within}
    """


ML_DIMS = 64  # integrations.movielens_build.FACTORS
CW_DIMS = 64  # integrations.cowatch_map.DIMS


def _movielens_vectors(con, path):
    """Each film's MovieLens factors (unit length), for "rated like you" (discover.SCORES_SQL)."""
    con.execute(f"CREATE TABLE title_ml (idx INTEGER, v FLOAT[{ML_DIMS}])")
    if not path or not os.path.exists(path):
        return
    con.execute(
        f"""
        INSERT INTO title_ml
        SELECT t.idx, f.v::FLOAT[{ML_DIMS}]
        FROM read_csv({_quote(path)}, header = false, auto_detect = false,
                      columns = {{'mkey': 'VARCHAR', 'v': 'VARCHAR'}}) f
        JOIN titles t USING (mkey)
        """,
    )


def _watched_next(con, path):
    """What people watched next (integrations.movielens): src -> dst with a lift, those both in Silo."""
    con.execute("CREATE TABLE title_next (src INTEGER, dst INTEGER, lift FLOAT)")
    if not path or not os.path.exists(path):
        return
    con.execute(
        f"""
        INSERT INTO title_next
        SELECT a.idx, b.idx, n.lift
        FROM read_csv({_quote(path)}, header = false, auto_detect = false,
                      columns = {{'a': 'VARCHAR', 'b': 'VARCHAR', 'lift': 'FLOAT'}}) n
        JOIN titles a ON a.mkey = n.a JOIN titles b ON b.mkey = n.b
        ORDER BY a.idx, n.lift DESC
        """,
    )


COLD_LEARN = 40_000  # titles with a plot and a place on the co-watch map to learn from (a sample)
COLD_MIN = 2_000  # fewer: too little to learn from
COLD_RIDGE = 10.0
COLD_Q8_ALPHAS = (1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0)
BROADCF_ENH = 512  # deterministic ReLU enhancement nodes for BroadCF nonlinear layer
BROADCF_ALPHAS = (0.03, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0)
BROADCF_SEED = 42
COLD_FIT = 0.35  # the mean cosine on titles held out it must reach to be used
COLD_TRUST = (
    0.7  # a placed-by-plot title counts this much of one placed by who watches it
)
COLD_BLOCK = 20_000
NOTES = {}  # what the last build found out, for its info


def _decode_q8(found_q, found_scale):
    """Dequantize a DuckDB BLOB column of int8 vectors into float32 (N, D)."""
    import numpy as np

    q = np.stack([np.frombuffer(blob, dtype=np.int8) for blob in found_q])
    return q.astype(np.float32) * found_scale.astype(np.float32)[:, None]


def _broadcf_basis(dim, nodes=BROADCF_ENH, seed=BROADCF_SEED):
    """Deterministic random projection (W_enh, b_enh) for BroadCF enhancement nodes."""
    import numpy as np

    rng = np.random.default_rng(seed)
    # Input plot vectors are unit-norm, so std=1.0 yields O(1) pre-activations at any dim.
    w_enh = rng.normal(0.0, 1.0, size=(dim, nodes)).astype(np.float32)
    b_enh = rng.normal(0.0, 0.1, size=(1, nodes)).astype(np.float32)
    return w_enh, b_enh


def _broadcf_features(raw_x, w_enh, b_enh):
    """Concatenate linear features, scaled ReLU enhancement nodes, and bias column."""
    import numpy as np

    enh = np.maximum(0.0, raw_x @ w_enh + b_enh) / np.sqrt(max(w_enh.shape[1], 1))
    ones = np.ones((len(raw_x), 1), dtype=np.float32)
    return np.hstack([raw_x, enh, ones])


def _cold_cowatch(con):
    """Place the titles nobody links to on the co-watch map by their plots (CB2CF / BroadCF).

    Benchmarks legacy PCA-128 (``title_plot``), linear full-dim ``title_plot_q8``
    (``q8_1024``), and BroadCF nonlinear enhancement (``broadcf_q8``) on the same
    10% held-out CV split and selects whichever achieves the highest held-out
    cosine fit. Used only when the winning score reaches ``COLD_FIT``.
    """
    import numpy as np

    NOTES.pop("cold", None)
    has_q8 = (
        con.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_name = 'title_plot_q8'"
        ).fetchone()[0]
        > 0
        and con.execute("SELECT count(*) FROM title_plot_q8").fetchone()[0] > 0
    )
    has_128 = con.execute("SELECT count(*) FROM title_plot").fetchone()[0] > 0
    if not has_128 and not has_q8:
        return

    if has_128 and has_q8:
        sample = con.execute(
            f"SELECT p.v AS x128, q.q AS xq, q.scale AS xs, w.v AS y "
            f"FROM title_plot p JOIN title_plot_q8 q USING (idx) JOIN title_cw w USING (idx) "
            f"USING SAMPLE {COLD_LEARN} ROWS"
        ).fetchnumpy()
        n = len(sample["y"])
    elif has_q8:
        sample = con.execute(
            f"SELECT q.q AS xq, q.scale AS xs, w.v AS y "
            f"FROM title_plot_q8 q JOIN title_cw w USING (idx) "
            f"USING SAMPLE {COLD_LEARN} ROWS"
        ).fetchnumpy()
        n = len(sample["y"])
    else:
        sample = con.execute(
            f"SELECT p.v AS x128, w.v AS y "
            f"FROM title_plot p JOIN title_cw w USING (idx) "
            f"USING SAMPLE {COLD_LEARN} ROWS"
        ).fetchnumpy()
        n = len(sample["y"])

    if n < COLD_MIN:
        return
    y = np.stack(sample["y"]).astype(np.float32)
    held = np.arange(n) % 10 == 0
    train = ~held

    def eval_cosine(x_mat, weights, rows):
        guess = x_mat[rows] @ weights
        guess /= np.maximum(np.linalg.norm(guess, axis=1, keepdims=True), 1e-9)
        return float(np.mean(np.sum(guess * y[rows], axis=1)))

    fit_128 = None
    x128 = None
    if has_128:
        x128 = np.hstack(
            [
                np.stack(sample["x128"]).astype(np.float32),
                np.ones((n, 1), dtype=np.float32),
            ]
        )
        a64 = x128[train].astype(np.float64)
        y64 = y[train].astype(np.float64)
        eye128 = np.eye(a64.shape[1], dtype=np.float64)
        eye128[-1, -1] = 0.0  # do not shrink the intercept (match fit_1024)
        w128 = np.linalg.solve(
            a64.T @ a64 + COLD_RIDGE * eye128,
            a64.T @ y64,
        ).astype(np.float32)
        fit_128 = eval_cosine(x128, w128, held)
        del a64, y64, eye128, w128

    fit_1024 = None
    best_alpha_q8 = COLD_Q8_ALPHAS[0]
    fit_broadcf = None
    best_alpha_broadcf = BROADCF_ALPHAS[0]
    w_enh = None
    b_enh = None
    raw_q = None
    xq = None
    if has_q8:
        raw_q = _decode_q8(sample["xq"], sample["xs"])
        xq = np.hstack([raw_q, np.ones((n, 1), dtype=np.float32)])
        a64 = xq[train].astype(np.float64)
        y64 = y[train].astype(np.float64)
        ata = a64.T @ a64
        aty = a64.T @ y64
        del a64, y64
        eye = np.eye(ata.shape[0], dtype=np.float64)
        eye[-1, -1] = 0.0  # do not shrink the intercept
        for alpha in COLD_Q8_ALPHAS:
            w_cand = np.linalg.solve(ata + alpha * eye, aty).astype(np.float32)
            sc = eval_cosine(xq, w_cand, held)
            if fit_1024 is None or sc > fit_1024:
                fit_1024 = sc
                best_alpha_q8 = alpha
        del ata, aty, eye

        # BroadCF nonlinear enhancement: [X_raw, ReLU(X_raw W_e + b_e), 1]
        w_enh, b_enh = _broadcf_basis(raw_q.shape[1])
        xb = _broadcf_features(raw_q, w_enh, b_enh)
        b64 = xb[train].astype(np.float64)
        y64 = y[train].astype(np.float64)
        btb = b64.T @ b64
        bty = b64.T @ y64
        del b64, y64
        eye_b = np.eye(btb.shape[0], dtype=np.float64)
        eye_b[-1, -1] = 0.0
        for alpha in BROADCF_ALPHAS:
            wb_cand = np.linalg.solve(btb + alpha * eye_b, bty).astype(np.float32)
            sc = eval_cosine(xb, wb_cand, held)
            if fit_broadcf is None or sc > fit_broadcf:
                fit_broadcf = sc
                best_alpha_broadcf = alpha
        del btb, bty, eye_b, xb
    del sample

    candidates = []
    if fit_128 is not None:
        candidates.append(("pca_128", fit_128, COLD_RIDGE))
    if fit_1024 is not None:
        candidates.append(("q8_1024", fit_1024, best_alpha_q8))
    if fit_broadcf is not None:
        candidates.append(("broadcf_q8", fit_broadcf, best_alpha_broadcf))
    mode, chosen_score, chosen_alpha = max(candidates, key=lambda c: c[1])
    NOTES["cold"] = {
        "learnt_from": n,
        "mode": mode,
        "alpha": chosen_alpha,
        "fit_128": round(fit_128, 3) if fit_128 is not None else None,
        "fit_1024": round(fit_1024, 3) if fit_1024 is not None else None,
        "fit_broadcf": round(fit_broadcf, 3) if fit_broadcf is not None else None,
        "broadcf_alpha": best_alpha_broadcf if fit_broadcf is not None else None,
        "broadcf_enh": BROADCF_ENH if fit_broadcf is not None else None,
        "held_out_fit": round(chosen_score, 3),
        "placed": 0,
    }
    if chosen_score < COLD_FIT:
        return

    use_q8 = mode in ("q8_1024", "broadcf_q8")
    use_broadcf = mode == "broadcf_q8"
    if use_broadcf:
        del x128, xq
        xb_full = _broadcf_features(raw_q, w_enh, b_enh)
        del raw_q
        xb64 = xb_full.astype(np.float64)
        y64 = y.astype(np.float64)
        ata_full = xb64.T @ xb64
        aty_full = xb64.T @ y64
        del xb_full, xb64, y64
        eye = np.eye(ata_full.shape[0], dtype=np.float64)
        eye[-1, -1] = 0.0
        weights = np.linalg.solve(ata_full + best_alpha_broadcf * eye, aty_full).astype(
            np.float32
        )
        del ata_full, aty_full, eye
        src_table = "title_plot_q8"
        select_cols = "p.idx, p.q, p.scale"
    elif use_q8:
        del x128, raw_q
        xq64 = xq.astype(np.float64)
        y64 = y.astype(np.float64)
        ata_full = xq64.T @ xq64
        aty_full = xq64.T @ y64
        del xq, xq64, y64
        eye = np.eye(ata_full.shape[0], dtype=np.float64)
        eye[-1, -1] = 0.0
        weights = np.linalg.solve(ata_full + best_alpha_q8 * eye, aty_full).astype(
            np.float32
        )
        del ata_full, aty_full, eye
        src_table = "title_plot_q8"
        select_cols = "p.idx, p.q, p.scale"
    else:
        del xq, raw_q
        x128_64 = x128.astype(np.float64)
        y64 = y.astype(np.float64)
        eye128 = np.eye(x128_64.shape[1], dtype=np.float64)
        eye128[-1, -1] = 0.0  # do not shrink the intercept (match fit_1024)
        weights = np.linalg.solve(
            x128_64.T @ x128_64 + COLD_RIDGE * eye128,
            x128_64.T @ y64,
        ).astype(np.float32)
        del x128, x128_64, y64, eye128
        src_table = "title_plot"
        select_cols = "p.idx, p.v"

    dims = y.shape[1]
    top = con.execute(f"SELECT coalesce(max(idx), -1) FROM {src_table}").fetchone()[0]
    placed = 0
    for low in range(0, top + 1, COLD_BLOCK):
        cold = con.execute(
            f"""
            SELECT {select_cols} FROM {src_table} p ANTI JOIN title_cw w USING (idx)
            WHERE p.idx >= ? AND p.idx < ?
            """,
            [low, low + COLD_BLOCK],
        ).fetchnumpy()
        if not len(cold["idx"]):
            continue
        if use_q8:
            a = _decode_q8(cold["q"], cold["scale"])
        else:
            a = np.stack(cold["v"]).astype(np.float32)
        if use_broadcf:
            feats = _broadcf_features(a, w_enh, b_enh)
        else:
            feats = np.hstack([a, np.ones((len(a), 1), dtype=np.float32)])
        guess = feats @ weights
        guess /= np.maximum(np.linalg.norm(guess, axis=1, keepdims=True), 1e-9)
        guess *= COLD_TRUST
        block = {
            "idx": cold["idx"].astype(np.int32),
            **{f"v{d}": guess[:, d].copy() for d in range(dims)},
        }
        con.register("cold_block", block)
        columns = ", ".join(f"v{d}" for d in range(dims))
        con.execute(
            f"INSERT INTO title_cw SELECT idx, [{columns}]::FLOAT[{dims}] FROM cold_block"
        )
        con.unregister("cold_block")
        placed += len(a)
    NOTES["cold"]["placed"] = placed


def _cowatch(con, path):
    """Every title's place by what it is watched alongside (integrations.cowatch_map), for those MovieLens lacks."""
    con.execute(f"CREATE TABLE title_cw (idx INTEGER, v FLOAT[{CW_DIMS}])")
    if not path or not os.path.exists(path):
        return
    con.execute(f"ATTACH {_quote(path)} AS cw (READ_ONLY)")
    try:
        con.execute(
            f"""
            INSERT INTO title_cw
            SELECT t.idx, w.v::FLOAT[{CW_DIMS}] FROM cw.cowatch w JOIN titles t USING (mkey)
            WHERE len(w.v) = {CW_DIMS}
            ORDER BY t.idx
            """,
        )
    finally:
        con.execute("DETACH cw")


def _movielens_quality(con):
    """Mix MovieLens' ratings into quality, on TMDB's scale.

    MovieLens' people rate a little lower than TMDB's; the gap is measured on
    the titles both know well and added. Its ratings count as at most
    ML_VOTES_MAX votes, so they inform and do not drown TMDB's and Trakt's.
    """
    shift, alike = con.execute(
        f"""
        SELECT avg(rating - ml_rating), count(*) FROM titles
        WHERE ml_votes >= {ML_ALIKE_VOTES} AND vote_count >= {ML_ALIKE_VOTES} AND rating > 0
        """,
    ).fetchone()
    if not con.execute("SELECT count(*) FROM titles WHERE ml_votes > 0").fetchone()[0]:
        return
    if alike < ML_ALIKE_TITLES:
        shift = 0.0  # too few to tell: taken as they are
    con.execute(
        f"""
        UPDATE titles SET quality = greatest(0.0, least(1.0,
            ((coalesce(rating, 0) * coalesce(vote_count, 0)
              + coalesce(trakt_rating, 0) * coalesce(trakt_votes, 0)
              + (ml_rating + $shift) * least(ml_votes, {ML_VOTES_MAX})
              + {PRIOR_RATING} * {PRIOR_VOTES})
             / (coalesce(vote_count, 0) + coalesce(trakt_votes, 0) + least(ml_votes, {ML_VOTES_MAX}) + {PRIOR_VOTES})
             - 5.0) / 3.5))
        WHERE coalesce(ml_votes, 0) > 0
        """,
        {"shift": shift},
    )


# A series people keep watching: Trakt's plays per watcher (episodes seen, rewatches
# counted) says it holds people, where its rating says only that they liked it. The
# binge-worthy series (Breaking Bad: some 50 episodes a watcher) gain on those few stay
# with (a few episodes a watcher), on top of the rating's quality.
STICK_WATCHERS = 200  # Trakt watchers a series needs before its plays say anything
STICK_TOP = 60  # plays a watcher that count as fully held
STICK_QUALITY = 0.08  # quality points from none held to fully held (half each way)


def _series_stick(con):
    con.execute(
        f"""
        UPDATE titles SET quality = greatest(0.0, least(1.0, quality + {STICK_QUALITY} * (
            least(1.0, ln(greatest(1.0, trakt_plays / trakt_watchers)) / ln({STICK_TOP})) - 0.5)))
        WHERE media_type = 'tv' AND coalesce(trakt_watchers, 0) >= {STICK_WATCHERS}
              AND coalesce(trakt_plays, 0) > 0
        """,
    )


LEXICAL_COMMON = 0.40
LEXICAL_BM25_K1 = 1.2
LEXICAL_BM25_B = 0.75
LEXICAL_PATTERN = "[a-z0-9æøåäöüéè]{3,}"


def _lexical(con):
    """Build sparse BM25 lexical tables ordered by (term, idx) for DuckDB 2.0 zonemap pruning."""
    stem = _stem_sql("tok")
    con.execute("CREATE TABLE title_lexical (idx INTEGER, term VARCHAR, tf FLOAT)")
    con.execute("CREATE TABLE lexical_idf (term VARCHAR, idf FLOAT)")
    total = con.execute("SELECT count(*) FROM titles").fetchone()[0]
    if not total:
        return
    con.execute("CREATE TABLE scratch.lex_occ (idx INTEGER, term VARCHAR, w DOUBLE)")
    # Titles (English, Danish, original): weight 3.0
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, 3.0
        FROM (
            SELECT idx, unnest(list_filter(
                regexp_extract_all(
                    lower(coalesce(title, '') || ' ' || coalesce(title_da, '') || ' ' || coalesce(original_title, '')),
                    '{LEXICAL_PATTERN}'
                ),
                lambda x: NOT list_contains($stop, x)
            )) AS tok
            FROM titles
        )
        """,
        {"stop": STOP},
    )
    # Keywords & MovieLens tags: weight 2.2
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, 2.2
        FROM (
            SELECT idx, unnest(list_filter(
                regexp_extract_all(
                    lower(array_to_string(coalesce(keywords[1:{KEYWORDS_KEPT}], []), ' ') || ' ' ||
                          array_to_string(coalesce(ml_tags, []), ' ')),
                    '{LEXICAL_PATTERN}'
                ),
                lambda x: NOT list_contains($stop, x)
            )) AS tok
            FROM titles
        )
        """,
        {"stop": STOP},
    )
    # Kept title_tags (key + tokens): weight 2.0
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, 2.0
        FROM (
            SELECT idx, unnest(list_filter(
                regexp_extract_all(lower(tag), '{LEXICAL_PATTERN}'),
                lambda x: NOT list_contains($stop, x)
            )) AS tok
            FROM title_tags WHERE keep
        )
        """,
        {"stop": STOP},
    )
    # Directors (2.2) & top-6 cast (1.6)
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, CASE WHEN role = 'd' THEN 2.2 ELSE 1.6 END
        FROM (
            SELECT idx, role, unnest(list_filter(
                regexp_extract_all(lower(coalesce(name, '')), '{LEXICAL_PATTERN}'),
                lambda x: NOT list_contains($stop, x)
            )) AS tok
            FROM title_people WHERE role = 'd' OR (role = 'c' AND pos <= {len(CAST_WEIGHTS)})
        )
        """,
        {"stop": STOP},
    )
    # Genres: weight 1.2
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, 1.2
        FROM (
            SELECT idx, unnest(list_filter(
                regexp_extract_all(
                    lower(array_to_string(coalesce(genres, []), ' ')),
                    '{LEXICAL_PATTERN}'
                ),
                lambda x: NOT list_contains($stop, x)
            )) AS tok
            FROM titles
        )
        """,
        {"stop": STOP},
    )
    # Overviews (English & Danish, first 60 tokens each): weight 1.0
    con.execute(
        f"""
        INSERT INTO scratch.lex_occ
        SELECT idx, {stem}, 1.0
        FROM (
            SELECT idx, unnest(list_filter(
                regexp_extract_all(lower(coalesce(overview, '')), '{LEXICAL_PATTERN}'),
                lambda x: NOT list_contains($stop, x)
            )[1:60]) AS tok
            FROM titles
            UNION ALL
            SELECT idx, unnest(list_filter(
                regexp_extract_all(lower(coalesce(overview_da, '')), '{LEXICAL_PATTERN}'),
                lambda x: NOT list_contains($stop, x)
            )[1:60]) AS tok
            FROM titles
        )
        """,
        {"stop": STOP},
    )
    con.execute(
        """
        CREATE TABLE scratch.lex_raw AS
        SELECT idx, term, sum(w) AS raw_tf
        FROM scratch.lex_occ
        WHERE length(term) >= 3
        GROUP BY idx, term
        """
    )
    con.execute("DROP TABLE scratch.lex_occ")
    max_df = max(2, int(total * LEXICAL_COMMON))
    con.execute(
        f"""
        INSERT INTO lexical_idf
        SELECT term, ln(1.0 + ({total} - df + 0.5) / (df + 0.5))::FLOAT AS idf
        FROM (
            SELECT term, count(*) AS df FROM scratch.lex_raw GROUP BY term
        )
        WHERE df >= 1 AND df <= {max_df}
        ORDER BY term
        """
    )
    con.execute(
        """
        CREATE TABLE scratch.lex_dl AS
        SELECT idx, sum(raw_tf) AS dl FROM scratch.lex_raw GROUP BY idx
        """
    )
    avgdl = con.execute("SELECT coalesce(avg(dl), 1.0) FROM scratch.lex_dl").fetchone()[
        0
    ]
    con.execute(
        f"""
        INSERT INTO title_lexical
        SELECT r.idx, r.term,
               ((r.raw_tf * ({LEXICAL_BM25_K1} + 1.0))
                / (r.raw_tf + {LEXICAL_BM25_K1} * (1.0 - {LEXICAL_BM25_B} + {LEXICAL_BM25_B} * d.dl / greatest({avgdl}, 1.0))))::FLOAT AS tf
        FROM scratch.lex_raw r
        JOIN lexical_idf i USING (term)
        JOIN scratch.lex_dl d USING (idx)
        ORDER BY r.term, r.idx
        """
    )
    con.execute("DROP TABLE scratch.lex_dl")
    con.execute("DROP TABLE scratch.lex_raw")


def _build(con, source, meta, scratch):
    chunks = sorted(
        name
        for name in os.listdir(source)
        if name.startswith("titles-") and name.endswith(".ndjson")
    )
    visible_file = _quote(os.path.join(source, "visible.ndjson"))
    columns = "{" + ", ".join(f"'{k}': '{v}'" for k, v in TITLE_COLUMNS.items()) + "}"
    suggest = SUGGEST_MIN_VOTES
    con.execute("SET preserve_insertion_order = false")
    # What is only needed while building goes in a file of its own, thrown away after
    con.execute(f"ATTACH {_quote(scratch)} AS scratch")
    stored = {
        k: v
        for k, v in TITLE_COLUMNS.items()
        if k not in ("original_language", "wanted", "recommends")
    }
    con.execute(
        "CREATE TABLE titles ("
        + ", ".join(f'"{k}" {v}' for k, v in stored.items())
        + ", language VARCHAR, mkey VARCHAR, in_model BOOLEAN, suggestable BOOLEAN, quality DOUBLE)",
    )
    con.execute(
        "CREATE TABLE title_people (idx INTEGER, role VARCHAR, pos INTEGER, person VARCHAR, name VARCHAR)"
    )
    con.execute(
        "CREATE TABLE title_brands (idx INTEGER, pos INTEGER, brand VARCHAR, name VARCHAR, logo VARCHAR, country VARCHAR)"
    )
    con.execute(
        "CREATE TABLE scratch.recommends (idx INTEGER, pos INTEGER, mkey VARCHAR)"
    )
    con.execute("CREATE TABLE scratch.parts (idx INTEGER, term VARCHAR, weight DOUBLE)")
    # A chunk at a time (the dump writes them in order, idx counting on), so
    # memory stays the same however big Silo gets
    for name in chunks:
        low = con.execute("SELECT count(*) FROM titles").fetchone()[0]
        con.execute(
            f"""
            INSERT INTO titles
            SELECT {", ".join(f'"{k}"' for k in stored)},
                   coalesce(original_language, '') AS language,
                   media_type || ':' || tmdb_id AS mkey,
                   (coalesce(image, '') <> '' AND coalesce(vote_count, 0) >= {MODEL_MIN_VOTES})
                       OR coalesce(wanted, false) AS in_model,
                   coalesce(image, '') <> '' AND coalesce(vote_count, 0) >=
                       CASE WHEN coalesce(original_language, '') IN {NORDIC_LANGUAGES}
                                 THEN CASE WHEN media_type = 'movie' THEN {NORDIC_MIN_VOTES["movie"]}
                                           ELSE {NORDIC_MIN_VOTES["tv"]} END
                            WHEN media_type = 'movie' THEN {suggest["movie"]} ELSE {suggest["tv"]} END AS suggestable,
                   -- TMDB's and Trakt's ratings together, each by its votes
                   CASE WHEN coalesce(rating, 0) = 0 AND coalesce(trakt_votes, 0) = 0 THEN 0.35
                        ELSE greatest(0.0, least(1.0,
                            ((coalesce(rating, 0) * coalesce(vote_count, 0)
                              + coalesce(trakt_rating, 0) * coalesce(trakt_votes, 0)
                              + {PRIOR_RATING} * {PRIOR_VOTES})
                             / (coalesce(vote_count, 0) + coalesce(trakt_votes, 0) + {PRIOR_VOTES}) - 5.0) / 3.5))
                   END AS quality
            FROM read_json({_quote(os.path.join(source, name))}, format = 'newline_delimited', columns = {columns})
            """,
        )
        high = con.execute("SELECT count(*) FROM titles").fetchone()[0]
        con.execute(
            f"""
            INSERT INTO title_people
            SELECT idx, 'd', generate_subscripts(directors, 1), unnest(directors)[1], unnest(directors)[2]
            FROM titles WHERE idx >= {low} AND idx < {high}
            UNION ALL
            SELECT idx, 'c', generate_subscripts("cast", 1), unnest("cast")[1], unnest("cast")[2]
            FROM titles WHERE idx >= {low} AND idx < {high}
            """,
        )
        con.execute(
            f"""
            INSERT INTO title_brands
            SELECT idx, generate_subscripts(brands, 1), unnest(brands)[1], unnest(brands)[2],
                   unnest(brands)[3], coalesce(unnest(brands)[4], '')
            FROM titles WHERE idx >= {low} AND idx < {high} AND len(coalesce(brands, [])) > 0
            """,
        )
        con.execute(
            f"""
            INSERT INTO scratch.recommends
            SELECT idx, generate_subscripts(recommends, 1), unnest(recommends)
            FROM read_json({_quote(os.path.join(source, name))}, format = 'newline_delimited',
                           columns = {{'idx': 'INTEGER', 'recommends': 'VARCHAR[]'}})
            WHERE len(recommends) > 0
            """,
        )
        con.execute(
            f"INSERT INTO scratch.parts {_parts_sql(low, high)}", {"stop": STOP}
        )
    _movielens_quality(con)
    _series_stick(con)
    con.execute(
        """
        CREATE TABLE title_genres AS
        WITH genre_map AS (SELECT unnest($names::VARCHAR[]) AS name, unnest($keys::VARCHAR[]) AS key)
        SELECT DISTINCT g.idx, m.key
        FROM (SELECT idx, unnest(genres) AS name FROM titles) g JOIN genre_map m USING (name)
        """,
        {
            "names": [n for n, _k in meta.get("genre_pairs") or meta["genres"].items()],
            "keys": [k for _n, k in meta.get("genre_pairs") or meta["genres"].items()],
        },
    )
    # Plots and tags first: a title's tags are parts of it too ("x:moerk").
    # Not the tags the model picked for titles nothing proposed them for: with
    # them in, even at 0.7 weight, the evaluation found 31 of 248 hidden titles
    # instead of 35. They still put titles on shelves and in filters.
    _plots(con, meta.get("plots"))
    _tags(con, meta.get("tags"), meta.get("tag_checks"), meta.get("tag_evidence"))
    _lexical(con)
    con.execute(
        f"""
        INSERT INTO scratch.parts
        SELECT idx, 'x:' || tag, CASE WHEN checked THEN {WEIGHTS["x"]} ELSE {WEIGHTS["x"] * UNCHECKED_TAG} END
        FROM title_tags WHERE keep AND NOT picked AND tag <> 'jul'
        """,
    )
    total = con.execute("SELECT count(*) FROM titles WHERE in_model").fetchone()[0]
    con.execute(
        f"""
        CREATE TABLE terms AS
        SELECT (row_number() OVER (ORDER BY term) - 1)::INTEGER AS term_id, term,
               ln(({total} + 1) / (df + 1)) + 1 AS rarity
        FROM (
            SELECT p.term, count(*) AS df FROM scratch.parts p JOIN titles t USING (idx)
            WHERE t.in_model GROUP BY p.term
        )
        WHERE df >= 2 AND df <= {total * COMMON}
        """,
    )
    # Every title gets a vector (also those left out of the model, so a
    # title page can still find what is like it); m marks the model's own
    con.execute(
        """
        CREATE TABLE scratch.weighted AS
        SELECT p.idx, t.term_id, p.weight * t.rarity AS value FROM scratch.parts p JOIN terms t USING (term)
        """,
    )
    con.execute(
        f"""
        CREATE TABLE title_vectors AS
        SELECT idx, count(*)::INTEGER AS parts, sqrt(least(1.0, count(*) / {RICH_PARTS})) AS damp,
               sqrt(sum(value * value)) AS norm
        FROM scratch.weighted GROUP BY idx
        """,
    )
    con.execute(
        """
        CREATE TABLE vec AS
        SELECT w.idx, w.term_id, (w.value / v.norm)::FLOAT AS value, t.in_model AS m
        FROM scratch.weighted w JOIN title_vectors v USING (idx) JOIN titles t USING (idx)
        """,
    )
    # One user at a time: all of them at once (well over a million rows with
    # a handful of users) does not fit the build's memory
    con.execute(
        f"""
        CREATE TABLE scratch.seen_by AS
        SELECT u, c FROM read_json({visible_file}, format = 'newline_delimited',
                                   columns = {{'u': 'INTEGER', 'c': 'VARCHAR'}})
        """,
    )
    con.execute("CREATE TABLE visible (user_id INTEGER, idx INTEGER)")
    for (user_id,) in con.execute(
        "SELECT DISTINCT u FROM scratch.seen_by ORDER BY u"
    ).fetchall():
        con.execute(
            """
            INSERT INTO visible
            SELECT DISTINCT v.u, t.idx FROM scratch.seen_by v JOIN titles t ON t.content_id = v.c
            WHERE v.u = ? ORDER BY t.idx
            """,
            [user_id],
        )
    # TMDB's "people who liked this also liked": src -> dst, best first.
    # A slice of titles at a time: all of them at once won't fit in memory.
    con.execute("CREATE TABLE links (src INTEGER, dst INTEGER, pos INTEGER)")
    top = con.execute(
        "SELECT coalesce(max(idx), -1) FROM scratch.recommends"
    ).fetchone()[0]
    for low in range(0, top + 1, LINKS_SLICE):
        con.execute(
            f"""
            INSERT INTO links
            SELECT r.idx, d.idx, min(r.pos)::INTEGER
            FROM scratch.recommends r JOIN titles d ON d.mkey = r.mkey
            WHERE r.idx >= ? AND r.idx < ? AND d.idx <> r.idx AND r.pos <= {LINKS_KEPT}
            GROUP BY r.idx, d.idx
            ORDER BY r.idx, 3
            """,
            [low, low + LINKS_SLICE],
        )
    _neighbours(con, meta.get("neighbours"))
    _movielens_vectors(con, meta.get("ml_vectors"))
    _cowatch(con, meta.get("cowatch"))
    try:
        _cold_cowatch(con)
    except Exception as error:  # noqa: BLE001 - the map without them still works
        NOTES["cold"] = {"failed": str(error)[:200]}
    _watched_next(con, meta.get("next"))
    # Pages look titles up one at a time by these
    con.execute("CREATE UNIQUE INDEX titles_content_id ON titles (content_id)")
    con.execute("CREATE INDEX titles_mkey ON titles (mkey)")
    con.execute("DETACH scratch")


if __name__ == "__main__":
    result = build(sys.argv[1], sys.argv[2], *(int(a) for a in sys.argv[3:5]))
    sys.stdout.write(json.dumps(result) + "\n")
