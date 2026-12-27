"""Encode one chronological selection from original recording streams.

The caller owns the staging directory, including temporary seekable remuxes.
"""
import logging
from pathlib import Path

from ..core.config import Settings
from . import processing
from .encoding import cpu_threads, encode_h264


logger = logging.getLogger(__name__)

# Pure IEEE-754 float64 epoch rounding tolerances (0.05 ms / 0.1 ms) so even
# millisecond-level real internal trims (e.g. 1.5 ms dropping frame 0) never
# collapse into the concat fast path.
CONTIGUOUS_BOUNDARY_TOLERANCE_S = 0.00005
CONTIGUOUS_END_TOLERANCE_S = 0.0001

# Keep every FFmpeg invocation safely below Windows's 32,767-char CreateProcess
# limit and avoid opening excessive simultaneous decoders on multi-hour fallbacks.
MAX_DIRECT_CONCAT_INPUTS = 36
MAX_FFMPEG_CMD_CHARS = 24_000
_filter_file_option_cache: dict[str, str] = {}


def _filter_complex_file_option(settings: Settings, checkpoint=None) -> str:
    """Use -/filter_complex on FFmpeg 7+ (required in FFmpeg 8/9) and -filter_complex_script on older builds."""
    cached = _filter_file_option_cache.get(settings.ffmpeg)
    if cached is not None:
        return cached
    option = "-/filter_complex"
    try:
        help_text = processing.run_process(
            [settings.ffmpeg, "-hide_banner", "-h", "long"],
            checkpoint=checkpoint,
            timeout=15,
        )
        if isinstance(help_text, str) and "-filter_complex_script" in help_text:
            option = "-filter_complex_script"
    except processing.MediaError:
        pass
    _filter_file_option_cache[settings.ffmpeg] = option
    return option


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
    prepared: list[tuple[list[Path], Path, dict]],
    settings: Settings,
    exc: BaseException,
) -> None:
    details = []
    for index, (originals, active, piece) in enumerate(prepared):
        clip_start = piece["clip_start"]
        clip_end = piece["clip_end"]
        length = clip_end - clip_start
        label = "+".join(orig.name for orig in originals)
        entry = (f"#{index} {label} req={clip_start:.2f}s..{clip_end:.2f}s "
                 f"(len={length:.2f}s) active=({_format_source_bounds(active, settings)})")
        if len(originals) == 1:
            if active != originals[0]:
                entry += f" original=({_format_source_bounds(originals[0], settings)})"
        else:
            orig_bounds = ", ".join(f"{orig.name}=({_format_source_bounds(orig, settings)})" for orig in originals)
            entry += f" originals=[{orig_bounds}]"
        details.append(entry)
    logger.warning("Product clip cut failed (%s): %s", exc, "; ".join(details))


def _escape_concat_path(path: Path) -> str:
    return path.resolve().as_posix().replace("'", r"'\''")


def _can_concat_contiguous_ts(
    prev_source: Path,
    prev_piece: dict,
    curr_source: Path,
    curr_piece: dict,
    signatures: dict[Path, dict | None],
    settings: Settings,
    *,
    checkpoint=None,
) -> bool:
    if prev_source.suffix.lower() != ".ts" or curr_source.suffix.lower() != ".ts":
        return False
    if prev_source.parent != curr_source.parent or prev_source == curr_source:
        return False
    # Require positive contiguity evidence; fall back conservatively when metadata is absent.
    if "segment_index" not in prev_piece or "segment_index" not in curr_piece:
        return False
    if int(curr_piece["segment_index"]) != int(prev_piece["segment_index"]) + 1:
        return False
    prev_session = str(prev_piece.get("session_id") or "").strip()
    curr_session = str(curr_piece.get("session_id") or "").strip()
    if not prev_session or prev_session != curr_session:
        return False
    if "end" not in prev_piece or "start" not in curr_piece:
        return False
    if abs(float(curr_piece["start"]) - float(prev_piece["end"])) > CONTIGUOUS_BOUNDARY_TOLERANCE_S:
        return False
    if float(curr_piece["clip_start"]) > CONTIGUOUS_BOUNDARY_TOLERANCE_S:
        return False

    def get_signature(path: Path) -> dict | None:
        if path not in signatures:
            if checkpoint:
                checkpoint()
            try:
                signatures[path] = processing.probe_stream_signature(path, settings, checkpoint=checkpoint)
            except (processing.MediaError, ValueError, OSError):
                signatures[path] = None
        return signatures[path]

    prev_sig = get_signature(prev_source)
    curr_sig = get_signature(curr_source)
    if prev_sig is None or curr_sig is None:
        return False
    if prev_sig["video"] is None or prev_sig["video"] != curr_sig["video"]:
        return False
    if prev_sig["audios"] is None or prev_sig["audios"] != curr_sig["audios"]:
        return False
    if prev_sig["video_duration_us"] is None or curr_sig["video_duration_us"] is None:
        return False
    prev_duration_s = prev_sig["video_duration_us"] / 1_000_000
    if abs(float(prev_piece["clip_end"]) - prev_duration_s) > CONTIGUOUS_END_TOLERANCE_S:
        return False
    return True


