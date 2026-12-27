"""Runtime-tested H.264 selection for media encoding, with bounded CPU fallback."""
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import threading

from ..core.config import Settings
from . import processing


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class H264Encoder:
    name: str
    options: tuple[str, ...]
    pixel_format: str = "yuv420p"


CPU_ENCODER = H264Encoder("libx264", ("-preset", "veryfast", "-crf", "23"))
CLIP_CPU_ENCODER = H264Encoder("libx264", ("-preset", "veryfast", "-crf", "20"))
HARDWARE_ENCODERS = (
    H264Encoder("h264_nvenc", ("-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0")),
    H264Encoder("h264_qsv", ("-preset", "medium", "-global_quality", "23"), "nv12"),
    H264Encoder("h264_amf", ("-usage", "transcoding", "-quality", "balanced", "-rc", "cqp",
                             "-qp_i", "21", "-qp_p", "23")),
)
# Cache only capability probes, never task results or resolution-specific failures;
# restart to re-detect drivers. Guarded by a lock for concurrent clip rendering.
_encoders: dict[str, H264Encoder] = {}
_encoders_lock = threading.Lock()


def cpu_threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def video_options(encoder: H264Encoder, *, threads: int | None = None) -> list[str]:
    worker_threads = cpu_threads() if threads is None else max(1, int(threads))
    return ["-c:v", encoder.name, *encoder.options, "-pix_fmt", encoder.pixel_format,
            "-threads:v", str(worker_threads)]


def _video_options(encoder: H264Encoder) -> list[str]:
    return video_options(encoder)


def select_h264_encoder(settings: Settings, checkpoint=None) -> H264Encoder:
    if checkpoint:
        checkpoint()
    with _encoders_lock:
        cached = _encoders.get(settings.ffmpeg)
        if cached is not None:
            return cached
        try:
            advertised = processing.run_process(
                [settings.ffmpeg, "-hide_banner", "-encoders"], checkpoint=checkpoint, timeout=15)
            available = {fields[1] for line in advertised.splitlines() if len(fields := line.split()) >= 2}
            for encoder in HARDWARE_ENCODERS:
                if encoder.name not in available:
                    continue
                try:
                    # Being compiled into FFmpeg does not imply a usable GPU/driver.
                    processing.run_process([
                        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-filter_threads", "1", "-f", "lavfi", "-i", "color=s=1280x720:r=30",
                        "-frames:v", "3", "-an", *_video_options(encoder), "-f", "null", "-",
                    ], checkpoint=checkpoint, timeout=15)
                except processing.MediaError:
                    continue
                _encoders[settings.ffmpeg] = encoder
                logger.info("Hardware H.264 encoder available: %s", encoder.name)
                return encoder
        except processing.MediaError:
            logger.info("Hardware H.264 detection unavailable; using CPU")
        _encoders[settings.ffmpeg] = CPU_ENCODER
        return CPU_ENCODER


def _validate_encoded_mp4(output: Path, settings: Settings) -> dict:
    if not output.is_file() or output.stat().st_size <= 0:
        raise processing.MediaError("编码输出文件为空")
    return processing.probe(output, settings)


def encode_h264(args: list[str], output: Path, settings: Settings, *, duration: float,
                checkpoint=None, log_prefix: Path | None = None, cwd: Path | None = None) -> str:
    """Encode prepared inputs/filters; retry a failed hardware job once on CPU.

    Both non-zero FFmpeg exits and outputs that fail media probing (e.g. missing
    video track or invalid duration) trigger a single CPU retry. Pause/cancel
    exceptions deliberately propagate without a retry. The caller owns atomic
    publication; an interrupted/failed encode leaves no partial MP4.
    """
    encoder = select_h264_encoder(settings, checkpoint)
    attempts = (encoder,) if encoder == CPU_ENCODER else (encoder, CPU_ENCODER)
    run_kwargs = {"cwd": cwd} if cwd is not None else {}
    try:
        for candidate in attempts:
            if checkpoint:
                checkpoint()
            output.unlink(missing_ok=True)
            log_path = log_prefix.with_name(f"{log_prefix.name}-{candidate.name}.log") if log_prefix else None
            logger.info("Encoding product clip with %s", candidate.name)
            try:
                processing.run_process([
                    *args, *_video_options(candidate), "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart", "-f", "mp4", str(output),
                ], checkpoint=checkpoint, timeout=max(300, int(duration) + 120), log_path=log_path, **run_kwargs)
                if checkpoint:
                    checkpoint()
                _validate_encoded_mp4(output, settings)
                return candidate.name
            except processing.MediaError as exc:
                if candidate == CPU_ENCODER:
                    raise
                logger.warning(
                    "Product clip %s failed (%s); retrying with limited CPU threads",
                    candidate.name,
                    exc,
                )
    except BaseException:
        output.unlink(missing_ok=True)
        raise
