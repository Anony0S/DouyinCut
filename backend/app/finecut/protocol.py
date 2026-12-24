"""Finecut v2 frozen data contract.

The model may only select bounded media references, composition/layout options,
and verified speech indices—never arbitrary commands, file paths, or code.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator

from ..core.domain import Model
from .claims import risky_claim

PROTOCOL_VERSION = "finecut-v2"

ALLOWED_REVIEW_KEY_SLOTS = frozenset({
    "finecut_review_api_key",
    "asr_api_key",
    "llm_api_key",
})


def is_bailian_url(url: str) -> bool:
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return (
        host == "dashscope.aliyuncs.com"
        or host.endswith(".dashscope.aliyuncs.com")
        or host.endswith(".aliyuncs.com")
    )

Text = Annotated[str, Field(min_length=1, max_length=300)]
# Denylist control chars & FFmpeg/shell syntax delimiters so normal Unicode/fullwidth
# punctuation (e.g. ＋, 「」, ℃, ｜) and *emphasis* markers never trip validation.
LABEL_FORBIDDEN = (
    "\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\x0c\r\x0e\x0f"
    "\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f"
    "\x7f'\"\\:=;[]{}$`<>"
)
_LABEL_PATTERN = r"^[^\x00-\x1f\x7f'\"\\:=;\[\]{}$`<>]{1,36}$"
Label = Annotated[str, Field(min_length=1, max_length=36, pattern=_LABEL_PATTERN)]
ShortTag = Annotated[str, Field(min_length=1, max_length=16, pattern=r"^[^\x00-\x1f\x7f'\"\\:=;\[\]{}$`<>]{1,16}$")]
Millis = Annotated[int, Field(ge=0)]
Music = Literal["pulse", "breeze", "none", "import", "library"]
SceneLayout = Literal["single", "split_2", "split_3", "editorial_card", "pip"]

_EMPHASIS_RE = re.compile(r"\*([^*]+)\*")


def strip_emphasis(text: str | None) -> str:
    """Remove *keyword* emphasis markers for plain-text length & claim checks."""
    if not text:
        return ""
    return text.replace("*", "")


def parse_emphasis_runs(text: str) -> list[tuple[str, bool]]:
    """Split text into (segment, is_highlighted) runs from *keyword* markers."""
    if not text:
        return []
    runs: list[tuple[str, bool]] = []
    pos = 0
    for match in _EMPHASIS_RE.finditer(text):
        if match.start() > pos:
            runs.append((text[pos:match.start()], False))
        inner = match.group(1)
        if inner:
            runs.append((inner, True))
        pos = match.end()
    if pos < len(text):
        tail = text[pos:].replace("*", "")
        if tail:
            runs.append((tail, False))
    return runs or [(strip_emphasis(text), False)]


def _normalize_review_base_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    value = value.rstrip("/")
    parsed = urlparse(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(c.isspace() for c in value)
    ):
        raise ValueError("独立审片 Base URL 必须是无用户名、密码或查询参数的 HTTPS 地址")
    if parsed.path.endswith(("/chat/completions", "/images/edits", "/images/generations")):
        raise ValueError("独立审片 Base URL 不要包含具体模型接口路径")
    return value


class Source(Model):
    # v2 removes the mandatory pre-cut confirmation checkbox; kept for backward compatibility.
    confirmed: bool = True
    id: Text
    start: Millis = 0
    end: Millis


class Request(Model):
    product: Annotated[str, Field(min_length=1, max_length=200)]
    facts: str = Field(default="", max_length=2000)
    sources: list[Source] = Field(min_length=1, max_length=8)
    instructions: str = Field(default="", max_length=2000)
    count: int = Field(default=1, ge=1, le=6)
    target_duration: int = Field(default=60, ge=15, le=150)
    duration_tolerance: int = Field(default=15, ge=0, le=30)
    music: Literal["auto", "pulse", "breeze", "none", "import", "library", "keep"] = "auto"
    track: str = ""
    music_dir: str = Field(default="", max_length=500)
    # Cross-provider reviewer connection: base URL + model + keyring slot name (never raw secrets).
    review_base_url: str = Field(default="", max_length=500)
    review_model_id: str = Field(default="", max_length=100)
    review_api_key_slot: str = Field(default="", max_length=64)
    model_id: str = Field(default="", max_length=100)
    session: str = ""
    base: str = ""
    target: Literal["all", "agent", "position", "cover", "cover_redraw", "subtitle", "music", "review"] = "all"
    position: Millis = 0
    skills: list[Annotated[str, Field(min_length=2, max_length=64)]] = Field(default_factory=list, max_length=12)
    skip_product_check: bool = False
    allow_duration_overflow: bool = False
    authorized: Literal[True]

    @field_validator("review_base_url", mode="before")
    @classmethod
    def _clean_review_base_url(cls, value):
        if value is None:
            return ""
        if isinstance(value, str):
            return _normalize_review_base_url(value)
        return value

    @field_validator("review_model_id", "model_id", "music_dir", mode="before")
    @classmethod
    def _strip_optional(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("review_api_key_slot", mode="before")
    @classmethod
    def _validate_review_slot(cls, value):
        if value is None:
            return ""
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and cleaned not in ALLOWED_REVIEW_KEY_SLOTS:
                raise ValueError(f"不支持的审片密钥槽位：{cleaned}")
            return cleaned
        return value


class CleanBox(Model):
    """Optional normalized (%) static wall promo sticker ablation region."""
    x: float = Field(ge=0.0, le=100.0)
    y: float = Field(ge=0.0, le=100.0)
    w: float = Field(gt=0.0, le=100.0)
    h: float = Field(gt=0.0, le=100.0)
    mode: Literal["delogo", "blur"] = "delogo"

    @model_validator(mode="before")
    @classmethod
    def _coerce_numbers(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            for key in ("x", "y", "w", "h"):
                if key in data and isinstance(data[key], int) and not isinstance(data[key], bool):
                    data[key] = float(data[key])
        return data

    @model_validator(mode="after")
    def _check_bounds(self):
        if self.x + self.w > 100.5 or self.y + self.h > 100.5:
            raise ValueError("消融框 clean_boxes 超出 0..100% 画面范围")
        return self


class Shot(Model):
    """2D composition camera reference with optional zoom, keyframe push-in, tag, and sticker ablation."""
    source: Millis
    start: Millis
    focus_x: float = Field(default=50.0, ge=0.0, le=100.0)
    focus_y: float = Field(default=50.0, ge=0.0, le=100.0)
    zoom: float = Field(default=1.0, ge=1.0, le=2.4)
    push_in: float = Field(default=0.0, ge=-0.20, le=0.35)
    tag: ShortTag | None = None
    clean_boxes: list[CleanBox] = Field(default_factory=list, max_length=4)

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            if "focus" in data:
                legacy_focus = data.pop("focus")
                if "focus_x" not in data and legacy_focus is not None:
                    data["focus_x"] = legacy_focus
            for key in ("focus_x", "focus_y", "zoom", "push_in"):
                if key in data and isinstance(data[key], int) and not isinstance(data[key], bool):
                    data[key] = float(data[key])
            if isinstance(data.get("tag"), str):
                data["tag"] = data["tag"].strip() or None
        return data

    @property
    def focus(self) -> int:
        """Backward-compatible horizontal focus accessor."""
        return round(self.focus_x)


class SubShot(Model):
    """Visual B-roll angle switch inside a single spoken Scene."""
    offset_ms: Millis = 0
    shot: Shot


class TimedCaption(Model):
    """In-scene timed short caption with optional *keyword* emphasis."""
    start_ms: Millis = 0
    end_ms: Millis | None = None
    text: Label

    @field_validator("text", mode="before")
    @classmethod
    def _clean_text(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_times(self):
        if self.end_ms is not None and self.end_ms <= self.start_ms:
            raise ValueError("字幕结束时间必须晚于开始时间")
        return self


class VoiceRange(Model):
    """Sentence-index range (0-based, inclusive) referencing verified ASR lines."""
    source: Millis
    start_index: Millis
    end_index: Millis


def _clean_optional_label(value):
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _infer_and_check_scene_layout(scene):
    count = len(scene.panels)
    # Auto-upgrade legacy scenes that specified 2 or 3 panels without setting layout.
    if scene.layout == "single" and count == 2:
        scene.layout = "split_2"
    elif scene.layout == "single" and count == 3:
        scene.layout = "split_3"

    if scene.layout == "single" and count != 1:
        raise ValueError("single 布局必须包含 1 个主镜头")
    if scene.layout == "split_2" and count != 2:
        raise ValueError("split_2 布局必须包含 2 个分屏镜头")
    if scene.layout == "split_3" and count != 3:
        raise ValueError("split_3 布局必须包含 3 个分屏镜头")
    if scene.layout == "pip" and count != 2:
        raise ValueError("pip 画中画布局必须包含 2 个镜头（主画面 + 画中画特写）")
    if scene.layout == "editorial_card" and not 1 <= count <= 3:
        raise ValueError("editorial_card 对照卡布局必须包含 1–3 个画面")
    if scene.sub_shots and scene.layout != "single":
        raise ValueError("仅 single 布局支持段内多补镜切换 sub_shots")
    return scene


class Scene(Model):
    voice: Shot | None
    duration: int = Field(ge=300, le=30000)
    layout: SceneLayout = "single"
    panels: list[Shot] = Field(min_length=1, max_length=3)
    sub_shots: list[SubShot] = Field(default_factory=list, max_length=6)
    caption: Label | None = None
    captions: list[TimedCaption] = Field(default_factory=list, max_length=8)
    badge: Label | None = None
    editorial_title: Label | None = None
    line: Literal["upper", "middle", "lower"] = "lower"
    evidence: Text
    locked: bool = False

    @field_validator("caption", "badge", "editorial_title", mode="before")
    @classmethod
    def _clean_labels(cls, v):
        return _clean_optional_label(v)

    @model_validator(mode="after")
    def _check_layout(self):
        return _infer_and_check_scene_layout(self)

    def effective_captions(self) -> list[TimedCaption]:
        """Return millisecond-timed captions for rendering and validation."""
        if self.captions:
            return list(self.captions)
        if self.caption:
            return [TimedCaption(start_ms=0, end_ms=self.duration, text=self.caption)]
        return []

    def all_caption_text(self) -> str:
        """Plain caption text (with *emphasis* stripped) separated cleanly across timed captions."""
        parts = [strip_emphasis(c.text).strip() for c in self.effective_captions()]
        return "，".join(part for part in parts if part)


class PlannedScene(Model):
    """Model-facing scene schema: voiced scenes reference ASR sentence indices, not ms deltas."""
    voice: VoiceRange | None
    duration: Millis | None = None
    layout: SceneLayout = "single"
    panels: list[Shot] = Field(min_length=1, max_length=3)
    sub_shots: list[SubShot] = Field(default_factory=list, max_length=6)
    caption: Label | None = None
    captions: list[TimedCaption] = Field(default_factory=list, max_length=8)
    badge: Label | None = None
    editorial_title: Label | None = None
    line: Literal["upper", "middle", "lower"] = "lower"
    evidence: Text
    locked: bool = False

    @field_validator("caption", "badge", "editorial_title", mode="before")
    @classmethod
    def _clean_labels(cls, v):
        return _clean_optional_label(v)

    @model_validator(mode="after")
    def _check_layout(self):
        return _infer_and_check_scene_layout(self)


class Cover(Model):
    """Independent 3:4 (1080x1440) editorial cover with 4-layer typography & gradient vignette."""
    shot: Shot
    title: Label
    headline: Label | None = None
    brand_kicker: Label | None = None
    subheadline: Label | None = None
    caption_note: Label | None = None
    line: Literal["upper", "lower"] = "lower"

    @model_validator(mode="before")
    @classmethod
    def _sync_headline(cls, data):
        if isinstance(data, dict):
            data = dict(data)
            for field in ("title", "headline", "brand_kicker", "subheadline", "caption_note"):
                if isinstance(data.get(field), str):
                    data[field] = data[field].strip() or None
            if not data.get("title") and data.get("headline"):
                data["title"] = data["headline"]
        return data

    def effective_headline(self) -> str:
        return self.headline or self.title

    def all_texts(self) -> list[str]:
        return [
            strip_emphasis(t)
            for t in (self.brand_kicker, self.effective_headline(), self.subheadline, self.caption_note)
            if t
        ]


def _normalize_hashtags(tags, limit: int = 8) -> list[str]:
    if not tags:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        if not isinstance(raw, str):
            continue
        cleaned = re.sub(r"\s+", "", raw.strip())
        if not cleaned:
            continue
        if not cleaned.startswith("#"):
            cleaned = "#" + cleaned.lstrip("#")
        if len(cleaned) < 2:
            continue
        cleaned = cleaned[:40]
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
        if len(result) >= limit:
            break
    return result


def _compact_publish_text(text: str, max_chars: int) -> str:
    """Trim overly verbose generated publish copy cleanly at punctuation boundaries."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for sep in ("。", "！", "？", "；", "，", " "):
        idx = window.rfind(sep)
        if idx >= max_chars // 2:
            return window[: idx + (0 if sep in ("，", " ") else 1)].strip()
    return window.rstrip("，、；： ")


