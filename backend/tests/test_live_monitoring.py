import tempfile
import json
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.live_monitoring import LiveMonitorSettings, LiveMonitorWorker, LiveStore, normalize_douyin_url
from app.core.storage import Store
from app.media import live_clips
from app.media.encoding import CPU_ENCODER


def fake_media_process(args, **_kwargs):
    if "-h" in args:
        return ""
    if "-show_streams" in args:
        return json.dumps({"streams": [
            {"codec_type": "video", "codec_name": "h264"},
            {"codec_type": "audio", "codec_name": "aac"},
        ]})
    Path(args[-1]).write_bytes(b"clip")
    return ""


def fake_video_info(duration_us=5_000_000):
    return {"duration_us": duration_us, "width": 320, "height": 240, "has_audio": True}


class LiveMonitoringTests(unittest.TestCase):
    def setUp(self):
        filter_cache = patch.dict(live_clips._filter_file_option_cache, clear=True)
        filter_cache.start()
        self.addCleanup(filter_cache.stop)
        encoder = patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)
        encoder.start()
        self.addCleanup(encoder.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(Path(self.temp.name))
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.live = LiveStore(self.store)
        self.app = create_app(self.settings, token="test-token")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-Session-Token": "test-token"}

    def _session_details(self):
        """Full details of the first monitor's listed sessions, in list order."""
        monitor = self.live.list_monitors()[0]
        return [self.live.recording_session(monitor["id"], item["id"]) for item in monitor["sessions"]]

    def test_monitor_api_returns_all_recording_sessions_intersecting_window(self):
        monitor = self.live.create_monitor("https://live.douyin.com/timeline", "时间线")
        expected = set()

        def recorded(started, ended):
            with patch("app.live_monitoring.service.time.time", return_value=started):
                session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "recording")
            if ended is not None:
                with patch("app.live_monitoring.service.time.time", return_value=ended):
                    self.live.stop_session(monitor["id"], session_id)
            return session_id

        recorded(500, 1000)  # Ends exactly at the left boundary: excluded.
        expected.add(recorded(900, 1100))  # Starts before the window: included.
        for index in range(25):
            expected.add(recorded(1200 + index * 10, 1205 + index * 10))
        recorded(2000, 2100)  # Starts exactly at the right boundary: excluded.
        expected.add(recorded(2000, None))  # A recording just starting now is visible.

        response = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                   params={"window_start": 1000, "window_end": 2000,
                                           "include_end_recording": True})
        self.assertEqual(response.status_code, 200, response.text)
        sessions = response.json()[0]["sessions"]
        self.assertEqual({item["id"] for item in sessions}, expected)
        self.assertEqual(len(sessions), 27)

    def test_monitor_api_defaults_to_recent_day_and_validates_window(self):
        monitor = self.live.create_monitor("https://live.douyin.com/timeline-default", "时间线")
        with patch("app.live_monitoring.service.time.time", return_value=1000):
            old_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "old")
            self.live.stop_session(monitor["id"], old_id)
        with patch("app.live_monitoring.service.time.time", return_value=99900):
            recent_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "recent")
        with patch("app.live_monitoring.service.time.time", return_value=100000):
            response = self.client.get("/api/v1/live/monitors", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item["id"] for item in response.json()[0]["sessions"]], [recent_id])
        for params in ({"window_start": 1000}, {"window_end": 2000},
                       {"window_start": 2000, "window_end": 1000},
                       {"window_start": 1000, "window_end": 1000},
                       {"window_start": "nan", "window_end": 2000},
                       {"window_start": 0, "window_end": "inf"}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get("/api/v1/live/monitors", headers=self.headers,
                                                 params=params).status_code, 422)

    def test_monitor_api_historical_days_keep_cross_midnight_recordings_and_live_state(self):
        monitor = self.live.create_monitor("https://live.douyin.com/history", "历史录制")
        # Local midnight in Asia/Shanghai: Oct 22 = 1792598400; Oct 23 = 1792684800.
        sessions = []
        for started, ended in ((1792594800, 1792602000), (1792677600, 1792684800),
                               (1792684800, 1792688400), (1792720800, None)):
            with patch("app.live_monitoring.service.time.time", return_value=started):
                session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "history")
            if ended is not None:
                with patch("app.live_monitoring.service.time.time", return_value=ended):
                    self.live.stop_session(monitor["id"], session_id)
            sessions.append(session_id)
        for start, end, expected in ((1792598400, 1792684800, sessions[:2]),
                                     (1792684800, 1792771200, sessions[2:])):
            with self.subTest(day_start=start):
                response = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                           params={"window_start": start, "window_end": end})
                self.assertEqual(response.status_code, 200, response.text)
                listed = response.json()[0]
                self.assertEqual({item["id"] for item in listed["sessions"]}, set(expected))
                self.assertEqual(listed["live_state"], "recording")

    def test_monitor_api_historical_day_excludes_recording_starting_at_next_midnight(self):
        monitor = self.live.create_monitor("https://live.douyin.com/midnight", "午夜")
        with patch("app.live_monitoring.service.time.time", return_value=1792684800):
            session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "midnight")
        response = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                   params={"window_start": 1792598400, "window_end": 1792684800})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()[0]["sessions"], [])
        recent = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                 params={"window_start": 1792598400, "window_end": 1792684800,
                                         "include_end_recording": True})
        self.assertEqual([item["id"] for item in recent.json()[0]["sessions"]], [session_id])

    def test_recording_session_api_reads_outside_window_and_distinguishes_missing_from_failure(self):
        monitor = self.live.create_monitor("https://live.douyin.com/retained", "保留选择")
        other = self.live.create_monitor("https://live.douyin.com/other", "其他直播间")
        with patch("app.live_monitoring.service.time.time", return_value=1000):
            session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "retained")
            self.live.stop_session(monitor["id"], session_id)
        path = Path(self.temp.name) / "retained" / "segment.ts"
        path.write_bytes(b"recording")
        segment_id = self.live.upsert_segment(session_id, path, 7, "completed", 9, 1_000_000)
        self.live.set_current_product(session_id, promotion_id="product", product_name="保留的商品",
                                      event_time=1000, received_at=1000)
        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}"
        self.assertEqual(self.client.get(url).status_code, 401)
        listed = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                 params={"window_start": 2000, "window_end": 3000})
        self.assertTrue(all(not item["sessions"] for item in listed.json()))
        response = self.client.get(url, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["id"], session_id)
        self.assertEqual(response.json()["segments"][0]["id"], segment_id)
        self.assertEqual(response.json()["current_product"]["product_name"], "保留的商品")
        wrong_room = self.client.get(f"/api/v1/live/monitors/{other['id']}/sessions/{session_id}",
                                     headers=self.headers)
        self.assertEqual(wrong_room.status_code, 200)
        self.assertIsNone(wrong_room.json(), "a session cannot be read under another monitor")
        with patch.object(LiveStore, "recording_session", side_effect=RuntimeError("storage unavailable")):
            with TestClient(self.app, raise_server_exceptions=False) as failing_client:
                failed = failing_client.get(url, headers=self.headers)
            self.assertEqual(failed.status_code, 500, "storage errors must not look like a missing session")
            self.assertIn("detail", failed.json(), "unhandled 500 errors must return JSON detail")
        with self.store.connection() as conn:
            conn.execute("DELETE FROM live_sessions WHERE id=?", (session_id,))
        missing = self.client.get(url, headers=self.headers)
        self.assertEqual(missing.status_code, 200)
        self.assertIsNone(missing.json(), "only a successful absence response confirms removal")

    def test_delete_session_rejects_recording_and_active_jobs(self):
        monitor, session_id, segment_ids = self._two_segment_session("delete-session-guards")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status='recording',ended=NULL WHERE id=?", (session_id,))
        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}"
        recording = self.client.delete(url, headers=self.headers)
        self.assertEqual(recording.status_code, 409, recording.text)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status='stopped',ended=? WHERE id=?", (100, session_id))
            conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                         ("active-session-import", "import", json.dumps({"live_segment_id": segment_ids[0]}), 1, 1))
        active = self.client.delete(url, headers=self.headers)
        self.assertEqual(active.status_code, 409, active.text)
        listed_segment = next(segment for segment in self.live.recording_session(monitor["id"], session_id)["segments"]
                              if segment["id"] == segment_ids[0])
        self.assertTrue(Path(listed_segment["path"]).exists())

    def test_delete_session_cleans_unimported_files_and_retains_project_assets(self):
        monitor, session_id, (first_segment, second_segment) = self._two_segment_session("delete-session-files")
        with (
            patch("app.media.processing.run_process", side_effect=fake_media_process),
            patch("app.media.processing.probe", return_value={"duration_us": 5_000_000}),
        ):
            self._generate_test_period(session_id)
        session = self.live.recording_session(monitor["id"], session_id)
        segment_paths = {segment["id"]: Path(segment["path"]) for segment in session["segments"]}
        segment_path = segment_paths[first_segment]
        second_path = segment_paths[second_segment]
        clip = session["product_clips"][0]
        clip_path = Path(clip["path"])
        segment_asset = {"id": "asset-session-segment", "path": str(segment_path)}
        clip_asset = {"id": "asset-session-clip", "path": str(clip_path)}
        self.store.put("asset", segment_asset)
        self.store.put("asset", clip_asset)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='imported',asset_id=? WHERE id=?",
                         (segment_asset["id"], first_segment))
            conn.execute("UPDATE live_segment_product_clips SET status='imported',asset_id=? WHERE id=?",
                         (clip_asset["id"], clip["id"]))
        log = segment_path.parent / "ffmpeg.log"
        log.write_bytes(b"session log")

        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}"
        deleted = self.client.delete(url, headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        result = deleted.json()
        self.assertEqual(result["deleted_session_id"], session_id)
        self.assertEqual(result["deleted_segments"], 2)
        self.assertGreaterEqual(result["deleted_product_clips"], 1)
        self.assertGreaterEqual(result["deleted_files"], 2)
        self.assertGreater(result["bytes_reclaimed"], 0)
        self.assertTrue(segment_path.exists(), "an imported segment source remains available to its project")
        self.assertTrue(clip_path.exists(), "an imported product clip remains available to its project")
        self.assertFalse(second_path.exists(), "unimported recording segments are deleted")
        self.assertFalse(log.exists(), "session-owned logs are cleaned up")
        self.assertIsNone(self.live.recording_session(monitor["id"], session_id))
        with self.store.connection() as conn:
            for table in ("live_segments", "live_segment_product_clips", "live_product_periods",
                          "live_product_events", "live_session_current_product",
                          "live_session_product_catalog_state", "live_product_listener_state"):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table} WHERE session_id=?",
                                              (session_id,)).fetchone()[0], 0, table)
        self.assertEqual(self.store.get("asset", segment_asset["id"])["path"], str(segment_path))
        self.assertEqual(self.store.get("asset", clip_asset["id"])["path"], str(clip_path))

    def test_delete_session_handles_locked_file_and_returns_cleanup_pending(self):
        monitor, session_id, (first_segment, second_segment) = self._two_segment_session("delete-session-locked")
        session = self.live.recording_session(monitor["id"], session_id)
        paths = {segment["id"]: Path(segment["path"]) for segment in session["segments"]}
        locked_path = paths[first_segment]
        unlocked_path = paths[second_segment]

        real_unlink = Path.unlink

        def flaky_unlink(path_self: Path, *args, **kwargs):
            if path_self.resolve() == locked_path.resolve():
                raise PermissionError(32, "The process cannot access the file because it is being used")
            return real_unlink(path_self, *args, **kwargs)

        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}"
        with (
            patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink),
            patch("app.live_monitoring.service.time.sleep", return_value=None),
        ):
            deleted = self.client.delete(url, headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        result = deleted.json()
        self.assertEqual(result["deleted_session_id"], session_id)
        self.assertEqual(result["deleted_files"], 1)
        self.assertEqual(len(result["cleanup_pending"]), 1)
        self.assertEqual(Path(result["cleanup_pending"][0]).resolve(), locked_path.resolve())
        self.assertFalse(unlocked_path.exists())
        self.assertTrue(locked_path.exists())
        self.assertIsNone(self.live.recording_session(monitor["id"], session_id))

    def test_recording_end_time_source_distinguishes_recovery_from_observed_failures(self):
        monitor = self.live.create_monitor("https://live.douyin.com/recovery-source", "结束时间来源")
        with patch("app.live_monitoring.service.time.time", return_value=1000):
            stopped = self.live.start_session(monitor["id"], Path(self.temp.name) / "stopped")
        with patch("app.live_monitoring.service.time.time", return_value=1100):
            self.live.stop_session(monitor["id"], stopped)
            failed = self.live.start_session(monitor["id"], Path(self.temp.name) / "failed")
        with patch("app.live_monitoring.service.time.time", return_value=1200):
            self.live.stop_session(monitor["id"], failed, "failed")
            recovered = self.live.start_session(monitor["id"], Path(self.temp.name) / "recovered")
            self.live.set_current_product(recovered, promotion_id="product", product_name="商品",
                                          event_time=1200, received_at=1200)
        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/"
        active = self.client.get(url + recovered, headers=self.headers).json()
        self.assertIsNone(active["end_time_source"])
        self.assertIsNone(active["product_periods"][0]["ended"])
        with patch("app.live_monitoring.service.time.time", return_value=2000):
            LiveMonitorWorker(self.settings, resolver=object())
        listed = self.client.get("/api/v1/live/monitors", headers=self.headers,
                                 params={"window_start": 900, "window_end": 2100}).json()[0]["sessions"]
        details = {item["id"]: item for item in listed}
        self.assertEqual(details[stopped]["end_time_source"], "observed")
        self.assertEqual(details[failed]["status"], "failed")
        self.assertEqual(details[failed]["end_time_source"], "observed")
        self.assertEqual(details[recovered]["status"], "failed")
        self.assertEqual(details[recovered]["end_time_source"], "recovery_check")
        self.assertEqual(details[recovered]["ended"], 2000)
        summary = details[recovered]
        self.assertEqual(set(summary), {"id", "status", "started", "ended", "end_time_source", "product_error"},
                         "the polled list carries session summaries only")
        detail = self.client.get(url + recovered, headers=self.headers).json()
        self.assertEqual(detail["product_periods"][0]["ended"], 2000)
        self.assertEqual({key: detail[key] for key in summary if key != "product_error"},
                         {key: value for key, value in summary.items() if key != "product_error"})
        # A later worker restart must not replace the first recovery check's time.
        with patch("app.live_monitoring.service.time.time", return_value=3000):
            LiveMonitorWorker(self.settings, resolver=object())
        self.assertEqual(self.client.get(url + recovered, headers=self.headers).json()["ended"], 2000)

    def test_douyin_url_validation_supports_share_short_link_only(self):
        self.assertEqual(normalize_douyin_url("复制这条消息 https://v.douyin.com/abc123/ 去看看"),
                         "https://v.douyin.com/abc123/")
        self.assertEqual(normalize_douyin_url("https://live.douyin.com/123"), "https://live.douyin.com/123")
        for invalid in ("https://example.com/live/123", "file:///C:/video.mp4", "not a url"):
            with self.assertRaises(ValueError):
                normalize_douyin_url(invalid)
        with self.assertRaisesRegex(ValueError, "主播主页"):
            normalize_douyin_url("https://www.douyin.com/user/MS4wLjABAAAA")

    def test_product_listener_preparation_error_exposes_safe_value_error_reason(self):
        from app.live_monitoring.service import _safe_listener_exception

        self.assertEqual(
            _safe_listener_exception(ValueError("抖音返回该直播间当前未开播")),
            "商品事件会话准备失败：抖音返回该直播间当前未开播",
        )
        self.assertEqual(
            _safe_listener_exception(RuntimeError("details withheld")),
            "商品事件会话准备失败：RuntimeError",
        )

    def test_authenticated_monitor_api_add_settings_and_remove_retains_recording_files(self):
        self.assertEqual(self.client.get("/api/v1/live/monitors").status_code, 401)
        created = self.client.post("/api/v1/live/monitors", headers=self.headers,
                                   json={"url": "https://live.douyin.com/room-1", "name": "测试直播间"})
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(created.json()["auto_record"] and created.json()["notify_live"])
        self.assertTrue(created.json()["notify_offline"] and created.json()["notify_split_complete"])
        monitor_id = created.json()["id"]
        duplicate = self.client.post("/api/v1/live/monitors", headers=self.headers,
                                     json={"url": "https://live.douyin.com/room-1"})
        self.assertEqual(duplicate.status_code, 422)
        changed = self.client.patch(f"/api/v1/live/monitors/{monitor_id}", headers=self.headers,
                                    json={"auto_record": False}).json()
        self.assertEqual((changed["auto_record"], changed["notify_live"]), (False, True))
        self.assertTrue(changed["notify_offline"] and changed["notify_split_complete"])
        changed = self.client.patch(f"/api/v1/live/monitors/{monitor_id}", headers=self.headers,
                                    json={"notify_live": False}).json()
        self.assertEqual((changed["auto_record"], changed["notify_live"]), (False, False))
        changed = self.client.patch(f"/api/v1/live/monitors/{monitor_id}", headers=self.headers,
                                    json={"notify_offline": False, "notify_split_complete": False}).json()
        self.assertFalse(changed["notify_offline"] or changed["notify_split_complete"])
        offline_start = self.client.post(f"/api/v1/live/monitors/{monitor_id}/recording", headers=self.headers,
                                         json={"action": "start"})
        self.assertEqual(offline_start.status_code, 409, offline_start.text)

        session_id = self.live.start_session(monitor_id, Path(self.temp.name) / "recording")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status='stopped',ended=? WHERE id=?", (1, session_id))
            conn.execute("UPDATE live_monitors SET current_session_id=NULL WHERE id=?", (monitor_id,))
        file = Path(self.temp.name) / "recording" / "segment-000001.ts"
        file.write_bytes(b"recorded-source")
        self.live.upsert_segment(session_id, file, 1, "completed", file.stat().st_size, 1_000_000)
        response = self.client.delete(f"/api/v1/live/monitors/{monitor_id}", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["recordings_retained"])
        self.assertTrue(file.exists())

    def test_only_completed_segments_import_and_duplicate_import_reuses_job(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-2", "room")
        session = self.live.start_session(monitor["id"], Path(self.temp.name) / "rec")
        path = Path(self.temp.name) / "rec" / "segment-000001.ts"
        path.write_bytes(b"ts")
        segment_id = self.live.upsert_segment(session, path, 1, "recording", 2)
        denied = self.client.post(f"/api/v1/live/segments/{segment_id}/import", headers=self.headers)
        self.assertEqual(denied.status_code, 409)
        self.live.upsert_segment(session, path, 1, "completed", 2, 5_000_000)
        first = self.client.post(f"/api/v1/live/segments/{segment_id}/import", headers=self.headers)
        second = self.client.post(f"/api/v1/live/segments/{segment_id}/import", headers=self.headers)
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(first.json()["kind"], "import")
        self.assertEqual(first.json()["payload"]["live_segment_id"], segment_id)

    def test_delete_segment_removes_sealed_file_and_rejects_recording_or_imported_sources(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-delete-segment", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "rec")
        root = self.settings.data_dir / "recordings" / "live"
        root.mkdir(parents=True)
        recording_path = root / "recording.ts"
        recording_path.write_bytes(b"recording")
        recording_id = self.live.upsert_segment(
            session_id, recording_path, 1, "recording", recording_path.stat().st_size
        )
        denied = self.client.delete(f"/api/v1/live/segments/{recording_id}", headers=self.headers)
        self.assertEqual(denied.status_code, 409)
        self.assertTrue(recording_path.exists())

        self.live.upsert_segment(session_id, recording_path, 1, "completed", recording_path.stat().st_size)
        self.live.finish_import(recording_id, "asset-segment")
        self.store.put("asset", {"id": "asset-segment", "path": str(recording_path)})
        denied = self.client.delete(f"/api/v1/live/segments/{recording_id}", headers=self.headers)
        self.assertEqual(denied.status_code, 409)
        self.assertIn("视频项目引用", denied.json()["detail"])
        self.assertTrue(recording_path.exists())

        with self.store.connection() as conn:
            conn.execute("DELETE FROM objects WHERE kind='asset' AND id='asset-segment'")
        deleted = self.client.delete(f"/api/v1/live/segments/{recording_id}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(deleted.json()["file_deleted"])
        self.assertFalse(recording_path.exists())
        self.assertEqual(self.live.segment_status(recording_path)["status"], "deleted")

    def test_start_recorder_uses_stream_copy_and_120_second_segments(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-3", "room")
        class Process:
            pid = 12345
            stdin = None
            def terminate(self): pass
            def wait(self, timeout=None): return 0
        with patch("app.live_monitoring.service.subprocess.Popen", return_value=Process()) as popen:
            worker = LiveMonitorWorker(self.settings, resolver=object())
            with patch.object(worker, "_start_python_product_listener") as product_listener:
                worker._start_recorder(monitor, "https://media.example/live.flv")
        product_listener.assert_called_once_with(monitor, self.live.monitor(monitor["id"])["current_session_id"])
        args = popen.call_args.args[0]
        self.assertIn("120", args)
        self.assertIn("-segment_list", args)
        self.assertIn("csv", args)
        self.assertIn("copy", args)
        self.assertIn("segment", args)
        self.assertIn("-rw_timeout", args)
        self.assertIn("-reconnect", args)
        self.assertIn("-reconnect_streamed", args)
        self.assertLess(args.index("-rw_timeout"), args.index("-i"))
        self.assertTrue(args[-1].endswith("-%06d.ts"))
        self.assertEqual(self.live.monitor(monitor["id"])["live_state"], "recording")

    def test_douyin_resolver_prefers_flv_stream_over_hls_record_url(self):
        import asyncio
        import sys
        from types import SimpleNamespace
        from app.live_monitoring.service import DouyinResolver

        class FakeLive:
            async def fetch_web_stream_data(self, url):
                return {"id_str": "123456"}

            async def fetch_stream_url(self, raw, quality):
                return SimpleNamespace(
                    is_live=True,
                    anchor_name="米妮mini",
                    flv_url="http://pull-flv.example/stream.flv",
                    m3u8_url="http://pull-hls.example/stream.m3u8",
                    record_url="http://pull-hls.example/stream.m3u8",
                )

        class FakeFallbackLive(FakeLive):
            async def fetch_stream_url(self, raw, quality):
                return SimpleNamespace(
                    is_live=True,
                    anchor_name="米妮mini",
                    flv_url=None,
                    record_url="http://pull-hls.example/stream.m3u8",
                )

        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeLive)}):
            resolved = asyncio.run(DouyinResolver().resolve("https://live.douyin.com/82092028193"))
        self.assertEqual(resolved["stream_url"], "http://pull-flv.example/stream.flv")

        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeFallbackLive)}):
            fallback = asyncio.run(DouyinResolver().resolve("https://live.douyin.com/82092028193"))
        self.assertEqual(fallback["stream_url"], "http://pull-hls.example/stream.m3u8")

    def test_douyin_resolver_treats_offline_prompt_exception_as_not_live(self):
        import asyncio
        import sys
        from types import SimpleNamespace
        from app.live_monitoring.service import DouyinResolver

        seen_cookies: list[str | None] = []

        class EndedLive:
            def __init__(self, cookies=None):
                seen_cookies.append(cookies)

            async def fetch_web_stream_data(self, url):
                raise Exception("直播已结束")

            async def fetch_app_stream_data(self, url):
                raise Exception("直播已结束。")

            async def fetch_stream_url(self, raw, quality):
                raise AssertionError("offline prompt should not call fetch_stream_url")

        class ErrorPromptLive:
            def __init__(self, cookies=None):
                pass

            async def fetch_web_stream_data(self, url):
                raise Exception("操作频繁，请稍后再试")

        # 匿名轮询遇到“直播已结束”按未开播处理，并保留 web_rid
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=EndedLive)}):
            resolved = asyncio.run(DouyinResolver().resolve("https://live.douyin.com/511907727458", use_cookie=False))
            short_resolved = asyncio.run(DouyinResolver().resolve("https://v.douyin.com/abc123/", use_cookie=False))
        self.assertEqual(resolved, {
            "is_live": False,
            "stream_url": None,
            "anchor_name": "",
            "room_id": "511907727458",
            "stream_info": None,
        })
        self.assertFalse(short_resolved["is_live"])
        self.assertEqual(short_resolved["room_id"], "")

        # 带 Cookie 请求遇到“直播已结束”也不应误判为 Cookie 失败或回退重试
        seen_cookies.clear()
        resolver = DouyinResolver(cookie_provider=lambda: "ttwid=abc123; sessionid=topsecret")
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=EndedLive)}):
            authed = asyncio.run(resolver.resolve("https://live.douyin.com/511907727458", use_cookie=True))
        self.assertFalse(authed["is_live"])
        self.assertEqual(seen_cookies, ["ttwid=abc123; sessionid=topsecret"])

        # 非下播类提示仍作为检测异常抛出
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=ErrorPromptLive)}):
            with self.assertRaisesRegex(Exception, "操作频繁"):
                asyncio.run(DouyinResolver().resolve("https://live.douyin.com/511907727458", use_cookie=False))

    def test_worker_transitions_to_offline_when_streamget_raises_live_ended_prompt(self):
        import sys
        from types import SimpleNamespace

        monitor = self.live.create_monitor("https://live.douyin.com/511907727458", "熙薇SiVi")
        self.live.set_liveness(monitor["id"], True)
        self.live.set_monitor_state(monitor["id"], "error", "Exception: 直播已结束", retry_blocked=True)

        class EndedLive:
            def __init__(self, cookies=None):
                pass

            async def fetch_web_stream_data(self, url):
                raise Exception("直播已结束")

        worker = LiveMonitorWorker(self.settings, poll_seconds=20)
        worker.notified_live.add(monitor["id"])
        worker.reconnect_state[monitor["id"]] = {
            "attempts": 1,
            "next_retry_at": 1010,
            "last_error": "ffmpeg exited",
            "pending_error": "reconnecting",
            "session_id": None,
            "session_started": None,
            "manual_broadcast": False,
        }

        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=EndedLive)}), \
             patch.object(worker, "_notify_offline") as notify_offline:
            worker.run_once(now=1020)

        updated = self.live.monitor(monitor["id"])
        self.assertIs(updated["is_live"], False)
        self.assertEqual(updated["live_state"], "offline")
        self.assertIsNone(updated["error"])
        self.assertFalse(updated["retry_blocked"])
        self.assertNotIn(monitor["id"], worker.reconnect_state)
        self.assertNotIn(monitor["id"], worker.notified_live)
        notify_offline.assert_called_once()

    def test_douyin_resolver_uses_local_cookie_for_origin_and_extracts_quality_info(self):
        import asyncio
        import json
        import sys
        from types import SimpleNamespace
        from app.live_monitoring.service import DouyinResolver

        seen_cookies = []
        raw_payload = {
            "id_str": "778899",
            "stream_url": {
                "flv_pull_url": {
                    "ORIGIN": "http://pull-flv.example/stream_or4.flv?sign=secret&codec=h264",
                    "FULL_HD1": "http://pull-flv.example/stream_uhd.flv?sign=secret",
                },
                "hls_pull_url_map": {
                    "ORIGIN": "http://pull-hls.example/stream_or4.m3u8?sign=secret&codec=h264",
                },
                "live_core_sdk_data": {
                    "pull_data": {
                        "options": {
                            "qualities": [
                                {"name": "原画", "sdk_key": "origin", "resolution": "1080x1920", "v_bit_rate": 8792000, "fps": 60},
                                {"name": "蓝光", "sdk_key": "uhd", "resolution": "1080x1920", "v_bit_rate": 6000000, "fps": 45},
                            ]
                        },
                        "stream_data": json.dumps({
                            "data": {
                                "origin": {
                                    "main": {
                                        "flv": "http://pull-flv.example/stream_or4.flv?sign=secret",
                                        "hls": "http://pull-hls.example/stream_or4.m3u8?sign=secret",
                                        "sdk_params": json.dumps({
                                            "resolution": "1080x1920",
                                            "vbitrate": 8792000,
                                            "fps": 60,
                                            "VCodec": "h264",
                                        }),
                                    }
                                },
                                "uhd": {
                                    "main": {
                                        "flv": "http://pull-flv.example/stream_uhd.flv?sign=secret",
                                        "sdk_params": json.dumps({
                                            "resolution": "1080x1920",
                                            "vbitrate": 6000000,
                                            "fps": 45,
                                            "VCodec": "h264",
                                        }),
                                    }
                                },
                            }
                        }),
                    }
                },
            },
        }

        class FakeLive:
            def __init__(self, cookies=None):
                seen_cookies.append(cookies)

            async def fetch_web_stream_data(self, url):
                return raw_payload

            async def fetch_stream_url(self, raw, quality):
                return SimpleNamespace(
                    is_live=True,
                    anchor_name="测试主播",
                    quality="OD",
                    flv_url="http://pull-flv.example/stream_or4.flv?sign=secret&codec=h264",
                    record_url="http://pull-hls.example/stream_or4.m3u8?sign=secret&codec=h264",
                )

        resolver = DouyinResolver(cookie_provider=lambda: "Cookie: ttwid=abc123; sessionid=topsecret\n")
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeLive)}):
            resolved = asyncio.run(resolver.resolve("https://live.douyin.com/511907727458"))

        self.assertEqual(seen_cookies, ["ttwid=abc123; sessionid=topsecret"])
        info = resolved["stream_info"]
        self.assertEqual(info["protocol"], "FLV")
        self.assertEqual(info["quality_key"], "ORIGIN")
        self.assertEqual(info["quality_name"], "原画")
        self.assertEqual(info["resolution"], "1080x1920")
        self.assertEqual(info["fps"], 60)
        self.assertEqual(info["vbitrate"], 8792000)
        self.assertEqual(info["vcodec"], "h264")
        self.assertEqual(info["auth_mode"], "cookie")
        self.assertFalse(info["degraded"])

    def test_douyin_resolver_falls_back_to_anonymous_on_cookie_failure_and_redacts_logs(self):
        import asyncio
        import json
        import sys
        from types import SimpleNamespace
        from app.live_monitoring.service import DouyinResolver

        seen_cookies = []

        class FakeLive:
            def __init__(self, cookies=None):
                self.cookies = cookies
                seen_cookies.append(cookies)

            async def fetch_web_stream_data(self, url):
                if self.cookies:
                    raise RuntimeError("it triggered risk control at https://live.douyin.com/api?sign=leak123 cookie=topsecret")
                return {
                    "id_str": "778899",
                    "stream_url": {
                        "flv_pull_url": {
                            "ORIGIN": "http://pull-flv.example/stream_hd.flv?sign=anon",
                            "FULL_HD1": "http://pull-flv.example/stream_hd.flv?sign=anon",
                        },
                        "live_core_sdk_data": {
                            "pull_data": {
                                "options": {
                                    "qualities": [
                                        {"name": "蓝光", "sdk_key": "origin", "resolution": "720x1280", "v_bit_rate": 4000000, "fps": 30},
                                    ]
                                },
                                "stream_data": json.dumps({
                                    "data": {
                                        "origin": {
                                            "main": {
                                                "flv": "http://pull-flv.example/stream_hd.flv?sign=anon",
                                                "sdk_params": json.dumps({
                                                    "resolution": "720x1280",
                                                    "vbitrate": 4000000,
                                                    "fps": 30,
                                                    "VCodec": "h264",
                                                }),
                                            }
                                        }
                                    }
                                }),
                            }
                        },
                    },
                }

            async def fetch_stream_url(self, raw, quality):
                return SimpleNamespace(
                    is_live=True,
                    anchor_name="测试主播",
                    quality="OD",
                    flv_url="http://pull-flv.example/stream_hd.flv?sign=anon",
                    record_url="http://pull-flv.example/stream_hd.flv?sign=anon",
                )

        resolver = DouyinResolver(
            cookie_provider=lambda: "ttwid=expired; sessionid=topsecret",
            warning_cooldown_seconds=600,
        )
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeLive)}):
            with self.assertLogs("douyincut.live-monitor", level="WARNING") as logs:
                first = asyncio.run(resolver.resolve("https://live.douyin.com/511907727458"))
                second = asyncio.run(resolver.resolve("https://live.douyin.com/511907727458"))

        self.assertEqual(seen_cookies, ["ttwid=expired; sessionid=topsecret", None, "ttwid=expired; sessionid=topsecret", None])
        self.assertEqual(first["stream_info"]["auth_mode"], "cookie_fallback_anonymous")
        self.assertEqual(first["stream_info"]["resolution"], "720x1280")
        self.assertEqual(second["stream_info"]["auth_mode"], "cookie_fallback_anonymous")
        # 冷却期内只记录一条脱敏告警，且绝不泄露 Cookie 或流签名参数
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("topsecret", logs.output[0])
        self.assertNotIn("leak123", logs.output[0])
        self.assertIn("<url>", logs.output[0])

    def test_douyin_resolver_handles_missing_ttwid_and_marks_degraded_quality(self):
        import asyncio
        import json
        import sys
        from types import SimpleNamespace
        from app.live_monitoring.service import DouyinResolver, _format_stream_log_details

        seen_cookies = []

        class FakeLive:
            def __init__(self, cookies=None):
                seen_cookies.append(cookies)

            async def fetch_web_stream_data(self, url):
                return {
                    "id_str": "778899",
                    "stream_url": {
                        "flv_pull_url": {
                            "ORIGIN": "http://pull-flv.example/stream_or4.flv?sign=a",
                            "FULL_HD1": "http://pull-flv.example/stream_uhd.flv?sign=b",
                        },
                        "live_core_sdk_data": {
                            "pull_data": {
                                "options": {
                                    "qualities": [
                                        {"name": "原画", "sdk_key": "origin", "resolution": "1080x1920", "v_bit_rate": 8792000, "fps": 60},
                                        {"name": "蓝光", "sdk_key": "uhd", "resolution": "1080x1920", "v_bit_rate": 6000000, "fps": 45},
                                    ]
                                },
                                "stream_data": json.dumps({
                                    "data": {
                                        "origin": {"main": {"flv": "http://pull-flv.example/stream_or4.flv?sign=a"}},
                                        "uhd": {
                                            "main": {
                                                "flv": "http://pull-flv.example/stream_uhd.flv?sign=b",
                                                "sdk_params": json.dumps({
                                                    "resolution": "1080x1920",
                                                    "vbitrate": 6000000,
                                                    "fps": 45,
                                                    "VCodec": "h264",
                                                }),
                                            }
                                        },
                                    }
                                }),
                            }
                        },
                    },
                }

            async def fetch_stream_url(self, raw, quality):
                return SimpleNamespace(
                    is_live=True,
                    anchor_name="测试主播",
                    quality="OD",
                    flv_url="http://pull-flv.example/stream_uhd.flv?sign=b",
                    record_url="http://pull-flv.example/stream_uhd.flv?sign=b",
                )

        resolver = DouyinResolver(cookie_provider=lambda: "sessionid=only-session-no-ttwid")
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeLive)}):
            with self.assertLogs("douyincut.live-monitor", level="WARNING") as logs:
                resolved = asyncio.run(resolver.resolve("https://live.douyin.com/511907727458"))

        self.assertEqual(seen_cookies, [None])
        self.assertTrue(any("缺少 ttwid" in msg for msg in logs.output))
        info = resolved["stream_info"]
        self.assertEqual(info["auth_mode"], "anonymous_missing_ttwid")
        self.assertEqual(info["quality_key"], "FULL_HD1")
        self.assertEqual(info["quality_name"], "蓝光")
        self.assertTrue(info["degraded"])
        formatted = _format_stream_log_details(resolved["stream_url"], info)
        self.assertIn("清晰度=蓝光(FULL_HD1)[已降级]", formatted)
        self.assertIn("1080x1920@45fps", formatted)
        self.assertIn("6.0Mbps", formatted)
        self.assertIn("鉴权=Cookie缺少ttwid已回退未登录", formatted)

    def test_worker_loads_douyin_cookie_and_logs_stream_quality_on_record_start(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-quality-log", "品质测试间")
        self.store.put("config", {"id": "douyin_cookie", "value": "ttwid=worker-ttwid; sessionid=worker-secret"})

        class Process:
            pid = 54321
            stdin = None
            def poll(self): return None
            def terminate(self): pass
            def wait(self, timeout=None): return 0

        worker = LiveMonitorWorker(self.settings)
        self.assertEqual(worker._load_douyin_cookie(), "ttwid=worker-ttwid; sessionid=worker-secret")

        resolved_stub = {
            "is_live": True,
            "stream_url": "https://media.example/stream_or4.flv?sign=hidden-token",
            "anchor_name": "品质测试间",
            "room_id": "999",
            "stream_info": {
                "protocol": "FLV",
                "auth_mode": "cookie",
                "quality_key": "ORIGIN",
                "quality_name": "原画",
                "sdk_key": "origin",
                "resolution": "1080x1920",
                "fps": 60,
                "vbitrate": 8792000,
                "vcodec": "h264",
                "degraded": False,
            },
        }

        async def fake_resolve(_url):
            return resolved_stub

        with patch.object(worker, "_resolve", side_effect=fake_resolve), \
             patch("app.live_monitoring.service.subprocess.Popen", return_value=Process()), \
             patch.object(worker, "_start_python_product_listener"), \
             patch.object(worker, "_notify_live"), \
             self.assertLogs("douyincut.live-monitor", level="INFO") as logs:
            worker.run_once(now=1000)

        start_logs = [line for line in logs.output if "开始录制直播间" in line]
        self.assertEqual(len(start_logs), 1)
        line = start_logs[0]
        self.assertIn("协议=FLV", line)
        self.assertIn("清晰度=原画(ORIGIN)", line)
        self.assertIn("1080x1920@60fps", line)
        self.assertIn("8.8Mbps", line)
        self.assertIn("h264", line)
        self.assertIn("鉴权=已带登录Cookie", line)
        self.assertNotIn("hidden-token", line)
        self.assertNotIn("worker-secret", line)

    def test_worker_keeps_polling_anonymous_and_uses_cookie_only_for_start_and_reconnect(self):
        import json
        import sys
        from types import SimpleNamespace

        monitor = self.live.create_monitor("https://live.douyin.com/511907727458", "按需鉴权间")
        self.store.put("config", {"id": "douyin_cookie", "value": "ttwid=good-ttwid; sessionid=secret-token"})

        state = {"live": False, "cookie_fail": False}
        fetch_cookies: list[str | None] = []
        started_urls: list[str] = []
        procs: list[object] = []

        class FakeProcess:
            stdin = None

            def __init__(self, pid):
                self.pid = pid
                self.returncode = None

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = 0

            def wait(self, timeout=None):
                return self.returncode if self.returncode is not None else 0

        class FakeLive:
            def __init__(self, cookies=None):
                self.cookies = cookies
                fetch_cookies.append(cookies)

            async def fetch_web_stream_data(self, url):
                if self.cookies and state["cookie_fail"]:
                    raise RuntimeError("it triggered risk control")
                if not state["live"]:
                    return {"id_str": "1001", "status": 4}
                if self.cookies:
                    return {
                        "id_str": "1001",
                        "stream_url": {
                            "flv_pull_url": {"ORIGIN": "http://cdn.example/stream_or4.flv?sign=authed"},
                            "live_core_sdk_data": {
                                "pull_data": {
                                    "options": {"qualities": [{"name": "原画", "sdk_key": "origin", "resolution": "1080x1920", "v_bit_rate": 8800000, "fps": 60}]},
                                    "stream_data": json.dumps({"data": {"origin": {"main": {
                                        "flv": "http://cdn.example/stream_or4.flv?sign=authed",
                                        "sdk_params": json.dumps({"resolution": "1080x1920", "vbitrate": 8800000, "fps": 60, "VCodec": "h264"}),
                                    }}}}),
                                }
                            },
                        },
                    }
                return {
                    "id_str": "1001",
                    "stream_url": {
                        "flv_pull_url": {"ORIGIN": "http://cdn.example/stream_hd.flv?sign=anon"},
                        "live_core_sdk_data": {
                            "pull_data": {
                                "options": {"qualities": [{"name": "蓝光", "sdk_key": "origin", "resolution": "720x1280", "v_bit_rate": 4000000, "fps": 30}]},
                                "stream_data": json.dumps({"data": {"origin": {"main": {
                                    "flv": "http://cdn.example/stream_hd.flv?sign=anon",
                                    "sdk_params": json.dumps({"resolution": "720x1280", "vbitrate": 4000000, "fps": 30, "VCodec": "h264"}),
                                }}}}),
                            }
                        },
                    },
                }

            async def fetch_stream_url(self, raw, quality):
                if raw.get("status") == 4:
                    return SimpleNamespace(is_live=False, anchor_name="按需鉴权间", flv_url=None, record_url=None)
                flv = list(raw["stream_url"]["flv_pull_url"].values())[0]
                return SimpleNamespace(is_live=True, anchor_name="按需鉴权间", quality="OD", flv_url=flv, record_url=flv)

        def fake_popen(args, **_kwargs):
            started_urls.append(args[args.index("-i") + 1])
            proc = FakeProcess(7000 + len(procs))
            procs.append(proc)
            return proc

        worker = LiveMonitorWorker(
            self.settings,
            poll_seconds=20,
            auto_reconnect_backoff_seconds=(10, 30, 60),
        )
        with patch.dict(sys.modules, {"streamget": SimpleNamespace(DouyinLiveStream=FakeLive)}), \
             patch("app.live_monitoring.service.subprocess.Popen", side_effect=fake_popen), \
             patch.object(worker, "_start_python_product_listener"), \
             patch.object(worker, "_stop_product_listener", return_value=True), \
             patch.object(worker, "_notify_live"), \
             patch.object(worker, "_notify_offline"), \
             patch.object(worker, "_scan_segments"):
            # 1. 未开播轮询：不带 Cookie
            worker.run_once(now=1000)
            self.assertEqual(fetch_cookies, [None])
            self.assertEqual(started_urls, [])

            # 2. 开播瞬间：先无 Cookie 检测开播，再带 Cookie 换原画流开录
            state["live"] = True
            with self.assertLogs("douyincut.live-monitor", level="INFO") as start_logs:
                worker.run_once(now=1025)
            self.assertEqual(fetch_cookies, [None, None, "ttwid=good-ttwid; sessionid=secret-token"])
            self.assertEqual(started_urls, ["http://cdn.example/stream_or4.flv?sign=authed"])
            self.assertTrue(any("1080x1920@60fps" in line and "鉴权=已带登录Cookie" in line for line in start_logs.output))

            # 3. 录制中继续轮询：不再带 Cookie
            worker.run_once(now=1050)
            self.assertEqual(fetch_cookies, [None, None, "ttwid=good-ttwid; sessionid=secret-token", None])

            # 4. 录制异常退出进入重连退避，到期续录时带 Cookie；若此时 Cookie 失效，直接沿用第 1 步未登录流（不再多发第 3 次请求）
            procs[0].returncode = 1
            worker.run_once(now=1055)  # 触发 _end_recorder 并设置 next_retry_at=1065（不发网络请求）
            self.assertEqual(len(fetch_cookies), 4)

            state["cookie_fail"] = True
            with self.assertLogs("douyincut.live-monitor", level="INFO") as reconnect_logs:
                worker.run_once(now=1066)
            # 仅新增 2 次：先无 Cookie 轮询，再带 Cookie 尝试（失败后直接复用未登录流，不发第 3 次）
            self.assertEqual(
                fetch_cookies[4:],
                [None, "ttwid=good-ttwid; sessionid=secret-token"],
            )
            self.assertEqual(started_urls[-1], "http://cdn.example/stream_hd.flv?sign=anon")
            self.assertTrue(any("720x1280@30fps" in line and "鉴权=Cookie失效已回退未登录" in line for line in reconnect_logs.output))

    def test_recorder_exit_code_distinguishes_failure_and_clean_close(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-exit-diagnostic", "room")

        class Process:
            stdin = None

            def __init__(self, returncode):
                self.pid = 4000 + returncode
                self.returncode = returncode

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return self.returncode

        worker = LiveMonitorWorker(self.settings, resolver=object())
        failed_session = self.live.start_session(
            monitor["id"], self.settings.data_dir / "recordings" / "live" / monitor["id"] / "failed"
        )
        failed_log = self.settings.data_dir / "recordings" / "live" / monitor["id"] / failed_session / "ffmpeg.log"
        failed_log.parent.mkdir(parents=True, exist_ok=True)
        failed_log.write_text("[warning] network read failed https://media.example/live?token=secret\n", encoding="utf-8")
        worker.processes[monitor["id"]] = (Process(17), failed_session)
        worker._end_recorder(monitor, "error")

        failed = self.live.recording_session(monitor["id"], failed_session)
        self.assertEqual(failed["status"], "failed")
        monitor_after_failure = self.live.monitor(monitor["id"])
        self.assertTrue(monitor_after_failure["retry_blocked"])
        self.assertIn("退出码 17", monitor_after_failure["error"])
        self.assertIn("network read failed", monitor_after_failure["error"])
        self.assertNotIn("token=secret", monitor_after_failure["error"])
        self.assertNotIn("token=secret", failed_log.read_text(encoding="utf-8"))

        clean_session = self.live.start_session(
            monitor["id"], self.settings.data_dir / "recordings" / "live" / monitor["id"] / "clean"
        )
        worker.processes[monitor["id"]] = (Process(0), clean_session)
        worker._end_recorder(monitor, "error")
        clean = self.live.recording_session(monitor["id"], clean_session)
        self.assertEqual(clean["status"], "stopped")
        self.assertFalse(self.live.monitor(monitor["id"])["retry_blocked"])

    def test_python_product_listener_records_confirmed_events_in_formal_timeline(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-shadow", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "shadow-recording")
        from types import SimpleNamespace
        from threading import Event
        from app.douyin_product_events.protocol import ProductChangeEvent

        confirmed = ProductChangeEvent(9, 1_800_000_002, 1_800_000_001,
                                       "promotion-7", None, None, "live_shopping")
        unverified = ProductChangeEvent(10, 1_800_000_003, 1_800_000_003,
                                        "promotion-8", None, None, "product_change")
        stop_event = Event()
        session = SimpleNamespace(room=SimpleNamespace(room_id="room"), user_agent="test-agent", cookie="")
        self.store.put("config", {"id": "douyin_cookie", "value": "sessionid=from-app-settings"})

        class Preparer:
            def prepare(self, _url): return session
            def close(self): pass

        class Client:
            def __init__(self, on_event, on_state, **_options):
                self.on_event, self.on_state = on_event, on_state
            def start_prepared(self, _session):
                self.on_state("listening", "")
                self.on_event(confirmed)
                self.on_event(unverified)
                stop_event.set()
            def stop(self): pass

        worker = LiveMonitorWorker(self.settings, resolver=object())
        class NameResolver:
            def __init__(self, *_args, **_kwargs): pass
            def lookup(self, _promotion_id): return ""
            def close(self): pass

        with patch("app.douyin_product_events.DouyinWebcastSessionPreparer", return_value=Preparer()) as prepare, \
             patch("app.douyin_product_events.DouyinProductEventClient", Client), \
             patch("app.douyin_product_events.promotions.DouyinPromotionNameResolver", NameResolver):
            worker._run_python_product_listener(monitor["id"], session_id, monitor["url"], stop_event)

        prepare.assert_called_once_with(cookie="sessionid=from-app-settings")

        result = self._session_details()[0]
        self.assertEqual(len(result["product_events"]), 1)
        event = result["product_events"][0]
        self.assertEqual(event["product_name"], "")
        self.assertEqual(event["promotion_id"], "promotion-7")
        self.assertEqual(event["source"], "python_live_shopping")
        self.assertEqual(event["event_time"], confirmed.event_time)
        self.assertEqual(event["received_at"], confirmed.received_at)
        self.assertEqual(result["product_listener"]["status"], "stopped")
        self.assertFalse({"product_shadow", "product_shadow_samples", "product_shadow_events"} & result.keys())

    def test_product_change_events_are_deduplicated_per_session_and_listed_with_listener_state(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-products", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "product-recording")
        event_time, received_at = 1_800_000_000.0, 1_800_000_001.0
        event_id = self.live.record_product_event(
            session_id, event_key="message-1:promotion-22:1", promotion_id="promotion-22",
            product_name="针织开衫", explain_type=1, event_time=event_time, received_at=received_at)
        duplicate_id = self.live.record_product_event(
            session_id, event_key="message-1:promotion-22:1", promotion_id="promotion-22",
            product_name="针织开衫", explain_type=1, event_time=event_time, received_at=received_at)
        self.live.set_product_listener_state(session_id, "listening")
        self.live.stop_session(monitor["id"], session_id)
        other_session = self.live.start_session(monitor["id"], Path(self.temp.name) / "other-recording")
        other_id = self.live.record_product_event(
            other_session, event_key="message-1:promotion-22:1", promotion_id="promotion-22",
            event_time=event_time, received_at=received_at)
        self.assertEqual(event_id, duplicate_id)
        self.assertNotEqual(event_id, other_id)
        sessions = self._session_details()
        by_id = {session["id"]: session for session in sessions}
        self.assertEqual(len(by_id[session_id]["product_events"]), 1)
        self.assertEqual(by_id[session_id]["product_events"][0]["event_time"], event_time)
        self.assertEqual(by_id[session_id]["product_listener"]["status"], "listening")

    def test_product_name_lookup_updates_only_matching_events_without_overwriting_names(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-product-name", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "name-recording")
        self.live.record_product_event(session_id, event_key="m1:p1", promotion_id="p1")
        self.live.record_product_event(session_id, event_key="m2:p2", promotion_id="p2")
        self.live.record_product_event(session_id, event_key="m3:p1", promotion_id="p1",
                                      product_name="用户确认名称")

        self.live.update_product_name(session_id, "p1", "接口商品标题")

        events = self._session_details()[0]["product_events"]
        self.assertEqual(sorted(event["product_name"] for event in events),
                         ["", "接口商品标题", "用户确认名称"])

    def test_monitor_product_catalog_replaces_atomically_and_resolves_names(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-catalog", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "catalog")
        self.live.replace_monitor_products(monitor["id"], {
            "p1": "第一件商品", "p2": "第二件商品",
        })
        self.assertEqual(self.live.product_name(monitor["id"], "p2"), "第二件商品")

        self.live.replace_monitor_products(monitor["id"], {"p3": "更新后的完整目录"})
        self.assertEqual(self.live.product_name(monitor["id"], "p1"), "")
        self.assertEqual(self.live.product_name(monitor["id"], "p3"), "更新后的完整目录")

        self.live.replace_monitor_products(monitor["id"], {})
        self.assertEqual(self.live.product_name(monitor["id"], "p3"), "")

    def test_product_catalog_request_error_is_exposed_and_cleared_after_success(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-catalog-error", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "catalog-error")
        detail = {"summary": "请求失败", "response": {"http_status": 403}}
        self.live.set_product_catalog_error(session_id, detail)
        listed = self._session_details()[0]["product_catalog_error"]
        self.assertEqual(listed["detail"], detail)
        self.assertTrue(self.live.list_monitors()[0]["sessions"][0]["product_error"])
        self.live.set_product_catalog_error(session_id, None)
        self.assertIsNone(self._session_details()[0]["product_catalog_error"])
        self.assertFalse(self.live.list_monitors()[0]["sessions"][0]["product_error"])
        self.live.set_product_listener_state(session_id, "error", "连接失败")
        self.assertTrue(self.live.list_monitors()[0]["sessions"][0]["product_error"],
                        "a broken product connection is flagged without reading session detail")
        self.live.set_product_listener_state(session_id, "listening")
        self.assertFalse(self.live.list_monitors()[0]["sessions"][0]["product_error"])

    def test_product_listener_retry_is_persisted_for_live_session_and_rejects_other_states(self):
        monitor = self.live.create_monitor("https://live.douyin.com/retry-product", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "retry-product")
        self.live.set_product_listener_state(session_id, "error", "商品消息连接中断")
        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}/product-listener/retry"
        requested = self.client.post(url, headers=self.headers)
        self.assertEqual(requested.status_code, 202, requested.text)
        self.assertEqual(requested.json()["state"], "retrying")
        self.assertEqual(self._session_details()[0]["product_listener"]["status"], "retrying")
        duplicate = self.client.post(url, headers=self.headers)
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        requests = self.live.take_product_listener_retries()
        self.assertGreater(requests[0].pop("requested"), 0)
        self.assertEqual(requests, [{"session_id": session_id, "monitor_id": monitor["id"], "refresh_catalog": 0, "reconnect": 1}])
        self.live.stop_session(monitor["id"], session_id)
        stopped = self.client.post(url, headers=self.headers)
        self.assertEqual(stopped.status_code, 409, stopped.text)

    def test_live_store_rejects_incomplete_current_schema_before_monitor_cycle(self):
        with self.store.connection() as conn:
            conn.execute("ALTER TABLE live_product_listener_retries DROP COLUMN refresh_catalog")
        with self.assertRaisesRegex(RuntimeError, "live_product_listener_retries.*refresh_catalog"):
            LiveStore(self.store)
        with self.store.connection() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(live_product_listener_retries)")}
        self.assertNotIn("refresh_catalog", columns, "startup validation must not migrate the database")

    def test_live_store_rejects_incomplete_merged_clip_table(self):
        with self.store.connection() as conn:
            conn.execute("ALTER TABLE live_merged_product_clips DROP COLUMN error")
        with self.assertRaisesRegex(RuntimeError, "合并商品片段表结构不完整"):
            LiveStore(self.store)

    def test_live_worker_restarts_only_the_product_listener_for_retry_request(self):
        monitor = self.live.create_monitor("https://live.douyin.com/retry-product-worker", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "retry-product-worker")
        self.live.set_product_catalog_error(session_id, {"summary": "请求失败"})
        self.live.request_product_listener_retry(monitor["id"], session_id)
        with patch.object(LiveMonitorWorker, "_recover_interrupted_sessions"):
            worker = LiveMonitorWorker(self.settings, resolver=object())
        worker.processes[monitor["id"]] = (object(), session_id)
        with patch.object(worker, "_start_python_product_listener") as restart:
            worker._process_product_listener_retries()
        restart.assert_called_once_with(self.live.monitor(monitor["id"]), session_id, refresh_catalog=True)
        self.assertIn(monitor["id"], worker.processes, "retrying product events must not stop recording")
        self.assertEqual(self.live.take_product_listener_retries(), [])

    def test_automatic_product_retry_backoff_and_stable_reset(self):
        from types import SimpleNamespace
        monitor = self.live.create_monitor("https://live.douyin.com/automatic-retry", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "automatic-retry")
        with patch.object(LiveMonitorWorker, "_recover_interrupted_sessions"):
            worker = LiveMonitorWorker(self.settings, resolver=object())
        monitor_id = monitor["id"]
        dead_thread = SimpleNamespace(is_alive=lambda: False)
        worker.product_threads[monitor_id] = (dead_thread, None, session_id)
        with patch("app.live_monitoring.service.time.monotonic", return_value=100), \
             patch("app.live_monitoring.service.random.uniform", return_value=1), \
             patch.object(worker, "_start_python_product_listener") as restart:
            worker._process_automatic_product_retry(monitor, session_id)
            restart.assert_called_once_with(monitor, session_id)
            worker.product_threads[monitor_id] = (SimpleNamespace(is_alive=lambda: False), None, session_id)
            worker._process_automatic_product_retry(monitor, session_id)
            self.assertEqual(worker.product_retry_state[monitor_id]["due"], 105)
            self.assertIn("间隔约 5 秒", self._session_details()[0]["product_listener"]["detail"])
            worker._process_automatic_product_retry(monitor, session_id)
            self.assertEqual(restart.call_count, 1)
        with patch("app.live_monitoring.service.time.monotonic", return_value=105), \
             patch.object(worker, "_start_python_product_listener") as restart:
            worker._process_automatic_product_retry(monitor, session_id)
            restart.assert_called_once_with(monitor, session_id)
        worker.product_threads[monitor_id] = (SimpleNamespace(is_alive=lambda: True), None, session_id)
        with patch("app.live_monitoring.service.time.time", return_value=100):
            self.live.set_product_listener_state(session_id, "listening")
        with patch("app.live_monitoring.service.time.time", return_value=160):
            worker._process_automatic_product_retry(monitor, session_id)
        self.assertEqual(worker.product_retry_state[monitor_id]["failures"], 0)

    def test_automatic_product_retry_delays_are_bounded_and_start_failures_retry(self):
        monitor = self.live.create_monitor("https://live.douyin.com/retry-failures", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "retry-failures")
        with patch.object(LiveMonitorWorker, "_recover_interrupted_sessions"):
            worker = LiveMonitorWorker(self.settings, resolver=object())
        with patch("app.live_monitoring.service.time.monotonic", return_value=100), \
             patch("app.live_monitoring.service.random.uniform", return_value=1), \
             patch.object(worker, "_start_python_product_listener", side_effect=RuntimeError):
            worker._process_automatic_product_retry(monitor, session_id)
            for expected in (5, 10, 20, 40, 60, 60):
                worker._process_automatic_product_retry(monitor, session_id)
                self.assertEqual(worker.product_retry_state[monitor["id"]]["due"], 100 + expected)
                worker.product_retry_state[monitor["id"]]["due"] = 100
                worker._process_automatic_product_retry(monitor, session_id)

    def test_stopped_worker_does_not_process_product_retries(self):
        import threading

        with patch.object(LiveMonitorWorker, "_recover_interrupted_sessions"):
            worker = LiveMonitorWorker(self.settings, resolver=object())
        stop = threading.Event()
        stop.set()
        with patch.object(worker, "_process_product_listener_retries") as retry:
            worker.run_once(stop=stop)
        retry.assert_not_called()

    def test_manual_product_retry_cancels_pending_automatic_retry(self):
        from types import SimpleNamespace
        monitor = self.live.create_monitor("https://live.douyin.com/manual-retry", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "manual-retry")
        self.live.set_product_listener_state(session_id, "error", "等待自动重试")
        with patch.object(LiveMonitorWorker, "_recover_interrupted_sessions"):
            worker = LiveMonitorWorker(self.settings, resolver=object())
        worker.product_threads[monitor["id"]] = (SimpleNamespace(is_alive=lambda: False), None, session_id)
        worker.product_retry_state[monitor["id"]] = {"session_id": session_id, "failures": 2, "thread": None, "due": 999}
        self.live.request_product_listener_retry(monitor["id"], session_id)
        with patch.object(worker, "_start_python_product_listener") as restart:
            worker._process_product_listener_retries()
        restart.assert_called_once()
        self.assertIsNone(worker.product_retry_state[monitor["id"]]["due"])

    def test_current_product_snapshot_is_listed_and_name_lookup_updates_it(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-current-product", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "current-product")
        self.live.set_current_product(
            session_id, promotion_id="p-current", event_time=100, received_at=101,
            product_name="初始商品名",
        )

        session = self._session_details()[0]
        self.assertEqual(session["current_product"]["promotion_id"], "p-current")
        self.assertEqual(session["current_product"]["product_name"], "初始商品名")
        self.assertEqual(session["product_events"], [])

        self.live.update_product_name(session_id, "p-current", "当前商品标题")
        session = self._session_details()[0]
        self.assertEqual(session["current_product"]["product_name"], "初始商品名")

        self.live.set_current_product(
            session_id, promotion_id="p-next", event_time=200, received_at=201,
        )
        session = self._session_details()[0]
        self.assertEqual(session["current_product"]["promotion_id"], "p-next")
        self.assertEqual(session["current_product"]["product_name"], "")

    def test_current_product_changes_create_and_close_product_periods(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-product-periods", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "periods")
        with self.store.connection() as conn:
            started = conn.execute("SELECT started FROM live_sessions WHERE id=?", (session_id,)).fetchone()[0] - 30
            conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
        self.live.set_current_product(session_id, promotion_id="p1", event_time=started + 1,
                                      received_at=started + 1, product_name="第一件")
        self.live.set_current_product(session_id, promotion_id="p1", event_time=started + 2,
                                      received_at=started + 2, product_name="第一件")
        self.live.set_current_product(session_id, promotion_id="p2", event_time=started + 5,
                                      received_at=started + 5, product_name="第二件")
        self.live.set_current_product(session_id, promotion_id="stale", event_time=started + 3,
                                      received_at=started + 3, product_name="过期商品")
        self.live.stop_session(monitor["id"], session_id)

        with self.store.connection() as conn:
            periods = [dict(row) for row in conn.execute(
                "SELECT * FROM live_product_periods WHERE session_id=? ORDER BY started", (session_id,))]
        self.assertEqual([period["promotion_id"] for period in periods], ["p1", "p2"])
        self.assertEqual(periods[0]["started"], started)
        self.assertEqual(periods[0]["ended"], started + 5)
        self.assertGreaterEqual(periods[1]["ended"], periods[1]["started"])

    def _two_segment_session(self, name: str):
        """Session with two 20 s segments and products switching at 5 s and 25 s."""
        monitor = self.live.create_monitor(f"https://live.douyin.com/{name}", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / name)
        with self.store.connection() as conn:
            started = conn.execute("SELECT started FROM live_sessions WHERE id=?", (session_id,)).fetchone()[0] - 60
            conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
        directory = self.settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
        directory.mkdir(parents=True, exist_ok=True)
        segment_ids = []
        for index in (1, 2):
            path = directory / f"raw-{index - 1:06d}.ts"
            path.write_bytes(b"raw-recording")
            segment_ids.append(self.live.upsert_segment(session_id, path, index, "completed",
                                                        path.stat().st_size, 20_000_000))
        for offset, promotion_id, name_ in ((0, "p1", "针织开衫"), (5, "p2", "半身裙"), (25, "p3", "风衣")):
            self.live.set_current_product(session_id, promotion_id=promotion_id, event_time=started + offset,
                                          received_at=started + offset, product_name=name_)
        self.live.stop_session(monitor["id"], session_id)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_product_periods SET ended=? WHERE session_id=? AND promotion_id='p3'",
                         (started + 40, session_id))
        return monitor, session_id, segment_ids

    def _repeated_product_session(self, name: str):
        monitor, session_id, segments = self._two_segment_session(name)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_product_periods SET promotion_id='p1',product_name='针织开衫' "
                         "WHERE session_id=? AND promotion_id='p3'", (session_id,))
            period_ids = [row[0] for row in conn.execute(
                "SELECT id FROM live_product_periods WHERE session_id=? AND promotion_id='p1' ORDER BY started",
                (session_id,),
            )]
        return monitor, session_id, segments, period_ids

    def test_merge_api_only_accepts_same_product_lectures_and_keeps_chronological_sources(self):
        monitor, session_id, _segments, period_ids = self._repeated_product_session("merge-api")
        response = self.client.post(
            f"/api/v1/live/sessions/{session_id}/product-clips/merge",
            headers=self.headers, json={"period_ids": period_ids},
        )
        self.assertEqual(response.status_code, 202, response.text)
        payload = response.json()["payload"]
        self.assertEqual(payload["period_ids"], period_ids)
        self.assertEqual([window["period_id"] for window in payload["windows"]], period_ids)
        other_period = self._period_id(session_id, "p2")
        invalid = self.client.post(
            f"/api/v1/live/sessions/{session_id}/product-clips/merge",
            headers=self.headers, json={"period_ids": [period_ids[0], other_period]},
        )
        self.assertEqual(invalid.status_code, 409)
        self.assertIn("同一商品 ID", invalid.json()["detail"])

    def test_merge_requires_scoped_confirmation_for_missing_sources(self):
        _monitor, session_id, (first, _second), period_ids = self._repeated_product_session("merge-missing")
        with self.store.connection() as conn:
            path = conn.execute("SELECT path FROM live_segments WHERE id=?", (first,)).fetchone()[0]
            Path(path).unlink()
        url = f"/api/v1/live/sessions/{session_id}/product-clips/merge"
        confirmation = self.client.post(url, headers=self.headers, json={"period_ids": period_ids})
        self.assertEqual(confirmation.status_code, 202, confirmation.text)
        result = confirmation.json()
        self.assertEqual(result["state"], "confirmation_required")
        missing = result["missing_sources"]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["period_id"], period_ids[0])
        accepted = self.client.post(url, headers=self.headers, json={
            "period_ids": period_ids,
            "confirmed_missing_sources": [f"{missing[0]['period_id']}:{missing[0]['segment_id']}"],
        })
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual({window["period_id"] for window in accepted.json()["payload"]["windows"]}, {period_ids[1]})

    def test_merged_output_preserves_single_clip_and_exposes_all_source_lectures(self):
        from app.live_monitoring.service import generate_period_product_clips
        monitor, session_id, _segments, period_ids = self._repeated_product_session("merge-output")
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value=fake_video_info(20_000_000))):
            single = self.live.request_period_product_clips(period_ids[0], [])
            self.assertEqual(generate_period_product_clips(self.store, self.settings, single["payload"])["created"], 1)
            with self.store.connection() as conn:
                conn.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (single["id"],))
            merged = self.live.request_merged_product_clip(session_id, period_ids, [])
            result = generate_period_product_clips(self.store, self.settings, merged["payload"])
        self.assertEqual(result["created"], 1)
        clips = self.live.recording_session(monitor["id"], session_id)["product_clips"]
        self.assertEqual(len(clips), 2)
        combined = next(clip for clip in clips if clip["clip_kind"] == "merged")
        self.assertEqual([source["id"] for source in combined["source_periods"]], period_ids)
        self.assertEqual(combined["duration_us"], 20_000_000)
        self.assertNotEqual(combined["path"], next(clip["path"] for clip in clips if clip["clip_kind"] == "single"))
        import_job = self.live.import_product_clip(combined["id"])
        self.assertEqual(import_job["payload"]["live_product_clip_id"], combined["id"])
        self.store.put("asset", {"id": "asset-merged"})
        self.live.finish_product_clip_import(combined["id"], "asset-merged")
        imported = self.live.recording_session(monitor["id"], session_id)["product_clips"]
        merged = next(clip for clip in imported if clip["id"] == combined["id"])
        self.assertEqual(merged["status"], "imported")
        self.assertEqual(merged["project_status"], "roughcut_pending")
        self.assertIsNone(next(clip for clip in imported if clip["clip_kind"] == "single")["project_status"])
        deleted = self.live.delete_product_clip(combined["id"], self.settings.data_dir / "recordings" / "live")
        self.assertTrue(deleted["project_file_retained"])
        self.assertTrue(Path(combined["path"]).is_file())

    def test_stopping_recording_no_longer_generates_product_clips_automatically(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-no-auto-clips", "room")
        self.assertFalse(hasattr(LiveMonitorWorker(self.settings, resolver=object()), "clip_executor"))
        self.assertEqual(self.live.list_monitors()[0]["id"], monitor["id"])

    def test_split_completion_notification_follows_the_monitor_setting(self):
        from app.worker import Worker

        monitor, session_id, _segments = self._two_segment_session("split-notification")
        period_id = self._period_id(session_id, "p2")
        worker = Worker(self.settings)
        with patch("app.live_monitoring.notifications.show_toast") as toast:
            worker._notify_live_product_split({"period_id": period_id})
            toast.assert_called_once_with(
                "room 商品切分完成",
                "商品视频片段已生成，点击查看直播监控",
                action={"kind": "live-monitoring", "roomId": monitor["id"], "sessionId": session_id},
            )

            toast.reset_mock()
            self.live.update_settings(monitor["id"], LiveMonitorSettings(notify_split_complete=False))
            worker._notify_live_product_split({"period_id": period_id})
            toast.assert_not_called()

    def _period_id(self, session_id, promotion_id="p1"):
        with self.store.connection() as conn:
            return conn.execute("SELECT id FROM live_product_periods WHERE session_id=? AND promotion_id=? ORDER BY started LIMIT 1",
                                (session_id, promotion_id)).fetchone()[0]

    def _generate_test_period(self, session_id, promotion_id="p1"):
        from app.live_monitoring.service import generate_period_product_clips
        job = self.live.request_period_product_clips(self._period_id(session_id, promotion_id), [])
        result = generate_period_product_clips(self.store, self.settings, job["payload"])
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (job["id"],))
        return result

    def test_split_one_lecture_across_segments_and_repeated_click_is_idempotent(self):
        from app.live_monitoring.service import generate_period_product_clips
        monitor, session_id, (first, second) = self._two_segment_session("period-split")
        period_id = self._period_id(session_id, "p2")
        url = f"/api/v1/live/product-periods/{period_id}/product-clips"
        queued = self.client.post(url, headers=self.headers, json={})
        repeated = self.client.post(url, headers=self.headers, json={})
        self.assertEqual(queued.status_code, 202, queued.text)
        self.assertEqual(queued.json()["id"], repeated.json()["id"])
        for segment_id in (first, second):
            denied = self.client.delete(f"/api/v1/live/segments/{segment_id}", headers=self.headers)
            self.assertEqual(denied.status_code, 409, denied.text)
        competing = self.client.post(f"/api/v1/live/product-periods/{self._period_id(session_id)}/product-clips",
                                     headers=self.headers, json={})
        self.assertEqual(competing.status_code, 409)
        calls = []
        def write_clip(args, **kwargs):
            if "-ss" in args:
                calls.append(args)
            return fake_media_process(args, **kwargs)
        with (patch("app.media.processing.run_process", side_effect=write_clip),
              patch("app.media.processing.probe", return_value=fake_video_info())):
            result = generate_period_product_clips(self.store, self.settings, queued.json()["payload"])
        self.assertEqual(result, {"period_id": period_id, "created": 1, "skipped": 0, "failed": 0})
        self.assertEqual(len(calls), 1)
        args = calls[0]
        self.assertEqual([float(args[i+1]) for i, arg in enumerate(args) if arg == "-ss"], [5.0, 0.0])
        self.assertEqual([float(args[i+1]) for i, arg in enumerate(args) if arg == "-t"], [15.0, 5.0, 20.0])
        session = self.live.recording_session(monitor["id"], session_id)
        self.assertEqual({clip["promotion_id"] for clip in session["product_clips"]}, {"p2"})
        self.assertEqual(len(session["product_clips"]), 1)
        self.assertEqual({source["clip_id"] for source in next(
            period for period in session["product_periods"] if period["id"] == period_id
        )["sources"]}, {session["product_clips"][0]["id"]})
        self.assertTrue(all(segment["splitting"] for segment in session["segments"]))
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (queued.json()["id"],))
        noop = self.client.post(url, headers=self.headers, json={})
        self.assertEqual(noop.json()["state"], "noop")

    def test_selected_range_crossing_source_boundary_generates_one_video(self):
        from app.live_monitoring.service import generate_period_product_clips
        monitor, session_id, _segments = self._two_segment_session("one-selected-video")
        period_id = self._period_id(session_id, "p2")
        with self.store.connection() as conn:
            started = conn.execute("SELECT started FROM live_product_periods WHERE id=?", (period_id,)).fetchone()[0]
        job = self.live.request_period_product_clips(period_id, [], started + 7, started + 19)
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value=fake_video_info(12_000_000))):
            result = generate_period_product_clips(self.store, self.settings, job["payload"])
        clips = self.live.recording_session(monitor["id"], session_id)["product_clips"]
        self.assertEqual(result["created"], 1)
        self.assertEqual(len(clips), 1)
        self.assertEqual((clips[0]["start"], clips[0]["end"]), (started + 7, started + 19))
        self.assertEqual(clips[0]["duration_us"], 12_000_000)

    def test_split_accepts_custom_range_inside_one_lecture(self):
        monitor, session_id, _segments = self._two_segment_session("period-range")
        period_id = self._period_id(session_id, "p2")
        with self.store.connection() as conn:
            period = conn.execute("SELECT started,ended FROM live_product_periods WHERE id=?", (period_id,)).fetchone()
        response = self.client.post(
            f"/api/v1/live/product-periods/{period_id}/product-clips",
            headers=self.headers,
            json={"start": period["started"] + 7, "end": period["started"] + 19},
        )
        self.assertEqual(response.status_code, 202, response.text)
        payload = response.json()["payload"]
        self.assertEqual(payload["selection"]["end"] - payload["selection"]["start"], 12)
        self.assertEqual([(round(window["clip_start"], 1), round(window["clip_end"], 1)) for window in payload["windows"]], [(12.0, 20.0), (0.0, 4.0)])

    def test_split_rejects_range_outside_lecture_or_shorter_than_one_second(self):
        _monitor, session_id, _segments = self._two_segment_session("period-range-invalid")
        period_id = self._period_id(session_id, "p2")
        with self.store.connection() as conn:
            period = conn.execute("SELECT started,ended FROM live_product_periods WHERE id=?", (period_id,)).fetchone()
        url = f"/api/v1/live/product-periods/{period_id}/product-clips"
        outside = self.client.post(url, headers=self.headers, json={"start": period["started"] - 1, "end": period["ended"]})
        short = self.client.post(url, headers=self.headers, json={"start": period["started"], "end": period["started"] + .5})
        self.assertEqual(outside.status_code, 409)
        self.assertEqual(short.status_code, 409)

    def test_current_lecture_cuts_sealed_part_then_supplements_newly_sealed_source(self):
        _monitor, session_id, (first, second) = self._two_segment_session("period-supplement")
        period_id = self._period_id(session_id, "p2")
        with self.store.connection() as conn:
            conn.execute("DELETE FROM live_product_periods WHERE session_id=? AND promotion_id='p3'", (session_id,))
            conn.execute("UPDATE live_product_periods SET ended=NULL WHERE id=?", (period_id,))
            conn.execute("UPDATE live_sessions SET status='recording',ended=NULL WHERE id=?", (session_id,))
            conn.execute("UPDATE live_segments SET status='recording',duration_us=NULL WHERE id=?", (second,))
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value={"duration_us": 5_000_000})):
            first_result = self._generate_test_period(session_id, "p2")
            self.assertEqual(first_result["created"], 1)
            with self.store.connection() as conn:
                conn.execute("UPDATE live_segments SET status='completed',duration_us=20000000 WHERE id=?", (second,))
            second_result = self._generate_test_period(session_id, "p2")
            self.assertEqual(second_result["created"], 1)
        with self.store.connection() as conn:
            rows = conn.execute("SELECT segment_id FROM live_segment_product_clips WHERE period_id=?", (period_id,)).fetchall()
        self.assertEqual({row["segment_id"] for row in rows}, {first, second})

    def test_deleted_source_preserves_lecture_mapping_and_requires_partial_confirmation(self):
        monitor, session_id, (first, second) = self._two_segment_session("period-delete")
        period_id = self._period_id(session_id, "p2")
        deleted = self.client.delete(f"/api/v1/live/segments/{first}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200)
        session = self.live.recording_session(monitor["id"], session_id)
        self.assertEqual([segment["segment_index"] for segment in session["segments"]], [2])
        self.assertEqual(len(session["product_periods"]), 3)
        plan = self.client.get(f"/api/v1/live/product-periods/{period_id}/split-plan", headers=self.headers).json()
        self.assertEqual([(s["segment_index"], s["state"]) for s in plan["sources"]], [(1, "deleted"), (2, "ready")])
        self.assertEqual(plan["sources"][1]["clip_start"], 0)
        self.assertEqual(plan["sources"][1]["clip_end"], 5)
        url = f"/api/v1/live/product-periods/{period_id}/product-clips"
        confirmation = self.client.post(url, headers=self.headers, json={}).json()
        self.assertEqual(confirmation["state"], "confirmation_required")
        self.assertEqual(confirmation["available_count"], 1)
        queued = self.client.post(url, headers=self.headers, json={"confirmed_missing_segment_ids": [first]})
        self.assertEqual([window["segment_id"] for window in queued.json()["payload"]["windows"]], [second])
        # Deleting a previous source does not move a later lecture's local start.
        later = self.live.period_split_plan(self._period_id(session_id, "p3"))
        self.assertEqual(later["sources"][0]["clip_start"], 5)
        missing = self.client.post(f"/api/v1/live/product-periods/{self._period_id(session_id)}/product-clips",
                                   headers=self.headers, json={})
        self.assertEqual(missing.status_code, 409)
        self.assertIn("没有对应", missing.json()["detail"])

    def test_missing_file_and_changed_missing_set_are_rechecked_before_queueing(self):
        _monitor, session_id, (first, second) = self._two_segment_session("period-missing")
        period_id = self._period_id(session_id, "p2")
        with self.store.connection() as conn:
            Path(conn.execute("SELECT path FROM live_segments WHERE id=?", (first,)).fetchone()[0]).unlink()
        confirmation = self.live.request_period_product_clips(period_id, [])
        self.assertEqual(confirmation["missing_segments"][0]["state"], "missing")
        with self.store.connection() as conn:
            Path(conn.execute("SELECT path FROM live_segments WHERE id=?", (second,)).fetchone()[0]).unlink()
        with self.assertRaisesRegex(ValueError, "没有对应"):
            self.live.request_period_product_clips(period_id, [first])

    def test_same_product_returning_is_a_separate_lecture_and_short_intersections_are_skipped(self):
        monitor, session_id, _segments = self._two_segment_session("period-repeat")
        with self.store.connection() as conn:
            started = conn.execute("SELECT started FROM live_sessions WHERE id=?", (session_id,)).fetchone()[0]
            conn.execute("UPDATE live_product_periods SET ended=? WHERE session_id=? AND promotion_id='p1'", (started + .5, session_id))
        self.live.set_current_product(session_id, promotion_id="p1", received_at=started+41, event_time=started+41)
        session = self.live.recording_session(monitor["id"], session_id)
        self.assertEqual(len([p for p in session["product_periods"] if p["promotion_id"] == "p1"]), 2)
        self.assertEqual(session["product_periods"][0]["promotion_id"], "p1")
        response = self.live.request_period_product_clips(self._period_id(session_id), [])
        self.assertEqual(response["state"], "noop")
        self.assertIn("至少 1 秒", response["message"])

    def test_failed_internal_piece_fails_whole_selection_and_retry_generates_one_video(self):
        from app.live_monitoring.service import generate_period_product_clips
        monitor, session_id, _segments = self._two_segment_session("period-retry")
        period_id = self._period_id(session_id, "p2")
        job = self.live.request_period_product_clips(period_id, [])
        def fail_second_piece(args, **kwargs):
            if args.count("-ss") == 2:
                raise RuntimeError("模拟第二个来源解码失败")
            return fake_media_process(args, **kwargs)
        with (patch("app.media.processing.run_process", side_effect=fail_second_piece),
              patch("app.media.processing.probe", return_value=fake_video_info())):
            with self.assertRaisesRegex(RuntimeError, "模拟第二个来源解码失败"):
                generate_period_product_clips(self.store, self.settings, job["payload"])
        before = self.live.recording_session(monitor["id"], session_id)["product_clips"]
        self.assertEqual(len(before), 1)
        self.assertFalse(Path(before[0]["path"]).exists())
        self.assertFalse(list(Path(before[0]["path"]).parent.glob(".product-clip-*")))
        failed_clip = next(clip for clip in before if clip["status"] == "failed")
        self.assertIn("模拟第二个来源解码失败", failed_clip["error"])
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (job["id"],))
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value=fake_video_info())):
            retried = self._generate_test_period(session_id, "p2")
        self.assertEqual(retried["created"], 1)
        after = self.live.recording_session(monitor["id"], session_id)["product_clips"]
        self.assertEqual({clip["id"] for clip in before}, {clip["id"] for clip in after})
        self.assertTrue(all(clip["status"] == "completed" and not clip["error"] for clip in after))

    def test_unmappable_source_is_rejected_instead_of_estimating_offsets(self):
        _monitor, session_id, (first, _second) = self._two_segment_session("period-unknown-time")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET duration_us=NULL WHERE id=?", (first,))
        with self.assertRaisesRegex(ValueError, "时长未知"):
            self.live.request_period_product_clips(self._period_id(session_id, "p2"), [])
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET duration_us=20000000 WHERE id=?", (first,))
            conn.execute("UPDATE live_segments SET duration_us=NULL WHERE id=?", (_second,))
        # A broken later source does not prevent cutting an earlier complete lecture.
        self.assertFalse(self.live.period_split_plan(self._period_id(session_id))["mapping_error"])
        self.assertEqual(self.live.request_period_product_clips(self._period_id(session_id), [])["state"], "queued")

    def test_segment_scan_skips_stable_rows_and_preserves_concurrent_changes(self):
        monitor, session, (first, second) = self._two_segment_session("scan-race")
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with patch.object(worker.live, "upsert_segment") as upsert, \
                patch.object(worker.live, "refresh_sealed_size") as refresh:
            worker._scan_segments(monitor["id"], session, final=True)
            upsert.assert_not_called()
            refresh.assert_not_called()

        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='importing',size_bytes=1 WHERE session_id=?", (session,))
        stale = worker.live.session_segment_states(session)
        self.live.retry_import(first)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='deleted',size_bytes=0 WHERE id=?", (second,))
        with patch.object(worker.live, "session_segment_states", return_value=stale):
            worker._scan_segments(monitor["id"], session, final=True)
        rows = {r["id"]: r for r in worker.live.session_segment_states(session).values()}
        self.assertEqual((rows[first]["status"], rows[first]["size_bytes"]), ("completed", len(b"raw-recording")))
        self.assertEqual((rows[second]["status"], rows[second]["size_bytes"]), ("deleted", 0))

    def test_segment_scanner_retries_duration_after_transient_probe_failure(self):
        monitor, session_id, (first, second) = self._two_segment_session("period-probe-retry")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='recording',duration_us=NULL WHERE session_id=?",
                         (session_id,))
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with (patch("app.media.processing.probe", side_effect=RuntimeError("temporary probe failure")),
              patch("app.live_monitoring.service.time.monotonic", return_value=100)):
            worker._scan_segments(monitor["id"], session_id)
        period_id = self._period_id(session_id, "p2")
        self.assertIn("时长未知", self.live.period_split_plan(period_id)["mapping_error"])
        with (patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)) as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=161)):
            worker._scan_segments(monitor["id"], session_id)
        self.assertEqual(self.live.period_split_plan(period_id)["mapping_error"], "")
        probe.assert_called_once()
        with self.store.connection() as conn:
            row = conn.execute("SELECT status,duration_us FROM live_segments WHERE id=?", (first,)).fetchone()
            active = conn.execute("SELECT status,duration_us FROM live_segments WHERE id=?", (second,)).fetchone()
        self.assertEqual(tuple(row), ("completed", 20_000_000))
        self.assertEqual(tuple(active), ("recording", None))

    def test_worker_repairs_unknown_duration_in_ended_session(self):
        monitor, session_id, (first, _second) = self._two_segment_session("period-duration-repair")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='failed',duration_us=NULL WHERE id=?", (first,))
        worker = LiveMonitorWorker(self.settings, resolver=object())
        period_id = self._period_id(session_id, "p2")
        self.assertIn("时长未知", self.live.period_split_plan(period_id)["mapping_error"])
        with (patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)) as probe,
              patch.object(worker, "_resolve", new_callable=AsyncMock, return_value={"is_live": False})):
            worker.run_once()
        probe.assert_called_once()
        self.assertEqual(self.live.period_split_plan(period_id)["mapping_error"], "")
        self.assertEqual(self.live.request_period_product_clips(period_id, [])["state"], "queued")
        session = self.live.recording_session(monitor["id"], session_id)
        self.assertEqual(session["status"], "stopped")
        self.assertEqual(session["end_time_source"], "observed")

    def test_duration_repair_cooldown_does_not_block_other_unknown_segments(self):
        _monitor, session_id, (first, second) = self._two_segment_session("duration-repair-cooldown")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='failed',duration_us=NULL WHERE session_id=?",
                         (session_id,))
            paths = {row["id"]: Path(row["path"]) for row in conn.execute(
                "SELECT id,path FROM live_segments WHERE session_id=?", (session_id,))}
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with (patch("app.media.processing.probe", side_effect=RuntimeError("damaged file")) as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=100)):
            worker._retry_unknown_segment_duration()
        probe.assert_called_once_with(paths[first], self.settings, timeout=5)
        with (patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)) as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=110)):
            worker._retry_unknown_segment_duration()
        probe.assert_called_once_with(paths[second], self.settings, timeout=5)
        with (patch("app.media.processing.probe") as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=159)):
            worker._retry_unknown_segment_duration()
        probe.assert_not_called()
        with (patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)) as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=160)):
            worker._retry_unknown_segment_duration()
        probe.assert_called_once_with(paths[first], self.settings, timeout=5)
        self.assertEqual(self.live.period_split_plan(self._period_id(session_id, "p2"))["mapping_error"], "")

    def test_duration_repair_preserves_import_state_references_and_end_times(self):
        _monitor, session_id, (first, second) = self._two_segment_session("duration-repair-imported")
        with self.store.connection() as conn:
            for segment_id, status in ((first, "imported"), (second, "importing")):
                conn.execute("UPDATE live_segments SET status=?,duration_us=NULL,asset_id=?,import_job_id=? WHERE id=?",
                             (status, "asset-" + segment_id, "job-" + segment_id, segment_id))
            before = [dict(row) for row in conn.execute(
                "SELECT * FROM live_segments WHERE session_id=? ORDER BY segment_index", (session_id,))]
            session_before = dict(conn.execute("SELECT * FROM live_sessions WHERE id=?", (session_id,)).fetchone())
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)):
            worker._retry_unknown_segment_duration()
            worker._retry_unknown_segment_duration()
        with self.store.connection() as conn:
            after = [dict(row) for row in conn.execute(
                "SELECT * FROM live_segments WHERE session_id=? ORDER BY segment_index", (session_id,))]
            session_after = dict(conn.execute("SELECT * FROM live_sessions WHERE id=?", (session_id,)).fetchone())
        self.assertEqual(after, [dict(row, duration_us=20_000_000) for row in before])
        self.assertEqual(session_after, session_before)

    def test_final_segment_scan_retries_immediately_despite_probe_cooldown(self):
        monitor, session_id, _segments = self._two_segment_session("duration-final-retry")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='recording',duration_us=NULL WHERE session_id=?",
                         (session_id,))
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with (patch("app.media.processing.probe", side_effect=RuntimeError("temporary failure")),
              patch("app.live_monitoring.service.time.monotonic", return_value=100)):
            worker._scan_segments(monitor["id"], session_id)
        with (patch("app.media.processing.probe", return_value=fake_video_info(20_000_000)) as probe,
              patch("app.live_monitoring.service.time.monotonic", return_value=101)):
            worker._scan_segments(monitor["id"], session_id, final=True)
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(self.live.period_split_plan(self._period_id(session_id, "p2"))["mapping_error"], "")

    def test_duration_repair_skips_deleted_missing_and_outside_recording_files(self):
        _monitor, session_id, (first, second) = self._two_segment_session("duration-repair-missing")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='deleted',duration_us=NULL WHERE id=?", (first,))
            conn.execute("UPDATE live_segments SET duration_us=NULL WHERE id=?", (second,))
            Path(conn.execute("SELECT path FROM live_segments WHERE id=?", (second,)).fetchone()[0]).unlink()
        worker = LiveMonitorWorker(self.settings, resolver=object())
        with patch("app.media.processing.probe") as probe:
            worker._retry_unknown_segment_duration()
            outside = Path(self.temp.name) / "outside.ts"
            outside.write_bytes(b"not-a-recording-source")
            with self.store.connection() as conn:
                conn.execute("UPDATE live_segments SET path=? WHERE id=?", (str(outside.resolve()), second))
            worker._retry_unknown_segment_duration()
        probe.assert_not_called()
        with self.store.connection() as conn:
            rows = conn.execute("SELECT status,duration_us FROM live_segments WHERE session_id=? ORDER BY segment_index",
                                (session_id,)).fetchall()
        self.assertEqual([tuple(row) for row in rows], [("deleted", None), ("completed", None)])

    def test_segment_scanner_preserves_filename_indices_after_deleting_earlier_source(self):
        monitor, session_id, (first, second) = self._two_segment_session("period-scan")
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value={"duration_us": 5_000_000})):
            self._generate_test_period(session_id)
        self.live.delete_segment(first, self.settings.data_dir / "recordings" / "live")
        worker = LiveMonitorWorker(self.settings, resolver=object())
        worker._scan_segments(monitor["id"], session_id, final=True)
        with self.store.connection() as conn:
            rows = conn.execute("SELECT id,segment_index,status FROM live_segments WHERE session_id=? ORDER BY segment_index", (session_id,)).fetchall()
        self.assertEqual([(row["segment_index"], row["status"]) for row in rows], [(1, "deleted"), (2, "completed")])
        self.assertEqual(rows[1]["id"], second)
        self.assertEqual(len(self.live.recording_session(monitor["id"], session_id)["product_clips"]), 1)

    def _recording_worker(self, live_state: dict):
        class Resolver:
            async def resolve(self, _url):
                return {"is_live": live_state["live"], "stream_url": "https://media.example/live.flv",
                        "anchor_name": "", "room_id": "1"}

        class Process:
            pid = 4321
            stdin = None
            def poll(self): return None
            def terminate(self): pass
            def wait(self, timeout=None): return 0

        worker = LiveMonitorWorker(self.settings, resolver=Resolver(), poll_seconds=20)
        started = []

        def start(monitor, _url):
            session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / monitor["id"])
            worker.processes[monitor["id"]] = (Process(), session_id)
            started.append(monitor["id"])

        patches = [patch.object(worker, "_start_recorder", side_effect=start),
                   patch.object(worker, "_stop_process"), patch.object(worker, "_notify_live"),
                   patch.object(worker, "_notify_offline"),
                   patch.object(worker, "_scan_segments")]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return worker, started

    def test_manual_stop_retries_sealing_and_keeps_the_original_end_time(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-stop-retry", "room")
        monitor_id = monitor["id"]
        worker, started = self._recording_worker({"live": True})
        worker.run_once(now=1000)
        session_id = worker.processes[monitor_id][1]
        directory = self.settings.data_dir / "recordings" / "live" / monitor_id / session_id
        directory.mkdir(parents=True)
        source = directory / "recording-000000.ts"
        source.write_bytes(b"test recording")
        self.live.upsert_segment(session_id, source, 1, "recording", source.stat().st_size)
        started_at = self.live.recording_session(monitor_id, session_id)["started"]
        self.live.set_current_product(session_id, promotion_id="product", product_name="商品",
                                      event_time=started_at, received_at=started_at)
        observed_end = time.time() + 20
        self.live.request_recording(monitor_id, "stop")
        worker._scan_segments.reset_mock()

        with patch("app.live_monitoring.service.time.time", return_value=observed_end):
            worker._scan_segments.side_effect = sqlite3.OperationalError("database is locked")
            with self.assertRaises(sqlite3.OperationalError):
                worker.run_once(now=1001)
        self.assertIn(monitor_id, worker.processes)
        self.assertEqual(self.live.recording_session(monitor_id, session_id)["status"], "recording")

        worker._scan_segments.side_effect = lambda *args, **kwargs: LiveMonitorWorker._scan_segments(worker, *args, **kwargs)
        with (patch("app.live_monitoring.service.time.time", return_value=observed_end + 10),
              patch("app.media.processing.probe", return_value=fake_video_info())):
            worker.run_once(now=1002)
        detail = self.live.recording_session(monitor_id, session_id)
        self.assertEqual((detail["status"], detail["ended"], detail["end_time_source"]),
                         ("stopped", observed_end, "observed"))
        period = detail["product_periods"][0]
        self.assertEqual(period["ended"], observed_end)
        self.assertEqual(period["sources"][0]["state"], "ready")
        self.assertEqual(self.live.monitor(monitor_id)["live_state"], "live")
        self.assertTrue(self.live.monitor(monitor_id)["record_held"])
        self.assertNotIn(monitor_id, worker.pending_recording_stops)
        self.assertNotIn(monitor_id, worker.processes)
        self.assertEqual(started, [monitor_id])
        worker._stop_process.assert_called_once()
        self.assertEqual([call.kwargs for call in worker._scan_segments.call_args_list], [{"final": True}] * 2)

    def test_poll_records_liveness_and_auto_records_without_a_monitor_switch(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-liveness", "room")
        state = {"live": False}
        worker, started = self._recording_worker(state)
        worker.run_once(now=1000)
        self.assertIs(self.live.list_monitors()[0]["is_live"], False)
        self.assertEqual(started, [])

        state["live"] = True
        worker.run_once(now=1020)
        listed = self.live.monitor(monitor["id"])
        self.assertIs(listed["is_live"], True)
        self.assertEqual(started, [monitor["id"]])
        worker._notify_live.assert_called_once()

        # Manual stop takes effect on the next loop and holds until the room goes offline.
        self.live.request_recording(monitor["id"], "stop")
        worker.run_once(now=1021)
        self.assertNotIn(monitor["id"], worker.processes)
        self.assertEqual(self.live.monitor(monitor["id"])["live_state"], "live")
        worker.run_once(now=1041)
        self.assertEqual(started, [monitor["id"]])
        worker._notify_live.assert_called_once()

        state["live"] = False
        worker.run_once(now=1061)
        self.assertFalse(self.live.monitor(monitor["id"])["record_held"])
        worker._notify_offline.assert_called_once()
        state["live"] = True
        worker.run_once(now=1081)
        self.assertEqual(started, [monitor["id"], monitor["id"]])
        self.assertEqual(worker._notify_live.call_count, 2)

    def test_offline_notification_requires_live_transition_and_enabled_setting(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-offline-notice", "room")
        state = {"live": False}
        worker, _started = self._recording_worker(state)
        worker.run_once(now=1000)
        worker.run_once(now=1020)
        worker._notify_offline.assert_not_called()

        state["live"] = True
        worker.run_once(now=1040)
        state["live"] = False
        worker.run_once(now=1060)
        worker.run_once(now=1080)
        worker._notify_offline.assert_called_once()

        self.live.update_settings(monitor["id"], LiveMonitorSettings(notify_offline=False))
        state["live"] = True
        worker.run_once(now=1100)
        state["live"] = False
        worker.run_once(now=1120)
        worker._notify_offline.assert_called_once()

    def test_manual_recording_starts_only_on_request_when_auto_record_is_off(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-manual", "room")
        self.live.update_settings(monitor["id"], LiveMonitorSettings(auto_record=False, notify_live=False))
        state = {"live": True}
        worker, started = self._recording_worker(state)
        worker.run_once(now=1000)
        self.assertEqual(started, [])
        self.assertEqual(self.live.monitor(monitor["id"])["live_state"], "live")
        worker._notify_live.assert_not_called()

        self.live.request_recording(monitor["id"], "start")
        worker.run_once(now=1001)  # The request is applied without waiting for the 20 s poll.
        self.assertEqual(started, [monitor["id"]])

        state["live"] = False
        worker.run_once(now=1030)
        self.assertFalse(self.live.monitor(monitor["id"])["record_requested"])
        state["live"] = True
        worker.run_once(now=1060)
        self.assertEqual(started, [monitor["id"]])

    def test_open_product_clip_uses_system_player_or_explorer_and_stays_in_recordings_root(self):

        _monitor, session_id, (first, _second) = self._two_segment_session("room-open-clip")
        with (
            patch("app.media.processing.run_process", side_effect=fake_media_process),
            patch("app.media.processing.probe", return_value={"duration_us": 5_000_000}),
        ):
            self._generate_test_period(session_id)
        clip = self._session_details()[0]["product_clips"][0]

        with patch("app.live_monitoring.service.os.startfile") as startfile, \
             patch("app.live_monitoring.service.subprocess.Popen") as popen:
            opened = self.client.post(f"/api/v1/live/product-clips/{clip['id']}/open", headers=self.headers, json={})
            self.assertEqual(opened.status_code, 200, opened.text)
            startfile.assert_called_once_with(str(Path(clip["path"]).resolve()))
            revealed = self.client.post(f"/api/v1/live/product-clips/{clip['id']}/open", headers=self.headers,
                                        json={"reveal": True})
            self.assertTrue(revealed.json()["revealed"])
            self.assertEqual(popen.call_args.args[0][:2], ["explorer", "/select,"])

        outside = Path(self.temp.name) / "outside.ts"
        outside.write_bytes(b"x")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segment_product_clips SET path=? WHERE id=?", (str(outside), clip["id"]))
        rejected = self.client.post(f"/api/v1/live/product-clips/{clip['id']}/open", headers=self.headers, json={})
        self.assertEqual(rejected.status_code, 409, rejected.text)

    def test_open_segment_uses_system_player_or_explorer_and_stays_in_recordings_root(self):
        monitor, session_id, (segment_id, _second) = self._two_segment_session("room-open-segment")
        with self.store.connection() as conn:
            segment_path = conn.execute("SELECT path FROM live_segments WHERE id=?", (segment_id,)).fetchone()[0]

        with patch("app.live_monitoring.service.os.startfile") as startfile, \
             patch("app.live_monitoring.service.subprocess.Popen") as popen:
            opened = self.client.post(f"/api/v1/live/segments/{segment_id}/open", headers=self.headers, json={})
            self.assertEqual(opened.status_code, 200, opened.text)
            startfile.assert_called_once_with(str(Path(segment_path).resolve()))
            revealed = self.client.post(f"/api/v1/live/segments/{segment_id}/open", headers=self.headers,
                                        json={"reveal": True})
            self.assertTrue(revealed.json()["revealed"])
            self.assertEqual(popen.call_args.args[0][:2], ["explorer", "/select,"])

        outside = Path(self.temp.name) / "outside.ts"
        outside.write_bytes(b"x")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET path=? WHERE id=?", (str(outside), segment_id))
        rejected = self.client.post(f"/api/v1/live/segments/{segment_id}/open", headers=self.headers, json={})
        self.assertEqual(rejected.status_code, 409, rejected.text)

        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET path=? WHERE id=?",
                         (str(self.settings.data_dir / "recordings" / "live" / monitor["id"] /
                              session_id / "missing.ts"), segment_id))
        missing = self.client.post(f"/api/v1/live/segments/{segment_id}/open", headers=self.headers, json={})
        self.assertEqual(missing.status_code, 409, missing.text)

    def test_generated_product_clip_can_be_imported_and_reused(self):

        monitor, session_id, (first, _second) = self._two_segment_session("room-import-product-clip")
        with (
            patch("app.media.processing.run_process", side_effect=fake_media_process),
            patch("app.media.processing.probe", return_value={"duration_us": 5_000_000}),
        ):
            self._generate_test_period(session_id)
        clip_id = self._session_details()[0]["product_clips"][0]["id"]

        first = self.client.post(f"/api/v1/live/product-clips/{clip_id}/import", headers=self.headers)
        second = self.client.post(f"/api/v1/live/product-clips/{clip_id}/import", headers=self.headers)
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(first.json()["id"], second.json()["id"])
        self.assertEqual(first.json()["payload"]["live_product_clip_id"], clip_id)
        self.assertEqual(first.json()["payload"]["product_name"], "针织开衫")
        self.assertEqual(first.json()["payload"]["source_monitor_id"], monitor["id"])

    def test_recording_session_shows_roughcut_and_draft_for_the_current_plan_revision(self):
        monitor, session_id, _segments = self._two_segment_session("clip-project-workflow")
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value=fake_video_info())):
            self._generate_test_period(session_id)
        url = f"/api/v1/live/monitors/{monitor['id']}/sessions/{session_id}"

        def clip():
            response = self.client.get(url, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["product_clips"][0]

        def set_job_state(job, state):
            with self.store.connection() as conn:
                conn.execute("UPDATE jobs SET state=? WHERE id=?", (state, job["id"]))

        def save_plan(plan_id):
            plan = {"id": plan_id, "revision": 1, "clips": [{"source_asset_id": asset_id}]}
            self.store.put("plan", plan)
            return plan

        original = clip()
        self.assertEqual((original["status"], original["project_status"]), ("completed", None))
        self.live.import_product_clip(original["id"])
        self.assertEqual((clip()["status"], clip()["project_status"]), ("importing", None))
        asset_id = "clip-asset"
        self.store.put("asset", {"id": asset_id})
        self.live.finish_product_clip_import(original["id"], asset_id)
        self.store.enqueue("analyze", {"asset_id": "other-asset"})
        self.assertEqual(clip()["project_status"], "roughcut_pending")

        analysis = self.store.enqueue("analyze", {"asset_id": asset_id})
        self.assertEqual(clip()["project_status"], "roughcut_queued")
        for state in ("running", "pause_requested", "paused", "failed"):
            set_job_state(analysis, state)
            self.assertEqual(clip()["project_status"], f"roughcut_{state}")

        first_plan = save_plan("plan-one")
        set_job_state(analysis, "succeeded")
        self.store.enqueue("preview", {"plan_id": first_plan["id"], "revision": 1})
        self.assertEqual(clip()["project_status"], "roughcut_completed")
        first_draft = self.store.enqueue("jianying", {"plan_id": first_plan["id"], "revision": 1})
        for state in ("running", "failed", "succeeded"):
            set_job_state(first_draft, state)
            self.assertEqual(clip()["project_status"], f"draft_{state}")

        retry = self.store.enqueue("analyze", {"asset_id": asset_id})
        self.assertEqual(clip()["project_status"], "roughcut_queued")
        set_job_state(retry, "cancelled")
        self.assertEqual(clip()["project_status"], "draft_succeeded")
        set_job_state(retry, "running")
        self.assertEqual(clip()["project_status"], "roughcut_running")
        second_plan = save_plan("plan-two")
        set_job_state(retry, "succeeded")
        self.store.next_revision("plan", first_plan["id"], first_plan)
        old_plan_draft = self.store.enqueue("jianying", {"plan_id": first_plan["id"], "revision": 2})
        set_job_state(old_plan_draft, "succeeded")
        self.assertEqual(clip()["project_status"], "roughcut_completed")

        current_draft = self.store.enqueue("jianying", {"plan_id": second_plan["id"], "revision": 1})
        set_job_state(current_draft, "succeeded")
        self.assertEqual(clip()["project_status"], "draft_succeeded")
        self.store.next_revision("plan", second_plan["id"], second_plan)
        self.assertEqual(clip()["project_status"], "roughcut_completed")
        with self.store.connection() as conn:
            conn.execute("DELETE FROM objects WHERE kind='asset' AND id=?", (asset_id,))
        deleted = clip()
        self.assertEqual((deleted["status"], deleted["project_status"]), ("imported", "project_missing"))

    def test_product_clip_delete_removes_unimported_file_and_retains_imported_project_file(self):

        _monitor, session_id, (segment_id, _second) = self._two_segment_session("room-delete-product-clip")
        with (
            patch("app.media.processing.run_process", side_effect=fake_media_process),
            patch("app.media.processing.probe", return_value={"duration_us": 5_000_000}),
        ):
            self._generate_test_period(session_id)
        clip = self._session_details()[0]["product_clips"][0]
        path = Path(clip["path"])
        deleted = self.client.delete(f"/api/v1/live/product-clips/{clip['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(deleted.json()["file_deleted"])
        self.assertFalse(path.exists())

        with (
            patch("app.media.processing.run_process", side_effect=fake_media_process),
            patch("app.media.processing.probe", return_value={"duration_us": 5_000_000}),
        ):
            self._generate_test_period(session_id)
        clip = self._session_details()[0]["product_clips"][0]
        path = Path(clip["path"])
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segment_product_clips SET status='imported',asset_id='asset-test' WHERE id=?",
                         (clip["id"],))
        deleted = self.client.delete(f"/api/v1/live/product-clips/{clip['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(deleted.json()["project_file_retained"])
        self.assertTrue(path.exists())

    def test_product_clip_delete_rejects_importing_clip(self):
        clip_id = "clip-importing"
        with self.store.connection() as conn:
            conn.execute("INSERT INTO live_segment_product_clips(id,session_id,segment_id,segment_index,period_id,"
                         "promotion_id,start,end,path,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (clip_id, "session", "segment", 1, "period", "p1", 0, 1,
                          str(self.settings.data_dir / "recordings" / "live" / "clip.ts"), "importing"))
        response = self.client.delete(f"/api/v1/live/product-clips/{clip_id}", headers=self.headers)
        self.assertEqual(response.status_code, 409, response.text)

    def test_stale_initial_product_query_does_not_overwrite_newer_websocket_product(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-current-race", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "current-race")
        self.live.set_current_product(
            session_id, promotion_id="p-new", event_time=202, received_at=202,
        )
        self.live.set_current_product(
            session_id, promotion_id="p-stale", event_time=100, received_at=101,
            product_name="旧商品",
        )
        current = self._session_details()[0]["current_product"]
        self.assertEqual(current["promotion_id"], "p-new")

    def test_delete_monitor_removes_event_indexes_but_retains_recording_files(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-delete-event", "room")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name) / "delete-recording")
        self.live.record_product_event(session_id, event_key="m1:p1:2", promotion_id="p1")
        self.live.set_product_listener_state(session_id, "listening")
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status='stopped',ended=? WHERE id=?", (1, session_id))
            conn.execute("UPDATE live_monitors SET current_session_id=NULL WHERE id=?", (monitor["id"],))
        self.live.delete_monitor(monitor["id"])
        with self.store.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM live_product_events WHERE session_id=?", (session_id,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM live_session_current_product WHERE session_id=?", (session_id,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM live_product_listener_state WHERE session_id=?", (session_id,)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM live_monitor_products WHERE monitor_id=?", (monitor["id"],)).fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM live_session_product_catalog_state WHERE session_id=?", (session_id,)).fetchone()[0], 0)

    def test_blank_monitor_name_uses_resolved_anchor_name_but_custom_name_is_preserved(self):
        automatic = self.live.create_monitor("https://live.douyin.com/room-auto", "")
        custom = self.live.create_monitor("https://live.douyin.com/room-custom", "我的备注")

        class Resolver:
            async def resolve(self, url):
                return {"is_live": False, "stream_url": None, "anchor_name": "主播名称"}

        worker = LiveMonitorWorker(self.settings, resolver=Resolver(), poll_seconds=0)
        worker.run_once()

        self.assertEqual(self.live.monitor(automatic["id"])["name"], "主播名称")
        self.assertEqual(self.live.monitor(custom["id"])["name"], "我的备注")

    def test_recording_dates_marks_sessions_spanning_midnight_and_active_recording_without_future_days(self):
        from datetime import datetime

        monitor = self.live.create_monitor("https://live.douyin.com/room-dates", "room-dates")
        other = self.live.create_monitor("https://live.douyin.com/room-dates-other", "room-other")
        s1 = self.live.start_session(monitor["id"], Path(self.temp.name) / "dates-1")
        self.live.stop_session(monitor["id"], s1)
        s2 = self.live.start_session(monitor["id"], Path(self.temp.name) / "dates-2")
        self.live.stop_session(monitor["id"], s2)
        s3 = self.live.start_session(monitor["id"], Path(self.temp.name) / "dates-3")
        other_s = self.live.start_session(other["id"], Path(self.temp.name) / "dates-other")
        self.live.stop_session(other["id"], other_s)

        day5_start = datetime(2026, 12, 5, 23, 30, 0).timestamp()
        day6_end = datetime(2026, 12, 6, 1, 15, 0).timestamp()
        day10_start = datetime(2026, 12, 10, 14, 0, 0).timestamp()
        day10_end = datetime(2026, 12, 10, 15, 0, 0).timestamp()
        day15_start = datetime(2026, 12, 15, 20, 0, 0).timestamp()
        day20_start = datetime(2026, 12, 20, 10, 0, 0).timestamp()
        day20_end = datetime(2026, 12, 20, 11, 0, 0).timestamp()
        dec_start = datetime(2026, 12, 1, 0, 0, 0).timestamp()
        jan_start = datetime(2027, 1, 1, 0, 0, 0).timestamp()

        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status='stopped',started=?,ended=? WHERE id=?", (day5_start, day6_end, s1))
            conn.execute("UPDATE live_sessions SET status='stopped',started=?,ended=? WHERE id=?", (day10_start, day10_end, s2))
            conn.execute("UPDATE live_sessions SET status='recording',started=?,ended=NULL WHERE id=?", (day15_start, s3))
            conn.execute("UPDATE live_sessions SET status='stopped',started=?,ended=? WHERE id=?", (day20_start, day20_end, other_s))

        fake_now = datetime(2026, 12, 16, 1, 0, 0).timestamp()
        with patch("app.live_monitoring.service.time.time", return_value=fake_now):
            response = self.client.get(
                f"/api/v1/live/monitors/{monitor['id']}/recording-dates",
                params={"window_start": dec_start, "window_end": jan_start},
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json(),
            {
                "monitor_id": monitor["id"],
                "dates": ["2026-12-05", "2026-12-06", "2026-12-10", "2026-12-15", "2026-12-16"],
            },
        )
        invalid = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/recording-dates",
            params={"window_start": jan_start, "window_end": dec_start},
            headers=self.headers,
        )
        self.assertEqual(invalid.status_code, 422)

    def test_cross_boundary_one_second_threshold_keeps_contiguous_runs_and_populates_window_metadata(self):
        monitor = self.live.create_monitor("https://live.douyin.com/room-cross-1s", "cross1s")
        session_id = self.live.start_session(monitor["id"], Path(self.temp.name))
        started = 1000.0
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
        directory = self.settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
        directory.mkdir(parents=True)
        for idx in (1, 2):
            seg = directory / f"seg-{idx - 1:06d}.ts"
            seg.write_bytes(b"ts")
            self.live.upsert_segment(session_id, seg, idx, "completed", 2, 120_000_000)
        # Lecture 1: 119.5..120.5 (0.5s in seg 1 + 0.5s in seg 2 => contiguous 1.0s)
        # Lecture 2: 121.0..121.6 (0.6s isolated => should still be rejected)
        # Lecture 3: 119.5..122.5 via range selection, plus same-product merge metadata check
        self.live.set_current_product(session_id, promotion_id="p-edge", product_name="跨边界品",
                                      event_time=started, received_at=started)
        self.live.set_current_product(session_id, promotion_id="p-mid", product_name="中间品",
                                      event_time=started + 130.0, received_at=started + 130.0)
        self.live.set_current_product(session_id, promotion_id="p-edge", product_name="跨边界品",
                                      event_time=started + 140.0, received_at=started + 140.0)
        self.live.stop_session(monitor["id"], session_id, ended=started + 240.0)
        detail = self.live.recording_session(monitor["id"], session_id)
        periods = [p for p in detail["product_periods"] if p["promotion_id"] == "p-edge"]
        periods.sort(key=lambda p: p["started"])
        first_period = periods[0]

        # 119.5..120.5 (0.5s + 0.5s across boundary) should succeed, not noop
        job_exact = self.live.request_period_product_clips(
            first_period["id"], [], started + 119.5, started + 120.5
        )
        self.assertIn("id", job_exact)
        self.assertEqual(len(job_exact["payload"]["windows"]), 2)
        self.assertEqual([w["segment_index"] for w in job_exact["payload"]["windows"]], [1, 2])
        self.assertEqual({w["session_id"] for w in job_exact["payload"]["windows"]}, {session_id})
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job_exact["id"],))

        # 119.5..122.5 (0.5s + 2.5s across boundary) must keep BOTH segments (full 3.0s)
        job_span = self.live.request_period_product_clips(
            first_period["id"], [], started + 119.5, started + 122.5
        )
        self.assertEqual(len(job_span["payload"]["windows"]), 2)
        total_span = sum(w["end"] - w["start"] for w in job_span["payload"]["windows"])
        self.assertAlmostEqual(total_span, 3.0, places=6)
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job_span["id"],))

        # Merged clip windows must carry segment_index and session_id
        merged_job = self.live.request_merged_product_clip(session_id, [p["id"] for p in periods], [])
        self.assertIn("id", merged_job)
        for win in merged_job["payload"]["windows"]:
            self.assertIn("segment_index", win)
            self.assertEqual(win["session_id"], session_id)
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (merged_job["id"],))

        # 119.9995..120.9995 (0.5ms edge + 999.5ms = 1.0000s) must succeed and trim <=1ms dust
        job_subms = self.live.request_period_product_clips(
            first_period["id"], [], started + 119.9995, started + 120.9995
        )
        self.assertIn("id", job_subms)
        self.assertEqual([w["segment_index"] for w in job_subms["payload"]["windows"]], [2])
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='cancelled' WHERE id=?", (job_subms["id"],))

        # Epoch-scale float64 rounding case: 3 x 120.12s segments, exact 1.00s at 239.74..240.74
        epoch_monitor = self.live.create_monitor("https://live.douyin.com/room-epoch-1s", "epoch1s")
        epoch_session = self.live.start_session(epoch_monitor["id"], Path(self.temp.name))
        epoch_started = 1_760_000_000.0
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (epoch_started, epoch_session))
        epoch_dir = self.settings.data_dir / "recordings" / "live" / epoch_monitor["id"] / epoch_session
        epoch_dir.mkdir(parents=True)
        for idx in (1, 2, 3):
            seg = epoch_dir / f"epoch-{idx - 1:06d}.ts"
            seg.write_bytes(b"ts")
            self.live.upsert_segment(epoch_session, seg, idx, "completed", 2, 120_120_000)
        self.live.set_current_product(epoch_session, promotion_id="p-epoch", product_name="浮点边界品",
                                      event_time=epoch_started, received_at=epoch_started)
        self.live.stop_session(epoch_monitor["id"], epoch_session, ended=epoch_started + 360.36)
        epoch_period = self.live.recording_session(epoch_monitor["id"], epoch_session)["product_periods"][0]
        job_epoch = self.live.request_period_product_clips(
            epoch_period["id"], [], epoch_started + 239.74, epoch_started + 240.74
        )
        self.assertIn("id", job_epoch, f"exact 1.00s epoch selection must not return noop: {job_epoch}")
        self.assertEqual([w["segment_index"] for w in job_epoch["payload"]["windows"]], [2, 3])

        # Isolated <1s slice while next segment is still recording must still wait (noop)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='recording', duration_us=NULL WHERE session_id=? AND segment_index=2",
                         (session_id,))
        pending_res = self.live.request_period_product_clips(
            first_period["id"], [], started + 119.5, started + 122.5
        )
        self.assertEqual(pending_res["state"], "noop")


if __name__ == "__main__":
    unittest.main()
