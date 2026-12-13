import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

from ..core.config import Settings
from ..core.domain import Asset, new_id


class MediaError(RuntimeError):
    pass


def run_process(args: list[str], checkpoint: Callable | None = None, timeout: int = 3600,
                log_path: Path | None = None) -> str:
    """Return stdout; retain both streams in logs without pipe deadlocks."""
    import tempfile
    with (tempfile.TemporaryFile(mode="w+b") as output,
          tempfile.TemporaryFile(mode="w+b") as errors):
        try:
            # The desktop host uses stdin for its control protocol; media tools
            # must not compete with that pipe for input.
            process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError as exc:
            raise MediaError(f"找不到程序 {Path(args[0]).name}，请安装或设置其路径") from exc
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if checkpoint:
                    checkpoint()
                if time.monotonic() > deadline:
                    raise MediaError("媒体处理超时")
                time.sleep(0.15)
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise
        output.seek(0)
        text = output.read().decode("utf-8", errors="replace")
        if log_path:
            errors.seek(0)
            diagnostics = text + errors.read().decode("utf-8", errors="replace")
            if diagnostics.strip():
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_text(diagnostics, encoding="utf-8")
            else:
                # Most runs print nothing; an empty file per run only buries the useful logs.
                log_path.unlink(missing_ok=True)
        if process.returncode:
            raise MediaError(f"媒体处理失败（退出码 {process.returncode}），请检查任务日志")
        return text


def prepare_cover_jpeg(source: Path, target: Path, settings: Settings, checkpoint: Callable | None = None) -> tuple[int, int]:
    """Crop around the center to 3:4 without resizing or trimming the shorter dimension."""
    info = json.loads(run_process([
        settings.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,codec_name", "-of", "json", str(source),
    ], checkpoint=checkpoint, timeout=60))
    streams = info.get("streams", [])
    if not streams:
        raise MediaError("无法读取封面图片尺寸")
    width, height = int(streams[0]["width"]), int(streams[0]["height"])
    if width < 1 or height < 1:
        raise MediaError("封面图片尺寸过小")
    if width * 4 < height * 3:
        out_width, out_height = width, (width * 4 + 1) // 3
    else:
        out_width, out_height = (height * 3 + 2) // 4, height
    if out_width < 1 or out_height < 1:
        raise MediaError("封面图片尺寸过小")
    if (width, height) == (out_width, out_height) and streams[0].get("codec_name") == "mjpeg":
        shutil.copyfile(source, target)
    else:
        filters = []
        if (width, height) != (out_width, out_height):
            filters.append(f"crop={out_width}:{out_height}:(iw-ow)/2:(ih-oh)/2:exact=1")
        filters.append("setsar=1")
        run_process([
            settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-vf", ",".join(filters), "-frames:v", "1", "-pix_fmt", "yuvj444p", "-q:v", "2", str(target),
        ], checkpoint=checkpoint, timeout=120)
    return out_width, out_height


def _primary_video_stream(streams: list[dict]) -> dict | None:
    videos = [s for s in streams if s.get("codec_type") == "video"]
    return next((s for s in videos if not (s.get("disposition") or {}).get("attached_pic")),
                videos[0] if videos else None)


def _timestamp_us(value) -> int:
    try:
        return round(float(value) * 1_000_000)
    except (TypeError, ValueError):
        return 0


