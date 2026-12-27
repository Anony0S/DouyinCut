"""Pure ASS typography, badge/tag micro-animation, and 4-layer cover script builders for Finecut v2."""
from __future__ import annotations

import re
from pathlib import Path

from .protocol import (
    LABEL_FORBIDDEN,
    Cover,
    Scene,
    parse_emphasis_runs,
    strip_emphasis,
)
from .resources import check_font_glyphs

_BREAK_AFTER = set("，。！？、；：｜·,!? ")
_CHAPTER_BADGE_RE = re.compile(r"^\s*(\d{1,2})\s*(?:[·.|、\-]\s*|\s+)(.+?)\s*$")
BADGE_DISPLAY_MS = 3000

CANVAS_W = 720
CANVAS_H = 1280
# Douyin 20:9 full-screen centerCrop + e-commerce UI safe zone on 720x1280 canvas:
# - Left/Right 68px (~9.44% each side) protects against 19.5:9-20:9 horizontal centerCrop.
# - Top 160px (12.5%) clears status bar + Douyin back/search/tab chrome.
# - Bottom 348px (27.2%, y <= 932) clears author + copy + 🛒视频同款 card + progress bar.
DOUYIN_SAFE_LEFT = 68
DOUYIN_SAFE_RIGHT = CANVAS_W - DOUYIN_SAFE_LEFT
DOUYIN_SAFE_TOP = 160
DOUYIN_SAFE_BOTTOM = 932


def ass_escape(text: str) -> str:
    if any(ch in LABEL_FORBIDDEN for ch in text):
        raise ValueError("字幕或封面标题包含不允许的控制或滤镜语法字符")
    return text.replace("\\", "\\\\").replace("{", r"\{").replace("}", r"\}")


def ass_time(ms: int) -> str:
    cs_total = max(0, round(ms / 10))
    cs = cs_total % 100
    sec_total = cs_total // 100
    sec = sec_total % 60
    min_total = sec_total // 60
    minutes = min_total % 60
    hours = min_total // 60
    return f"{hours}:{minutes:02d}:{sec:02d}.{cs:02d}"


def _char_units(ch: str) -> float:
    return 1.0 if ord(ch) > 0x7F else 0.56


def _visual_units(text: str) -> float:
    return sum(_char_units(ch) for ch in text)


def format_ass_wrapped(
    text: str,
    *,
    max_units: float = 12.0,
    max_lines: int = 3,
    base_color: str = "&H00FFFFFF&",
    accent_color: str = "&H0048D6FF&",
    bold: bool = True,
) -> tuple[str, int]:
    """Convert text with *emphasis* markers into wrapped ASS dialogue text."""
    if any(ch in LABEL_FORBIDDEN for ch in text):
        raise ValueError("字幕或封面标题包含不允许的控制或滤镜语法字符")
    runs = parse_emphasis_runs(text)
    tokens: list[tuple[str, bool]] = []
    for seg, hi in runs:
        for ch in seg:
            tokens.append((ch, hi))

    lines: list[list[tuple[str, bool]]] = [[]]
    cur_units = 0.0
    for ch, hi in tokens:
        w = _char_units(ch)
        if lines[-1] and cur_units + w > max_units and len(lines) < max_lines:
            # Look back slightly for a natural punctuation break.
            break_pos = None
            for back in range(len(lines[-1]) - 1, max(0, len(lines[-1]) - 6), -1):
                if lines[-1][back][0] in _BREAK_AFTER:
                    break_pos = back + 1
                    break
            if break_pos and break_pos < len(lines[-1]):
                carry = lines[-1][break_pos:]
                lines[-1] = lines[-1][:break_pos]
                lines.append(carry)
                cur_units = sum(_char_units(c) for c, _ in carry)
            else:
                lines.append([])
                cur_units = 0.0
        lines[-1].append((ch, hi))
        cur_units += w

    b_tag = r"\b1" if bold else r"\b0"
    rendered_lines: list[str] = []
    for line_chars in lines:
        parts: list[str] = []
        current_hi: bool | None = None
        buf: list[str] = []
        for ch, hi in line_chars:
            if hi != current_hi:
                if buf:
                    color = accent_color if current_hi else base_color
                    parts.append(f"{{\\c{color}{b_tag}}}{ass_escape(''.join(buf))}")
                    buf = []
                current_hi = hi
            buf.append(ch)
        if buf:
            color = accent_color if current_hi else base_color
            parts.append(f"{{\\c{color}{b_tag}}}{ass_escape(''.join(buf))}")
        rendered_lines.append("".join(parts))

    return r"\N".join(rendered_lines), len(lines)


