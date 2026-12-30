from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase

from integrations import memory_guard


class MemoryGuardTests(SimpleTestCase):
    def setUp(self):
        memory_guard.release_all()

    def tearDown(self):
        memory_guard.release_all()

    def test_a_heavy_job_waits_while_the_server_is_short_of_memory(self):
        ran = []
        job = memory_guard.heavy()(lambda: ran.append(1) or "done")
        with mock.patch.object(memory_guard, "available_mb", return_value=600):
            self.assertIn("skipped", job())
        self.assertEqual(ran, [])
        with mock.patch.object(memory_guard, "available_mb", return_value=4000):
            self.assertEqual(job(), "done")
        self.assertEqual(ran, [1])

    def test_builders_run_one_at_a_time_and_let_go_after(self):
        inner = memory_guard.heavy(build=True)(lambda: "inner")
        outer = memory_guard.heavy(build=True)(inner)
        with mock.patch.object(memory_guard, "available_mb", return_value=4000):
            self.assertIn("skipped", outer())  # the inner build finds the lock held
            self.assertEqual(inner(), "inner")  # and it is free again afterwards
        self.assertIsNone(cache.get(memory_guard.BUILD_LOCK_KEY))

    def test_a_builder_that_waited_longer_goes_first(self):
        ran = []
        with (
            mock.patch.object(memory_guard, "available_mb", return_value=4000),
            mock.patch.object(memory_guard, "current_task", None),
        ):
            cache.set(memory_guard.BUILD_LOCK_KEY, "busy")
            memory_guard._wait_in_line("plot neighbours")
            cache.delete(memory_guard.BUILD_LOCK_KEY)
            catalog = memory_guard.heavy(build=True)(lambda: ran.append("catalog"))
            self.assertIn(
                "skipped", catalog()
            )  # the slot is free, but it is not its turn
            memory_guard._leave_line("plot neighbours")
            catalog()
        self.assertEqual(ran, ["catalog"])

    def test_only_two_reading_jobs_at_once(self):
        third = memory_guard.heavy()(lambda: "third")
        second = memory_guard.heavy()(third)
        first = memory_guard.heavy()(second)
        with mock.patch.object(memory_guard, "available_mb", return_value=4000):
            self.assertIn("skipped", first())
            self.assertEqual(third(), "third")

    def test_the_server_memory_reads(self):
        self.assertTrue(
            memory_guard.available_mb() is None or memory_guard.available_mb() > 0
        )

    def test_dead_pid_lock_is_reclaimed(self):
        import socket

        stale = {
            "task": "old-builder",
            "pid": 999999,
            "host": socket.gethostname(),
            "ts": 1.0,
        }
        cache.set(memory_guard.BUILD_LOCK_KEY, stale, memory_guard.BUILD_LOCK_SECONDS)
        job = memory_guard.heavy(build=True)(lambda: "recovered")
        with (
            mock.patch.object(memory_guard, "available_mb", return_value=4000),
            mock.patch.object(memory_guard, "_pid_alive", return_value=False),
        ):
            self.assertEqual(job(), "recovered")
        self.assertIsNone(cache.get(memory_guard.BUILD_LOCK_KEY))

    def test_heartbeat_does_not_recreate_expired_lock(self):
        token = {"task": "builder", "pid": 123, "host": "h", "ts": 10.5}
        # Redis Lua path
        self.assertFalse(memory_guard._renew_lock(memory_guard.BUILD_LOCK_KEY, token))
        holder, _ = memory_guard._read_lock(memory_guard.BUILD_LOCK_KEY)
        self.assertIsNone(holder)
        # LocMemCache fallback path
        with mock.patch.object(memory_guard, "_redis_client", return_value=None):
            self.assertFalse(
                memory_guard._renew_lock(memory_guard.BUILD_LOCK_KEY, token)
            )
            self.assertIsNone(cache.get(memory_guard.BUILD_LOCK_KEY))

    def test_heartbeat_renews_owned_lock_and_stops_when_replaced(self):
        mine = {"task": "mine", "pid": 111, "host": "h", "ts": 100.25}
        other = {"task": "other", "pid": 222, "host": "h", "ts": 200.75}
        self.assertTrue(memory_guard._acquire_lock(memory_guard.BUILD_LOCK_KEY, mine))
        self.assertTrue(memory_guard._renew_lock(memory_guard.BUILD_LOCK_KEY, mine))
        # Replace with another owner's lock
        cache.delete(memory_guard.BUILD_LOCK_KEY)
        self.assertTrue(memory_guard._acquire_lock(memory_guard.BUILD_LOCK_KEY, other))
        self.assertFalse(memory_guard._renew_lock(memory_guard.BUILD_LOCK_KEY, mine))
        holder, _ = memory_guard._read_lock(memory_guard.BUILD_LOCK_KEY)
        self.assertEqual(holder["pid"], 222)

    def test_release_does_not_delete_another_owners_lock(self):
        mine = {"task": "mine", "pid": 111, "host": "h", "ts": 100.25}
        other = {"task": "other", "pid": 222, "host": "h", "ts": 200.75}
        self.assertTrue(memory_guard._acquire_lock(memory_guard.BUILD_LOCK_KEY, other))
        memory_guard._release_lock(memory_guard.BUILD_LOCK_KEY, mine)
        holder, _ = memory_guard._read_lock(memory_guard.BUILD_LOCK_KEY)
        self.assertEqual(holder["pid"], 222)
        # Fallback path
        cache.set(memory_guard.BUILD_LOCK_KEY, other, memory_guard.BUILD_LOCK_SECONDS)
        with mock.patch.object(memory_guard, "_redis_client", return_value=None):
            memory_guard._release_lock(memory_guard.BUILD_LOCK_KEY, mine)
            self.assertEqual(cache.get(memory_guard.BUILD_LOCK_KEY)["pid"], 222)

    def test_reclaim_cas_does_not_overwrite_newly_acquired_lock(self):
        import socket

        stale = {
            "task": "dead",
            "pid": 999999,
            "host": socket.gethostname(),
            "ts": 1.0,
        }
        winner = {
            "task": "winner",
            "pid": 222,
            "host": socket.gethostname(),
            "ts": 2.0,
        }
        loser = {
            "task": "loser",
            "pid": 333,
            "host": socket.gethostname(),
            "ts": 3.0,
        }
        # First acquire dead lock, then simulate winner replacing it before loser's Lua eval runs
        self.assertTrue(memory_guard._acquire_lock(memory_guard.BUILD_LOCK_KEY, stale))
        orig_read = memory_guard._read_lock

        def race_read(key):
            val, raw = orig_read(key)
            # Simulate winner acquiring between loser's read and loser's CAS eval
            cache.delete(key)
            memory_guard._acquire_lock(key, winner)
            return val, raw

        with (
            mock.patch.object(memory_guard, "_pid_alive", return_value=False),
            mock.patch.object(memory_guard, "_read_lock", side_effect=race_read),
        ):
            self.assertFalse(
                memory_guard._try_reclaim_stale(memory_guard.BUILD_LOCK_KEY, loser)
            )
        holder, _ = memory_guard._read_lock(memory_guard.BUILD_LOCK_KEY)
        self.assertEqual(holder["pid"], 222)