def _group_contiguous_ts_sources(
    sources: list[tuple[Path, dict]],
    settings: Settings,
    checkpoint=None,
) -> tuple[list[list[tuple[Path, dict]]], dict[Path, dict | None]]:
    if len(sources) <= 1:
        return [[item] for item in sources], {}
    signatures: dict[Path, dict | None] = {}
    groups: list[list[tuple[Path, dict]]] = [[sources[0]]]
    for original, piece in sources[1:]:
        if checkpoint:
            checkpoint()
        prev_source, prev_piece = groups[-1][-1]
        if _can_concat_contiguous_ts(
            prev_source, prev_piece, original, piece, signatures, settings, checkpoint=checkpoint
        ):
            groups[-1].append((original, piece))
        else:
            groups.append([(original, piece)])
    return groups, signatures


def _remux_ts_to_mkv(
    source: Path,
    seekable: Path,
    settings: Settings,
    *,
    checkpoint=None,
    log_path: Path | None = None,
) -> None:
    processing.run_process([
        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-f", "matroska", str(seekable),
    ], checkpoint=checkpoint, log_path=log_path)


def _concat_ts_group_to_mkv(
    group: list[tuple[Path, dict]],
    signatures: dict[Path, dict | None],
    seekable: Path,
    concat_list: Path,
    settings: Settings,
    *,
    checkpoint=None,
    log_path: Path | None = None,
) -> None:
    lines = ["ffconcat version 1.0"]
    for original, _piece in group:
        lines.append(f"file '{_escape_concat_path(original)}'")
        sig = signatures.get(original)
        vid_dur_us = sig["video_duration_us"] if sig else None
        if vid_dur_us:
            # Explicit per-segment video duration prevents FFmpeg concat demuxer from
            # accumulating per-segment B-frame audio-lead offsets across long sessions.
            lines.append(f"duration {vid_dur_us / 1_000_000:.6f}")
    concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
    processing.run_process([
        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(concat_list),
        "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-f", "matroska", str(seekable),
    ], checkpoint=checkpoint, log_path=log_path)


def _input_path_arg(source: Path, stage_dir: Path, use_relative: bool) -> str:
    if use_relative and source.parent == stage_dir:
        return source.name
    return str(source)


def _estimate_input_arg_chars(source: Path, stage_dir: Path) -> int:
    # "-threads 1 -ss 1234.567890 -t 1234.567890 -i <name>"
    return 48 + len(_input_path_arg(source, stage_dir, True)) + 4


def _split_batches(
    entries: list[tuple[list[Path], Path, dict]],
    stage_dir: Path,
    settings: Settings,
    output: Path,
) -> list[list[tuple[list[Path], Path, dict]]]:
    base_chars = len(settings.ffmpeg) + len(str(output)) + 512
    batches: list[list[tuple[list[Path], Path, dict]]] = []
    current: list[tuple[list[Path], Path, dict]] = []
    current_chars = base_chars
    for entry in entries:
        entry_chars = _estimate_input_arg_chars(entry[1], stage_dir)
        if current and (
            len(current) >= MAX_DIRECT_CONCAT_INPUTS
            or current_chars + entry_chars > MAX_FFMPEG_CMD_CHARS
        ):
            batches.append(current)
            current = []
            current_chars = base_chars
        current.append(entry)
        current_chars += entry_chars
    if current:
        batches.append(current)
    return batches


