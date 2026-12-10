import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Candidate, Product, Transcript
from app.core.storage import Store
from app.integrations.jianying.service import (
    DEFAULT_JIANYING_SUBTITLE_STYLE,
    JianyingSubtitleStyle,
    _hex_to_rgb_tuple,
    create_jianying_draft,
    jianying_subtitle_style,
    save_jianying_subtitle_style,
    wrap_subtitle_text,
)
from app.media.editing import build_plan


class JianyingSubtitleStyleUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data")
        self.settings.prepare()
        self.store = Store(self.settings.database)

    def test_defaults_match_existing_jianying_draft_style(self):
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.font_size, 5.0)
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.transform_y, -0.8)
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.text_color, "#ffffff")
        self.assertTrue(DEFAULT_JIANYING_SUBTITLE_STYLE.border_enabled)
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.border_color, "#000000")
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.border_width, 35.0)
        self.assertFalse(DEFAULT_JIANYING_SUBTITLE_STYLE.background_enabled)
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.background_color, "#000000")
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.background_alpha, 0.6)
        self.assertEqual(DEFAULT_JIANYING_SUBTITLE_STYLE.max_chars_per_line, 0)

        current = jianying_subtitle_style(self.store)
        self.assertTrue(current["is_default"])
        self.assertEqual(current["font_size"], 5.0)
        self.assertEqual(current["transform_y"], -0.8)
        self.assertEqual(jianying_subtitle_style(None), current)

    def test_save_reload_and_reset_subtitle_style_persistence(self):
        custom = {
            "font_size": 7.5,
            "transform_y": -0.65,
            "text_color": "#FFE066",
            "border_enabled": True,
            "border_color": "#1A2B3C",
            "border_width": 50.0,
            "background_enabled": True,
            "background_color": "#112233",
            "background_alpha": 0.75,
            "max_chars_per_line": 12,
        }
        saved = save_jianying_subtitle_style(self.store, custom)
        self.assertFalse(saved["is_default"])
        self.assertEqual(saved["text_color"], "#ffe066")
        self.assertEqual(saved["border_color"], "#1a2b3c")
        self.assertEqual(saved["background_color"], "#112233")
        self.assertEqual(saved["max_chars_per_line"], 12)

        reloaded = jianying_subtitle_style(Store(self.settings.database))
        self.assertEqual(reloaded, saved)

        reset = save_jianying_subtitle_style(self.store, None)
        self.assertTrue(reset["is_default"])
        self.assertEqual(reset["font_size"], 5.0)
        self.assertEqual(reset["transform_y"], -0.8)
        self.assertFalse(reset["background_enabled"])

    def test_hex_to_rgb_tuple(self):
        self.assertEqual(_hex_to_rgb_tuple("#ffffff"), (1.0, 1.0, 1.0))
        self.assertEqual(_hex_to_rgb_tuple("#000000"), (0.0, 0.0, 0.0))
        r, g, b = _hex_to_rgb_tuple("#ff8000")
        self.assertAlmostEqual(r, 1.0)
        self.assertAlmostEqual(g, 128 / 255.0)
        self.assertAlmostEqual(b, 0.0)
        with self.assertRaises(ValueError):
            _hex_to_rgb_tuple("ffffff")
        with self.assertRaises(ValueError):
            _hex_to_rgb_tuple("#fff")

    def test_wrap_subtitle_text(self):
        sample = "上身显瘦透气。面料柔软亲肤。"
        self.assertEqual(wrap_subtitle_text(sample, 0), sample)
        self.assertEqual(wrap_subtitle_text("短字幕", 8), "短字幕")
        self.assertEqual(wrap_subtitle_text(sample, 6), "上身显瘦透气。\n面料柔软亲肤。")
        self.assertEqual(wrap_subtitle_text("上身显瘦，面料柔软。", 4), "上身显瘦，\n面料柔软。")
        self.assertEqual(wrap_subtitle_text("真好看！”下一句", 3), "真好看！”\n下一句")
        self.assertEqual(
            wrap_subtitle_text("第一行很长需要换行\n第二行很长也要换行", 5),
            "第一行很长\n需要换行\n第二行很长\n也要换行",
        )
        wrapped = wrap_subtitle_text("一二三四五，六七八九十。再来一句！", 5)
        for line in wrapped.split("\n"):
            self.assertNotIn(line[0], "，。！？、；：,.!?;:")

    def test_subtitle_style_api_auth_crud_and_validation(self):
        token = "subtitle-style-token"
        headers = {"X-Session-Token": token}
        app = create_app(self.settings, token=token)
        client = TestClient(app)
        self.addCleanup(client.close)

        unauth_get = client.get("/api/v1/settings/jianying-subtitle-style")
        self.assertEqual(unauth_get.status_code, 401)
        unauth_put = client.put("/api/v1/settings/jianying-subtitle-style", json={"reset": True})
        self.assertEqual(unauth_put.status_code, 401)

        initial = client.get("/api/v1/settings/jianying-subtitle-style", headers=headers)
        self.assertEqual(initial.status_code, 200)
        self.assertTrue(initial.json()["is_default"])
        self.assertEqual(initial.json()["font_size"], 5.0)

        payload = {
            "font_size": 8.0,
            "transform_y": -0.5,
            "text_color": "#ffdd33",
            "border_enabled": False,
            "border_color": "#222222",
            "border_width": 20,
            "background_enabled": True,
            "background_color": "#101010",
            "background_alpha": 0.7,
            "max_chars_per_line": 10,
        }
        updated = client.put("/api/v1/settings/jianying-subtitle-style", headers=headers, json=payload)
        self.assertEqual(updated.status_code, 200)
        body = updated.json()
        self.assertFalse(body["is_default"])
        self.assertEqual(body["font_size"], 8.0)
        self.assertEqual(body["text_color"], "#ffdd33")
        self.assertFalse(body["border_enabled"])
        self.assertTrue(body["background_enabled"])
        self.assertEqual(body["max_chars_per_line"], 10)

        fetched = client.get("/api/v1/settings/jianying-subtitle-style", headers=headers)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.json(), body)

        invalid_payloads = [
            {"font_size": 25.0},
            {"font_size": 1.0},
            {"transform_y": 1.2},
            {"text_color": "red"},
            {"border_width": -1.0},
            {"border_width": 120.0},
            {"background_alpha": 1.5},
            {"max_chars_per_line": 31},
            {"reset": False},
            {"unknown_field": 1},
        ]
        for invalid in invalid_payloads:
            resp = client.put("/api/v1/settings/jianying-subtitle-style", headers=headers, json=invalid)
            self.assertEqual(resp.status_code, 422, f"Expected 422 for {invalid}")

        reset = client.put("/api/v1/settings/jianying-subtitle-style", headers=headers, json={"reset": True})
        self.assertEqual(reset.status_code, 200)
        self.assertTrue(reset.json()["is_default"])
        self.assertEqual(reset.json()["font_size"], 5.0)
        self.assertEqual(reset.json()["transform_y"], -0.8)


class JianyingSubtitleStyleDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data")
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.source = self.root / "字幕测试.mp4"
        self.source.write_bytes(b"fake-source-video-bytes")
        self.asset = Asset(
            id="asset_subtitle_test",
            path=str(self.source),
            name=self.source.name,
            sha256="0" * 64,
            duration_us=4_000_000,
            width=1080,
            height=1920,
            has_audio=True,
        )
        product = Product(name="针织开衫", confirmed=True)
        candidate = Candidate(
            source_asset_id=self.asset.id,
            start_us=500_000,
            end_us=2_500_000,
            product_id=product.id,
            reason="展示版型",
            evidence="上身显瘦透气",
        )
        transcript = Transcript(
            source_asset_id=self.asset.id,
            start_us=500_000,
            end_us=2_500_000,
            text="上身显瘦透气。面料柔软亲肤。",
        )
        self.plan = build_plan(
            product,
            [candidate],
            {self.asset.id: self.asset},
            [transcript],
            target_us=2_000_000,
            ordered_ids=[candidate.id],
        )

    def _create_and_load_draft(self, job_id: str, subdir: str):
        output_root = self.root / subdir

        fake_media = {
            "duration_us": self.asset.duration_us,
            "width": self.asset.width,
            "height": self.asset.height,
            "has_audio": True,
            "video_start_us": 0,
            "audio_start_us": 0,
        }
        fake_probe = {
            "streams": [{"codec_type": "video", "width": 1080, "height": 1920, "duration": "6.0"}],
            "format": {"duration": "6.0"},
        }
        with patch("app.integrations.jianying.service.probe", return_value=fake_media), \
                patch("app._vendor.pyJianYingDraft.local_materials.pymediainfo", None), \
                patch("app._vendor.pyJianYingDraft.local_materials._probe_media", return_value=fake_probe):
            result = create_jianying_draft(
                self.plan,
                {self.asset.id: self.asset},
                self.settings,
                job_id,
                store=self.store,
                drafts_dir=output_root,
            )
        draft_path = Path(result["draft_path"])
        return json.loads((draft_path / "draft_info.json").read_text(encoding="utf-8"))

    def test_default_style_matches_legacy_draft_output(self):
        content = self._create_and_load_draft("job_default_style", "drafts-default")
        subtitle_track = next(track for track in content["tracks"] if track["name"] == "DouyinCut 字幕")
        segment = subtitle_track["segments"][0]
        self.assertAlmostEqual(segment["clip"]["transform"]["y"], -0.8)

        text_material = next(
            material for material in content["materials"]["texts"]
            if material["id"] == segment["material_id"]
        )
        caption = json.loads(text_material["content"])
        self.assertEqual(caption["text"], "上身显瘦透气。面料柔软亲肤。")
        style = caption["styles"][0]
        self.assertAlmostEqual(style["size"], 5.0)
        self.assertEqual(style["fill"]["content"]["solid"]["color"], [1.0, 1.0, 1.0])
        self.assertEqual(len(style["strokes"]), 1)
        self.assertEqual(style["strokes"][0]["content"]["solid"]["color"], [0.0, 0.0, 0.0])
        self.assertAlmostEqual(style["strokes"][0]["width"], 35.0 / 100.0 * 0.2)
        self.assertEqual(text_material["check_flag"] & 8, 8)
        self.assertEqual(text_material["check_flag"] & 16, 0)
        self.assertNotIn("background_color", text_material)

    def test_custom_style_with_background_no_border_and_wrapping(self):
        save_jianying_subtitle_style(
            self.store,
            JianyingSubtitleStyle(
                font_size=8.5,
                transform_y=-0.6,
                text_color="#ffdd00",
                border_enabled=False,
                border_color="#111111",
                border_width=50.0,
                background_enabled=True,
                background_color="#123456",
                background_alpha=0.75,
                max_chars_per_line=6,
            ),
        )
        content = self._create_and_load_draft("job_custom_bg", "drafts-custom-bg")
        subtitle_track = next(track for track in content["tracks"] if track["name"] == "DouyinCut 字幕")
        segment = subtitle_track["segments"][0]
        self.assertAlmostEqual(segment["clip"]["transform"]["y"], -0.6)

        text_material = next(
            material for material in content["materials"]["texts"]
            if material["id"] == segment["material_id"]
        )
        caption = json.loads(text_material["content"])
        self.assertEqual(caption["text"], "上身显瘦透气。\n面料柔软亲肤。")
        style = caption["styles"][0]
        self.assertAlmostEqual(style["size"], 8.5)
        fill_color = style["fill"]["content"]["solid"]["color"]
        self.assertAlmostEqual(fill_color[0], 1.0)
        self.assertAlmostEqual(fill_color[1], 0xDD / 255.0)
        self.assertAlmostEqual(fill_color[2], 0.0)
        self.assertEqual(style["strokes"], [])
        self.assertEqual(text_material["check_flag"] & 8, 0)
        self.assertEqual(text_material["check_flag"] & 16, 16)
        self.assertEqual(text_material["background_color"], "#123456")
        self.assertAlmostEqual(text_material["background_alpha"], 0.75)

    def test_custom_border_color_and_width_written_to_draft(self):
        save_jianying_subtitle_style(
            self.store,
            JianyingSubtitleStyle(
                font_size=6.0,
                transform_y=0.25,
                text_color="#ffffff",
                border_enabled=True,
                border_color="#ff0000",
                border_width=50.0,
                background_enabled=False,
                max_chars_per_line=0,
            ),
        )
        content = self._create_and_load_draft("job_custom_border", "drafts-custom-border")
        subtitle_track = next(track for track in content["tracks"] if track["name"] == "DouyinCut 字幕")
        segment = subtitle_track["segments"][0]
        self.assertAlmostEqual(segment["clip"]["transform"]["y"], 0.25)

        text_material = next(
            material for material in content["materials"]["texts"]
            if material["id"] == segment["material_id"]
        )
        caption = json.loads(text_material["content"])
        self.assertEqual(caption["text"], "上身显瘦透气。面料柔软亲肤。")
        stroke = caption["styles"][0]["strokes"][0]
        self.assertEqual(stroke["content"]["solid"]["color"], [1.0, 0.0, 0.0])
        self.assertAlmostEqual(stroke["width"], 50.0 / 100.0 * 0.2)
        self.assertEqual(text_material["check_flag"] & 8, 8)
        self.assertEqual(text_material["check_flag"] & 16, 0)
        self.assertNotIn("background_color", text_material)


if __name__ == "__main__":
    unittest.main()
