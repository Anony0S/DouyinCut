import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Plan
from app.core.storage import Store
from app.live_monitoring import LiveStore


def _write_dated(path: Path, data: bytes, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))
    return path


class StorageCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "work"
        self.settings = Settings(self.root)
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.live = LiveStore(self.store)
        self.app = create_app(self.settings, token="test-token")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-Session-Token": "test-token"}

    def test_storage_overview_categorizes_files_mutually_exclusively_and_decouples_live_ts(self):
        now = time.time()
        old = now - 10 * 86400
        recent = now - 1 * 86400

        # 1. Monitor with an old session (10 days ago) whose clip was imported yesterday.
        monitor = self.live.create_monitor("https://live.douyin.com/storage-test", "测试直播间")
        sess_id = self.live.start_session(monitor["id"], self.root / "recordings" / "live" / monitor["id"] / "tmp")
        sess_dir = self.root / "recordings" / "live" / monitor["id"] / sess_id
        ts_file = _write_dated(sess_dir / "raw_000.ts", b"A" * 5000, old)
        unimported_clip = _write_dated(sess_dir / "商品片段_01_旧款.mp4", b"B" * 2000, old)
        imported_clip = _write_dated(sess_dir / "商品片段_01_新款.mp4", b"C" * 3000, recent)
        cross_clip = _write_dated(self.root / "recordings" / "live" / monitor["id"] / "cross_merged" / "跨场次.mp4", b"D" * 1500, old)
        _write_dated(sess_dir / "ffmpeg.log", b"E" * 400, old)

        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET started=?, ended=?, status='completed' WHERE id=?", (old, old + 600, sess_id))
            conn.execute(
                "INSERT INTO live_segments(id,session_id,path,segment_index,status,started,ended,size_bytes,duration_us) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("seg_old", sess_id, str(ts_file.resolve()), 1, "completed", old, old + 600, 5000, 600_000_000),
            )
            conn.execute(
                "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started,ended) VALUES(?,?,?,?,?,?)",
                ("period_old", sess_id, "p1", "旧款", old + 10, old + 50),
            )
            conn.execute(
                "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started,ended) VALUES(?,?,?,?,?,?)",
                ("period_old_2", sess_id, "p2", "新款", old + 60, old + 120),
            )
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,start,end,path,status,size_bytes"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("clip_unimported", sess_id, "seg_old", 1, "period_old", "p1", "旧款", old + 10, old + 50,
                 str(unimported_clip.resolve()), "completed", 2000),
            )
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,start,end,path,status,size_bytes,asset_id"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("clip_imported", sess_id, "seg_old", 1, "period_old_2", "p2", "新款", old + 60, old + 120,
                 str(imported_clip.resolve()), "imported", 3000, "asset_recent"),
            )
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,size_bytes,created"
                ") VALUES(?,?,?,?,?,?,?,?,?)",
                ("crossclip_old", monitor["id"], "跨场合集", "p1", "[]", str(cross_clip.resolve()), "completed", 1500, old),
            )

        # Recent unedited project referencing imported_clip.
        asset_recent = Asset(
            id="asset_recent", name="新款.mp4", path=str(imported_clip.resolve()),
            sha256="sha-recent", duration_us=10_000_000, width=720, height=1280, has_audio=True,
        )
        self.store.put("asset", asset_recent.model_dump())
        with self.store.connection() as conn:
            conn.execute("UPDATE objects SET created=? WHERE kind='asset' AND id='asset_recent'", (recent,))

        # Old temp analysis cache & cover image.
        _write_dated(self.root / "analysis" / "job_00000000000000000000000000000001" / "audio.wav", b"F" * 1200, old)
        _write_dated(self.root / "covers" / "orphan_asset" / "cover.jpg", b"G" * 800, old)

        resp = self.client.get("/api/v1/settings/storage-overview", headers=self.headers, params={"retention_days": 7})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        by_id = {cat["id"]: cat for cat in data["categories"]}

        self.assertEqual(by_id["live_recordings"]["eligible_bytes"], 5000)
        self.assertEqual(by_id["live_unimported_clips"]["eligible_bytes"], 3500)  # 2000 + 1500
        self.assertEqual(by_id["projects_unedited"]["total_bytes"], 3000)
        self.assertEqual(by_id["projects_unedited"]["eligible_bytes"], 0)  # recent project preserved
        self.assertEqual(by_id["temp_cache"]["eligible_bytes"], 1600)  # 1200 + 400
        self.assertEqual(by_id["cover_images"]["eligible_bytes"], 800)

        # Clean ONLY live_recordings (7 days old): TS must be deleted even though session has a recent imported project!
        clean_ts = self.client.post(
            "/api/v1/settings/storage-cleanup",
            headers=self.headers,
            json={"retention_days": 7, "categories": ["live_recordings"], "snapshot_id": data["snapshot_id"]},
        )
        self.assertEqual(clean_ts.status_code, 200, clean_ts.text)
        self.assertEqual(clean_ts.json()["deleted_files"], 1)
        self.assertEqual(clean_ts.json()["bytes_reclaimed"], 5000)
        self.assertFalse(ts_file.exists())
        self.assertTrue(imported_clip.exists())
        self.assertTrue(unimported_clip.exists())
        with self.store.connection() as conn:
            seg = conn.execute("SELECT status, duration_us FROM live_segments WHERE id='seg_old'").fetchone()
            self.assertEqual(seg["status"], "deleted")
            self.assertEqual(seg["duration_us"], 600_000_000)

    def test_one_click_full_cleanup_clears_all_expired_data_while_keeping_settings_and_monitors(self):
        now = time.time()
        old = now - 10 * 86400

        # Save a config object that must NEVER be deleted.
        self.store.put("config", {"id": "cloud", "base_url": "https://example.com"})
        monitor = self.live.create_monitor("https://live.douyin.com/keep-monitor", "保留主播")

        # Old live session + TS + unimported clip
        sess_id = self.live.start_session(monitor["id"], self.root / "recordings" / "live" / monitor["id"] / "tmp")
        sess_dir = self.root / "recordings" / "live" / monitor["id"] / sess_id
        ts_file = _write_dated(sess_dir / "raw_000.ts", b"1" * 4000, old)
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET started=?, ended=?, status='completed' WHERE id=?", (old, old + 300, sess_id))
            conn.execute(
                "INSERT INTO live_segments(id,session_id,path,segment_index,status,started,ended,size_bytes,duration_us) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                ("seg_full", sess_id, str(ts_file.resolve()), 1, "completed", old, old + 300, 4000, 300_000_000),
            )

        # Old edited project with external original video
        ext_orig = _write_dated(Path(self.temp.name) / "external_source.mp4", b"9" * 6000, old)
        orig_stat = ext_orig.lstat()
        imp_copy = _write_dated(self.root / "recordings" / "imports" / "old_import.mp4", b"2" * 2500, old)
        proj_cover = _write_dated(self.root / "covers" / "asset_old_edited" / "job_c.jpg", b"3" * 700, old)
        asset_old = Asset(
            id="asset_old_edited", name="老项目.mp4", path=str(imp_copy.resolve()),
            original_path=str(ext_orig.resolve()),
            original_file_id=[orig_stat.st_dev, orig_stat.st_ino],
            sha256="sha-old", duration_us=10_000_000, width=720, height=1280, has_audio=True,
        )
        self.store.put("asset", asset_old.model_dump())
        plan_old = Plan(
            id="plan_old", revision=1, product_id="prod_old", target_duration_us=10_000_000,
            clips=[{
                "source_asset_id": "asset_old_edited",
                "source_start_us": 0, "source_end_us": 5_000_000,
                "timeline_start_us": 0, "candidate_id": "cand_old", "audio_gain_db": 0,
            }],
            subtitles=[], canvas={"width": 720, "height": 1280, "fps": 30},
            status="needs_review", instructions="test", warnings=[],
        )
        self.store.put("plan", plan_old.model_dump())
        with self.store.connection() as conn:
            conn.execute("UPDATE objects SET created=? WHERE kind IN ('asset','plan')", (old,))

        # Overview with retention_days=0 (all) includes everything.
        ov = self.client.get("/api/v1/settings/storage-overview", headers=self.headers, params={"retention_days": 0}).json()
        self.assertEqual(len(ov["external_originals"]), 1)
        self.assertEqual(ov["external_originals"][0]["path"], str(ext_orig.resolve()))

        # Run full managed cleanup WITHOUT external_originals: external file must remain untouched!
        all_managed = [
            "temp_cache", "live_recordings", "live_unimported_clips",
            "cover_images", "projects_unedited", "projects_edited", "live_history_records",
        ]
        res = self.client.post(
            "/api/v1/settings/storage-cleanup",
            headers=self.headers,
            json={"retention_days": 0, "categories": all_managed, "snapshot_id": ov["snapshot_id"]},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertGreaterEqual(body["deleted_files"], 3)
        self.assertGreater(body["deleted_records"], 0)
        self.assertFalse(ts_file.exists())
        self.assertFalse(imp_copy.exists())
        self.assertFalse(proj_cover.exists())
        # External original video was NOT selected, so it MUST still exist.
        self.assertTrue(ext_orig.exists())
        # Monitor and cloud config MUST still exist.
        self.assertEqual(len(self.live.list_monitors()), 1)
        self.assertIsNotNone(self.store.get("config", "cloud"))
        with self.store.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM live_sessions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM objects WHERE kind='asset'").fetchone()[0], 0)

    def test_snapshot_mismatch_returns_409_and_external_originals_deleted_only_when_selected(self):
        now = time.time()
        old = now - 10 * 86400
        ext_orig = _write_dated(Path(self.temp.name) / "ext_delete.mp4", b"X" * 3000, old)
        orig_stat = ext_orig.lstat()
        imp_copy = _write_dated(self.root / "recordings" / "imports" / "imp.mp4", b"Y" * 1000, old)
        asset = Asset(
            id="asset_ext", name="原件测试.mp4", path=str(imp_copy.resolve()),
            original_path=str(ext_orig.resolve()),
            original_file_id=[orig_stat.st_dev, orig_stat.st_ino],
            sha256="sha-ext", duration_us=5_000_000, width=720, height=1280, has_audio=True,
        )
        self.store.put("asset", asset.model_dump())
        with self.store.connection() as conn:
            conn.execute("UPDATE objects SET created=? WHERE kind='asset' AND id='asset_ext'", (old,))

        ov = self.client.get("/api/v1/settings/storage-overview", headers=self.headers, params={"retention_days": 7}).json()
        # Mutate file on disk to invalidate snapshot.
        _write_dated(self.root / "analysis" / "job_00000000000000000000000000000002" / "new.wav", b"Z" * 500, old)
        conflict = self.client.post(
            "/api/v1/settings/storage-cleanup",
            headers=self.headers,
            json={
                "retention_days": 7,
                "categories": ["projects_unedited", "external_originals"],
                "snapshot_id": ov["snapshot_id"],
            },
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertTrue(ext_orig.exists())

        # Refresh snapshot and delete including external_originals.
        ov2 = self.client.get("/api/v1/settings/storage-overview", headers=self.headers, params={"retention_days": 7}).json()
        ok = self.client.post(
            "/api/v1/settings/storage-cleanup",
            headers=self.headers,
            json={
                "retention_days": 7,
                "categories": ["projects_unedited", "external_originals"],
                "snapshot_id": ov2["snapshot_id"],
            },
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertFalse(imp_copy.exists())
        self.assertFalse(ext_orig.exists())


if __name__ == "__main__":
    unittest.main()
