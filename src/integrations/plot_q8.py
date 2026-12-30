"""Shared full-dim (1024-dim) int8-quantized bge-m3 plot vector helper.

All runtime consumers (mood search, taste_model, discover SCORES_SQL,
discover_more interest clusters, and Title-page live neighbour fallback) share
a single memoized in-process copy on the active catalog Store (~143 MB for
123,945 titles: int8 q + packed uint8 sign bits + float32 scales).

Every function returns None (or empty) gracefully when ``c.title_plot_q8`` is
absent or empty, so callers fall back seamlessly to legacy PCA-128 ``title_plot``.
"""

from functools import lru_cache

_HAMMING_BLOCK = 32_768
_SCORE_BLOCK = 8_192
_ABTT_K = 10
_ABTT_MIN_ROWS = 64
_ABTT_MIN_DIMS = 16
_ABTT_SAMPLE_MAX = 16_384
_ABTT_COV_BLOCK = 4_096


@lru_cache(maxsize=1)
def popcount_table():
    """Cached uint16[256] popcount LUT for fast vectorized Hamming distance."""
    import numpy as np

    return np.array([i.bit_count() for i in range(256)], dtype=np.uint16)


def load(store):
    """Load and memoize (idxs, scales, q, bits) from c.title_plot_q8, or None."""
    if store is None:
        return None
    import numpy as np

    def make():
        if not store.has_table("title_plot_q8"):
            return None
        found = store.rows(
            "SELECT idx, scale, q, bits FROM c.title_plot_q8 ORDER BY idx"
        )
        if not found:
            return None
        idxs = np.array([row[0] for row in found], dtype=np.int32)
        scales = np.array([row[1] for row in found], dtype=np.float32)
        q = np.stack([np.frombuffer(row[2], dtype=np.int8) for row in found])
        bits = np.stack([np.frombuffer(row[3], dtype=np.uint8) for row in found])
        return idxs, scales, q, bits

    return store.memo("plot_q8", make)


def unit_scales(store):
    """Memoized float32[N] mapping int8 rows to exact L2 unit-norm vectors.

    Symmetric int8 quantization + scale leaves small norm drift; multiplying
    ``q[i].astype(float32) * unit_scales[i]`` gives exact unit norm (or zero
    for degenerate zero rows), preserving the sign of ``scales[i]``.
    """
    pack = load(store)
    if pack is None:
        return None
    import numpy as np

    def make():
        _idxs, scales, q, _bits = pack
        n = len(scales)
        us = np.zeros(n, dtype=np.float32)
        for s in range(0, n, _SCORE_BLOCK):
            e = min(s + _SCORE_BLOCK, n)
            qf = q[s:e].astype(np.float32)
            norms = np.linalg.norm(qf, axis=1)
            sc = scales[s:e]
            valid = (norms > 1e-12) & (np.abs(sc) > 0.0) & np.isfinite(sc)
            sign = np.where(sc < 0.0, -1.0, 1.0).astype(np.float32)
            us[s:e] = np.where(valid, sign / np.where(valid, norms, 1.0), 0.0).astype(
                np.float32
            )
        return us

    return store.memo("plot_q8_unit_scales", make)


