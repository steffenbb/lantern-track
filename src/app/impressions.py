"""What Opdag has shown a user without them opening it, and which kinds of
rows they open from, so rows do not keep offering the same titles and the
rows that work for someone move up.

Only cards that were on the screen count (the page reports them as they
come into view, at most once per rotation of the rows, see
discover_more.IMPRESSION_HOURS). Showings fade: one counts half after
FADE_DAYS, so a title shown a lot a month ago is offered afresh. Opening a
title's page clears it and counts for the row it was opened from.
"""

import contextlib
import random
import threading
import time

from django.core.cache import cache

_LOCK_MAP_GUARD = threading.Lock()
_LOCAL_LOCKS = {}


@contextlib.contextmanager
def _cache_lock(key):
    """Best-effort atomic lock across threads and workers for cache RMW."""
    with _LOCK_MAP_GUARD:
        local = _LOCAL_LOCKS.get(key)
        if local is None:
            local = threading.Lock()
            _LOCAL_LOCKS[key] = local
    lock_key = f"{key}:lock"
    with local:
        acquired = False
        for attempt in range(20):
            if cache.add(lock_key, "1", timeout=3):
                acquired = True
                break
            time.sleep(min(0.05, 0.005 * (attempt + 1)))
        try:
            yield
        finally:
            if acquired:
                cache.delete(lock_key)


KEEP_DAYS = 21
FADE_DAYS = 5  # a showing counts half after this long
FREE_SHOWINGS = 3  # shown this often (faded), nothing happens yet
POINTS_PER_SHOWING = 3  # then it drops this much per showing …
MOST_POINTS = 15  # … up to this
MOST_KEPT = 800

# Rows Opdag may move up or down; the rest keep their place
LEARNED_ROWS = (
    "new-for-you",
    "themes",
    "rated",
    "two",
    "friends",
    "kort",
    "klassikere",
    "gems",
    "boble",
    "popular",
)
# The apps' rows count by their kind as "app:<kind>" ("app:because"): the apps'
# pages move a kind up or down by them (integrations.app_api.app_learned_points)
APP_ROW_PREFIX = "app:"
ROW_FADE_DAYS = 30
ROWS_SECONDS = 120 * 24 * 60 * 60
PRIOR_OPENED = 1.0  # every row starts as if opened once in twenty showings
PRIOR_SHOWN = 20.0
EXPLORE = 0.35
PAGE_ORDER = 0.01


def _key(user):
    return f"opdag-shown-{user.id}"


def _rows_key(user):
    return f"opdag-rows-{user.id}"


def _load(user):
    found = cache.get(_key(user))
    return found if isinstance(found, dict) else {}


def _faded(value, when, now, days):
    return value * 0.5 ** (max(0.0, now - when) / (days * 86400))


def record(user, content_ids, slot, row=None):
    """Count titles that came into view in this rotation slot (once per slot)."""
    ids = [c for c in dict.fromkeys(content_ids) if c]
    if not ids:
        return
    key = _key(user)
    with _cache_lock(key):
        shown = _load(user)
        now = time.time()
        new = 0
        for cid in ids:
            count, last_slot, when = shown.get(cid, (0.0, "", now))
            if last_slot == slot:
                continue
            shown[cid] = (_faded(count, when, now, FADE_DAYS) + 1, slot, now)
            new += 1
        if len(shown) > MOST_KEPT:
            shown = dict(
                sorted(shown.items(), key=lambda kv: kv[1][2], reverse=True)[:MOST_KEPT]
            )
        cache.set(key, shown, KEEP_DAYS * 24 * 60 * 60)
    if row and new:
        _count_row(user, row, shown=new)


def opened(user, content_id, row=None):
    """The user opened the title: it starts afresh, and its row did its job."""
    key = _key(user)
    with _cache_lock(key):
        shown = _load(user)
        if content_id in shown:
            del shown[content_id]
            cache.set(key, shown, KEEP_DAYS * 24 * 60 * 60)
    silo_key = _silo_key(user)
    with _cache_lock(silo_key):
        silo = cache.get(silo_key)
        if isinstance(silo, dict) and content_id in silo:
            del silo[content_id]
            cache.set(silo_key, silo, KEEP_DAYS * 24 * 60 * 60)
    if row:
        _count_row(user, row, opened=1)


def _silo_key(user):
    return f"silo-shown-{user.id}"


# Passing a title over says something only when the user chose from those rows: one who
# started something from them lately (picked_from_rows) passed the rest over; one who
# only watches what they search for may never have looked. Then a showing counts this much.
CHOOSING_DAYS = 3
NOT_CHOOSING_WEIGHT = 0.34


