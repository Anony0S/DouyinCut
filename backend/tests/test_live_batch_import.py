import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset
from app.core.storage import Store
from app.live_monitoring import LiveStore
from app.projects.editing_prompts import EditingPromptDraft, change_editing_prompt
from app.projects.service import project_detail
from app.worker import Worker


def _full_cloud_config() -> dict:
    return {
        "region": "cn",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "planner_model": "qwen-max",
        "asr_base_url": "https://dashscope.aliyuncs.com",
        "asr_model": "qwen3-asr-flash-filetrans",
        "oss_endpoint": "https://oss-cn-hangzhou.aliyuncs.com",
        "oss_bucket": "douyincut-test",
    }


def _full_secrets() -> dict[str, str]:
    return {
        "llm_api_key": "sk-secret-llm-key-value",
        "asr_api_key": "sk-secret-asr-key-value",
        "oss_access_key_id": "LTAI-secret-ak-id",
        "oss_access_key_secret": "secret-oss-ak-secret-value",
    }


class LiveBatchImportTests(unittest.TestCase):
    def setUp(self):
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

        self.monitor = self.live.create_monitor("https://live.douyin.com/batch-room", "批量测试间")
        self.session_dir = self.settings.data_dir / "recordings" / "live" / self.monitor["id"] / "sess"
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.session_id = self.live.start_session(self.monitor["id"], self.session_dir)
        self.segment_path = self.session_dir / "seg_001.ts"
        self.segment_path.write_bytes(b"segment")
        self.segment_id = "seg_batch_001"
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_segments(id,session_id,path,segment_index,status,started,ended,size_bytes,duration_us) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (self.segment_id, self.session_id, str(self.segment_path), 1, "completed", 1000.0, 1200.0, 7, 200_000_000),
            )
        self.period_id = self._add_period("promo_1", "夏季显瘦连衣裙", 1010.0, 1060.0)

    def _add_period(self, promotion_id: str, product_name: str, started: float, ended: float) -> str:
        period_id = f"period_{promotion_id}_{int(started)}"
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started,ended) "
                "VALUES(?,?,?,?,?,?)",
                (period_id, self.session_id, promotion_id, product_name, started, ended),
            )
        return period_id

    def _add_clip(
        self,
        clip_id: str,
        *,
        product_name: str = "夏季显瘦连衣裙",
        status: str = "completed",
        create_file: bool = True,
        asset_id: str | None = None,
        import_job_id: str | None = None,
    ) -> Path:
        clip_path = self.session_dir / f"{clip_id}.mp4"
        if create_file:
            clip_path.write_bytes(b"mp4-content")
        period_id = self._add_period(f"promo_{clip_id}", product_name, 1010.0, 1060.0)
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_segment_product_clips("
                "id,session_id,segment_id,segment_index,period_id,promotion_id,product_name,"
                "start,end,path,status,size_bytes,duration_us,asset_id,import_job_id,error"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    clip_id,
                    self.session_id,
                    self.segment_id,
                    1,
                    period_id,
                    f"promo_{clip_id}",
                    product_name,
                    1010.0,
                    1060.0,
                    str(clip_path),
                    status,
                    11 if create_file else 0,
                    50_000_000,
                    asset_id,
                    import_job_id,
                    "",
                ),
            )
        return clip_path

    def _configure_cloud(self, config: dict | None = None):
        body = _full_cloud_config() if config is None else config
        response = self.client.patch("/api/v1/settings/cloud", headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)

    def _patch_secrets(self, secrets: dict[str, str | None]):
        return patch(
            "app.core.credentials.read_secret",
            side_effect=lambda name, service=None: secrets.get(name),
        )

    def test_single_import_without_body_is_backwards_compatible(self):
        self._add_clip("clip_compat_1")
        self._add_clip("clip_compat_2")

        # Empty body without Content-Type header
        res1 = self.client.post("/api/v1/live/product-clips/clip_compat_1/import", headers=self.headers)
        self.assertEqual(res1.status_code, 202, res1.text)
        job1 = res1.json()
        self.assertEqual(job1["kind"], "import")
        self.assertNotIn("auto_roughcut", job1["payload"])

        # Empty body with Content-Type: application/json (mirrors desktop/src/api.ts)
        res2 = self.client.post(
            "/api/v1/live/product-clips/clip_compat_2/import",
            headers={**self.headers, "Content-Type": "application/json"},
        )
        self.assertEqual(res2.status_code, 202, res2.text)
        job2 = res2.json()
        self.assertEqual(job2["kind"], "import")
        self.assertNotIn("auto_roughcut", job2["payload"])

    def test_single_import_auto_roughcut_validates_cloud_and_oss_config_returning_400(self):
        self._add_clip("clip_cfg")

        # Case 1: completely unconfigured cloud settings
        with self._patch_secrets({}):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_cfg/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("云端设置", res.json()["detail"])

        # Case 2: missing each required secret one by one
        self._configure_cloud()
        for missing_secret in ("llm_api_key", "asr_api_key", "oss_access_key_id", "oss_access_key_secret"):
            secrets = _full_secrets()
            secrets[missing_secret] = None
            with self.subTest(missing_secret=missing_secret), self._patch_secrets(secrets):
                res = self.client.post(
                    "/api/v1/live/product-clips/clip_cfg/import",
                    headers=self.headers,
                    json={"auto_roughcut": True},
                )
            self.assertEqual(res.status_code, 400, res.text)
            self.assertIn("云端设置", res.json()["detail"])

        # Case 3: missing OSS bucket
        bad_cfg = _full_cloud_config()
        bad_cfg["oss_bucket"] = ""
        self._configure_cloud(bad_cfg)
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_cfg/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("OSS", res.json()["detail"])
        # Ensure nothing was queued
        self.assertEqual(self.store.jobs(limit=20), [])

    def test_single_import_auto_roughcut_rejects_empty_product_name_with_409(self):
        self._add_clip("clip_unnamed", product_name="   ")
        self._configure_cloud()
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_unnamed/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(res.json()["detail"], "该商品片段暂无商品名称，无法自动粗剪")
        self.assertEqual(self.store.jobs(limit=20), [])

    def test_single_import_auto_roughcut_snapshots_default_prompt_without_secrets(self):
        self._add_clip("clip_snap", product_name="冰丝防晒开衫")
        self._configure_cloud()
        custom_prompt = change_editing_prompt(
            self.store,
            None,
            EditingPromptDraft(name="防晒专场模板", prompt="优先保留防晒指数、冰凉触感和版型展示。", is_default=True),
        )
        secrets = _full_secrets()
        with self._patch_secrets(secrets):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_snap/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        job = res.json()
        payload = job["payload"]
        self.assertTrue(payload["auto_roughcut"])
        snapshot = payload["auto_roughcut_snapshot"]
        self.assertEqual(snapshot["prompt_id"], custom_prompt["id"])
        self.assertEqual(snapshot["prompt_name"], "防晒专场模板")
        self.assertEqual(snapshot["instructions"], "优先保留防晒指数、冰凉触感和版型展示。")
        self.assertEqual(snapshot["target_duration_us"], 60_000_000)
        self.assertEqual(snapshot["duration_tolerance_us"], 15_000_000)
        self.assertEqual(snapshot["config"]["planner_model"], "qwen-max")
        self.assertEqual(snapshot["config"]["oss_bucket"], "douyincut-test")

        serialized = json.dumps(payload, ensure_ascii=False)
        for secret_value in secrets.values():
            self.assertNotIn(secret_value, serialized)

    def test_worker_chains_import_to_analyze_with_draft_and_prevents_duplicates(self):
        clip_path = self._add_clip("clip_chain", product_name="轻奢真丝衬衫")
        self._configure_cloud()
        custom_prompt = change_editing_prompt(
            self.store,
            None,
            EditingPromptDraft(name="真丝口播模板", prompt="重点保留面料光泽与尺码建议。", is_default=True),
        )
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_chain/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        import_job_id = res.json()["id"]

        fake_asset = Asset(
            id="asset_chain001",
            path=str(clip_path),
            name=clip_path.name,
            sha256="a" * 64,
            duration_us=50_000_000,
            width=1080,
            height=1920,
            has_audio=True,
        )
        worker = Worker(self.settings)
        with patch("app.worker.import_asset", return_value=fake_asset):
            ran = worker.run_once(kinds=("import",))
        self.assertTrue(ran)

        finished_import = self.store.job(import_job_id)
        self.assertEqual(finished_import["state"], "succeeded")
        self.assertEqual(finished_import["result"]["asset_id"], "asset_chain001")
        analyze_job_id = finished_import["result"].get("analyze_job_id")
        self.assertTrue(analyze_job_id)

        # Clip marked as imported
        session_detail = self.live.recording_session(self.monitor["id"], self.session_id)
        clip_row = next(c for c in session_detail["product_clips"] if c["id"] == "clip_chain")
        self.assertEqual(clip_row["status"], "imported")
        self.assertEqual(clip_row["asset_id"], "asset_chain001")

        # Project draft saved with snapshot template
        detail = project_detail(self.store, "asset_chain001")
        self.assertEqual(detail["draft"]["product_name"], "轻奢真丝衬衫")
        self.assertEqual(detail["draft"]["prompt_id"], custom_prompt["id"])
        self.assertEqual(detail["draft"]["prompt_name"], "真丝口播模板")
        self.assertEqual(detail["draft"]["instructions"], "重点保留面料光泽与尺码建议。")

        # Queued analyze job payload matches POST /api/v1/assets/{id}/analyze
        analyze_job = self.store.job(analyze_job_id)
        self.assertEqual(analyze_job["kind"], "analyze")
        self.assertEqual(analyze_job["state"], "queued")
        ap = analyze_job["payload"]
        self.assertEqual(ap["asset_id"], "asset_chain001")
        self.assertEqual(ap["product_name"], "轻奢真丝衬衫")
        self.assertEqual(ap["prompt_id"], custom_prompt["id"])
        self.assertEqual(ap["prompt_name"], "真丝口播模板")
        self.assertEqual(ap["instructions"], "重点保留面料光泽与尺码建议。")
        self.assertEqual(ap["supplement"], "")
        self.assertEqual(ap["target_duration_us"], 60_000_000)
        self.assertEqual(ap["duration_tolerance_us"], 15_000_000)
        self.assertFalse(ap["refresh_asr"])
        self.assertNotIn("short_filler_filter", ap)
        self.assertEqual(ap["config"]["planner_model"], "qwen-max")

        # Re-executing cached import (e.g. crash recovery) must NOT enqueue a second analyze job
        # Even if cache lost analyze_job_id, active analyze check still prevents duplicate queueing.
        self.store.cache(f"job-result:{import_job_id}", {"asset_id": "asset_chain001"})
        replayed = worker.execute(self.store.job(import_job_id), None)
        self.assertEqual(replayed["analyze_job_id"], analyze_job_id)
        analyze_jobs = [j for j in self.store.jobs(limit=20) if j["kind"] == "analyze"]
        self.assertEqual(len(analyze_jobs), 1)

    def test_worker_skips_auto_roughcut_when_asset_has_no_audio(self):
        clip_path = self._add_clip("clip_silent", product_name="无声展示品")
        self._configure_cloud()
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_silent/import",
                headers=self.headers,
                json={"auto_roughcut": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        import_job_id = res.json()["id"]

        silent_asset = Asset(
            id="asset_silent01",
            path=str(clip_path),
            name=clip_path.name,
            sha256="b" * 64,
            duration_us=30_000_000,
            width=1080,
            height=1920,
            has_audio=False,
        )
        worker = Worker(self.settings)
        with (
            patch("app.worker.import_asset", return_value=silent_asset),
            self.assertLogs("douyincut.worker", level="WARNING") as logs,
        ):
            ran = worker.run_once(kinds=("import",))
        self.assertTrue(ran)
        self.assertTrue(any("no audio track" in msg for msg in logs.output))

        finished_import = self.store.job(import_job_id)
        self.assertEqual(finished_import["state"], "succeeded")
        self.assertEqual(finished_import["result"]["asset_id"], "asset_silent01")
        self.assertNotIn("analyze_job_id", finished_import["result"])
        analyze_jobs = [j for j in self.store.jobs(limit=20) if j["kind"] == "analyze"]
        self.assertEqual(analyze_jobs, [])

    def test_session_product_clips_default_order_follows_split_creation_time(self):
        # Create two clips where the later-split clip has an EARLIER timeline start.
        clip_early_split = self.live.begin_segment_product_clip(
            {"id": self.segment_id, "session_id": self.session_id, "segment_index": 1},
            {
                "id": self.period_id,
                "promotion_id": "promo_late_timeline",
                "product_name": "时间线靠后先切分",
                "abs_start": 1300.0,
                "abs_end": 1360.0,
            },
            self.session_dir / "clip_early_split.mp4",
        )
        early_period_id = "period_early_timeline"
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_product_periods (id, session_id, promotion_id, product_name, started, ended) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (early_period_id, self.session_id, "promo_early_timeline", "时间线靠前但后切分", 1050.0, 1110.0),
            )
            conn.execute(
                "INSERT INTO live_product_clip_timestamps(clip_id, created) VALUES(?, ?) "
                "ON CONFLICT(clip_id) DO UPDATE SET created=excluded.created",
                (clip_early_split, 2000.0),
            )
        clip_late_split = self.live.begin_segment_product_clip(
            {"id": self.segment_id, "session_id": self.session_id, "segment_index": 1},
            {
                "id": early_period_id,
                "promotion_id": "promo_early_timeline",
                "product_name": "时间线靠前但后切分",
                "abs_start": 1050.0,
                "abs_end": 1110.0,
            },
            self.session_dir / "clip_late_split.mp4",
        )
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_product_clip_timestamps(clip_id, created) VALUES(?, ?) "
                "ON CONFLICT(clip_id) DO UPDATE SET created=excluded.created",
                (clip_late_split, 2100.0),
            )

        detail = self.live.recording_session(self.monitor["id"], self.session_id)
        clips = detail["product_clips"]
        self.assertEqual([c["id"] for c in clips], [clip_late_split, clip_early_split])
        self.assertEqual([c["created"] for c in clips], [2100.0, 2000.0])

    def test_auto_finecut_chains_import_to_finecut_with_defaults_status_activity_and_toasts(self):
        clip_path = self._add_clip("clip_fc", product_name="轻羽三防羽绒服")
        # 1. Missing cloud config rejects immediately with 400
        res_missing = self.client.post(
            "/api/v1/live/product-clips/clip_fc/import",
            headers=self.headers,
            json={"auto_finecut": True},
        )
        self.assertEqual(res_missing.status_code, 400, res_missing.text)

        self._configure_cloud()
        # 2. Save custom default finecut parameters
        saved_settings = self.client.put(
            "/api/v1/finecut/settings",
            headers=self.headers,
            json={
                "music_dir": "",
                "default_target_duration": 45,
                "default_count": 2,
                "default_music": "pulse",
                "default_skills": ["fast-hook-short", "cover-editorial-studio", "copy-douyin-natural"],
            },
        )
        self.assertEqual(saved_settings.status_code, 200, saved_settings.text)
        self.assertEqual(saved_settings.json()["default_target_duration"], 45)
        self.assertEqual(saved_settings.json()["default_count"], 2)
        self.assertEqual(saved_settings.json()["default_music"], "pulse")
        self.assertEqual(
            saved_settings.json()["default_skills"],
            ["fast-hook-short", "cover-editorial-studio", "copy-douyin-natural"],
        )

        # 3. Enqueue auto_finecut on unimported clip
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_fc/import",
                headers=self.headers,
                json={"auto_finecut": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        import_job = res.json()
        self.assertTrue(import_job["payload"]["auto_finecut"])

        # 4. Worker executes import and automatically enqueues finecut job
        # Use a sub-millisecond remainder >= 500us to guard against rounding above duration_us // 1000
        fake_asset = Asset(
            id="asset_fc001",
            path=str(clip_path),
            name=clip_path.name,
            sha256="b" * 64,
            duration_us=52_000_700,
            width=1080,
            height=1920,
            has_audio=True,
        )
        worker = Worker(self.settings)
        with patch("app.worker.import_asset", return_value=fake_asset):
            self.assertTrue(worker.run_once(kinds=("import",)))

        jobs = self.store.jobs(limit=20)
        fc_jobs = [j for j in jobs if j["kind"] == "finecut"]
        self.assertEqual(len(fc_jobs), 1)
        fc_job = fc_jobs[0]
        fc_req = fc_job["payload"]["request"]
        self.assertEqual(fc_req["product"], "轻羽三防羽绒服")
        self.assertEqual(fc_req["target_duration"], 45)
        self.assertEqual(fc_req["count"], 2)
        self.assertEqual(fc_req["music"], "pulse")
        self.assertEqual(fc_req["instructions"], "")
        self.assertEqual(
            fc_req["skills"],
            ["fast-hook-short", "cover-editorial-studio", "copy-douyin-natural"],
        )
        self.assertEqual(fc_req["sources"][0]["id"], "asset_fc001")
        self.assertEqual(fc_req["sources"][0]["end"], 52_000)
        from app.finecut.protocol import Request as FinecutRequest
        from app.finecut.service import sources as validate_finecut_sources
        self.assertIn(0, validate_finecut_sources(self.store, FinecutRequest.model_validate(fc_req)))
        session_id = fc_req["session"]

        # 5. Activity snapshot exposes session_id for direct navigation
        from app.activity import activity_snapshot
        snap = activity_snapshot(self.store)
        fc_activity = [item for item in snap["jobs"] if item["kind"] == "finecut"]
        self.assertEqual(len(fc_activity), 1)
        self.assertEqual(fc_activity[0]["session_id"], session_id)
        self.assertEqual(fc_activity[0]["title"], "轻羽三防羽绒服")

        # 6. Recording session clip carries finecut_status and finecut_only project_status (not roughcut_pending)
        detail = self.live.recording_session(self.monitor["id"], self.session_id)
        clip_row = next(c for c in detail["product_clips"] if c["id"] == "clip_fc")
        self.assertEqual(clip_row["project_status"], "finecut_only")
        self.assertEqual(clip_row["finecut_status"]["session_id"], session_id)
        self.assertEqual(clip_row["finecut_status"]["state"], "queued")
        listed_before = self.client.get("/api/v1/projects", headers=self.headers).json()
        self.assertEqual(listed_before["items"], [])

        # 7. Calling auto_finecut again on an already-imported clip with active finecut is idempotent
        with self._patch_secrets(_full_secrets()):
            res_again = self.client.post(
                "/api/v1/live/product-clips/clip_fc/import",
                headers=self.headers,
                json={"auto_finecut": True},
            )
        self.assertEqual(res_again.status_code, 202, res_again.text)
        self.assertEqual(res_again.json()["id"], fc_job["id"])

        # 8. Finecut completion & failure emit Windows toast notifications with target page actions
        toasts: list[tuple[str, str, dict | None]] = []
        with (
            patch("app.finecut.service.produce", return_value={"versions": []}),
            patch(
                "app.live_monitoring.notifications.show_toast",
                side_effect=lambda t, b, *, action=None: toasts.append((t, b, action)) or True,
            ),
        ):
            self.assertTrue(worker.run_once(kinds=("finecut",)))
        self.assertEqual(len(toasts), 1)
        self.assertIn("智能精剪已完成", toasts[0][0])
        self.assertEqual((toasts[0][2] or {}).get("kind"), "finecut")

        # 8b. Completed finecut-only clip stays finecut_only until explicitly promoted to roughcut
        detail_done = self.live.recording_session(self.monitor["id"], self.session_id)
        clip_done = next(c for c in detail_done["product_clips"] if c["id"] == "clip_fc")
        self.assertEqual(clip_done["project_status"], "finecut_only")
        self.assertEqual(clip_done["finecut_status"]["state"], "succeeded")

        # 9. Already-imported clip after completion starts a fresh finecut job & failure notifies
        with self._patch_secrets(_full_secrets()):
            res_second = self.client.post(
                "/api/v1/live/product-clips/clip_fc/import",
                headers=self.headers,
                json={"auto_finecut": True},
            )
        self.assertEqual(res_second.status_code, 202, res_second.text)
        self.assertNotEqual(res_second.json()["id"], fc_job["id"])
        with (
            patch("app.finecut.service.produce", side_effect=RuntimeError("审片超时")),
            patch(
                "app.live_monitoring.notifications.show_toast",
                side_effect=lambda t, b, *, action=None: toasts.append((t, b, action)) or True,
            ),
        ):
            self.assertTrue(worker.run_once(kinds=("finecut",)))
        self.assertEqual(len(toasts), 2)
        self.assertIn("智能精剪失败", toasts[1][0])
        self.assertIn("审片超时", toasts[1][1])
        self.assertEqual((toasts[1][2] or {}).get("kind"), "finecut")

        # 10. Promoting a finecut_only clip to roughcut upgrades asset purpose, writes draft, and surfaces it in /projects
        res_promote = self.client.post(
            "/api/v1/live/product-clips/clip_fc/import",
            headers=self.headers,
        )
        self.assertEqual(res_promote.status_code, 202, res_promote.text)
        promoted_body = res_promote.json()
        self.assertEqual(promoted_body["asset_id"], "asset_fc001")
        self.assertEqual(promoted_body["state"], "imported")
        self.assertTrue(promoted_body.get("promoted_to_project"))
        self.assertEqual(self.store.get("asset", "asset_fc001")["purpose"], "project")
        from app.projects.service import project_detail
        proj_detail = project_detail(self.store, "asset_fc001")
        self.assertEqual(proj_detail["draft"]["product_name"], "轻羽三防羽绒服")
        listed_after = self.client.get("/api/v1/projects", headers=self.headers).json()
        self.assertEqual([item["id"] for item in listed_after["items"]], ["asset_fc001"])
        detail_promoted = self.live.recording_session(self.monitor["id"], self.session_id)
        clip_promoted = next(c for c in detail_promoted["product_clips"] if c["id"] == "clip_fc")
        self.assertEqual(clip_promoted["project_status"], "roughcut_pending")

    def test_promote_finecut_only_atomicity_stale_asset_delete_protection_and_cross_merge(self):
        from app.finecut.service import delete_session as delete_finecut_session
        from app.projects.service import ProjectDraft, project_detail, project_workflow_statuses, save_draft

        self._configure_cloud()
        clip_path = self._add_clip("clip_atomic", product_name="云朵绒卫衣")
        with self._patch_secrets(_full_secrets()):
            res = self.client.post(
                "/api/v1/live/product-clips/clip_atomic/import",
                headers=self.headers,
                json={"auto_finecut": True},
            )
        self.assertEqual(res.status_code, 202, res.text)
        fake_asset = Asset(
            id="asset_atomic1",
            path=str(clip_path),
            name=clip_path.name,
            sha256="c" * 64,
            duration_us=40_000_000,
            width=1080,
            height=1920,
            has_audio=True,
        )
        worker = Worker(self.settings)
        with patch("app.worker.import_asset", return_value=fake_asset):
            self.assertTrue(worker.run_once(kinds=("import",)))
        with patch("app.finecut.service.produce", return_value={"versions": []}):
            self.assertTrue(worker.run_once(kinds=("finecut",)))

        detail_done = self.live.recording_session(self.monitor["id"], self.session_id)
        clip_done = next(c for c in detail_done["product_clips"] if c["id"] == "clip_atomic")
        self.assertEqual(clip_done["project_status"], "finecut_only")
        self.assertEqual(clip_done["finecut_status"]["state"], "succeeded")
        fc_session_id = clip_done["finecut_status"]["session_id"]

        # 1. Draft write failure during promote rolls back BOTH asset purpose and project draft atomically
        with patch("app.live_monitoring.service.save_draft_in_conn", side_effect=RuntimeError("db write fail")):
            with self.assertRaises(RuntimeError):
                self.live.import_product_clip("clip_atomic")
        self.assertEqual(self.store.get("asset", "asset_atomic1")["purpose"], "finecut")
        with self.store.connection() as conn:
            self.assertIsNone(
                conn.execute("SELECT 1 FROM objects WHERE kind='project' AND id='asset_atomic1'").fetchone()
            )
            self.assertEqual(project_workflow_statuses(conn, {"asset_atomic1"})["asset_atomic1"], "finecut_only")

        # 2. Succeeding direct promote right after finecut completion writes draft and upgrades purpose
        res_ok = self.client.post("/api/v1/live/product-clips/clip_atomic/import", headers=self.headers)
        self.assertEqual(res_ok.status_code, 202, res_ok.text)
        self.assertTrue(res_ok.json().get("promoted_to_project"))
        self.assertEqual(self.store.get("asset", "asset_atomic1")["purpose"], "project")
        self.assertEqual(project_detail(self.store, "asset_atomic1")["draft"]["product_name"], "云朵绒卫衣")

        # 3. Repeat promote does NOT overwrite an edited user draft
        save_draft(self.store, "asset_atomic1", ProjectDraft(product_name="用户手动改过的标题"))
        res_repeat = self.client.post("/api/v1/live/product-clips/clip_atomic/import", headers=self.headers)
        self.assertEqual(res_repeat.status_code, 202, res_repeat.text)
        self.assertFalse(res_repeat.json().get("promoted_to_project", False))
        self.assertEqual(project_detail(self.store, "asset_atomic1")["draft"]["product_name"], "用户手动改过的标题")

        # 4. Deleting the last finecut session after promotion preserves the promoted project and draft
        delete_finecut_session(self.store, fc_session_id, self.settings.data_dir)
        self.assertEqual(self.store.get("asset", "asset_atomic1")["purpose"], "project")
        self.assertEqual(project_detail(self.store, "asset_atomic1")["draft"]["product_name"], "用户手动改过的标题")
        self.assertEqual(
            [item["id"] for item in self.client.get("/api/v1/projects", headers=self.headers).json()["items"]],
            ["asset_atomic1"],
        )

        # 5. Stale imported clip whose asset no longer exists returns 409 instead of fake success
        self._add_clip("clip_stale", product_name="已失效商品", status="imported", asset_id="asset_missing_999")
        res_stale = self.client.post("/api/v1/live/product-clips/clip_stale/import", headers=self.headers)
        self.assertEqual(res_stale.status_code, 409, res_stale.text)

        # 6. has_roughcut_task aligns finecut_only with project_list (asset with succeeded analyze job is NOT finecut_only)
        task_asset = Asset(
            id="asset_fc_with_task",
            path=str(clip_path),
            name=clip_path.name,
            sha256="d" * 64,
            duration_us=30_000_000,
            width=1080,
            height=1920,
            has_audio=True,
            purpose="finecut",
        )
        self.store.put("asset", task_asset.model_dump())
        with self.store.connection() as conn:
            self.assertEqual(
                project_workflow_statuses(conn, {"asset_fc_with_task"})["asset_fc_with_task"],
                "finecut_only",
            )
            conn.execute(
                "INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,?,?,?)",
                ("job_an_done", "analyze", json.dumps({"asset_id": "asset_fc_with_task"}), "succeeded", 100.0, 100.0),
            )
            self.assertEqual(
                project_workflow_statuses(conn, {"asset_fc_with_task"})["asset_fc_with_task"],
                "roughcut_pending",
            )

        # 7. Cross-session merged clip list returns finecut_status alongside finecut_only
        cross_path = self.settings.data_dir / "recordings" / "live" / self.monitor["id"] / "cross_merged" / "cross_fc.mp4"
        cross_path.parent.mkdir(parents=True, exist_ok=True)
        cross_path.write_bytes(b"fake-cross-mp4")
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,size_bytes,duration_us,asset_id,import_job_id,error,created"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "cross_fc_1",
                    self.monitor["id"],
                    "跨场次精剪商品",
                    "promo_cross",
                    "[]",
                    str(cross_path),
                    "completed",
                    14,
                    35_000_000,
                    None,
                    None,
                    "",
                    200.0,
                ),
            )
        with self._patch_secrets(_full_secrets()):
            res_cross = self.client.post(
                "/api/v1/live/product-clips/cross_fc_1/import",
                headers=self.headers,
                json={"auto_finecut": True},
            )
        self.assertEqual(res_cross.status_code, 202, res_cross.text)
        cross_asset = Asset(
            id="asset_cross_fc1",
            path=str(cross_path),
            name=cross_path.name,
            sha256="e" * 64,
            duration_us=35_000_000,
            width=1080,
            height=1920,
            has_audio=True,
        )
        with patch("app.worker.import_asset", return_value=cross_asset):
            self.assertTrue(worker.run_once(kinds=("import",)))
        cross_list = self.live.list_cross_session_merges(self.monitor["id"])["items"]
        cross_row = next(item for item in cross_list if item["id"] == "cross_fc_1")
        self.assertEqual(cross_row["project_status"], "finecut_only")
        self.assertIsNotNone(cross_row["finecut_status"])
        self.assertEqual(cross_row["finecut_status"]["state"], "queued")


if __name__ == "__main__":
    unittest.main()
