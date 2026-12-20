from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
import hashlib
import json
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Callable

from ..core.config import Settings
from ..core.performance import current_performance
from ..core.domain import Asset, Canvas, Clip, Plan, new_id
from .editing import srt_text
from .encoding import CLIP_CPU_ENCODER, H264Encoder, cpu_threads, select_h264_encoder, video_options
from .processing import MediaError, probe, probe_stream_bounds, probe_stream_timing, run_process

logger = logging.getLogger(__name__)

_UNINDEXED_SUFFIXES = {".ts", ".m2ts", ".mts", ".flv"}
_PRE_SEEK_WINDOWS_US = (10_000_000, 30_000_000)
CLIP_CACHE_DIR_NAME = "clip-cache"
CLIP_RENDER_MAX_CONCURRENCY = 3
_CLIP_CACHE_VERSION = "clip-v1"


class _ClipAborted(Exception):
    """Sentinel raised in sibling clip render workers after another worker aborts."""


def _is_control_interrupt(exc: BaseException) -> bool:
    return type(exc).__name__ in {"Paused", "Cancelled"}


def default_clip_render_concurrency() -> int:
    return min(CLIP_RENDER_MAX_CONCURRENCY, max(1, (os.cpu_count() or 2) // 2))


def _resolve_clip_encoder(encoder: H264Encoder | None, settings: Settings, checkpoint=None) -> H264Encoder:
    chosen = encoder if encoder is not None else select_h264_encoder(settings, checkpoint)
    return CLIP_CPU_ENCODER if chosen.name == "libx264" else chosen


def _run_video_encode(
    base_args: list[str],
    tail_args: list[str],
    output: Path,
    encoder: H264Encoder,
    *,
    settings: Settings | None = None,
    checkpoint=None,
    log_path: Path | None = None,
    video_threads: int | None = None,
) -> dict | None:
    attempts = (encoder,) if encoder.name == "libx264" else (encoder, CLIP_CPU_ENCODER)
    try:
        for candidate in attempts:
            if checkpoint:
                checkpoint()
            output.unlink(missing_ok=True)
            try:
                run_process(
                    [*base_args, *video_options(candidate, threads=video_threads), *tail_args, str(output)],
                    checkpoint,
                    log_path=log_path,
                )
                if settings is None:
                    return None
                if checkpoint:
                    checkpoint()
                rendered = _probe_rendered_clip(output, settings)
                if rendered is not None:
                    return rendered
                if candidate.name == "libx264":
                    return None
                logger.warning(
                    "Hardware encoder %s produced no usable video for %s; falling back to CPU libx264",
                    candidate.name,
                    output.name,
                )
            except MediaError as exc:
                if candidate.name == "libx264":
                    raise
                logger.warning(
                    "Hardware encoder %s failed for %s (%s); falling back to CPU libx264",
                    candidate.name,
                    output.name,
                    exc,
                )
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    return None


def _clip_cache_paths(settings: Settings, asset: Asset, clip: Clip, canvas: Canvas) -> tuple[Path, Path] | None:
    if not asset.sha256:
        return None
    digest = hashlib.sha256(
        json.dumps(
            [
                _CLIP_CACHE_VERSION,
                asset.sha256,
                clip.source_start_us,
                clip.source_end_us,
                clip.audio_gain_db,
                asset.has_audio,
                canvas.width,
                canvas.height,
                canvas.fps,
            ],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:32]
    folder = settings.data_dir / "previews" / CLIP_CACHE_DIR_NAME / asset.id
    return folder / f"clip_{digest}.mp4", folder / f"clip_{digest}.json"


def _read_cached_clip(cache_mp4: Path, cache_meta: Path, output: Path) -> dict | None:
    try:
        if not cache_mp4.is_file() or not cache_meta.is_file():
            return None
        actual_size = cache_mp4.stat().st_size
        if actual_size <= 0:
            return None
        meta = json.loads(cache_meta.read_text(encoding="utf-8"))
        if not isinstance(meta, dict) or meta.get("size") != actual_size:
            return None
        media = meta.get("media")
        if not isinstance(media, dict) or int(media.get("duration_us", 0)) <= 0:
            return None
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cache_mp4, output)
        try:
            os.utime(cache_mp4, None)
            os.utime(cache_meta, None)
        except OSError:
            pass
        return media
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _write_cached_clip(cache_mp4: Path, cache_meta: Path, rendered_path: Path, media: dict) -> None:
    tmp_mp4 = cache_mp4.parent / f".{cache_mp4.name}.{new_id('tmp')}"
    tmp_meta = cache_meta.parent / f".{cache_meta.name}.{new_id('tmp')}"
    try:
        cache_mp4.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(rendered_path, tmp_mp4)
        size = tmp_mp4.stat().st_size
        if size <= 0:
            return
        tmp_meta.write_text(json.dumps({"size": size, "media": media}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_mp4, cache_mp4)
        os.replace(tmp_meta, cache_meta)
    except OSError:
        logger.debug("Skipping clip cache write for %s due to filesystem error", cache_mp4, exc_info=True)
    finally:
        tmp_mp4.unlink(missing_ok=True)
        tmp_meta.unlink(missing_ok=True)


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
                clip_index: int = 0, stream_timing: dict[str, int] | None = None,
                encoder: H264Encoder | None = None, video_threads: int | None = None) -> dict:
    timing = stream_timing if stream_timing is not None else probe_stream_timing(source, settings)
    selected_encoder = _resolve_clip_encoder(encoder, settings, checkpoint)
    duration = f"{clip.duration_us / 1_000_000:.6f}"
    # Seek both streams at one absolute media timestamp so their PTS alignment survives.
    stream_start_us = timing["audio_start_us"] if has_audio else timing["video_start_us"]
    format_start_us = (min(timing["video_start_us"], timing["audio_start_us"])
                       if has_audio else timing["video_start_us"])
    target_seek_us = clip.source_start_us + stream_start_us
    vf = (f"scale={canvas.width}:{canvas.height}:force_original_aspect_ratio=decrease,"
          f"pad={canvas.width}:{canvas.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={canvas.fps}")
    af = f"aresample=48000:async=1,volume={clip.audio_gain_db}dB,apad"
    audio_tail = ["-c:a", "aac", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]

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
                 "-vf", vf, "-af", af]
        return _run_video_encode(
            args, audio_tail, output, selected_encoder,
            settings=settings, checkpoint=checkpoint, log_path=log_path, video_threads=video_threads,
        )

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
                args += ["-t", duration, "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-af", af]
                rendered = _run_video_encode(
                    args, audio_tail, output, selected_encoder,
                    settings=settings, checkpoint=checkpoint, log_path=log_path, video_threads=video_threads,
                )
                if rendered is not None:
                    return rendered
        finally:
            frame_path.unlink(missing_ok=True)

    raise MediaError(
        f"第 {clip_index + 1} 段裁剪后没有可用视频轨"
        f"（{clip.source_start_us / 1_000_000:.2f}s–{clip.source_end_us / 1_000_000:.2f}s），请检查源素材或任务日志"
    )


def render_plan_clips(
    plan: Plan,
    assets: dict[str, Asset],
    settings: Settings,
    *,
    sources: dict[int, Path],
    outputs: dict[int, Path],
    log_paths: dict[int, Path | None],
    checkpoint=None,
    progress=None,
    progress_total: int | None = None,
    max_concurrency: int | None = None,
    encoder: H264Encoder | None = None,
    missing_source_message: Callable[[int, Clip, Asset], str] | None = None,
) -> list[dict]:
    """Render all clips in a plan with content-addressed clip caching, deduplicated ffprobe, and bounded parallelism."""
    metrics = current_performance()
    total_clips = len(plan.clips)
    denom = progress_total if progress_total is not None else total_clips
    results: list[dict | None] = [None] * total_clips
    cache_entries: dict[int, tuple[Path, Path] | None] = {}
    uncached: list[int] = []
    completed = 0

    def report_progress():
        nonlocal completed
        completed += 1
        if progress and denom > 0:
            progress(completed / denom)

    for index, clip in enumerate(plan.clips):
        if checkpoint:
            checkpoint()
        asset = assets[clip.source_asset_id]
        source = sources[index]
        if not source.is_file():
            message = (missing_source_message(index, clip, asset)
                       if missing_source_message else "源素材已移动，请重新定位素材")
            raise MediaError(message)
        cache_pair = _clip_cache_paths(settings, asset, clip, plan.canvas)
        cache_entries[index] = cache_pair
        if cache_pair is not None:
            cached_media = _read_cached_clip(cache_pair[0], cache_pair[1], outputs[index])
            if cached_media is not None:
                metrics.cache("clip", True)
                results[index] = cached_media
                report_progress()
                continue
        metrics.cache("clip", False)
        uncached.append(index)

    if not uncached:
        return [item for item in results if item is not None]

    resolved_encoder = _resolve_clip_encoder(encoder, settings, checkpoint)
    timing_by_source: dict[Path, dict[str, int]] = {}
    for index in uncached:
        if checkpoint:
            checkpoint()
        resolved_source = sources[index].resolve()
        if resolved_source not in timing_by_source:
            timing_by_source[resolved_source] = probe_stream_timing(sources[index], settings)

    worker_limit = default_clip_render_concurrency() if max_concurrency is None else max(1, int(max_concurrency))

    def render_one(index: int, *, clip_checkpoint, threads: int | None) -> dict:
        clip = plan.clips[index]
        asset = assets[clip.source_asset_id]
        source = sources[index]
        output = outputs[index]
        with metrics.measure("render"):
            media = render_clip(
                source,
                output,
                clip=clip,
                has_audio=asset.has_audio,
                canvas=plan.canvas,
                settings=settings,
                checkpoint=clip_checkpoint,
                log_path=log_paths[index],
                clip_index=index,
                stream_timing=timing_by_source[source.resolve()],
                encoder=resolved_encoder,
                video_threads=threads,
            )
        cache_pair = cache_entries[index]
        if cache_pair is not None:
            _write_cached_clip(cache_pair[0], cache_pair[1], output, media)
        return media

    if len(uncached) <= 1 or worker_limit <= 1:
        for index in uncached:
            if checkpoint:
                checkpoint()
            results[index] = render_one(index, clip_checkpoint=checkpoint, threads=None)
            report_progress()
    else:
        max_workers = min(worker_limit, len(uncached))
        per_worker_threads = max(1, cpu_threads() // max_workers)
        abort_event = threading.Event()
        checkpoint_lock = threading.Lock()
        control_state: dict[str, BaseException | None] = {"error": None}
        errors: list[tuple[int, BaseException]] = []

        def record_abort(exc: BaseException):
            if isinstance(exc, _ClipAborted):
                return
            with checkpoint_lock:
                if _is_control_interrupt(exc) and control_state["error"] is None:
                    control_state["error"] = exc
            abort_event.set()

        def worker_checkpoint():
            with checkpoint_lock:
                if control_state["error"] is not None:
                    raise control_state["error"]
                if abort_event.is_set():
                    raise _ClipAborted()
                if checkpoint:
                    try:
                        checkpoint()
                    except BaseException as exc:
                        if _is_control_interrupt(exc) and control_state["error"] is None:
                            control_state["error"] = exc
                        abort_event.set()
                        raise

        def run_worker(index: int) -> dict:
            try:
                worker_checkpoint()
                return render_one(index, clip_checkpoint=worker_checkpoint, threads=per_worker_threads)
            except BaseException as exc:
                record_abort(exc)
                raise

        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="clip-render") as executor:
            in_flight: dict = {}
            next_pos = 0

            def submit_next():
                nonlocal next_pos
                clip_idx = uncached[next_pos]
                next_pos += 1
                in_flight[executor.submit(run_worker, clip_idx)] = clip_idx

            while next_pos < len(uncached) and len(in_flight) < max_workers and not abort_event.is_set():
                submit_next()

            while in_flight:
                done, _ = wait_futures(in_flight, return_when=FIRST_COMPLETED)
                for future in sorted(done, key=lambda item: in_flight[item]):
                    clip_idx = in_flight.pop(future)
                    try:
                        media = future.result()
                    except _ClipAborted:
                        continue
                    except BaseException as exc:
                        record_abort(exc)
                        errors.append((clip_idx, exc))
                        continue
                    results[clip_idx] = media
                    if not abort_event.is_set():
                        report_progress()
                if abort_event.is_set():
                    for future in list(in_flight):
                        if future.cancel():
                            in_flight.pop(future, None)
                else:
                    while next_pos < len(uncached) and len(in_flight) < max_workers and not abort_event.is_set():
                        submit_next()

        if control_state["error"] is not None:
            raise control_state["error"]
        if errors:
            errors.sort(key=lambda item: item[0])
            raise errors[0][1]

    return [item for item in results if item is not None]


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
        current_performance().cache("artifact", True)
        return manifest["artifact"]
    current_performance().cache("artifact", False)
    stage = root / f".{export_id}-{new_id('attempt')}.partial"
    stage.mkdir(parents=True)
    clip_dir = stage / "clips"
    clip_dir.mkdir()
    try:
        sources = {index: Path(assets[clip.source_asset_id].path) for index, clip in enumerate(plan.clips)}
        outputs = {index: clip_dir / f"{index + 1:03}.mp4" for index in range(len(plan.clips))}
        log_paths = {index: settings.data_dir / "logs" / f"{job_id}-{index}.log" for index in range(len(plan.clips))}
        render_plan_clips(
            plan,
            assets,
            settings,
            sources=sources,
            outputs=outputs,
            log_paths=log_paths,
            checkpoint=checkpoint,
            progress=progress,
            progress_total=len(plan.clips) + 1,
        )
        # All paths here are generated numeric names, not user-controlled concat expressions.
        concat = stage / "concat.txt"
        concat.write_text("".join(f"file 'clips/{i + 1:03}.mp4'\n" for i in range(len(plan.clips))), encoding="utf-8")
        concat_encoder = _resolve_clip_encoder(None, settings, checkpoint)
        with current_performance().measure("concat"):
            concat_media = _run_video_encode(
                [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-fflags", "+genpts",
                 "-f", "concat", "-safe", "1", "-i", str(concat)],
                ["-c:a", "aac", "-ar", "48000", "-ac", "2", "-fps_mode", "cfr", "-movflags", "+faststart"],
                stage / "video.mp4",
                concat_encoder,
                settings=settings,
                checkpoint=checkpoint,
                log_path=settings.data_dir / "logs" / f"{job_id}-concat.log",
            )
        rendered = concat_media if concat_media is not None else probe(stage / "video.mp4", settings)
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
