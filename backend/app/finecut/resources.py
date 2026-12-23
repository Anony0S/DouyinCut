"""Creative resource engine for Finecut v2: CJK fonts, warm chord beds, SFX, and safe music library scanning."""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import re
import struct
import wave
from pathlib import Path

from ..media.processing import MediaError, run_process

SAMPLE_RATE = 48000

_WINDOWS_CJK_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("msyh.ttc", "Microsoft YaHei"),
    ("msyhbd.ttc", "Microsoft YaHei Bold"),
    ("simhei.ttf", "SimHei"),
    ("simsun.ttc", "SimSun"),
)

_POSIX_CJK_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "Noto Sans CJK SC"),
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", "Noto Sans CJK SC"),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "WenQuanYi Zen Hei"),
    ("/System/Library/Fonts/PingFang.ttc", "PingFang SC"),
    ("/System/Library/Fonts/STHeiti Medium.ttc", "STHeiti"),
)

MUSIC_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg"})
MAX_SCAN_DEPTH = 2
MAX_LIBRARY_TRACKS = 200
_TRACK_ID_RE = re.compile(r"^lib_[0-9a-f]{12}$")

_CMAP_CACHE: dict[tuple[str, int, int], list[tuple[int, int]] | None] = {}


# ---------------------------------------------------------------------------
# 1. CJK Font Detection & Lightweight TrueType/TTC Glyph Precheck
# ---------------------------------------------------------------------------

def check_cjk_font() -> tuple[Path, str]:
    """Detect an installed CJK font and return (font_path, font_family)."""
    if os.name == "nt":
        fonts_dir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
        for filename, family in _WINDOWS_CJK_CANDIDATES:
            candidate = fonts_dir / filename
            if candidate.is_file() and "'" not in str(candidate):
                return candidate, family
        raise ValueError("未找到可用中文字体，请安装微软雅黑、黑体或宋体后重试")

    for raw_path, family in _POSIX_CJK_CANDIDATES:
        candidate = Path(raw_path)
        if candidate.is_file() and "'" not in str(candidate):
            return candidate, family
    raise ValueError("未找到可用中文字体，请安装 Noto Sans CJK、苹方或微软雅黑后重试")


def drawtext_font_spec() -> str:
    """Return FFmpeg drawtext font option string for the detected CJK font."""
    if os.name == "nt":
        font_path, _ = check_cjk_font()
        escaped = font_path.as_posix().replace(":", r"\:")
        return f"fontfile='{escaped}'"
    try:
        font_path, _ = check_cjk_font()
        escaped = font_path.as_posix().replace(":", r"\:")
        return f"fontfile='{escaped}'"
    except ValueError:
        return "font='Microsoft YaHei'"


def ass_font_info() -> tuple[Path, str]:
    """Return (fonts_dir_path, primary_font_name) for libass rendering."""
    font_path, font_family = check_cjk_font()
    return font_path.parent, font_family


