"""Finecut v2 rendering & creative resource engine tests (zero heavy deps, zero cloud calls)."""
from __future__ import annotations

import json
import math
import shutil
import wave
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.domain import Asset
from app.finecut.media import LEVEL_FILTER, Renderer, _build_scene_ass, audible, digest
from app.finecut.protocol import (
    CleanBox,
    Cover,
    Cut,
    Scene,
    Shot,
    SubShot,
    TimedCaption,
    frames,
)
from app.finecut.resources import (
    ass_font_info,
    check_cjk_font,
    check_font_glyphs,
    resolve_library_track,
    scan_music_directory,
    synthesize_sfx,
    synthesize_warm_bed,
)
from app.media.processing import import_asset, run_process


def _require_ffmpeg():
    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe on PATH")
    return s


def _make_synthetic_clip(path: Path, ffmpeg: str, duration_s: int = 8, freq: int = 330):
    run_process([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=720x1280:rate=30:duration={duration_s}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration_s}",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        str(path),
    ])


def _probe(ffprobe: str, path: Path) -> dict:
    raw = run_process([
        ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path),
    ])
    return json.loads(raw)


def test_resources_fonts_warm_beds_sfx_and_library_scan(tmp_path):
    base = _require_ffmpeg()
    font_path, family = check_cjk_font()
    assert font_path.is_file() and family
    fonts_dir, ass_family = ass_font_info()
    assert fonts_dir.is_dir() and ass_family == family
    # Normal CJK + ASCII characters must not be flagged missing; private-use char should be flagged.
    assert check_font_glyphs("白色羽绒服收腰叠穿170cm穿2码", font_path) == []
    assert "\ue001" in check_font_glyphs("正常\ue001测试", font_path)

    # Multi-voice warm chord beds (pulse & breeze) must be stereo 48kHz WAV and audible.
    for style in ("pulse", "breeze"):
        bed = tmp_path / f"{style}.wav"
        synthesize_warm_bed(style, bed, duration_s=4.0)
        assert bed.is_file() and bed.stat().st_size > 100_000
        with wave.open(str(bed), "rb") as wf:
            assert wf.getnchannels() == 2
            assert wf.getframerate() == 48000
            assert abs(wf.getnframes() / 48000 - 4.0) < 0.05
        meta = run_process([
            base.ffmpeg, "-v", "error", "-i", str(bed), "-af", LEVEL_FILTER, "-f", "null", "-",
        ])
        assert audible(meta), f"{style} warm bed should be clearly audible"

    for sfx_kind in ("whoosh", "pop", "chime"):
        sfx = tmp_path / f"{sfx_kind}.wav"
        synthesize_sfx(sfx_kind, sfx)
        assert sfx.is_file() and sfx.stat().st_size > 4000

    # Local music library scan & path-traversal protection
    lib_dir = tmp_path / "bgm_library"
    sub_dir = lib_dir / "warm"
    sub_dir.mkdir(parents=True)
    synthesize_warm_bed("breeze", lib_dir / "track_a.wav", duration_s=3.0)
    synthesize_warm_bed("pulse", sub_dir / "track_b.wav", duration_s=2.5)
    (lib_dir / "readme.txt").write_text("ignore me", encoding="utf-8")

    tracks = scan_music_directory(lib_dir, base.ffmpeg, base.ffprobe)
    assert len(tracks) == 2
    names = {t["name"] for t in tracks}
    assert names == {"track_a.wav", "track_b.wav"}
    for t in tracks:
        assert t["id"].startswith("lib_")
        assert t["duration_ms"] >= 2000
        assert t["rms_db"] is not None and math.isfinite(t["rms_db"])
        resolved = resolve_library_track(lib_dir, t["id"])
        assert resolved.is_file() and resolved.resolve().is_relative_to(lib_dir.resolve())

    # Reject path traversal / bad IDs
    with pytest.raises(ValueError):
        resolve_library_track(lib_dir, "../track_a.wav")
    with pytest.raises(ValueError):
        resolve_library_track(lib_dir, "lib_000000000000")


