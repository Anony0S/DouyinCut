"""Local 0-Token video feature pre-screening and agent visual inspection sheets.

Uses only the bundled FFmpeg binary and Python standard library:
- `scan_video_features`: fast low-fps `scdet` + `signalstats` pass cached to JSON,
  extracting high-motion peaks, silent-action bursts outside ASR speech, and luma quality.
- `render_contact_sheet`: 4x4 timestamped overview grid JPG for low-token browsing.
- `render_action_strip`: 3-4 fps high-detail timestamped action strip JPG for close checks.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from statistics import median
from uuid import uuid4

from ..media.processing import run_process
from .media import drawtext_font, fingerprint

_PTS_TIME_RE = re.compile(r"pts_time:([-+]?\d+(?:\.\d+)?)")
_VISION_CACHE_VERSION = "vision-v1"
_ACTION_STRIP_MAX_WINDOW_MS = 4000


def _source_seek_args(asset, start_ms: int, end_ms: int) -> list[str]:
    origin_us = asset.audio_start_us if asset.has_audio else asset.video_start_us
    pts_us = max(0, origin_us + start_ms * 1000)
    dur_s = max(0.05, (end_ms - start_ms) / 1000.0)
    return ["-seek_timestamp", "1", "-ss", f"{pts_us / 1e6:.6f}", "-t", f"{dur_s:.3f}"]


def _timestamp_drawtext(start_ms: int, fontsize: int) -> str:
    font = drawtext_font()
    offset_s = start_ms / 1000.0
    label = (
        f"%{{eif\\:floor(t+{offset_s:.3f})\\:d}}."
        f"%{{eif\\:mod(floor((t+{offset_s:.3f})*10),10)\\:d}}s "
        f"(%{{eif\\:round((t+{offset_s:.3f})*1000)\\:d}}ms)"
    )
    return (
        f"drawtext={font}:text='{label}':fontsize={fontsize}:fontcolor=white:"
        f"box=1:boxcolor=black@0.65:boxborderw=4:x=8:y=8"
    )


def _parse_metadata_samples(output: str, start_ms: int, end_ms: int) -> list[dict]:
    samples: list[dict] = []
    current: dict | None = None
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("frame:"):
            if current is not None:
                samples.append(current)
            m = _PTS_TIME_RE.search(line)
            pts_s = float(m.group(1)) if m else 0.0
            t_ms = min(end_ms, max(start_ms, start_ms + round(pts_s * 1000)))
            current = {"t_ms": t_ms, "score": 0.0, "luma": 128.0}
        elif current is not None:
            if line.startswith("lavfi.scd.score="):
                try:
                    current["score"] = round(float(line.split("=", 1)[1]), 2)
                except ValueError:
                    pass
            elif line.startswith("lavfi.signalstats.YAVG="):
                try:
                    current["luma"] = round(float(line.split("=", 1)[1]), 2)
                except ValueError:
                    pass
    if current is not None:
        samples.append(current)
    return samples


def _normalize_speech_intervals(speech_lines, start_ms: int, end_ms: int) -> list[tuple[int, int]]:
    raw_intervals: list[tuple[int, int]] = []
    for row in speech_lines or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        # Accept both [start_ms, end_ms, text] and [idx, start_ms, end_ms, text]
        if len(row) >= 4 and isinstance(row[0], int) and isinstance(row[1], int) and isinstance(row[2], int):
            a, b = int(row[1]), int(row[2])
        else:
            a, b = int(row[0]), int(row[1])
        a = max(start_ms, a)
        b = min(end_ms, b)
        if b > a:
            raw_intervals.append((a, b))
    if not raw_intervals:
        return []
    raw_intervals.sort()
    merged = [raw_intervals[0]]
    for a, b in raw_intervals[1:]:
        prev_a, prev_b = merged[-1]
        if a <= prev_b:
            merged[-1] = (prev_a, max(prev_b, b))
        else:
            merged.append((a, b))
    return merged


def _speech_gaps(speech_lines, start_ms: int, end_ms: int, min_gap_ms: int = 600) -> list[tuple[int, int]]:
    merged = _normalize_speech_intervals(speech_lines, start_ms, end_ms)
    gaps: list[tuple[int, int]] = []
    cursor = start_ms
    for a, b in merged:
        if a - cursor >= min_gap_ms:
            gaps.append((cursor, a))
        cursor = max(cursor, b)
    if end_ms - cursor >= min_gap_ms:
        gaps.append((cursor, end_ms))
    return gaps


def _luma_ranges(samples: list[dict], predicate, step_ms: int) -> list[dict]:
    ranges: list[dict] = []
    group: list[dict] = []

    def flush():
        if not group:
            return
        avg_luma = round(sum(s["luma"] for s in group) / len(group), 1)
        ranges.append({
            "start_ms": int(group[0]["t_ms"]),
            "end_ms": int(group[-1]["t_ms"] + step_ms),
            "luma": avg_luma,
        })
        group.clear()

    for sample in samples:
        if predicate(sample["luma"]):
            if group and sample["t_ms"] - group[-1]["t_ms"] > step_ms * 2:
                flush()
            group.append(sample)
        else:
            flush()
    flush()
    return ranges[:8]


def _summarize_features(samples: list[dict], start_ms: int, end_ms: int, speech_lines, fps: float) -> dict:
    if not samples:
        return {
            "visual_peaks": [],
            "silent_actions": [],
            "quality_summary": {
                "avg_luma": None,
                "min_luma": None,
                "max_luma": None,
                "dark_ranges": [],
                "overexposed_ranges": [],
                "notes": "未采集到有效画面特征",
            },
            "fps": fps,
            "frame_count": 0,
        }

    step_ms = max(250, round(1000.0 / max(fps, 0.5)))
    non_first = [s["score"] for s in samples[1:]] or [samples[0]["score"]]
    med_score = median(non_first) if non_first else 0.0
    # Adaptive threshold: catches sharp motion bursts against quiet clips while
    # avoiding noise when the camera is continuously moving.
    peak_threshold = max(3.5, med_score * 1.45) if med_score < 6.0 else max(8.0, med_score * 1.25)

    candidates = [s for s in samples[1:] if s["score"] >= peak_threshold]
    candidates.sort(key=lambda s: s["score"], reverse=True)
    peaks: list[dict] = []
    for item in candidates:
        if all(abs(item["t_ms"] - p["t_ms"]) >= 800 for p in peaks):
            peaks.append({"t_ms": int(item["t_ms"]), "score": item["score"], "luma": item["luma"]})
            if len(peaks) >= 16:
                break
    peaks.sort(key=lambda p: p["t_ms"])

    gaps = _speech_gaps(speech_lines, start_ms, end_ms, min_gap_ms=600)
    silent_actions: list[dict] = []
    action_threshold = max(3.5, med_score * 1.35)
    for g_start, g_end in gaps:
        active = [
            s for s in samples
            if g_start <= s["t_ms"] <= g_end and s["score"] >= action_threshold
        ]
        if not active:
            continue
        bursts: list[list[dict]] = []
        for s in active:
            if bursts and s["t_ms"] - bursts[-1][-1]["t_ms"] <= max(1500, step_ms * 3):
                bursts[-1].append(s)
            else:
                bursts.append([s])
        for burst in bursts:
            peak = max(burst, key=lambda x: x["score"])
            seg_start = max(g_start, burst[0]["t_ms"] - 300)
            seg_end = min(g_end, burst[-1]["t_ms"] + 500)
            if seg_end - seg_start < 400:
                seg_start = max(g_start, peak["t_ms"] - 300)
                seg_end = min(g_end, seg_start + 600)
            avg_luma = round(sum(x["luma"] for x in burst) / len(burst), 1)
            hint = "无声高动作区间（可能含转身/走秀/拉链/细节特写，建议用看片工具核查）"
            if avg_luma < 45:
                hint += "，画面偏暗"
            elif avg_luma > 220:
                hint += "，画面偏亮"
            silent_actions.append({
                "start_ms": int(seg_start),
                "end_ms": int(seg_end),
                "peak_ms": int(peak["t_ms"]),
                "score": round(float(peak["score"]), 2),
                "luma": avg_luma,
                "hint": hint,
            })

    silent_actions.sort(key=lambda item: item["score"], reverse=True)
    silent_actions = silent_actions[:12]
    silent_actions.sort(key=lambda item: item["start_ms"])

    lumas = [s["luma"] for s in samples]
    avg_luma = round(sum(lumas) / len(lumas), 1)
    min_luma = round(min(lumas), 1)
    max_luma = round(max(lumas), 1)
    dark_ranges = _luma_ranges(samples, lambda y: y < 45.0, step_ms)
    overexposed_ranges = _luma_ranges(samples, lambda y: y > 220.0, step_ms)
    notes_parts = [f"平均亮度 {avg_luma}"]
    if dark_ranges:
        notes_parts.append(f"存在 {len(dark_ranges)} 处偏暗区间")
    if overexposed_ranges:
        notes_parts.append(f"存在 {len(overexposed_ranges)} 处过曝区间")
    if not dark_ranges and not overexposed_ranges:
        notes_parts.append("整体亮度正常")

    return {
        "visual_peaks": peaks,
        "silent_actions": silent_actions,
        "quality_summary": {
            "avg_luma": avg_luma,
            "min_luma": min_luma,
            "max_luma": max_luma,
            "dark_ranges": dark_ranges,
            "overexposed_ranges": overexposed_ranges,
            "notes": "，".join(notes_parts),
        },
        "fps": fps,
        "frame_count": len(samples),
    }


def scan_video_features(asset, settings, start_ms: int, end_ms: int, speech_lines, checkpoint, cache_dir) -> dict:
    """Run a fast low-fps local FFmpeg scdet+signalstats scan and detect silent actions."""
    start_ms = int(start_ms)
    end_ms = int(end_ms)
    if end_ms <= start_ms:
        raise ValueError("视频特征扫描区间无效")
    cache_root = Path(cache_dir)
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_key = fingerprint([asset.sha256, start_ms, end_ms, _VISION_CACHE_VERSION])
    cache_file = cache_root / f"vision-{cache_key}.json"

    samples: list[dict] | None = None
    fps: float | None = None
    if cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and isinstance(cached.get("samples"), list):
                samples = cached["samples"]
                fps = float(cached.get("fps") or 1.5)
        except (OSError, ValueError, TypeError):
            samples = None

    if samples is None:
        dur_s = (end_ms - start_ms) / 1000.0
        fps = 2.0 if dur_s <= 90 else (1.5 if dur_s <= 300 else 1.0)
        if checkpoint:
            checkpoint()
        vf = f"setpts=PTS-STARTPTS,fps={fps:g},scale=320:-2,scdet=t=100,signalstats,metadata=mode=print:file=-"
        output = run_process(
            [
                settings.ffmpeg, "-v", "error", "-nostdin",
                *_source_seek_args(asset, start_ms, end_ms),
                "-i", str(asset.path),
                "-an", "-sn", "-dn",
                "-vf", vf,
                "-f", "null", "-",
            ],
            checkpoint,
        )
        samples = _parse_metadata_samples(output, start_ms, end_ms)
        tmp = cache_root / f"{uuid4().hex}.json"
        payload = {
            "version": _VISION_CACHE_VERSION,
            "sha256": asset.sha256,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "fps": fps,
            "samples": samples,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, cache_file)

    return _summarize_features(samples, start_ms, end_ms, speech_lines, fps or 1.5)


def render_contact_sheet(
    asset,
    settings,
    start_ms: int,
    end_ms: int,
    output_path,
    checkpoint,
    cols: int = 4,
    rows: int = 4,
) -> Path:
    """Render a low-token cols x rows contact sheet JPG with millisecond timestamps."""
    start_ms = int(start_ms)
    end_ms = int(end_ms)
    cols = max(1, min(6, int(cols)))
    rows = max(1, min(6, int(rows)))
    if end_ms <= start_ms:
        raise ValueError("网格拼图区间无效")
    out = Path(output_path)
    if out.is_file() and out.stat().st_size > 0:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    if checkpoint:
        checkpoint()

    total_slots = cols * rows
    dur_s = max(0.1, (end_ms - start_ms) / 1000.0)
    sample_fps = max(0.05, total_slots / dur_s)
    vf = (
        f"setpts=PTS-STARTPTS,fps={sample_fps:.6f},"
        f"scale=270:360:force_original_aspect_ratio=decrease,"
        f"{_timestamp_drawtext(start_ms, fontsize=16)},"
        f"tile={cols}x{rows}:padding=4:margin=4:color=black"
    )
    tmp = out.parent / f"{uuid4().hex}.jpg"
    try:
        run_process(
            [
                settings.ffmpeg, "-v", "error", "-nostdin", "-y",
                *_source_seek_args(asset, start_ms, end_ms),
                "-i", str(asset.path),
                "-an", "-sn", "-dn",
                "-vf", vf,
                "-frames:v", "1", "-q:v", "3", str(tmp),
            ],
            checkpoint,
        )
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise ValueError("网格拼图生成失败，范围内没有可解码画面")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


def render_action_strip(
    asset,
    settings,
    start_ms: int,
    end_ms: int,
    output_path,
    checkpoint,
    fps: float = 3.5,
    max_frames: int = 12,
) -> Path:
    """Render a high-detail 3-4 fps timestamped action strip JPG for a short interval (<= 4000ms)."""
    start_ms = int(start_ms)
    end_ms = int(end_ms)
    if end_ms <= start_ms:
        raise ValueError("动作条区间无效")
    eff_end = min(end_ms, start_ms + _ACTION_STRIP_MAX_WINDOW_MS)
    fps = max(1.0, min(6.0, float(fps)))
    max_frames = max(1, min(20, int(max_frames)))
    out = Path(output_path)
    if out.is_file() and out.stat().st_size > 0:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    if checkpoint:
        checkpoint()

    dur_s = max(0.1, (eff_end - start_ms) / 1000.0)
    if dur_s * fps > max_frames:
        fps = max_frames / dur_s
    est_frames = max(1, min(max_frames, math.ceil(dur_s * fps)))
    cols = min(4, est_frames)
    rows = max(1, math.ceil(est_frames / cols))
    vf = (
        f"setpts=PTS-STARTPTS,fps={fps:.6f},"
        f"scale=360:480:force_original_aspect_ratio=decrease,"
        f"{_timestamp_drawtext(start_ms, fontsize=20)},"
        f"tile={cols}x{rows}:padding=4:margin=4:color=black"
    )
    tmp = out.parent / f"{uuid4().hex}.jpg"
    try:
        run_process(
            [
                settings.ffmpeg, "-v", "error", "-nostdin", "-y",
                *_source_seek_args(asset, start_ms, eff_end),
                "-i", str(asset.path),
                "-an", "-sn", "-dn",
                "-vf", vf,
                "-frames:v", "1", "-q:v", "2", str(tmp),
            ],
            checkpoint,
        )
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise ValueError("连续动作条生成失败，范围内没有可解码画面")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
