"""Keep the heavy background jobs from running the server out of memory.

The server is shared: Silo and its helpers live on it too. On 18 Dec the site
and Silo stalled twice (03:41 and 04:14 Danish time) when a catalog build, plot
vectors, plot neighbours and the hourly rows all started at once, and memory
ran out for the whole machine. A heavy job now starts only when the server has
room for it, and the builders (which each take a gigabyte or two) run one at a
time; a job that has to wait is sent again a few minutes later.
"""

import functools
import json
import logging
import os
import socket
import threading
import time

from celery import current_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

# Free memory (MemAvailable, the whole server) a heavy job needs before it starts.
# Builders take up to ~2 GB; the reading jobs open the catalog (~1 GB at most)
BUILD_FREE_MB = 1800
READ_FREE_MB = 1000
BUILD_LOCK_KEY = "memory-guard-build"
BUILD_LOCK_SECONDS = 5 * 60  # short lease renewed by heartbeat; dead PIDs reclaimed immediately
HEARTBEAT_SECONDS = 60
QUEUE_KEY = "memory-guard-builders-waiting"  # {task name: when it first had to wait}
QUEUE_STALE = 2 * 60 * 60  # a waiter not seen again for this long gave up
READ_SLOTS = 2  # heavy reading jobs (rows, Opdag, catalog news) side by side
READ_KEY = "memory-guard-read-{}"
RETRY_SECONDS = 4 * 60
MAX_TRIES = 15  # about an hour of waiting before the run is skipped
TRY_ARG = "_memory_try"

_LUA_RECLAIM = """
local cur = redis.call('GET', KEYS[1])
if not cur then
    return redis.call('SET', KEYS[1], ARGV[3], 'EX', tonumber(ARGV[4]), 'NX') and 1 or 0
end
local ok, data = pcall(cjson.decode, cur)
if ok and type(data) == 'table' then
    if tonumber(data.pid) == tonumber(ARGV[1]) and tonumber(data.ts) == tonumber(ARGV[2]) then
        redis.call('SET', KEYS[1], ARGV[3], 'EX', tonumber(ARGV[4]))
        return 1
    end
    return 0
end
if ARGV[5] ~= '' and cur == ARGV[5] then
    redis.call('SET', KEYS[1], ARGV[3], 'EX', tonumber(ARGV[4]))
    return 1
end
return 0
"""

_LUA_RENEW = """
local cur = redis.call('GET', KEYS[1])
if not cur then return 0 end
local ok, data = pcall(cjson.decode, cur)
if ok and type(data) == 'table' then
    if tonumber(data.pid) == tonumber(ARGV[1]) and tonumber(data.ts) == tonumber(ARGV[2]) then
        redis.call('SET', KEYS[1], ARGV[3], 'EX', tonumber(ARGV[4]))
        return 1
    end
end
return 0
"""

_LUA_RELEASE = """
local cur = redis.call('GET', KEYS[1])
if not cur then return 0 end
local ok, data = pcall(cjson.decode, cur)
if ok and type(data) == 'table' then
    if tonumber(data.pid) == tonumber(ARGV[1]) and tonumber(data.ts) == tonumber(ARGV[2]) then
        return redis.call('DEL', KEYS[1])
    end
end
return 0
"""


def _redis_client():
    """Return the underlying redis-py client when using django-redis, else None."""
    client = getattr(cache, "client", None)
    get_client = getattr(client, "get_client", None)
    if callable(get_client):
        try:
            raw = get_client(write=True)
        except TypeError:
            raw = get_client()
        if callable(getattr(raw, "eval", None)):
            return raw
    return None


def _read_lock(key):
    """Read a lock value and its raw Redis bytes (if available).

    Returns ``(decoded_value, raw_bytes)``. Decodes raw JSON locks written by
    this module as well as legacy/test entries stored via ``cache.set``.
    """
    client = _redis_client()
    if client is not None:
        rkey = cache.make_key(key)
        raw = client.get(rkey)
        if raw is None:
            return None, None
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError, UnicodeDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            return parsed, raw
        return cache.get(key), raw
    return cache.get(key), None


def _acquire_lock(key, token):
    """Acquire ``key`` exclusively for ``token``."""
    client = _redis_client()
    if client is not None:
        rkey = cache.make_key(key)
        return bool(
            client.set(rkey, json.dumps(token), nx=True, ex=BUILD_LOCK_SECONDS)
        )
    return cache.add(key, token, BUILD_LOCK_SECONDS)


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{int(pid)}/stat", encoding="ascii") as handle:
            return handle.read().split(") ")[-1][:1] != "Z"
    except OSError:
        return True


def _lock_token(name):
    return {
        "task": name,
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "ts": time.time(),
    }


def _lock_holder(value):
    if isinstance(value, dict):
        return value.get("task") or "unknown"
    return value


def _try_reclaim_stale(key, token):
    """Reclaim a lock held by a dead process on this same host (e.g. OOM/SIGKILL)."""
    current, raw = _read_lock(key)
    if not isinstance(current, dict):
        return False
    pid = current.get("pid")
    host = current.get("host")
    if host != socket.gethostname() or not pid or _pid_alive(pid):
        return False
    logger.warning(
        "Memory guard: reclaiming stale lock %s from dead pid %s (%s)",
        key,
        pid,
        current.get("task"),
    )
    client = _redis_client()
    if client is not None:
        rkey = cache.make_key(key)
        return bool(
            client.eval(
                _LUA_RECLAIM,
                1,
                rkey,
                str(pid),
                repr(current.get("ts")),
                json.dumps(token),
                str(BUILD_LOCK_SECONDS),
                raw if raw is not None else b"",
            )
        )
    # Non-Redis fallback (e.g. LocMemCache in tests)
    latest = cache.get(key)
    if (
        not isinstance(latest, dict)
        or latest.get("pid") != pid
        or latest.get("ts") != current.get("ts")
    ):
        return False
    cache.delete(key)
    return cache.add(key, token, BUILD_LOCK_SECONDS)