def _is_unrenderable_codepoint(cp: int) -> bool:
    if cp < 0x20 or cp == 0x7F or 0x80 <= cp <= 0x9F:
        return True
    if 0xD800 <= cp <= 0xDFFF or cp == 0xFFFD:
        return True
    if 0xE000 <= cp <= 0xF8FF or 0xF0000 <= cp <= 0xFFFFD or 0x100000 <= cp <= 0x10FFFD:
        return True
    return False


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges.sort()
    merged: list[tuple[int, int]] = [ranges[0]]
    for start, end in ranges[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _parse_cmap_format4(data: bytes, offset: int) -> list[tuple[int, int]]:
    if offset + 14 > len(data):
        return []
    _, length, _, seg_count_x2 = struct.unpack_from(">HHHH", data, offset)
    seg_count = seg_count_x2 // 2
    end_off = offset + 14
    start_off = end_off + seg_count_x2 + 2
    delta_off = start_off + seg_count_x2
    range_off = delta_off + seg_count_x2
    if range_off + seg_count_x2 > len(data) or offset + length > len(data):
        return []

    ranges: list[tuple[int, int]] = []
    for i in range(seg_count):
        end_code = struct.unpack_from(">H", data, end_off + 2 * i)[0]
        start_code = struct.unpack_from(">H", data, start_off + 2 * i)[0]
        if start_code == 0xFFFF and end_code == 0xFFFF:
            break
        id_delta = struct.unpack_from(">h", data, delta_off + 2 * i)[0]
        id_range_offset = struct.unpack_from(">H", data, range_off + 2 * i)[0]
        if id_range_offset == 0:
            # Every codepoint in [start_code, end_code] maps to (c + id_delta) & 0xFFFF.
            zero_cp = (-id_delta) & 0xFFFF
            if start_code <= zero_cp <= end_code:
                if start_code < zero_cp:
                    ranges.append((start_code, zero_cp - 1))
                if zero_cp < end_code:
                    ranges.append((zero_cp + 1, end_code))
            else:
                ranges.append((start_code, end_code))
        else:
            run_start: int | None = None
            base_pos = range_off + 2 * i + id_range_offset
            for cp in range(start_code, end_code + 1):
                glyph_pos = base_pos + 2 * (cp - start_code)
                if glyph_pos + 2 > len(data):
                    break
                gid = struct.unpack_from(">H", data, glyph_pos)[0]
                if gid != 0:
                    gid = (gid + id_delta) & 0xFFFF
                if gid != 0:
                    if run_start is None:
                        run_start = cp
                elif run_start is not None:
                    ranges.append((run_start, cp - 1))
                    run_start = None
            if run_start is not None:
                ranges.append((run_start, end_code))
    return _merge_ranges(ranges)


def _parse_cmap_format12(data: bytes, offset: int) -> list[tuple[int, int]]:
    if offset + 16 > len(data):
        return []
    num_groups = struct.unpack_from(">I", data, offset + 12)[0]
    pos = offset + 16
    if pos + num_groups * 12 > len(data):
        return []
    ranges: list[tuple[int, int]] = []
    for _ in range(num_groups):
        start_cp, end_cp, start_gid = struct.unpack_from(">III", data, pos)
        pos += 12
        if start_gid == 0 and start_cp == end_cp:
            continue
        if start_gid == 0:
            start_cp += 1
        if start_cp <= end_cp:
            ranges.append((start_cp, end_cp))
    return _merge_ranges(ranges)


def _load_font_cmap_ranges(font_path: Path) -> list[tuple[int, int]] | None:
    try:
        st = font_path.stat()
    except OSError:
        return None
    cache_key = (str(font_path), st.st_mtime_ns, st.st_size)
    if cache_key in _CMAP_CACHE:
        return _CMAP_CACHE[cache_key]

    if st.st_size < 16:
        _CMAP_CACHE[cache_key] = None
        return None

    try:
        with font_path.open("rb") as f:
            head = f.read(16)
            if len(head) < 12:
                _CMAP_CACHE[cache_key] = None
                return None
            if head[:4] == b"ttcf":
                num_fonts = struct.unpack_from(">I", head, 8)[0]
                if num_fonts < 1:
                    _CMAP_CACHE[cache_key] = None
                    return None
                font_offset = struct.unpack(">I", head[12:16])[0]
            else:
                font_offset = 0

            f.seek(font_offset)
            sfnt = f.read(12)
            if len(sfnt) < 12:
                _CMAP_CACHE[cache_key] = None
                return None
            sfnt_tag = sfnt[:4]
            if sfnt_tag not in (b"\x00\x01\x00\x00", b"true", b"OTTO"):
                _CMAP_CACHE[cache_key] = None
                return None
            num_tables = struct.unpack_from(">H", sfnt, 4)[0]
            dir_bytes = f.read(num_tables * 16)
            if len(dir_bytes) < num_tables * 16:
                _CMAP_CACHE[cache_key] = None
                return None

            cmap_offset = cmap_length = 0
            for idx in range(num_tables):
                rec_off = idx * 16
                if dir_bytes[rec_off:rec_off + 4] == b"cmap":
                    cmap_offset, cmap_length = struct.unpack_from(">II", dir_bytes, rec_off + 8)
                    break
            if not cmap_offset or cmap_length < 12:
                _CMAP_CACHE[cache_key] = None
                return None

            f.seek(cmap_offset)
            cmap_data = f.read(cmap_length)
            if len(cmap_data) < 4:
                _CMAP_CACHE[cache_key] = None
                return None

            num_subtables = struct.unpack_from(">H", cmap_data, 2)[0]
            subtables: list[tuple[int, int, int]] = []
            for idx in range(num_subtables):
                rec = 4 + idx * 8
                if rec + 8 > len(cmap_data):
                    break
                platform_id, encoding_id, sub_offset = struct.unpack_from(">HHI", cmap_data, rec)
                subtables.append((platform_id, encoding_id, sub_offset))

            # Prefer UCS-4 Unicode (3/10, 0/4) then BMP Unicode (3/1, 0/3).
            priority = ((3, 10), (0, 4), (3, 1), (0, 3))
            chosen_ranges: list[tuple[int, int]] | None = None
            for plat, enc in priority:
                for p, e, sub_off in subtables:
                    if (p, e) != (plat, enc) or sub_off + 2 > len(cmap_data):
                        continue
                    fmt = struct.unpack_from(">H", cmap_data, sub_off)[0]
                    if fmt == 12:
                        parsed = _parse_cmap_format12(cmap_data, sub_off)
                    elif fmt == 4:
                        parsed = _parse_cmap_format4(cmap_data, sub_off)
                    else:
                        parsed = []
                    if parsed:
                        chosen_ranges = parsed
                        break
                if chosen_ranges is not None:
                    break

            _CMAP_CACHE[cache_key] = chosen_ranges
            return chosen_ranges
    except (OSError, struct.error):
        _CMAP_CACHE[cache_key] = None
        return None


def _in_ranges(cp: int, ranges: list[tuple[int, int]]) -> bool:
    lo, hi = 0, len(ranges) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        s, e = ranges[mid]
        if cp < s:
            hi = mid - 1
        elif cp > e:
            lo = mid + 1
        else:
            return True
    return False


def check_font_glyphs(text: str, font_path: Path | None = None) -> list[str]:
    """Return unique characters in `text` that may be missing or unrenderable in the target font."""
    if not text:
        return []
    if font_path is None:
        try:
            font_path, _ = check_cjk_font()
        except ValueError:
            font_path = None
    ranges = _load_font_cmap_ranges(font_path) if font_path is not None else None

    missing: list[str] = []
    seen: set[str] = set()
    for ch in text:
        if ch in seen:
            continue
        if ch in (" ", "\t", "\n", "\r"):
            continue
        cp = ord(ch)
        if _is_unrenderable_codepoint(cp) or (ranges is not None and not _in_ranges(cp, ranges)):
            seen.add(ch)
            missing.append(ch)
    return missing


# ---------------------------------------------------------------------------
# 2. Warm Polyphonic Chord Bed & SFX Synthesis (48kHz Stereo 16-bit WAV)
# ---------------------------------------------------------------------------

_TABLE_SIZE = 4096
_SIN_TABLE = [math.sin(2.0 * math.pi * i / _TABLE_SIZE) for i in range(_TABLE_SIZE)]


def _midi_hz(note: int) -> float:
    return 440.0 * (2.0 ** ((note - 69) / 12.0))


def _mix_warm_voice(
    left: list[float],
    right: list[float],
    start_idx: int,
    length: int,
    freq: float,
    amp: float,
    pan: float,
    rate: int,
    *,
    attack_s: float = 0.025,
    decay_rate: float = 1.6,
    release_s: float = 0.14,
    h2: float = 0.18,
    h3: float = 0.04,
    vibrato_hz: float = 0.0,
    vibrato_depth: float = 0.0,
) -> None:
    """Mix one warm band-limited electric-piano / pad voice with circular wrap for seamless loops."""
    total = len(left)
    if total == 0 or length <= 0 or amp <= 0.0:
        return
    # Equal-power stereo panning (-1 = left, +1 = right).
    angle = (max(-1.0, min(1.0, pan)) + 1.0) * (math.pi * 0.25)
    g_l = amp * math.cos(angle)
    g_r = amp * math.sin(angle)

    atk_n = max(1, int(attack_s * rate))
    rel_n = max(1, min(length // 2, int(release_s * rate)))
    rel_start = length - rel_n

    sin_tbl = _SIN_TABLE
    t_mask = _TABLE_SIZE - 1
    phase_inc = freq * _TABLE_SIZE / rate
    phase = 0.0
    vib_inc = vibrato_hz * _TABLE_SIZE / rate if vibrato_hz > 0.0 else 0.0
    vib_phase = 0.0
    inv_rate = 1.0 / rate
    exp_step = math.exp(-decay_rate * inv_rate)
    h2_step = math.exp(-decay_rate * 2.2 * inv_rate)
    h3_step = math.exp(-decay_rate * 3.8 * inv_rate)
    env_decay = 1.0
    h2_env = h2
    h3_env = h3

    for j in range(length):
        if j < atk_n:
            a = j / atk_n
            # Smooth raised-cosine attack to eliminate clicks.
            env = 0.5 * (1.0 - math.cos(math.pi * a)) * env_decay
        elif j >= rel_start:
            r = (length - j) / rel_n
            env = 0.5 * (1.0 - math.cos(math.pi * r)) * env_decay
        else:
            env = env_decay

        if vib_inc:
            mod = 1.0 + vibrato_depth * sin_tbl[int(vib_phase) & t_mask]
            vib_phase += vib_inc
            env *= mod

        p1 = int(phase) & t_mask
        s = sin_tbl[p1]
        if h2_env > 0.002:
            s += h2_env * sin_tbl[(p1 << 1) & t_mask]
        if h3_env > 0.002:
            s += h3_env * sin_tbl[(p1 * 3) & t_mask]

        val = s * env
        idx = (start_idx + j) % total
        left[idx] += val * g_l
        right[idx] += val * g_r

        phase += phase_inc
        env_decay *= exp_step
        h2_env *= h2_step
        h3_env *= h3_step


def _write_stereo_wav_48k(left_24k: list[float], right_24k: list[float], output: Path) -> Path:
    """Linearly upsample warm band-limited 24kHz stereo float buffers to 48kHz 16-bit stereo WAV."""
    n24 = len(left_24k)
    if n24 == 0:
        raise ValueError("音频时长过短")

    # Gentle soft-clipping & loudness calibration (~0.62 peak, warm and headroom-safe).
    peak = 1e-6
    for i in range(n24):
        al = abs(left_24k[i])
        ar = abs(right_24k[i])
        if al > peak:
            peak = al
        if ar > peak:
            peak = ar
    scale = 0.62 / peak if peak > 0.62 else 1.0

    pcm = array.array("h")
    # Pre-allocate target capacity via list comprehension -> array.
    out_samples = [0] * (n24 * 4)
    w = 0
    for i in range(n24):
        l0 = math.tanh(left_24k[i] * scale) * 28000.0
        r0 = math.tanh(right_24k[i] * scale) * 28000.0
        nxt = (i + 1) % n24
        l1 = math.tanh(left_24k[nxt] * scale) * 28000.0
        r1 = math.tanh(right_24k[nxt] * scale) * 28000.0

        out_samples[w] = int(l0)
        out_samples[w + 1] = int(r0)
        out_samples[w + 2] = int(0.5 * (l0 + l1))
        out_samples[w + 3] = int(0.5 * (r0 + r1))
        w += 4
    pcm.fromlist(out_samples)

    output.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output), "wb") as wf:
        wf.setparams((2, 2, SAMPLE_RATE, 0, "NONE", ""))
        wf.writeframes(pcm.tobytes())
    return output


def synthesize_warm_bed(style: str, output: Path, duration_s: float = 12.0) -> Path:
    """Synthesize a seamless 48kHz stereo warm polyphonic chord bed (Cmaj9 -> Am9 -> Fmaj7 -> G6).

    Pure standard-library implementation with soft Rhodes/pad harmonics, stereo spread,
    smooth envelopes, and circular tail wrapping for click-free looping.
    """
    if style not in ("pulse", "breeze"):
        raise ValueError(f"不支持的内置配乐风格：{style}")
    duration_s = max(2.0, float(duration_s))

    # Synthesize at 24kHz (band-limited harmonics stay below 3.5kHz) then upsample cleanly to 48kHz.
    work_rate = SAMPLE_RATE // 2
    total_samples = max(work_rate, int(round(duration_s * work_rate)))
    left = [0.0] * total_samples
    right = [0.0] * total_samples

    # Cmaj9 -> Am9 -> Fmaj7 -> G6 (warm modern fashion / lifestyle voicing)
    progression: list[tuple[int, tuple[int, ...], tuple[int, ...]]] = [
        (48, (52, 55, 59, 62), (67, 71, 74)),  # Cmaj9
        (45, (52, 55, 59, 60), (64, 67, 71)),  # Am9
        (41, (53, 57, 60, 64), (67, 69, 72)),  # Fmaj7
        (43, (50, 55, 59, 64), (67, 71, 74)),  # G6
    ]
    bar_samples = total_samples // len(progression)
    pans = (-0.42, -0.14, 0.16, 0.44)

    for bar_idx, (bass_note, chord_notes, sparkle_notes) in enumerate(progression):
        bar_start = bar_idx * bar_samples
        bar_dur = bar_samples if bar_idx < len(progression) - 1 else (total_samples - bar_start)

        if style == "pulse":
            # Warm fashion/live-commerce groove: gentle syncopated Rhodes comping + warm root + lush pad.
            # 1) Soft warm sub-pad bed across the full bar.
            _mix_warm_voice(
                left, right, bar_start, int(bar_dur * 1.06),
                _midi_hz(bass_note), 0.24, 0.0, work_rate,
                attack_s=0.06, decay_rate=0.45, release_s=0.22, h2=0.14, h3=0.02,
            )
            # Subtle rhythmic bass re-articulation on beat 3 (halfway through bar).
            _mix_warm_voice(
                left, right, bar_start + bar_dur // 2, int(bar_dur * 0.56),
                _midi_hz(bass_note), 0.17, 0.0, work_rate,
                attack_s=0.025, decay_rate=0.95, release_s=0.14, h2=0.16, h3=0.02,
            )
            # 2) Syncopated warm electric-piano chord stabs (beats 1, 2.5, 4).
            hits = ((0.0, 0.44, 0.14), (0.375, 0.36, 0.105), (0.75, 0.32, 0.095))
            for frac, dur_frac, base_amp in hits:
                hit_start = bar_start + int(bar_dur * frac)
                hit_len = int(bar_dur * dur_frac)
                for n_idx, note in enumerate(chord_notes):
                    strum_shift = int(n_idx * 0.011 * work_rate)
                    _mix_warm_voice(
                        left, right, hit_start + strum_shift, hit_len,
                        _midi_hz(note), base_amp, pans[n_idx % len(pans)], work_rate,
                        attack_s=0.016, decay_rate=1.85, release_s=0.12, h2=0.20, h3=0.045,
                    )
            # 3) Gentle airy top-voice chime accents on off-beats.
            for s_idx, note in enumerate(sparkle_notes[:2]):
                sp_start = bar_start + int(bar_dur * (0.25 + 0.5 * s_idx))
                _mix_warm_voice(
                    left, right, sp_start, int(bar_dur * 0.34),
                    _midi_hz(note), 0.045, -0.35 if s_idx == 0 else 0.35, work_rate,
                    attack_s=0.02, decay_rate=2.4, release_s=0.15, h2=0.12, h3=0.02,
                )
        else:
            # "breeze": Warm ambient chill pad + lush slow-swell Rhodes chords + delicate upper shimmer.
            _mix_warm_voice(
                left, right, bar_start, int(bar_dur * 1.12),
                _midi_hz(bass_note), 0.25, 0.0, work_rate,
                attack_s=0.22, decay_rate=0.30, release_s=0.35, h2=0.10, h3=0.01,
                vibrato_hz=0.45, vibrato_depth=0.06,
            )
            for n_idx, note in enumerate(chord_notes):
                strum_shift = int(n_idx * 0.035 * work_rate)
                _mix_warm_voice(
                    left, right, bar_start + strum_shift, int(bar_dur * 1.08),
                    _midi_hz(note), 0.125, pans[n_idx % len(pans)], work_rate,
                    attack_s=0.24, decay_rate=0.48, release_s=0.38, h2=0.14, h3=0.02,
                    vibrato_hz=0.55 + 0.08 * n_idx, vibrato_depth=0.07,
                )
            # Delicate breathing arpeggio drops in upper register.
            for s_idx, note in enumerate(sparkle_notes):
                sp_start = bar_start + int(bar_dur * (0.18 + 0.28 * s_idx))
                _mix_warm_voice(
                    left, right, sp_start, int(bar_dur * 0.45),
                    _midi_hz(note), 0.042, (-0.32, 0.05, 0.34)[s_idx % 3], work_rate,
                    attack_s=0.045, decay_rate=1.65, release_s=0.22, h2=0.10, h3=0.015,
                )

    return _write_stereo_wav_48k(left, right, Path(output))


def synthesize_sfx(kind: str, output: Path) -> Path:
    """Synthesize lightweight 48kHz stereo accent SFX ('whoosh', 'pop', 'chime')."""
    if kind not in ("whoosh", "pop", "chime"):
        raise ValueError(f"不支持的音效类型：{kind}")

    work_rate = SAMPLE_RATE // 2
    if kind == "whoosh":
        length = int(0.36 * work_rate)
        left = [0.0] * length
        right = [0.0] * length
        # Deterministic soft pink-ish filtered air sweep + subtle low pitch glide.
        seed = 0x13579BDF
        lp_l = lp_r = 0.0
        phase = 0.0
        for i in range(length):
            u = i / max(1, length - 1)
            env = math.sin(math.pi * u) ** 1.6
            # Deterministic LCG noise -> smooth one-pole lowpass whose cutoff rises then falls.
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            n1 = ((seed >> 16) / 32768.0) - 1.0
            seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
            n2 = ((seed >> 16) / 32768.0) - 1.0
            alpha = 0.06 + 0.28 * math.sin(math.pi * u)
            lp_l += alpha * (n1 - lp_l)
            lp_r += alpha * (n2 - lp_r)
            freq = 150.0 + 360.0 * math.sin(math.pi * u)
            phase += 2.0 * math.pi * freq / work_rate
            swoop = 0.22 * math.sin(phase)
            pan = -0.35 + 0.70 * u
            gl = math.cos((pan + 1.0) * math.pi * 0.25)
            gr = math.sin((pan + 1.0) * math.pi * 0.25)
            left[i] = env * (0.65 * lp_l + swoop) * gl
            right[i] = env * (0.65 * lp_r + swoop) * gr
        return _write_stereo_wav_48k(left, right, Path(output))

    if kind == "pop":
        length = int(0.13 * work_rate)
        left = [0.0] * length
        right = [0.0] * length
        phase = 0.0
        for i in range(length):
            t = i / work_rate
            u = i / max(1, length - 1)
            # Soft warm pitch drop (520Hz -> 190Hz) with smooth cosine attack and fast decay.
            freq = 190.0 + 330.0 * math.exp(-26.0 * t)
            phase += 2.0 * math.pi * freq / work_rate
            atk = 0.5 * (1.0 - math.cos(math.pi * min(1.0, i / max(1, int(0.008 * work_rate)))))
            rel = 1.0 - max(0.0, (u - 0.75) / 0.25)
            env = atk * math.exp(-16.0 * t) * rel
            sample = 0.58 * env * (math.sin(phase) + 0.16 * math.sin(2.0 * phase))
            left[i] = sample * 0.96
            right[i] = sample * 1.04
        return _write_stereo_wav_48k(left, right, Path(output))

    # "chime": gentle shimmering Cmaj9 bell chord
    length = int(0.68 * work_rate)
    left = [0.0] * length
    right = [0.0] * length
    notes = (72, 76, 79, 83)
    pans = (-0.4, -0.15, 0.15, 0.4)
    for idx, note in enumerate(notes):
        start = int(idx * 0.028 * work_rate)
        _mix_warm_voice(
            left, right, start, length - start,
            _midi_hz(note), 0.22 - 0.02 * idx, pans[idx], work_rate,
            attack_s=0.008, decay_rate=4.2, release_s=0.14, h2=0.26, h3=0.07,
        )
    return _write_stereo_wav_48k(left, right, Path(output))


# ---------------------------------------------------------------------------
# 3. Local Music Directory Scanning & Safe Path Resolution
# ---------------------------------------------------------------------------

def _is_link_or_junction(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(path):
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        # Windows FILE_ATTRIBUTE_REPARSE_POINT (0x0400) covers junctions & symlinks.
        if attrs & 0x0400:
            return True
    except OSError:
        return True
    return False


def _track_id_for_rel(rel_posix: str) -> str:
    return "lib_" + hashlib.sha1(rel_posix.encode("utf-8")).hexdigest()[:12]


def _iter_safe_music_files(root_dir: str | Path) -> tuple[Path, list[tuple[str, Path]]]:
    raw = Path(root_dir)
    if not raw.exists() or not raw.is_dir() or _is_link_or_junction(raw):
        raise ValueError("音乐目录不存在或不可访问")
    root = raw.resolve()
    collected: list[tuple[str, Path]] = []

    def walk(current: Path, depth: int) -> None:
        if len(collected) >= MAX_LIBRARY_TRACKS:
            return
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name.lower())
        except OSError:
            return
        for entry in entries:
            if len(collected) >= MAX_LIBRARY_TRACKS:
                return
            entry_path = Path(entry.path)
            if _is_link_or_junction(entry_path):
                continue
            try:
                resolved = entry_path.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root):
                continue
            if entry.is_dir(follow_symlinks=False):
                if depth < MAX_SCAN_DEPTH:
                    walk(entry_path, depth + 1)
            elif entry.is_file(follow_symlinks=False):
                if entry_path.suffix.lower() in MUSIC_EXTENSIONS:
                    rel_posix = resolved.relative_to(root).as_posix()
                    collected.append((rel_posix, resolved))

    walk(root, 0)
    return root, collected