def test_renderer_v2_all_layouts_captions_cover_preview_and_crossfade(tmp_path):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    clip_a = tmp_path / "src_a.mp4"
    clip_b = tmp_path / "src_b.mp4"
    _make_synthetic_clip(clip_a, base.ffmpeg, duration_s=8, freq=330)
    _make_synthetic_clip(clip_b, base.ffmpeg, duration_s=8, freq=440)
    assets = {
        0: import_asset(clip_a, settings),
        1: import_asset(clip_b, settings),
    }
    renderer = Renderer(settings, assets, lambda: None, tmp_path / "cache")

    scenes = [
        # 1. single + 2D zoom + push_in + clean_boxes + sub_shots + multi timed captions with *emphasis* + badge
        Scene(
            voice=Shot(source=0, start=0),
            duration=2400,
            layout="single",
            panels=[
                Shot(
                    source=0,
                    start=0,
                    focus_x=48,
                    focus_y=36,
                    zoom=1.35,
                    push_in=0.12,
                    tag="实穿正面",
                    clean_boxes=[CleanBox(x=75, y=5, w=20, h=12, mode="delogo")],
                )
            ],
            sub_shots=[
                SubShot(
                    offset_ms=1100,
                    shot=Shot(source=1, start=500, focus_x=52, focus_y=42, zoom=1.25, push_in=0.08, tag="近景细节"),
                )
            ],
            captions=[
                TimedCaption(start_ms=0, end_ms=1150, text="白色配上这个*大毛领*"),
                TimedCaption(start_ms=1200, end_ms=2350, text="收腰显瘦*不臃肿*"),
            ],
            badge="170cm 实穿2码",
            line="lower",
            evidence="正面实穿与近景切镜",
        ),
        # 2. split_2 with rounded tags
        Scene(
            voice=Shot(source=0, start=2500),
            duration=1500,
            layout="split_2",
            panels=[
                Shot(source=0, start=2500, focus_x=45, focus_y=45, zoom=1.15, tag="正面"),
                Shot(source=1, start=1000, focus_x=55, focus_y=45, zoom=1.15, tag="背面"),
            ],
            caption="正背*同屏对比*遮胯效果",
            line="lower",
            evidence="双分屏正背对照",
        ),
        # 3. split_3 with 3 tags
        Scene(
            voice=Shot(source=0, start=4000),
            duration=1200,
            layout="split_3",
            panels=[
                Shot(source=0, start=100, focus_x=50, focus_y=45, zoom=1.1, tag="白色"),
                Shot(source=1, start=200, focus_x=50, focus_y=45, zoom=1.1, tag="黑色"),
                Shot(source=0, start=2000, focus_x=50, focus_y=45, zoom=1.1, tag="雾蓝"),
            ],
            caption="三色上身*一眼看清*",
            line="lower",
            evidence="三色同步对照",
        ),
        # 4. editorial_card with top title bar
        Scene(
            voice=Shot(source=0, start=5200),
            duration=1200,
            layout="editorial_card",
            editorial_title="厚毛衣叠穿余量对照",
            panels=[
                Shot(source=0, start=3000, focus_x=50, focus_y=40, zoom=1.2, tag="拉链实拍"),
                Shot(source=1, start=2500, focus_x=50, focus_y=40, zoom=1.2, tag="门襟细节"),
            ],
            caption="内搭厚毛衣也*不紧绷*",
            line="lower",
            evidence="留白对照卡实拍",
        ),
        # 5. pip picture-in-picture detail overlay
        Scene(
            voice=Shot(source=1, start=3500),
            duration=1200,
            layout="pip",
            panels=[
                Shot(source=0, start=4000, focus_x=50, focus_y=50, zoom=1.0),
                Shot(source=1, start=3500, focus_x=50, focus_y=35, zoom=1.5, tag="毛领特写"),
            ],
            caption="可拆卸*大狐狸毛领*",
            line="lower",
            evidence="全身搭配毛领画中画",
        ),
    ]

    cover = Cover(
        shot=Shot(source=0, start=1000, focus_x=48, focus_y=35, zoom=1.2),
        title="白色羽绒服 收腰也能叠穿？",
        brand_kicker="独束大码 · 雪山物语",
        headline="白色*羽绒服*",
        subheadline="收腰也能*叠穿*？",
        caption_note="170cm 实穿 2 码",
        line="lower",
    )

    cut = Cut(
        angle="显瘦叠穿实拍",
        title="白色收腰羽绒服实拍",
        publish_title="白色收腰羽绒服上身实拍，170穿2码显瘦不紧绷",
        publish_body="正面背面实穿对照，可拆卸大毛领与窄绗缝细节全展示。",
        hashtags=["#雪山物语", "#显瘦羽绒服", "#冬季穿搭"],
        music="pulse",
        scenes=scenes,
        cover=cover,
        changes="v2 全布局渲染验证",
        alternatives=[],
    )

    # Preview single frame before full export (used by preview_scene_frame tool)
    preview_jpg = renderer.render_scene_preview(scenes[0], at_ms=1300)
    assert preview_jpg.is_file() and preview_jpg.stat().st_size > 2000
    prev_info = _probe(base.ffprobe, preview_jpg)
    pv = next(s for s in prev_info["streams"] if s["codec_type"] == "video")
    assert (pv["width"], pv["height"]) == (540, 960)

    # Micro-animation contract: video render emits move/fade/ease-out tags & staggered panel tags;
    # single-frame preview stays static/opaque (no \fad/\move).
    ed_scene = scenes[3]
    ed_anchors = [(189, 278, 310, "拉链实拍"), (531, 278, 310, "门襟细节")]
    anim_ass = _build_scene_ass(ed_scene, "Microsoft YaHei", duration_ms=1200, tag_anchors=ed_anchors)
    assert anim_ass is not None
    assert "\\move(" in anim_ass and "\\fad(" in anim_ass and "\\t(0," in anim_ass
    assert "0:00:00.09" in anim_ass  # second panel tag staggered by 90ms
    static_ass = _build_scene_ass(
        ed_scene, "Microsoft YaHei", duration_ms=1200, tag_anchors=ed_anchors, preview_at_ms=0
    )
    assert static_ass is not None
    assert "\\move(" not in static_ass and "\\fad(" not in static_ass

    # Full 9:16 render + 3:4 4-layer gradient cover
    out_dir = tmp_path / "out_v2"
    video, cover_jpg = renderer.render(cut, None, out_dir)
    assert video.is_file() and cover_jpg.is_file()
    assert renderer.voice_audible is True
    assert renderer.audible_mix(video) is True

    vinfo = _probe(base.ffprobe, video)
    streams = {s["codec_type"]: s for s in vinfo["streams"]}
    assert (streams["video"]["width"], streams["video"]["height"], streams["video"]["codec_name"]) == (720, 1280, "h264")
    assert streams["audio"]["codec_name"] == "aac"
    expected_s = sum(frames(s) for s in scenes) / 30.0
    assert abs(float(streams["video"]["duration"]) - expected_s) < 0.09
    assert abs(float(streams["audio"]["duration"]) - expected_s) < 0.09

    cinfo = _probe(base.ffprobe, cover_jpg)
    cv = next(s for s in cinfo["streams"] if s["codec_type"] == "video")
    assert (cv["width"], cv["height"]) == (1080, 1440)

    # B4: Renderer MUST run check_font_glyphs before rendering cover or segment and reject missing glyphs.
    bad_cover = Cover(shot=Shot(source=0, start=0), title="含缺字\ue001封面")
    with pytest.raises(ValueError, match="无法渲染"):
        renderer.frame(bad_cover.shot, bad_cover)
    bad_scene = Scene(
        voice=Shot(source=0, start=0),
        duration=1000,
        panels=[Shot(source=0, start=0)],
        caption="含缺字\ue001字幕",
        line="lower",
        evidence="缺字预检",
    )
    with pytest.raises(ValueError, match="无法渲染"):
        renderer.segment(bad_scene)

    # Regression: 6+ scenes with loudnorm + acrossfade + mixed silent B-roll must NOT drift audio duration > 90ms.
    six_scenes = [
        Scene(
            voice=Shot(source=0, start=(i % 4) * 1500) if i != 1 else None,
            duration=1800 if i != 1 else 2200,
            layout="single",
            panels=[Shot(source=0, start=(i % 4) * 1500, focus_x=50, focus_y=45, zoom=1.2)],
            caption=f"第{i + 1}镜实拍",
            line="lower",
            evidence=f"6镜回归{i + 1}",
        )
        for i in range(6)
    ]
    cut_six = Cut(
        angle="六镜响度与交叉淡化同步校验",
        title="六镜同步",
        music="pulse",
        scenes=six_scenes,
        cover=cover,
        changes="loudnorm 零漂移回归",
        alternatives=[],
    )
    vid6, _ = renderer.render(cut_six, None, tmp_path / "out_six")
    info6 = _probe(base.ffprobe, vid6)
    s6 = {s["codec_type"]: s for s in info6["streams"]}
    expected6 = sum(frames(s) for s in six_scenes) / 30.0
    assert abs(float(s6["video"]["duration"]) - expected6) < 0.05
    assert abs(float(s6["audio"]["duration"]) - expected6) < 0.05


