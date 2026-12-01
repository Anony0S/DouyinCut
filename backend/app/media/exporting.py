import json
import shutil
from pathlib import Path

from ..core.config import Settings
from ..core.domain import Asset, Canvas, Clip, Plan, new_id
from .editing import srt_text
from .processing import MediaError, probe, probe_stream_bounds, probe_stream_timing, run_process

_UNINDEXED_SUFFIXES = {".ts", ".m2ts", ".mts", ".flv"}
_PRE_SEEK_WINDOWS_US = (10_000_000, 30_000_000)


def _probe_rendered_clip(path: Path, settings: Settings) -> dict | None:
    if not path.is_file() or not path.stat().st_size:
        return None
    try:
        return probe(path, settings)
    except MediaError:
        return None


def _extract_boundary_frame(source: Path, frame_path: Path, bounds: dict, *, tail: bool,
                            settings: Settings, checkpoint=None) -> bool:
    frame_path.unlink(missing_ok=True)
    video_start_us = bounds["video_start_us"]
    video_end_us = bounds["video_end_us"]
    attempts: list[list[str]] = []
    if tail and video_end_us is not None:
        for lookback_us in (2_000_000, 10_000_000):
            seek_us = max(0, max(video_start_us, video_end_us - lookback_us))
            attempts.append([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-seek_timestamp", "1", "-ss", f"{seek_us / 1_000_000:.6f}", "-i", str(source),
                "-map", "0:V:0", "-update", "1", str(frame_path),
            ])
    attempts.append([
        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), "-map", "0:V:0", "-frames:v", "1", str(frame_path),
    ])
    for cmd in attempts:
        try:
            run_process(cmd, checkpoint, timeout=120)
        except MediaError:
            frame_path.unlink(missing_ok=True)
            continue
        if frame_path.is_file() and frame_path.stat().st_size:
            return True
    return False


def render_clip(source: Path, output: Path, *, clip: Clip, has_audio: bool, canvas: Canvas,
                settings: Settings, checkpoint=None, log_path: Path | None = None,
                clip_index: int = 0) -> dict:
    stream_timing = probe_stream_timing(source, settings)
    duration = f"{clip.duration_us / 1_000_000:.6f}"
    # Seek both streams at one absolute media timestamp so their PTS alignment survives.
    stream_start_us = stream_timing["audio_start_us"] if has_audio else stream_timing["video_start_us"]
    format_start_us = (min(stream_timing["video_start_us"], stream_timing["audio_start_us"])
                       if has_audio else stream_timing["video_start_us"])
    target_seek_us = clip.source_start_us + stream_start_us
    vf = (f"scale={canvas.width}:{canvas.height}:force_original_aspect_ratio=decrease,"
          f"pad={canvas.width}:{canvas.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={canvas.fps}")
    af = f"aresample=48000:async=1,volume={clip.audio_gain_db}dB,apad"

    def run_seek_attempt(pre_seek_us: int) -> dict | None:
        if checkpoint:
            checkpoint()
        clamped_pre = min(pre_seek_us, max(0, clip.source_start_us))
        use_input_seek = clamped_pre < max(0, clip.source_start_us) and target_seek_us - clamped_pre > 0
        args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
        if use_input_seek:
            input_seek_us = target_seek_us - clamped_pre
            output_seek_us = clamped_pre
            args += ["-seek_timestamp", "1", "-ss", f"{input_seek_us / 1_000_000:.6f}"]
        else:
            output_seek_us = max(0, target_seek_us - format_start_us)
        args += ["-i", str(source)]
        if not has_audio:
            args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        if output_seek_us > 0:
            args += ["-ss", f"{output_seek_us / 1_000_000:.6f}"]
        args += ["-t", duration, "-map", "0:V:0", "-map", "0:a:0" if has_audio else "1:a:0",
                 "-vf", vf, "-af", af,
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(output)]
        output.unlink(missing_ok=True)
        run_process(args, checkpoint, log_path=log_path)
        return _probe_rendered_clip(output, settings)

    # Unindexed containers (e.g. MPEG-TS / FLV) can byte-seek past the preceding
    # keyframe and drop all frames in a short clip; pre-seek from an earlier point.
    raw_windows = ((*_PRE_SEEK_WINDOWS_US, max(0, clip.source_start_us))
                   if source.suffix.lower() in _UNINDEXED_SUFFIXES
                   else (0, *_PRE_SEEK_WINDOWS_US, max(0, clip.source_start_us)))
    pre_seeks = list(dict.fromkeys(min(window, max(0, clip.source_start_us)) for window in raw_windows))
    for pre_seek_us in pre_seeks:
        rendered = run_seek_attempt(pre_seek_us)
        if rendered is not None:
            return rendered

    # All direct seeks produced no video frames. Verify the source itself has video;
    # if the clip falls outside the video track's span (audio-only head/tail), hold
    # the nearest boundary video frame while keeping the clip's original audio.
    bounds = probe_stream_bounds(source, settings)
    if not bounds["has_video"]:
        raise MediaError("素材没有可用视频轨")
    clip_end_abs_us = target_seek_us + clip.duration_us
    before_video = clip_end_abs_us <= bounds["video_start_us"] or target_seek_us < bounds["video_start_us"]
    after_video = bounds["video_end_us"] is not None and target_seek_us >= bounds["video_end_us"] - 500_000
    if before_video or after_video:
        frame_path = output.with_suffix(".boundary.png")
        try:
            if _extract_boundary_frame(source, frame_path, bounds, tail=after_video and not before_video,
                                       settings=settings, checkpoint=checkpoint):
                args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-loop", "1", "-i", str(frame_path)]
                if has_audio:
                    if before_video or target_seek_us <= 0:
                        args += ["-i", str(source)]
                        audio_out_seek_us = max(0, target_seek_us - format_start_us)
                        if audio_out_seek_us > 0:
                            args += ["-ss", f"{audio_out_seek_us / 1_000_000:.6f}"]
                    else:
                        args += ["-seek_timestamp", "1", "-ss", f"{target_seek_us / 1_000_000:.6f}", "-i", str(source)]
                else:
                    args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
                args += ["-t", duration, "-map", "0:v:0", "-map", "1:a:0",
                         "-vf", vf, "-af", af,
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(output)]
                output.unlink(missing_ok=True)
                run_process(args, checkpoint, log_path=log_path)
                rendered = _probe_rendered_clip(output, settings)
                if rendered is not None:
                    return rendered
        finally:
            frame_path.unlink(missing_ok=True)

    raise MediaError(
        f"第 {clip_index + 1} 段裁剪后没有可用视频轨"
        f"（{clip.source_start_us / 1_000_000:.2f}s–{clip.source_end_us / 1_000_000:.2f}s），请检查源素材或任务日志"
    )