def _probe_audio_meta(path: Path, ffprobe: str) -> tuple[int, int | None, int | None] | None:
    try:
        raw = run_process(
            [
                ffprobe, "-v", "error",
                "-show_entries", "format=duration:stream=codec_type,sample_rate,channels,duration",
                "-of", "json", str(path),
            ],
            timeout=15,
        )
        data = json.loads(raw)
    except (MediaError, ValueError, OSError):
        return None
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not audio:
        return None
    dur_raw = (data.get("format") or {}).get("duration") or audio.get("duration")
    try:
        duration_ms = round(float(dur_raw) * 1000)
    except (TypeError, ValueError):
        return None
    if duration_ms <= 0:
        return None
    try:
        sample_rate = int(audio["sample_rate"]) if audio.get("sample_rate") else None
    except (TypeError, ValueError):
        sample_rate = None
    try:
        channels = int(audio["channels"]) if audio.get("channels") else None
    except (TypeError, ValueError):
        channels = None
    return duration_ms, sample_rate, channels


def _sample_rms_db(path: Path, ffmpeg: str) -> float | None:
    if not ffmpeg:
        return None
    try:
        out = run_process(
            [
                ffmpeg, "-v", "error", "-nostdin", "-t", "8", "-i", str(path),
                "-map", "0:a:0",
                "-af", "astats=metadata=1:reset=0,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-",
                "-f", "null", "-",
            ],
            timeout=15,
        )
    except (MediaError, OSError):
        return None
    levels = [
        row.split("=", 1)[1]
        for row in out.splitlines()
        if row.startswith("lavfi.astats.Overall.RMS_level=")
    ]
    if not levels:
        return None
    try:
        val = float(levels[-1])
    except ValueError:
        return None
    return round(val, 2) if math.isfinite(val) else None


