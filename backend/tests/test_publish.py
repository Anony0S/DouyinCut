import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Canvas, Clip, Plan, Product


class DouyinPublishTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data")
        self.app = create_app(self.settings, token="test-token")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-Session-Token": "test-token"}
        self.store = self.app.state.store

    def _seed_monitor(self, monitor_id: str, name: str):
        now = time.time()
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_monitors (id, url, name, live_state, created, updated) VALUES (?, ?, ?, 'offline', ?, ?)",
                (monitor_id, f"https://live.douyin.com/{monitor_id}", name, now, now),
            )

    def _seed_jianying_project(self, *, asset_id: str, monitor_id: str | None, product_name: str,
                               draft_name: str, with_cover: bool = True):
        asset = Asset(
            id=asset_id,
            path=f"{asset_id}.mp4",
            sha256="a" * 64,
            name=f"{asset_id}.mp4",
            duration_us=60_000_000,
            width=1080,
            height=1920,
            has_audio=True,
            source_monitor_id=monitor_id,
        )
        product = Product(id=f"prod_{asset_id}", name="旧商品名")
        plan = Plan(
            id=f"plan_{asset_id}",
            revision=2,
            product_id=product.id,
            canvas=Canvas(width=1080, height=1920, fps=30),
            clips=[
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=8_000_000,
                    timeline_start_us=0,
                    candidate_id=f"cand_{asset_id}",
                )
            ],
        )
        self.store.put("asset", asset.model_dump())
        self.store.put("product", product.model_dump())
        self.store.put("plan", plan.model_dump(), revision=plan.revision)
        self.store.put("project_draft", {
            "id": asset.id,
            "draft": {"product_name": product_name, "instructions": "", "target_duration_us": 60_000_000},
        })

        cover_id = None
        if with_cover:
            cover_id = f"job_cover_{asset_id}"
            cover_dir = self.settings.data_dir / "covers" / asset.id
            cover_dir.mkdir(parents=True, exist_ok=True)
            cover_path = cover_dir / f"{cover_id}.jpg"
            cover_path.write_bytes(b"\xff\xd8\xff\xd9")
            now = time.time()
            with self.store.connection() as conn:
                conn.execute(
                    "INSERT INTO jobs VALUES (?, 'cover', ?, 'succeeded', 1, 1, NULL, NULL, NULL, ?, ?, ?, NULL)",
                    (
                        cover_id,
                        json.dumps({"asset_id": asset.id, "plan_id": plan.id, "revision": plan.revision}),
                        json.dumps({"cover_id": cover_id, "path": str(cover_path.resolve()), "content_type": "image/jpeg"}),
                        now,
                        now,
                    ),
                )

        now = time.time()
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO jobs VALUES (?, 'jianying', ?, 'succeeded', 1, 1, NULL, NULL, NULL, ?, ?, ?, NULL)",
                (
                    f"job_jy_{asset_id}",
                    json.dumps({
                        "asset_id": asset.id,
                        "plan_id": plan.id,
                        "revision": plan.revision,
                        **({"cover_id": cover_id} if cover_id else {}),
                    }),
                    json.dumps({
                        "draft_name": draft_name,
                        "plan_id": plan.id,
                        "revision": plan.revision,
                        "duration_us": 8_000_000,
                    }),
                    now,
                    now,
                ),
            )
        return cover_id

    def test_account_folder_scan_draft_lookup_priority_and_publish_status(self):
        self._seed_monitor("live_anchor_a", "小美直播间")
        self._seed_monitor("live_anchor_b", "阿花直播间")

        draft_a = "DC_aaaaaa_111111_r2_9999"
        draft_manual = "DC_bbbbbb_222222_r2_8888"
        cover_id = self._seed_jianying_project(
            asset_id="asset_a", monitor_id="live_anchor_a", product_name="法式显瘦连衣裙", draft_name=draft_a
        )
        self._seed_jianying_project(
            asset_id="asset_m", monitor_id=None, product_name="手动导入针织衫", draft_name=draft_manual, with_cover=False
        )

        # Create two accounts: acc_a linked to live_anchor_a, acc_b linked to live_anchor_b
        r_a = self.client.post(
            "/api/v1/publish/accounts",
            headers=self.headers,
            json={"name": "女装主号", "monitor_ids": ["live_anchor_a"]},
        )
        self.assertEqual(r_a.status_code, 201, r_a.text)
        acc_a = r_a.json()
        self.assertTrue(acc_a["id"].startswith("acc_"))
        self.assertEqual(acc_a["monitor_names"], ["小美直播间"])

        r_b = self.client.post(
            "/api/v1/publish/accounts",
            headers=self.headers,
            json={"name": "特卖副号", "monitor_ids": ["live_anchor_b"]},
        )
        self.assertEqual(r_b.status_code, 201, r_b.text)
        acc_b = r_b.json()
        self.assertRegex(acc_a["color"], r"^#[0-9a-f]{6}$")
        self.assertRegex(acc_b["color"], r"^#[0-9a-f]{6}$")
        self.assertNotEqual(acc_a["color"], acc_b["color"])

        # Custom color update + invalid color rejection
        bad_color = self.client.patch(
            f"/api/v1/publish/accounts/{acc_a['id']}",
            headers=self.headers,
            json={"name": "女装主号", "monitor_ids": ["live_anchor_a"], "color": "not-a-color"},
        )
        self.assertEqual(bad_color.status_code, 422)
        upd_a = self.client.patch(
            f"/api/v1/publish/accounts/{acc_a['id']}",
            headers=self.headers,
            json={"name": "女装主号", "monitor_ids": ["live_anchor_a"], "color": "#ec4899"},
        )
        self.assertEqual(upd_a.status_code, 200, upd_a.text)
        acc_a = upd_a.json()
        self.assertEqual(acc_a["color"], "#ec4899")

        # Prepare export folders
        folder_unified = self.root / "exports_unified"
        folder_unified.mkdir()
        sub_dir = folder_unified / "2026-11-30"
        sub_dir.mkdir()
        # Video from anchor_a exported with (1) suffix into unified folder whose default is acc_b:
        # source_monitor_id MUST win over folder default!
        video_a = sub_dir / f"{draft_a} (1).mp4"
        video_a.write_bytes(b"video-data-a")
        # Manual video without source_monitor_id -> falls back to folder default acc_b
        video_manual = folder_unified / f"{draft_manual}.mp4"
        video_manual.write_bytes(b"video-data-manual")
        # External unrelated video -> unmatched draft, falls back to folder default acc_b
        video_ext = folder_unified / "普通自拍.mov"
        video_ext.write_bytes(b"video-data-ext")
        # Empty / non-video files should be ignored
        (folder_unified / "empty.mp4").write_bytes(b"")
        (folder_unified / "notes.txt").write_text("ignore", encoding="utf-8")

        f_resp = self.client.post(
            "/api/v1/publish/folders",
            headers=self.headers,
            json={"path": str(folder_unified), "name": "统一导出", "default_account_id": acc_b["id"]},
        )
        self.assertEqual(f_resp.status_code, 201, f_resp.text)
        folder = f_resp.json()

        # Duplicate folder rejected
        dup = self.client.post(
            "/api/v1/publish/folders",
            headers=self.headers,
            json={"path": str(folder_unified)},
        )
        self.assertEqual(dup.status_code, 422)

        overview = self.client.get("/api/v1/publish/overview", headers=self.headers)
        self.assertEqual(overview.status_code, 200, overview.text)
        payload = overview.json()
        self.assertEqual(len(payload["videos"]), 3)
        by_name = {item["filename"]: item for item in payload["videos"]}

        item_a = by_name[f"{draft_a} (1).mp4"]
        self.assertTrue(item_a["matched_draft"])
        self.assertEqual(item_a["product_name"], "法式显瘦连衣裙")
        self.assertEqual(item_a["monitor_id"], "live_anchor_a")
        self.assertEqual(item_a["monitor_name"], "小美直播间")
        self.assertEqual(item_a["matched_account_id"], acc_a["id"])
        self.assertEqual(item_a["matched_account_color"], "#ec4899")
        self.assertEqual(item_a["account_match_source"], "monitor")
        self.assertEqual(item_a["cover_url"], f"/api/v1/assets/asset_a/covers/{cover_id}/media")
        self.assertEqual(item_a["status"], "pending")

        item_manual = by_name[f"{draft_manual}.mp4"]
        self.assertTrue(item_manual["matched_draft"])
        self.assertEqual(item_manual["product_name"], "手动导入针织衫")
        self.assertEqual(item_manual["matched_account_id"], acc_b["id"])
        self.assertEqual(item_manual["account_match_source"], "folder")

        item_ext = by_name["普通自拍.mov"]
        self.assertFalse(item_ext["matched_draft"])
        self.assertIsNone(item_ext["product_name"])
        self.assertEqual(item_ext["matched_account_id"], acc_b["id"])

        # Mark video_a as published
        mark = self.client.patch(
            "/api/v1/publish/videos/status",
            headers=self.headers,
            json={"path": str(video_a), "status": "published", "account_id": acc_a["id"]},
        )
        self.assertEqual(mark.status_code, 200, mark.text)

        after_mark = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        marked_a = next(v for v in after_mark["videos"] if v["filename"] == f"{draft_a} (1).mp4")
        self.assertEqual(marked_a["status"], "published")
        self.assertEqual(marked_a["published_account_name"], "女装主号")
        self.assertFalse(marked_a["reexported_after_publish"])

        # Simulate re-export overwriting video_a -> reexported_after_publish becomes True
        video_a.write_bytes(b"video-data-a-reexported-longer")
        os.utime(video_a, (time.time() + 5, time.time() + 5))
        after_reexport = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        reexported_a = next(v for v in after_reexport["videos"] if v["filename"] == f"{draft_a} (1).mp4")
        self.assertTrue(reexported_a["reexported_after_publish"])

        # Delete acc_a -> historical published_account_name stays intact; folder default_account_id unaffected
        deleted = self.client.delete(f"/api/v1/publish/accounts/{acc_a['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200)
        after_del = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        kept_a = next(v for v in after_del["videos"] if v["filename"] == f"{draft_a} (1).mp4")
        self.assertEqual(kept_a["published_account_name"], "女装主号")
        self.assertEqual(kept_a["published_account_color"], "#ec4899")
        self.assertEqual(kept_a["matched_account_id"], acc_b["id"])  # now falls back to folder default

        # Security: rejecting paths outside configured folders
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"outside")
        bad_status = self.client.patch(
            "/api/v1/publish/videos/status",
            headers=self.headers,
            json={"path": str(outside), "status": "published"},
        )
        self.assertEqual(bad_status.status_code, 422)
        bad_open = self.client.post(
            "/api/v1/publish/videos/open",
            headers=self.headers,
            json={"path": str(outside), "reveal": True},
        )
        self.assertEqual(bad_open.status_code, 409)

        # Removing folder preserves files on disk
        rm_folder = self.client.delete(f"/api/v1/publish/folders/{folder['id']}", headers=self.headers)
        self.assertEqual(rm_folder.status_code, 200)
        self.assertTrue(video_a.is_file())
