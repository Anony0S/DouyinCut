import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.core.domain import Asset, Candidate, Canvas, Clip, Product
from app.core.storage import Store
from app.integrations.jianying.service import create_jianying_draft, save_configured_drafts_dir
from app.media import encoding
from app.media.editing import build_plan
from app.media.exporting import (
    CLIP_CACHE_DIR_NAME,
    export_plan,
    render_clip,
    render_plan_clips,
)
from app.media.processing import MediaError, import_asset, probe, probe_stream_timing, run_process
from app.projects.service import delete_project
from app.storage_cleanup import get_storage_overview
from app.worker import Cancelled, Paused


class ClipRenderPerformanceUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / "data")
        self.settings.prepare()
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"fake-video-content")
        self.asset = Asset(
            id="asset_perf",
            sha256="sha-perf-source",
            path=str(self.source),
            name="source.mp4",
            duration_us=20_000_000,
            width=720,
            height=1280,
            has_audio=True,
        )
        self.product = Product(name="性能测试款", confirmed=True)
        self.candidates = [
            Candidate(product_id=self.product.id, source_asset_id=self.asset.id, start_us=0, end_us=2_000_000),
            Candidate(product_id=self.product.id, source_asset_id=self.asset.id, start_us=3_000_000, end_us=5_000_000),
            Candidate(product_id=self.product.id, source_asset_id=self.asset.id, start_us=6_000_000, end_us=8_000_000),
        ]
        self.plan = build_plan(
            self.product,
            self.candidates,
            {self.asset.id: self.asset},
            [],
            target_us=6_000_000,
            ordered_ids=[c.id for c in self.candidates],
        )

    def test_parallel_render_overlaps_uncached_clips_deduplicates_ffprobe_and_reports_monotonic_progress(self):
        lock = threading.Lock()
        active = 0
        peak = 0
        barrier = threading.Barrier(2, timeout=5)
        rendered_indices: list[int] = []

        def fake_render(_source, output: Path, *, clip: Clip, clip_index: int, stream_timing=None, **_kwargs):
            nonlocal active, peak
            self.assertEqual(stream_timing, {"video_start_us": 0, "audio_start_us": 0})
            with lock:
                active += 1
                peak = max(peak, active)
                rendered_indices.append(clip_index)
            try:
                if clip_index in (0, 1):
                    barrier.wait()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(f"clip-{clip_index}".encode("utf-8"))
                return {"duration_us": clip.duration_us, "width": 720, "height": 1280, "has_audio": True}
            finally:
                with lock:
                    active -= 1

        outputs = {i: self.root / f"out_{i}.mp4" for i in range(3)}
        sources = {i: self.source for i in range(3)}
        log_paths = {i: None for i in range(3)}
        progress_values: list[float] = []

        with (
            patch("app.media.exporting.select_h264_encoder", return_value=encoding.CPU_ENCODER),
            patch("app.media.exporting.probe_stream_timing", return_value={"video_start_us": 0, "audio_start_us": 0}) as timing_mock,
            patch("app.media.exporting.render_clip", side_effect=fake_render),
        ):
            results = render_plan_clips(
                self.plan,
                {self.asset.id: self.asset},
                self.settings,
                sources=sources,
                outputs=outputs,
                log_paths=log_paths,
                progress=progress_values.append,
                max_concurrency=2,
            )

        self.assertEqual(peak, 2)
        self.assertEqual(timing_mock.call_count, 1)
        self.assertEqual(sorted(rendered_indices), [0, 1, 2])
        self.assertEqual([r["duration_us"] for r in results], [2_000_000, 2_000_000, 2_000_000])
        self.assertEqual(progress_values, sorted(progress_values))
        self.assertEqual(len(progress_values), 3)
        self.assertAlmostEqual(progress_values[-1], 1.0)

        # Second pass hits the content-addressed clip cache: zero ffprobe, zero render_clip calls.
        outputs2 = {i: self.root / f"cached_{i}.mp4" for i in range(3)}
        with (
            patch("app.media.exporting.probe_stream_timing", side_effect=AssertionError("should not probe")),
            patch("app.media.exporting.render_clip", side_effect=AssertionError("should not render")),
        ):
            cached_results = render_plan_clips(
                self.plan,
                {self.asset.id: self.asset},
                self.settings,
                sources=sources,
                outputs=outputs2,
                log_paths=log_paths,
                max_concurrency=2,
            )
        self.assertEqual([r["duration_us"] for r in cached_results], [2_000_000, 2_000_000, 2_000_000])
        for i in range(3):
            self.assertEqual(outputs2[i].read_bytes(), f"clip-{i}".encode("utf-8"))

    def test_parallel_render_control_interrupt_takes_precedence_and_blocks_unstarted_clips(self):
        for control_exc in (Paused(), Cancelled()):
            with self.subTest(control=type(control_exc).__name__):
                barrier = threading.Barrier(2, timeout=5)
                called: list[int] = []
                lock = threading.Lock()

                def fake_render(_source, _output: Path, *, clip_index: int, **_kwargs):
                    with lock:
                        called.append(clip_index)
                    if clip_index == 0:
                        barrier.wait()
                        raise MediaError("clip 0 failed")
                    if clip_index == 1:
                        barrier.wait()
                        raise control_exc
                    raise AssertionError(f"clip {clip_index} should not start after abort")

                outputs = {i: self.root / f"abort_{type(control_exc).__name__}_{i}.mp4" for i in range(3)}
                with (
                    patch("app.media.exporting.select_h264_encoder", return_value=encoding.CPU_ENCODER),
                    patch("app.media.exporting.probe_stream_timing", return_value={"video_start_us": 0, "audio_start_us": 0}),
                    patch("app.media.exporting.render_clip", side_effect=fake_render),
                ):
                    with self.assertRaises(type(control_exc)):
                        render_plan_clips(
                            self.plan,
                            {self.asset.id: self.asset},
                            self.settings,
                            sources={i: self.source for i in range(3)},
                            outputs=outputs,
                            log_paths={i: None for i in range(3)},
                            max_concurrency=2,
                        )
                self.assertEqual(sorted(called), [0, 1])

    def test_render_clip_hardware_failure_falls_back_to_cpu_and_pause_does_not_retry(self):
        hardware = encoding.HARDWARE_ENCODERS[0]
        clip = self.plan.clips[0]
        output = self.root / "hw.mp4"
        calls: list[list[str]] = []

        def fake_run(args, checkpoint=None, log_path=None):
            calls.append(args)
            if len(calls) == 1:
                raise MediaError("NVENC session limit reached")
            output.write_bytes(b"ok-mp4")
            return ""

        with (
            patch("app.media.exporting.run_process", side_effect=fake_run),
            patch("app.media.exporting._probe_rendered_clip", return_value={"duration_us": 2_000_000, "width": 720, "height": 1280, "has_audio": True}),
        ):
            media = render_clip(
                self.source,
                output,
                clip=clip,
                has_audio=True,
                canvas=Canvas(width=720, height=1280, fps=30),
                settings=self.settings,
                stream_timing={"video_start_us": 0, "audio_start_us": 0},
                encoder=hardware,
                video_threads=2,
            )

        self.assertEqual(media["duration_us"], 2_000_000)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][calls[0].index("-c:v") + 1], hardware.name)
        self.assertEqual(calls[1][calls[1].index("-c:v") + 1], "libx264")
        self.assertEqual(calls[1][calls[1].index("-threads:v") + 1], "2")

        pause_calls: list[list[str]] = []

        def paused_run(args, checkpoint=None, log_path=None):
            pause_calls.append(args)
            raise Paused()

        with patch("app.media.exporting.run_process", side_effect=paused_run):
            with self.assertRaises(Paused):
                render_clip(
                    self.source,
                    self.root / "paused.mp4",
                    clip=clip,
                    has_audio=True,
                    canvas=Canvas(width=720, height=1280, fps=30),
                    settings=self.settings,
                    stream_timing={"video_start_us": 0, "audio_start_us": 0},
                    encoder=hardware,
                )
        self.assertEqual(len(pause_calls), 1)

    def test_render_clip_hardware_zero_exit_without_video_falls_back_to_cpu(self):
        hardware = encoding.HARDWARE_ENCODERS[1]
        clip = self.plan.clips[0]
        output = self.root / "hw_empty_video.mp4"
        calls: list[list[str]] = []

        def fake_run(args, checkpoint=None, log_path=None):
            calls.append(args)
            output.write_bytes(b"audio-only" if len(calls) == 1 else b"ok-cpu")
            return ""

        probe_results = [
            None,
            {"duration_us": 2_000_000, "width": 720, "height": 1280, "has_audio": True},
        ]

        with (
            patch("app.media.exporting.run_process", side_effect=fake_run),
            patch("app.media.exporting._probe_rendered_clip", side_effect=lambda *_a, **_kw: probe_results.pop(0)),
        ):
            media = render_clip(
                self.source,
                output,
                clip=clip,
                has_audio=True,
                canvas=Canvas(width=720, height=1280, fps=30),
                settings=self.settings,
                stream_timing={"video_start_us": 0, "audio_start_us": 0},
                encoder=hardware,
                video_threads=2,
            )

        self.assertEqual(media["duration_us"], 2_000_000)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][calls[0].index("-c:v") + 1], hardware.name)
        self.assertEqual(calls[1][calls[1].index("-c:v") + 1], "libx264")

    def test_clip_cache_storage_cleanup_protection_and_project_deletion(self):
        store = Store(self.settings.database)
        store.put("asset", self.asset.model_dump())
        store.put("product", self.product.model_dump())
        for c in self.candidates:
            store.put("candidate", c.model_dump())
        store.put("plan", self.plan.model_dump())

        cache_dir = self.settings.data_dir / "previews" / CLIP_CACHE_DIR_NAME / self.asset.id
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached_mp4 = cache_dir / "clip_deadbeef.mp4"
        cached_mp4.write_bytes(b"0" * 4096)
        old_ts = time.time() - 10 * 86400
        os.utime(cached_mp4, (old_ts, old_ts))

        # Active preview job on this plan must protect clip-cache from cleanup.
        job = store.enqueue("preview", {"plan_id": self.plan.id, "revision": self.plan.revision, "format": "mp4"})
        overview_active = get_storage_overview(store, self.settings.data_dir, retention_days=7)
        temp_active = next(cat for cat in overview_active["categories"] if cat["id"] == "temp_cache")
        self.assertEqual(temp_active["total_bytes"], 4096)
        self.assertEqual(temp_active["eligible_bytes"], 0)

        # Once job finishes, expired clip cache becomes eligible under temp_cache.
        claimed = store.claim("test-owner")
        self.assertEqual(claimed["id"], job["id"])
        store.finish(job["id"], "test-owner", "succeeded", result={})
        overview_idle = get_storage_overview(store, self.settings.data_dir, retention_days=7)
        temp_idle = next(cat for cat in overview_idle["categories"] if cat["id"] == "temp_cache")
        self.assertEqual(temp_idle["eligible_bytes"], 4096)

        # Deleting the project removes its clip-cache directory.
        delete_project(store, self.asset.id, self.settings.data_dir)
        self.assertFalse(cache_dir.exists())


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 与 ffprobe")
class ClipCacheIntegrationTests(unittest.TestCase):
    def test_preview_caches_clips_and_jianying_draft_reuses_without_reencoding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            settings = Settings(root / "data", ffmpeg=shutil.which("ffmpeg"), ffprobe=shutil.which("ffprobe"))
            settings.prepare()
            store = Store(settings.database)
            drafts_dir = root / "JianyingDrafts"
            drafts_dir.mkdir()
            save_configured_drafts_dir(store, str(drafts_dir))

            source = root / "sample.mp4"
            run_process([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=6",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(source),
            ])
            asset = import_asset(source, settings)
            product = Product(name="缓存复用商品", confirmed=True)
            c1 = Candidate(product_id=product.id, source_asset_id=asset.id, start_us=500_000, end_us=2_000_000)
            c2 = Candidate(product_id=product.id, source_asset_id=asset.id, start_us=3_000_000, end_us=4_500_000)
            plan = build_plan(product, [c1, c2], {asset.id: asset}, [], target_us=3_000_000, ordered_ids=[c1.id, c2.id])

            with patch("app.media.exporting.probe_stream_timing", wraps=probe_stream_timing) as timing_probe:
                preview_result = export_plan(plan, {asset.id: asset}, settings, "preview-1", package=False, preview=True)
            self.assertEqual(timing_probe.call_count, 1)
            self.assertLess(abs(probe(Path(preview_result["video_path"]), settings)["duration_us"] - 3_000_000), 200_000)

            cache_dir = settings.data_dir / "previews" / CLIP_CACHE_DIR_NAME / asset.id
            self.assertEqual(len(list(cache_dir.glob("clip_*.mp4"))), 2)

            # Reordering clips in a new revision reuses both cached clips with zero clip re-encodes.
            reordered = build_plan(product, [c1, c2], {asset.id: asset}, [], target_us=3_000_000, ordered_ids=[c2.id, c1.id])
            with (
                patch("app.media.exporting.render_clip", side_effect=AssertionError("expected cache hit")),
                patch("app.media.exporting.probe_stream_timing", side_effect=AssertionError("expected cache hit")),
            ):
                reordered_preview = export_plan(reordered, {asset.id: asset}, settings, "preview-2", package=False, preview=True)
                draft = create_jianying_draft(reordered, {asset.id: asset}, settings, "jy-1", store=store)

            self.assertLess(abs(probe(Path(reordered_preview["video_path"]), settings)["duration_us"] - 3_000_000), 200_000)
            self.assertEqual(draft["clip_count"], 2)
            draft_path = Path(draft["draft_path"])
            source_copy = draft_path / "Resources" / "DouyinCut_source.mp4"
            self.assertTrue(source_copy.is_file())
            self.assertEqual(len(list((draft_path / "Resources").glob("*.mp4"))), 1)


if __name__ == "__main__":
    unittest.main()