def _choosing_key(user):
    return f"silo-row-picked-{user.id}"


def picked_from_rows(user):
    """The user started a title from one of their Silo rows: they choose from them."""
    cache.set(_choosing_key(user), time.time(), CHOOSING_DAYS * 24 * 60 * 60)


def choosing(user):
    """Whether the user started something from their Silo rows in the last CHOOSING_DAYS."""
    return cache.get(_choosing_key(user)) is not None


def record_silo(user, content_ids):
    """Titles on the first screen of a Silo row while the user watches there: once a day each.

    Seen titles leave the rows, so one that stays shown day after day is
    one the user passes over; it counts like an Opdag card that was not opened
    (in full when the user chose something else from the rows lately, see choosing).
    """
    ids = [c for c in dict.fromkeys(content_ids) if c]
    if not ids:
        return
    weight = 1.0 if choosing(user) else NOT_CHOOSING_WEIGHT
    silo_key = _silo_key(user)
    with _cache_lock(silo_key):
        shown = cache.get(silo_key)
        shown = shown if isinstance(shown, dict) else {}
        now = time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        for cid in ids:
            count, last_day, when = shown.get(cid, (0.0, "", now))
            if last_day != day:
                shown[cid] = (_faded(count, when, now, FADE_DAYS) + weight, day, now)
        if len(shown) > MOST_KEPT:
            shown = dict(
                sorted(shown.items(), key=lambda kv: kv[1][2], reverse=True)[:MOST_KEPT]
            )
        cache.set(silo_key, shown, KEEP_DAYS * 24 * 60 * 60)


def penalties(user):
    """{content id: match points to take off} for titles shown often, never opened.

    Showings in Opdag and on Silo's first screen count together.
    """
    now = time.time()
    cutoff = now - KEEP_DAYS * 24 * 60 * 60
    silo = cache.get(_silo_key(user))
    counts = {}
    for store in (_load(user), silo if isinstance(silo, dict) else {}):
        for cid, (count, _slot, when) in store.items():
            if when >= cutoff:
                counts[cid] = counts.get(cid, 0.0) + _faded(count, when, now, FADE_DAYS)
    return {
        cid: min(MOST_POINTS, round(POINTS_PER_SHOWING * (count - FREE_SHOWINGS), 1))
        for cid, count in counts.items()
        if count > FREE_SHOWINGS
    }


def reorder(user, found):
    """[(title, match)] sorted by match less the penalty, keeping the shown match."""
    tired = penalties(user)
    if not tired:
        return found
    return sorted(
        found, key=lambda f: (f[1] or 0) - tired.get(f[0].content_id, 0), reverse=True
    )


# Which rows work for this user ------------------------------------------------------------


def _count_row(user, row, shown=0, opened=0):
    if row not in LEARNED_ROWS and not row.startswith(APP_ROW_PREFIX):
        return
    rkey = _rows_key(user)
    with _cache_lock(rkey):
        rows = cache.get(rkey) or {}
        now = time.time()
        s, o, when = rows.get(row, (0.0, 0.0, now))
        rows[row] = (
            _faded(s, when, now, ROW_FADE_DAYS) + shown,
            _faded(o, when, now, ROW_FADE_DAYS) + opened,
            now,
        )
        cache.set(rkey, rows, ROWS_SECONDS)


def row_stats(user):
    """{row: (shown, opened)} faded to now, for the rows Opdag learns about."""
    now = time.time()
    return {
        row: (_faded(s, when, now, ROW_FADE_DAYS), _faded(o, when, now, ROW_FADE_DAYS))
        for row, (s, o, when) in (cache.get(_rows_key(user)) or {}).items()
    }


POOLED_ROWS_KEY = "opdag-rows-pooled"
POOLED_ROWS_SECONDS = 60 * 60
POOLED_ENOUGH = 40  # showings over all users before a row's pooled rate is used


def pooled_row_rates():
    """{row: share of showings opened from, over all users} (kept an hour), for rows shown enough."""
    found = cache.get(POOLED_ROWS_KEY)
    if found is not None:
        return found
    from django.contrib.auth import get_user_model

    user_ids = list(
        get_user_model().objects.filter(is_active=True).values_list("id", flat=True)
    )
    keys = [_rows_key(SimpleUser(user_id)) for user_id in user_ids]
    stored_all = cache.get_many(keys) if keys else {}
    now = time.time()
    totals = {}
    for stored in stored_all.values():
        if not stored:
            continue
        for row, (s_raw, o_raw, when) in stored.items():
            shown = _faded(s_raw, when, now, ROW_FADE_DAYS)
            opened = _faded(o_raw, when, now, ROW_FADE_DAYS)
            s, o = totals.get(row, (0.0, 0.0))
            totals[row] = (s + shown, o + min(opened, shown))
    found = {row: o / s for row, (s, o) in totals.items() if s >= POOLED_ENOUGH}
    cache.set(POOLED_ROWS_KEY, found, POOLED_ROWS_SECONDS)
    return found