def _encode_prepared_entries(
    entries: list[tuple[list[Path], Path, dict]],
    output: Path,
    settings: Settings,
    *,
    threads: int,
    canvas: tuple[int, int] | None = None,
    force_normalize: bool = False,
    script_name: str = "filter.txt",
    checkpoint=None,
    log_prefix: Path | None = None,
) -> tuple[str, float]:
    stage_dir = output.parent
    input_count = len(entries)
    use_filter = input_count > 1 or force_normalize
    use_cwd = use_filter
    args = [settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", str(threads), "-filter_complex_threads", str(threads)]
    filters: list[str] = []
    duration = 0.0
    for index, (_originals, source, piece) in enumerate(entries):
        if checkpoint:
            checkpoint()
        length = float(piece["clip_end"]) - float(piece["clip_start"])
        duration += length
        input_arg = _input_path_arg(source, stage_dir, use_cwd)
        # Input seek decodes/discards up to the exact start when transcoding;
        # input duration bounds decoding to the selected part of each TS/MP4.
        args += ["-threads", str(max(1, threads // input_count)),
                 "-ss", f"{piece['clip_start']:.6f}", "-t", f"{length:.6f}", "-i", input_arg]
        if use_filter:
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
    if use_filter:
        if input_count > 1:
            inputs = "".join(f"[v{index}][a{index}]" for index in range(input_count))
            filters.append(f"{inputs}concat=n={input_count}:v=1:a=1[v][a]")
            v_map, a_map = "[v]", "[a]"
        else:
            v_map, a_map = "[v0]", "[a0]"
        filter_script = stage_dir / script_name
        filter_script.write_text(";\n".join(filters) + "\n", encoding="utf-8")
        file_opt = _filter_complex_file_option(settings, checkpoint=checkpoint)
        args += [file_opt, filter_script.name, "-map", v_map, "-map", a_map, "-fps_mode", "cfr"]
    else:
        # Normalize live TS audio timestamp jitter when re-encoding single-source clips.
        args += ["-map", "0:v:0", "-map", "0:a?", "-af", "aresample=async=1:first_pts=0"]
    args += ["-t", f"{duration:.6f}"]
    encoder_name = encode_h264(
        args, output, settings, duration=duration, checkpoint=checkpoint,
        log_prefix=log_prefix, cwd=stage_dir if use_cwd else None,
    )
    return encoder_name, duration


def _concat_batch_outputs(
    batch_outputs: list[tuple[Path, float]],
    output: Path,
    settings: Settings,
    *,
    checkpoint=None,
    log_prefix: Path | None = None,
) -> None:
    stage_dir = output.parent
    concat_list = stage_dir / "batch-concat.txt"
    lines = ["ffconcat version 1.0"] + [f"file '{path.name}'" for path, _dur in batch_outputs]
    concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
    concat_log = log_prefix.with_name(f"{log_prefix.name}-batch-concat.log") if log_prefix else None
    output.unlink(missing_ok=True)
    processing.run_process([
        settings.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", concat_list.name,
        "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(output),
    ], checkpoint=checkpoint, log_path=concat_log, cwd=stage_dir)
    if not output.is_file() or output.stat().st_size <= 0:
        raise processing.MediaError("分批合并输出文件为空")
    processing.probe(output, settings)


def cut_product_clip(sources: list[tuple[Path, dict]], output: Path, settings: Settings,
                     checkpoint=None, progress=None, log_prefix: Path | None = None):
    threads = cpu_threads()
    prepared: list[tuple[list[Path], Path, dict]] = []
    try:
        groups, signatures = _group_contiguous_ts_sources(sources, settings, checkpoint=checkpoint)
        concat_index = 0
        remux_index = 0
        processed_sources = 0
        for group in groups:
            if checkpoint:
                checkpoint()
            if len(group) > 1:
                originals = [orig for orig, _piece in group]
                merged_start = float(group[0][1]["clip_start"])
                merged_length = sum(float(piece["clip_end"]) - float(piece["clip_start"]) for _orig, piece in group)
                merged_piece = {"clip_start": merged_start, "clip_end": merged_start + merged_length}
                seekable = output.parent / f"source-{remux_index:04d}.mkv"
                concat_list = output.parent / f"concat-{concat_index:04d}.txt"
                concat_log = (log_prefix.with_name(f"{log_prefix.name}-concat-{concat_index:04d}.log")
                              if log_prefix else None)
                concat_index += 1
                try:
                    _concat_ts_group_to_mkv(
                        group, signatures, seekable, concat_list, settings,
                        checkpoint=checkpoint, log_path=concat_log,
                    )
                except processing.MediaError as exc:
                    seekable.unlink(missing_ok=True)
                    concat_list.unlink(missing_ok=True)
                    logger.warning(
                        "Contiguous TS concat remux failed (%s); falling back to per-segment remux for %s",
                        exc,
                        "+".join(orig.name for orig in originals),
                    )
                else:
                    prepared.append((originals, seekable, merged_piece))
                    remux_index += 1
                    processed_sources += len(group)
                    if progress:
                        progress(.1 * processed_sources / len(sources))
                    continue

            for original, piece in group:
                if checkpoint:
                    checkpoint()
                source = original
                prepared.append(([original], source, piece))
                if source.suffix.lower() == ".ts":
                    # MPEG-TS seeks can land after the preceding keyframe and silently
                    # drop a whole selected video interval. Build a seekable index by
                    # copying packets, never by transcoding the full recording block.
                    seekable = output.parent / f"source-{remux_index:04d}.mkv"
                    remux_log = (log_prefix.with_name(f"{log_prefix.name}-remux-{remux_index:04d}.log")
                                 if log_prefix else None)
                    _remux_ts_to_mkv(source, seekable, settings, checkpoint=checkpoint, log_path=remux_log)
                    source = seekable
                    prepared[-1] = ([original], source, piece)
                    remux_index += 1
                processed_sources += 1
                if progress:
                    progress(.1 * processed_sources / len(sources))

        total_duration = sum(float(piece["clip_end"]) - float(piece["clip_start"]) for _o, _s, piece in prepared)
        logger.info(
            "Cutting product clip (%d source(s), %d input(s), total=%.2fs): %s",
            len(sources),
            len(prepared),
            total_duration,
            ", ".join(
                f"{orig.name}[{piece['clip_start']:.2f}s..{piece['clip_end']:.2f}s]"
                for orig, piece in sources
            ),
        )

        batches = _split_batches(prepared, output.parent, settings, output) if len(prepared) > 1 else [prepared]
        if len(batches) == 1:
            _encode_prepared_entries(
                prepared, output, settings, threads=threads,
                script_name="filter-final.txt", checkpoint=checkpoint, log_prefix=log_prefix,
            )
            return

        # Large multi-input fallback: encode normalized batches within Windows command
        # limits, then losslessly stream-copy concat them into the single staged output.
        first_info = processing.probe(prepared[0][1], settings)
        shared_canvas = (first_info["width"] // 2 * 2, first_info["height"] // 2 * 2)
        batch_outputs: list[tuple[Path, float]] = []
        batch_encoders: list[str] = []
        for batch_index, batch in enumerate(batches):
            if checkpoint:
                checkpoint()
            batch_out = output.parent / f"batch-{batch_index:04d}.mp4"
            batch_log = (log_prefix.with_name(f"{log_prefix.name}-batch-{batch_index:04d}")
                         if log_prefix else None)
            encoder_name, batch_dur = _encode_prepared_entries(
                batch, batch_out, settings, threads=threads,
                canvas=shared_canvas, force_normalize=True,
                script_name=f"filter-batch-{batch_index:04d}.txt",
                checkpoint=checkpoint, log_prefix=batch_log,
            )
            batch_outputs.append((batch_out, batch_dur))
            batch_encoders.append(encoder_name)
            if progress:
                progress(.1 + .85 * (batch_index + 1) / len(batches))

        if len(set(batch_encoders)) == 1:
            try:
                _concat_batch_outputs(
                    batch_outputs, output, settings, checkpoint=checkpoint, log_prefix=log_prefix
                )
                return
            except processing.MediaError as exc:
                output.unlink(missing_ok=True)
                logger.warning("Lossless batch concat failed (%s); re-encoding %d batches together",
                               exc, len(batch_outputs))

        final_entries = [
            ([batch_path], batch_path, {"clip_start": 0.0, "clip_end": batch_dur})
            for batch_path, batch_dur in batch_outputs
        ]
        _encode_prepared_entries(
            final_entries, output, settings, threads=threads,
            canvas=shared_canvas, script_name="filter-batch-final.txt",
            checkpoint=checkpoint, log_prefix=log_prefix,
        )
    except processing.MediaError as exc:
        _log_cut_failure_diagnostics(prepared, settings, exc)
        raise
