"""Each title's nearest titles by plot, worked out once a night.

Usage: plot_neighbours.py PLOTS OUT [KEEP]

- PLOTS: the plot vectors file (integrations.plot_build: plots_q8(content_id, scale, q, bits)
  preferred, falling back to legacy plots(content_id, v));
- OUT: the file to write, table neighbours(content_id, other_id, a);
- KEEP: how many neighbours each title keeps (default 100).

Title pages ("Mere af denne slags", discover.ALIKE_SQL) then read a short
ready list instead of comparing the title with every plot on each visit.

With full-dim int8-quantized ``plots_q8``, vectors stay int8 in memory (~187 MB
for 183k titles) and exact cosine similarities are computed via symmetric
upper-triangle float32 BLAS tiles (BLOCK x BLOCK): half the FLOPs and ~366 MB
total steady memory. Prints one JSON line.
"""

import json
import os
import sys
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

import duckdb
import numpy as np

BLOCK = 512
Q8_BLOCK = 2048
KEEP = 100
FLUSH_TILES = 16


def _merge_top(cur_idx, cur_val, cand_idx, cand_val, keep, *, sort=True):
    """Merge new (cand_idx, cand_val) candidates into running top-``keep`` rows."""
    if isinstance(cand_idx, list):
        all_idx = np.hstack([cur_idx, *cand_idx])
        all_val = np.hstack([cur_val, *cand_val])
    else:
        all_idx = np.hstack([cur_idx, cand_idx])
        all_val = np.hstack([cur_val, cand_val])
    if all_val.shape[1] > keep:
        pick = np.argpartition(-all_val, keep, axis=1)[:, :keep]
        new_val = np.take_along_axis(all_val, pick, axis=1)
        new_idx = np.take_along_axis(all_idx, pick, axis=1)
    else:
        new_val = all_val
        new_idx = all_idx
    if not sort:
        return new_idx, new_val
    order = np.argsort(-new_val, axis=1)
    return (
        np.take_along_axis(new_idx, order, axis=1),
        np.take_along_axis(new_val, order, axis=1),
    )


def _row_top(scores, col_offset, keep):
    """Top-``keep`` (or all columns when smaller) indices and values per row."""
    width = scores.shape[1]
    k = min(keep, width)
    if k < width:
        local = np.argpartition(-scores, k, axis=1)[:, :k]
        picked = np.take_along_axis(scores, local, axis=1)
    else:
        local = np.broadcast_to(np.arange(width, dtype=np.int32), scores.shape).copy()
        picked = scores
    return (local + col_offset).astype(np.int32), picked


def _neighbours_q8(q, scales, keep):
    """Exact symmetric top-``keep`` cosine neighbours from int8-quantized vectors."""
    n = len(scales)
    keep = min(keep, n - 1)
    near = np.zeros((n, keep), dtype=np.int32)
    alike = np.full((n, keep), -2.0, dtype=np.float32)

    for i in range(0, n, Q8_BLOCK):
        i_end = min(i + Q8_BLOCK, n)
        bi = q[i:i_end].astype(np.float32) * scales[i:i_end, None]
        # Diagonal tile: symmetric with itself, skip self-matches.
        diag = bi @ bi.T
        for row in range(i_end - i):
            diag[row, row] = -2.0
        ci, cv = _row_top(diag, i, keep)
        # Accumulate block i candidates across upper-triangle tiles and flush in batches
        # without running argsort inside the tile loop.
        row_idx_acc = [ci]
        row_val_acc = [cv]
        # Upper-triangle tiles: update both block i (rows) and block j (cols).
        for j in range(i_end, n, Q8_BLOCK):
            j_end = min(j + Q8_BLOCK, n)
            bj = q[j:j_end].astype(np.float32) * scales[j:j_end, None]
            tile = bi @ bj.T
            ci, cv = _row_top(tile, j, keep)
            row_idx_acc.append(ci)
            row_val_acc.append(cv)
            if len(row_idx_acc) >= FLUSH_TILES:
                near[i:i_end], alike[i:i_end] = _merge_top(
                    near[i:i_end],
                    alike[i:i_end],
                    row_idx_acc,
                    row_val_acc,
                    keep,
                    sort=False,
                )
                row_idx_acc.clear()
                row_val_acc.clear()
            cj, cvj = _row_top(tile.T, i, keep)
            near[j:j_end], alike[j:j_end] = _merge_top(
                near[j:j_end], alike[j:j_end], cj, cvj, keep, sort=False
            )
        if row_idx_acc:
            near[i:i_end], alike[i:i_end] = _merge_top(
                near[i:i_end],
                alike[i:i_end],
                row_idx_acc,
                row_val_acc,
                keep,
                sort=False,
            )
    # Sort every row's final top-keep neighbours once at the end.
    order = np.argsort(-alike, axis=1)
    near = np.take_along_axis(near, order, axis=1)
    alike = np.take_along_axis(alike, order, axis=1)
    return near, alike, keep


