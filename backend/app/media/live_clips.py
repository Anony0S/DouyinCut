"""Encode one chronological selection from original recording streams.

The caller owns the staging directory, including temporary seekable remuxes.
"""
import logging
from pathlib import Path

from ..core.config import Settings
from . import processing
from .encoding import cpu_threads, encode_h264


logger = logging.getLogger(__name__)


def _format_source_bounds(path: Path, settings: Settings) -> str:
    try:
        size = path.stat().st_size if path.is_file() else None
    except OSError:
        size = None
    try:
        bounds = processing.probe_stream_bounds(path, settings, timeout=15)
    except Exception as exc:
        return f"size={size} probe_error={type(exc).__name__}: {exc}"
    video_start = bounds["video_start_us"] / 1_000_000
    video_end = (f"{bounds['video_end_us'] / 1_000_000:.2f}s"
                 if bounds["video_end_us"] is not None else "unknown")
    audio_start = bounds["audio_start_us"] / 1_000_000
    return (f"size={size} has_video={bounds['has_video']} "
            f"video={video_start:.2f}s..{video_end} audio_start={audio_start:.2f}s")


def _log_cut_failure_diagnostics(
    prepared: list[tuple[Path, Path, dict]],
    settings: Settings,
    exc: BaseException,
) -> None:
    details = []
    for index, (original, active, piece) in enumerate(prepared):
        clip_start = piece["clip_start"]
        clip_end = piece["clip_end"]
        length = clip_end - clip_start
        entry = (f"#{index} {original.name} req={clip_start:.2f}s..{clip_end:.2f}s "
                 f"(len={length:.2f}s) active=({_format_source_bounds(active, settings)})")
        if active != original:
            entry += f" original=({_format_source_bounds(original, settings)})"
        details.append(entry)
    logger.warning("Product clip cut failed (%s): %s", exc, "; ".join(details))


def cut_product_clip(sources: list[tuple[Path, dict]], output: Path, settings: Settings,
                     checkpoint=None, progress=None, log_prefix: Path | None = None):
    threads = cpu_threads()
    args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", str(threads), "-filter_complex_threads", str(threads)]
    filters = []
    canvas = None
    duration = 0.0
    prepared: list[tuple[Path, Path, dict]] = []
    try:
        for index, (original, piece) in enumerate(sources):
            if checkpoint:
                checkpoint()
            length = piece["clip_end"] - piece["clip_start"]
            duration += length
            source = original
            prepared.append((original, source, piece))
            if source.suffix.lower() == ".ts":
                # MPEG-TS seeks can land after the preceding keyframe and silently
                # drop a whole selected video interval. Build a seekable index by
                # copying packets, never by transcoding the full recording block.
                seekable = output.parent / f"source-{index:04d}.mkv"
                remux_log = (log_prefix.with_name(f"{log_prefix.name}-remux-{index:04d}.log")
                             if log_prefix else None)
                processing.run_process([
                    settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                    "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-f", "matroska", str(seekable),
                ], checkpoint=checkpoint, log_path=remux_log)
                source = seekable
                prepared[-1] = (original, source, piece)
            # Input seek decodes/discards up to the exact start when transcoding;
            # input duration bounds decoding to the selected part of each TS/MP4.
            args += ["-threads", str(max(1, threads // len(sources))),
                     "-ss", f"{piece['clip_start']:.6f}", "-t", f"{length:.6f}", "-i", str(source)]
            if len(sources) > 1:
                info = processing.probe(source, settings)
                if canvas is None:
                    canvas = (info["width"] // 2 * 2, info["height"] // 2 * 2)
                width, height = canvas
                filters.append(
                    f"[{index}:v:0]setpts=PTS-STARTPTS,trim=duration={length:.6f},"
                    f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v{index}]")
                audio = (f"[{index}:a:0]asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0,"
                         "aformat=channel_layouts=stereo,apad" if info["has_audio"] else
                         "anullsrc=channel_layout=stereo:sample_rate=48000")
                filters.append(f"{audio},atrim=duration={length:.6f}[a{index}]")
            if progress:
                progress(.1 * (index + 1) / len(sources))
        if len(sources) > 1:
            inputs = "".join(f"[v{index}][a{index}]" for index in range(len(sources)))
            filters.append(f"{inputs}concat=n={len(sources)}:v=1:a=1[v][a]")
            args += ["-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]", "-fps_mode", "cfr"]
        else:
            # Normalize live TS audio timestamp jitter when re-encoding single-source clips.
            args += ["-map", "0:v:0", "-map", "0:a?", "-af", "aresample=async=1:first_pts=0"]
        args += ["-t", f"{duration:.6f}"]
        logger.info(
            "Cutting product clip (%d source(s), total=%.2fs): %s",
            len(sources),
            duration,
            ", ".join(
                f"{orig.name}[{piece['clip_start']:.2f}s..{piece['clip_end']:.2f}s]"
                for orig, piece in sources
            ),
        )
        encode_h264(args, output, settings, duration=duration, checkpoint=checkpoint, log_prefix=log_prefix)
    except processing.MediaError as exc:
        _log_cut_failure_diagnostics(prepared, settings, exc)
        raise