class SimpleUser:
    """Just an id, for reading a user's stored counts."""

    def __init__(self, user_id):
        self.id = user_id


def row_order(user, slot):
    """{row: position} for the rows Opdag learns about, best first.

    Each row's chance of being opened from is drawn from what is known of
    it (a damped Thompson sample): a row that works rises, a row seldom
    opened from sinks but still gets a turn now and then. The draw holds for the rotation slot, so
    the page does not reshuffle on every load.
    """
    stats = row_stats(user)
    pooled = pooled_row_rates()
    rng = random.Random(f"{user.id}-{slot}-rows")
    draws = {}
    for position, row in enumerate(LEARNED_ROWS):
        shown, opened = stats.get(row, (0.0, 0.0))
        # The prior: how often everyone opens from this row, as PRIOR_SHOWN showings
        prior = min(0.95, max(0.01, pooled.get(row, PRIOR_OPENED / PRIOR_SHOWN)))
        alpha = PRIOR_SHOWN * prior + opened
        beta = PRIOR_SHOWN * (1 - prior) + max(0.0, shown - opened)
        mean = alpha / (alpha + beta)
        # A damped draw: mostly what is known, a little chance; the page's
        # own order counts until a row's numbers say otherwise
        draws[row] = (
            mean
            + EXPLORE * (rng.betavariate(alpha, beta) - mean)
            - position * PAGE_ORDER
        )
    ordered = sorted(LEARNED_ROWS, key=lambda r: -draws[r])
    return {row: number for number, row in enumerate(ordered)}


# A row's first screen, turned every hour -------------------------------------------------

FRESH_HEAD = 3  # the row's best few stay where they are (until passed over too often)
FRESH_SCREEN = 10  # what a TV shows of a row before the user scrolls
FRESH_POOL = 24  # the rest of the first screen is drawn from this many
FRESH_POINTS = 60  # a row's first title is this many match points ahead of its last


def freshen(user, row, ids, slot):
    """A row's titles with its first screen turned for this hour.

    ids: best first, as the row's own order has them. Titles shown often
    without being opened (in Opdag or on Silo's first screen, penalties())
    move down as if that many places worse; then the best FRESH_HEAD keep the
    lead and the rest of the first screen is a draw from the next FRESH_POOL,
    the better placed the likelier, so the row stays about what it is about
    but does not show the same ten titles all day. Below the first screen,
    the row's own order.
    """
    ids = list(dict.fromkeys(i for i in ids if i))
    if len(ids) <= FRESH_HEAD + 1:
        return ids
    tired = penalties(user)
    step = FRESH_POINTS / max(1, len(ids) - 1)
    placed = sorted(
        ((cid, 100 - n * step - tired.get(cid, 0)) for n, cid in enumerate(ids)),
        key=lambda e: e[1],
        reverse=True,
    )
    order = [cid for cid, _p in placed]
    head, pool = order[:FRESH_HEAD], order[FRESH_HEAD : FRESH_HEAD + FRESH_POOL]
    rng = random.Random(f"{user.id}|{row}|{slot}")
    weights = [1 / (1 + n / 4) for n in range(len(pool))]
    drawn = []
    while pool and len(head) + len(drawn) < FRESH_SCREEN:
        n = rng.choices(range(len(pool)), weights=weights, k=1)[0]
        drawn.append(pool.pop(n))
        weights.pop(n)
    first = head + drawn
    return first + [cid for cid in order if cid not in set(first)]


# GenPage-style constrained whole-page sequence optimizer ----------------------------------

PROTECTED_STYLES = frozenset(
    {"top10", "because", "spotlight", "mood", "studio", "logo", "people", "trailers"}
)


def _row_item_ids(row, visible_k):
    items = row.get("items") or ()
    return {
        str(c.get("id"))
        for c in items[:visible_k]
        if isinstance(c, dict) and c.get("id")
    }


def _row_entities(row):
    out = set()
    seed = row.get("seed")
    if isinstance(seed, dict) and seed.get("id"):
        out.add(("seed", str(seed["id"])))
    person = row.get("person")
    if isinstance(person, dict) and person.get("id"):
        out.add(("person", str(person["id"])))
    reason = row.get("reason")
    if isinstance(reason, dict) and reason.get("key"):
        out.add(("reason", str(reason["key"])))
    return out


