import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.media import encoding, live_clips
from app.media.processing import MediaError
from app.worker import Cancelled, Paused


class ProductClipEncodingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = Settings(Path(temporary.name), ffmpeg="configured-ffmpeg")
        self.output = Path(temporary.name) / "selected.mp4"
        cache = patch.dict(encoding._encoders, clear=True)
        cache.start()
        self.addCleanup(cache.stop)
        filter_cache = patch.dict(live_clips._filter_file_option_cache, clear=True)
        filter_cache.start()
        self.addCleanup(filter_cache.stop)

    def test_advertised_encoder_must_pass_real_probe_and_result_is_cached(self):
        def run(args, **kwargs):
            self.assertEqual(args[0], "configured-ffmpeg")
            if "-encoders" in args:
                return " V..... h264_nvenc encoder\n V..... h264_qsv encoder\n V..... h264_amf encoder"
            if args[args.index("-c:v") + 1] != "h264_amf":
                raise MediaError("Driver/device unavailable")
            self.assertIn("-frames:v", args)
            return ""
        with patch("app.media.processing.run_process", side_effect=run) as process:
            first = encoding.select_h264_encoder(self.settings)
            second = encoding.select_h264_encoder(self.settings)
        self.assertEqual(first.name, "h264_amf")
        self.assertEqual(first, second)
        self.assertEqual(process.call_count, 4)

    def test_advertised_but_unusable_gpu_falls_back_to_cpu_and_is_cached(self):
        with patch("app.media.processing.run_process", side_effect=[
            " V..... h264_nvenc encoder", MediaError("No GPU"),
        ]) as process:
            self.assertEqual(encoding.select_h264_encoder(self.settings), encoding.CPU_ENCODER)
            self.assertEqual(encoding.select_h264_encoder(self.settings), encoding.CPU_ENCODER)
        self.assertEqual(process.call_count, 2)

    def test_encoder_cache_is_scoped_to_configured_ffmpeg(self):
        with patch("app.media.processing.run_process", return_value="") as process:
            encoding.select_h264_encoder(self.settings)
            encoding.select_h264_encoder(Settings(self.settings.data_dir, ffmpeg="another-ffmpeg"))
        self.assertEqual(process.call_count, 2)

    def test_hardware_failure_retries_same_selection_with_limited_cpu_and_removes_partial(self):
        hardware = encoding.HARDWARE_ENCODERS[0]
        calls = []
        def run(args, **kwargs):
            self.assertFalse(self.output.exists())
            calls.append(args)
            self.output.write_bytes(b"partial" if len(calls) == 1 else b"finished")
            if len(calls) == 1:
                raise MediaError("Hardware session failed")
        base = [self.settings.ffmpeg, "-ss", "7", "-i", "source.mp4", "-t", "20"]
        with (patch("app.media.encoding.select_h264_encoder", return_value=hardware),
              patch("app.media.processing.run_process", side_effect=run),
              patch("app.media.processing.probe", return_value={"duration_us": 20_000_000, "width": 1280, "height": 720, "has_audio": True}),
              patch("app.media.encoding.os.cpu_count", return_value=16)):
            selected = encoding.encode_h264(base, self.output, self.settings, duration=20)
        self.assertEqual(selected, "libx264")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(args[:len(base)] == base for args in calls))
        self.assertEqual(calls[1][calls[1].index("-threads:v") + 1], "4")
        self.assertEqual(self.output.read_bytes(), b"finished")

    def test_hardware_output_without_video_track_retries_with_cpu_and_cleans_invalid_output(self):
        hardware = encoding.HARDWARE_ENCODERS[1]
        calls = []

        def run(args, **kwargs):
            self.assertFalse(self.output.exists())
            calls.append(args)
            self.output.write_bytes(b"audio-only-mp4" if len(calls) == 1 else b"valid-cpu-mp4")
            return ""

        probe_results = [
            MediaError("素材没有可用视频轨"),
            {"duration_us": 15_000_000, "width": 720, "height": 1280, "has_audio": True},
        ]

        def fake_probe(_path, _settings):
            result = probe_results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        base = [self.settings.ffmpeg, "-ss", "12", "-i", "source.mkv", "-t", "15"]
        with (patch("app.media.encoding.select_h264_encoder", return_value=hardware),
              patch("app.media.processing.run_process", side_effect=run),
              patch("app.media.processing.probe", side_effect=fake_probe),
              self.assertLogs("app.media.encoding", level="WARNING") as logs):
            selected = encoding.encode_h264(base, self.output, self.settings, duration=15)
        self.assertEqual(selected, "libx264")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][calls[0].index("-c:v") + 1], hardware.name)
        self.assertEqual(calls[1][calls[1].index("-c:v") + 1], "libx264")
        self.assertEqual(self.output.read_bytes(), b"valid-cpu-mp4")
        self.assertTrue(any("素材没有可用视频轨" in line for line in logs.output), logs.output)

    def test_hardware_empty_output_retries_with_cpu(self):
        hardware = encoding.HARDWARE_ENCODERS[1]
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                self.output.write_bytes(b"")
            else:
                self.output.write_bytes(b"valid-cpu-mp4")
            return ""

        with (patch("app.media.encoding.select_h264_encoder", return_value=hardware),
              patch("app.media.processing.run_process", side_effect=run),
              patch("app.media.processing.probe", return_value={"duration_us": 5_000_000, "width": 720, "height": 1280, "has_audio": True}) as probed):
            selected = encoding.encode_h264([self.settings.ffmpeg], self.output, self.settings, duration=5)
        self.assertEqual(selected, "libx264")
        self.assertEqual(len(calls), 2)
        self.assertEqual(probed.call_count, 1)

    def test_cpu_output_without_video_track_cleans_output_and_raises(self):
        def run(args, **kwargs):
            self.output.write_bytes(b"audio-only-mp4")
            return ""

        with (patch("app.media.encoding.select_h264_encoder", return_value=encoding.HARDWARE_ENCODERS[1]),
              patch("app.media.processing.run_process", side_effect=run) as process,
              patch("app.media.processing.probe", side_effect=MediaError("素材没有可用视频轨"))):
            with self.assertRaisesRegex(MediaError, "素材没有可用视频轨"):
                encoding.encode_h264([self.settings.ffmpeg], self.output, self.settings, duration=5)
        self.assertEqual(process.call_count, 2)
        self.assertFalse(self.output.exists())

    def test_cut_product_clip_logs_source_range_and_bounds_diagnostics_on_failure(self):
        from app.media.live_clips import cut_product_clip

        source = self.output.parent / "recording-000001.ts"
        source.write_bytes(b"ts-data")
        remux_logs = []

        def fake_run(args, **kwargs):
            if args[-2] == "matroska":
                remux_logs.append(kwargs.get("log_path"))
                Path(args[-1]).write_bytes(b"mkv-data")
            return ""

        bounds_by_suffix = {
            ".mkv": {"has_video": True, "video_start_us": 0, "video_end_us": 120_000_000, "audio_start_us": 0},
            ".ts": {"has_video": True, "video_start_us": 0, "video_end_us": 120_000_000, "audio_start_us": 0},
        }
        with (patch("app.media.processing.run_process", side_effect=fake_run),
              patch("app.media.live_clips.encode_h264", side_effect=MediaError("素材没有可用视频轨")),
              patch("app.media.processing.probe_stream_bounds", side_effect=lambda p, *_a, **_kw: bounds_by_suffix[p.suffix]),
              self.assertLogs("app.media.live_clips", level="INFO") as logs):
            with self.assertRaisesRegex(MediaError, "素材没有可用视频轨"):
                cut_product_clip(
                    [(source, {"clip_start": 125.0, "clip_end": 140.0})],
                    self.output,
                    self.settings,
                    log_prefix=self.settings.data_dir / "logs" / "product-clip-test",
                )
        self.assertEqual(remux_logs, [self.settings.data_dir / "logs" / "product-clip-test-remux-0000.log"])
        combined = "\n".join(logs.output)
        self.assertIn("recording-000001.ts", combined)
        self.assertIn("125.00s..140.00s", combined)
        self.assertIn("video=0.00s..120.00s", combined)
        self.assertIn("original=(", combined)

    def test_final_failure_cleans_partial_output(self):
        def run(*args, **kwargs):
            self.output.write_bytes(b"partial")
            raise MediaError("Encode failed")
        with (patch("app.media.encoding.select_h264_encoder", return_value=encoding.HARDWARE_ENCODERS[0]),
              patch("app.media.processing.run_process", side_effect=run) as process):
            with self.assertRaises(MediaError):
                encoding.encode_h264([self.settings.ffmpeg], self.output, self.settings, duration=1)
        self.assertEqual(process.call_count, 2)
        self.assertFalse(self.output.exists())

    def test_pause_and_cancel_during_hardware_encoding_never_trigger_cpu_retry(self):
        for exception in (Paused, Cancelled):
            with self.subTest(exception=exception):
                def run(*args, **kwargs):
                    self.output.write_bytes(b"partial")
                    raise exception()
                with (patch("app.media.encoding.select_h264_encoder", return_value=encoding.HARDWARE_ENCODERS[0]),
                      patch("app.media.processing.run_process", side_effect=run) as process):
                    with self.assertRaises(exception):
                        encoding.encode_h264([self.settings.ffmpeg], self.output, self.settings, duration=1)
                self.assertEqual(process.call_count, 1)
                self.assertFalse(self.output.exists())

    def test_cancel_during_detection_propagates_without_caching_unavailability(self):
        with patch("app.media.processing.run_process", side_effect=[
            " V..... h264_amf encoder", Cancelled(),
        ]):
            with self.assertRaises(Cancelled):
                encoding.select_h264_encoder(self.settings)
        self.assertNotIn(self.settings.ffmpeg, encoding._encoders)

    def test_run_process_reports_winerror_206_distinct_from_missing_binary(self):
        from app.media import processing

        err = FileNotFoundError(2, "文件名或扩展名太长。", None, 206)
        with patch("app.media.processing.subprocess.Popen", side_effect=err):
            with self.assertRaises(MediaError) as ctx:
                processing.run_process([self.settings.ffmpeg, "-version"])
        self.assertIn("WinError 206", str(ctx.exception))
        self.assertNotIn("找不到程序", str(ctx.exception))

    def test_pause_and_cancel_during_signature_probe_propagate(self):
        from app.media.live_clips import cut_product_clip

        seg1 = self.output.parent / "rec-000000.ts"
        seg2 = self.output.parent / "rec-000001.ts"
        seg1.write_bytes(b"a")
        seg2.write_bytes(b"b")
        sources = [
            (seg1, {"session_id": "s1", "segment_index": 1, "start": 0.0, "end": 2.0, "clip_start": 0.0, "clip_end": 2.0}),
            (seg2, {"session_id": "s1", "segment_index": 2, "start": 2.0, "end": 4.0, "clip_start": 0.0, "clip_end": 2.0}),
        ]
        for exc_cls in (Paused, Cancelled):
            with self.subTest(exc_cls=exc_cls):
                with patch("app.media.processing.probe_stream_signature", side_effect=exc_cls()):
                    with self.assertRaises(exc_cls):
                        cut_product_clip(sources, self.output, self.settings)


if __name__ == "__main__":
    unittest.main()
