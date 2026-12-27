"""Local renderer for Finecut v2. No model-supplied file names, expressions or commands."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..media.processing import MediaError, run_process
from .ass_layout import (
    DOUYIN_SAFE_BOTTOM,
    DOUYIN_SAFE_LEFT,
    DOUYIN_SAFE_RIGHT,
    DOUYIN_SAFE_TOP,
    build_cover_ass as _build_cover_ass,
    build_scene_ass as _build_scene_ass,
    ensure_renderable_glyphs as _ensure_renderable_glyphs,
)
from .protocol import (
    LABEL_FORBIDDEN,
    Cover,
    Scene,
    Shot,
    frames,
    strip_emphasis,
)
from .resources import (
    check_cjk_font,
    drawtext_font_spec,
    synthesize_warm_bed,
)

# Leave room for cover, reference stills and context in the JSON request.
REVIEW_URI_LIMIT = 8_000_000
RENDER_ENGINE_VERSION = "finecut-render-v2.4"

# Report cumulative decoded sample energy. Missing statistics fail closed.
LEVEL_FILTER = "astats=metadata=1:reset=0,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-"


def uri_size(size):
    return len("data:video/mp4;base64,") + ((size + 2) // 3) * 4


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def digest(path, checkpoint=None):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(4194304):
            h.update(block)
            if checkpoint:
                checkpoint()
    return h.hexdigest()


def rhythm(name, output):
    """Synthesize a warm polyphonic chord bed loop (48kHz stereo WAV)."""
    return synthesize_warm_bed(name, Path(output), duration_s=12.0)


def framing(w, h, focus):
    """Legacy horizontal-only 1D framing helper kept for backward compatibility."""
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=increase,"
        f"crop={w}:{h}:(iw-ow)*{focus}/100:(ih-oh)/2,setsar=1"
    )


def drawtext_font():
    """Return FFmpeg drawtext font option string for installed CJK font."""
    return drawtext_font_spec()


def lettering(text, line, cover=False):
    """Legacy drawtext lettering helper kept for backward compatibility and unit tests."""
    if not text:
        return ""
    if any(ch in LABEL_FORBIDDEN for ch in text):
        raise ValueError("字幕或封面标题包含不允许的控制或滤镜语法字符")
    plain = strip_emphasis(text)
    if not plain:
        return ""
    size = min(80 if cover else 48, (930 if cover else 585) // min(12, len(plain)))
    top = {"upper": 0.14, "middle": 0.46, "lower": 0.69}[line]
    font = drawtext_font()
    layers = []
    for i in range(0, len(plain), 12):
        layers.append(
            f"drawtext={font}:text='{plain[i:i + 12]}':expansion=none:"
            f"fontsize={size}:fontcolor=white:borderw={size // 13}:bordercolor=black@0.85:"
            f"x=(w-text_w)/2:y=h*{top}+{i // 12 * (size + 10)}"
        )
    return "," + ",".join(layers)


def audible(metadata):
    levels = [
        row.split("=", 1)[1]
        for row in metadata.splitlines()
        if row.startswith("lavfi.astats.Overall.RMS_level=")
    ]
    if not levels:
        return False
    try:
        level = float(levels[-1])
    except ValueError:
        return False
    return math.isfinite(level) and level > -60


# ---------------------------------------------------------------------------
# Internal geometry, clean_boxes, and 2D framing FFmpeg filter helpers
# ---------------------------------------------------------------------------

def _even(value: float, minimum: int = 2) -> int:
    rounded = int(round(value))
    if rounded % 2 != 0:
        rounded += 1
    return max(minimum, rounded)


def _escape_filter_path(path: Path) -> str:
    return path.as_posix().replace(":", r"\:").replace("'", r"\'")


def _framing_2d_chain(
    out_w: int,
    out_h: int,
    shot: Shot,
    *,
    n_frames: int = 1,
    static_progress: float | None = None,
) -> str:
    """Build 2D focus_x/focus_y/zoom/push_in FFmpeg video filter chain."""
    fx = max(0.0, min(100.0, float(shot.focus_x)))
    fy = max(0.0, min(100.0, float(shot.focus_y)))
    z0 = max(1.0, min(2.4, float(shot.zoom)))
    z1 = max(1.0, min(2.75, z0 + float(shot.push_in)))

    if static_progress is not None:
        p = max(0.0, min(1.0, float(static_progress)))
        ease = p * p * (3.0 - 2.0 * p)
        z_eff = z0 + (z1 - z0) * ease
        sw = _even(max(out_w, out_w * z_eff))
        sh = _even(max(out_h, out_h * z_eff))
        return (
            f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={out_w}:{out_h}:(iw-ow)*{fx:.3f}/100:(ih-oh)*{fy:.3f}/100,setsar=1"
        )

    if n_frames <= 1 or abs(z1 - z0) < 0.005:
        sw = _even(max(out_w, out_w * z0))
        sh = _even(max(out_h, out_h * z0))
        return (
            f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={out_w}:{out_h}:(iw-ow)*{fx:.3f}/100:(ih-oh)*{fy:.3f}/100,setsar=1"
        )

    # Sub-pixel bicubic push-in via `perspective` (eval=frame) avoids `zoompan`'s integer
    # coordinate snapping jitter while applying a gentle smoothstep ease-in-out curve.
    oversample = min(2.0, max(1.5, max(z0, z1)))
    pw = _even(out_w * oversample)
    ph = _even(out_h * oversample)
    denom = max(1, n_frames - 1)
    dz = z1 - z0
    fx_n = fx / 100.0
    fy_n = fy / 100.0
    p_expr = f"min(1\\,in/{denom})"
    ease_expr = f"({p_expr}*{p_expr}*(3-2*{p_expr}))"
    z_expr = f"({z0:.4f}+({dz:.4f})*{ease_expr})"
    x0_expr = f"(W-W/{z_expr})*{fx_n:.4f}"
    x1_expr = f"{x0_expr}+W/{z_expr}"
    y0_expr = f"(H-H/{z_expr})*{fy_n:.4f}"
    y1_expr = f"{y0_expr}+H/{z_expr}"
    return (
        f"scale={pw}:{ph}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={pw}:{ph}:(iw-ow)*{fx:.3f}/100:(ih-oh)*{fy:.3f}/100,"
        f"perspective=x0='{x0_expr}':y0='{y0_expr}':x1='{x1_expr}':y1='{y0_expr}':"
        f"x2='{x0_expr}':y2='{y1_expr}':x3='{x1_expr}':y3='{y1_expr}':"
        f"sense=source:interpolation=cubic:eval=frame,"
        f"scale={out_w}:{out_h}:flags=lanczos,setsar=1"
    )


def _clean_boxes_filters(
    boxes,
    src_w: int,
    src_h: int,
    in_label: str,
    out_label: str,
    prefix: str,
) -> list[str]:
    """Build filtergraph segments applying delogo or boxblur sticker ablation in source coords."""
    if not boxes:
        return [f"[{in_label}]null[{out_label}]"]
    filters: list[str] = []
    cur = in_label
    for idx, box in enumerate(boxes):
        nxt = out_label if idx == len(boxes) - 1 else f"{prefix}_cb{idx}"
        px = int(round(box.x * src_w / 100.0))
        py = int(round(box.y * src_h / 100.0))
        pw = int(round(box.w * src_w / 100.0))
        ph = int(round(box.h * src_h / 100.0))

        if box.mode == "delogo":
            px = max(1, min(px, max(1, src_w - 4)))
            py = max(1, min(py, max(1, src_h - 4)))
            pw = max(2, min(pw, max(2, src_w - px - 1)))
            ph = max(2, min(ph, max(2, src_h - py - 1)))
            filters.append(f"[{cur}]delogo=x={px}:y={py}:w={pw}:h={ph}[{nxt}]")
        else:
            px = max(0, min(px, max(0, src_w - 4)))
            py = max(0, min(py, max(0, src_h - 4)))
            pw = max(4, min(pw, max(4, src_w - px)))
            ph = max(4, min(ph, max(4, src_h - py)))
            lr = max(2, min(14, pw // 4, ph // 4))
            cr = max(1, min(lr // 2, pw // 8, ph // 8))
            a_lbl = f"{prefix}_ba{idx}"
            b_lbl = f"{prefix}_bb{idx}"
            bl_lbl = f"{prefix}_bl{idx}"
            filters.append(f"[{cur}]split[{a_lbl}][{b_lbl}]")
            filters.append(
                f"[{b_lbl}]crop={pw}:{ph}:{px}:{py},boxblur=lr={lr}:lp=2:cr={cr}:cp=1[{bl_lbl}]"
            )
            filters.append(f"[{a_lbl}][{bl_lbl}]overlay={px}:{py}[{nxt}]")
        cur = nxt
    return filters


def _cover_gradient_filters(cover: Cover) -> str:
    """Build smooth multi-band top/bottom dark vignette gradient on 1080x1440."""
    boxes: list[str] = []

    # Top vignette: stronger when line == "upper" or brand_kicker is present.
    top_h = 460 if cover.line == "upper" else (260 if cover.brand_kicker else 180)
    top_max_a = 0.72 if cover.line == "upper" else (0.44 if cover.brand_kicker else 0.24)
    top_steps = 18 if cover.line == "upper" else 12
    step_h = max(8, top_h // top_steps)
    for i in range(top_steps):
        u = 1.0 - (i / max(1, top_steps - 1))
        alpha = top_max_a * (u ** 1.75)
        if alpha < 0.015:
            continue
        y = i * step_h
        h = step_h
        boxes.append(f"drawbox=x=0:y={y}:w=1080:h={h}:color=black@{alpha:.3f}:t=fill")

    # Bottom vignette: smooth lush gradient for editorial typography contrast.
    bot_h = 560 if cover.line == "lower" else (260 if cover.caption_note else 180)
    bot_max_a = 0.80 if cover.line == "lower" else (0.48 if cover.caption_note else 0.24)
    bot_steps = 28 if cover.line == "lower" else 14
    b_step = max(8, bot_h // bot_steps)
    y_start = 1440 - bot_steps * b_step
    for i in range(bot_steps):
        u = (i + 1) / bot_steps
        alpha = bot_max_a * (u ** 1.7)
        if alpha < 0.015:
            continue
        y = y_start + i * b_step
        h = b_step if i < bot_steps - 1 else (1440 - y)
        boxes.append(f"drawbox=x=0:y={y}:w=1080:h={h}:color=black@{alpha:.3f}:t=fill")

    return ",".join(boxes)


def _studio_cover_veil_filters() -> str:
    """Gentle warm-ivory top feather on light AI backdrops so dark editorial title always pops cleanly."""
    boxes: list[str] = []
    # Soft top veil (y = 0..320) fading smoothly to transparent without darkening the subject.
    steps = 16
    step_h = 20
    for i in range(steps):
        u = 1.0 - (i / max(1, steps - 1))
        alpha = 0.62 * (u ** 1.65)
        if alpha < 0.015:
            continue
        boxes.append(f"drawbox=x=0:y={i * step_h}:w=1080:h={step_h}:color=0xF7F3EC@{alpha:.3f}:t=fill")
    return ",".join(boxes)


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------

class Renderer:
    def __init__(self, settings, assets, checkpoint, folder):
        self.settings, self.assets, self.check = settings, assets, checkpoint
        self.limits = {}
        self.voice_audible = False
        self.warnings: list[str] = []
        self.root = Path(folder)
        self.root.mkdir(parents=True, exist_ok=True)
        self._dim_cache: dict[str, tuple[int, int]] = {}
        self._voice_audible_cache: dict[tuple, bool] = {}

    def run(self, *args):
        self.check()
        return run_process(
            [self.settings.ffmpeg, "-v", "error", "-nostdin", "-y", *map(str, args)],
            self.check,
        )

    def source(self, shot, voice=False):
        asset = self.assets[shot.source]
        # All plan times are relative to audio zero (video zero on silent sources).
        origin = asset.audio_start_us if asset.has_audio else asset.video_start_us
        pts = origin + shot.start * 1000
        if not voice and pts < asset.video_start_us - 34000:
            raise ValueError("所选画面早于视频流起点")
        return ["-seek_timestamp", "1", "-ss", f"{pts / 1e6:.6f}", *self.window(shot), "-i", asset.path]

    def window(self, shot):
        if not self.limits:
            return []
        scope = self.limits.get(shot.source)
        if not scope or not scope.start <= shot.start < scope.end:
            raise ValueError("素材不在已确认的同款区间")
        return ["-t", f"{(scope.end - shot.start) / 1000:.3f}"]

    def _asset_dims(self, source_idx: int) -> tuple[int, int]:
        asset = self.assets[source_idx]
        w = int(getattr(asset, "width", 0) or 0)
        h = int(getattr(asset, "height", 0) or 0)
        if w > 0 and h > 0:
            return w, h
        key = str(asset.path)
        if key not in self._dim_cache:
            raw = run_process(
                [
                    self.settings.ffprobe, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", key,
                ],
                self.check,
            ).strip()
            parts = raw.split("x")
            self._dim_cache[key] = (int(parts[0]), int(parts[1])) if len(parts) == 2 else (720, 1280)
        return self._dim_cache[key]

    def _ass_fonts_dir(self, font_path: Path) -> Path:
        """Prepare a minimal cached font directory so libass loads in ~120ms instead of scanning all OS fonts."""
        try:
            st = font_path.stat()
        except OSError:
            return font_path.parent
        if st.st_size <= 0:
            return font_path.parent
        cache_dir = self.root / "_fonts"
        cache_dir.mkdir(parents=True, exist_ok=True)

        targets = [font_path]
        if font_path.name.lower() == "msyh.ttc":
            bold_sibling = font_path.parent / "msyhbd.ttc"
            if bold_sibling.is_file():
                targets.append(bold_sibling)

        for src in targets:
            dst = cache_dir / src.name
            try:
                if dst.exists() and dst.stat().st_size == src.stat().st_size:
                    continue
                if dst.exists():
                    dst.unlink()
                try:
                    os.link(src, dst)
                except OSError:
                    shutil.copy2(src, dst)
            except OSError:
                return font_path.parent
        return cache_dir

    def _ass_filter(self, ass_path: Path, font_path: Path) -> str:
        fonts_dir = self._ass_fonts_dir(font_path)
        return (
            f"ass=filename='{_escape_filter_path(ass_path)}':"
            f"fontsdir='{_escape_filter_path(fonts_dir)}'"
        )

    def _shot_pipeline(
        self,
        input_idx: int,
        shot: Shot,
        out_w: int,
        out_h: int,
        out_label: str,
        *,
        n_frames: int = 1,
        static_progress: float | None = None,
        for_video: bool = True,
        prefix: str = "s",
        input_label: str | None = None,
    ) -> list[str]:
        """Build complete video filter chain for one shot: fps + clean_boxes + 2D framing."""
        steps: list[str] = []
        src_ref = input_label or f"{input_idx}:v:0"
        prep = "setpts=PTS-STARTPTS,fps=30" if for_video else "setpts=PTS-STARTPTS"
        if shot.clean_boxes:
            src_w, src_h = self._asset_dims(shot.source)
            pre_lbl = f"{prefix}_pre"
            clean_lbl = f"{prefix}_cln"
            steps.append(f"[{src_ref}]{prep}[{pre_lbl}]")
            steps.extend(_clean_boxes_filters(shot.clean_boxes, src_w, src_h, pre_lbl, clean_lbl, prefix))
            frame_chain = _framing_2d_chain(
                out_w, out_h, shot, n_frames=n_frames, static_progress=static_progress
            )
            steps.append(f"[{clean_lbl}]{frame_chain}[{out_label}]")
        else:
            frame_chain = _framing_2d_chain(
                out_w, out_h, shot, n_frames=n_frames, static_progress=static_progress
            )
            steps.append(f"[{src_ref}]{prep},{frame_chain}[{out_label}]")
        return steps

    def _shifted_shot(self, shot: Shot, offset_ms: int) -> Shot:
        target = shot.start + max(0, offset_ms)
        if self.limits and shot.source in self.limits:
            scope = self.limits[shot.source]
            target = max(scope.start, min(target, max(scope.start, scope.end - 34)))
        return shot.model_copy(update={"start": target})

    def frame(self, shot: Shot, cover: Cover | None = None) -> Path:
        asset = self.assets[shot.source]
        if cover is None:
            key = fingerprint([
                asset.sha256,
                asset.video_start_us,
                asset.audio_start_us,
                shot.start,
                self.window(shot),
                None,
                2,
            ])
            path = self.root / (key + ".jpg")
            if not path.exists():
                tmp = self.root / (uuid4().hex + ".jpg")
                self.run(
                    *self.source(shot),
                    "-frames:v", 1,
                    "-vf", "scale=576:576:force_original_aspect_ratio=decrease",
                    "-q:v", 2,
                    tmp,
                )
                if not tmp.exists():
                    raise ValueError("该位置没有可解码实拍帧")
                os.replace(tmp, path)
            return path

        font_path, font_family = check_cjk_font()
        _ensure_renderable_glyphs(cover.all_texts(), font_path)
        key = fingerprint([
            RENDER_ENGINE_VERSION,
            "cover-4layer",
            asset.sha256,
            asset.video_start_us,
            asset.audio_start_us,
            shot.model_dump(),
            self.window(shot),
            cover.model_dump(),
            font_family,
        ])
        path = self.root / (key + ".jpg")
        if path.exists():
            return path

        ass_file = self.root / (uuid4().hex + ".ass")
        tmp = self.root / (uuid4().hex + ".jpg")
        try:
            ass_file.write_text(_build_cover_ass(cover, font_family), encoding="utf-8")
            filters = self._shot_pipeline(
                0, shot, 1080, 1440, "base", static_progress=0.0, for_video=False, prefix="cov"
            )
            grad = _cover_gradient_filters(cover)
            ass_f = self._ass_filter(ass_file, font_path)
            chain = f"[base]{grad},{ass_f}[v]" if grad else f"[base]{ass_f}[v]"
            filters.append(chain)
            self.run(
                *self.source(shot),
                "-filter_complex", ";".join(filters),
                "-map", "[v]",
                "-frames:v", 1,
                "-q:v", 2,
                tmp,
            )
            if not tmp.exists():
                raise ValueError("该位置没有可解码实拍帧")
            os.replace(tmp, path)
        finally:
            ass_file.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        return path

    def pick_sharp_cover_shot(self, shot: Shot, window_ms: int = 320) -> Shot:
        """Pick the sharpest low-motion frame near `shot.start` using Laplacian edge energy."""
        asset = self.assets.get(shot.source)
        if asset is None or window_ms <= 0:
            return shot
        scope = self.limits.get(shot.source) if self.limits else None
        lo = scope.start if scope else 0
        hi_limit = (scope.end if scope else max(0, asset.duration_us // 1000)) - 34
        start_ms = max(lo, shot.start - window_ms)
        end_ms = min(hi_limit, shot.start + window_ms)
        if end_ms - start_ms < 120:
            return shot
        origin = asset.audio_start_us if asset.has_audio else asset.video_start_us
        pts_us = max(asset.video_start_us, origin + start_ms * 1000)
        dur_s = max(0.15, (end_ms - start_ms) / 1000.0)
        try:
            meta = self.run(
                "-seek_timestamp", "1",
                "-ss", f"{pts_us / 1e6:.6f}",
                "-t", f"{dur_s:.3f}",
                "-i", asset.path,
                "-vf", "fps=10,scale=360:-2,format=gray,convolution='0 -1 0 -1 4 -1 0 -1 0',signalstats,metadata=print:file=-",
                "-f", "null", "-",
            )
        except (MediaError, ValueError):
            return shot

        samples: list[tuple[int, float]] = []
        cur_pts: float | None = None
        for raw in meta.splitlines():
            line = raw.strip()
            if line.startswith("frame:"):
                m = re.search(r"pts_time:([-+]?\d+(?:\.\d+)?)", line)
                cur_pts = float(m.group(1)) if m else None
            elif line.startswith("lavfi.signalstats.YAVG=") and cur_pts is not None:
                try:
                    sharpness = float(line.split("=", 1)[1])
                except ValueError:
                    continue
                cand_ms = min(end_ms, max(start_ms, start_ms + round(cur_pts * 1000)))
                samples.append((cand_ms, sharpness))
        if not samples:
            return shot

        max_sharp = max(s for _, s in samples)
        if max_sharp <= 0:
            return shot
        # Favor sharpness strongly while applying a mild proximity preference to the chosen moment.
        best_ms = max(
            samples,
            key=lambda item: item[1] - 0.05 * max_sharp * (abs(item[0] - shot.start) / max(1, window_ms)),
        )[0]
        if best_ms == shot.start:
            return shot
        return shot.model_copy(update={"start": best_ms})

    def extract_clean_cover_frame(self, shot: Shot) -> Path:
        """Extract a clean text-free, vignette-free 1080x1440 (3:4) reference frame for AI backdrop editing."""
        asset = self.assets[shot.source]
        key = fingerprint([
            RENDER_ENGINE_VERSION,
            "cover-clean-ref",
            asset.sha256,
            asset.video_start_us,
            asset.audio_start_us,
            shot.model_dump(),
            self.window(shot),
        ])
        path = self.root / (key + ".jpg")
        if path.exists():
            return path
        tmp = self.root / (uuid4().hex + ".jpg")
        try:
            filters = self._shot_pipeline(
                0, shot, 1080, 1440, "v", static_progress=0.0, for_video=False, prefix="covref"
            )
            self.run(
                *self.source(shot),
                "-filter_complex", ";".join(filters),
                "-map", "[v]",
                "-frames:v", 1,
                "-q:v", 2,
                tmp,
            )
            if not tmp.exists():
                raise ValueError("该位置没有可解码实拍帧")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return path

    def compose_cover_from_backdrop(self, backdrop: Path, cover: Cover) -> Path:
        """Scale/crop an AI-edited clean backdrop to 1080x1440 and overlay studio editorial typography."""
        font_path, font_family = check_cjk_font()
        _ensure_renderable_glyphs(cover.all_texts(), font_path)
        key = fingerprint([
            RENDER_ENGINE_VERSION,
            "cover-ai-backdrop-editorial-v3",
            digest(backdrop),
            cover.model_dump(exclude={"shot"}),
            font_family,
        ])
        path = self.root / (key + ".jpg")
        if path.exists():
            return path

        ass_file = self.root / (uuid4().hex + ".ass")
        tmp = self.root / (uuid4().hex + ".jpg")
        try:
            ass_file.write_text(_build_cover_ass(cover, font_family, studio_light=True), encoding="utf-8")
            base_chain = "scale=1080:1440:force_original_aspect_ratio=increase,crop=1080:1440,setsar=1"
            veil = _studio_cover_veil_filters()
            ass_f = self._ass_filter(ass_file, font_path)
            vf = f"{base_chain},{veil},{ass_f}" if veil else f"{base_chain},{ass_f}"
            self.run(
                "-i", backdrop,
                "-vf", vf,
                "-frames:v", 1,
                "-q:v", 2,
                tmp,
            )
            if not tmp.exists():
                raise ValueError("AI 封面底图排版合成失败")
            os.replace(tmp, path)
        finally:
            ass_file.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        return path

    def adapt(self, cut):
        if not any(len(s.panels) > 1 for s in cut.scenes):
            return
        available = run_process([self.settings.ffmpeg, "-hide_banner", "-filters"], self.check)
        if " hstack " not in available:
            for scene in cut.scenes:
                if len(scene.panels) > 1:
                    scene.panels = scene.panels[:1]
                    scene.layout = "single"
            cut.alternatives.append("分屏对比缺少 hstack，改用每镜首幅实拍顺切，失去并排对照，需复核证据。")

    def _compose_scene_graph(
        self,
        scene: Scene,
        *,
        n_frames: int,
        preview_at_ms: int | None = None,
    ) -> tuple[list, list[str], list[tuple[int, int, int, str]]]:
        """Build inputs, filtergraph producing [base] (720x1280), and panel tag anchors."""
        args: list = []
        filters: list[str] = []
        tag_anchors: list[tuple[int, int, int, str]] = []
        is_preview = preview_at_ms is not None
        progress = (preview_at_ms / max(1, scene.duration)) if is_preview else None

        effective_layout = (
            "single"
            if scene.layout in ("split_2", "split_3", "pip") and len(scene.panels) == 1
            else scene.layout
        )
        if effective_layout == "single":
            if scene.sub_shots:
                slices: list[tuple[int, int, Shot]] = [
                    (0, scene.sub_shots[0].offset_ms, scene.panels[0])
                ]
                for idx, sub in enumerate(scene.sub_shots):
                    end_ms = (
                        scene.sub_shots[idx + 1].offset_ms
                        if idx + 1 < len(scene.sub_shots)
                        else scene.duration
                    )
                    slices.append((sub.offset_ms, end_ms, sub.shot))

                if is_preview:
                    active_start, active_end, active_shot = slices[-1]
                    for s_ms, e_ms, sh in slices:
                        if s_ms <= preview_at_ms < e_ms:
                            active_start, active_end, active_shot = s_ms, e_ms, sh
                            break
                    rel_ms = max(0, preview_at_ms - active_start)
                    rel_prog = rel_ms / max(1, active_end - active_start)
                    args.extend(self.source(self._shifted_shot(active_shot, rel_ms)))
                    filters.extend(
                        self._shot_pipeline(
                            0, active_shot, 720, 1280, "base",
                            static_progress=rel_prog, for_video=False, prefix="sub",
                        )
                    )
                    if active_shot.tag:
                        tag_anchors.append((360, 232 if scene.badge else 174, 280, active_shot.tag))
                else:
                    # Compute exact integer frame slices summing to n_frames.
                    edges = [0]
                    for s_ms, _, _ in slices[1:]:
                        edge = round(s_ms * 30 / 1000)
                        edge = max(edges[-1] + 1, min(n_frames - (len(slices) - len(edges)), edge))
                        edges.append(edge)
                    edges.append(n_frames)
                    concat_refs: list[str] = []
                    for i, (s_ms, e_ms, sh) in enumerate(slices):
                        sl_frames = edges[i + 1] - edges[i]
                        args.extend(self.source(sh))
                        lbl = f"sub{i}"
                        filters.extend(
                            self._shot_pipeline(
                                i, sh, 720, 1280, f"{lbl}_f",
                                n_frames=sl_frames, for_video=True, prefix=lbl,
                            )
                        )
                        filters.append(f"[{lbl}_f]trim=end_frame={sl_frames},setpts=PTS-STARTPTS[{lbl}]")
                        concat_refs.append(f"[{lbl}]")
                        if sh.tag:
                            tag_anchors.append((360, 232 if scene.badge else 174, 280, sh.tag, s_ms, e_ms))
                    filters.append("".join(concat_refs) + f"concat=n={len(concat_refs)}:v=1:a=0[base]")
            else:
                shot = scene.panels[0]
                if is_preview:
                    args.extend(self.source(self._shifted_shot(shot, preview_at_ms)))
                    filters.extend(
                        self._shot_pipeline(
                            0, shot, 720, 1280, "base",
                            static_progress=progress, for_video=False, prefix="s0",
                        )
                    )
                else:
                    args.extend(self.source(shot))
                    filters.extend(
                        self._shot_pipeline(
                            0, shot, 720, 1280, "base",
                            n_frames=n_frames, for_video=True, prefix="s0",
                        )
                    )
                if shot.tag:
                    tag_anchors.append((360, 232 if scene.badge else 174, 280, shot.tag))

        elif effective_layout in ("split_2", "split_3"):
            count = len(scene.panels)
            has_any_tag = any(bool(s.tag) for s in scene.panels)
            if count == 2:
                panel_w, panel_h = 284, 568  # 1:2 framing inside Douyin 20:9 safe zone [68, 652]
                xs = [DOUYIN_SAFE_LEFT, 368]
                bar_h = 54
                bar_y = 230
                card_y = (bar_y + bar_h) if has_any_tag else 258
            else:
                panel_w, panel_h = 188, 496  # 3 panels strictly inside Douyin 20:9 safe zone [68, 652]
                xs = [DOUYIN_SAFE_LEFT, 266, 464]
                bar_h = 48
                bar_y = 266
                card_y = (bar_y + bar_h) if has_any_tag else 292

            for i, shot in enumerate(scene.panels):
                src_shot = self._shifted_shot(shot, preview_at_ms) if is_preview else shot
                args.extend(self.source(src_shot))

            # Split input 0 into a darkened blurred atmospheric backdrop + foreground panel 0.
            bg_prep = "setpts=PTS-STARTPTS,fps=30," if not is_preview else "setpts=PTS-STARTPTS,"
            filters.append("[0:v:0]split=2[sp_bg_raw][sp_fg0_raw]")
            frame_borders = [
                f"drawbox=x={px - 2}:y={card_y - 2}:w={panel_w + 4}:h={panel_h + 4}:color=white@0.26:t=fill"
                for px in xs[:count]
            ]
            filters.append(
                f"[sp_bg_raw]{bg_prep}"
                "scale=180:320:force_original_aspect_ratio=increase,crop=180:320,"
                "boxblur=10:2,scale=720:1280:flags=bilinear,"
                "eq=brightness=-0.24:saturation=0.70:contrast=0.92,"
                f"{','.join(frame_borders)}[sp_bg0]"
            )

            cur_bg = "sp_bg0"
            for i, (shot, px) in enumerate(zip(scene.panels, xs[:count])):
                filters.extend(
                    self._shot_pipeline(
                        i,
                        shot,
                        panel_w,
                        panel_h,
                        f"p{i}",
                        n_frames=n_frames,
                        static_progress=progress if is_preview else None,
                        for_video=not is_preview,
                        prefix=f"sp{i}",
                        input_label="sp_fg0_raw" if i == 0 else None,
                    )
                )
                nxt_bg = "base" if i == count - 1 else f"sp_bg{i + 1}"
                filters.append(f"[{cur_bg}][p{i}]overlay=x={px}:y={card_y}:shortest=1[{nxt_bg}]")
                cur_bg = nxt_bg
                if shot.tag:
                    tag_anchors.append(("header_bar", px, bar_y, panel_w, bar_h, shot.tag))

        elif effective_layout == "editorial_card":
            count = len(scene.panels)
            card_top = 308
            card_h = 620
            if count == 1:
                widths = [DOUYIN_SAFE_RIGHT - DOUYIN_SAFE_LEFT]
                xs = [DOUYIN_SAFE_LEFT]
            elif count == 2:
                widths = [286, 286]
                xs = [DOUYIN_SAFE_LEFT, 366]
            else:
                widths = [188, 188, 188]
                xs = [DOUYIN_SAFE_LEFT, 266, 464]

            # Warm ivory editorial canvas as input 0.
            dur_arg = 1.0 if is_preview else max(0.5, n_frames / 30.0 + 0.5)
            args.extend(["-f", "lavfi", "-i", f"color=c=0xF5F3EF:s=720x1280:r=30:d={dur_arg:.3f}"])
            canvas_boxes = [f"drawbox=x={DOUYIN_SAFE_LEFT + 8}:y=296:w={DOUYIN_SAFE_RIGHT - DOUYIN_SAFE_LEFT - 16}:h=2:color=0xDDD7CE:t=fill"]
            for px, pw in zip(xs, widths):
                # Subtle soft card border behind each panel.
                canvas_boxes.append(
                    f"drawbox=x={px - 2}:y={card_top - 2}:w={pw + 4}:h={card_h + 4}:color=0xD8D1C7:t=fill"
                )
            filters.append(f"[0:v:0]{','.join(canvas_boxes)}[bg0]")

            cur_bg = "bg0"
            for i, (shot, px, pw) in enumerate(zip(scene.panels, xs, widths)):
                src_shot = self._shifted_shot(shot, preview_at_ms) if is_preview else shot
                args.extend(self.source(src_shot))
                in_idx = i + 1
                p_lbl = f"ec{i}"
                filters.extend(
                    self._shot_pipeline(
                        in_idx, shot, pw, card_h, p_lbl,
                        n_frames=n_frames,
                        static_progress=progress if is_preview else None,
                        for_video=not is_preview,
                        prefix=f"ec{i}",
                    )
                )
                nxt_bg = "base" if i == count - 1 else f"bg{i + 1}"
                filters.append(f"[{cur_bg}][{p_lbl}]overlay=x={px}:y={card_top}:shortest=1[{nxt_bg}]")
                cur_bg = nxt_bg
                if shot.tag:
                    tag_anchors.append((px + pw // 2, card_top + 16, pw - 16, shot.tag))

        elif effective_layout == "pip":
            main_shot, inset_shot = scene.panels[0], scene.panels[1]
            src_main = self._shifted_shot(main_shot, preview_at_ms) if is_preview else main_shot
            src_inset = self._shifted_shot(inset_shot, preview_at_ms) if is_preview else inset_shot
            args.extend(self.source(src_main))
            args.extend(self.source(src_inset))

            pip_w, pip_h = 236, 376  # ~32.8% width x ~29.4% height inside Douyin safe zone
            border = 4
            framed_w = pip_w + border * 2
            framed_h = pip_h + border * 2
            pip_x = DOUYIN_SAFE_RIGHT - framed_w - 8  # x=400..644 (76px from right edge)
            pip_y = (DOUYIN_SAFE_BOTTOM - framed_h - 12) if scene.line == "upper" else (DOUYIN_SAFE_TOP + 16)

            filters.extend(
                self._shot_pipeline(
                    0, main_shot, 720, 1280, "pip_main",
                    n_frames=n_frames,
                    static_progress=progress if is_preview else None,
                    for_video=not is_preview,
                    prefix="pm",
                )
            )
            filters.extend(
                self._shot_pipeline(
                    1, inset_shot, pip_w, pip_h, "pip_in_raw",
                    n_frames=n_frames,
                    static_progress=progress if is_preview else None,
                    for_video=not is_preview,
                    prefix="pi",
                )
            )
            # True 18px rounded-corner PiP with white border via single-frame cached geq alpha mask.
            radius = 18
            mask_expr = (
                f"if(lte(hypot(max(0,max({radius}-X,X-(W-{radius + 1}))),"
                f"max(0,max({radius}-Y,Y-(H-{radius + 1})))),{radius}),255,0)"
            )
            filters.append(
                f"[pip_in_raw]pad=w={framed_w}:h={framed_h}:x={border}:y={border}:color=white,"
                f"format=rgba[pip_in_rgba]"
            )
            filters.append(
                f"color=c=black:s={framed_w}x{framed_h}:r=30:d=0.04,format=gray,"
                f"geq=lum='{mask_expr}',loop=-1:size=1:start=0[pip_mask]"
            )
            filters.append("[pip_in_rgba][pip_mask]alphamerge[pip_in]")
            filters.append(f"[pip_main][pip_in]overlay=x={pip_x}:y={pip_y}:shortest=1[base]")
            if main_shot.tag:
                tag_anchors.append((220, 232 if scene.badge else 174, 240, main_shot.tag))
            if inset_shot.tag:
                tag_anchors.append((pip_x + framed_w // 2, pip_y + 16, pip_w - 20, inset_shot.tag))
        else:
            raise ValueError(f"不支持的分镜布局：{scene.layout}")

        return args, filters, tag_anchors

    def segment(self, scene: Scene) -> Path:
        all_shots = list(scene.panels) + [sub.shot for sub in scene.sub_shots]
        has_overlay = bool(
            scene.effective_captions()
            or scene.badge
            or (scene.layout == "editorial_card" and scene.editorial_title)
            or any(sh.tag for sh in all_shots)
        )
        font_path = None
        font_family = ""
        if has_overlay:
            font_path, font_family = check_cjk_font()
            overlay_texts = [
                *(c.text for c in scene.effective_captions()),
                *(t for t in (scene.badge, scene.editorial_title) if t),
                *(sh.tag for sh in all_shots if sh.tag),
            ]
            _ensure_renderable_glyphs(overlay_texts, font_path)

        raw = scene.model_dump(exclude={"evidence", "voice", "locked"})
        shot_sigs = [
            [self.source(p)[3], self.window(p), self.assets[p.source].sha256]
            for p in all_shots
        ]
        key = fingerprint([RENDER_ENGINE_VERSION, raw, shot_sigs, font_family])
        output = self.root / (key + ".mp4")
        if output.exists():
            return output

        n_frames = frames(scene)
        args, filters, tag_anchors = self._compose_scene_graph(scene, n_frames=n_frames)
        ass_text = (
            _build_scene_ass(scene, font_family, duration_ms=scene.duration, tag_anchors=tag_anchors)
            if has_overlay
            else None
        )

        ass_file = self.root / (uuid4().hex + ".ass") if ass_text else None
        tmp = self.root / (uuid4().hex + ".mp4")
        try:
            if ass_file is not None and ass_text is not None and font_path is not None:
                ass_file.write_text(ass_text, encoding="utf-8")
                filters.append(f"[base]{self._ass_filter(ass_file, font_path)}[v]")
            else:
                filters.append("[base]null[v]")

            self.run(
                *args,
                "-filter_complex", ";".join(filters),
                "-map", "[v]",
                "-an",
                "-frames:v", n_frames,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", 17,
                "-pix_fmt", "yuv420p",
                tmp,
            )
            self.verify(tmp, round(n_frames * 1000 / 30), audio=False)
            os.replace(tmp, output)
        finally:
            if ass_file is not None:
                ass_file.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        return output

    def render_scene_preview(self, scene: Scene, at_ms: int = 0) -> Path:
        """Render a single composite 540x960 JPG preview of `scene` at `at_ms` (cached)."""
        clamped_ms = max(0, min(int(at_ms), max(0, scene.duration - 34)))
        all_shots = list(scene.panels) + [sub.shot for sub in scene.sub_shots]
        has_overlay = bool(
            scene.effective_captions()
            or scene.badge
            or (scene.layout == "editorial_card" and scene.editorial_title)
            or any(sh.tag for sh in all_shots)
        )
        font_path = None
        font_family = ""
        if has_overlay:
            font_path, font_family = check_cjk_font()
            overlay_texts = [
                *(c.text for c in scene.effective_captions()),
                *(t for t in (scene.badge, scene.editorial_title) if t),
                *(sh.tag for sh in all_shots if sh.tag),
            ]
            _ensure_renderable_glyphs(overlay_texts, font_path)

        raw = scene.model_dump(exclude={"evidence", "voice", "locked"})
        shot_sigs = [
            [self.source(p)[3], self.window(p), self.assets[p.source].sha256]
            for p in all_shots
        ]
        key = fingerprint([RENDER_ENGINE_VERSION, "preview", raw, shot_sigs, clamped_ms, font_family])
        output = self.root / f"preview_{key}.jpg"
        if output.exists():
            return output

        args, filters, tag_anchors = self._compose_scene_graph(
            scene, n_frames=1, preview_at_ms=clamped_ms
        )
        ass_text = (
            _build_scene_ass(
                scene,
                font_family,
                duration_ms=scene.duration,
                tag_anchors=tag_anchors,
                preview_at_ms=clamped_ms,
            )
            if has_overlay
            else None
        )

        ass_file = self.root / (uuid4().hex + ".ass") if ass_text else None
        tmp = self.root / (uuid4().hex + ".jpg")
        try:
            if ass_file is not None and ass_text is not None and font_path is not None:
                ass_file.write_text(ass_text, encoding="utf-8")
                filters.append(
                    f"[base]{self._ass_filter(ass_file, font_path)},scale=540:960:flags=lanczos[v]"
                )
            else:
                filters.append("[base]scale=540:960:flags=lanczos[v]")

            self.run(
                *args,
                "-filter_complex", ";".join(filters),
                "-map", "[v]",
                "-frames:v", 1,
                "-q:v", 3,
                tmp,
            )
            if not tmp.exists():
                raise ValueError("分镜预览渲染失败")
            os.replace(tmp, output)
        finally:
            if ass_file is not None:
                ass_file.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        return output

    def verify(self, path, duration, audio=True):
        data = json.loads(
            run_process(
                [self.settings.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(path)],
                self.check,
            )
        )
        streams = {s["codec_type"]: s for s in data["streams"]}
        v = streams.get("video", {})
        if (v.get("width"), v.get("height"), v.get("codec_name")) != (720, 1280, "h264"):
            raise ValueError("竖屏画面或编码异常")
        if audio and streams.get("audio", {}).get("codec_name") != "aac":
            raise ValueError("缺少 AAC 音轨")
        for s in streams.values():
            if abs(float(s.get("duration", 0)) * 1000 - duration) > (90 if audio else 2):
                raise ValueError("素材尾部帧不足或音画时长异常，请调整剪点")
        if audio:
            metadata = self.run(
                "-xerror", "-i", path, "-vf",
                "blackdetect=d=0.5,freezedetect=n=-60dB:d=2,metadata=print:file=-",
                "-f", "null", "-",
            )
            return picture_warnings(metadata, duration / 1000)
        return []

    def audible_mix(self, video):
        return audible(
            self.run("-xerror", "-i", video, "-map", "0:a:0", "-af", LEVEL_FILTER, "-f", "null", "-")
        )

    def _is_voice_clip_audible(self, voice_shot: Shot, duration_ms: int) -> bool:
        """Check whether a voiced clip has real signal (> -55 dBFS) before applying loudnorm."""
        asset = self.assets[voice_shot.source]
        cache_key = (asset.sha256, voice_shot.start, duration_ms)
        if cache_key in self._voice_audible_cache:
            return self._voice_audible_cache[cache_key]
        try:
            meta = self.run(
                *self.source(voice_shot, True),
                "-map", "0:a:0",
                "-af", f"atrim=duration={duration_ms / 1000:.6f},highpass=f=85,{LEVEL_FILTER}",
                "-f", "null", "-",
            )
            levels = [
                row.split("=", 1)[1]
                for row in meta.splitlines()
                if row.startswith("lavfi.astats.Overall.RMS_level=")
            ]
            ok = bool(levels) and math.isfinite(float(levels[-1])) and float(levels[-1]) > -55.0
        except (MediaError, ValueError):
            ok = False
        self._voice_audible_cache[cache_key] = ok
        return ok

    def _ensure_warm_bed(self, style: str, target: Path) -> Path:
        beds_dir = self.root / "_beds"
        beds_dir.mkdir(parents=True, exist_ok=True)
        cached = beds_dir / f"warm_bed_{style}_12s_v2.wav"
        if not cached.is_file():
            tmp = beds_dir / (uuid4().hex + ".wav")
            try:
                synthesize_warm_bed(style, tmp, duration_s=12.0)
                os.replace(tmp, cached)
            finally:
                tmp.unlink(missing_ok=True)
        shutil.copyfile(cached, target)
        return target

    @contextmanager
    def review_media(self, video, duration_ms):
        if uri_size(video.stat().st_size) <= REVIEW_URI_LIMIT:
            yield video
            return
        proxy = self.root / (uuid4().hex + ".mp4")
        try:
            # Allow for AAC, the container, and encoder rate-control overshoot.
            budget_kbps = (REVIEW_URI_LIMIT - 32) * 0.75 * 8 / duration_ms
            for fraction in (0.88, 0.68):
                rate = max(64, int(budget_kbps * fraction) - 80)
                width = 360 if rate < 400 else 540
                self.run(
                    "-i", video, "-map", "0:v:0", "-map", "0:a:0",
                    "-vf", f"scale={width}:-2,fps=15", "-c:v", "libx264",
                    "-b:v", f"{rate}k", "-maxrate", f"{rate}k", "-bufsize", f"{rate * 2}k",
                    "-c:a", "aac", "-b:a", "80k", proxy,
                )
                if uri_size(proxy.stat().st_size) <= REVIEW_URI_LIMIT:
                    yield proxy
                    return
            raise ValueError("审片视频压缩后仍超过内联输入上限，未提交云端，请缩短作品")
        finally:
            proxy.unlink(missing_ok=True)

    def cover(self, spec: Cover, target: Path, backdrop: Path | None = None):
        cover_path = (
            self.compose_cover_from_backdrop(backdrop, spec)
            if backdrop is not None
            else self.frame(spec.shot, spec)
        )
        target.write_bytes(cover_path.read_bytes())
        dims = run_process(
            [
                self.settings.ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(target),
            ],
            self.check,
        ).strip()
        if dims != "1080x1440":
            raise ValueError("封面尺寸校验失败")

    def render(self, cut, track, out, *, cover_backdrop: Path | None = None, existing_cover: Path | None = None):
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        target = out / "cover.jpg"
        if existing_cover is not None:
            shutil.copyfile(existing_cover, target)
        else:
            self.cover(cut.cover, target, backdrop=cover_backdrop)
        manifest = self.root / (uuid4().hex + ".txt")
        loop = self.root / (uuid4().hex + ".wav")
        try:
            self.mix(cut, track, manifest, loop, out / "video.mp4")
            return out / "video.mp4", target
        finally:
            manifest.unlink(missing_ok=True)
            loop.unlink(missing_ok=True)

    def mix(self, cut, track, manifest, loop, video):
        manifest.write_text(
            "".join(f"file {self.segment(s).name}\n" for s in cut.scenes),
            encoding="ascii",
        )
        args: list = ["-f", "concat", "-safe", 1, "-i", manifest]
        filters: list[str] = []
        refs: list[str] = []
        ducks: list[str] = []
        n_scenes = len(cut.scenes)
        xfade = 0.012 if n_scenes >= 2 else 0.0
        cursor = 0.0

        for i, scene in enumerate(cut.scenes, 1):
            duration = frames(scene) / 30.0
            slot_dur = duration + (xfade if i < n_scenes else 0.0)
            if scene.voice:
                args.extend(self.source(scene.voice, True))
                ducks.append(f"between(t,{cursor:.6f},{cursor + duration:.6f})")
                clip_s = scene.duration / 1000.0
                voice_chain = [
                    "aresample=48000:async=1:first_pts=0",
                    "aformat=channel_layouts=stereo",
                    f"atrim=duration={clip_s:.6f}",
                    "asetpts=PTS-STARTPTS",
                    "highpass=f=85",
                ]
                # Guard loudnorm: skip <600ms clips and silent/muted sources so FFmpeg loudnorm never injects 0dBFS artifacts.
                if scene.duration >= 600 and self._is_voice_clip_audible(scene.voice, scene.duration):
                    voice_chain.extend([
                        "loudnorm=I=-16:TP=-1.5:LRA=11",
                        "aresample=48000",
                        "aformat=channel_layouts=stereo",
                        "asetpts=PTS-STARTPTS",
                    ])
                fade_in = min(0.006, clip_s * 0.1)
                fade_out = min(0.012, clip_s * 0.15)
                voice_chain.extend([
                    f"afade=t=in:st=0:d={fade_in:.6f}",
                    f"afade=t=out:st={max(0.0, clip_s - fade_out):.6f}:d={fade_out:.6f}",
                    "apad",
                    f"atrim=duration={slot_dur:.6f}",
                    "asetpts=PTS-STARTPTS",
                ])
                filters.append(f"[{i}:a:0]" + ",".join(voice_chain) + f"[a{i}]")
            else:
                args.extend(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"])
                filters.append(
                    f"[{i}:a:0]atrim=duration={slot_dur:.6f},asetpts=PTS-STARTPTS[a{i}]"
                )
            refs.append(f"[a{i}]")
            cursor += duration

        if n_scenes == 1:
            filters.append("[a1]anull[voice_raw]")
        else:
            prev = refs[0]
            for idx in range(1, n_scenes):
                out_lbl = "[voice_raw]" if idx == n_scenes - 1 else f"[xf{idx}]"
                filters.append(f"{prev}{refs[idx]}acrossfade=d={xfade:.3f}:c1=tri:c2=tri{out_lbl}")
                prev = out_lbl

        # Guarantee voice bus duration matches exact video timeline cursor (prevents cumulative drift).
        filters.append(
            f"[voice_raw]apad,atrim=duration={cursor:.6f},asetpts=PTS-STARTPTS[voice]"
        )

        # Measure the voice bus independently so music cannot hide missing original audio.
        filters.append("[voice]" + LEVEL_FILTER + "[measured]")
        mix = "[measured]"

        if cut.music != "none":
            is_builtin_bed = cut.music in ("pulse", "breeze")
            if is_builtin_bed:
                track_path = self._ensure_warm_bed(cut.music, Path(loop))
            else:
                if not track or not Path(track).is_file():
                    raise ValueError("所选背景音乐文件不存在，请重新选择")
                track_path = Path(track)
            args.extend(["-stream_loop", -1, "-i", track_path])
            duck = "+".join(ducks) or "0"
            fade_in_bg = min(0.25, cursor * 0.2)
            fade_out_bg = min(0.5, cursor * 0.4)
            # Built-in warm chord beds sit around -21 dBFS RMS; duck to ~-29 dBFS under -16 dBFS voice
            # and ~-23 dBFS in silent B-roll so accompaniment is clearly pleasant without masking speech.
            bg_chain = [
                "aresample=48000",
                "aformat=channel_layouts=stereo",
                f"atrim=duration={cursor:.6f}",
                "asetpts=PTS-STARTPTS",
            ]
            if not is_builtin_bed and cursor >= 1.0:
                bg_chain.extend([
                    "loudnorm=I=-20:TP=-2:LRA=11",
                    "aresample=48000",
                    "aformat=channel_layouts=stereo",
                    "asetpts=PTS-STARTPTS",
                    f"atrim=duration={cursor:.6f}",
                ])
            vol_voiced = 0.38 if is_builtin_bed else 0.34
            vol_open = 0.78 if is_builtin_bed else 0.68
            bg_chain.extend([
                f"volume='if(gt({duck},0),{vol_voiced},{vol_open})':eval=frame",
                f"afade=t=in:st=0:d={fade_in_bg:.4f}",
                f"afade=t=out:st={max(0.0, cursor - fade_out_bg):.4f}:d={fade_out_bg:.4f}",
            ])
            filters.append(f"[{len(refs) + 1}:a:0]" + ",".join(bg_chain) + "[bg]")
            mix += "[bg]amix=inputs=2:duration=first:normalize=0,"

        filters.append(mix + "alimiter=limit=0.70:level=false:latency=true[a]")
        levels = self.run(
            *args,
            "-filter_complex", ";".join(filters),
            "-map", "0:v:0",
            "-map", "[a]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            video,
        )
        self.voice_audible = audible(levels)
        self.warnings = self.verify(video, round(cursor * 1000))


def picture_warnings(metadata, duration):
    warnings = []
    black = None
    for line in metadata.splitlines():
        key, _, value = line.partition("=")
        if key == "lavfi.black_start":
            black = float(value)
        elif key == "lavfi.black_end" and black is not None:
            if float(value) - black >= 0.5:
                warnings.append(f"{black:.2f} 秒起疑似黑画面")
            black = None
        elif key == "lavfi.freezedetect.freeze_start":
            warnings.append(f"{float(value):.2f} 秒起疑似定格超过 2 秒")
    if black is not None and duration - black >= 0.5:
        warnings.append(f"{black:.2f} 秒起疑似黑画面直至结束")
    return warnings[:20]