def scan_music_directory(directory: str | Path, ffmpeg: str, ffprobe: str) -> list[dict]:
    """Safely scan a local music directory (depth <= 2, no symlinks, <= 200 tracks)."""
    _, files = _iter_safe_music_files(directory)
    items: list[dict] = []
    for rel_posix, resolved in files:
        meta = _probe_audio_meta(resolved, ffprobe)
        if meta is None:
            continue
        duration_ms, sample_rate, channels = meta
        try:
            size_bytes = resolved.stat().st_size
        except OSError:
            continue
        rms_db = _sample_rms_db(resolved, ffmpeg)
        items.append(
            {
                "id": _track_id_for_rel(rel_posix),
                "name": resolved.name,
                "rel_path": rel_posix,
                "path": str(resolved),
                "duration_ms": duration_ms,
                "sample_rate": sample_rate,
                "channels": channels,
                "rms_db": rms_db,
                "size_bytes": size_bytes,
            }
        )
    return items


def resolve_library_track(directory: str | Path, track_id: str, ffmpeg: str = "", ffprobe: str = "") -> Path:
    """Safely resolve a library track_id within `directory`, blocking any path traversal."""
    if not isinstance(track_id, str) or not _TRACK_ID_RE.match(track_id.strip()):
        raise ValueError(f"非法的音乐库曲目 ID：{track_id!r}")
    wanted = track_id.strip()
    root, files = _iter_safe_music_files(directory)
    for rel_posix, resolved in files:
        if _track_id_for_rel(rel_posix) == wanted:
            if not resolved.is_relative_to(root) or not resolved.is_file() or _is_link_or_junction(resolved):
                raise ValueError("曲目路径超出授权音乐目录")
            return resolved
    raise ValueError(f"未在音乐目录中找到曲目：{wanted}")