def export_plan(plan: Plan, assets: dict[str, Asset], settings: Settings, job_id: str,
                package: bool = True, checkpoint=None, progress=None, preview: bool = False):
    # Each attempt has a distinct staging folder; immutable published results are never overwritten.
    export_id = f"export_{job_id}"
    root = settings.data_dir / ("previews" if preview else "exports")
    root.mkdir(parents=True, exist_ok=True)
    final = root / export_id
    if final.is_dir():
        manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
        if manifest["plan_id"] != plan.id or manifest["revision"] != plan.revision:
            raise MediaError("导出任务与已有产物不一致")
        probe(final / "video.mp4", settings)
        return manifest["artifact"]
    stage = root / f".{export_id}-{new_id('attempt')}.partial"
    stage.mkdir(parents=True)
    clip_dir = stage / "clips"
    clip_dir.mkdir()
    try:
        for index, clip in enumerate(plan.clips):
            if checkpoint:
                checkpoint()
            asset = assets[clip.source_asset_id]
            source = Path(asset.path)
            if not source.is_file():
                raise MediaError("源素材已移动，请重新定位素材")
            out = clip_dir / f"{index + 1:03}.mp4"
            render_clip(source, out, clip=clip, has_audio=asset.has_audio, canvas=plan.canvas,
                        settings=settings, checkpoint=checkpoint,
                        log_path=settings.data_dir / "logs" / f"{job_id}-{index}.log",
                        clip_index=index)
            if progress:
                progress((index + 1) / (len(plan.clips) + 1))
        # All paths here are generated numeric names, not user-controlled concat expressions.
        concat = stage / "concat.txt"
        concat.write_text("".join(f"file 'clips/{i + 1:03}.mp4'\n" for i in range(len(plan.clips))), encoding="utf-8")
        run_process([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts",
                     "-f", "concat", "-safe", "1", "-i", str(concat),
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-ar", "48000", "-ac", "2", "-fps_mode", "cfr",
                     "-movflags", "+faststart", str(stage / "video.mp4")], checkpoint,
                    log_path=settings.data_dir / "logs" / f"{job_id}-concat.log")
        rendered = probe(stage / "video.mp4", settings)
        tolerance = max(200_000, len(plan.clips) * 2_000_000 // plan.canvas.fps)
        if abs(rendered["duration_us"] - plan.duration_us) > tolerance:
            raise MediaError("输出时长与剪辑方案不一致，请检查源素材时间基准")
        (stage / "subtitles.srt").write_text(srt_text(plan.subtitles), encoding="utf-8-sig")
        (stage / "timeline.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        result = {"id": export_id, "plan_id": plan.id, "revision": plan.revision,
                  "format": "preview" if preview else ("package" if package else "mp4"), "path": str(final),
                  "video_path": str(final / "video.mp4"), "duration_us": rendered["duration_us"]}
        (stage / "manifest.json").write_text(json.dumps({
            "schema_version": "1.0", "plan_id": plan.id, "revision": plan.revision,
            "video": "video.mp4", "subtitles": "subtitles.srt", "timeline": "timeline.json",
            "clips": [{"file": f"clips/{i + 1:03}.mp4", **clip.model_dump()} for i, clip in enumerate(plan.clips)],
            "source_paths": {key: asset.path for key, asset in assets.items()},
            "jianying_compatibility": "untested",
            "artifact": result,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        concat.unlink()
        if not package:
            shutil.rmtree(clip_dir)
            manifest = json.loads((stage / "manifest.json").read_text(encoding="utf-8"))
            manifest["clips"] = []
            (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if checkpoint:
            checkpoint()
        stage.rename(final)
        return result
    except BaseException:
        # Staging contains only generated files belonging to this attempt.
        shutil.rmtree(stage, ignore_errors=True)
        raise
