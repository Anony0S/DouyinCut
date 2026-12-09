import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.core.storage import Store
from app.live_monitoring import LiveMonitorSettings, LiveMonitorWorker, LiveStore
from app.live_monitoring.service import (
    AUTO_RECONNECT_BACKOFF_SECONDS,
    AUTO_RECONNECT_MAX_ATTEMPTS,
    AUTO_RECONNECT_STABLE_SECONDS,
)


class FakeProcess:
    stdin = None

    def __init__(self, pid: int = 5000):
        self.pid = pid
        self.returncode: int | None = None

    def poll(self):
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.returncode = 0

    def wait(self, timeout=None):
        return 0 if self.returncode is None else self.returncode

    def crash(self, code: int = 1):
        self.returncode = code


class LiveAutoReconnectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(Path(self.temp.name))
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.live = LiveStore(self.store)

    def _make_worker(self, state: dict, **worker_kwargs):
        resolve_calls: list[float] = []
        started: list[tuple[str, str, FakeProcess]] = []

        class Resolver:
            async def resolve(self, _url):
                resolve_calls.append(len(resolve_calls) + 1)
                if state.get("raise"):
                    raise state["raise"]
                url = state.get("stream_url")
                if callable(url):
                    url = url(len(resolve_calls))
                return {
                    "is_live": state["live"],
                    "stream_url": url,
                    "anchor_name": "测试主播",
                    "room_id": "room-reconnect",
                }

        worker = LiveMonitorWorker(self.settings, resolver=Resolver(), poll_seconds=20, **worker_kwargs)

        def fake_start(monitor, stream_url):
            session_id = self.live.start_session(
                monitor["id"],
                self.settings.data_dir / "recordings" / "live" / monitor["id"] / f"s-{len(started) + 1}",
            )
            with self.store.connection() as conn:
                conn.execute(
                    "UPDATE live_monitor_controls SET record_requested=0,record_held=0 WHERE monitor_id=?",
                    (monitor["id"],),
                )
            proc = FakeProcess(pid=6000 + len(started))
            worker.processes[monitor["id"]] = (proc, session_id)
            started.append((session_id, stream_url, proc))

        patches = [
            patch.object(worker, "_start_recorder", side_effect=fake_start),
            patch.object(worker, "_stop_process"),
            patch.object(worker, "_notify_live"),
            patch.object(worker, "_notify_offline"),
            patch.object(worker, "_notify_reconnect_exhausted"),
            patch.object(worker, "_scan_segments"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return worker, started, resolve_calls

    def _write_ffmpeg_log(self, monitor_id: str, session_id: str, text: str):
        log_path = self.settings.data_dir / "recordings" / "live" / monitor_id / session_id / "ffmpeg.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(text, encoding="utf-8")

    def test_default_reconnect_constants(self):
        self.assertEqual(AUTO_RECONNECT_MAX_ATTEMPTS, 3)
        self.assertEqual(AUTO_RECONNECT_BACKOFF_SECONDS, (10, 30, 60))
        self.assertEqual(AUTO_RECONNECT_STABLE_SECONDS, 300)

    def test_abnormal_exit_reconnects_with_backoff_and_fresh_stream_url(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-backoff", "断流重连")
        monitor_id = monitor["id"]
        state = {
            "live": True,
            "stream_url": lambda seq: f"https://media.example/live-{seq}.flv",
        }
        worker, started, resolve_calls = self._make_worker(state)

        # Initial start at t=1000.
        worker.run_once(now=1000)
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][1], "https://media.example/live-1.flv")
        worker._notify_live.assert_called_once()

        # 1st crash at t=1005 -> 10s backoff (next_retry_at=1015).
        self._write_ffmpeg_log(monitor_id, started[0][0], "[error] connection reset by peer\n")
        started[0][2].crash(1)
        worker.run_once(now=1005)
        self.assertEqual(self.live.recording_session(monitor_id, started[0][0])["status"], "failed")
        after_first = self.live.monitor(monitor_id)
        self.assertFalse(after_first["retry_blocked"])
        self.assertEqual(after_first["live_state"], "error")
        self.assertIn("connection reset by peer", after_first["error"])
        self.assertIn("将在 10 秒后自动重连（第 1/3 次）", after_first["error"])

        # Before 1015 -> must not reconnect early.
        worker.run_once(now=1014)
        self.assertEqual(len(started), 1)

        # At 1015 -> triggers immediate resolve even though 1015 - 1000 = 15 < 20s poll_seconds.
        worker.run_once(now=1015)
        self.assertEqual(len(started), 2)
        self.assertEqual(started[1][1], "https://media.example/live-2.flv")
        self.assertEqual(self.live.monitor(monitor_id)["live_state"], "recording")
        worker._notify_live.assert_called_once()

        # 2nd crash at t=1020 -> 30s backoff (next_retry_at=1050).
        started[1][2].crash(2)
        worker.run_once(now=1020)
        after_second = self.live.monitor(monitor_id)
        self.assertFalse(after_second["retry_blocked"])
        self.assertIn("将在 30 秒后自动重连（第 2/3 次）", after_second["error"])

        # Regular 20s poll at t=1035 sees room still live, must NOT start early and keeps backoff hint.
        calls_before_mid_poll = len(resolve_calls)
        worker.run_once(now=1035)
        self.assertEqual(len(resolve_calls), calls_before_mid_poll + 1)
        self.assertEqual(len(started), 2)
        self.assertEqual(self.live.monitor(monitor_id)["live_state"], "error")
        self.assertIn("将在 30 秒后自动重连（第 2/3 次）", self.live.monitor(monitor_id)["error"])

        worker.run_once(now=1049)
        self.assertEqual(len(started), 2)

        # At 1050 -> reconnect #2 succeeds immediately (1050 - 1035 = 15 < 20).
        worker.run_once(now=1050)
        self.assertEqual(len(started), 3)
        self.assertNotEqual(started[2][1], started[1][1])

        # 3rd crash at t=1055 -> 60s backoff (next_retry_at=1115).
        started[2][2].crash(3)
        worker.run_once(now=1055)
        after_third = self.live.monitor(monitor_id)
        self.assertFalse(after_third["retry_blocked"])
        self.assertIn("将在 60 秒后自动重连（第 3/3 次）", after_third["error"])

        worker.run_once(now=1114)
        self.assertEqual(len(started), 3)

        worker.run_once(now=1115)
        self.assertEqual(len(started), 4)
        worker._notify_reconnect_exhausted.assert_not_called()

    def test_exhausting_max_attempts_sets_retry_blocked_and_stops_reconnecting(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-exhaust", "耗尽重连")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(state)

        t = 1000
        worker.run_once(now=t)
        self.assertEqual(len(started), 1)

        # Trigger 3 auto-reconnects (10s, 30s, 60s).
        for idx, delay in enumerate((10, 30, 60), 1):
            t += 5
            started[-1][2].crash(10 + idx)
            worker.run_once(now=t)
            self.assertFalse(self.live.monitor(monitor_id)["retry_blocked"])
            t += delay
            worker.run_once(now=t)
            self.assertEqual(len(started), idx + 1)

        # 4th abnormal exit exhausts the 3-attempt budget -> retry_blocked=True.
        t += 5
        self._write_ffmpeg_log(monitor_id, started[-1][0], "[error] stream server 502\n")
        started[-1][2].crash(99)
        worker.run_once(now=t)

        exhausted = self.live.monitor(monitor_id)
        self.assertTrue(exhausted["retry_blocked"])
        self.assertEqual(exhausted["live_state"], "error")
        self.assertIn("连续自动重连 3 次后仍失败", exhausted["error"])
        self.assertIn("当前直播可手动开始录制", exhausted["error"])
        self.assertIn("stream server 502", exhausted["error"])
        self.assertNotIn(monitor_id, worker.reconnect_state)
        worker._notify_reconnect_exhausted.assert_called_once()

        # Subsequent polls while still live must NOT restart recording.
        worker.run_once(now=t + 20)
        worker.run_once(now=t + 120)
        self.assertEqual(len(started), 4)
        self.assertTrue(self.live.monitor(monitor_id)["retry_blocked"])

    def test_manual_stop_never_triggers_auto_reconnect(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-manual-stop", "手动停录")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(state)

        worker.run_once(now=1000)
        self.assertEqual(len(started), 1)

        # User clicks stop; even if process exits with non-zero code before next tick, do not reconnect.
        self.live.request_recording(monitor_id, "stop")
        started[0][2].crash(1)
        worker.run_once(now=1002)

        self.assertNotIn(monitor_id, worker.processes)
        self.assertNotIn(monitor_id, worker.reconnect_state)
        after = self.live.monitor(monitor_id)
        self.assertEqual(after["live_state"], "live")
        self.assertTrue(after["record_held"])
        self.assertFalse(after["retry_blocked"])

        worker.run_once(now=1025)
        worker.run_once(now=1100)
        self.assertEqual(len(started), 1)

    def test_going_offline_during_backoff_clears_reconnect_state_and_transitions_offline(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-offline", "退避期间下播")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(state)

        worker.run_once(now=1000)
        started[0][2].crash(1)
        worker.run_once(now=1005)
        # Reconnect #1 at 1015, then crash #2 at 1020 -> 30s backoff (until 1050).
        worker.run_once(now=1015)
        started[1][2].crash(1)
        worker.run_once(now=1020)
        self.assertIn(monitor_id, worker.reconnect_state)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 2)

        # Room goes offline before backoff expires (detected at 1035 regular poll).
        state["live"] = False
        worker.run_once(now=1035)
        self.assertNotIn(monitor_id, worker.reconnect_state)
        offline = self.live.monitor(monitor_id)
        self.assertEqual(offline["live_state"], "offline")
        self.assertFalse(offline["retry_blocked"])
        self.assertIsNone(offline["error"])
        worker._notify_offline.assert_called_once()

        # Past the old backoff time (1050), stays offline and does not start.
        worker.run_once(now=1055)
        self.assertEqual(len(started), 2)

        # Next broadcast starts fresh with full reconnect quota.
        state["live"] = True
        worker.run_once(now=1080)
        self.assertEqual(len(started), 3)
        started[2][2].crash(1)
        worker.run_once(now=1085)
        self.assertIn("将在 10 秒后自动重连（第 1/3 次）", self.live.monitor(monitor_id)["error"])

    def test_stable_recording_resets_reconnect_attempts(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-stable", "稳定重置")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(state)

        # Start at 1000, crash twice -> attempts == 2, 3rd session starts at 1050.
        worker.run_once(now=1000)
        started[0][2].crash(1)
        worker.run_once(now=1005)
        worker.run_once(now=1015)
        started[1][2].crash(1)
        worker.run_once(now=1020)
        worker.run_once(now=1050)
        self.assertEqual(len(started), 3)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 2)

        # Still alive at 1349 (299s < 300s) -> attempts not reset yet.
        worker.run_once(now=1349)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 2)

        # Still alive at 1350 (300s >= 300s) -> attempts reset to 0.
        worker.run_once(now=1350)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 0)

        # Later crash gets full quota starting at 1/3 (10s backoff), NOT 3/3 (60s).
        started[2][2].crash(1)
        worker.run_once(now=1360)
        after = self.live.monitor(monitor_id)
        self.assertFalse(after["retry_blocked"])
        self.assertIn("将在 10 秒后自动重连（第 1/3 次）", after["error"])
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 1)
        self.assertEqual(worker.reconnect_state[monitor_id]["next_retry_at"], 1370)

        worker.run_once(now=1370)
        self.assertEqual(len(started), 4)

    def test_manual_start_resets_reconnect_count_and_covers_manual_broadcast(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-manual-start", "手动开始")
        monitor_id = monitor["id"]
        self.live.update_settings(monitor_id, LiveMonitorSettings(auto_record=False, notify_live=False))
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(state)

        # Live with auto_record=False does not start automatically.
        worker.run_once(now=1000)
        self.assertEqual(started, [])

        # User clicks start -> starts recording for this broadcast.
        self.live.request_recording(monitor_id, "start")
        worker.run_once(now=1001)
        self.assertEqual(len(started), 1)

        # Crash #1 on this manually started broadcast still auto-reconnects after 10s.
        started[0][2].crash(1)
        worker.run_once(now=1005)
        self.assertFalse(self.live.monitor(monitor_id)["retry_blocked"])
        self.assertIn("将在 10 秒后自动重连（第 1/3 次）", self.live.monitor(monitor_id)["error"])

        worker.run_once(now=1015)
        self.assertEqual(len(started), 2)

        # Crash #2 -> enters 30s backoff (attempts=2).
        started[1][2].crash(1)
        worker.run_once(now=1020)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 2)

        # User clicks manual start during backoff -> immediately starts and resets attempts to 0.
        self.live.request_recording(monitor_id, "start")
        worker.run_once(now=1022)
        self.assertEqual(len(started), 3)
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 0)

        # Next crash starts fresh from 1/3 (10s).
        started[2][2].crash(1)
        worker.run_once(now=1025)
        self.assertIn("将在 10 秒后自动重连（第 1/3 次）", self.live.monitor(monitor_id)["error"])
        self.assertEqual(worker.reconnect_state[monitor_id]["attempts"], 1)

        # Going offline clears manual_broadcast so the next broadcast stays manual.
        state["live"] = False
        worker.run_once(now=1045)
        self.assertNotIn(monitor_id, worker.reconnect_state)
        state["live"] = True
        worker.run_once(now=1070)
        self.assertEqual(len(started), 3)

    def test_manual_start_after_exhaustion_lifts_retry_blocked_and_restores_quota(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-recover-manual", "耗尽后手动恢复")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv"}
        worker, started, _resolve_calls = self._make_worker(
            state, auto_reconnect_max_attempts=1, auto_reconnect_backoff_seconds=(5,),
        )

        worker.run_once(now=1000)
        started[0][2].crash(1)
        worker.run_once(now=1002)
        worker.run_once(now=1007)
        started[1][2].crash(1)
        worker.run_once(now=1009)
        self.assertTrue(self.live.monitor(monitor_id)["retry_blocked"])

        # User manually clicks start -> lifts retry_blocked and restores fresh 1-attempt quota.
        self.live.request_recording(monitor_id, "start")
        worker.run_once(now=1010)
        self.assertEqual(len(started), 3)
        self.assertFalse(self.live.monitor(monitor_id)["retry_blocked"])

        started[2][2].crash(1)
        worker.run_once(now=1012)
        self.assertFalse(self.live.monitor(monitor_id)["retry_blocked"])
        self.assertIn("将在 5 秒后自动重连（第 1/1 次）", self.live.monitor(monitor_id)["error"])

    def test_resolve_failure_when_reconnect_due_defers_instead_of_tight_loop(self):
        monitor = self.live.create_monitor("https://live.douyin.com/reconnect-resolve-err", "解析失败退避")
        monitor_id = monitor["id"]
        state = {"live": True, "stream_url": "https://media.example/live.flv", "raise": None}
        worker, started, resolve_calls = self._make_worker(state)

        worker.run_once(now=1000)
        started[0][2].crash(1)
        worker.run_once(now=1005)
        self.assertEqual(worker.reconnect_state[monitor_id]["next_retry_at"], 1015)

        # Network error at reconnect due time -> defers by poll_seconds (20s), no 1s tight loop.
        state["raise"] = TimeoutError("network unreachable")
        calls_before = len(resolve_calls)
        worker.run_once(now=1015)
        self.assertEqual(len(resolve_calls), calls_before + 1)
        self.assertEqual(worker.reconnect_state[monitor_id]["next_retry_at"], 1035)

        worker.run_once(now=1016)
        worker.run_once(now=1034)
        self.assertEqual(len(resolve_calls), calls_before + 1)

        # Recovers at 1035 and reconnects.
        state["raise"] = None
        worker.run_once(now=1035)
        self.assertEqual(len(started), 2)
        self.assertEqual(self.live.monitor(monitor_id)["live_state"], "recording")


if __name__ == "__main__":
    unittest.main()