def _neighbours_legacy(vectors, keep):
    """Exact top-``keep`` cosine neighbours from float32 PCA-128 vectors."""
    n = len(vectors)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-6)
    keep = min(keep, n - 1)
    near = np.empty((n, keep), dtype=np.int32)
    alike = np.empty((n, keep), dtype=np.float32)
    for start in range(0, n, BLOCK):
        scores = vectors[start : start + BLOCK] @ vectors.T
        for row in range(scores.shape[0]):
            scores[row, start + row] = -2.0  # not itself
        top = np.argpartition(-scores, keep, axis=1)[:, :keep]
        picked = np.take_along_axis(scores, top, axis=1)
        order = np.argsort(-picked, axis=1)
        near[start : start + BLOCK] = np.take_along_axis(top, order, axis=1)
        alike[start : start + BLOCK] = np.take_along_axis(picked, order, axis=1)
    return near, alike, keep


def run(plots, out, keep=KEEP):
    started = time.time()
    con = duckdb.connect(
        plots, read_only=True, config={"memory_limit": "512MB", "threads": 1}
    )
    try:
        tables = {
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main'"
            ).fetchall()
        }
        use_q8 = False
        if "plots_q8" in tables:
            q_count = con.execute("SELECT count(*) FROM plots_q8").fetchone()[0]
            use_q8 = q_count > 0
        if use_q8:
            rows = con.execute(
                "SELECT content_id, scale, q FROM plots_q8 ORDER BY content_id"
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT content_id, v FROM plots ORDER BY content_id"
            ).fetchall()
    finally:
        con.close()
    ids = [r[0] for r in rows]
    if len(ids) < 2:
        return {
            "titles": len(ids),
            "mode": "q8_full_dim" if use_q8 else "pca_128",
            "seconds": 0,
        }
    if use_q8:
        scales = np.array([r[1] for r in rows], dtype=np.float32)
        q = np.stack([np.frombuffer(r[2], dtype=np.int8) for r in rows])
        del rows
        # Normalize scales in blocks so peak temp stays small (~64 MB) while
        # bi @ bj.T equals true unit-norm cosine similarity.
        norms = np.empty(len(scales), dtype=np.float32)
        for s in range(0, len(scales), 16_384):
            e = min(s + 16_384, len(scales))
            norms[s:e] = np.linalg.norm(q[s:e].astype(np.float32), axis=1)
        eff_scales = np.where(
            norms > 1e-6, 1.0 / np.maximum(norms, 1e-6), scales
        ).astype(np.float32)
        near, alike, keep = _neighbours_q8(q, eff_scales, keep)
        del q, eff_scales, scales
    else:
        vectors = np.asarray([r[1] for r in rows], dtype=np.float32)
        del rows
        near, alike, keep = _neighbours_legacy(vectors, keep)
        del vectors
    partial = f"{out}.part"
    if os.path.exists(partial):
        os.remove(partial)
    target = duckdb.connect(partial, config={"memory_limit": "512MB", "threads": 1})
    try:
        target.execute(
            "CREATE TABLE neighbours (content_id VARCHAR, other_id VARCHAR, a FLOAT)"
        )
        names = np.asarray(ids, dtype=object)
        for start in range(0, len(ids), 20_000):
            stop = min(start + 20_000, len(ids))
            block = {
                "content_id": np.repeat(names[start:stop], keep),
                "other_id": names[near[start:stop].ravel()],
                "a": alike[start:stop].ravel(),
            }
            target.register("block", block)
            target.execute(
                "INSERT INTO neighbours SELECT content_id, other_id, a FROM block"
            )
            target.unregister("block")
    finally:
        target.close()
    os.replace(partial, out)
    return {
        "titles": len(ids),
        "keep": keep,
        "mode": "q8_full_dim" if use_q8 else "pca_128",
        "seconds": round(time.time() - started, 1),
    }


if __name__ == "__main__":
    found = run(
        sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else KEEP
    )
    print(json.dumps(found))  # noqa: T201