def abtt_model(store, k=_ABTT_K):
    """Memoized global mean-centering + ABTT (drop top k PCs) model, or None.

    Returns None when the matrix is too small or degenerate (e.g. unit tests),
    so callers seamlessly fall back to exact L2-renormalized raw cosines.
    """
    pack = load(store)
    if pack is None:
        return None
    us = unit_scales(store)
    if us is None:
        return None
    import numpy as np

    def make():
        _idxs, _scales, q, _bits = pack
        n, d = q.shape
        if n < _ABTT_MIN_ROWS or d < _ABTT_MIN_DIMS:
            return None
        sample_n = min(n, _ABTT_SAMPLE_MAX)
        if sample_n < n:
            sample_idx = np.linspace(0, n - 1, sample_n, dtype=np.int64)
        else:
            sample_idx = np.arange(n, dtype=np.int64)
        sample_u = q[sample_idx].astype(np.float32) * us[sample_idx, None]
        mean = sample_u.mean(axis=0, dtype=np.float64).astype(np.float32)
        if not np.all(np.isfinite(mean)):
            return None
        k_eff = min(int(k), max(1, min(d - 1, sample_n // 20)))
        if k_eff <= 0:
            return None
        cov = np.zeros((d, d), dtype=np.float64)
        for s in range(0, sample_n, _ABTT_COV_BLOCK):
            e = min(s + _ABTT_COV_BLOCK, sample_n)
            chunk = (sample_u[s:e] - mean).astype(np.float64)
            cov += chunk.T @ chunk
        cov /= max(1, sample_n)
        try:
            _eigvals, eigvecs = np.linalg.eigh(cov)
        except np.linalg.LinAlgError:
            return None
        components = eigvecs[:, -k_eff:][:, ::-1].T.astype(np.float32)
        if not np.all(np.isfinite(components)):
            return None

        row_norms = np.empty(n, dtype=np.float32)
        abtt_bits = np.empty((n, d // 8), dtype=np.uint8) if (d % 8 == 0) else None
        for s in range(0, n, _SCORE_BLOCK):
            e = min(s + _SCORE_BLOCK, n)
            xu = q[s:e].astype(np.float32) * us[s:e, None]
            xc = xu - mean
            proj = xc @ components.T
            xc_sq = np.einsum("ij,ij->i", xc, xc)
            proj_sq = np.einsum("ij,ij->i", proj, proj)
            rn = np.sqrt(np.maximum(0.0, xc_sq - proj_sq)).astype(np.float32)
            row_norms[s:e] = np.where(us[s:e] != 0.0, rn, 0.0)
            if abtt_bits is not None:
                x_abtt = xc - proj @ components
                abtt_bits[s:e] = np.packbits(
                    (x_abtt >= 0.0).astype(np.uint8), axis=1, bitorder="big"
                )
        if float(np.median(row_norms)) < 1e-4:
            return None
        return {
            "mean": mean,
            "components": components,
            "row_norms": row_norms,
            "abtt_bits": abtt_bits,
            "k": k_eff,
        }

    return store.memo(f"plot_q8_abtt_{int(k)}", make)


def _normalize_vec(vec):
    import numpy as np

    v = np.asarray(vec, dtype=np.float32)
    if v.ndim != 1 or not np.all(np.isfinite(v)):
        return None
    norm = float(np.linalg.norm(v))
    if norm <= 1e-6 or not np.isfinite(norm):
        return None
    return v / norm


def _transform_vec(vec, abtt, *, pre_centered=False):
    import numpy as np

    v = _normalize_vec(vec)
    if v is None:
        return None
    if abtt is not None:
        if not pre_centered:
            v = v - abtt["mean"]
        comp = abtt["components"]
        v = v - (v @ comp.T) @ comp
        norm = float(np.linalg.norm(v))
        if norm <= 1e-6 or not np.isfinite(norm):
            return None
        v = (v / norm).astype(np.float32)
    return v


def _transform_matrix(mat, expected_dim, abtt, *, pre_centered=False):
    """Normalize (and optionally center + ABTT-project) rows of ``mat``.

    Returns ``(unit_rows: float32[M, D], valid_orig_idxs: int64[M])`` or
    ``(None, empty)`` on shape mismatch.
    """
    import numpy as np

    arr = np.asarray(mat, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] != expected_dim:
        return None, np.empty(0, dtype=np.int64)
    if len(arr) == 0:
        return np.empty((0, expected_dim), dtype=np.float32), np.empty(
            0, dtype=np.int64
        )
    finite = np.all(np.isfinite(arr), axis=1)
    norms = np.linalg.norm(arr, axis=1)
    valid_mask = finite & (norms > 1e-6)
    if not np.any(valid_mask):
        return np.empty((0, expected_dim), dtype=np.float32), np.empty(
            0, dtype=np.int64
        )
    valid_idx = np.flatnonzero(valid_mask)
    work = arr[valid_idx] / norms[valid_idx, None]
    if abtt is not None:
        if not pre_centered:
            work = work - abtt["mean"][None, :]
        comp = abtt["components"]
        work = work - (work @ comp.T) @ comp
        p_norms = np.linalg.norm(work, axis=1)
        keep = np.isfinite(p_norms) & (p_norms > 1e-6)
        if not np.any(keep):
            return np.empty((0, expected_dim), dtype=np.float32), np.empty(
                0, dtype=np.int64
            )
        valid_idx = valid_idx[keep]
        work = work[keep] / p_norms[keep, None]
    return work.astype(np.float32), valid_idx


def index_map(store):
    """Dense int32 lookup array mapping catalog idx -> row position in pack (-1 if absent)."""
    pack = load(store)
    if pack is None:
        return None
    import numpy as np

    def make():
        idxs = pack[0]
        top = int(idxs.max()) + 1
        pos_map = np.full(top, -1, dtype=np.int32)
        pos_map[idxs] = np.arange(len(idxs), dtype=np.int32)
        return pos_map

    return store.memo("plot_q8_pos", make)


def available(store):
    """Whether the active catalog Store has full-dim q8 plot vectors."""
    return load(store) is not None


def dims(store):
    """Vector dimensionality (typically 1024), or 0 when unavailable."""
    pack = load(store)
    return int(pack[2].shape[1]) if pack is not None else 0


def dequantize_pos(pack, pos):
    """Unit-normalized float32 vector for row position ``pos`` in ``pack``."""
    import numpy as np

    vec = pack[2][pos].astype(np.float32) * pack[1][pos]
    norm = float(np.linalg.norm(vec))
    if norm > 1e-6 and np.isfinite(norm):
        vec /= norm
    else:
        vec = np.zeros_like(vec)
    return vec


def vectors_for_ids(store, content_ids, *, centered=True):
    """{content_id: unit-norm float32[D]} dequantized (and ABTT-centered) from title_plot_q8."""
    import numpy as np

    pack = load(store)
    pos_map = index_map(store)
    us = unit_scales(store)
    ids = sorted(set(content_ids))
    if pack is None or pos_map is None or us is None or not ids:
        return {}
    rows = store.rows(
        "SELECT content_id, idx FROM c.titles "
        "WHERE content_id IN (SELECT unnest(strs($ids)))",
        {"ids": ids},
    )
    if not rows:
        return {}
    abtt = abtt_model(store) if centered else None
    _idxs_q, _scales, q, _bits = pack
    top = len(pos_map)
    out = {}
    for cid, idx in rows:
        i = int(idx)
        if 0 <= i < top:
            pos = int(pos_map[i])
            if pos >= 0:
                if us[pos] == 0.0:
                    continue
                vec = q[pos].astype(np.float32) * us[pos]
                if abtt is not None:
                    vec = vec - abtt["mean"]
                    comp = abtt["components"]
                    vec = vec - (vec @ comp.T) @ comp
                    norm = float(np.linalg.norm(vec))
                    if norm <= 1e-6 or not np.isfinite(norm):
                        continue
                    vec = (vec / norm).astype(np.float32)
                out[cid] = vec
    return out


def nearest_by_vector(
    store,
    q_vec,
    limit=1500,
    rescore=3000,
    exclude_idx=None,
    allowed_idxs=None,
    *,
    pre_centered=False,
):
    """Two-stage retrieval: binary Hamming prefilter -> exact int8 dot-product rescore.

    Uses cached global mean-centering + ABTT-10 when the matrix is large enough,
    falling back seamlessly to exact L2-renormalized raw cosines for tiny stores.
    Returns ordered list of (idx, sim) best-first with deterministic idx tie-break,
    or None when title_plot_q8 is absent or vector dimensionality does not match.
    """
    import numpy as np

    pack = load(store)
    us = unit_scales(store)
    if pack is None or us is None:
        return None
    idxs, _scales, q, bits = pack
    raw_in = np.asarray(q_vec, dtype=np.float32)
    if raw_in.ndim != 1 or q.shape[1] != len(raw_in):
        return None
    abtt = abtt_model(store)
    qv = _transform_vec(raw_in, abtt, pre_centered=pre_centered)
    if qv is None:
        return []
    use_bits = (
        abtt["abtt_bits"]
        if (abtt is not None and abtt.get("abtt_bits") is not None)
        else bits
    )

    if allowed_idxs is not None:
        pos_map = index_map(store)
        top = len(pos_map)
        allowed = np.asarray(allowed_idxs, dtype=np.int64)
        allowed = allowed[(allowed >= 0) & (allowed < top)]
        pool = pos_map[allowed]
        pool = pool[pool >= 0]
        if exclude_idx is not None:
            pool = pool[idxs[pool] != int(exclude_idx)]
        if len(pool) == 0:
            return []
    else:
        pool = None

    if pool is None:
        total = len(idxs)
        if exclude_idx is not None:
            pos_map = index_map(store)
            ex = int(exclude_idx)
            ex_pos = int(pos_map[ex]) if 0 <= ex < len(pos_map) else -1
        else:
            ex_pos = -1

        if total > rescore:
            q_bits = np.packbits((qv >= 0).astype(np.uint8), bitorder="big")
            lut = popcount_table()
            dists = np.empty(total, dtype=np.uint16)
            for s in range(0, total, _HAMMING_BLOCK):
                e = min(s + _HAMMING_BLOCK, total)
                dists[s:e] = lut[np.bitwise_xor(use_bits[s:e], q_bits[None, :])].sum(
                    axis=1
                )
            if ex_pos >= 0:
                dists[ex_pos] = 65535
            take_pool = min(rescore, total - (1 if ex_pos >= 0 else 0))
            if take_pool <= 0:
                return []
            cand = np.argpartition(dists, take_pool)[:take_pool]
        else:
            cand = np.arange(total, dtype=np.int32)
            if ex_pos >= 0:
                cand = cand[cand != ex_pos]
    elif len(pool) > rescore:
        q_bits = np.packbits((qv >= 0).astype(np.uint8), bitorder="big")
        lut = popcount_table()
        dists = np.empty(len(pool), dtype=np.uint16)
        for s in range(0, len(pool), _HAMMING_BLOCK):
            e = min(s + _HAMMING_BLOCK, len(pool))
            dists[s:e] = lut[np.bitwise_xor(use_bits[pool[s:e]], q_bits[None, :])].sum(
                axis=1
            )
        pick = np.argpartition(dists, rescore)[:rescore]
        cand = pool[pick]
    else:
        cand = pool

    if len(cand) == 0:
        return []
    raw_dot = (q[cand].astype(np.float32) @ qv) * us[cand]
    if abtt is not None:
        mu_dot = float(abtt["mean"] @ qv)
        rn = abtt["row_norms"][cand]
        valid = rn > 1e-6
        scores = np.where(
            valid, (raw_dot - mu_dot) / np.where(valid, rn, 1.0), 0.0
        ).astype(np.float32)
    else:
        scores = raw_dot.astype(np.float32)
    take = min(limit, len(cand))
    if take <= 0:
        return []
    order = np.lexsort((idxs[cand], -scores))[:take]
    return [(int(idxs[cand[i]]), float(scores[i])) for i in order]


def nearest_by_idx(store, src_idx, limit=40, rescore=3000, allowed_idxs=None):
    """Nearest titles by full-dim plot similarity to catalog ``src_idx``."""
    import numpy as np

    pack = load(store)
    pos_map = index_map(store)
    if pack is None or pos_map is None:
        return None
    i = int(src_idx)
    if not (0 <= i < len(pos_map)):
        return None
    pos = int(pos_map[i])
    if pos < 0:
        return None
    qv = dequantize_pos(pack, pos)
    if float(np.linalg.norm(qv)) <= 1e-6:
        return []
    return nearest_by_vector(
        store,
        qv,
        limit=limit,
        rescore=max(rescore, limit * 4),
        exclude_idx=i,
        allowed_idxs=allowed_idxs,
        pre_centered=False,
    )


def score_centroids(
    store, pos_list, neg_list=(), block=_SCORE_BLOCK, *, pre_centered=True
):
    """Score every plot against positive/negative taste centroids (discover.SCORES_SQL).

    Matches the SQL formula identically:
        raw = max(pos_sim) - 0.5 * max(0, max(neg_sim))
        plot = clamp((raw - mean(raw)) / (max(raw) - mean(raw)), -1, 1)

    Returns (idxs: int32[N], plot: float32[N]), or None when unavailable or
    centroid dimensions do not match. Degenerate/zero centroids or zero
    variance yield aligned zero scores rather than empty arrays or NaN.
    """
    import numpy as np

    pack = load(store)
    us = unit_scales(store)
    if pack is None or us is None or not pos_list:
        return None
    idxs, _scales, q, _bits = pack
    d = q.shape[1]
    n = len(idxs)
    abtt = abtt_model(store)
    pos_mat, pos_valid = _transform_matrix(pos_list, d, abtt, pre_centered=pre_centered)
    if pos_mat is None:
        return None
    if len(pos_valid) == 0:
        return idxs.copy(), np.zeros(n, dtype=np.float32)
    neg_mat = None
    if neg_list:
        cand_neg, neg_valid = _transform_matrix(
            neg_list, d, abtt, pre_centered=pre_centered
        )
        if cand_neg is not None and len(neg_valid):
            neg_mat = cand_neg

    pos_mu = (abtt["mean"] @ pos_mat.T) if abtt is not None else None
    neg_mu = (
        (abtt["mean"] @ neg_mat.T)
        if (abtt is not None and neg_mat is not None)
        else None
    )
    raw = np.empty(n, dtype=np.float32)
    for s in range(0, n, block):
        e = min(s + block, n)
        qf = q[s:e].astype(np.float32)
        sb = us[s:e, None]
        p_dots = (qf @ pos_mat.T) * sb
        if abtt is not None:
            rn = abtt["row_norms"][s:e]
            valid = rn > 1e-6
            inv_rn = np.where(valid, 1.0 / np.where(valid, rn, 1.0), 0.0)[:, None]
            p_sim = ((p_dots - pos_mu[None, :]) * inv_rn).max(axis=1)
        else:
            p_sim = p_dots.max(axis=1)
        if neg_mat is not None:
            n_dots = (qf @ neg_mat.T) * sb
            if abtt is not None:
                n_sim = ((n_dots - neg_mu[None, :]) * inv_rn).max(axis=1)
            else:
                n_sim = n_dots.max(axis=1)
            raw[s:e] = p_sim - 0.5 * np.maximum(0.0, n_sim)
        else:
            raw[s:e] = p_sim

    mean = float(np.mean(raw))
    denom = float(np.max(raw)) - mean
    if denom <= 0.0 or not np.isfinite(denom):
        return idxs.copy(), np.zeros(n, dtype=np.float32)
    plot = np.clip((raw - mean) / denom, -1.0, 1.0).astype(np.float32)
    return idxs, plot


def score_single(store, centre, block=_SCORE_BLOCK, *, pre_centered=True):
    """Exact cosine similarities against one centroid for all titles in title_plot_q8.

    Returns (idxs: int32[N], sims: float32[N]), or None when unavailable or
    dimensions do not match.
    """
    scored = score_many(store, [centre], block=block, pre_centered=pre_centered)
    if scored is None:
        return None
    idxs, sims = scored
    return idxs, sims[:, 0].copy()


def score_many(store, centres, block=_SCORE_BLOCK, *, pre_centered=True):
    """Exact cosine similarities against K centroids in a single matrix-multiply pass.

    Returns (idxs: int32[N], sims: float32[N, K]), or None when unavailable or
    dimensions do not match.
    """
    import numpy as np

    pack = load(store)
    us = unit_scales(store)
    if pack is None or us is None or not centres:
        return None
    idxs, _scales, q, _bits = pack
    d = q.shape[1]
    n = len(idxs)
    k = len(centres)
    arr = np.asarray(centres, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[1] != d:
        return None
    abtt = abtt_model(store)
    mat, valid_cols = _transform_matrix(arr, d, abtt, pre_centered=pre_centered)
    if mat is None:
        return None
    sims = np.zeros((n, k), dtype=np.float32)
    if len(valid_cols) == 0:
        return idxs.copy(), sims
    mu_dots = (abtt["mean"] @ mat.T) if abtt is not None else None
    for s in range(0, n, block):
        e = min(s + block, n)
        dots = (q[s:e].astype(np.float32) @ mat.T) * us[s:e, None]
        if abtt is not None:
            rn = abtt["row_norms"][s:e]
            valid = rn > 1e-6
            inv_rn = np.where(valid, 1.0 / np.where(valid, rn, 1.0), 0.0)[:, None]
            vals = (dots - mu_dots[None, :]) * inv_rn
        else:
            vals = dots
        sims[s:e, valid_cols] = vals.astype(np.float32)
    return idxs, sims
