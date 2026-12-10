import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Candidate, Product, Transcript
from app.core.storage import Store
from app.media.editing import build_plan
from app.integrations.jianying.service import (
    create_jianying_draft,
    draft_root,
    jianying_drafts_status,
    save_configured_drafts_dir,
)
from app.media.processing import import_asset, run_process


class JianyingDraftSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data")
        self.settings.prepare()
        self.store = Store(self.settings.database)

    def test_custom_dir_persists_ignores_env_and_resets_to_auto(self):
        custom = self.root / "JianyingPro Drafts"
        custom.mkdir()
        env_dir = self.root / "env-ignored"
        env_dir.mkdir()
        with patch.dict(os.environ, {"DOUYINCUT_JIANYING_DRAFTS_DIR": str(env_dir)}):
            saved = save_configured_drafts_dir(self.store, str(custom))
            self.assertEqual(saved["source"], "custom")
            self.assertTrue(saved["exists"])
            self.assertEqual(saved["effective_dir"], str(custom.resolve()))
            self.assertEqual(draft_root(self.store), custom.resolve())

            # Removing the custom directory surfaces an actionable error instead of falling back silently.
            custom.rmdir()
            missing_status = jianying_drafts_status(self.store)
            self.assertEqual(missing_status["source"], "custom")
            self.assertFalse(missing_status["exists"])
            with self.assertRaisesRegex(RuntimeError, "本地设置"):
                draft_root(self.store)

            # Clearing custom config restores auto-detection and still ignores env vars.
            with patch("app.integrations.jianying.service.detected_default_draft_root", return_value=None):
                cleared = save_configured_drafts_dir(self.store, None)
                self.assertEqual(cleared["source"], "missing")
                self.assertFalse(cleared["exists"])
                self.assertIsNone(cleared["configured_dir"])
                with self.assertRaisesRegex(RuntimeError, "本地设置"):
                    draft_root(self.store)

    def test_validation_rejects_relative_missing_and_file_paths(self):
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            save_configured_drafts_dir(self.store, "relative/path")
        with self.assertRaisesRegex(ValueError, "不存在"):
            save_configured_drafts_dir(self.store, str(self.root / "missing-dir"))
        file_path = self.root / "not-a-dir.txt"
        file_path.write_text("hi", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "不是文件夹"):
            save_configured_drafts_dir(self.store, str(file_path))

    def test_jianying_drafts_settings_api_endpoints(self):
        token = "test-session-token"
        headers = {"X-Session-Token": token}
        app = create_app(self.settings, token=token)
        client = TestClient(app)
        self.addCleanup(client.close)
        custom = self.root / "Custom Drafts"
        custom.mkdir()

        response = client.put("/api/v1/settings/jianying-drafts", headers=headers, json={"drafts_dir": str(custom)})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["source"], "custom")
        self.assertEqual(body["effective_dir"], str(custom.resolve()))

        fetched = client.get("/api/v1/settings/jianying-drafts", headers=headers)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json()["effective_dir"], str(custom.resolve()))

        with patch("os.startfile", create=True) as mock_startfile, patch("os.name", "nt"):
            opened = client.post("/api/v1/settings/jianying-drafts/open", headers=headers)
            self.assertEqual(opened.status_code, 200)
            self.assertEqual(opened.json(), {"opened": True, "path": str(custom.resolve())})
            mock_startfile.assert_called_once_with(str(custom.resolve()))

        invalid = client.put("/api/v1/settings/jianying-drafts", headers=headers,
                             json={"drafts_dir": str(self.root / "nope")})
        self.assertEqual(invalid.status_code, 422)

        reset = client.put("/api/v1/settings/jianying-drafts", headers=headers, json={"drafts_dir": None})
        self.assertEqual(reset.status_code, 200)
        self.assertIsNone(reset.json()["configured_dir"])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 与 ffprobe")
class JianyingDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data", ffmpeg=shutil.which("ffmpeg"),
                                 ffprobe=shutil.which("ffprobe"))
        self.settings.prepare()
        self.source = self.root / "直播.mp4"
        run_process([self.settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                     "color=s=160x120:r=25:d=6", "-f", "lavfi", "-i",
                     "sine=frequency=440:sample_rate=48000:duration=6",
                     "-c:v", "libx264", "-c:a", "aac", "-shortest", str(self.source)])
        self.asset = import_asset(self.source, self.settings)
        product = Product(name="奶黃千層", confirmed=True)
        candidates = [
            Candidate(source_asset_id=self.asset.id, start_us=500_000, end_us=2_000_000,
                      product_id=product.id, reason="展示上身", evidence="显瘦透气"),
            Candidate(source_asset_id=self.asset.id, start_us=3_500_000, end_us=5_000_000,
                      product_id=product.id, reason="介绍面料", evidence="柔软亲肤"),
        ]
        transcripts = [
            Transcript(source_asset_id=self.asset.id, start_us=500_000, end_us=2_000_000,
                       text="上身显瘦。"),
            Transcript(source_asset_id=self.asset.id, start_us=3_500_000, end_us=5_000_000,
                       text="面料柔软。"),
        ]
        self.plan = build_plan(product, candidates, {self.asset.id: self.asset}, transcripts, target_us=3_000_000,
                               ordered_ids=[candidate.id for candidate in candidates])

    def test_draft_has_separate_timeline_clips_and_private_media_copies(self):
        output_root = self.root / "jianying-projects"
        with patch.dict(os.environ, {"PATH": ""}), \
                patch("app._vendor.pyJianYingDraft.local_materials.pymediainfo", None):
            result = create_jianying_draft(self.plan, {self.asset.id: self.asset}, self.settings, "job_12345678",
                                           drafts_dir=output_root)
        draft_path = Path(result["draft_path"])
        content = json.loads((draft_path / "draft_info.json").read_text(encoding="utf-8"))
        metadata = json.loads((draft_path / "draft_meta_info.json").read_text(encoding="utf-8"))
        track = next(track for track in content["tracks"] if track["name"] == "DouyinCut 视频")
        segments = track["segments"]
        self.assertEqual(len(segments), 2)
        self.assertEqual([segment["target_timerange"]["start"] for segment in segments], [0, 1_500_000])
        self.assertEqual([segment["target_timerange"]["duration"] for segment in segments], [1_500_000, 1_500_000])
        self.assertEqual(
            [segment["source_timerange"] for segment in segments],
            [{"start": 500_000, "duration": 1_500_000}, {"start": 3_500_000, "duration": 1_500_000}],
        )
        video_materials = content["materials"]["videos"]
        paths = [Path(material["path"]) for material in video_materials]
        source_copy = draft_path / "Resources" / "DouyinCut_source.mp4"
        self.assertEqual(len(paths), 2)
        self.assertEqual(len({material["id"] for material in video_materials}), 2)
        self.assertTrue(all(path.resolve() == source_copy.resolve() for path in paths))
        self.assertTrue(all(material["duration"] == self.asset.duration_us for material in video_materials))
        self.assertTrue(all(draft_path.name in str(path) for path in paths))
        self.assertLessEqual(len(draft_path.name), 36)
        self.assertTrue(all(path.resolve() != Path(self.asset.path).resolve() for path in paths))
        media_entries = next(group["value"] for group in metadata["draft_materials"] if group["type"] == 0)
        self.assertEqual(len(media_entries), 1)
        source_entry = media_entries[0]
        self.assertEqual(Path(source_entry["file_Path"]), source_copy)
        self.assertEqual(source_copy.read_bytes(), self.source.read_bytes())
        self.assertTrue(all(material["local_material_id"] == source_entry["id"] for material in video_materials))
        self.assertEqual(source_entry["metetype"], "video")
        self.assertEqual(source_entry["duration"], self.asset.duration_us)
        self.assertEqual((source_entry["width"], source_entry["height"]), (self.asset.width, self.asset.height))
        self.assertEqual(source_entry["roughcut_time_range"], {"start": 0, "duration": self.asset.duration_us})
        self.assertEqual(result["clip_count"], 2)
        self.assertEqual(result["subtitle_count"], 2)
        subtitle_track = next(track for track in content["tracks"] if track["name"] == "DouyinCut 字幕")
        self.assertEqual([segment["target_timerange"]["start"] for segment in subtitle_track["segments"]],
                         [0, 1_500_000])
        text_materials = {material["id"]: json.loads(material["content"])
                          for material in content["materials"]["texts"]}
        captions = [text_materials[segment["material_id"]] for segment in subtitle_track["segments"]]
        self.assertEqual([caption["text"] for caption in captions], ["上身显瘦。", "面料柔软。"])
        self.assertTrue(all("effectStyle" not in caption["styles"][0] for caption in captions))
        self.assertEqual(content["materials"]["effects"], [])
        self.assertTrue(all(segment["clip"]["transform"]["y"] == -0.8
                            for segment in subtitle_track["segments"]))
        retried = create_jianying_draft(self.plan, {self.asset.id: self.asset}, self.settings, "job_12345678",
                                        drafts_dir=output_root)
        self.assertEqual(retried, result)
        self.assertEqual(len(list((draft_path / "Resources").glob("*.mp4"))), 1)

    def test_failed_generation_removes_partial_draft(self):
        output_root = self.root / "jianying-projects"
        checkpoints = 0

        def stop_during_source_copy():
            nonlocal checkpoints
            checkpoints += 1
            if checkpoints == 2:
                raise RuntimeError("cancel test")

        with self.assertRaisesRegex(RuntimeError, "cancel test"):
            create_jianying_draft(self.plan, {self.asset.id: self.asset}, self.settings,
                                  "job_cancelled", checkpoint=stop_during_source_copy,
                                  drafts_dir=output_root)
        self.assertEqual(list(output_root.iterdir()), [])

    def test_cover_is_copied_and_written_to_both_draft_metadata_files(self):
        output_root = self.root / "jianying-projects-with-cover"
        cover = self.root / "generated-cover.png"
        run_process([self.settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                     "color=c=red:s=300x400", "-frames:v", "1", str(cover)])
        references = (self.root / "reference-one.png", self.root / "reference-two.jpg")
        for reference, color in zip(references, ("blue", "green"), strict=True):
            run_process([self.settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                         f"color=c={color}:s=240x160", "-frames:v", "1", str(reference)])
        with patch.dict(os.environ, {"PATH": ""}), \
                patch("app._vendor.pyJianYingDraft.local_materials.pymediainfo", None):
            result = create_jianying_draft(self.plan, {self.asset.id: self.asset}, self.settings,
                                           "job_cover_test", cover_image_path=cover,
                                           reference_image_paths=references, drafts_dir=output_root)
        draft_path = Path(result["draft_path"])
        cover_copy = draft_path / "Resources" / "DouyinCut_cover.jpg"
        cover_resource = next((draft_path / "Resources" / "cover").glob("*.jpg"))
        cover_preview = draft_path / "draft_cover.jpg"
        content = json.loads((draft_path / "draft_info.json").read_text(encoding="utf-8"))
        metadata = json.loads((draft_path / "draft_meta_info.json").read_text(encoding="utf-8"))
        self.assertTrue(cover_copy.is_file())
        self.assertEqual(cover_copy.read_bytes()[:2], b"\xff\xd8")
        image_info = json.loads(subprocess.check_output([
            self.settings.ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height", "-of", "json", str(cover_resource),
        ], text=True))["streams"][0]
        self.assertEqual((image_info["codec_name"], image_info["width"], image_info["height"]),
                         ("mjpeg", 300, 400))
        self.assertTrue(cover_preview.is_file())
        self.assertEqual(cover_preview.read_bytes()[:2], b"\xff\xd8")
        self.assertEqual(cover_resource.read_bytes(), cover_copy.read_bytes())
        self.assertEqual(cover_preview.read_bytes(), cover_copy.read_bytes())
        self.assertTrue(cover.is_file())
        self.assertNotIn("static_cover_image_path", content)
        self.assertFalse((draft_path / "Timelines").exists(),
                         "不能预先生成没有工程结构的时间线目录")
        self.assertTrue(content["cover_enable"])
        self.assertEqual(content["cover"]["type"], "image")
        self.assertEqual(content["cover"]["sub_type"], "local")
        cover_draft = content["cover"]["cover_draft"]
        self.assertEqual(content["cover"]["cover_draft_id"], cover_draft["id"])
        self.assertEqual(len(content["materials"]["drafts"]), 1)
        self.assertEqual(content["materials"]["drafts"][0]["draft"]["id"], cover_draft["id"])
        cover_track = cover_draft["tracks"][0]
        cover_segment = cover_track["segments"][0]
        end_frame = (content["duration"] * self.plan.canvas.fps + 999_999) // 1_000_000
        self.assertEqual(cover_segment["target_timerange"], {
            "start": (end_frame + self.plan.canvas.fps + 1) * 1_000_000 // self.plan.canvas.fps,
            "duration": 3_000_000,
        })
        self.assertEqual(cover_segment["render_index"], 101)
        self.assertEqual(cover_segment["track_render_index"], 101)
        self.assertEqual(cover_draft["materials"]["videos"][0]["check_flag"], 62978047)
        self.assertEqual(cover_track["segments"][0]["material_id"],
                         cover_draft["materials"]["videos"][0]["id"])
        self.assertEqual(cover_draft["materials"]["videos"][0]["type"], "photo")
        self.assertIn("##_draftpath_placeholder_", cover_draft["materials"]["videos"][0]["path"])
        self.assertTrue(cover_draft["materials"]["videos"][0]["path"].endswith(cover_resource.name))
        self.assertEqual(metadata["draft_cover"], "draft_cover.jpg")
        media_entries = next(group["value"] for group in metadata["draft_materials"] if group["type"] == 0)
        self.assertEqual([entry["metetype"] for entry in media_entries], ["video", "photo", "photo", "photo"])
        self.assertEqual(len({entry["id"] for entry in media_entries}), 4)
        self.assertEqual(Path(media_entries[0]["file_Path"]),
                         draft_path / "Resources" / "DouyinCut_source.mp4")
        for entry, reference in zip(media_entries[1:-1], references, strict=True):
            path = Path(entry["file_Path"])
            self.assertEqual(path.parent, draft_path / "Resources")
            self.assertEqual(path.suffix, reference.suffix)
            self.assertEqual(path.read_bytes(), reference.read_bytes())
            self.assertEqual((entry["width"], entry["height"]), (240, 160))
        self.assertEqual(len(content["materials"]["videos"]), 2)
        self.assertTrue(all(len(track["segments"]) == 2 for track in content["tracks"]))
        cover_entry = media_entries[-1]
        self.assertEqual(Path(cover_entry["file_Path"]), cover_resource)
        self.assertEqual(cover_entry["id"], cover_draft["materials"]["videos"][0]["local_material_id"])
        self.assertEqual((cover_entry["width"], cover_entry["height"], cover_entry["duration"]), (300, 400, 5_000_000))
        self.assertEqual(cover_entry["roughcut_time_range"], {"start": -1, "duration": -1})

    def test_override_directory_is_created(self):
        output_root = self.root / "configured" / "drafts"
        self.assertEqual(draft_root(override=output_root), output_root.resolve())
        self.assertTrue(output_root.is_dir())

    def test_unindexed_ts_source_is_remuxed_to_mp4_for_seekable_jianying_handles(self):
        ts_source = self.root / "raw_live.ts"
        run_process([
            self.settings.ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=s=160x120:r=25:d=6",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-f", "mpegts", str(ts_source),
        ])
        ts_asset = import_asset(ts_source, self.settings)
        product = Product(name="TS 源测试", confirmed=True)
        cand = Candidate(source_asset_id=ts_asset.id, start_us=1_000_000, end_us=3_000_000, product_id=product.id)
        plan = build_plan(product, [cand], {ts_asset.id: ts_asset}, [], target_us=2_000_000, ordered_ids=[cand.id])
        output_root = self.root / "jianying-ts"
        with patch.dict(os.environ, {"PATH": ""}), \
                patch("app._vendor.pyJianYingDraft.local_materials.pymediainfo", None):
            result = create_jianying_draft(plan, {ts_asset.id: ts_asset}, self.settings, "job_ts_handle",
                                           drafts_dir=output_root)
        draft_path = Path(result["draft_path"])
        source_mp4 = draft_path / "Resources" / "DouyinCut_source.mp4"
        self.assertTrue(source_mp4.is_file())
        content = json.loads((draft_path / "draft_info.json").read_text(encoding="utf-8"))
        track = next(t for t in content["tracks"] if t["name"] == "DouyinCut 视频")
        self.assertEqual(track["segments"][0]["source_timerange"], {"start": 1_000_000, "duration": 2_000_000})
        self.assertEqual(Path(content["materials"]["videos"][0]["path"]).resolve(), source_mp4.resolve())
        self.assertGreater(content["materials"]["videos"][0]["duration"], 5_000_000)