class Cut(Model):
    angle: Text
    title: Text
    publish_title: Annotated[str, Field(max_length=120)] = ""
    publish_body: Annotated[str, Field(max_length=1000)] = ""
    hashtags: list[Annotated[str, Field(min_length=2, max_length=40)]] = Field(default_factory=list, max_length=8)
    music: Music
    scenes: list[Scene] = Field(min_length=1, max_length=48)
    cover: Cover
    changes: Text
    alternatives: list[Text] = Field(default_factory=list, max_length=12)

    @field_validator("publish_title", "publish_body", mode="before")
    @classmethod
    def _clean_publish_text(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("hashtags", mode="before")
    @classmethod
    def _clean_hashtags(cls, value):
        if value is None:
            return []
        if isinstance(value, list):
            return _normalize_hashtags(value)
        return value

    @model_validator(mode="after")
    def _default_publish_title(self):
        if not self.publish_title:
            self.publish_title = strip_emphasis(self.title)[:60]
        return self


class PlannedCut(Model):
    angle: Text
    title: Text
    publish_title: Annotated[str, Field(max_length=120)] = ""
    publish_body: Annotated[str, Field(max_length=1000)] = ""
    hashtags: list[Annotated[str, Field(min_length=2, max_length=40)]] = Field(default_factory=list, max_length=8)
    music: Music
    scenes: list[PlannedScene] = Field(min_length=1, max_length=48)
    cover: Cover
    changes: Text
    alternatives: list[Text] = Field(default_factory=list, max_length=12)

    @field_validator("publish_title", mode="before")
    @classmethod
    def _clean_planned_publish_title(cls, value):
        if value is None:
            return ""
        return _compact_publish_text(value, 30) if isinstance(value, str) else value

    @field_validator("publish_body", mode="before")
    @classmethod
    def _clean_planned_publish_body(cls, value):
        if value is None:
            return ""
        return _compact_publish_text(value, 70) if isinstance(value, str) else value

    @field_validator("hashtags", mode="before")
    @classmethod
    def _clean_hashtags(cls, value):
        if value is None:
            return []
        if isinstance(value, list):
            return _normalize_hashtags(value, limit=5)
        return value

    @model_validator(mode="after")
    def _default_publish_title(self):
        if not self.publish_title:
            self.publish_title = _compact_publish_text(strip_emphasis(self.title), 30)
        return self


class Proposal(Model):
    works: list[PlannedCut] = Field(max_length=6)
    question: str = Field(max_length=500)


class CoverPatch(Model):
    """Lightweight model-facing schema for cover-only revisions without re-emitting video scenes."""
    cover: Cover
    changes: Text
    alternatives: list[Text] = Field(default_factory=list, max_length=6)
    question: str = Field(default="", max_length=500)


class AgentRevisionReply(Model):
    """Final concise summary emitted by the Orchestrator Agent after invoking edit/inspect tools."""
    changes: Text
    alternatives: list[Text] = Field(default_factory=list, max_length=8)
    question: str = Field(default="", max_length=500)


class ToolTrace(Model):
    """Observable record of one tool invocation during the Finecut agent loop."""
    tool: Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    summary: Text
    args: dict = Field(default_factory=dict)
    ms: Millis = 0
    cached: bool = False
    ok: bool = True


class Inspection(Model):
    same_product: bool
    evidence: Text
    moments: list[Millis] = Field(max_length=6)


class Finding(Model):
    level: Literal["必须修复", "建议优化", "创意建议"]
    where: Text
    observation: Text
    remedy: Text


class Review(Model):
    verdict: Literal["通过", "返修", "待确认"]
    summary: Text
    findings: list[Finding] = Field(max_length=20)
    can_inspect_video: bool = False
    can_inspect_audio: bool = False
    heard_opening: str = Field(default="", max_length=120)
    heard_ending: str = Field(default="", max_length=120)

    def assertions(self):
        return [
            self.summary,
            self.heard_opening,
            self.heard_ending,
            *(text for f in self.findings for text in (f.where, f.observation, f.remedy)),
        ]

    @model_validator(mode="after")
    def require_media_confirmation(self):
        must_fix = any(f.level == "必须修复" for f in self.findings)
        if (
            not (self.can_inspect_video and self.can_inspect_audio)
            or (self.verdict == "返修") != must_fix
            or any(map(risky_claim, self.assertions()))
            or not self.summary.strip()
        ):
            self.verdict = "待确认"
        return self

    def approved(self):
        return (
            self.verdict == "通过"
            and self.can_inspect_video
            and self.can_inspect_audio
            and not any(i.level == "必须修复" for i in self.findings)
        )


def frames(scene):
    return round(scene.duration * 30 / 1000)


def timeline(cut):
    cursor = 0
    for scene in cut.scenes:
        start = round(cursor * 1000 / 30)
        cursor += frames(scene)
        yield scene, start, round(cursor * 1000 / 30)


def length(cut):
    return round(sum(frames(s) for s in cut.scenes) * 1000 / 30)


def locate(cut, position):
    for index, (_, start, end) in enumerate(timeline(cut)):
        if start <= position < end:
            return index, position - start
    raise ValueError("定位超出本版时长")


def position_window(base: Cut, position: int) -> tuple[int, int, int]:
    """Return (anchor_index, mutable_start_index, mutable_end_index_inclusive) for target='position'."""
    anchor, _ = locate(base, position)
    lo = max(0, anchor - 1)
    hi = min(len(base.scenes) - 1, anchor + 1)
    return anchor, lo, hi


def mapped_position(old, new, position):
    index, offset = locate(old, position)
    shot = old.scenes[index].panels[0]
    target = shot.start + offset
    scenes = list(timeline(new))
    if index < len(scenes):
        scene, start, end = scenes[index]
        primary = scene.panels[0]
        if shot.source == primary.source and 0 <= target - primary.start < end - start:
            return start + target - primary.start, False
    for primary_only in (True, False):
        for scene, start, end in scenes:
            candidates = scene.panels[:1] if primary_only else scene.panels[1:]
            for other in candidates:
                delta = target - other.start
                if shot.source == other.source and 0 <= delta < end - start:
                    return start + delta, False
    return min(position, max(0, length(new) - 1)), True


def speech_bounds(scene, lines, scene_num=None):
    prefix = f"第 {scene_num} 镜" if scene_num is not None else ""
    start = scene.voice.start
    end = start + scene.duration
    first = next((i for i, v in enumerate(lines) if abs(v[0] - start) <= 1), None)
    last = next((i for i, v in enumerate(lines) if abs(v[1] - end) <= 1), None)
    if first is None or last is None or last < first:
        raise ValueError(
            f"{prefix}口播必须使用已核实的完整句界（source={scene.voice.source} start={start}ms end={end}ms）"
        )
    return first, last


def speech_window(scene, lines, scene_num=None):
    first, last = speech_bounds(scene, lines, scene_num=scene_num)
    return dict(
        source=scene.voice.source,
        used=lines[first:last + 1],
        before=lines[max(0, first - 1):first],
        after=lines[last + 1:last + 2],
    )


def resolve_cut(planned, transcripts):
    """Resolve a model-emitted PlannedCut (or Cut containing PlannedScenes) into a canonical ms Cut."""
    if isinstance(planned, Cut) and all(isinstance(s, Scene) for s in planned.scenes):
        return planned
    resolved_scenes = []
    for idx, scene in enumerate(planned.scenes, 1):
        if isinstance(scene, Scene):
            resolved_scenes.append(scene)
            continue
        if scene.voice is not None:
            v = scene.voice
            lines = transcripts.get(v.source, [])
            if not lines:
                raise ValueError(f"第 {idx} 镜口播引用了无可用口播的素材 source={v.source}")
            if v.end_index < v.start_index or v.end_index >= len(lines):
                raise ValueError(
                    f"第 {idx} 镜口播句号范围 {v.start_index}..{v.end_index} 无效"
                    f"（source={v.source} 有效句号 0..{len(lines) - 1}）"
                )
            start_ms = lines[v.start_index][0]
            end_ms = lines[v.end_index][1]
            duration = end_ms - start_ms
            if not 300 <= duration <= 30000:
                raise ValueError(
                    f"第 {idx} 镜口播句号 {v.start_index}..{v.end_index} 总时长 {duration}ms "
                    f"超出单镜允许范围 300–30000ms，请拆分或合并为合规镜头"
                )
            voice_shot = Shot(source=v.source, start=start_ms)
        else:
            duration = scene.duration
            if duration is None or not 300 <= duration <= 30000:
                raise ValueError(f"第 {idx} 镜无声镜头 duration 须在 300–30000ms 之间（当前：{duration}）")
            voice_shot = None
        resolved_scenes.append(
            Scene(
                voice=voice_shot,
                duration=duration,
                layout=scene.layout,
                panels=list(scene.panels),
                sub_shots=list(scene.sub_shots),
                caption=scene.caption,
                captions=list(scene.captions),
                badge=scene.badge,
                editorial_title=scene.editorial_title,
                line=scene.line,
                evidence=scene.evidence,
                locked=scene.locked,
            )
        )
    return Cut(
        angle=planned.angle,
        title=planned.title,
        publish_title=planned.publish_title,
        publish_body=planned.publish_body,
        hashtags=list(planned.hashtags),
        music=planned.music,
        scenes=resolved_scenes,
        cover=planned.cover,
        changes=planned.changes,
        alternatives=list(planned.alternatives),
    )


def to_planned_scene(scene, transcripts, *, strict=True, source_ids=None, prior_source_ids=None):
    data = scene.model_dump()
    if scene.voice is not None:
        src_idx = scene.voice.source
        same_asset = (
            source_ids is None
            or prior_source_ids is None
            or (
                src_idx < len(source_ids)
                and src_idx < len(prior_source_ids)
                and source_ids[src_idx] == prior_source_ids[src_idx]
            )
        )
        if same_asset:
            lines = transcripts.get(src_idx, [])
            try:
                first, last = speech_bounds(scene, lines)
            except ValueError:
                if strict:
                    raise
            else:
                data["voice"] = dict(source=src_idx, start_index=first, end_index=last)
        elif strict:
            raise ValueError(f"口播来源素材已变更（source={src_idx}）")
    return data


def to_planned_cut(cut, transcripts):
    """Serialize a canonical Cut using VoiceRange sentence indices for CREATE context."""
    data = cut.model_dump()
    data["scenes"] = [to_planned_scene(scene, transcripts) for scene in cut.scenes]
    return data


def restrict(cut, base, request):
    if base is None:
        return cut
    if request.music == "keep" and request.target != "agent":
        cut.music = base.music
    result = base.model_copy(deep=True)
    result.changes = cut.changes
    result.alternatives = cut.alternatives
    if request.target in ("cover", "cover_redraw"):
        result.cover = cut.cover
    elif request.target == "music":
        result.music = cut.music
    elif request.target == "subtitle":
        i, _ = locate(base, request.position)
        if len(cut.scenes) != len(base.scenes):
            raise ValueError(f"字幕修改必须保留原镜头数量（原 {len(base.scenes)} 镜，返回 {len(cut.scenes)} 镜）")
        result.scenes[i].caption = cut.scenes[i].caption
        result.scenes[i].captions = list(cut.scenes[i].captions)
        result.scenes[i].badge = cut.scenes[i].badge
        result.scenes[i].line = cut.scenes[i].line
    elif request.target == "position":
        # Lock all scenes outside [anchor-1 .. anchor+1] so unrelated segments reuse cache 100%.
        _, lo, hi = position_window(base, request.position)
        prefix = [s.model_copy(deep=True) for s in base.scenes[:lo]]
        suffix = [s.model_copy(deep=True) for s in base.scenes[hi + 1:]]
        tail_count = len(suffix)
        if len(cut.scenes) == len(base.scenes):
            middle = [s.model_copy(deep=True) for s in cut.scenes[lo:hi + 1]]
        else:
            middle_end = len(cut.scenes) - tail_count
            if middle_end <= lo or middle_end - lo > 5:
                raise ValueError(
                    f"局部位置修改仅允许调整第 {lo + 1}–{hi + 1} 镜及其紧邻衔接，请勿重排其余锁定分镜"
                )
            middle = [s.model_copy(deep=True) for s in cut.scenes[lo:middle_end]]
        for s in prefix + suffix:
            s.locked = True
        for s in middle:
            s.locked = False
        result.scenes = prefix + middle + suffix
        if request.music not in ("keep", "auto"):
            result.music = cut.music
        if cut.publish_title:
            result.publish_title = cut.publish_title
        if cut.publish_body:
            result.publish_body = cut.publish_body
        if cut.hashtags:
            result.hashtags = list(cut.hashtags)
    else:
        return cut
    return result


class DurationOverflowError(ValueError):
    """Raised when a planned cut exceeds the user's configured target + tolerance duration ceiling."""

    def __init__(self, actual_ms: int, max_ms: int, target_s: int, tol_s: int):
        self.actual_ms = int(actual_ms)
        self.max_ms = int(max_ms)
        self.target_s = int(target_s)
        self.tol_s = int(tol_s)
        super().__init__(
            f"本次作品总时长 {self.actual_ms / 1000:.1f} 秒，超过目标 {self.target_s} 秒允许的 ±{self.tol_s} 秒上限"
            f"（最长 {self.max_ms / 1000:g} 秒），请精简分镜至区间内"
        )


def validate(cut, allowed, transcripts, request):
    cut = resolve_cut(cut, transcripts)
    total = length(cut)
    if total > 180000:
        raise ValueError(f"本次作品总时长 {total}ms 超出 180 秒处理范围")
    if request.target == "all":
        target_s = max(15, min(150, int(getattr(request, "target_duration", 60) or 60)))
        tol_raw = getattr(request, "duration_tolerance", 15)
        tol_s = max(0, min(30, 15 if tol_raw is None else int(tol_raw)))
        max_ms = min(180000, (target_s + tol_s) * 1000)
        if total > max_ms and not getattr(request, "allow_duration_overflow", False):
            raise DurationOverflowError(total, max_ms, target_s, tol_s)
    if request.music not in ("auto", "keep"):
        cut.music = request.music
    if cut.music in ("import", "library") and not request.track:
        raise ValueError("需要先导入或选择获准使用的音乐")

    def check(shot, duration, label):
        source = allowed.get(shot.source)
        if not source or not source.start <= shot.start < shot.start + duration <= source.end:
            bounds = f"{source.start}..{source.end}ms" if source else "未授权素材"
            raise ValueError(
                f"{label}镜头越界或来自未核实素材（source={shot.source} start={shot.start}ms "
                f"duration={duration}ms，允许 {bounds}）"
            )

    check(cut.cover.shot, 34, "封面")
    for idx, scene in enumerate(cut.scenes, 1):
        # At 30fps, frames(scene) = round(duration*30/1000) always has its last frame PTS <= duration - 16.7ms,
        # so checking scene.duration avoids false <17ms overshoot rejections when a voiced tail sentence touches source.end.
        for p_idx, shot in enumerate(scene.panels, 1):
            check(shot, scene.duration, f"第 {idx} 镜画面 {p_idx} ")
        if len(scene.panels) > 1:
            panel_sigs = {
                (s.source, s.start, round(s.focus_x), round(s.focus_y), round(s.zoom, 2))
                for s in scene.panels
            }
            if len(panel_sigs) != len(scene.panels):
                raise ValueError(f"第 {idx} 镜分屏画面重复，无法形成实拍对照")
        if scene.sub_shots:
            prev_offset = -1
            for s_idx, sub in enumerate(scene.sub_shots):
                if sub.offset_ms <= prev_offset or sub.offset_ms >= scene.duration - 100:
                    raise ValueError(
                        f"第 {idx} 镜段内补镜 {s_idx + 1} 起始偏移 {sub.offset_ms}ms 无效（须严格递增且小于镜头时长）"
                    )
                next_offset = (
                    scene.sub_shots[s_idx + 1].offset_ms
                    if s_idx + 1 < len(scene.sub_shots)
                    else scene.duration
                )
                slice_dur = next_offset - sub.offset_ms
                if slice_dur < 100:
                    raise ValueError(f"第 {idx} 镜段内补镜 {s_idx + 1} 时长过短（{slice_dur}ms）")
                check(sub.shot, slice_dur, f"第 {idx} 镜补镜 {s_idx + 1} ")
                prev_offset = sub.offset_ms
        if scene.captions:
            prev_end = 0
            for c_idx, cap in enumerate(scene.captions, 1):
                if cap.start_ms >= scene.duration:
                    raise ValueError(f"第 {idx} 镜第 {c_idx} 条字幕起始时间超出镜头时长")
                if cap.start_ms < prev_end:
                    raise ValueError(f"第 {idx} 镜第 {c_idx} 条字幕与前一条时间重叠")
                end_ms = cap.end_ms if cap.end_ms is not None else (
                    scene.captions[c_idx].start_ms if c_idx < len(scene.captions) else scene.duration
                )
                if end_ms > scene.duration or end_ms <= cap.start_ms:
                    raise ValueError(f"第 {idx} 镜第 {c_idx} 条字幕时间范围无效")
                prev_end = end_ms
        if scene.voice:
            voice = scene.voice
            check(voice, scene.duration, f"第 {idx} 镜口播")
            lines = transcripts.get(voice.source, [])
            speech_window(scene, lines, scene_num=idx)
    return cut


def distinctive(cut, others):
    def opening(item):
        s = item.scenes[0]
        ref = s.voice or s.panels[0]
        return ref.source, ref.start // 1000

    def sequence(item):
        return [(s.panels[0].source, s.panels[0].start // 1000) for s in item.scenes]

    return all(
        cut.angle.strip() != other.angle.strip()
        and opening(cut) != opening(other)
        and sequence(cut) != sequence(other)
        for other in others
    )


def normalize_motion_rhythm(cut: Cut) -> Cut:
    """Enforce sparse, non-adjacent push/pull camera motion so cuts stay calm and rhythmic.

    - Only single-frame scenes without sub_shots and duration >= 3500ms may keep push_in.
    - Weak accidental drift (|push_in| < 0.08) is zeroed out to crisp static framing.
    - At most 1/2/3 highlight scenes keep motion across short/medium/full cuts, never adjacent.
    - Locked scenes in partial revisions are never mutated so cached segments stay intact.
    """
    scenes = cut.scenes
    if not scenes:
        return cut

    locked_motion_indices: set[int] = set()
    candidates: list[tuple[float, int]] = []

    for idx, scene in enumerate(scenes):
        if scene.locked:
            if any(abs(p.push_in) >= 0.005 for p in scene.panels):
                locked_motion_indices.add(idx)
            continue

        # Clear sub_shot push_in and non-single layout push_in unconditionally.
        for sub in scene.sub_shots:
            sub.shot.push_in = 0.0
        if scene.layout != "single" or scene.sub_shots or scene.duration < 3500:
            for panel in scene.panels:
                panel.push_in = 0.0
            continue

        primary = scene.panels[0]
        mag = abs(float(primary.push_in))
        if mag < 0.08:
            primary.push_in = 0.0
            continue

        # Ensure pull-out (negative push_in) has enough starting zoom headroom above 1.0.
        if primary.push_in < 0 and primary.zoom + primary.push_in < 1.0:
            primary.zoom = round(min(2.4, max(primary.zoom, 1.0 - primary.push_in)), 2)

        priority = mag + (0.08 if idx == 0 else 0.0)
        candidates.append((priority, idx))

    max_motion = 1 if len(scenes) <= 4 else (2 if len(scenes) <= 9 else 3)
    kept: set[int] = set(locked_motion_indices)
    for _, idx in sorted(candidates, key=lambda item: (-item[0], item[1])):
        if len(kept) >= max_motion:
            break
        if any(abs(idx - existing) <= 1 for existing in kept):
            continue
        kept.add(idx)

    for idx, scene in enumerate(scenes):
        if scene.locked or idx in kept:
            continue
        for panel in scene.panels:
            panel.push_in = 0.0

    return cut


_CHAPTER_PREFIX_RE = re.compile(
    r"^\s*(?:(?:part|chapter|p)\s*\d{1,2}\s*[·.|、\-:：\s]*|\d{1,2}\s*(?:[·.|、\-]\s*|\s+))",
    re.IGNORECASE,
)
_CHAPTER_PUNCT_RE = re.compile(r"[\s*，。！？、；：·.|—\-!?]+")


def _strip_chapter_prefix(text: str) -> str:
    cleaned = text.strip()
    stripped = _CHAPTER_PREFIX_RE.sub("", cleaned).strip()
    return stripped or cleaned


def _norm_chapter_text(text: str) -> str:
    return _CHAPTER_PUNCT_RE.sub("", strip_emphasis(text)).lower()


def _badge_overlaps_scene_captions(core_title: str, scene: Scene) -> bool:
    norm_badge = _norm_chapter_text(core_title)
    if len(norm_badge) < 3:
        return False
    caps = [_norm_chapter_text(c.text) for c in scene.effective_captions()]
    caps = [c for c in caps if c]
    if not caps:
        return False
    joined = "".join(caps)
    if norm_badge in joined:
        return True
    if len(norm_badge) >= 4:
        badge_chars = set(norm_badge)
        for cap in caps:
            if len(badge_chars & set(cap)) / len(badge_chars) >= 0.8:
                return True
    return False


def _chapter_title_score(core_title: str) -> tuple[int, int]:
    """Higher score prefers concise, declarative chapter titles (4–6 chars, non-question)."""
    plain = strip_emphasis(core_title)
    is_declarative = 0 if plain.endswith(("?", "？")) else 1
    concise_penalty = abs(len(plain) - 5)
    return (is_declarative, -concise_penalty)


def normalize_chapter_badges(cut: Cut) -> Cut:
    """Turn scene badges into sparse, non-repeating, numbered chapter markers ('01 穿搭建议').

    - Skips the opening hook (scene 0) on multi-scene cuts (>= 4 scenes) so frame 1 stays clean.
    - Drops badges that merely repeat the scene's own spoken captions or repeat an earlier chapter.
    - Enforces minimum spacing (>= 2 scenes and >= 6s apart on >= 6-scene cuts) and caps total
      chapters at 2/3/4 across short/medium/full cuts, spread evenly across the timeline.
    - Numbers kept unlocked chapters sequentially ('01 ...', '02 ...', ...) without mutating locked scenes.
    """
    scenes = cut.scenes
    if not scenes:
        return cut

    offsets: list[int] = []
    cursor = 0
    for scene in scenes:
        offsets.append(cursor)
        cursor += scene.duration

    locked_indices: list[int] = []
    locked_norms: set[str] = set()
    for idx, scene in enumerate(scenes):
        if scene.locked and scene.badge:
            locked_indices.append(idx)
            locked_norms.add(_norm_chapter_text(_strip_chapter_prefix(scene.badge)))

    min_gap_ms = 6000 if len(scenes) >= 6 else 0
    raw_candidates: list[tuple[int, str, str]] = []
    seen_norms: set[str] = set(locked_norms)

    for idx, scene in enumerate(scenes):
        if scene.locked or not scene.badge:
            continue
        if idx == 0 and len(scenes) >= 4:
            continue
        core = _strip_chapter_prefix(scene.badge)
        norm = _norm_chapter_text(core)
        if not core or not norm:
            continue
        if _badge_overlaps_scene_captions(core, scene):
            continue
        if norm in seen_norms:
            continue
        if any(
            abs(idx - li) <= 1 or (min_gap_ms and abs(offsets[idx] - offsets[li]) < min_gap_ms)
            for li in locked_indices
        ):
            continue
        # Merge closely packed candidates (< 2 scenes or < 6s apart) by keeping the cleaner chapter title.
        if raw_candidates:
            prev_idx, prev_core, prev_norm = raw_candidates[-1]
            too_close = (idx - prev_idx) < 2 or (min_gap_ms and (offsets[idx] - offsets[prev_idx]) < min_gap_ms)
            near_dup = (
                min(len(norm), len(prev_norm)) >= 3
                and len(set(norm) & set(prev_norm)) / max(1, min(len(set(norm)), len(set(prev_norm)))) >= 0.75
            )
            if too_close or near_dup:
                if _chapter_title_score(core) > _chapter_title_score(prev_core):
                    seen_norms.discard(prev_norm)
                    raw_candidates[-1] = (idx, core, norm)
                    seen_norms.add(norm)
                continue
        raw_candidates.append((idx, core, norm))
        seen_norms.add(norm)

    max_chapters = 2 if len(scenes) <= 5 else (3 if len(scenes) <= 9 else 4)
    budget = max(0, max_chapters - len(locked_indices))
    if budget == 0:
        selected: list[tuple[int, str, str]] = []
    elif len(raw_candidates) <= budget:
        selected = raw_candidates
    elif budget == 1:
        selected = [raw_candidates[0]]
    else:
        picks = [round(j * (len(raw_candidates) - 1) / (budget - 1)) for j in range(budget)]
        selected = [raw_candidates[p] for p in picks]

    kept_map = {idx: core for idx, core, _ in selected}
    chapter_seq = 0
    for idx, scene in enumerate(scenes):
        if scene.locked:
            if scene.badge:
                chapter_seq += 1
            continue
        if idx in kept_map:
            chapter_seq += 1
            core = kept_map[idx][:33].strip()
            scene.badge = f"{chapter_seq:02d} {core}"
        else:
            scene.badge = None

    return cut


_EXPLICIT_CAPTION_POS_RE = re.compile(
    r"(?:字幕|台词|文字).{0,10}(?:上面|上方|顶部|头顶|上移|抬高|中间|居中|正中)"
    r"|(?:上面|上方|顶部|头顶|中间|居中|正中).{0,6}(?:放|显示|加|摆)?(?:字幕|台词)"
    r"|\b(?:upper|middle)\b",
    re.IGNORECASE,
)


def normalize_caption_positions(cut: Cut, instructions: str = "") -> Cut:
    """Keep scene captions anchored uniformly at the bottom ('lower') safe zone.

    Models occasionally push captions to 'upper' or 'middle' when showcasing lower-body
    garments, causing captions to cover the host's face or collide with top-left chapter
    badges. Unless the user explicitly requests upper/middle placement, normalize all
    unlocked scenes to 'lower'.
    """
    if instructions and _EXPLICIT_CAPTION_POS_RE.search(instructions):
        return cut
    for scene in cut.scenes:
        if not scene.locked and scene.line != "lower":
            scene.line = "lower"
    return cut