def optimize_page_sequence(
    rows,
    user=None,  # noqa: ARG001
    *,
    pinned_kinds=(),
    pinned_head=1,
    visible_k=10,
):
    """Order rows greedily for visual cadence, low overlap, and entity diversity.

    Never drops a row (preserving all user ``custom_list`` rows). Enforces:
    - No two adjacent identical non-``poster`` styles (using pigeonhole urgency
      lookahead so repeated ``landscape`` rows spread early; only downgrades an
      unavoidable excess generic ``landscape`` row to ``poster`` as a last resort).
    - At most 2 consecutive ``poster`` rows when an alternative exists.
    - Lower cross-row top-``visible_k`` Jaccard overlap across the preceding 3 rows.
    - Entity / seed / person / reason-key / kind separation across adjacent rows.
    """
    rows = list(rows)
    if len(rows) < 2:
        return rows

    if pinned_kinds:
        pinned_set = set(pinned_kinds)
        head = []
        pool = []
        still_head = True
        for row in rows:
            if still_head and row.get("kind") in pinned_set:
                head.append(row)
            else:
                still_head = False
                pool.append(row)
        if not head and pinned_head > 0:
            head, pool = rows[:pinned_head], rows[pinned_head:]
    else:
        split = max(0, min(pinned_head, len(rows)))
        head, pool = rows[:split], rows[split:]

    placed = list(head)
    placed_ids = [_row_item_ids(r, visible_k) for r in placed]
    placed_ents = [_row_entities(r) for r in placed]
    remaining = [
        (idx, row, _row_item_ids(row, visible_k), _row_entities(row))
        for idx, row in enumerate(pool)
    ]
    total_pool = max(len(remaining), 1)

    while remaining:
        rem_len = len(remaining)
        style_counts = {}
        for _idx, r, _ids, _ents in remaining:
            st = r.get("style") or "poster"
            if st != "poster":
                style_counts[st] = style_counts.get(st, 0) + 1

        prev = placed[-1] if placed else None
        prev_style = (prev.get("style") or "poster") if prev else None
        prev_kind = prev.get("kind") if prev else None
        prev_is_poster = prev_style == "poster"
        prev2_is_poster = (
            len(placed) >= 2 and (placed[-2].get("style") or "poster") == "poster"
        )
        poster_run_full = prev_is_poster and prev2_is_poster

        # Pigeonhole guard: if a non-poster style takes >= ceil(rem_len/2) slots,
        # schedule it whenever it is allowed so it never piles up at the tail.
        urgent_threshold = (rem_len + 1) // 2
        best_pos = 0
        best_score = None
        for pos, (orig_idx, cand, cand_ids, cand_ents) in enumerate(remaining):
            st = cand.get("style") or "poster"
            score = 1.0 - 0.35 * (orig_idx / total_pool)

            if prev_style is not None:
                if st == prev_style and st != "poster":
                    score -= 1000.0
                elif st != "poster" and style_counts.get(st, 0) >= urgent_threshold:
                    score += 500.0
                if st == "poster" and poster_run_full:
                    score -= 3.5
                elif st not in ("poster", "landscape") and prev_style not in (
                    "poster",
                    "landscape",
                ):
                    score -= 2.0

            if cand_ids:
                for dist in range(1, min(3, len(placed_ids)) + 1):
                    other = placed_ids[-dist]
                    if other:
                        union = len(cand_ids | other)
                        if union:
                            score -= 3.0 * (len(cand_ids & other) / union) / dist

            if prev is not None:
                if cand_ents and placed_ents[-1] and (cand_ents & placed_ents[-1]):
                    score -= 3.5
                if cand.get("kind") == prev_kind and prev_kind is not None:
                    score -= 3.5 if prev_kind != "custom_list" else 1.0
                if (
                    len(placed_ents) >= 2
                    and cand_ents
                    and (cand_ents & placed_ents[-2])
                ):
                    score -= 1.25

            if best_score is None or score > best_score:
                best_score = score
                best_pos = pos

        _orig_idx, chosen, chosen_ids, chosen_ents = remaining.pop(best_pos)
        placed.append(chosen)
        placed_ids.append(chosen_ids)
        placed_ents.append(chosen_ents)

    # Final safety pass: if mathematically impossible to separate all landscape rows,
    # downgrade only excess generic landscape rows to poster (never protected styles).
    result = []
    for row in placed:
        if result:
            prev_st = result[-1].get("style") or "poster"
            cur_st = row.get("style") or "poster"
            if (
                cur_st == prev_st
                and cur_st == "landscape"
                and row.get("kind") not in PROTECTED_STYLES
            ):
                row = {**row, "style": "poster"}
        result.append(row)
    return result
