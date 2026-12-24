import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Canvas, Clip, Plan, Product, Subtitle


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
                               draft_name: str, with_cover: bool = True,
                               subtitles: list[Subtitle] | None = None):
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
            subtitles=subtitles or [],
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

    def test_product_cart_lookup_priority_and_fallbacks(self):
        self._seed_monitor("live_xdl", "星动力主播")
        self._seed_monitor("live_ddd", "达多多主播")
        self._seed_monitor("live_only", "纯讲解主播")

        draft_xdl = "DC_xdl111_111111_r2_1001"
        draft_ddd = "DC_ddd222_222222_r2_1002"
        draft_live = "DC_liv333_333333_r2_1003"
        draft_plain = "DC_pln444_444444_r2_1004"

        self._seed_jianying_project(
            asset_id="asset_xdl", monitor_id="live_xdl", product_name="法式显瘦连衣裙", draft_name=draft_xdl, with_cover=False
        )
        self._seed_jianying_project(
            asset_id="asset_ddd", monitor_id="live_ddd", product_name="重工针织开衫", draft_name=draft_ddd, with_cover=False
        )
        self._seed_jianying_project(
            asset_id="asset_live", monitor_id="live_only", product_name="冰丝防晒衣", draft_name=draft_live, with_cover=False
        )
        self._seed_jianying_project(
            asset_id="asset_plain", monitor_id=None, product_name="本地手动商品", draft_name=draft_plain, with_cover=False
        )

        now = time.time()
        with self.store.connection() as conn:
            # Add optional promotion_url column on live_platform_product_cache to verify extraction when present
            conn.execute("ALTER TABLE live_platform_product_cache ADD COLUMN promotion_url TEXT DEFAULT ''")

            # Sessions & periods
            conn.execute(
                "INSERT INTO live_sessions (id, monitor_id, status, started, ended) VALUES (?, ?, 'ended', ?, ?)",
                ("sess_xdl", "live_xdl", now - 1200, now - 600),
            )
            conn.execute(
                "INSERT INTO live_sessions (id, monitor_id, status, started, ended) VALUES (?, ?, 'ended', ?, ?)",
                ("sess_ddd", "live_ddd", now - 1200, now - 600),
            )
            conn.execute(
                "INSERT INTO live_product_periods (id, session_id, promotion_id, product_name, started, ended) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("per_xdl", "sess_xdl", "3855794617198969469", "法式显瘦连衣裙", now - 1000, now - 800),
            )
            # 1) Segment clip + xingdongli platform cache with promotion_url
            conn.execute(
                "INSERT INTO live_segment_product_clips "
                "(id, session_id, segment_id, segment_index, period_id, promotion_id, product_name, "
                "start, end, path, status, size_bytes, asset_id) "
                "VALUES (?, ?, ?, 1, ?, ?, ?, 0, 10, ?, 'imported', 100, ?)",
                ("clip_xdl", "sess_xdl", "seg_1", "per_xdl", "3855794617198969469", "法式显瘦连衣裙",
                 str(self.root / "clip_xdl.mp4"), "asset_xdl"),
            )
            conn.execute(
                "INSERT INTO live_room_platforms (monitor_id, binding_id, body) VALUES (?, ?, ?)",
                ("live_xdl", "bind_xdl", json.dumps({"platform": "xingdongli", "ip_id": "42"})),
            )
            conn.execute(
                "INSERT INTO live_platform_product_cache "
                "(monitor_id, platform, scope_key, query_key, state, match_kind, stock, matched_title, "
                "platform_product_id, promotion_url, error, checked_at) "
                "VALUES (?, 'xingdongli', '42', ?, 'available', 'exact_title', '500', ?, ?, ?, '', ?)",
                (
                    "live_xdl",
                    "法式显瘦连衣裙",
                    "法式显瘦连衣裙（春季新款）",
                    "3855794617198969469",
                    "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469",
                    now,
                ),
            )

            # 2) Merged clip + daduoduo local catalog
            conn.execute(
                "INSERT INTO live_merged_product_clips "
                "(id, session_id, period_ids, promotion_id, product_name, start, end, path, status, size_bytes, asset_id) "
                "VALUES (?, ?, '[]', ?, ?, 0, 20, ?, 'imported', 100, ?)",
                ("clip_ddd", "sess_ddd", "9988776655", "重工针织开衫", str(self.root / "clip_ddd.mp4"), "asset_ddd"),
            )
            conn.execute(
                "INSERT INTO live_room_platforms (monitor_id, binding_id, body) VALUES (?, ?, ?)",
                ("live_ddd", "bind_ddd", json.dumps({"platform": "daduoduo", "ip_id": "ddd_ip"})),
            )
            conn.execute(
                "INSERT INTO daduoduo_catalogs (binding_id, products, synced_at) VALUES (?, ?, ?)",
                (
                    "bind_ddd",
                    json.dumps([
                        {
                            "id": "9988776655",
                            "platform_product_id": "9988776655",
                            "title": "重工针织开衫女秋冬百搭",
                            "stock": 88,
                        }
                    ], ensure_ascii=False),
                    now,
                ),
            )

            # 3) Cross-session merged clip without platform cache -> fallback to douyin_live
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips "
                "(id, monitor_id, product_name, promotion_id, source_periods, path, status, size_bytes, asset_id, created) "
                "VALUES (?, ?, ?, ?, '[]', ?, 'imported', 100, ?, ?)",
                ("clip_live", "live_only", "冰丝防晒衣", "7766554433", str(self.root / "clip_live.mp4"), "asset_live", now),
            )

        export_dir = self.root / "cart_exports"
        export_dir.mkdir()
        (export_dir / f"{draft_xdl}.mp4").write_bytes(b"xdl")
        (export_dir / f"{draft_ddd}.mp4").write_bytes(b"ddd")
        (export_dir / f"{draft_live}.mp4").write_bytes(b"live")
        (export_dir / f"{draft_plain}.mp4").write_bytes(b"plain")
        (export_dir / "无关联外链视频.mp4").write_bytes(b"ext")

        r_folder = self.client.post(
            "/api/v1/publish/folders",
            headers=self.headers,
            json={"path": str(export_dir), "name": "挂车测试目录"},
        )
        self.assertEqual(r_folder.status_code, 201, r_folder.text)

        overview = self.client.get("/api/v1/publish/overview", headers=self.headers)
        self.assertEqual(overview.status_code, 200, overview.text)
        by_name = {item["filename"]: item for item in overview.json()["videos"]}

        xdl_cart = by_name[f"{draft_xdl}.mp4"]["product_cart"]
        self.assertEqual(xdl_cart, {
            "platform": "xingdongli",
            "platform_label": "星动力",
            "product_id": "3855794617198969469",
            "promotion_url": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3855794617198969469",
            "matched_title": "法式显瘦连衣裙（春季新款）",
        })

        ddd_cart = by_name[f"{draft_ddd}.mp4"]["product_cart"]
        self.assertEqual(ddd_cart, {
            "platform": "daduoduo",
            "platform_label": "达多多",
            "product_id": "9988776655",
            "promotion_url": "",
            "matched_title": "重工针织开衫女秋冬百搭",
        })

        live_cart = by_name[f"{draft_live}.mp4"]["product_cart"]
        self.assertEqual(live_cart, {
            "platform": "douyin_live",
            "platform_label": "直播讲解",
            "product_id": "7766554433",
            "promotion_url": "",
            "matched_title": "冰丝防晒衣",
        })

        self.assertIsNone(by_name[f"{draft_plain}.mp4"]["product_cart"])
        self.assertIsNone(by_name["无关联外链视频.mp4"]["product_cart"])
        self.assertEqual(by_name["无关联外链视频.mp4"]["title_suggestions"], [])
        self.assertIsNone(by_name["无关联外链视频.mp4"]["title_suggestions_updated"])

    def test_generate_title_suggestions_cache_refresh_and_validation(self):
        self._seed_monitor("live_ai", "AI测试直播间")
        draft_name = "DC_ai1111_111111_r2_2001"
        self._seed_jianying_project(
            asset_id="asset_ai",
            monitor_id="live_ai",
            product_name="法式收腰碎花连衣裙",
            draft_name=draft_name,
            with_cover=False,
            subtitles=[
                Subtitle(start_us=0, end_us=3_000_000, text="姐妹们看这个高腰收腰版型，小肚子完全藏住"),
                Subtitle(start_us=3_000_000, end_us=6_000_000, text="面料透气不起皱，通勤约会穿都特别显白"),
            ],
        )
        export_dir = self.root / "ai_exports"
        export_dir.mkdir()
        video_file = export_dir / f"{draft_name}.mp4"
        video_file.write_bytes(b"video-ai-content")

        self.assertEqual(
            self.client.post(
                "/api/v1/publish/folders",
                headers=self.headers,
                json={"path": str(export_dir), "name": "AI导出"},
            ).status_code,
            201,
        )

        # 1) Reject unmanaged path outside configured publish folders
        outside = self.root / "outside_ai.mp4"
        outside.write_bytes(b"outside")
        bad_path_resp = self.client.post(
            "/api/v1/publish/videos/title-suggestions",
            headers=self.headers,
            json={"path": str(outside), "refresh": False},
        )
        self.assertEqual(bad_path_resp.status_code, 400)

        # 2) Unconfigured text model returns 400 mentioning 云端设置
        unconfigured = self.client.post(
            "/api/v1/publish/videos/title-suggestions",
            headers=self.headers,
            json={"path": str(video_file), "refresh": False},
        )
        self.assertEqual(unconfigured.status_code, 400)
        self.assertIn("云端设置", unconfigured.json()["detail"])

        # Configure text model base_url + planner_model, but still missing API key
        self.store.put(
            "config",
            {
                "id": "cloud",
                "config": {
                    "region": "cn",
                    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "planner_model": "qwen-plus",
                },
            },
        )
        with patch("app.ai.providers.read_secret", return_value=None):
            missing_key = self.client.post(
                "/api/v1/publish/videos/title-suggestions",
                headers=self.headers,
                json={"path": str(video_file), "refresh": False},
            )
            self.assertEqual(missing_key.status_code, 400)
            self.assertIn("云端设置", missing_key.json()["detail"])

        # 3) Mock cloud_json: fenced JSON + hashtag normalization + dedup + cap at 3
        first_reply = {
            "choices": [{
                "message": {
                    "content": (
                        "```json\n"
                        + json.dumps({
                            "suggestions": [
                                {
                                    "title": "微胖姐妹闭眼冲！这条高腰碎花裙把小肚子藏得严严实实",
                                    "hashtags": ["显瘦连衣裙", "#显瘦连衣裙", "  #春季穿搭 ", "", "法式碎花裙", "梨形身材", "约会穿搭", "多余标签"],
                                },
                                {
                                    "title": "透气不起皱的法式碎花裙，通勤约会一套搞定",
                                    "hashtags": ["#通勤穿搭", "法式连衣裙", "#显白穿搭"],
                                },
                                {
                                    "title": "   ",
                                    "hashtags": ["#空标题应被跳过"],
                                },
                                {
                                    "title": "显白又轻盈！这条收腰连衣裙上身自带氛围感",
                                    "hashtags": ["#氛围感穿搭", "收腰连衣裙", "#春装推荐"],
                                },
                                {
                                    "title": "第四条超出上限应被截断",
                                    "hashtags": ["#截断"],
                                },
                            ]
                        }, ensure_ascii=False)
                        + "\n```"
                    )
                }
            }]
        }
        refreshed_reply = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "suggestions": [
                            {
                                "title": "刷新后的高腰碎花连衣裙标题",
                                "hashtags": ["春季新品", "#显瘦穿搭", "#法式连衣裙"],
                            }
                        ]
                    }, ensure_ascii=False)
                }
            }]
        }

        with (
            patch("app.ai.providers.read_secret", return_value="sk-test-key-12345678"),
            patch("app.publish.service.cloud_json", side_effect=[first_reply, refreshed_reply]) as mock_cloud,
        ):
            gen_resp = self.client.post(
                "/api/v1/publish/videos/title-suggestions",
                headers=self.headers,
                json={"path": str(video_file), "refresh": False},
            )
            self.assertEqual(gen_resp.status_code, 200, gen_resp.text)
            data = gen_resp.json()
            self.assertFalse(data["cached"])
            self.assertEqual(len(data["suggestions"]), 3)
            self.assertEqual(
                data["suggestions"][0]["hashtags"],
                ["#显瘦连衣裙", "#春季穿搭", "#法式碎花裙", "#梨形身材", "#约会穿搭"],
            )
            self.assertEqual(mock_cloud.call_count, 1)
            # Confirm subtitle speech text was passed into prompt
            sent_payload = mock_cloud.call_args.args[2]
            self.assertIn("小肚子完全藏住", sent_payload["messages"][1]["content"])

            # Second call hits local cache without calling cloud_json again
            cached_resp = self.client.post(
                "/api/v1/publish/videos/title-suggestions",
                headers=self.headers,
                json={"path": str(video_file), "refresh": False},
            )
            self.assertEqual(cached_resp.status_code, 200, cached_resp.text)
            cached_data = cached_resp.json()
            self.assertTrue(cached_data["cached"])
            self.assertEqual(cached_data["suggestions"], data["suggestions"])
            self.assertEqual(mock_cloud.call_count, 1)

            # Overview exposes cached suggestions on the video
            overview = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
            video_item = next(v for v in overview["videos"] if v["filename"] == f"{draft_name}.mp4")
            self.assertEqual(video_item["title_suggestions"], data["suggestions"])
            self.assertIsNotNone(video_item["title_suggestions_updated"])

            # Refresh=True forces regeneration and updates cache
            refresh_resp = self.client.post(
                "/api/v1/publish/videos/title-suggestions",
                headers=self.headers,
                json={"path": str(video_file), "refresh": True},
            )
            self.assertEqual(refresh_resp.status_code, 200, refresh_resp.text)
            refresh_data = refresh_resp.json()
            self.assertFalse(refresh_data["cached"])
            self.assertEqual(mock_cloud.call_count, 2)
            self.assertEqual(refresh_data["suggestions"][0]["title"], "刷新后的高腰碎花连衣裙标题")
            self.assertEqual(
                refresh_data["suggestions"][0]["hashtags"],
                ["#春季新品", "#显瘦穿搭", "#法式连衣裙"],
            )

    def test_resolve_video_product_link_fetches_caches_refreshes_and_skips_daduoduo(self):
        self._seed_monitor("live_xd_link", "星斗主播")
        self._seed_monitor("live_ddd_link", "达多多主播")
        draft_xd = "DC_xdlnk1_111111_r2_4001"
        draft_ddd = "DC_ddlnk2_222222_r2_4002"
        self._seed_jianying_project(
            asset_id="asset_xd_link", monitor_id="live_xd_link", product_name="暖绒小蛮腰羽绒服", draft_name=draft_xd, with_cover=False,
        )
        self._seed_jianying_project(
            asset_id="asset_ddd_link", monitor_id="live_ddd_link", product_name="达多多针织衫", draft_name=draft_ddd, with_cover=False,
        )
        now = time.time()
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_room_platforms (monitor_id, binding_id, body) VALUES (?, ?, ?)",
                ("live_xd_link", "bind_xd_link", json.dumps({"platform": "xingdou", "ip_id": ""})),
            )
            conn.execute(
                "INSERT INTO live_room_platforms (monitor_id, binding_id, body) VALUES (?, ?, ?)",
                ("live_ddd_link", "bind_ddd_link", json.dumps({"platform": "daduoduo", "ip_id": "ddd_ip_2"})),
            )
            conn.execute(
                "INSERT INTO live_platform_product_cache "
                "(monitor_id, platform, scope_key, query_key, state, match_kind, stock, matched_title, "
                "platform_product_id, error, checked_at) "
                "VALUES (?, 'xingdou', '1215', ?, 'available', 'exact_title', '300', ?, ?, '', ?)",
                ("live_xd_link", "暖绒小蛮腰羽绒服", "独束暖绒小蛮腰羽绒服", "3856916484282515765", now),
            )
            conn.execute(
                "INSERT INTO daduoduo_catalogs (binding_id, products, synced_at) VALUES (?, ?, ?)",
                ("bind_ddd_link", json.dumps([
                    {"id": "ddd_1", "platform_product_id": "99001122", "title": "达多多针织衫", "stock": 20},
                ], ensure_ascii=False), now),
            )
        self.store.put("config", {
            "id": "product_platform", "logged_in": True, "main_ip_id": "1215", "main_ip_name": "独束官方旗舰店",
            "scopes": [{"id": "1215", "name": "独束官方旗舰店"}],
        })

        export_dir = self.root / "link_exports"
        export_dir.mkdir()
        xd_video = export_dir / f"{draft_xd}.mp4"
        ddd_video = export_dir / f"{draft_ddd}.mp4"
        xd_video.write_bytes(b"xd-link-video")
        ddd_video.write_bytes(b"ddd-link-video")
        self.assertEqual(
            self.client.post(
                "/api/v1/publish/folders",
                headers=self.headers,
                json={"path": str(export_dir), "name": "链接测试目录"},
            ).status_code,
            201,
        )

        # Reject unmanaged path
        outside = self.root / "outside_link.mp4"
        outside.write_bytes(b"outside")
        self.assertEqual(
            self.client.post(
                "/api/v1/publish/videos/product-link",
                headers=self.headers,
                json={"path": str(outside), "refresh": False},
            ).status_code,
            400,
        )

        url_v1 = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3856916484282515765&ins_activity_param=v1"
        url_v2 = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3856916484282515765&ins_activity_param=v2"
        with patch.object(
            self.app.state.product_platform,
            "product_promotion_url",
            side_effect=[(url_v1, "1215"), (url_v2, "1215")],
        ) as mock_fetch:
            # First call resolves live and persists in platform_product_links
            first = self.client.post(
                "/api/v1/publish/videos/product-link",
                headers=self.headers,
                json={"path": str(xd_video), "refresh": False},
            )
            self.assertEqual(first.status_code, 200, first.text)
            self.assertFalse(first.json()["cached"])
            self.assertEqual(first.json()["product_cart"]["promotion_url"], url_v1)
            self.assertEqual(mock_fetch.call_count, 1)

            # Overview now directly includes the cached promotion_url without extra calls
            overview = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
            by_name = {item["filename"]: item for item in overview["videos"]}
            self.assertEqual(by_name[f"{draft_xd}.mp4"]["product_cart"]["promotion_url"], url_v1)

            # Second non-refresh call hits cache
            second = self.client.post(
                "/api/v1/publish/videos/product-link",
                headers=self.headers,
                json={"path": str(xd_video), "refresh": False},
            )
            self.assertEqual(second.status_code, 200)
            self.assertTrue(second.json()["cached"])
            self.assertEqual(second.json()["product_cart"]["promotion_url"], url_v1)
            self.assertEqual(mock_fetch.call_count, 1)

            # Refresh=True forces upstream fetch and updates cache
            refreshed = self.client.post(
                "/api/v1/publish/videos/product-link",
                headers=self.headers,
                json={"path": str(xd_video), "refresh": True},
            )
            self.assertEqual(refreshed.status_code, 200)
            self.assertFalse(refreshed.json()["cached"])
            self.assertEqual(refreshed.json()["product_cart"]["promotion_url"], url_v2)
            self.assertEqual(mock_fetch.call_count, 2)

            # Daduoduo stays untouched with empty promotion_url and zero platform lookups
            ddd_res = self.client.post(
                "/api/v1/publish/videos/product-link",
                headers=self.headers,
                json={"path": str(ddd_video), "refresh": True},
            )
            self.assertEqual(ddd_res.status_code, 200)
            self.assertEqual(ddd_res.json()["product_cart"]["product_id"], "99001122")
            self.assertEqual(ddd_res.json()["product_cart"]["promotion_url"], "")
            self.assertEqual(mock_fetch.call_count, 2)

    def test_title_suggestions_transcript_fallback_and_default_cache_schema(self):
        # Default live_platform_product_cache schema (no promotion_url column) + transcript fallback when plan has no subtitles
        self._seed_monitor("live_xd", "星斗主播")
        draft_xd = "DC_xd5555_555555_r2_3001"
        self._seed_jianying_project(
            asset_id="asset_xd",
            monitor_id="live_xd",
            product_name="羊绒保暖围巾",
            draft_name=draft_xd,
            with_cover=False,
            subtitles=[],
        )
        self.store.put("transcript", {
            "id": "tr_xd_1",
            "segment": {
                "source_asset_id": "asset_xd",
                "start_us": 0,
                "end_us": 4_000_000,
                "text": "这条羊绒围巾摸起来特别软糯，冬天出门护颈又百搭",
                "timing": "sentence",
            },
        })
        now = time.time()
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_room_platforms (monitor_id, binding_id, body) VALUES (?, ?, ?)",
                ("live_xd", "bind_xd", json.dumps({"platform": "xingdou", "ip_id": ""})),
            )
            conn.execute(
                "INSERT INTO live_platform_product_cache "
                "(monitor_id, platform, scope_key, query_key, state, match_kind, stock, matched_title, "
                "platform_product_id, error, checked_at) "
                "VALUES (?, 'xingdou', 'scope_1', ?, 'available', 'exact_title', '120', ?, ?, '', ?)",
                ("live_xd", "羊绒保暖围巾", "羊绒保暖围巾礼盒装", "xd_9001", now),
            )

        export_dir = self.root / "xd_exports"
        export_dir.mkdir()
        video_file = export_dir / f"{draft_xd}.mp4"
        video_file.write_bytes(b"xd-video")
        self.assertEqual(
            self.client.post(
                "/api/v1/publish/folders",
                headers=self.headers,
                json={"path": str(export_dir), "name": "星斗导出"},
            ).status_code,
            201,
        )

        overview = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        item = overview["videos"][0]
        self.assertEqual(item["product_cart"], {
            "platform": "xingdou",
            "platform_label": "星斗",
            "product_id": "xd_9001",
            "promotion_url": "",
            "matched_title": "羊绒保暖围巾礼盒装",
        })

        self.store.put(
            "config",
            {
                "id": "cloud",
                "config": {
                    "region": "cn",
                    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "planner_model": "qwen-plus",
                },
            },
        )
        reply = {
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "suggestions": [
                            {"title": "冬天怕冷必备！软糯羊绒围巾护颈又百搭", "hashtags": ["羊绒围巾", "#冬季穿搭", "保暖好物"]}
                        ]
                    }, ensure_ascii=False)
                }
            }]
        }
        with (
            patch("app.ai.providers.read_secret", return_value="sk-test-key-12345678"),
            patch("app.publish.service.cloud_json", return_value=reply) as mock_cloud,
        ):
            resp = self.client.post(
                "/api/v1/publish/videos/title-suggestions",
                headers=self.headers,
                json={"path": str(video_file), "refresh": False},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            sent_payload = mock_cloud.call_args.args[2]
            self.assertIn("摸起来特别软糯", sent_payload["messages"][1]["content"])
            self.assertEqual(resp.json()["suggestions"][0]["hashtags"], ["#羊绒围巾", "#冬季穿搭", "#保暖好物"])

    def test_discard_and_restore_publish_video_status(self):
        export_dir = self.root / "discard_exports"
        export_dir.mkdir()
        video_file = export_dir / "demo_clip.mp4"
        video_file.write_bytes(b"video-content-keep")

        acc = self.client.post(
            "/api/v1/publish/accounts",
            headers=self.headers,
            json={"name": "测试主号", "monitor_ids": []},
        ).json()
        self.assertEqual(
            self.client.post(
                "/api/v1/publish/folders",
                headers=self.headers,
                json={"path": str(export_dir), "name": "测试目录"},
            ).status_code,
            201,
        )

        # Mark as published first, then discard -> clears publish metadata, keeps file on disk
        pub_resp = self.client.patch(
            "/api/v1/publish/videos/status",
            headers=self.headers,
            json={"path": str(video_file), "status": "published", "account_id": acc["id"]},
        )
        self.assertEqual(pub_resp.status_code, 200, pub_resp.text)

        discard_resp = self.client.patch(
            "/api/v1/publish/videos/status",
            headers=self.headers,
            json={"path": str(video_file), "status": "discarded"},
        )
        self.assertEqual(discard_resp.status_code, 200, discard_resp.text)
        discard_body = discard_resp.json()
        self.assertEqual(discard_body["status"], "discarded")
        self.assertIsNone(discard_body["published_account_id"])
        self.assertIsNone(discard_body["published_at"])
        self.assertIsNotNone(discard_body["discarded_at"])
        self.assertTrue(video_file.is_file())

        overview_discarded = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        item = overview_discarded["videos"][0]
        self.assertEqual(item["status"], "discarded")
        self.assertIsNotNone(item["discarded_at"])
        self.assertIsNone(item["published_account_id"])
        self.assertIsNone(item["published_at"])
        self.assertFalse(item["reexported_after_publish"])

        # Restore back to pending
        restore_resp = self.client.patch(
            "/api/v1/publish/videos/status",
            headers=self.headers,
            json={"path": str(video_file), "status": "pending"},
        )
        self.assertEqual(restore_resp.status_code, 200, restore_resp.text)
        self.assertEqual(restore_resp.json()["status"], "pending")
        self.assertIsNone(restore_resp.json()["discarded_at"])

        overview_restored = self.client.get("/api/v1/publish/overview", headers=self.headers).json()
        restored = overview_restored["videos"][0]
        self.assertEqual(restored["status"], "pending")
        self.assertIsNone(restored["discarded_at"])
        self.assertTrue(video_file.is_file())