def ass_rounded_rect(w: int, h: int, r: int) -> str:
    """Return ASS vector drawing path for a rounded rectangle (0,0)-(w,h)."""
    r = max(2, min(r, w // 2, h // 2))
    k = round(r * 0.5523)
    return (
        f"m {r} 0 "
        f"l {w - r} 0 "
        f"b {w - r + k} 0 {w} {r - k} {w} {r} "
        f"l {w} {h - r} "
        f"b {w} {h - r + k} {w - r + k} {h} {w - r} {h} "
        f"l {r} {h} "
        f"b {r - k} {h} 0 {h - r + k} 0 {h - r} "
        f"l 0 {r} "
        f"b 0 {r - k} {r - k} 0 {r} 0"
    )


def ensure_renderable_glyphs(texts: list[str], font_path: Path) -> None:
    """Precheck all visible text against the target CJK font cmap so tofu boxes never ship."""
    joined = "".join(strip_emphasis(t) for t in texts if t)
    if not joined:
        return
    missing = check_font_glyphs(joined, font_path)
    if missing:
        sample = "".join(missing[:8])
        raise ValueError(f"字幕或封面包含当前中文字体无法渲染的字符（{sample!r}），请替换为常规中文或标点")


def _ass_header(play_x: int, play_y: int, font_family: str) -> list[str]:
    return [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_x}",
        f"PlayResY: {play_y}",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Caption,{font_family},42,&H00FFFFFF,&H000000FF,&H00161616,&H78000000,"
        "-1,0,0,0,100,100,1,0,1,3.2,1.8,2,84,84,348,1",
        f"Style: BadgeText,{font_family},25,&H00FFFFFF,&H000000FF,&H00101010,&H00000000,"
        "-1,0,0,0,100,100,0.8,0,1,1.0,0.5,4,0,0,0,1",
        f"Style: TagText,{font_family},22,&H00FFFFFF,&H000000FF,&H00101010,&H00000000,"
        "-1,0,0,0,100,100,0.5,0,1,1.2,0.5,5,0,0,0,1",
        f"Style: EditorialTitle,{font_family},44,&H0022201E,&H000000FF,&H00F5F3EF,&H00000000,"
        "-1,0,0,0,100,100,1.2,0,1,0,0,5,36,36,0,1",
        f"Style: Vector,{font_family},20,&H00141414,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]


def _append_pill_events(
    events: list[str],
    *,
    start_ms: int,
    end_ms: int,
    center_x: int,
    top_y: int,
    text: str,
    font_size: int = 22,
    max_w: int = 220,
    height: int = 40,
    layer_base: int = 6,
    animate: bool = False,
) -> None:
    plain = strip_emphasis(text)
    if not plain:
        return
    seg_ms = max(34, end_ms - start_ms)
    start_s = ass_time(start_ms)
    end_s = ass_time(end_ms)
    units = _visual_units(plain)
    eff_font = font_size
    pad_x = 28
    pill_w = int(round(units * eff_font * 1.06 + pad_x))
    if pill_w > max_w:
        eff_font = max(16, int(eff_font * (max_w - pad_x) / max(1.0, units * eff_font * 1.06)))
        pill_w = max_w
    pill_w = max(84, pill_w)
    left_x = max(DOUYIN_SAFE_LEFT, min(DOUYIN_SAFE_RIGHT - pill_w, center_x - pill_w // 2))
    cx = left_x + pill_w // 2
    cy = top_y + height // 2
    rect = ass_rounded_rect(pill_w, height, height // 2)
    if animate and seg_ms >= 320:
        in_ms = min(180, max(90, seg_ms // 5))
        out_ms = min(110, max(50, seg_ms // 8))
        motion_tag = (
            f"\\move({cx},{cy + 10},{cx},{cy},0,{in_ms})"
            f"\\fad({in_ms},{out_ms})"
            f"\\fscx92\\fscy92\\t(0,{in_ms},0.45,\\fscx100\\fscy100)"
        )
    else:
        motion_tag = f"\\pos({cx},{cy})"

    events.append(
        f"Dialogue: {layer_base},{start_s},{end_s},Vector,,0,0,0,,"
        f"{{\\an5{motion_tag}\\1c&H1A1816&\\1a&H34&\\bord1.2\\3c&HFFFFFF&\\3a&H96&\\shad0\\p1}}{rect}{{\\p0}}"
    )
    formatted, _ = format_ass_wrapped(
        text, max_units=16.0, max_lines=1, base_color="&H00FFFFFF&", accent_color="&H0048D6FF&"
    )
    events.append(
        f"Dialogue: {layer_base + 1},{start_s},{end_s},TagText,,0,0,0,,"
        f"{{\\an5{motion_tag}\\fs{eff_font}}}{formatted}"
    )


def ass_left_rounded_rect(w: int, h: int, r: int) -> str:
    """Return ASS vector path for a left-rounded, flat-right accent block (0,0)-(w,h)."""
    r = max(2, min(r, w, h // 2))
    k = round(r * 0.5523)
    return (
        f"m {r} 0 "
        f"l {w} 0 "
        f"l {w} {h} "
        f"l {r} {h} "
        f"b {r - k} {h} 0 {h - r + k} 0 {h - r} "
        f"l 0 {r} "
        f"b 0 {r - k} {r - k} 0 {r} 0"
    )


def split_chapter_badge(text: str) -> tuple[str | None, str]:
    """Parse optional leading chapter index ('01 穿搭建议' -> ('01', '穿搭建议'))."""
    cleaned = text.strip()
    match = _CHAPTER_BADGE_RE.match(cleaned)
    if not match:
        return None, cleaned
    num = match.group(1).zfill(2)
    title = match.group(2).strip()
    return (num, title) if title else (None, cleaned)


def ass_top_rounded_rect(w: int, h: int, r: int) -> str:
    """Return ASS vector path for a top-rounded, flat-bottom header bar (0,0)-(w,h)."""
    r = max(2, min(r, w // 2, h // 2))
    k = round(r * 0.5523)
    return (
        f"m {r} 0 "
        f"l {w - r} 0 "
        f"b {w - r + k} 0 {w} {r - k} {w} {r} "
        f"l {w} {h} "
        f"l 0 {h} "
        f"l 0 {r} "
        f"b 0 {r - k} {r - k} 0 {r} 0"
    )


def _append_header_bar_events(
    events: list[str],
    *,
    start_ms: int,
    end_ms: int,
    left_x: int,
    top_y: int,
    bar_w: int,
    bar_h: int,
    text: str,
    layer_base: int = 6,
    animate: bool = False,
) -> None:
    """Render an attached full-width top title bar with bold large label above a split panel."""
    plain = strip_emphasis(text)
    if not plain:
        return
    seg_ms = max(34, end_ms - start_ms)
    start_s = ass_time(start_ms)
    end_s = ass_time(end_ms)
    units = _visual_units(plain)
    base_fs = 32 if bar_w >= 250 else 26
    pad_x = 18
    eff_font = base_fs
    est_w = units * eff_font * 1.04 + pad_x
    if est_w > bar_w:
        eff_font = max(20, int(eff_font * (bar_w - pad_x) / max(1.0, units * eff_font * 1.04)))

    cx = left_x + bar_w // 2
    cy = top_y + (bar_h - 3) // 2
    bg_path = ass_top_rounded_rect(bar_w, bar_h, 12)
    accent_h = 3
    accent_path = f"m 0 0 l {bar_w} 0 l {bar_w} {accent_h} l 0 {accent_h}"

    if animate and seg_ms >= 320:
        in_ms = min(190, max(95, seg_ms // 5))
        out_ms = min(110, max(50, seg_ms // 8))
        bar_motion = f"\\move({left_x},{top_y + 8},{left_x},{top_y},0,{in_ms})\\fad({in_ms},{out_ms})"
        line_motion = (
            f"\\move({left_x},{top_y + bar_h - accent_h + 8},{left_x},{top_y + bar_h - accent_h},0,{in_ms})"
            f"\\fad({in_ms},{out_ms})"
        )
        txt_motion = f"\\move({cx},{cy + 8},{cx},{cy},0,{in_ms})\\fad({in_ms},{out_ms})"
    else:
        bar_motion = f"\\pos({left_x},{top_y})"
        line_motion = f"\\pos({left_x},{top_y + bar_h - accent_h})"
        txt_motion = f"\\pos({cx},{cy})"

    # Dark frosted slate bar flush with the top edge of the split frame.
    events.append(
        f"Dialogue: {layer_base},{start_s},{end_s},Vector,,0,0,0,,"
        f"{{\\an7{bar_motion}\\1c&H1A1715&\\1a&H16&\\bord1.2\\3c&HFFFFFF&\\3a&HB8&\\shad0\\p1}}{bg_path}{{\\p0}}"
    )
    # Warm gold bottom hairline uniting the header bar with the frame below.
    events.append(
        f"Dialogue: {layer_base + 1},{start_s},{end_s},Vector,,0,0,0,,"
        f"{{\\an7{line_motion}\\1c&H48D6FF&\\1a&H20&\\bord0\\shad0\\p1}}{accent_path}{{\\p0}}"
    )
    formatted, _ = format_ass_wrapped(
        text, max_units=12.0, max_lines=1, base_color="&H00FFFFFF&", accent_color="&H0048D6FF&"
    )
    events.append(
        f"Dialogue: {layer_base + 2},{start_s},{end_s},TagText,,0,0,0,,"
        f"{{\\an5{txt_motion}\\fs{eff_font}\\fsp1.5\\bord1.2\\shad0.8}}{formatted}"
    )


def build_scene_ass(
    scene: Scene,
    font_family: str,
    *,
    duration_ms: int,
    tag_anchors: list[tuple],
    preview_at_ms: int | None = None,
) -> str | None:
    """Generate ASS script for scene captions, badge, editorial title, and panel tags."""
    captions = scene.effective_captions()
    has_editorial = scene.layout == "editorial_card" and bool(scene.editorial_title)
    if not captions and not scene.badge and not has_editorial and not tag_anchors:
        return None

    lines = _ass_header(720, 1280, font_family)
    animate = preview_at_ms is None and duration_ms >= 360
    full_end_ms = 1000 if preview_at_ms is not None else max(100, duration_ms)
    full_start = ass_time(0)
    full_end = ass_time(full_end_ms)

    # 1. Editorial card header title (dark charcoal + warm terracotta accent, gentle upward glide-in).
    if has_editorial and scene.editorial_title:
        title_text = scene.editorial_title
        plain_units = _visual_units(strip_emphasis(title_text))
        if scene.badge:
            title_fs = 34 if plain_units <= 11 else (30 if plain_units <= 15 else 26)
        else:
            title_fs = 40 if plain_units <= 11 else (34 if plain_units <= 15 else 28)
        formatted, line_cnt = format_ass_wrapped(
            title_text,
            max_units=11.0,
            max_lines=2,
            base_color="&H0022201E&",
            accent_color="&H002D6DC8&",
        )
        if scene.badge:
            cy = 252 if line_cnt == 1 else 248
        else:
            cy = 232 if line_cnt == 1 else 228
        if animate:
            in_ms = min(220, max(110, duration_ms // 5))
            out_ms = min(120, max(60, duration_ms // 8))
            title_anim = (
                f"\\move(360,{cy + 16},360,{cy},0,{in_ms})"
                f"\\fad({in_ms},{out_ms})"
            )
        else:
            title_anim = f"\\pos(360,{cy})"
        lines.append(
            f"Dialogue: 4,{full_start},{full_end},EditorialTitle,,0,0,0,,"
            f"{{\\an5{title_anim}\\fs{title_fs}}}{formatted}"
        )

    # 2. Panel tags (split_2/split_3 header bars, editorial_card, pip, and timed single+sub_shots).
    # Multi-panel tags stagger subtly left-to-right (90ms apart) with ease-out pop + fade.
    static_panel_idx = 0
    for item in tag_anchors:
        if item and item[0] == "header_bar":
            _, lx, ty, bw, bh, tag_text = item
            stagger_ms = static_panel_idx * 90 if animate else 0
            if stagger_ms > max(0, full_end_ms - 420):
                stagger_ms = 0
            static_panel_idx += 1
            _append_header_bar_events(
                lines,
                start_ms=stagger_ms,
                end_ms=full_end_ms,
                left_x=lx,
                top_y=ty,
                bar_w=bw,
                bar_h=bh,
                text=tag_text,
                animate=animate,
            )
            continue
        if len(item) == 6:
            cx, ty, max_w, tag_text, t_start, t_end = item
            ev_start_ms = max(0, int(t_start))
            ev_end_ms = max(ev_start_ms + 34, int(t_end))
        else:
            cx, ty, max_w, tag_text = item
            stagger_ms = static_panel_idx * 90 if animate else 0
            if stagger_ms > max(0, full_end_ms - 420):
                stagger_ms = 0
            ev_start_ms = stagger_ms
            ev_end_ms = full_end_ms
            static_panel_idx += 1
        _append_pill_events(
            lines,
            start_ms=ev_start_ms,
            end_ms=ev_end_ms,
            center_x=cx,
            top_y=ty,
            text=tag_text,
            max_w=max_w,
            animate=animate,
        )

    # 3. Top-left chapter marker (warm-gold index block + ivory-white high-contrast card, 3s auto fade-out).
    if scene.badge and (preview_at_ms is None or preview_at_ms < BADGE_DISPLAY_MS):
        chapter_num, chapter_title = split_chapter_badge(scene.badge)
        plain_title = strip_emphasis(chapter_title)
        title_units = _visual_units(plain_title)
        badge_fs = 32 if title_units <= 6 else (28 if title_units <= 9 else 24)
        card_h = 56
        radius = 12
        bx, by = DOUYIN_SAFE_LEFT + 4, DOUYIN_SAFE_TOP + 4
        if scene.layout == "editorial_card":
            by = DOUYIN_SAFE_TOP - 2
            card_h = 48
            badge_fs = min(badge_fs, 28)
        elif scene.layout in ("split_2", "split_3"):
            by = DOUYIN_SAFE_TOP + 2
            card_h = 54

        num_w = 56 if chapter_num else 10
        pad_left = 16 if chapter_num else 14
        pad_right = 20
        # ASS Fontsize is total line height; CJK glyph advance in YaHei/Noto is ~0.82 * fs.
        text_w = int(round(title_units * badge_fs * 0.84 + max(0, len(plain_title) - 1) * 1.4))
        card_w = max(num_w + 88, min(DOUYIN_SAFE_RIGHT - bx, num_w + pad_left + text_w + pad_right))

        card_path = ass_rounded_rect(card_w, card_h, radius)
        accent_path = ass_left_rounded_rect(num_w, card_h, radius)

        if preview_at_ms is not None:
            badge_start = full_start
            badge_end = full_end
            shadow_pos = f"\\pos({bx + 3},{by + 5})"
            card_pos = f"\\pos({bx},{by})"
            accent_pos = f"\\pos({bx},{by})"
            num_pos = f"\\pos({bx + num_w // 2},{by + card_h // 2})"
            txt_pos = f"\\pos({bx + num_w + pad_left},{by + card_h // 2})"
        else:
            badge_end_ms = min(full_end_ms, BADGE_DISPLAY_MS)
            badge_start = full_start
            badge_end = ass_time(badge_end_ms)
            if animate and badge_end_ms >= 360:
                in_ms = min(220, max(100, badge_end_ms // 6))
                out_ms = min(320, max(120, badge_end_ms // 6))
                dx = 26
                fad = f"\\fad({in_ms},{out_ms})"
                shadow_pos = f"\\move({bx + 3 - dx},{by + 5},{bx + 3},{by + 5},0,{in_ms}){fad}"
                card_pos = f"\\move({bx - dx},{by},{bx},{by},0,{in_ms}){fad}"
                accent_pos = f"\\move({bx - dx},{by},{bx},{by},0,{in_ms}){fad}"
                num_pos = f"\\move({bx + num_w // 2 - dx},{by + card_h // 2},{bx + num_w // 2},{by + card_h // 2},0,{in_ms}){fad}"
                txt_pos = (
                    f"\\move({bx + num_w + pad_left - dx},{by + card_h // 2},"
                    f"{bx + num_w + pad_left},{by + card_h // 2},0,{in_ms}){fad}"
                )
            else:
                shadow_pos = f"\\pos({bx + 3},{by + 5})"
                card_pos = f"\\pos({bx},{by})"
                accent_pos = f"\\pos({bx},{by})"
                num_pos = f"\\pos({bx + num_w // 2},{by + card_h // 2})"
                txt_pos = f"\\pos({bx + num_w + pad_left},{by + card_h // 2})"

        # Soft drop shadow lifting the ivory card cleanly off bright or dark backgrounds.
        lines.append(
            f"Dialogue: 9,{badge_start},{badge_end},Vector,,0,0,0,,"
            f"{{\\an7{shadow_pos}\\1c&H000000&\\1a&HA4&\\bord0\\shad0\\blur5\\p1}}{card_path}{{\\p0}}"
        )
        # High-opacity ivory-white card base (#FFFDF9 -> BGR &HF9FDFF&).
        lines.append(
            f"Dialogue: 10,{badge_start},{badge_end},Vector,,0,0,0,,"
            f"{{\\an7{card_pos}\\1c&HF9FDFF&\\1a&H0A&\\bord1.2\\3c&HCEDCE6&\\3a&H50&\\shad0\\p1}}{card_path}{{\\p0}}"
        )
        # Warm amber-gold left chapter block (#F6B73C -> BGR &H3CB7F6&).
        lines.append(
            f"Dialogue: 11,{badge_start},{badge_end},Vector,,0,0,0,,"
            f"{{\\an7{accent_pos}\\1c&H3CB7F6&\\1a&H00&\\bord0\\shad0\\p1}}{accent_path}{{\\p0}}"
        )
        if chapter_num:
            num_fs = 26 if card_h <= 50 else 29
            lines.append(
                f"Dialogue: 12,{badge_start},{badge_end},BadgeText,,0,0,0,,"
                f"{{\\an5{num_pos}\\fs{num_fs}\\b1\\fsp1.0\\c&H17191C&\\bord0\\shad0}}{ass_escape(chapter_num)}"
            )
        formatted_badge, _ = format_ass_wrapped(
            chapter_title,
            max_units=14.0,
            max_lines=1,
            base_color="&H0017191C&",
            accent_color="&H00175AC8&",
        )
        lines.append(
            f"Dialogue: 12,{badge_start},{badge_end},BadgeText,,0,0,0,,"
            f"{{\\an4{txt_pos}\\fs{badge_fs}\\fsp1.2\\bord0\\shad0}}{formatted_badge}"
        )

    # 4. Timed captions with *keyword* warm-gold emphasis, Douyin safe-zone positioning & crisp micro-pop.
    if captions:
        pos_map = {
            "upper": (8, 360, 236),
            "middle": (5, 360, 560),
            "lower": (2, 360, DOUYIN_SAFE_BOTTOM),
        }
        an, px, py = pos_map[scene.line]
        if scene.layout == "editorial_card" and scene.line == "lower":
            py = 918
        elif scene.layout == "editorial_card" and scene.line == "upper":
            py = 330

        for idx, cap in enumerate(captions):
            c_start = max(0, cap.start_ms)
            if cap.end_ms is not None:
                c_end = min(duration_ms, cap.end_ms)
            elif idx + 1 < len(captions):
                c_end = min(duration_ms, captions[idx + 1].start_ms)
            else:
                c_end = duration_ms
            if c_end <= c_start:
                continue

            if preview_at_ms is not None:
                if not (c_start <= preview_at_ms < c_end or (idx == len(captions) - 1 and preview_at_ms == c_end)):
                    continue
                d_start, d_end = full_start, full_end
                cap_anim = ""
            else:
                d_start, d_end = ass_time(c_start), ass_time(c_end)
                cap_dur = c_end - c_start
                if cap_dur >= 240:
                    fin = min(120, max(60, cap_dur // 5))
                    fout = min(75, max(40, cap_dur // 7))
                    pop_ms = min(140, max(80, cap_dur // 4))
                    cap_anim = (
                        f"\\fad({fin},{fout})"
                        f"\\fscx96\\fscy96\\t(0,{pop_ms},0.45,\\fscx100\\fscy100)"
                    )
                else:
                    cap_anim = ""

            plain_units = _visual_units(strip_emphasis(cap.text))
            cap_fs = 42 if plain_units <= 10 else (38 if plain_units <= 20 else 34)
            formatted_cap, _ = format_ass_wrapped(
                cap.text,
                max_units=11.0,
                max_lines=3,
                base_color="&H00FFFFFF&",
                accent_color="&H0048D6FF&",
            )
            lines.append(
                f"Dialogue: 20,{d_start},{d_end},Caption,,0,0,0,,"
                f"{{\\an{an}\\pos({px},{py}){cap_anim}\\fs{cap_fs}}}{formatted_cap}"
            )

    return "\n".join(lines) + "\n"


def build_cover_ass(cover: Cover, font_family: str, *, studio_light: bool = False) -> str:
    """Build 1080x1440 4-layer magazine cover ASS typography.

    When `studio_light=True` (AI-cleaned light cream backdrop with top 28% whitespace),
    renders clean dark-ink editorial typography strictly inside the top safe zone so it
    never overlaps the model's head or the right-side standalone product visual.
    """
    if studio_light:
        return _build_studio_cover_ass(cover, font_family)
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1440",
        "ScaledBorderAndShadow: yes",
        "WrapStyle: 2",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Kicker,{font_family},30,&H00D4EBFA,&H000000FF,&H00121212,&H60000000,"
        "-1,0,0,0,100,100,4,0,1,1.2,0.8,5,0,0,0,1",
        f"Style: Headline,{font_family},86,&H00FFFFFF,&H000000FF,&H00141414,&H88000000,"
        "-1,0,0,0,100,100,2,0,1,4.5,3.2,2,64,64,0,1",
        f"Style: Subheadline,{font_family},44,&H0048D6FF,&H000000FF,&H00141414,&H88000000,"
        "-1,0,0,0,100,100,1.5,0,1,3.0,2.0,2,64,64,0,1",
        f"Style: Note,{font_family},30,&H00EAE6DF,&H000000FF,&H00141414,&H70000000,"
        "0,0,0,0,100,100,1.0,0,1,1.8,1.0,5,0,0,0,1",
        f"Style: Vector,{font_family},20,&H00141414,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    t0, t1 = "0:00:00.00", "0:00:02.00"

    headline_src = cover.headline or cover.title
    h_units = _visual_units(strip_emphasis(headline_src))
    if h_units <= 8:
        h_fs = 92
    elif h_units <= 12:
        h_fs = 82
    elif h_units <= 18:
        h_fs = 74
    else:
        h_fs = 66
    headline_fmt, h_lines = format_ass_wrapped(
        headline_src,
        max_units=9.8,
        max_lines=3,
        base_color="&H00FFFFFF&",
        accent_color="&H0048D6FF&",
    )

    sub_fmt = ""
    sub_lines = 0
    sub_fs = 44
    if cover.subheadline:
        su = _visual_units(strip_emphasis(cover.subheadline))
        sub_fs = 44 if su <= 15 else 38
        sub_fmt, sub_lines = format_ass_wrapped(
            cover.subheadline,
            max_units=15.5,
            max_lines=2,
            base_color="&H0048D6FF&",
            accent_color="&H00FFFFFF&",
        )

    def add_kicker(top_y: int) -> int:
        if not cover.brand_kicker:
            return top_y
        k_plain = strip_emphasis(cover.brand_kicker)
        k_units = _visual_units(k_plain)
        k_fs = 28 if k_units <= 14 else 24
        kw = max(180, min(880, int(round(k_units * (k_fs + 4) + 64))))
        kh = 54
        kx = (1080 - kw) // 2
        rect = ass_rounded_rect(kw, kh, kh // 2)
        lines.append(
            f"Dialogue: 4,{t0},{t1},Vector,,0,0,0,,"
            f"{{\\an7\\pos({kx},{top_y})\\1c&H141210&\\1a&H3C&\\bord1.5\\3c&H7AD4F5&\\3a&H68&\\shad0\\p1}}{rect}{{\\p0}}"
        )
        k_fmt, _ = format_ass_wrapped(
            cover.brand_kicker, max_units=20.0, max_lines=1, base_color="&H00D4EBFA&", accent_color="&H0048D6FF&"
        )
        lines.append(
            f"Dialogue: 5,{t0},{t1},Kicker,,0,0,0,,"
            f"{{\\an5\\pos(540,{top_y + kh // 2})\\fs{k_fs}}}{k_fmt}"
        )
        return top_y + kh + 24

    def add_note(center_y: int) -> None:
        if not cover.caption_note:
            return
        n_plain = strip_emphasis(cover.caption_note)
        n_units = _visual_units(n_plain)
        n_fs = 30 if n_units <= 20 else 25
        nw = max(220, min(920, int(round(n_units * (n_fs + 1) + 56))))
        nh = 52
        nx = (1080 - nw) // 2
        ny = center_y - nh // 2
        rect = ass_rounded_rect(nw, nh, 12)
        lines.append(
            f"Dialogue: 6,{t0},{t1},Vector,,0,0,0,,"
            f"{{\\an7\\pos({nx},{ny})\\1c&H181614&\\1a&H48&\\bord1\\3c&HFFFFFF&\\3a&HA8&\\shad0\\p1}}{rect}{{\\p0}}"
        )
        n_fmt, _ = format_ass_wrapped(
            cover.caption_note, max_units=24.0, max_lines=1, base_color="&H00EAE6DF&", accent_color="&H0048D6FF&", bold=False
        )
        lines.append(
            f"Dialogue: 7,{t0},{t1},Note,,0,0,0,,"
            f"{{\\an5\\pos(540,{center_y})\\fs{n_fs}}}{n_fmt}"
        )

    if cover.line == "lower":
        add_kicker(76)

        cursor_y = 1368
        if cover.caption_note:
            add_note(cursor_y - 26)
            cursor_y -= 78
        if sub_fmt:
            lines.append(
                f"Dialogue: 12,{t0},{t1},Subheadline,,0,0,0,,"
                f"{{\\an2\\pos(540,{cursor_y})\\fs{sub_fs}}}{sub_fmt}"
            )
            cursor_y -= sub_lines * int(sub_fs * 1.24) + 22
        lines.append(
            f"Dialogue: 14,{t0},{t1},Headline,,0,0,0,,"
            f"{{\\an2\\pos(540,{cursor_y})\\fs{h_fs}}}{headline_fmt}"
        )
    else:
        cursor_y = add_kicker(76)
        lines.append(
            f"Dialogue: 14,{t0},{t1},Headline,,0,0,0,,"
            f"{{\\an8\\pos(540,{cursor_y})\\fs{h_fs}}}{headline_fmt}"
        )
        cursor_y += h_lines * int(h_fs * 1.18) + 22
        if sub_fmt:
            lines.append(
                f"Dialogue: 12,{t0},{t1},Subheadline,,0,0,0,,"
                f"{{\\an8\\pos(540,{cursor_y})\\fs{sub_fs}}}{sub_fmt}"
            )
        if cover.caption_note:
            add_note(1342)

    return "\n".join(lines) + "\n"


def _build_studio_cover_ass(cover: Cover, font_family: str) -> str:
    """Airy editorial typography placed cleanly in the top 26% whitespace of a light AI backdrop."""
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1440",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # ASS colors are &HAABBGGRR&
        f"Style: StudioKicker,{font_family},28,&H00505F70&,&H000000FF,&H00F6F2EB&,&H00000000,"
        "-1,0,0,0,100,100,4,0,1,0,0,5,0,0,0,1",
        f"Style: StudioHeadline,{font_family},86,&H00171B20&,&H000000FF,&H00F6F2EB&,&H30000000,"
        "-1,0,0,0,100,100,2.5,0,1,0,0,8,56,56,0,1",
        f"Style: StudioSub,{font_family},34,&H00D4E9FA&,&H000000FF,&H00141414&,&H00000000,"
        "-1,0,0,0,100,100,2,0,1,0,0,5,0,0,0,1",
        f"Style: StudioNote,{font_family},26,&H00EDEAE5&,&H000000FF,&H00141414&,&H00000000,"
        "0,0,0,0,100,100,1.2,0,1,0,0,5,0,0,0,1",
        f"Style: Vector,{font_family},20,&H00141414,&H000000FF,&H00000000,&H00000000,"
        "0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    t0, t1 = "0:00:00.00", "0:00:02.00"

    cursor_y = 34
    # 1. Subtle eyebrow kicker with thin side accents (no heavy dark box)
    if cover.brand_kicker:
        k_plain = strip_emphasis(cover.brand_kicker)
        k_units = _visual_units(k_plain)
        k_fs = 24 if k_units <= 16 else 21
        k_fmt, _ = format_ass_wrapped(
            cover.brand_kicker,
            max_units=22.0,
            max_lines=1,
            base_color="&H00546272&",
            accent_color="&H002F5AA8&",
        )
        kw = int(round(k_units * (k_fs + 3.4)))
        line_y = cursor_y + k_fs // 2
        left_x = max(72, 540 - kw // 2 - 44)
        right_x = min(972, 540 + kw // 2 + 14)
        bar = ass_rounded_rect(28, 2, 1)
        if right_x > 540 + kw // 2 + 6 and left_x < 540 - kw // 2 - 18:
            lines.append(
                f"Dialogue: 4,{t0},{t1},Vector,,0,0,0,,"
                f"{{\\an7\\pos({left_x},{line_y})\\1c&H8FA0B0&\\1a&H55&\\bord0\\shad0\\p1}}{bar}{{\\p0}}"
            )
            lines.append(
                f"Dialogue: 4,{t0},{t1},Vector,,0,0,0,,"
                f"{{\\an7\\pos({right_x},{line_y})\\1c&H8FA0B0&\\1a&H55&\\bord0\\shad0\\p1}}{bar}{{\\p0}}"
            )
        lines.append(
            f"Dialogue: 6,{t0},{t1},StudioKicker,,0,0,0,,"
            f"{{\\an5\\pos(540,{line_y})\\fs{k_fs}}}{k_fmt}"
        )
        cursor_y += k_fs + 14

    # 2. Crisp dark-ink bold headline strictly inside top whitespace (fits 1 line up to 11 chars)
    headline_src = cover.headline or cover.title
    h_units = _visual_units(strip_emphasis(headline_src))
    if h_units <= 8.5:
        h_fs = 88
        max_u = 10.5
    elif h_units <= 11.0:
        h_fs = 78
        max_u = 11.5
    elif h_units <= 14.0:
        h_fs = 66
        max_u = 14.2
    else:
        h_fs = 60
        max_u = 11.0
    headline_fmt, h_lines = format_ass_wrapped(
        headline_src,
        max_units=max_u,
        max_lines=2,
        base_color="&H00171B20&",
        accent_color="&H0029569E&",
    )
    lines.append(
        f"Dialogue: 12,{t0},{t1},StudioHeadline,,0,0,0,,"
        f"{{\\an8\\pos(540,{cursor_y})\\fs{h_fs}}}{headline_fmt}"
    )
    cursor_y += h_lines * int(h_fs * 1.08) + 12

    # 3. Refined dark-espresso editorial pill for subheadline (compact, finishes above y <= 216 for 1-line title)
    if cover.subheadline:
        su = _visual_units(strip_emphasis(cover.subheadline))
        sub_fs = 31 if su <= 14 else (27 if su <= 18 else 24)
        sub_fmt, _ = format_ass_wrapped(
            cover.subheadline,
            max_units=20.0,
            max_lines=1,
            base_color="&H00DCEAF8&",
            accent_color="&H007FD2FA&",
        )
        pw = max(220, min(840, int(round(su * (sub_fs * 0.96 + 2.0) + 56))))
        ph = sub_fs + 18
        px = (1080 - pw) // 2
        py = cursor_y
        pill = ass_rounded_rect(pw, ph, ph // 2)
        lines.append(
            f"Dialogue: 10,{t0},{t1},Vector,,0,0,0,,"
            f"{{\\an7\\pos({px},{py})\\1c&H1D2026&\\1a&H14&\\bord0\\shad0\\p1}}{pill}{{\\p0}}"
        )
        lines.append(
            f"Dialogue: 11,{t0},{t1},StudioSub,,0,0,0,,"
            f"{{\\an5\\pos(540,{py + ph // 2})\\fs{sub_fs}}}{sub_fmt}"
        )

    # 4. Ultra-sleek translucent bottom micro-pill anchored at lower edge (clears shoes/hem)
    if cover.caption_note:
        n_plain = strip_emphasis(cover.caption_note)
        n_units = _visual_units(n_plain)
        n_fs = 24 if n_units <= 20 else 21
        nw = max(190, min(780, int(round(n_units * (n_fs * 0.94 + 1.2) + 46))))
        nh = 40
        nx = (1080 - nw) // 2
        ny = 1396 - nh // 2
        rect = ass_rounded_rect(nw, nh, nh // 2)
        lines.append(
            f"Dialogue: 8,{t0},{t1},Vector,,0,0,0,,"
            f"{{\\an7\\pos({nx},{ny})\\1c&H1A1D22&\\1a&H34&\\bord1\\3c&HFFFFFF&\\3a&HB8&\\shad0\\p1}}{rect}{{\\p0}}"
        )
        n_fmt, _ = format_ass_wrapped(
            cover.caption_note,
            max_units=26.0,
            max_lines=1,
            base_color="&H00F2EFEA&",
            accent_color="&H0080D4FA&",
            bold=False,
        )
        lines.append(
            f"Dialogue: 9,{t0},{t1},StudioNote,,0,0,0,,"
            f"{{\\an5\\pos(540,1396)\\fs{n_fs}}}{n_fmt}"
        )

    return "\n".join(lines) + "\n"