def test_real_07_and_04_offline_v2_renders():
    """Render real 07 (雪山物语) and 04 (暖绒小蛮腰) excerpts offline with v2 FFmpeg engine."""
    base = _require_ffmpeg()
    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / ".scratch" / "commerce-finecut" / "examples" / "manifest.json"
    if not manifest_path.is_file():
        pytest.skip("local 07/04 sample manifest not present")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    path_07 = Path(manifest["07"]["original"])
    path_04 = Path(manifest["04"]["original"])
    if not (path_07.is_file() and path_04.is_file()):
        pytest.skip("local 07/04 source videos not present on disk")

    render_root = repo_root / ".scratch" / "commerce-finecut-v2" / "renders"
    render_root.mkdir(parents=True, exist_ok=True)
    settings = Settings(render_root / "_work", base.ffmpeg, base.ffprobe)

    # ---- 07 雪山物语 ----
    asset_07 = import_asset(path_07, settings)
    renderer_07 = Renderer(settings, {0: asset_07}, lambda: None, render_root / "_cache_07")
    cut_07 = Cut(
        angle="雪山物语白色收腰与叠穿实拍",
        title="白色羽绒服收腰也能叠穿？",
        publish_title="白色收腰羽绒服实拍上身，170穿2码显瘦不紧绷",
        publish_body="大狐狸毛领、窄绗缝收腰版型与正背对比实拍。",
        hashtags=["#雪山物语", "#白色羽绒服", "#大码女装穿搭"],
        music="breeze",
        scenes=[
            Scene(
                voice=Shot(source=0, start=530110),
                duration=1613,
                layout="single",
                panels=[Shot(source=0, start=530860, focus_x=45, focus_y=36, zoom=1.35, push_in=0.10)],
                captions=[TimedCaption(start_ms=0, end_ms=1600, text="白色配上这个*大毛领*")],
                badge="雪山物语 · 实拍",
                line="lower",
                evidence="07 开场大毛领推近",
            ),
            Scene(
                voice=Shot(source=0, start=535734),
                duration=1890,
                layout="single",
                panels=[Shot(source=0, start=535734, focus_x=45, focus_y=35, zoom=1.42, push_in=0.06)],
                sub_shots=[
                    SubShot(offset_ms=950, shot=Shot(source=0, start=590810, focus_x=47, focus_y=40, zoom=1.25, push_in=0.05)),
                ],
                captions=[
                    TimedCaption(start_ms=0, end_ms=920, text="有种*韩剧女主*的氛围感"),
                    TimedCaption(start_ms=950, end_ms=1880, text="近看*窄绗缝*更显瘦"),
                ],
                line="lower",
                evidence="07 段内多补镜切换",
            ),
            Scene(
                voice=Shot(source=0, start=858086),
                duration=2200,
                layout="editorial_card",
                editorial_title="170cm 穿 2 码 · 正背上身对照",
                panels=[
                    Shot(source=0, start=858086, focus_x=47, focus_y=55, zoom=1.42, tag="正面显腰"),
                    Shot(source=0, start=326070, focus_x=46, focus_y=52, zoom=1.40, tag="背面遮胯"),
                ],
                captions=[TimedCaption(start_ms=0, end_ms=2150, text="收腰版型*遮胯不紧绷*")],
                line="lower",
                evidence="07 正背对照卡",
            ),
        ],
        cover=Cover(
            shot=Shot(source=0, start=735160, focus_x=46, focus_y=36, zoom=1.22),
            title="白色羽绒服 收腰也能叠穿？",
            brand_kicker="独束大码 · 雪山物语",
            headline="白色*羽绒服*",
            subheadline="收腰也能*叠穿*？",
            caption_note="170cm 实穿 2 码",
            line="lower",
        ),
        changes="07 离线实片 v2 渲染校验",
        alternatives=[],
    )
    v07, c07 = renderer_07.render(cut_07, None, render_root / "07")
    assert v07.is_file() and c07.is_file()
    assert renderer_07.voice_audible is True
    assert renderer_07.audible_mix(v07) is True
    p07 = _probe(base.ffprobe, v07)
    s07 = {s["codec_type"]: s for s in p07["streams"]}
    assert (s07["video"]["width"], s07["video"]["height"], s07["video"]["codec_name"]) == (720, 1280, "h264")
    assert s07["audio"]["codec_name"] == "aac"
    pc07 = _probe(base.ffprobe, c07)
    assert (pc07["streams"][0]["width"], pc07["streams"][0]["height"]) == (1080, 1440)

    # ---- 04 暖绒小蛮腰 ----
    asset_04 = import_asset(path_04, settings)
    renderer_04 = Renderer(settings, {0: asset_04}, lambda: None, render_root / "_cache_04")
    cut_04 = Cut(
        angle="暖绒小蛮腰戴帽开场与三色实拍",
        title="暖绒小蛮腰三色上身实拍",
        publish_title="暖绒小蛮腰大毛领派克羽绒服，三色上身一眼选色",
        publish_body="抬手戴帽开场，白黑蓝三色同屏对照加门襟细节画中画。",
        hashtags=["#暖绒小蛮腰", "#派克羽绒服", "#三色对比"],
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=970667),
                duration=1373,
                layout="single",
                panels=[Shot(source=0, start=961870, focus_x=45, focus_y=34, zoom=1.32, push_in=0.10)],
                captions=[TimedCaption(start_ms=0, end_ms=1350, text="把这个*大帽子*一戴")],
                badge="暖绒小蛮腰",
                line="lower",
                evidence="04 戴帽开场声画分离补镜",
            ),
            Scene(
                voice=Shot(source=0, start=972835),
                duration=2100,
                layout="split_3",
                panels=[
                    Shot(source=0, start=152570, focus_x=48, focus_y=45, zoom=1.25, tag="白色"),
                    Shot(source=0, start=936300, focus_x=49, focus_y=42, zoom=1.25, tag="黑色"),
                    Shot(source=0, start=543510, focus_x=50, focus_y=42, zoom=1.25, tag="雾蓝"),
                ],
                captions=[TimedCaption(start_ms=0, end_ms=2050, text="白黑蓝三色*同屏对比*")],
                line="lower",
                evidence="04 三色同步三分屏",
            ),
            Scene(
                voice=Shot(source=0, start=975000),
                duration=1800,
                layout="pip",
                panels=[
                    Shot(source=0, start=544330, focus_x=49, focus_y=48, zoom=1.24),
                    Shot(source=0, start=153050, focus_x=47, focus_y=52, zoom=1.85, tag="版型特写"),
                ],
                captions=[TimedCaption(start_ms=0, end_ms=1750, text="修身显瘦*不挑身材*")],
                line="lower",
                evidence="04 全身加细节画中画",
            ),
        ],
        cover=Cover(
            shot=Shot(source=0, start=971950, focus_x=48, focus_y=36, zoom=1.25),
            title="暖绒小蛮腰 三色怎么选？",
            brand_kicker="独束女装 · 暖绒小蛮腰",
            headline="大毛领*派克羽绒*",
            subheadline="白黑蓝*三色怎么选*？",
            caption_note="修身显瘦 · 可拆毛领",
            line="lower",
        ),
        changes="04 离线实片 v2 渲染校验",
        alternatives=[],
    )
    v04, c04 = renderer_04.render(cut_04, None, render_root / "04")
    assert v04.is_file() and c04.is_file()
    assert renderer_04.voice_audible is True
    assert renderer_04.audible_mix(v04) is True
    p04 = _probe(base.ffprobe, v04)
    s04 = {s["codec_type"]: s for s in p04["streams"]}
    assert (s04["video"]["width"], s04["video"]["height"], s04["video"]["codec_name"]) == (720, 1280, "h264")
    assert s04["audio"]["codec_name"] == "aac"
    pc04 = _probe(base.ffprobe, c04)
    assert (pc04["streams"][0]["width"], pc04["streams"][0]["height"]) == (1080, 1440)
    assert digest(v07) != digest(v04)
