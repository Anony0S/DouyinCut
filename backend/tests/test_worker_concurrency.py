import hashlib
import logging
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core import storage as storage_module
from app.core.config import Settings
from app.media.processing import MediaError
from app.core.storage import (
    DATABASE_BUSY_RETRY_DELAYS,
    SLOW_TRANSACTION_SECONDS,
    Store,
    retry_database_busy,
)
from app.worker import (
    CLOUD_JOB_KINDS, FAST_LOCAL_PRIORITY_KINDS, LIVE_CLIP_JOB_KINDS, Cancelled, Context, Paused, Worker,
)


def make_busy_error(code: int = sqlite3.SQLITE_BUSY, name: str = "SQLITE_BUSY") -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = code
    error.sqlite_errorname = name
    return error


class StorageConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "db.sqlite")

    def tearDown(self):
        self.temp.cleanup()

    def test_connection_enables_wal_busy_timeout_and_synchronous_normal(self):
        with self.store.connection() as conn:
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            synchronous = conn.execute("PRAGMA synchronous").fetchone()[0]

        self.assertEqual(journal_mode.lower(), "wal")
        self.assertEqual(busy_timeout, 10000)
        # SQLite PRAGMA synchronous: 0=OFF, 1=NORMAL, 2=FULL, 3=EXTRA.
        self.assertEqual(synchronous, 1)

    def test_connection_closes_when_initializing_synchronous_mode_is_busy(self):
        busy = make_busy_error()

        class BusyConnection(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql == "PRAGMA synchronous=NORMAL":
                    raise busy
                return super().execute(sql, *args)

        conn = sqlite3.connect(":memory:", factory=BusyConnection)
        self.addCleanup(conn.close)
        with patch.object(storage_module.sqlite3, "connect", return_value=conn):
            with self.assertRaises(sqlite3.OperationalError) as caught:
                with self.store.connection():
                    self.fail("Connection setup failed before entering the transaction")
        self.assertIs(caught.exception, busy)
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_retry_database_busy_succeeds_after_two_busy_failures(self):
        attempts = 0

        def flaky_op(value):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise make_busy_error(sqlite3.SQLITE_BUSY, "SQLITE_BUSY")
            if attempts == 2:
                # Extended SQLITE_BUSY code (SQLITE_BUSY_SNAPSHOT = 517).
                raise make_busy_error(sqlite3.SQLITE_BUSY | (2 << 8), "SQLITE_BUSY_SNAPSHOT")
            return f"ok:{value}"

        with (
            patch.object(storage_module.time, "sleep") as mock_sleep,
            self.assertLogs("app.core.storage", level="WARNING") as logs,
        ):
            result = retry_database_busy(flaky_op, "done")

        self.assertEqual(result, "ok:done")
        self.assertEqual(attempts, 3)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], list(DATABASE_BUSY_RETRY_DELAYS[:2]))
        self.assertEqual(len(logs.output), 2)
        self.assertIn("flaky_op after SQLITE_BUSY", logs.output[0])
        self.assertIn("flaky_op after SQLITE_BUSY_SNAPSHOT", logs.output[1])

    def test_retry_database_busy_raises_original_error_when_retries_exhausted(self):
        attempts = 0
        final_error = make_busy_error(sqlite3.SQLITE_BUSY, "SQLITE_BUSY")

        def always_busy():
            nonlocal attempts
            attempts += 1
            if attempts == len(DATABASE_BUSY_RETRY_DELAYS) + 1:
                raise final_error
            raise make_busy_error()

        with (
            patch.object(storage_module.time, "sleep") as mock_sleep,
            self.assertLogs("app.core.storage", level="WARNING") as logs,
        ):
            with self.assertRaises(sqlite3.OperationalError) as ctx:
                retry_database_busy(always_busy)

        self.assertIs(ctx.exception, final_error)
        self.assertEqual(attempts, len(DATABASE_BUSY_RETRY_DELAYS) + 1)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], list(DATABASE_BUSY_RETRY_DELAYS))
        self.assertEqual(len(logs.output), len(DATABASE_BUSY_RETRY_DELAYS))

    def test_retry_database_busy_does_not_retry_non_busy_operational_error(self):
        attempts = 0
        other_error = sqlite3.OperationalError("no such table: missing")
        other_error.sqlite_errorcode = sqlite3.SQLITE_ERROR
        other_error.sqlite_errorname = "SQLITE_ERROR"

        def broken_op():
            nonlocal attempts
            attempts += 1
            raise other_error

        with patch.object(storage_module.time, "sleep") as mock_sleep:
            with self.assertRaises(sqlite3.OperationalError) as ctx:
                retry_database_busy(broken_op)

        self.assertIs(ctx.exception, other_error)
        self.assertEqual(attempts, 1)
        mock_sleep.assert_not_called()

    def test_slow_transaction_logs_warning_and_fast_transaction_does_not(self):
        def run_slow_query():
            with self.store.connection() as conn:
                conn.execute("SELECT 1").fetchone()

        with (
            patch.object(
                storage_module.time,
                "monotonic",
                side_effect=[100.0, 100.0 + SLOW_TRANSACTION_SECONDS + 0.125],
            ),
            self.assertLogs("app.core.storage", level="WARNING") as logs,
        ):
            run_slow_query()

        self.assertEqual(len(logs.output), 1)
        self.assertIn("Slow SQLite transaction", logs.output[0])
        self.assertIn("run_slow_query", logs.output[0])

        # Frozen builds can have co_filename != __file__; module name matching still resolves the caller.
        with (
            patch.object(storage_module, "__file__", "C:/frozen/_internal/app/core/storage.py"),
            patch.object(
                storage_module.time,
                "monotonic",
                side_effect=[150.0, 150.0 + SLOW_TRANSACTION_SECONDS + 0.05],
            ),
            self.assertLogs("app.core.storage", level="WARNING") as frozen_logs,
        ):
            run_slow_query()
        self.assertIn("run_slow_query", frozen_logs.output[0])
        self.assertNotIn("(connection)", frozen_logs.output[0])

        with (
            patch.object(
                storage_module.time,
                "monotonic",
                side_effect=[200.0, 200.0 + SLOW_TRANSACTION_SECONDS * 0.1],
            ),
            patch.object(storage_module, "_transaction_caller") as caller_helper,
        ):
            with self.assertNoLogs("app.core.storage", level=logging.WARNING):
                with self.store.connection() as conn:
                    conn.execute("SELECT 1").fetchone()

        caller_helper.assert_not_called()

    def test_claim_filters_by_kinds_and_exclude_kinds_without_stealing(self):
        analyze_job = self.store.enqueue("analyze", {"asset_id": "a1"})
        import_job = self.store.enqueue("import", {"path": "v1.mp4"})
        cover_job = self.store.enqueue("cover", {"asset_id": "a1"})
        preview_job = self.store.enqueue("preview", {"plan_id": "p1"})
        custom_local_job = self.store.enqueue("custom_local", {"note": "future"})

        self.assertIsNone(self.store.claim("empty-slot", kinds=()))

        claimed_cloud_1 = self.store.claim("worker:cloud", kinds=CLOUD_JOB_KINDS)
        claimed_cloud_2 = self.store.claim("worker:cloud", kinds=CLOUD_JOB_KINDS)
        claimed_cloud_3 = self.store.claim("worker:cloud", kinds=CLOUD_JOB_KINDS)
        self.assertEqual([claimed_cloud_1["id"], claimed_cloud_2["id"]], [analyze_job["id"], cover_job["id"]])
        self.assertIsNone(claimed_cloud_3)

        # Local tasks remain untouched and are claimed in FIFO order, including unknown future kinds.
        claimed_local_1 = self.store.claim("worker:local", exclude_kinds=CLOUD_JOB_KINDS)
        claimed_local_2 = self.store.claim("worker:local", exclude_kinds=CLOUD_JOB_KINDS)
        claimed_local_3 = self.store.claim("worker:local", exclude_kinds=CLOUD_JOB_KINDS)
        claimed_local_4 = self.store.claim("worker:local", exclude_kinds=CLOUD_JOB_KINDS)
        self.assertEqual(
            [claimed_local_1["id"], claimed_local_2["id"], claimed_local_3["id"]],
            [import_job["id"], preview_job["id"], custom_local_job["id"]],
        )
        self.assertIsNone(claimed_local_4)


class WorkerDualSlotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = Settings(Path(self.temp.name))
        self.settings.prepare()
        self.worker = Worker(self.settings)

    def tearDown(self):
        self.temp.cleanup()

    def _hash_context(self):
        path = Path(self.temp.name) / "test.mp4"
        path.write_bytes(b"abcd" * (3 * 1024 * 1024) + b"tail")
        store = self.worker.store
        store.enqueue("import", {"path": str(path)})
        job = store.claim("local")
        return path, Context(store, job, "local")

    def test_hash_polls_only_first_and_final_on_fast_import(self):
        path, ctx = self._hash_context()
        info = dict(duration_us=1, width=1, height=1, has_audio=True)
        with (patch("app.media.processing.probe", return_value=info),
              patch("app.worker.time.monotonic", return_value=10),
              patch.object(ctx, "_import_control", wraps=ctx._import_control) as poll,
              patch.object(ctx.store, "job", side_effect=AssertionError)):
            result = self.worker.execute(ctx.job, ctx)
        self.assertEqual(poll.call_count, 2)
        asset = ctx.store.get("asset", result["asset_id"])
        self.assertEqual(asset["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_hash_rechecks_cancellation_before_publication(self):
        _, ctx = self._hash_context()
        info = dict(duration_us=1, width=1, height=1, has_audio=True)
        original = ctx.hash_checkpoint

        def cancel_after_poll(*, force=False):
            original(force=force)
            if not force and cancel.call_count == 1:
                ctx.store.control(ctx.job["id"], "cancel")

        with (patch("app.media.processing.probe", return_value=info),
              patch("app.worker.time.monotonic", return_value=10),
              patch.object(ctx, "hash_checkpoint", side_effect=cancel_after_poll) as cancel):
            with self.assertRaises(Cancelled):
                self.worker.execute(ctx.job, ctx)
        self.assertIsNone(ctx.store.cached(f"job-result:{ctx.job['id']}"))

    def test_hash_rechecks_source_change_before_publication(self):
        path, ctx = self._hash_context()
        info = dict(duration_us=1, width=1, height=1, has_audio=True)

        def change_source(*, force=False):
            if force:
                path.write_bytes(b"replacement")

        with (patch("app.media.processing.probe", return_value=info),
              patch.object(ctx, "hash_checkpoint", side_effect=change_source)):
            with self.assertRaisesRegex(MediaError, "文件仍在写入"):
                self.worker.execute(ctx.job, ctx)

    def test_hash_checkpoint_pause_cancel_and_lease_loss(self):
        _, ctx = self._hash_context()
        with patch("app.worker.time.monotonic", return_value=10) as clock:
            ctx.hash_checkpoint()
            ctx.store.control(ctx.job["id"], "pause")
            ctx.hash_checkpoint()
            clock.return_value = 10.11
            with self.assertRaises(Paused):
                ctx.hash_checkpoint()
            ctx.store.control(ctx.job["id"], "cancel")
            with self.assertRaises(Cancelled):
                ctx.hash_checkpoint(force=True)
            self.assertFalse(ctx.lost)
            with ctx.store.connection() as conn:
                conn.execute("UPDATE jobs SET owner='other'")
            with self.assertRaisesRegex(Cancelled, "租约"):
                ctx.hash_checkpoint(force=True)
            self.assertTrue(ctx.lost)
            clock.return_value = 10
            with self.assertRaisesRegex(Cancelled, "租约"):
                ctx.hash_checkpoint()

    def test_cloud_and_local_jobs_execute_concurrently_while_same_slot_jobs_stay_serial(self):
        cloud_1 = self.worker.store.enqueue("analyze", {"seq": 1})
        local_1 = self.worker.store.enqueue("import", {"seq": 1})
        local_2 = self.worker.store.enqueue("preview", {"seq": 2})
        cloud_2 = self.worker.store.enqueue("cover", {"seq": 2})

        overlap_barrier = threading.Barrier(2, timeout=5)
        lock = threading.Lock()
        active_by_slot = {"cloud": 0, "local": 0}
        max_active_by_slot = {"cloud": 0, "local": 0}
        owners_by_job: dict[str, str] = {}
        finished_ids: set[str] = set()
        all_done = threading.Event()
        barrier_broken = []

        def fake_execute(job, ctx):
            slot = "cloud" if job["kind"] in CLOUD_JOB_KINDS else "local"
            with lock:
                owners_by_job[job["id"]] = ctx.owner
                active_by_slot[slot] += 1
                max_active_by_slot[slot] = max(max_active_by_slot[slot], active_by_slot[slot])
            try:
                if job["id"] in {cloud_1["id"], local_1["id"]}:
                    try:
                        # Both cloud_1 and local_1 must be inside execute() simultaneously to pass.
                        overlap_barrier.wait()
                    except threading.BrokenBarrierError as exc:
                        barrier_broken.append(exc)
                        raise
                else:
                    time.sleep(0.05)
                return {"job_id": job["id"], "slot": slot}
            finally:
                with lock:
                    active_by_slot[slot] -= 1
                    finished_ids.add(job["id"])
                    if len(finished_ids) == 4:
                        all_done.set()

        stop = threading.Event()
        with (
            patch.object(self.worker, "execute", side_effect=fake_execute),
            patch.object(self.worker.cover_tracker, "sync_pending_covers"),
        ):
            runner = threading.Thread(target=self.worker.run, args=(stop,), daemon=True)
            runner.start()
            try:
                self.assertTrue(all_done.wait(timeout=10), "All four jobs should complete promptly")
            finally:
                stop.set()
                runner.join(timeout=5)

        self.assertFalse(runner.is_alive())
        self.assertEqual(barrier_broken, [])
        self.assertEqual(max_active_by_slot["cloud"], 1, "Cloud slot jobs must execute serially")
        self.assertEqual(max_active_by_slot["local"], 1, "Local slot jobs must execute serially")
        self.assertEqual(owners_by_job[cloud_1["id"]], f"{self.worker.owner}:cloud")
        self.assertEqual(owners_by_job[cloud_2["id"]], f"{self.worker.owner}:cloud")
        self.assertEqual(owners_by_job[local_1["id"]], f"{self.worker.owner}:local")
        self.assertEqual(owners_by_job[local_2["id"]], f"{self.worker.owner}:local")

        for job in (cloud_1, cloud_2, local_1, local_2):
            completed = self.worker.store.job(job["id"])
            self.assertEqual(completed["state"], "succeeded", completed.get("error"))

    def test_slot_recovers_from_sqlite_busy_during_polling(self):
        job = self.worker.store.enqueue("analyze", {"asset_id": "a1"})
        original_claim = self.worker.store.claim
        busy_injected = False
        done = threading.Event()

        def flaky_claim(owner, lease_seconds=60, *, kinds=None, exclude_kinds=None, prioritize_kinds=None):
            nonlocal busy_injected
            if kinds == CLOUD_JOB_KINDS and not busy_injected:
                busy_injected = True
                raise make_busy_error()
            return original_claim(
                owner,
                lease_seconds=lease_seconds,
                kinds=kinds,
                exclude_kinds=exclude_kinds,
                prioritize_kinds=prioritize_kinds,
            )

        def fake_execute(claimed_job, ctx):
            done.set()
            return {"ok": True}

        stop = threading.Event()
        with (
            patch.object(self.worker.store, "claim", side_effect=flaky_claim),
            patch.object(self.worker, "execute", side_effect=fake_execute),
            patch.object(self.worker.cover_tracker, "sync_pending_covers"),
            self.assertLogs("douyincut.worker", level="WARNING") as logs,
        ):
            runner = threading.Thread(target=self.worker.run, args=(stop,), daemon=True)
            runner.start()
            try:
                self.assertTrue(done.wait(timeout=5))
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if self.worker.store.job(job["id"])["state"] == "succeeded":
                        break
                    time.sleep(0.02)
            finally:
                stop.set()
                runner.join(timeout=5)

        self.assertTrue(busy_injected)
        self.assertEqual(self.worker.store.job(job["id"])["state"], "succeeded")
        self.assertTrue(any("cloud slot polling interrupted by SQLITE_BUSY" in line for line in logs.output), logs.output)

    def test_three_slots_run_cloud_live_clip_and_fast_local_concurrently_with_import_priority(self):
        # Enqueue preview before import to prove fast local slot prioritizes import over preview.
        cloud_job = self.worker.store.enqueue("analyze", {"seq": 1})
        clip_job_1 = self.worker.store.enqueue("live_product_clips", {"seq": 1})
        clip_job_2 = self.worker.store.enqueue("live_product_clips", {"seq": 2})
        preview_job = self.worker.store.enqueue("preview", {"seq": 1})
        import_job = self.worker.store.enqueue("import", {"seq": 2})

        overlap_barrier = threading.Barrier(3, timeout=5)
        lock = threading.Lock()
        active_by_slot = {"cloud": 0, "live_clip": 0, "local": 0}
        max_active_by_slot = {"cloud": 0, "live_clip": 0, "local": 0}
        local_order: list[str] = []
        owners_by_job: dict[str, str] = {}
        finished_ids: set[str] = set()
        all_done = threading.Event()
        barrier_broken = []

        def fake_execute(job, ctx):
            if job["kind"] in CLOUD_JOB_KINDS:
                slot = "cloud"
            elif job["kind"] in LIVE_CLIP_JOB_KINDS:
                slot = "live_clip"
            else:
                slot = "local"
            with lock:
                owners_by_job[job["id"]] = ctx.owner
                if slot == "local":
                    local_order.append(job["kind"])
                active_by_slot[slot] += 1
                max_active_by_slot[slot] = max(max_active_by_slot[slot], active_by_slot[slot])
            try:
                if job["id"] in {cloud_job["id"], clip_job_1["id"], import_job["id"]}:
                    try:
                        # All three slots (cloud, live_clip, fast local) must overlap simultaneously.
                        overlap_barrier.wait()
                    except threading.BrokenBarrierError as exc:
                        barrier_broken.append(exc)
                        raise
                else:
                    time.sleep(0.03)
                return {"job_id": job["id"], "slot": slot}
            finally:
                with lock:
                    active_by_slot[slot] -= 1
                    finished_ids.add(job["id"])
                    if len(finished_ids) == 5:
                        all_done.set()

        stop = threading.Event()
        with (
            patch.object(self.worker, "execute", side_effect=fake_execute),
            patch.object(self.worker.cover_tracker, "sync_pending_covers"),
            patch.object(self.worker, "_notify_live_product_split"),
        ):
            runner = threading.Thread(target=self.worker.run, args=(stop,), daemon=True)
            runner.start()
            try:
                self.assertTrue(all_done.wait(timeout=10), "All five jobs should complete promptly")
            finally:
                stop.set()
                runner.join(timeout=5)

        self.assertFalse(runner.is_alive())
        self.assertEqual(barrier_broken, [])
        self.assertEqual(max_active_by_slot, {"cloud": 1, "live_clip": 1, "local": 1})
        self.assertEqual(local_order, ["import", "preview"])
        self.assertEqual(owners_by_job[cloud_job["id"]], f"{self.worker.owner}:cloud")
        self.assertEqual(owners_by_job[clip_job_1["id"]], f"{self.worker.owner}:live_clip")
        self.assertEqual(owners_by_job[clip_job_2["id"]], f"{self.worker.owner}:live_clip")
        self.assertEqual(owners_by_job[import_job["id"]], f"{self.worker.owner}:local")
        self.assertEqual(owners_by_job[preview_job["id"]], f"{self.worker.owner}:local")
        self.assertEqual(FAST_LOCAL_PRIORITY_KINDS, ("import",))


if __name__ == "__main__":
    unittest.main()