def _renew_lock(key, token):
    """Extend the lease only while ``token`` still holds the lock."""
    client = _redis_client()
    if client is not None:
        rkey = cache.make_key(key)
        return bool(
            client.eval(
                _LUA_RENEW,
                1,
                rkey,
                str(token["pid"]),
                repr(token["ts"]),
                json.dumps(token),
                str(BUILD_LOCK_SECONDS),
            )
        )
    current = cache.get(key)
    if (
        not isinstance(current, dict)
        or current.get("pid") != token["pid"]
        or current.get("ts") != token["ts"]
    ):
        return False
    cache.set(key, token, BUILD_LOCK_SECONDS)
    return True


def _start_heartbeat(key, token):
    stop = threading.Event()

    def beat():
        while not stop.wait(HEARTBEAT_SECONDS):
            if not _renew_lock(key, token):
                return

    thread = threading.Thread(target=beat, name=f"memguard-{key}", daemon=True)
    thread.start()
    return stop


def _release_lock(key, token):
    client = _redis_client()
    if client is not None:
        rkey = cache.make_key(key)
        client.eval(_LUA_RELEASE, 1, rkey, str(token["pid"]), repr(token["ts"]))
        return
    current = cache.get(key)
    if (
        isinstance(current, dict)
        and current.get("pid") == token["pid"]
        and current.get("ts") == token["ts"]
    ):
        cache.delete(key)


def available_mb():
    """Memory the server can still give out, in MB (None when it cannot be read)."""
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _send_again(args, kwargs, tries, reason):
    task = current_task
    name = getattr(task, "name", "?")
    if (
        task is None
        or not getattr(task, "request", None)
        or task.request.called_directly
    ):
        logger.info("Memory guard: %s skipped (%s)", name, reason)
        return {"skipped": reason}
    if tries >= MAX_TRIES:
        logger.warning(
            "Memory guard: %s skipped after %d tries (%s)", name, tries, reason
        )
        return {"skipped": reason, "tries": tries}
    task.apply_async(
        args=args, kwargs={**kwargs, TRY_ARG: tries + 1}, countdown=RETRY_SECONDS
    )
    logger.info("Memory guard: %s waits %d s (%s)", name, RETRY_SECONDS, reason)
    return {"waiting": reason, "try": tries + 1}


def _waiting():
    now = time.time()
    return {
        name: (first, seen)
        for name, (first, seen) in (cache.get(QUEUE_KEY) or {}).items()
        if now - seen < QUEUE_STALE
    }


def _turn(name):
    """Whether this builder may take the slot: none that has waited longer is still waiting.

    The catalog file is asked for again after every change, so without turns it
    took the slot back each time it came free and the other builders (plot
    neighbours, co-watch map, MovieLens, evaluation) waited until they gave up.
    """
    waiting = _waiting()
    mine = waiting.get(name, (time.time(), 0))[0]
    return not any(
        first < mine for other, (first, _seen) in waiting.items() if other != name
    )


def _wait_in_line(name):
    waiting = _waiting()
    first = waiting.get(name, (time.time(), 0))[0]
    waiting[name] = (first, time.time())
    cache.set(QUEUE_KEY, waiting, QUEUE_STALE)


def _leave_line(name):
    waiting = _waiting()
    if waiting.pop(name, None) is not None:
        cache.set(QUEUE_KEY, waiting, QUEUE_STALE)


def release_all():
    """Free every slot (at worker start: the jobs that held them were cut off)."""
    cache.delete_many(
        [
            BUILD_LOCK_KEY,
            QUEUE_KEY,
            *(READ_KEY.format(slot) for slot in range(READ_SLOTS)),
        ]
    )


def heavy(build=False, need=None):
    """Run the task only when the server has memory for it.

    build=True: one builder at a time as well (catalog file, plot vectors,
    plot neighbours, co-watch map, MovieLens, evaluation). need: free MB to ask
    for instead.
    """

    def wrap(func):
        @functools.wraps(func)
        def guarded(*args, **kwargs):
            tries = int(kwargs.pop(TRY_ARG, 0) or 0)
            want = need or (BUILD_FREE_MB if build else READ_FREE_MB)
            free = available_mb()
            if free is not None and free < want:
                return _send_again(args, kwargs, tries, f"{free} MB free, needs {want}")
            name = getattr(current_task, "name", None) or func.__name__
            token = _lock_token(name)
            if build:
                key = BUILD_LOCK_KEY
                if not _turn(name):
                    _wait_in_line(name)
                    return _send_again(
                        args, kwargs, tries, "another builder has waited longer"
                    )
                if not _acquire_lock(key, token) and not _try_reclaim_stale(
                    key, token
                ):
                    _wait_in_line(name)
                    holder, _ = _read_lock(key)
                    return _send_again(
                        args,
                        kwargs,
                        tries,
                        f"{_lock_holder(holder)} is building",
                    )
                _leave_line(name)
            else:
                key = next(
                    (
                        READ_KEY.format(slot)
                        for slot in range(READ_SLOTS)
                        if _acquire_lock(READ_KEY.format(slot), token)
                        or _try_reclaim_stale(READ_KEY.format(slot), token)
                    ),
                    None,
                )
                if key is None:
                    return _send_again(
                        args, kwargs, tries, f"{READ_SLOTS} heavy jobs running"
                    )
            stop = _start_heartbeat(key, token)
            try:
                return func(*args, **kwargs)
            finally:
                stop.set()
                _release_lock(key, token)

        return guarded

    return wrap
