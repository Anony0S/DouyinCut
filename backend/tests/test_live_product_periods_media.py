"""Real media coverage for lecture-scoped, cross-segment product cuts."""
from contextlib import closing, contextmanager
import hashlib
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from app.core.config import Settings
from app.core.storage import Store
from app.live_monitoring import LiveStore
from app.media.encoding import CPU_ENCODER, H264Encoder, select_h264_encoder
from app.media.live_clips import cut_product_clip
from app.media.processing import probe, run_process
from app.worker import Worker


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class ProductPeriodMediaTests(unittest.TestCase):
    def test_failed_hardware_encode_falls_back_to_playable_cpu_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            source, output = Path(temporary) / "source.mp4", Path(temporary) / "selected.mp4"
            subprocess.run([
                settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=s=320x240:r=30:d=2", "-c:v", "libx264", "-preset", "ultrafast", str(source),
            ], check=True, capture_output=True)
            unavailable = H264Encoder("unavailable_hardware_encoder", ())
            with (patch("app.media.encoding.select_h264_encoder", return_value=unavailable),
                  patch("app.media.processing.run_process", wraps=run_process) as process):
                cut_product_clip([(source, {"clip_start": .5, "clip_end": 1.5})], output, settings)
            encodes = [call.args[0] for call in process.call_args_list if "-c:v" in call.args[0]]
            self.assertEqual([args[args.index("-c:v") + 1] for args in encodes],
                             [unavailable.name, "libx264"])
            self.assertAlmostEqual(probe(output, settings)["duration_us"] / 1_000_000, 1, delta=.1)
            self.assertEqual(list(Path(temporary).glob("selected*.mp4")), [output])

    def test_hardware_audio_only_output_falls_back_to_playable_cpu_video(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            source, output = Path(temporary) / "source.mp4", Path(temporary) / "selected.mp4"
            subprocess.run([
                settings.ffmpeg, "-v", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=2",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(source),
            ], check=True, capture_output=True)
            simulated_hw = H264Encoder("h264_qsv", ("-preset", "medium"), "nv12")
            encode_codecs = []

            def run_with_videoless_hw(args, **kwargs):
                if "-c:v" in args:
                    codec = args[args.index("-c:v") + 1]
                    encode_codecs.append(codec)
                    if codec == simulated_hw.name:
                        # Simulate a hardware encoder that exits 0 while dropping the video track.
                        return run_process([
                            settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                            "-ss", "0.5", "-t", "1.0", "-i", str(source),
                            "-vn", "-c:a", "aac", "-f", "mp4", str(output),
                        ], checkpoint=kwargs.get("checkpoint"), log_path=kwargs.get("log_path"))
                return run_process(args, **kwargs)

            with (patch("app.media.encoding.select_h264_encoder", return_value=simulated_hw),
                  patch("app.media.processing.run_process", side_effect=run_with_videoless_hw)):
                cut_product_clip([(source, {"clip_start": .5, "clip_end": 1.5})], output, settings)

            self.assertEqual(encode_codecs, [simulated_hw.name, "libx264"])
            info = probe(output, settings)
            self.assertEqual((info["width"], info["height"]), (320, 240))
            self.assertAlmostEqual(info["duration_us"] / 1_000_000, 1.0, delta=.15)

    def test_detected_encoder_cuts_single_source_without_audio(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            source, output = Path(temporary) / "source.mp4", Path(temporary) / "selected.mp4"
            subprocess.run([
                settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=s=1280x720:r=30:d=3", "-c:v", "libx264", "-preset", "ultrafast", str(source),
            ], check=True, capture_output=True)
            selected = select_h264_encoder(settings)
            with patch("app.media.processing.run_process", wraps=run_process) as process:
                cut_product_clip([(source, {"clip_start": .7, "clip_end": 2.2})], output, settings)
            encodes = [call.args[0] for call in process.call_args_list if "-c:v" in call.args[0]]
            self.assertEqual(len(encodes), 1)
            self.assertEqual(encodes[0][encodes[0].index("-c:v") + 1], selected.name)
            info = probe(output, settings)
            self.assertFalse(info["has_audio"])
            self.assertAlmostEqual(info["duration_us"] / 1_000_000, 1.5, delta=.1)
            self.assertEqual((info["width"], info["height"]), (1280, 720))

    def test_single_source_cut_normalizes_compressed_audio_packet_durations(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            source, output = Path(temporary) / "jitter.mp4", Path(temporary) / "selected.mp4"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=3",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3.2",
                "-filter_complex", "[1:a]asetpts=if(lt(N\\,40)\\,PTS\\,if(lt(N\\,48)\\,40*1024+(N-40)*10\\,PTS-7*1024))[a]",
                "-map", "0:v:0", "-map", "[a]",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-t", "3", str(source),
            ], check=True, capture_output=True)
            with patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER):
                cut_product_clip([(source, {"clip_start": 0.0, "clip_end": 2.0})], output, settings)
            packets = subprocess.run([
                settings.ffprobe, "-v", "error", "-select_streams", "a:0",
                "-show_entries", "packet=duration", "-of", "csv=p=0", str(output),
            ], check=True, capture_output=True, text=True).stdout.splitlines()
            durations = [int(line.split(",", 1)[0].strip()) for line in packets if line.strip()]
            self.assertGreater(len(durations), 50)
            self.assertTrue(all(dur == 1024 for dur in durations[:-1]), durations)

    def test_worker_cuts_only_one_lecture_from_two_ts_sources_to_playable_mp4(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            settings.prepare()
            store = Store(settings.database)
            live = LiveStore(store)
            monitor = live.create_monitor("https://live.douyin.com/media-period", "media")
            session_id = live.start_session(monitor["id"], Path(temporary))
            started = time.time() - 10
            with store.connection() as conn:
                conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
            directory = settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
            directory.mkdir(parents=True)
            originals = []
            for index, color in enumerate(("red", "blue")):
                source = directory / f"media-{index:06d}.ts"
                size = "160x120" if index == 0 else "120x160"
                args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=25:d=3"]
                if index == 0:
                    args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=3"]
                subprocess.run([*args, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                                "-f", "mpegts", str(source)], check=True, capture_output=True)
                originals.append((source, hashlib.sha256(source.read_bytes()).hexdigest()))
                live.upsert_segment(session_id, source, index + 1, "completed", source.stat().st_size,
                                    probe(source, settings)["duration_us"])
            for offset, promotion_id in ((0, "before"), (1, "chosen"), (4.5, "after")):
                live.set_current_product(session_id, promotion_id=promotion_id, product_name=promotion_id,
                                         event_time=started + offset, received_at=started + offset)
            live.stop_session(monitor["id"], session_id)
            detail = live.recording_session(monitor["id"], session_id)
            period = next(item for item in detail["product_periods"] if item["promotion_id"] == "chosen")
            selected_start, selected_end = started + 1.2, started + 4.3
            job = live.request_period_product_clips(period["id"], [], selected_start, selected_end)
            worker = Worker(settings)
            original_connection = worker.store.connection
            contention_injected = False

            def run_with_busy_checkpoint(args, **kwargs):
                checkpoint = kwargs.get("checkpoint")
                if checkpoint and args[-1].endswith("source-0001.mkv"):

                    def contend_once():
                        nonlocal contention_injected
                        if contention_injected:
                            checkpoint()
                            return
                        contention_injected = True
                        with closing(sqlite3.connect(settings.database)) as blocker:
                            blocker.execute("PRAGMA locking_mode=EXCLUSIVE")
                            blocker.execute("BEGIN EXCLUSIVE")
                            blocker.execute("UPDATE jobs SET progress=progress WHERE id=?", (job["id"],))

                            @contextmanager
                            def release_after_busy():
                                try:
                                    with original_connection() as conn:
                                        conn.execute("PRAGMA busy_timeout=0")
                                        yield conn
                                except sqlite3.OperationalError:
                                    blocker.close()
                                    raise

                            with patch.object(worker.store, "connection", release_after_busy):
                                checkpoint()

                    kwargs["checkpoint"] = contend_once
                return run_process(args, **kwargs)

            with (patch("app.media.processing.run_process", side_effect=run_with_busy_checkpoint) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER),
                  self.assertLogs("app.core.storage", level="WARNING") as logs):
                worker.run_once()
            self.assertTrue(contention_injected)
            self.assertTrue(any("Store.job after SQLITE_BUSY" in line for line in logs.output), logs.output)
            completed = store.job(job["id"])
            self.assertEqual(completed["state"], "succeeded", completed["error"])
            self.assertEqual(completed["attempts"], 1)
            self.assertEqual(completed["result"]["created"], 1)
            remuxes = [Path(call.args[0][-1]).name for call in process.call_args_list
                       if call.args[0][-2] == "matroska"]
            self.assertEqual(remuxes, ["source-0000.mkv", "source-0001.mkv"])
            encodes = [call.args[0] for call in process.call_args_list
                       if "-c:v" in call.args[0] and call.args[0][-1].endswith(".mp4")
                       and call.args[0][call.args[0].index("-c:v") + 1] != "copy"]
            self.assertEqual(len(encodes), 1, "一次选区只能编码一次，不能按文件编码后再次重编码")
            self.assertFalse(list(directory.glob("*_剪辑源.mp4")))
            clips = live.recording_session(monitor["id"], session_id)["product_clips"]
            self.assertEqual(len(clips), 1)
            self.assertEqual({clip["promotion_id"] for clip in clips}, {"chosen"})
            clip = clips[0]
            self.assertEqual((clip["start"], clip["end"]), (selected_start, selected_end))
            media = probe(Path(clip["path"]), settings)
            self.assertEqual(Path(clip["path"]).suffix, ".mp4")
            self.assertTrue(media["has_audio"])
            self.assertEqual((media["width"], media["height"]), (160, 120))
            self.assertAlmostEqual(media["duration_us"] / 1_000_000, selected_end - selected_start, delta=.15)
            for second, dominant in ((.5, 0), (2.5, 2)):
                pixel = subprocess.run([
                    settings.ffmpeg, "-v", "error", "-ss", str(second), "-i", clip["path"],
                    "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                ], check=True, capture_output=True).stdout
                self.assertEqual(len(pixel), 3)
                self.assertGreater(pixel[dominant], max(pixel[(dominant + 1) % 3], pixel[(dominant + 2) % 3]) + 50)
            self.assertFalse(list(directory.glob(".product-clip-*")))
            self.assertEqual(len(list(directory.glob("商品片段_*.mp4"))), 1)
            for source, digest in originals:
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
            self.assertEqual(live.request_period_product_clips(period["id"], [])["state"], "noop")

    def test_merged_lectures_skip_intervening_product_media_in_playable_output(self):
        from app.core.domain import new_id
        from app.live_monitoring.service import generate_period_product_clips

        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            settings.prepare()
            store = Store(settings.database)
            live = LiveStore(store)
            monitor = live.create_monitor("https://live.douyin.com/merged-media", "merged")
            session_id = live.start_session(monitor["id"], Path(temporary))
            started = time.time() - 10
            with store.connection() as conn:
                conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
            directory = settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
            directory.mkdir(parents=True)
            source = directory / "recording-000000.ts"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=3",
                "-f", "lavfi", "-i", "color=c=blue:s=160x120:r=25:d=3",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", str(source),
            ], check=True, capture_output=True)
            source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
            live.upsert_segment(session_id, source, 1, "completed", source.stat().st_size, 6_000_000)
            for offset, product_id in ((0, "same-product"), (1, "intervening"), (4, "same-product")):
                live.set_current_product(session_id, promotion_id=product_id, product_name=product_id,
                                         event_time=started + offset, received_at=started + offset)
            live.stop_session(monitor["id"], session_id)
            with store.connection() as conn:
                conn.execute("UPDATE live_sessions SET ended=?,status='stopped' WHERE id=?", (started + 6, session_id))
                conn.execute("UPDATE live_product_periods SET ended=? WHERE session_id=? AND promotion_id='same-product' "
                             "AND started<?", (started + 1, session_id, started + 2))
                conn.execute("UPDATE live_product_periods SET ended=? WHERE session_id=? AND promotion_id='same-product' "
                             "AND started>=?", (started + 6, session_id, started + 2))
            periods = [period for period in live.recording_session(monitor["id"], session_id)["product_periods"]
                       if period["promotion_id"] == "same-product"]
            self.assertEqual(len(periods), 2)
            job = live.request_merged_product_clip(session_id, [period["id"] for period in periods], [])
            with patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER):
                result = generate_period_product_clips(store, settings, job["payload"])
            self.assertEqual(result["created"], 1)
            clip = live.recording_session(monitor["id"], session_id)["product_clips"][0]
            media = probe(Path(clip["path"]), settings)
            self.assertAlmostEqual(media["duration_us"] / 1_000_000, 3, delta=.2)
            for second, dominant in ((.5, 0), (2.5, 2)):
                pixel = subprocess.run([
                    settings.ffmpeg, "-v", "error", "-ss", str(second), "-i", clip["path"],
                    "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                ], check=True, capture_output=True).stdout
                self.assertGreater(pixel[dominant], max(pixel[(dominant + 1) % 3], pixel[(dominant + 2) % 3]) + 50)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_digest)

    def test_contiguous_compatible_ts_segments_concat_copy_and_preserve_fps(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            settings.prepare()
            store = Store(settings.database)
            live = LiveStore(store)
            monitor = live.create_monitor("https://live.douyin.com/contiguous-60fps", "contiguous")
            session_id = live.start_session(monitor["id"], Path(temporary))
            started = time.time() - 20
            with store.connection() as conn:
                conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
            directory = settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
            directory.mkdir(parents=True)
            flv_source = Path(temporary) / "stream.flv"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=320x240:r=60:d=2.5",
                "-f", "lavfi", "-i", "color=c=green:s=320x240:r=60:d=2.5",
                "-f", "lavfi", "-i", "color=c=blue:s=320x240:r=60:d=2.5",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=7.5",
                "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
                "-map", "[v]", "-map", "3:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-c:a", "aac",
                "-f", "flv", str(flv_source),
            ], check=True, capture_output=True)
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(flv_source), "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
                "-segment_format", "mpegts", str(directory / "rec-%06d.ts"),
            ], check=True, capture_output=True)
            segments = sorted(directory.glob("rec-*.ts"))
            self.assertGreaterEqual(len(segments), 3)
            from app.live_monitoring.service import LiveMonitorWorker
            LiveMonitorWorker(settings, resolver=object())._scan_segments(monitor["id"], session_id, final=True)
            live.set_current_product(session_id, promotion_id="p-60fps", product_name="60帧商品",
                                     event_time=started, received_at=started)
            live.stop_session(monitor["id"], session_id)
            detail = live.recording_session(monitor["id"], session_id)
            period = detail["product_periods"][0]
            selected_start, selected_end = started + 1.0, started + 5.8
            job = live.request_period_product_clips(period["id"], [], selected_start, selected_end)
            worker = Worker(settings)
            with (patch("app.media.processing.run_process", wraps=run_process) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                worker.run_once()
            completed = store.job(job["id"])
            self.assertEqual(completed["state"], "succeeded", completed["error"])
            remux_calls = [call.args[0] for call in process.call_args_list if call.args[0][-2] == "matroska"]
            self.assertEqual(len(remux_calls), 1)
            self.assertIn("concat", remux_calls[0])
            encode_calls = [call.args[0] for call in process.call_args_list
                            if "-c:v" in call.args[0] and call.args[0][-1].endswith(".mp4")]
            self.assertEqual(len(encode_calls), 1)
            self.assertNotIn("-filter_complex", encode_calls[0])
            self.assertNotIn("-/filter_complex", encode_calls[0])
            self.assertNotIn("-filter_complex_script", encode_calls[0])
            clip = live.recording_session(monitor["id"], session_id)["product_clips"][0]
            media = probe(Path(clip["path"]), settings)
            self.assertTrue(media["has_audio"])
            self.assertAlmostEqual(media["duration_us"] / 1_000_000, selected_end - selected_start, delta=0.2)
            fps_out = subprocess.run([
                settings.ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", clip["path"],
            ], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(fps_out, "60/1")
            for second, dominant in ((0.5, 0), (2.5, 1), (4.4, 2)):
                pixel = subprocess.run([
                    settings.ffmpeg, "-v", "error", "-ss", str(second), "-i", clip["path"],
                    "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                ], check=True, capture_output=True).stdout
                self.assertGreater(pixel[dominant], max(pixel[(dominant + 1) % 3], pixel[(dominant + 2) % 3]) + 50)

            # End-to-end check: importing the generated cross-segment clip into a project succeeds with real probe().
            import_job = live.import_product_clip(clip["id"])
            worker.run_once()
            imported_job = store.job(import_job["id"])
            self.assertEqual(imported_job["state"], "succeeded", imported_job["error"])
            imported_clip = live.recording_session(monitor["id"], session_id)["product_clips"][0]
            self.assertEqual(imported_clip["status"], "imported")
            self.assertTrue(imported_clip["asset_id"])

    def test_contiguous_concat_remux_failure_falls_back_to_per_segment_remux(self):
        from app.media.processing import MediaError

        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            directory = Path(temporary) / "session"
            directory.mkdir()
            sources = []
            cursor = 100.0
            for idx, color in enumerate(("red", "blue"), 1):
                seg = directory / f"seg-{idx - 1:06d}.ts"
                subprocess.run([
                    settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c={color}:s=160x120:r=30:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-f", "mpegts", str(seg),
                ], check=True, capture_output=True)
                info = probe(seg, settings)
                dur = (info.get("video_duration_us") or info["duration_us"]) / 1_000_000
                clip_start = 0.5 if idx == 1 else 0.0
                clip_end = dur if idx == 1 else 1.5
                piece = {
                    "session_id": "session-1",
                    "segment_index": idx,
                    "start": cursor + clip_start,
                    "end": cursor + clip_end,
                    "clip_start": clip_start,
                    "clip_end": clip_end,
                }
                sources.append((seg, piece))
                cursor += dur
            output = Path(temporary) / "fallback.mp4"
            log_prefix = Path(temporary) / "logs" / "product-clip-fallback"
            concat_attempted = False

            def fail_concat_once(args, **kwargs):
                nonlocal concat_attempted
                if "-f" in args and "concat" in args:
                    concat_attempted = True
                    log_path = kwargs.get("log_path")
                    if log_path is not None:
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        log_path.write_text("simulated concat diagnostic error\n", encoding="utf-8")
                    raise MediaError("Simulated concat failure")
                return run_process(args, **kwargs)

            with (patch("app.media.processing.run_process", side_effect=fail_concat_once) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER),
                  self.assertLogs("app.media.live_clips", level="WARNING") as logs):
                cut_product_clip(sources, output, settings, log_prefix=log_prefix)

            self.assertTrue(concat_attempted)
            self.assertTrue(any("falling back to per-segment remux" in line for line in logs.output), logs.output)
            remuxes = [Path(call.args[0][-1]).name for call in process.call_args_list
                       if call.args[0][-2] == "matroska" and "concat" not in call.args[0]]
            self.assertEqual(remuxes, ["source-0000.mkv", "source-0001.mkv"])
            concat_log = log_prefix.with_name(f"{log_prefix.name}-concat-0000.log")
            self.assertTrue(concat_log.is_file(), "concat failure diagnostics must survive fallback")
            self.assertIn("simulated concat diagnostic error", concat_log.read_text(encoding="utf-8"))
            info = probe(output, settings)
            self.assertAlmostEqual(info["duration_us"] / 1_000_000, 3.0, delta=0.25)

    def test_long_bframe_session_timeline_thumbnail_and_concat_stay_drift_free(self):
        import struct
        from app.live_monitoring.service import LiveMonitorWorker
        from app.media.thumbnails import ThumbnailCache

        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            settings.prepare()
            store = Store(settings.database)
            live = LiveStore(store)
            monitor = live.create_monitor("https://live.douyin.com/bframe-drift", "bframe")
            session_id = live.start_session(monitor["id"], Path(temporary))
            started = 10_000.0
            with store.connection() as conn:
                conn.execute("UPDATE live_sessions SET started=? WHERE id=?", (started, session_id))
            directory = settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
            directory.mkdir(parents=True)
            flv = Path(temporary) / "bframe.flv"
            # 104s FLV (0..100s red + silence, 100..104s blue + 1000Hz tone),
            # 25fps, GOP 50, 3 B-frames, AAC 44.1kHz mono, 2s segments => 52 segments.
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=64x64:r=25:d=100",
                "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=25:d=4",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=100",
                "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100:duration=4",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v];[2:a][3:a]concat=n=2:v=0:a=1[a]",
                "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", "ultrafast", "-g", "50", "-bf", "3",
                "-c:a", "aac", "-ac", "1", "-ar", "44100",
                "-f", "flv", str(flv),
            ], check=True, capture_output=True)
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(flv), "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-f", "segment", "-segment_time", "2", "-reset_timestamps", "1",
                "-segment_list", str(directory / "segments.csv"), "-segment_list_type", "csv",
                "-segment_format", "mpegts", str(directory / "rec-%06d.ts"),
            ], check=True, capture_output=True)
            monitor_worker = LiveMonitorWorker(settings, resolver=object())
            monitor_worker._scan_segments(monitor["id"], session_id, final=True)
            live.set_current_product(session_id, promotion_id="p-long", product_name="长录品",
                                     event_time=started, received_at=started)
            live.stop_session(monitor["id"], session_id, ended=started + 104.0)

            detail = live.recording_session(monitor["id"], session_id)
            segments_by_idx = {s["segment_index"]: s for s in detail["segments"]}
            self.assertGreaterEqual(len(segments_by_idx), 52)
            # First 50 segments must sum to ~100.0s (previously drifted by +3.4s).
            first_50_s = sum(segments_by_idx[i]["duration_us"] for i in range(1, 51)) / 1_000_000
            self.assertAlmostEqual(first_50_s, 100.0, delta=0.15)

            period = detail["product_periods"][0]
            # Thumbnail at started + 100.5s must land in segment 51 (blue frame).
            thumb_src = live.period_thumbnail_source(period["id"], started + 100.5)
            self.assertIsNotNone(thumb_src)
            self.assertTrue(Path(thumb_src["path"]).name.endswith("-000050.ts"), thumb_src)
            jpeg = ThumbnailCache(settings).frame(Path(thumb_src["path"]), thumb_src["second"])
            px = subprocess.run([
                settings.ffmpeg, "-v", "error", "-i", "pipe:0",
                "-vf", "scale=1:1", "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
            ], input=jpeg, check=True, capture_output=True).stdout
            self.assertGreater(px[2], px[0] + 50, "thumbnail at 100.5s must be blue")

            # Cut 99.0..102.0 across boundary (concat fast path across segments 50..52)
            job = live.request_period_product_clips(period["id"], [], started + 99.0, started + 102.0)
            worker = Worker(settings)
            with patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER):
                worker.run_once()
            completed = store.job(job["id"])
            self.assertEqual(completed["state"], "succeeded", completed["error"])
            clip = live.recording_session(monitor["id"], session_id)["product_clips"][0]
            for second, dominant in ((0.4, 0), (0.85, 0), (1.15, 2), (2.2, 2)):
                rgb = subprocess.run([
                    settings.ffmpeg, "-v", "error", "-ss", str(second), "-i", clip["path"],
                    "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                ], check=True, capture_output=True).stdout
                self.assertGreater(rgb[dominant], max(rgb[(dominant + 1) % 3], rgb[(dominant + 2) % 3]) + 50)
            pcm = subprocess.run([
                settings.ffmpeg, "-v", "error", "-i", clip["path"],
                "-f", "s16le", "-ac", "1", "-ar", "44100", "pipe:1",
            ], check=True, capture_output=True).stdout
            samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
            tone_onset = next((i / 44100.0 for i, val in enumerate(samples) if abs(val) > 500), None)
            self.assertIsNotNone(tone_onset)
            self.assertAlmostEqual(tone_onset, 1.0, delta=0.15)

    def test_hundred_plus_fallback_segments_batch_without_winerror_206(self):
        from app.media.processing import MediaError

        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            directory = Path(temporary) / "many_segments"
            directory.mkdir()
            template = directory / "template.ts"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=64x64:r=25:d=0.5",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.5",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                "-f", "mpegts", str(template),
            ], check=True, capture_output=True)
            info = probe(template, settings)
            dur = (info.get("video_duration_us") or info["duration_us"]) / 1_000_000
            sources = []
            cursor = 0.0
            for idx in range(1, 102):
                seg = directory / f"room-20261227-{idx - 1:06d}.ts"
                shutil.copyfile(template, seg)
                sources.append((seg, {
                    "session_id": "s-101",
                    "segment_index": idx,
                    "start": cursor,
                    "end": cursor + dur,
                    "clip_start": 0.0,
                    "clip_end": dur,
                }))
                cursor += dur
            output = Path(temporary) / "stage" / "selected.mp4"
            output.parent.mkdir()
            observed_max_cmd_len = 0

            def fail_initial_concat_only(args, **kwargs):
                nonlocal observed_max_cmd_len
                cmd_len = sum(len(a) + 3 for a in args)
                observed_max_cmd_len = max(observed_max_cmd_len, cmd_len)
                if "-f" in args and "concat" in args and any("concat-0000.txt" in a for a in args):
                    raise MediaError("Simulated initial concat failure")
                return run_process(args, **kwargs)

            with (patch("app.media.processing.run_process", side_effect=fail_initial_concat_only) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                cut_product_clip(sources, output, settings)

            self.assertLess(observed_max_cmd_len, 24_000, "all FFmpeg commands must stay safely below Windows limit")
            self.assertTrue(
                any("-/filter_complex" in call.args[0] or "-filter_complex_script" in call.args[0]
                    for call in process.call_args_list)
            )
            out_info = probe(output, settings)
            self.assertTrue(out_info["has_audio"])
            self.assertAlmostEqual(out_info["duration_us"] / 1_000_000, cursor, delta=2.0)

    def test_small_internal_trim_gap_and_missing_segment_index_do_not_concat_copy(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            directory = Path(temporary) / "trim_gap"
            directory.mkdir()
            seg1 = directory / "rec-000000.ts"
            seg2 = directory / "rec-000001.ts"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=64x64:r=60:d=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", str(seg1),
            ], check=True, capture_output=True)
            # Seg 2: first 2 frames (0.033s) green, rest blue.
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=green:s=64x64:r=60:d=0.034",
                "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=60:d=1.966",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", str(seg2),
            ], check=True, capture_output=True)
            dur1 = (probe(seg1, settings).get("video_duration_us") or 2_000_000) / 1_000_000
            dur2 = (probe(seg2, settings).get("video_duration_us") or 2_000_000) / 1_000_000

            # Case 1: 0.049s internal trim gap in seg2 must NOT hit concat fast path and must exclude green frames.
            output_gap = Path(temporary) / "gap" / "out.mp4"
            output_gap.parent.mkdir()
            sources_gap = [
                (seg1, {"session_id": "s1", "segment_index": 1, "start": 0.0, "end": dur1, "clip_start": 0.0, "clip_end": dur1}),
                (seg2, {"session_id": "s1", "segment_index": 2, "start": dur1 + 0.049, "end": dur1 + dur2, "clip_start": 0.049, "clip_end": dur2}),
            ]
            with (patch("app.media.processing.run_process", wraps=run_process) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                cut_product_clip(sources_gap, output_gap, settings)
            self.assertFalse(any("-f" in call.args[0] and "concat" in call.args[0] for call in process.call_args_list))
            # Check frames around the transition (1.9s..2.2s): none should be green!
            for t in (1.95, 2.00, 2.02, 2.05, 2.15):
                rgb = subprocess.run([
                    settings.ffmpeg, "-v", "error", "-ss", f"{t:.3f}", "-i", str(output_gap),
                    "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
                ], check=True, capture_output=True).stdout
                self.assertFalse(rgb[1] > rgb[0] + 40 and rgb[1] > rgb[2] + 40, f"unexpected green frame at t={t}: {list(rgb)}")

            # Case 1b: Even a 1.5ms real internal trim (dropping frame 0) must NOT use concat fast path.
            seg2_one_green = directory / "rec-000002.ts"
            subprocess.run([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=green:s=64x64:r=60:d=0.017",
                "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=60:d=1.983",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", str(seg2_one_green),
            ], check=True, capture_output=True)
            dur2_one = (probe(seg2_one_green, settings).get("video_duration_us") or 2_000_000) / 1_000_000
            output_15ms = Path(temporary) / "gap_15ms" / "out.mp4"
            output_15ms.parent.mkdir()
            sources_15ms = [
                (seg1, {"session_id": "s1", "segment_index": 1, "start": 0.0, "end": dur1, "clip_start": 0.0, "clip_end": dur1}),
                (seg2_one_green, {"session_id": "s1", "segment_index": 2, "start": dur1 + 0.0015, "end": dur1 + dur2_one, "clip_start": 0.0015, "clip_end": dur2_one}),
            ]
            with (patch("app.media.processing.run_process", wraps=run_process) as process,
                  patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                cut_product_clip(sources_15ms, output_15ms, settings)
            self.assertFalse(any("-f" in call.args[0] and "concat" in call.args[0] for call in process.call_args_list))
            # Verify zero green frames exist anywhere in the output.
            raw_frames = subprocess.run([
                settings.ffmpeg, "-v", "error", "-i", str(output_15ms),
                "-vf", "scale=1:1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1",
            ], check=True, capture_output=True).stdout
            for offset in range(0, len(raw_frames), 3):
                r, g, b = raw_frames[offset], raw_frames[offset + 1], raw_frames[offset + 2]
                self.assertFalse(g > r + 40 and g > b + 40, f"unexpected green frame #{offset // 3}: {(r, g, b)}")

            # Case 2: Missing segment_index or missing session_id on both sides must conservatively fall back.
            for label, sources_missing in (
                (
                    "missing_segment_index",
                    [
                        (seg1, {"session_id": "s1", "start": 0.0, "end": dur1, "clip_start": 0.0, "clip_end": dur1}),
                        (seg2, {"session_id": "s1", "start": dur1, "end": dur1 + dur2, "clip_start": 0.0, "clip_end": dur2}),
                    ],
                ),
                (
                    "missing_session_id",
                    [
                        (seg1, {"segment_index": 1, "start": 0.0, "end": dur1, "clip_start": 0.0, "clip_end": dur1}),
                        (seg2, {"segment_index": 2, "start": dur1, "end": dur1 + dur2, "clip_start": 0.0, "clip_end": dur2}),
                    ],
                ),
            ):
                with self.subTest(case=label):
                    out_missing = Path(temporary) / label / "out.mp4"
                    out_missing.parent.mkdir()
                    with (patch("app.media.processing.run_process", wraps=run_process) as process,
                          patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                        cut_product_clip(sources_missing, out_missing, settings)
                    self.assertFalse(any("-f" in call.args[0] and "concat" in call.args[0] for call in process.call_args_list))

    def test_stream_signature_rejects_fps_sar_and_audio_track_count_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            settings = Settings(Path(temporary))
            cases = [
                (
                    "fps_change",
                    ["-f", "lavfi", "-i", "color=c=red:s=64x64:r=30:d=1.5", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"],
                    ["-f", "lavfi", "-i", "color=c=blue:s=64x64:r=60:d=1.5", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"],
                ),
                (
                    "sar_change",
                    ["-f", "lavfi", "-i", "color=c=red:s=64x64:r=30:d=1.5", "-vf", "setsar=1/1", "-c:v", "libx264", "-preset", "ultrafast"],
                    ["-f", "lavfi", "-i", "color=c=blue:s=64x64:r=30:d=1.5", "-vf", "setsar=2/1", "-c:v", "libx264", "-preset", "ultrafast"],
                ),
                (
                    "audio_count_change",
                    ["-f", "lavfi", "-i", "color=c=red:s=64x64:r=30:d=1.5", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5", "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=1.5", "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"],
                    ["-f", "lavfi", "-i", "color=c=blue:s=64x64:r=30:d=1.5", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5", "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"],
                ),
            ]
            for name, args1, args2 in cases:
                with self.subTest(case=name):
                    case_dir = Path(temporary) / name
                    case_dir.mkdir()
                    seg1, seg2 = case_dir / "rec-000000.ts", case_dir / "rec-000001.ts"
                    subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args1, "-f", "mpegts", str(seg1)], check=True, capture_output=True)
                    subprocess.run([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args2, "-f", "mpegts", str(seg2)], check=True, capture_output=True)
                    dur1 = (probe(seg1, settings).get("video_duration_us") or 1_500_000) / 1_000_000
                    dur2 = (probe(seg2, settings).get("video_duration_us") or 1_500_000) / 1_000_000
                    out = case_dir / "stage" / "out.mp4"
                    out.parent.mkdir()
                    sources = [
                        (seg1, {"session_id": "s1", "segment_index": 1, "start": 0.0, "end": dur1, "clip_start": 0.0, "clip_end": dur1}),
                        (seg2, {"session_id": "s1", "segment_index": 2, "start": dur1, "end": dur1 + dur2, "clip_start": 0.0, "clip_end": dur2}),
                    ]
                    with (patch("app.media.processing.run_process", wraps=run_process) as process,
                          patch("app.media.encoding.select_h264_encoder", return_value=CPU_ENCODER)):
                        cut_product_clip(sources, out, settings)
                    self.assertFalse(any("-f" in call.args[0] and "concat" in call.args[0] for call in process.call_args_list),
                                     f"{name} must not use concat fast path")
                    self.assertAlmostEqual(probe(out, settings)["duration_us"] / 1_000_000, dur1 + dur2, delta=0.25)