def probe(path: Path, settings: Settings, *, timeout: int = 60) -> dict:
    result = run_process([settings.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout=timeout)
    data = json.loads(result)
    streams = data.get("streams", [])
    video = _primary_video_stream(streams)
    if not video:
        raise MediaError("素材没有可用视频轨")
    duration = data.get("format", {}).get("duration") or video.get("duration")
    if duration is None or float(duration) <= 0:
        raise MediaError("无法确定素材时长")

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return {
        "duration_us": round(float(duration) * 1_000_000),
        "width": int(video["width"]), "height": int(video["height"]),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "video_start_us": _timestamp_us(video.get("start_time")),
        "audio_start_us": _timestamp_us(audio.get("start_time")) if audio else 0,
    }


def probe_stream_timing(path: Path, settings: Settings) -> dict[str, int]:
    result = run_process([settings.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(path)], timeout=60)
    streams = json.loads(result).get("streams", [])

    video = _primary_video_stream(streams)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return {"video_start_us": _timestamp_us(video.get("start_time")) if video else 0,
            "audio_start_us": _timestamp_us(audio.get("start_time")) if audio else 0}


def probe_stream_bounds(path: Path, settings: Settings, *, timeout: int = 60) -> dict:
    result = run_process([settings.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout=timeout)
    data = json.loads(result)
    streams = data.get("streams", [])
    video = _primary_video_stream(streams)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video_start_us = _timestamp_us(video.get("start_time")) if video else 0
    video_end_us = None
    if video is not None:
        raw_duration = video.get("duration") or data.get("format", {}).get("duration")
        try:
            duration_s = float(raw_duration)
        except (TypeError, ValueError):
            duration_s = 0.0
        if duration_s > 0:
            video_end_us = video_start_us + round(duration_s * 1_000_000)
    return {
        "has_video": video is not None,
        "video_start_us": video_start_us,
        "video_end_us": video_end_us,
        "audio_start_us": _timestamp_us(audio.get("start_time")) if audio else 0,
    }


def import_asset(path: Path, settings: Settings, checkpoint: Callable | None = None, *,
                 final_checkpoint: Callable | None = None) -> Asset:
    path = path.expanduser().resolve(strict=True)
    if not path.is_file():
        raise MediaError("请选择视频文件")
    initial = path.stat()
    info = probe(path, settings)
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1024 * 1024 * 4):
            digest.update(block)
            if checkpoint:
                checkpoint()
    if final_checkpoint:
        final_checkpoint()
    current = path.stat()
    if initial.st_size != current.st_size or initial.st_mtime_ns != current.st_mtime_ns:
        raise MediaError("文件仍在写入，请等待录制结束后导入")
    return Asset(id=new_id("asset"), path=str(path), name=path.name,
                 sha256=digest.hexdigest(), **info)


def convert_to_mp4(source: Path, target: Path, settings: Settings,
                   checkpoint: Callable | None = None) -> Path:
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve():
        return target
    if target.is_file() and target.stat().st_size:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f"{target.stem}.partial.mp4")
    temporary.unlink(missing_ok=True)
    try:
        details = json.loads(run_process([
            settings.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(source),
        ], timeout=60))
        video = _primary_video_stream(details.get("streams", []))
        audio = next((stream for stream in details.get("streams", [])
                      if stream.get("codec_type") == "audio"), None)
        if video is None:
            raise MediaError("素材没有可用视频轨")
        video_map = "0:v:0" if (video.get("disposition") or {}).get("attached_pic") else "0:V:0"
        copy_video = video.get("codec_name") == "h264"
        copy_audio = audio is None or audio.get("codec_name") == "aac"
        codecs = ["-c:v", "copy" if copy_video else "libx264"]
        if not copy_video:
            codecs += ["-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
        codecs += ["-c:a", "copy" if copy_audio else "aac"]
        if not copy_audio:
            codecs += ["-b:a", "128k"]
        base = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source), "-map", video_map, "-map", "0:a?", *codecs,
                "-movflags", "+faststart", "-f", "mp4", str(temporary)]
        try:
            run_process(base, checkpoint=checkpoint)
        except MediaError:
            temporary.unlink(missing_ok=True)
            run_process([
                settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(source), "-map", video_map, "-map", "0:a?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "mp4", str(temporary),
            ], checkpoint=checkpoint)
        probe(temporary, settings)
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return target


def extract_audio(asset: Asset, target: Path, settings: Settings, checkpoint=None,
                  start_us: int = 0, end_us: int | None = None, audio_start_us: int | None = None):
    if not asset.has_audio:
        raise MediaError("素材没有音轨，无法进行语音识别")
    end_us = asset.duration_us if end_us is None else end_us
    if not 0 <= start_us < end_us <= asset.duration_us:
        raise MediaError("音频区间超出素材范围")
    audio_start_us = getattr(asset, "audio_start_us", 0) if audio_start_us is None else audio_start_us
    duration_us = end_us - start_us
    max_samples = max(1, (duration_us * 16_000) // 1_000_000)
    # Sync decoded PCM to container PTS and trim to the exact sample budget so
    # compressed AAC packet durations from live streams never stretch the WAV past the chunk window.
    run_process([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-seek_timestamp", "1", "-ss", f"{(start_us + audio_start_us) / 1_000_000:.6f}", "-i", asset.path,
                 "-t", f"{duration_us / 1_000_000:.6f}",
                 "-vn", "-af", f"aresample=16000:async=1:first_pts=0,atrim=end_sample={max_samples}",
                 "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)], checkpoint)
    # FFmpeg can create a header-only WAV when a probed duration leaves a
    # sub-frame tail. Never upload that as a valid ASR input.
    if not target.exists() or target.stat().st_size <= 44:
        raise MediaError("音频片段为空，已停止上传 ASR；请检查素材末尾时长")


def extract_frame(asset: Asset, time_us: int, target: Path, settings: Settings, checkpoint=None):
    run_process([settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", f"{time_us / 1_000_000:.6f}", "-i", asset.path,
                 "-frames:v", "1", "-vf", "scale=768:768:force_original_aspect_ratio=decrease",
                 "-q:v", "3", str(target)], checkpoint, timeout=60)


def diagnostics(settings: Settings):
    return {"ffmpeg": shutil.which(settings.ffmpeg), "ffprobe": shutil.which(settings.ffprobe)}
