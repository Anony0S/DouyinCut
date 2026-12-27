import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.cleanup import cleanup_unused_files
from app.core.config import Settings
from app.core.storage import Store
from app.live_monitoring import LiveStore
from app.live_monitoring.service import generate_period_product_clips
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
    Path(args[-1]).write_bytes(b"merged-mp4-data")
    return ""


def fake_video_info(duration_us=35_000_000):
    return {"duration_us": duration_us, "width": 720, "height": 1280, "has_audio": True}


class LiveCrossSessionMergeTests(unittest.TestCase):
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

    def _create_session_with_period(
        self,
        monitor_id: str,
        *,
        started: float,
        duration_s: float,
        promotion_id: str,
        product_name: str,
        period_offset: float = 10.0,
        period_length: float = 40.0,
        segment_exists: bool = True,
    ):
        session_dir = self.settings.data_dir / "recordings" / "live" / monitor_id / f"sess_{int(started)}"
        with patch("app.live_monitoring.service.time.time", return_value=started):
            session_id = self.live.start_session(monitor_id, session_dir)
        actual_dir = self.settings.data_dir / "recordings" / "live" / monitor_id / session_id
        actual_dir.mkdir(parents=True, exist_ok=True)
        seg_path = actual_dir / "segment_000.ts"
        if segment_exists:
            seg_path.write_bytes(b"ts-data")
        segment_id = f"seg_{int(started)}_{promotion_id}"
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_segments(id,session_id,path,segment_index,status,started,ended,size_bytes,duration_us) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (segment_id, session_id, str(seg_path.resolve()), 1, "completed",
                 started, started + duration_s, 7 if segment_exists else 0, int(duration_s * 1_000_000)),
            )
        period_id = f"period_{int(started)}_{promotion_id}"
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started,ended) "
                "VALUES(?,?,?,?,?,?)",
                (period_id, session_id, promotion_id, product_name,
                 started + period_offset, started + period_offset + period_length),
            )
        with patch("app.live_monitoring.service.time.time", return_value=started + duration_s):
            self.live.stop_session(monitor_id, session_id)
        return session_id, segment_id, period_id, seg_path

    def test_search_periods_across_sessions_with_filters_and_sorting(self):
        monitor = self.live.create_monitor("https://live.douyin.com/cross-search", "女装直播间")
        now = time.time()
        _s1, seg1, p1, _ = self._create_session_with_period(
            monitor["id"], started=now - 20 * 86400, duration_s=300,
            promotion_id="1001", product_name="法式碎花连衣裙", period_offset=20, period_length=90,
        )
        _s2, seg2, p2, _ = self._create_session_with_period(
            monitor["id"], started=now - 2 * 86400, duration_s=300,
            promotion_id="1002", product_name="新款法式连衣裙", period_offset=30, period_length=25,
        )
        _s3, _seg3, p3, _ = self._create_session_with_period(
            monitor["id"], started=now - 1 * 86400, duration_s=300,
            promotion_id="1003", product_name="冰丝防晒开衫", period_offset=10, period_length=60,
            segment_exists=False,
        )

        # Keyword search across all sessions
        resp = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/product-periods/search",
            headers=self.headers,
            params={"keyword": "连衣裙"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["total"], 2)
        self.assertEqual([item["id"] for item in data["items"]], [p2, p1])
        self.assertEqual(data["items"][0]["first_ready_source"]["segment_id"], seg2)
        self.assertEqual(data["items"][1]["first_ready_source"]["segment_id"], seg1)

        # Sort by duration desc
        resp_dur = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/product-periods/search",
            headers=self.headers,
            params={"keyword": "连衣裙", "sort": "duration_desc"},
        )
        self.assertEqual([item["id"] for item in resp_dur.json()["items"]], [p1, p2])

        # Filter by days=7 and min_duration_seconds=30
        resp_recent = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/product-periods/search",
            headers=self.headers,
            params={"days": 7, "only_available": True},
        )
        self.assertEqual([item["id"] for item in resp_recent.json()["items"]], [p2])

        # Search by promotion_id without only_available includes missing source item marked can_merge=False
        resp_id = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/product-periods/search",
            headers=self.headers,
            params={"keyword": "1003", "only_available": False},
        )
        items = resp_id.json()["items"]
        self.assertEqual([item["id"] for item in items], [p3])
        self.assertFalse(items[0]["can_merge"])
        self.assertTrue(items[0]["has_missing_sources"])

    def test_cross_session_merge_different_promotions_and_session_deletion_isolation(self):
        monitor = self.live.create_monitor("https://live.douyin.com/cross-merge", "测试直播间")
        now = time.time()
        s1, _seg1, p1, _ = self._create_session_with_period(
            monitor["id"], started=now - 3 * 86400, duration_s=300,
            promotion_id="promo_a", product_name="春季针织衫A", period_offset=15, period_length=35,
        )
        s2, _seg2, p2, _ = self._create_session_with_period(
            monitor["id"], started=now - 1 * 86400, duration_s=300,
            promotion_id="promo_b", product_name="春季针织衫B", period_offset=20, period_length=45,
        )

        # Submit cross-session merge with different promotion_ids and custom name
        resp = self.client.post(
            f"/api/v1/live/monitors/{monitor['id']}/cross-session-merges",
            headers=self.headers,
            json={"period_ids": [p2, p1], "product_name": "春季针织衫合集"},
        )
        self.assertEqual(resp.status_code, 202, resp.text)
        job = resp.json()
        payload = job["payload"]
        # Chronological order preserved
        self.assertEqual(payload["period_ids"], [p1, p2])
        self.assertEqual(payload["product_name"], "春季针织衫合集")
        self.assertIn("cross_merged", payload["target_path"])

        # History shows processing immediately
        history = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/cross-session-merges",
            headers=self.headers,
        ).json()["items"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], "processing")
        self.assertEqual(len(history[0]["source_periods"]), 2)

        # Active cross-session merge blocks deleting referenced session
        blocked = self.client.delete(
            f"/api/v1/live/monitors/{monitor['id']}/sessions/{s1}",
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 409)

        # Execute merge job
        with (patch("app.media.processing.run_process", side_effect=fake_media_process),
              patch("app.media.processing.probe", return_value=fake_video_info(80_000_000))):
            result = generate_period_product_clips(self.store, self.settings, payload)
        self.assertEqual(result["created"], 1)
        with self.store.connection() as conn:
            conn.execute("UPDATE jobs SET state='succeeded' WHERE id=?", (job["id"],))

        # Single-session detail does NOT include cross-session merge clip
        detail_s1 = self.live.recording_session(monitor["id"], s1)
        self.assertEqual(detail_s1["product_clips"], [])

        # Deleting source session s1 succeeds now and keeps cross-session merged file & record intact
        deleted_s1 = self.client.delete(
            f"/api/v1/live/monitors/{monitor['id']}/sessions/{s1}",
            headers=self.headers,
        )
        self.assertEqual(deleted_s1.status_code, 200, deleted_s1.text)

        history_after = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/cross-session-merges",
            headers=self.headers,
        ).json()["items"]
        self.assertEqual(len(history_after), 1)
        clip = history_after[0]
        self.assertEqual(clip["status"], "completed")
        self.assertEqual(clip["duration_us"], 80_000_000)
        self.assertTrue(Path(clip["path"]).is_file())
        self.assertEqual(len(clip["source_periods"]), 2)

        # Import clip, verify project status, then delete record while retaining file
        imported = self.client.post(
            f"/api/v1/live/product-clips/{clip['id']}/import",
            headers=self.headers,
        )
        self.assertEqual(imported.status_code, 202, imported.text)
        self.assertEqual(imported.json()["payload"]["source_monitor_id"], monitor["id"])
        self.store.put("asset", {"id": "asset_00000000000000000000000000000001"})
        self.live.finish_product_clip_import(clip["id"], "asset_00000000000000000000000000000001")

        history_imported = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/cross-session-merges",
            headers=self.headers,
        ).json()["items"]
        self.assertEqual(history_imported[0]["status"], "imported")
        self.assertEqual(history_imported[0]["project_status"], "roughcut_pending")

        removed = self.client.delete(
            f"/api/v1/live/product-clips/{clip['id']}",
            headers=self.headers,
        )
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertTrue(removed.json()["project_file_retained"])
        self.assertTrue(Path(clip["path"]).is_file())

    def test_cross_session_merge_missing_source_confirmation_and_cancel(self):
        monitor = self.live.create_monitor("https://live.douyin.com/cross-confirm", "缺失确认")
        now = time.time()
        _s1, seg1, p1, _ = self._create_session_with_period(
            monitor["id"], started=now - 2 * 86400, duration_s=200,
            promotion_id="p1", product_name="商品甲", segment_exists=False,
        )
        _s2, _seg2, p2, _ = self._create_session_with_period(
            monitor["id"], started=now - 1 * 86400, duration_s=200,
            promotion_id="p1", product_name="商品甲", segment_exists=True,
        )

        url = f"/api/v1/live/monitors/{monitor['id']}/cross-session-merges"
        first = self.client.post(url, headers=self.headers, json={"period_ids": [p1, p2]})
        self.assertEqual(first.status_code, 202, first.text)
        body = first.json()
        self.assertEqual(body["state"], "confirmation_required")
        self.assertEqual(body["available_count"], 1)
        self.assertEqual(body["missing_sources"][0]["segment_id"], seg1)

        second = self.client.post(url, headers=self.headers, json={
            "period_ids": [p1, p2],
            "confirmed_missing_sources": [f"{p1}:{seg1}"],
        })
        self.assertEqual(second.status_code, 202, second.text)
        job_id = second.json()["id"]
        clip_id = second.json()["payload"]["cross_merge_clip_id"]

        # Cancelling queued job updates cross-session clip status to failed
        cancelled = self.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=self.headers)
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        history = self.client.get(url, headers=self.headers).json()["items"]
        self.assertEqual(history[0]["id"], clip_id)
        self.assertEqual(history[0]["status"], "failed")
        self.assertIn("已取消", history[0]["error"])

        # Failed clip can be deleted cleanly
        deleted = self.client.delete(f"/api/v1/live/product-clips/{clip_id}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200, deleted.text)

    def test_cross_session_table_schema_validation_and_expired_cleanup(self):
        monitor = self.live.create_monitor("https://live.douyin.com/cross-cleanup", "清理测试")
        old_time = time.time() - 30 * 86400
        old_file = self.settings.data_dir / "recordings" / "live" / monitor["id"] / "cross_merged" / "old.mp4"
        old_file.parent.mkdir(parents=True, exist_ok=True)
        old_file.write_bytes(b"expired-clip")
        os.utime(old_file, (old_time, old_time))
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,size_bytes,created"
                ") VALUES(?,?,?,?,?,?,'completed',?,?)",
                ("crossclip_00000000000000000000000000000001", monitor["id"], "旧合并商品", "1", "[]",
                 str(old_file.resolve()), 12, old_time),
            )
            conn.execute("UPDATE live_monitors SET created=? WHERE id=?", (old_time, monitor["id"]))

        preview = cleanup_unused_files(
            self.store, self.settings.data_dir, retention_days=7, clear_expired_data=True, preview=True,
        )
        self.assertGreaterEqual(preview["file_count"], 1)
        result = cleanup_unused_files(
            self.store, self.settings.data_dir, retention_days=7, clear_expired_data=True,
            preview_id=preview["preview_id"],
        )
        self.assertGreaterEqual(result["deleted_files"], 1)
        self.assertFalse(old_file.exists())

        with self.store.connection() as conn:
            conn.execute("ALTER TABLE live_cross_session_merged_clips DROP COLUMN error")
        with self.assertRaisesRegex(RuntimeError, "跨场次合并商品片段表结构不完整"):
            LiveStore(self.store)

    def test_period_clip_used_covers_single_merged_and_cross_session(self):
        monitor = self.live.create_monitor("https://live.douyin.com/clip-used", "已切分标识测试")
        now = time.time()
        s1, seg1, p_single, _ = self._create_session_with_period(
            monitor["id"], started=now - 3600, duration_s=600,
            promotion_id="p1", product_name="单切商品", period_offset=10, period_length=40,
        )
        with self.store.connection() as conn:
            p_merged = "period_merged_1"
            p_cross = "period_cross_1"
            p_failed = "period_failed_1"
            p_processing = "period_processing_1"
            for pid, promo, name, off in [
                (p_merged, "p2", "本场合切商品", 60),
                (p_cross, "p3", "跨场合切商品", 120),
                (p_failed, "p4", "切分失败商品", 180),
                (p_processing, "p5", "切分中商品", 240),
            ]:
                conn.execute(
                    "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started,ended) "
                    "VALUES(?,?,?,?,?,?)",
                    (pid, s1, promo, name, now - 3600 + off, now - 3600 + off + 40),
                )
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,start,end,path,status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("clip_single_ok", s1, seg1, 1, p_single, "p1", "单切商品",
                 now - 3590, now - 3550, str(self.settings.data_dir / "single_ok.mp4"), "completed"),
            )
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,start,end,path,status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("clip_failed", s1, seg1, 1, p_failed, "p4", "切分失败商品",
                 now - 3420, now - 3380, str(self.settings.data_dir / "failed.mp4"), "failed"),
            )
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,start,end,path,status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("clip_processing", s1, seg1, 1, p_processing, "p5", "切分中商品",
                 now - 3360, now - 3320, str(self.settings.data_dir / "processing.mp4"), "processing"),
            )
            conn.execute(
                "INSERT INTO live_merged_product_clips("
                "id,session_id,period_ids,promotion_id,product_name,start,end,path,status"
                ") VALUES(?,?,?,?,?,?,?,?,?)",
                ("clip_merged_ok", s1, json.dumps([p_merged]), "p2", "本场合切商品",
                 now - 3540, now - 3500, str(self.settings.data_dir / "merged_ok.mp4"), "imported"),
            )
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,size_bytes,created"
                ") VALUES(?,?,?,?,?,?,?,?,?)",
                ("clip_cross_ok", monitor["id"], "跨场合切商品", "p3",
                 json.dumps([{"period_id": p_cross, "session_id": s1}]),
                 str(self.settings.data_dir / "cross_ok.mp4"), "completed", 100, now),
            )

        session_detail = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/sessions/{s1}", headers=self.headers,
        ).json()
        by_id = {period["id"]: period for period in session_detail["product_periods"]}
        self.assertTrue(by_id[p_single]["clip_used"])
        self.assertTrue(by_id[p_merged]["clip_used"])
        self.assertTrue(by_id[p_cross]["clip_used"])
        self.assertFalse(by_id[p_failed]["clip_used"])
        self.assertFalse(by_id[p_processing]["clip_used"])

        search_data = self.client.get(
            f"/api/v1/live/monitors/{monitor['id']}/product-periods/search", headers=self.headers,
        ).json()
        search_by_id = {item["id"]: item for item in search_data["items"]}
        self.assertTrue(search_by_id[p_single]["clip_used"])
        self.assertTrue(search_by_id[p_merged]["clip_used"])
        self.assertTrue(search_by_id[p_cross]["clip_used"])
        self.assertFalse(search_by_id[p_failed]["clip_used"])
        self.assertFalse(search_by_id[p_processing]["clip_used"])


if __name__ == "__main__":
    unittest.main()
