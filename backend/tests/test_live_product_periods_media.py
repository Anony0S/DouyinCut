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
