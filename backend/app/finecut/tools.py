"""Unified Tool Registry & DraftSession transaction model for Finecut Agent.

Tools are grouped into two explicit categories:
- `inspect`: read-only observation tools (speech search, contact sheets, action strips,
  scene frame preview, on-demand skill loading). Safe to cache per request.
- `action`: patch-based draft mutation tools (update_cover, redraw_cover_backdrop,
  update_publish_copy, edit_scene_subtitles, change_music, recompose_full_cut).
  Every action validates its patch immediately against Finecut protocol schemas and
  records dirty flags on `DraftSession` so the deterministic Hard Kernel validates
  and incrementally re-renders only what actually changed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from . import skills as fc_skills
from . import vision
from .media import fingerprint
from .protocol import Cover, Cut, Shot, TimedCaption, _normalize_hashtags

ToolKind = Literal["inspect", "action"]


@dataclass
class ToolSpec:
    name: str
    label: str
    kind: ToolKind
    description: str
    parameters: dict
    handler: Callable[[dict], dict] | None = None

    def openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def metadata(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "description": self.description,
        }


class ToolRegistry:
    """Extensible registry of Finecut Agent tools."""

    def __init__(self):
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        self._specs[spec.name] = spec
        return spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._specs)

    def action_names(self) -> frozenset[str]:
        return frozenset(name for name, spec in self._specs.items() if spec.kind == "action")

    def openai_schemas(self, names: tuple[str, ...] | list[str] | None = None) -> list[dict]:
        if names is None:
            return [spec.openai_schema() for spec in self._specs.values()]
        return [self._specs[n].openai_schema() for n in names if n in self._specs]

    def catalog(self) -> list[dict]:
        return [spec.metadata() for spec in self._specs.values()]

    def dispatch(self, name: str, args: dict) -> dict:
        spec = self._specs.get(name)
        if spec is None or spec.handler is None:
            raise ValueError(f"未注册或不可执行的工具：{name}")
        return spec.handler(args)


@dataclass
class DraftSession:
    """Mutable working copy of a Cut during one Agent revision turn."""
    cut: Cut
    cover_changed: bool = False
    force_cover_redraw: bool = False
    cover_style_hint: str = ""
    scenes_changed: bool = False
    music_changed: bool = False
    copy_changed: bool = False
    full_recomposed: bool = False
    loaded_skills: list[str] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    full_recompose_question: str = ""

    def any_mutation(self) -> bool:
        return any((
            self.cover_changed,
            self.force_cover_redraw,
            self.scenes_changed,
            self.music_changed,
            self.copy_changed,
            self.full_recomposed,
        ))


# Declarative tool catalog metadata (used both by API /api/v1/finecut/tools and runtime binding).
STATIC_TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="search_speech",
        label="检索口播",
        kind="inspect",
        description="按关键词或卖点检索指定素材的已核实主播口播句号、毫秒时间戳与前后文。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "integer", "minimum": 0, "description": "素材编号（主视频为 0）"},
                "keyword": {"type": "string", "minLength": 1, "maxLength": 40, "description": "要检索的卖点、部位或关键词"},
                "context_window": {"type": "integer", "minimum": 0, "maximum": 5, "description": "前后文各展示句数，默认 2"},
            },
            "required": ["source", "keyword"],
        },
    ),
    ToolSpec(
        name="browse_contact_sheet",
        label="网格看片",
        kind="inspect",
        description="生成指定素材与毫秒区间的 4×4 带时间戳网格拼图，低成本寻找合适的封面帧、动作或补镜瞬间。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "integer", "minimum": 0, "description": "素材编号"},
                "start_ms": {"type": "integer", "minimum": 0, "description": "区间起始毫秒"},
                "end_ms": {"type": "integer", "minimum": 100, "description": "区间结束毫秒"},
            },
            "required": ["source", "start_ms", "end_ms"],
        },
    ),
    ToolSpec(
        name="inspect_action_strip",
        label="连续动作条",
        kind="inspect",
        description="对不超过 4000ms 的短区间按 3–4 fps 展开高清连续动作条，精准排查闭眼、张嘴、虚焦或遮挡。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "integer", "minimum": 0, "description": "素材编号"},
                "start_ms": {"type": "integer", "minimum": 0, "description": "区间起始毫秒"},
                "end_ms": {"type": "integer", "minimum": 100, "description": "区间结束毫秒（与 start_ms 之差 ≤4000）"},
                "fps": {"type": "number", "minimum": 1.0, "maximum": 6.0, "description": "抽帧帧率，默认 3.5"},
            },
            "required": ["source", "start_ms", "end_ms"],
        },
    ),
    ToolSpec(
        name="preview_scene_frame",
        label="单帧预检",
        kind="inspect",
        description="按指定分镜参数预览单帧合成图，检查构图裁切与字幕遮挡。",
        parameters={
            "type": "object",
            "properties": {
                "scene": {"type": "object", "description": "待预览的分镜对象"},
                "at_ms": {"type": "integer", "minimum": 0, "description": "镜内相对预览毫秒，默认 0"},
            },
            "required": ["scene"],
        },
    ),
    ToolSpec(
        name="load_skill",
        label="加载技能",
        kind="inspect",
        description="按需读取某个剪辑/封面/文案 Skill 的完整规范说明（先看技能目录，需要时再加载）。",
        parameters={
            "type": "object",
            "properties": {
                "skill_id": {"type": "string", "minLength": 2, "maxLength": 64, "description": "Skill ID，例如 cover-editorial-studio"},
            },
            "required": ["skill_id"],
        },
    ),
    ToolSpec(
        name="update_cover",
        label="更新封面",
        kind="action",
        description=(
            "更新 3:4 独立封面（可更换实拍帧 source/start、构图 focus_x/focus_y/zoom、四层文案 brand_kicker/headline/subheadline/caption_note 与排版位置 line）。"
            "不改动成片视频分镜与配乐（后端自动复用原成片 0 重渲染）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "integer", "minimum": 0, "description": "新封面帧素材编号（省略则沿用当前）"},
                "start": {"type": "integer", "minimum": 0, "description": "新封面帧绝对毫秒位置（省略则沿用当前帧）"},
                "focus_x": {"type": "number", "minimum": 0, "maximum": 100},
                "focus_y": {"type": "number", "minimum": 0, "maximum": 100},
                "zoom": {"type": "number", "minimum": 1.0, "maximum": 2.4},
                "brand_kicker": {"type": ["string", "null"], "description": "顶部眉标（单行纯文本，null 清空）"},
                "headline": {"type": "string", "description": "主标题（单行纯文本，可用 *关键词* 高亮）"},
                "subheadline": {"type": ["string", "null"], "description": "副标题（单行纯文本，null 清空）"},
                "caption_note": {"type": ["string", "null"], "description": "底角注记（单行纯文本，null 清空）"},
                "line": {"type": "string", "enum": ["upper", "lower"], "description": "封面主文案排版位置"},
                "force_redraw": {"type": "boolean", "description": "是否强制重新生成 AI 棚拍底图（默认 false；仅换文案时不需重绘）"},
                "style_hint": {"type": "string", "maxLength": 400, "description": "可选：针对本次 AI 封面底图风格的补充描述"},
            },
        },
    ),
    ToolSpec(
        name="redraw_cover_backdrop",
        label="重绘底图",
        kind="action",
        description="强制绕过旧图缓存重新绘制 3:4 封面 AI 棚拍底图（可选同时切换封面帧或追加风格偏好），保留原成片与封面文案。",
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "integer", "minimum": 0, "description": "可选：切换封面帧素材编号"},
                "start": {"type": "integer", "minimum": 0, "description": "可选：切换封面帧毫秒位置"},
                "style_hint": {"type": "string", "maxLength": 400, "description": "可选：重绘背景风格要求（如更简洁、暖灰背景等）"},
            },
        },
    ),
    ToolSpec(
        name="update_publish_copy",
        label="修改发布文案",
        kind="action",
        description="只修改抖音发布配套文案（publish_title / publish_body / hashtags）与作品标题（title），成片与封面完全复用 0 重渲染。",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "maxLength": 36, "description": "可选：更新作品展示标题"},
                "publish_title": {"type": "string", "maxLength": 60, "description": "推荐发布标题（目标 12–22 字，不含 #话题）"},
                "publish_body": {"type": "string", "maxLength": 200, "description": "精炼卖点正文（目标 20–50 字）"},
                "hashtags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 8,
                    "description": "3–5 个抖音 #话题",
                },
            },
        },
    ),
    ToolSpec(
        name="edit_scene_subtitles",
        label="修改分镜字幕",
        kind="action",
        description="修改一个或多个分镜的字幕、章节角标 badge 或字幕位置 line（1-based 镜号）。未改动分镜直接复用渲染缓存。",
        parameters={
            "type": "object",
            "properties": {
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "scene_index": {"type": "integer", "minimum": 1, "description": "分镜序号（从 1 开始）"},
                            "caption": {"type": ["string", "null"], "description": "单条字幕（与 captions 二选一）"},
                            "captions": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "start_ms": {"type": "integer", "minimum": 0},
                                        "end_ms": {"type": ["integer", "null"], "minimum": 1},
                                        "text": {"type": "string"},
                                    },
                                    "required": ["start_ms", "text"],
                                },
                            },
                            "badge": {"type": ["string", "null"], "description": "左上角章节标（null 清除）"},
                            "line": {"type": "string", "enum": ["upper", "middle", "lower"]},
                        },
                        "required": ["scene_index"],
                    },
                },
            },
            "required": ["edits"],
        },
    ),
    ToolSpec(
        name="change_music",
        label="切换配乐",
        kind="action",
        description="更换全片背景音乐风格（pulse 轻快 / breeze 舒缓 / none 无配乐），不改动画面分镜与封面。",
        parameters={
            "type": "object",
            "properties": {
                "music": {"type": "string", "enum": ["pulse", "breeze", "none"], "description": "目标配乐类型"},
            },
            "required": ["music"],
        },
    ),
    ToolSpec(
        name="recompose_full_cut",
        label="重剪整片",
        kind="action",
        description=(
            "当用户要求调整成片结构、增删/重排分镜、改变目标时长、更换剪辑风格流派或替换画面镜头时调用。"
            "会自动按需加载完整素材分析并重新编排整片分镜方案。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "instruction": {"type": "string", "minLength": 1, "maxLength": 1000, "description": "给整片剪辑师的具体修改与编排要求"},
                "editing_skill_id": {"type": "string", "maxLength": 64, "description": "可选：本次重剪要采用的剪辑流派 Skill ID"},
            },
            "required": ["instruction"],
        },
    ),
)

TOOL_LABELS: dict[str, str] = {spec.name: spec.label for spec in STATIC_TOOL_SPECS}


def list_tool_catalog() -> list[dict]:
    """Return static metadata of all registered Finecut Agent tools for API/UI."""
    return [spec.metadata() for spec in STATIC_TOOL_SPECS]


def build_production_registry(prod, draft: DraftSession | None = None) -> ToolRegistry:
    """Bind inspect tools (and action tools when `draft` is provided) to a live Production."""
    registry = ToolRegistry()
    cache_dir = prod.root / "cache"

    def _spec_by_name(name: str) -> ToolSpec:
        for spec in STATIC_TOOL_SPECS:
            if spec.name == name:
                return spec
        raise KeyError(name)

    def _register(name: str, handler: Callable[[dict], dict]) -> None:
        base = _spec_by_name(name)
        registry.register(ToolSpec(
            name=base.name,
            label=base.label,
            kind=base.kind,
            description=base.description,
            parameters=base.parameters,
            handler=handler,
        ))

    # --- Inspect Tools (read-only) ---
    def handle_search_speech(args: dict) -> dict:
        source = int(args["source"])
        if source not in prod.allowed:
            raise ValueError(f"素材 {source} 未授权或不可用")
        prod.ensure_speech_loaded(source)
        keyword = str(args.get("keyword") or "").strip()
        if not keyword:
            raise ValueError("keyword 不能为空")
        ctx_win = max(0, min(5, int(args.get("context_window", 2))))
        lines = prod.lines.get(source, [])
        needle = keyword.lower()
        tokens = [t for t in re.split(r"\s+", needle) if t]
        matched_indices = [
            idx for idx, (_, _, text) in enumerate(lines)
            if needle in text.lower() or (len(tokens) > 1 and all(tok in text.lower() for tok in tokens))
        ]
        groups = []
        for idx in matched_indices[:10]:
            lo = max(0, idx - ctx_win)
            hi = min(len(lines) - 1, idx + ctx_win)
            groups.append({
                "match_index": idx,
                "lines": [[j, lines[j][0], lines[j][1], lines[j][2]] for j in range(lo, hi + 1)],
            })
        return {
            "ok": True,
            "summary": f"检索素材 {source + 1} 口播「{keyword}」命中 {len(matched_indices)} 处",
            "result": {
                "source": source,
                "keyword": keyword,
                "total_matches": len(matched_indices),
                "matches": groups,
            },
            "images": [],
        }

    def handle_browse_contact_sheet(args: dict) -> dict:
        source = int(args["source"])
        start_ms = int(args["start_ms"])
        end_ms = int(args["end_ms"])
        prod._require_allowed_range(source, start_ms, end_ms)
        asset = prod.renderer.assets[source]
        out = cache_dir / f"sheet-{fingerprint([asset.sha256, start_ms, end_ms, 4, 4, 'contact-v1'])}.jpg"
        path = vision.render_contact_sheet(
            asset, prod.settings, start_ms, end_ms, out, prod.ctx.checkpoint, cols=4, rows=4
        )
        return {
            "ok": True,
            "summary": f"浏览素材 {source + 1} 4×4拼图（{start_ms / 1000:.1f}s–{end_ms / 1000:.1f}s）",
            "result": {"source": source, "start_ms": start_ms, "end_ms": end_ms, "grid": "4x4"},
            "images": [(f"素材{source + 1} 4x4网格拼图 {start_ms}..{end_ms}ms", path)],
        }

    def handle_inspect_action_strip(args: dict) -> dict:
        source = int(args["source"])
        start_ms = int(args["start_ms"])
        end_ms = int(args["end_ms"])
        fps = max(1.0, min(6.0, float(args.get("fps", 3.5))))
        prod._require_allowed_range(source, start_ms, end_ms)
        eff_end = min(end_ms, start_ms + 4000)
        asset = prod.renderer.assets[source]
        out = cache_dir / f"strip-{fingerprint([asset.sha256, start_ms, eff_end, round(fps, 2), 12, 'strip-v1'])}.jpg"
        path = vision.render_action_strip(
            asset, prod.settings, start_ms, eff_end, out, prod.ctx.checkpoint, fps=fps, max_frames=12
        )
        return {
            "ok": True,
            "summary": f"展开素材 {source + 1} 动作条（{start_ms / 1000:.1f}s–{eff_end / 1000:.1f}s, {fps:.1f}fps）",
            "result": {"source": source, "start_ms": start_ms, "end_ms": eff_end, "fps": fps},
            "images": [(f"素材{source + 1} 连续动作条 {start_ms}..{eff_end}ms ({fps:.1f}fps)", path)],
        }

    def handle_preview_scene_frame(args: dict) -> dict:
        scene = prod._resolve_preview_scene(args.get("scene"))
        at_ms = max(0, min(int(args.get("at_ms", 0)), max(0, scene.duration - 34)))
        render_preview = getattr(prod.renderer, "render_scene_preview", None)
        if callable(render_preview):
            path = render_preview(scene, at_ms=at_ms)
        else:
            shot = scene.panels[0].model_copy(update={"start": scene.panels[0].start + at_ms})
            path = prod.renderer.frame(shot)
        return {
            "ok": True,
            "summary": f"预览分镜合成帧（布局 {scene.layout}, @{at_ms}ms）",
            "result": {"layout": scene.layout, "at_ms": at_ms, "duration": scene.duration},
            "images": [(f"分镜合成预览 {scene.layout} @{at_ms}ms", Path(path))],
        }

    def handle_load_skill(args: dict) -> dict:
        skill_id = str(args.get("skill_id") or "").strip().lower()
        skill = fc_skills.get_skill(skill_id, prod.settings.data_dir)
        if skill is None:
            available = [s.id for s in fc_skills.list_skills(prod.settings.data_dir)]
            raise ValueError(f"未找到 Skill「{skill_id}」，可用：{', '.join(available)}")
        if draft is not None and skill.id not in draft.loaded_skills:
            draft.loaded_skills.append(skill.id)
        if skill.category == "cover" and skill.ai_cover_prompt and draft is not None and not draft.cover_style_hint:
            # Allow activating a cover skill dynamically during a revision turn.
            prod.active_skills = [s for s in prod.active_skills if s.category != "cover"] + [skill]
        return {
            "ok": True,
            "summary": f"加载技能「{skill.name}」（{skill.category}）",
            "result": {
                "id": skill.id,
                "name": skill.name,
                "category": skill.category,
                "description": skill.description,
                "instructions": skill.body,
                "has_ai_cover_prompt": bool(skill.ai_cover_prompt),
            },
            "images": [],
        }

    _register("search_speech", handle_search_speech)
    _register("browse_contact_sheet", handle_browse_contact_sheet)
    _register("inspect_action_strip", handle_inspect_action_strip)
    _register("preview_scene_frame", handle_preview_scene_frame)
    _register("load_skill", handle_load_skill)

    if draft is None:
        return registry

    # --- Action Tools (mutate DraftSession) ---
    def handle_update_cover(args: dict) -> dict:
        cur = draft.cut.cover.model_dump()
        shot_data = dict(cur["shot"])
        if "source" in args and args["source"] is not None:
            shot_data["source"] = int(args["source"])
        if "start" in args and args["start"] is not None:
            shot_data["start"] = int(args["start"])
        if "focus_x" in args and args["focus_x"] is not None:
            shot_data["focus_x"] = float(args["focus_x"])
        if "focus_y" in args and args["focus_y"] is not None:
            shot_data["focus_y"] = float(args["focus_y"])
        if "zoom" in args and args["zoom"] is not None:
            shot_data["zoom"] = float(args["zoom"])

        new_shot = Shot.model_validate(shot_data)
        scope = prod.allowed.get(new_shot.source)
        if not scope or not (scope.start <= new_shot.start < scope.end - 34):
            bounds = f"{scope.start}..{scope.end}ms" if scope else "未授权"
            raise ValueError(f"封面帧越界（source={new_shot.source}, start={new_shot.start}ms，允许 {bounds}）")

        cur["shot"] = new_shot.model_dump()
        for field_name in ("brand_kicker", "subheadline", "caption_note"):
            if field_name in args:
                cur[field_name] = args[field_name]
        if "headline" in args and args["headline"]:
            cur["headline"] = str(args["headline"]).strip()
            cur["title"] = cur["headline"]
        if "line" in args and args["line"] in ("upper", "lower"):
            cur["line"] = args["line"]

        updated_cover = Cover.model_validate(cur)
        shot_changed = (
            updated_cover.shot.source != draft.cut.cover.shot.source
            or updated_cover.shot.start != draft.cut.cover.shot.start
        )
        draft.cut.cover = updated_cover
        draft.cover_changed = True
        if args.get("force_redraw"):
            draft.force_cover_redraw = True
        style_hint = str(args.get("style_hint") or "").strip()[:400]
        if style_hint:
            draft.cover_style_hint = style_hint
            draft.force_cover_redraw = True
        note = f"更新 3:4 封面（{'换帧 ' + str(updated_cover.shot.start) + 'ms' if shot_changed else '沿用原帧'} · {updated_cover.effective_headline()}）"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {
                "cover": updated_cover.model_dump(),
                "shot_changed": shot_changed,
                "force_redraw": draft.force_cover_redraw,
            },
            "images": [],
        }

    def handle_redraw_cover_backdrop(args: dict) -> dict:
        shot_data = draft.cut.cover.shot.model_dump()
        if "source" in args and args["source"] is not None:
            shot_data["source"] = int(args["source"])
        if "start" in args and args["start"] is not None:
            shot_data["start"] = int(args["start"])
        new_shot = Shot.model_validate(shot_data)
        scope = prod.allowed.get(new_shot.source)
        if not scope or not (scope.start <= new_shot.start < scope.end - 34):
            bounds = f"{scope.start}..{scope.end}ms" if scope else "未授权"
            raise ValueError(f"封面帧越界（source={new_shot.source}, start={new_shot.start}ms，允许 {bounds}）")
        draft.cut.cover = draft.cut.cover.model_copy(update={"shot": new_shot})
        draft.cover_changed = True
        draft.force_cover_redraw = True
        style_hint = str(args.get("style_hint") or "").strip()[:400]
        if style_hint:
            draft.cover_style_hint = style_hint
        note = f"标记强制重绘 3:4 封面 AI 底图（source={new_shot.source} {new_shot.start}ms）"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {
                "shot": new_shot.model_dump(),
                "force_redraw": True,
                "style_hint": draft.cover_style_hint,
            },
            "images": [],
        }

    def handle_update_publish_copy(args: dict) -> dict:
        updated_fields: list[str] = []
        if "title" in args and str(args["title"] or "").strip():
            draft.cut.title = str(args["title"]).strip()[:36]
            updated_fields.append("作品标题")
        if "publish_title" in args and args["publish_title"] is not None:
            draft.cut.publish_title = str(args["publish_title"]).strip()[:120]
            updated_fields.append("发布标题")
        if "publish_body" in args and args["publish_body"] is not None:
            draft.cut.publish_body = str(args["publish_body"]).strip()[:1000]
            updated_fields.append("正文摘要")
        if "hashtags" in args and isinstance(args["hashtags"], list):
            draft.cut.hashtags = _normalize_hashtags(args["hashtags"], limit=8)
            updated_fields.append("话题标签")
        if not updated_fields:
            raise ValueError("update_publish_copy 至少需要提供一个要修改的文案字段")
        # Re-validate full Cut constraints
        draft.cut = Cut.model_validate(draft.cut.model_dump())
        draft.copy_changed = True
        note = f"更新发布文案（{'、'.join(updated_fields)}）"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {
                "title": draft.cut.title,
                "publish_title": draft.cut.publish_title,
                "publish_body": draft.cut.publish_body,
                "hashtags": list(draft.cut.hashtags),
            },
            "images": [],
        }

    def handle_edit_scene_subtitles(args: dict) -> dict:
        edits = args.get("edits")
        if not isinstance(edits, list) or not edits:
            raise ValueError("edits 必须是非空数组")
        total = len(draft.cut.scenes)
        touched: list[int] = []
        for item in edits:
            if not isinstance(item, dict):
                raise ValueError("edits 每项必须是对象")
            idx = int(item["scene_index"]) - 1
            if not (0 <= idx < total):
                raise ValueError(f"分镜序号 {idx + 1} 超出范围（共 {total} 镜）")
            scene = draft.cut.scenes[idx]
            if "captions" in item and isinstance(item["captions"], list):
                scene.captions = [TimedCaption.model_validate(c) for c in item["captions"]]
                if "caption" not in item:
                    scene.caption = None
            elif "caption" in item:
                raw_cap = item["caption"]
                scene.caption = str(raw_cap).strip() if isinstance(raw_cap, str) and raw_cap.strip() else None
                scene.captions = []
            if "badge" in item:
                raw_badge = item["badge"]
                scene.badge = str(raw_badge).strip() if isinstance(raw_badge, str) and raw_badge.strip() else None
            if "line" in item and item["line"] in ("upper", "middle", "lower"):
                scene.line = item["line"]
            touched.append(idx + 1)
        # Re-validate scene models cleanly
        draft.cut = Cut.model_validate(draft.cut.model_dump())
        draft.scenes_changed = True
        nums = "、".join(f"#{n}" for n in sorted(set(touched)))
        note = f"修改分镜字幕/角标（第 {nums} 镜）"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {"edited_scenes": sorted(set(touched))},
            "images": [],
        }

    def handle_change_music(args: dict) -> dict:
        music = str(args.get("music") or "").strip()
        if music not in ("pulse", "breeze", "none"):
            raise ValueError(f"不支持的配乐类型：{music}")
        draft.cut.music = music
        draft.music_changed = True
        note = f"切换背景配乐为 {music}"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {"music": music},
            "images": [],
        }

    def handle_recompose_full_cut(args: dict) -> dict:
        instruction = str(args.get("instruction") or "").strip()
        if not instruction:
            raise ValueError("instruction 不能为空")
        skill_id = str(args.get("editing_skill_id") or "").strip().lower()
        if skill_id:
            skill = fc_skills.get_skill(skill_id, prod.settings.data_dir)
            if skill and skill.category == "editing":
                prod.active_skills = [s for s in prod.active_skills if s.category != "editing"] + [skill]
                if skill.id not in draft.loaded_skills:
                    draft.loaded_skills.append(skill.id)
        new_cut, question = prod.recompose_cut_on_demand(instruction)
        if new_cut is None:
            draft.full_recompose_question = question or "素材信息不足，未能重剪整片"
            return {
                "ok": False,
                "summary": f"整片重剪未产出新方案：{draft.full_recompose_question[:80]}",
                "result": {"ok": False, "question": draft.full_recompose_question},
                "images": [],
            }
        # Preserve any earlier cover/copy/music tweaks if user combined them? No, full recompose supersedes scenes
        # while we preserve explicit cover_redraw flag if already set.
        draft.cut = new_cut
        draft.scenes_changed = True
        draft.cover_changed = True
        draft.copy_changed = True
        draft.music_changed = True
        draft.full_recomposed = True
        draft.full_recompose_question = question or ""
        note = f"已完成整片重剪（共 {len(new_cut.scenes)} 镜，切入角度：{new_cut.angle}）"
        draft.actions_taken.append(note)
        return {
            "ok": True,
            "summary": note,
            "result": {
                "angle": new_cut.angle,
                "title": new_cut.title,
                "scene_count": len(new_cut.scenes),
                "question": question or "",
            },
            "images": [],
        }

    _register("update_cover", handle_update_cover)
    _register("redraw_cover_backdrop", handle_redraw_cover_backdrop)
    _register("update_publish_copy", handle_update_publish_copy)
    _register("edit_scene_subtitles", handle_edit_scene_subtitles)
    _register("change_music", handle_change_music)
    _register("recompose_full_cut", handle_recompose_full_cut)

    return registry
