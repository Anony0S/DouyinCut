from copy import deepcopy
import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

from pydantic import Field, field_validator

from ...core.config import Settings
from ...core.domain import Asset, Model, Plan
from ...media.processing import MediaError, convert_to_mp4, prepare_cover_jpeg, probe, run_process
from ..._vendor.pyJianYingDraft import (
    ClipSettings,
    DraftFolder,
    ScriptFile,
    TextBackground,
    TextBorder,
    TextSegment,
    TextStyle,
    Timerange,
    TrackType,
    VideoMaterial,
    VideoSegment,
)

_COVER_PATH_PLACEHOLDER = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##"
_COVER_DURATION_US = 5_000_000
_COVER_SEGMENT_DURATION_US = 3_000_000
_LOCAL_MEDIA_TYPE = 0
_CONFIG_ID = "jianying_drafts"
_SUBTITLE_STYLE_CONFIG_ID = "jianying_subtitle_style"
_HEX_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
_LEADING_PUNCTUATION = frozenset("，。！？、；：,.!?;:）】》」』”’)]}>…—~·")
_UNINDEXED_SOURCE_SUFFIXES = {".ts", ".m2ts", ".mts", ".flv"}


class JianyingSubtitleStyle(Model):
    font_size: float = Field(default=5.0, ge=3.0, le=20.0, allow_inf_nan=False)
    transform_y: float = Field(default=-0.8, ge=-0.95, le=0.95, allow_inf_nan=False)
    text_color: str = Field(default="#ffffff")
    border_enabled: bool = True
    border_color: str = Field(default="#000000")
    border_width: float = Field(default=35.0, ge=0.0, le=100.0, allow_inf_nan=False)
    background_enabled: bool = False
    background_color: str = Field(default="#000000")
    background_alpha: float = Field(default=0.6, ge=0.0, le=1.0, allow_inf_nan=False)
    max_chars_per_line: int = Field(default=0, ge=0, le=30)

    @field_validator("text_color", "border_color", "background_color")
    @classmethod
    def _validate_hex_color(cls, value: str) -> str:
        if not isinstance(value, str) or not _HEX_COLOR_PATTERN.match(value):
            raise ValueError("颜色格式必须为 #RRGGBB")
        return value.lower()


DEFAULT_JIANYING_SUBTITLE_STYLE = JianyingSubtitleStyle()


def _hex_to_rgb_tuple(color: str) -> tuple[float, float, float]:
    if not isinstance(color, str) or not _HEX_COLOR_PATTERN.match(color):
        raise ValueError("颜色格式必须为 #RRGGBB")
    return (
        int(color[1:3], 16) / 255.0,
        int(color[3:5], 16) / 255.0,
        int(color[5:7], 16) / 255.0,
    )


def wrap_subtitle_text(text: str, max_chars_per_line: int) -> str:
    if max_chars_per_line <= 0 or not text:
        return text
    wrapped_paragraphs: list[str] = []
    for paragraph in text.split("\n"):
        if len(paragraph) <= max_chars_per_line:
            wrapped_paragraphs.append(paragraph)
            continue
        lines: list[str] = []
        index = 0
        length = len(paragraph)
        while index < length:
            end = min(index + max_chars_per_line, length)
            while end < length and paragraph[end] in _LEADING_PUNCTUATION:
                end += 1
            lines.append(paragraph[index:end])
            index = end
            while index < length and paragraph[index] == " ":
                index += 1
        wrapped_paragraphs.append("\n".join(lines))
    return "\n".join(wrapped_paragraphs)


def _resolve_jianying_subtitle_style(store) -> JianyingSubtitleStyle:
    if store is None:
        return DEFAULT_JIANYING_SUBTITLE_STYLE
    try:
        raw = store.get("config", _SUBTITLE_STYLE_CONFIG_ID).get("config")
    except KeyError:
        return DEFAULT_JIANYING_SUBTITLE_STYLE
    if raw is None:
        return DEFAULT_JIANYING_SUBTITLE_STYLE
    return JianyingSubtitleStyle.model_validate(raw)


def jianying_subtitle_style(store) -> dict:
    style = _resolve_jianying_subtitle_style(store)
    return {
        **style.model_dump(),
        "is_default": style.model_dump() == DEFAULT_JIANYING_SUBTITLE_STYLE.model_dump(),
    }


def save_jianying_subtitle_style(store, payload: dict | JianyingSubtitleStyle | None) -> dict:
    if payload is None:
        config_value = None
    elif isinstance(payload, JianyingSubtitleStyle):
        config_value = payload.model_dump()
    elif isinstance(payload, dict):
        config_value = JianyingSubtitleStyle.model_validate(payload).model_dump()
    else:
        raise ValueError("字幕样式参数格式无效")
    data = {"id": _SUBTITLE_STYLE_CONFIG_ID, "config": config_value}
    with store.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO objects VALUES ('config', ?, 1, ?, ?)",
            (_SUBTITLE_STYLE_CONFIG_ID, json.dumps(data, ensure_ascii=False), time.time()),
        )
    return jianying_subtitle_style(store)


def configured_drafts_dir(store) -> str | None:
    if store is None:
        return None
    try:
        raw = store.get("config", _CONFIG_ID).get("config", {}).get("drafts_dir")
    except KeyError:
        return None
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    return value or None


def _is_accessible_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def detected_default_draft_root() -> Path | None:
    if sys.platform != "win32":
        return None
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    candidates = [
        Path(local_app_data) / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft",
        Path(local_app_data) / "Jianying" / "User Data" / "Projects" / "com.lveditor.draft",
    ]
    for path in candidates:
        if _is_accessible_dir(path):
            return path.resolve()
    return None


def jianying_drafts_status(store) -> dict:
    configured = configured_drafts_dir(store)
    detected = detected_default_draft_root()
    detected_str = str(detected) if detected is not None else None
    if configured is not None:
        candidate = Path(configured)
        exists = _is_accessible_dir(candidate)
        return {
            "configured_dir": configured,
            "detected_dir": detected_str,
            "effective_dir": configured,
            "source": "custom",
            "exists": exists,
        }
    if detected is not None:
        return {
            "configured_dir": None,
            "detected_dir": detected_str,
            "effective_dir": detected_str,
            "source": "detected",
            "exists": True,
        }
    return {
        "configured_dir": None,
        "detected_dir": None,
        "effective_dir": None,
        "source": "missing",
        "exists": False,
    }


def save_configured_drafts_dir(store, drafts_dir: str | None) -> dict:
    normalized: str | None = None
    if drafts_dir is not None:
        text = drafts_dir.strip()
        if text:
            candidate = Path(text).expanduser()
            if not candidate.is_absolute():
                raise ValueError("剪映草稿目录必须是绝对路径")
            try:
                exists = candidate.exists()
                is_dir = candidate.is_dir()
            except OSError:
                raise ValueError("无法访问所选剪映草稿目录，请检查磁盘或权限后重试") from None
            if exists and not is_dir:
                raise ValueError("所选路径不是文件夹，请选择剪映草稿根目录")
            if not is_dir:
                raise ValueError("所选剪映草稿目录不存在，请检查路径后重试")
            normalized = str(candidate.resolve())
    data = {"id": _CONFIG_ID, "config": {"drafts_dir": normalized}}
    with store.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO objects VALUES ('config', ?, 1, ?, ?)",
            (_CONFIG_ID, json.dumps(data, ensure_ascii=False), time.time()),
        )
    return jianying_drafts_status(store)


def draft_root(store=None, *, override: Path | None = None) -> Path:
    if override is not None:
        path = Path(override).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
    configured = configured_drafts_dir(store)
    if configured is not None:
        path = Path(configured)
        if not _is_accessible_dir(path):
            raise RuntimeError(
                f"已设置的剪映草稿目录不存在：{configured}；请在「本地设置 → 剪映草稿目录」中重新选择"
            )
        return path.resolve()
    detected = detected_default_draft_root()
    if detected is not None:
        return detected
    if sys.platform != "win32":
        raise RuntimeError("未设置剪映草稿目录；请在「本地设置 → 剪映草稿目录」中选择草稿根目录")
    raise RuntimeError("未找到剪映默认草稿目录；请在「本地设置 → 剪映草稿目录」中手动选择剪映的草稿根目录")


def _draft_name(name: str, plan: Plan, job_id: str) -> str:
    asset_id = plan.clips[0].source_asset_id
    asset_token = re.sub(r"[^A-Za-z0-9]", "", asset_id)[-6:] or "asset"
    plan_token = re.sub(r"[^A-Za-z0-9]", "", plan.id)[-6:] or "plan"
    job_token = re.sub(r"[^A-Za-z0-9]", "", job_id)[-4:] or "job"
    return f"DC_{asset_token}_{plan_token}_r{plan.revision}_{job_token}"


def _local_media_entry(path: Path, *, name: str, media_type: str, duration_us: int,
                       width: int, height: int, local_material_id: str | None = None) -> dict:
    imported_at_us = time.time_ns() // 1_000
    # 剪映的 import_time_ms 字段实际使用微秒。
    return {
        "ai_group_type": "",
        "create_time": int(path.stat().st_mtime),
        "duration": duration_us,
        "enter_from": 0,
        "extra_info": f"{name}{path.suffix}",
        "file_Path": path.as_posix(),
        "height": height,
        "id": local_material_id or str(uuid.uuid4()),
        "import_time": imported_at_us // 1_000_000,
        "import_time_ms": imported_at_us,
        "item_source": 1,
        "material_color_tag": "",
        "md5": "",
        "metetype": media_type,
        "roughcut_time_range": (
            {"start": 0, "duration": duration_us}
            if media_type == "video" else {"start": -1, "duration": -1}
        ),
        "sub_time_range": {"start": -1, "duration": -1},
        "type": _LOCAL_MEDIA_TYPE,
        "width": width,
    }


def _copy_source(source: Path, target: Path, checkpoint) -> None:
    if not source.is_file():
        raise MediaError("项目原素材已移动或删除，无法生成剪映草稿")
    if checkpoint:
        checkpoint()
    with source.open("rb") as input_file, target.open("wb") as output:
        while block := input_file.read(8 * 1024 * 1024):
            output.write(block)
            if checkpoint:
                checkpoint()


def _build_cover_draft(image: VideoMaterial, draft_id: str) -> dict:
    cover_script = ScriptFile(1080, 1440, 30, maintrack_adsorb=True)
    cover_track = "DouyinCut 封面"
    cover_script.add_track(TrackType.video, cover_track)
    cover_script.add_segment(VideoSegment(
        image,
        Timerange(0, _COVER_DURATION_US),
        source_timerange=Timerange(0, _COVER_DURATION_US),
        speed=1.0,
    ), cover_track)
    cover_script.content.update({
        "id": draft_id,
        "name": "DouyinCut 封面",
        "create_time": int(time.time()),
        "update_time": int(time.time()),
        "duration": _COVER_DURATION_US,
    })
    return json.loads(cover_script.dumps())


def create_jianying_draft(plan: Plan, assets: dict[str, Asset], settings: Settings,
                          job_id: str, checkpoint=None, progress=None,
                          cover_image_path: Path | None = None,
                          reference_image_paths: tuple[Path, ...] = (),
                          *, store=None, drafts_dir: Path | None = None) -> dict:
    root = draft_root(store, override=drafts_dir)
    source_asset = assets[plan.clips[0].source_asset_id]
    name = _draft_name(source_asset.name, plan, job_id)
    draft_path = root / name
    if draft_path.exists():
        marker_path = draft_path / "douyincut_draft.json"
        if not marker_path.is_file():
            raise FileExistsError("同名剪映草稿已存在，为避免覆盖用户工程已停止生成")
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if marker.get("job_id") != job_id or marker.get("plan_id") != plan.id or marker.get("revision") != plan.revision:
            raise FileExistsError("同名剪映草稿不属于当前任务，为避免覆盖用户工程已停止生成")
        if marker.get("state") == "complete" and (draft_path / "draft_info.json").is_file() and (draft_path / "Resources").is_dir():
            return {"draft_path": str(draft_path), "draft_name": name, "plan_id": plan.id,
                    "revision": plan.revision, "clip_count": len(plan.clips),
                    "subtitle_count": len(plan.subtitles), "duration_us": plan.duration_us}
        shutil.rmtree(draft_path)

    created = False
    try:
        folder = DraftFolder(str(root))
        script = folder.create_draft(name, plan.canvas.width, plan.canvas.height, plan.canvas.fps)
        (draft_path / "douyincut_draft.json").write_text(json.dumps({
            "job_id": job_id, "plan_id": plan.id, "revision": plan.revision, "state": "building",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        resources = draft_path / "Resources"
        resources.mkdir()
        local_media = []
        cover_resource = None
        if cover_image_path is not None:
            source_cover = Path(cover_image_path).resolve()
            if not source_cover.is_file():
                raise MediaError("所选封面文件已移动或删除")
            suffix = source_cover.suffix.lower()
            if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
                raise MediaError("所选封面格式不受支持")
            for index, reference_path in enumerate(reference_image_paths, start=1):
                if checkpoint:
                    checkpoint()
                if not reference_path.is_file():
                    raise MediaError("商品参考图已移动或删除，请重新打开封面弹窗")
                reference_suffix = reference_path.suffix.lower()
                if reference_suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
                    raise MediaError("商品参考图格式不受支持")
                reference_copy = resources / f"DouyinCut_reference_{index:03}{reference_suffix}"
                shutil.copyfile(reference_path, reference_copy)
                reference = VideoMaterial(str(reference_copy), duration=_COVER_DURATION_US, ffprobe=settings.ffprobe)
                local_media.append(_local_media_entry(
                    reference_copy, name=f"商品参考图 {index:02}", media_type="photo",
                    duration_us=_COVER_DURATION_US, width=reference.width, height=reference.height,
                ))
            cover_resource = resources / "DouyinCut_cover.jpg"
            prepare_cover_jpeg(source_cover, cover_resource, settings, checkpoint=checkpoint)
            script.content.pop("static_cover_image_path", None)
            cover_resources = resources / "cover"
            cover_resources.mkdir()
            cover_resource_copy = cover_resources / f"{uuid.uuid4()}.jpg"
            shutil.copy2(cover_resource, cover_resource_copy)
            image = VideoMaterial(str(cover_resource_copy), material_name="DouyinCut 封面",
                                  duration=_COVER_DURATION_US, ffprobe=settings.ffprobe)
            image.material_type = "photo"
            image.duration = _COVER_DURATION_US
            image.local_material_id = cover_resource_copy.stem
            image.path = f"{_COVER_PATH_PLACEHOLDER}/Resources/cover/{cover_resource_copy.name}"
            cover_draft_id = uuid.uuid4().hex.upper()
            cover_draft = _build_cover_draft(image, cover_draft_id)
            script.content["cover_enable"] = True
            script.content["cover"] = {
                "type": "image",
                "sub_type": "local",
                "cover_draft_id": cover_draft_id,
                "cover_draft": cover_draft,
            }
            script.imported_materials["drafts"] = [{
                "id": cover_draft_id,
                "draft": cover_draft,
            }]
            shutil.copy2(cover_resource, draft_path / "draft_cover.jpg")
        prepared_sources: dict[str, tuple[Path, dict, VideoMaterial]] = {}
        unique_asset_ids = list(dict.fromkeys(clip.source_asset_id for clip in plan.clips))
        source_entries = []
        for source_seq, asset_id in enumerate(unique_asset_ids, start=1):
            asset = assets[asset_id]
            source = Path(asset.path)
            if not source.is_file():
                raise MediaError("项目原素材已移动或删除，无法生成剪映草稿")
            stem = "DouyinCut_source" if source_seq == 1 else f"DouyinCut_source_{source_seq:02}"
            if source.suffix.lower() in _UNINDEXED_SOURCE_SUFFIXES:
                source_copy = resources / f"{stem}.mp4"
                convert_to_mp4(source, source_copy, settings, checkpoint)
            else:
                source_copy = resources / f"{stem}{source.suffix.lower()}"
                _copy_source(source, source_copy, checkpoint)
            media = probe(source_copy, settings)
            base_material = VideoMaterial(
                str(source_copy),
                material_name=f"原素材 - {Path(asset.name).stem}",
                duration=media["duration_us"],
                ffprobe=settings.ffprobe,
            )
            base_material.duration = media["duration_us"]
            base_material.width = media["width"]
            base_material.height = media["height"]
            base_material.path = str(source_copy.resolve())
            base_material.local_material_id = str(uuid.uuid4())
            prepared_sources[asset_id] = (source_copy, media, base_material)
            source_entries.append(_local_media_entry(
                source_copy,
                name=f"原素材 - {Path(asset.name).stem}",
                media_type="video",
                duration_us=media["duration_us"],
                width=media["width"],
                height=media["height"],
                local_material_id=base_material.local_material_id,
            ))
        local_media = [*source_entries, *local_media]
        script.add_track(TrackType.video, "DouyinCut 视频")
        timeline_cursor = 0
        clip_timeline = []
        tolerance = max(200_000, 2_000_000 // plan.canvas.fps)
        for index, clip in enumerate(plan.clips):
            if checkpoint:
                checkpoint()
            asset = assets[clip.source_asset_id]
            _source_copy, media, base_material = prepared_sources[clip.source_asset_id]
            audio_start_us = media["audio_start_us"] if asset.has_audio else media["video_start_us"]
            media_start_us = (
                min(media["video_start_us"], media["audio_start_us"])
                if asset.has_audio else media["video_start_us"]
            )
            stream_offset_us = max(0, audio_start_us - media_start_us)
            source_start_us = max(0, clip.source_start_us + stream_offset_us)
            clip_duration_us = min(clip.duration_us, media["duration_us"] - source_start_us)
            if (
                source_start_us >= media["duration_us"]
                or clip_duration_us <= 0
                or abs(clip_duration_us - clip.duration_us) > tolerance
            ):
                raise MediaError(f"第 {index + 1} 段剪映素材时长与方案不一致")
            # Give each timeline segment its own material_id pointing to the shared full source
            # file so per-clip adjustments stay isolated while edges can be freely trimmed in Jianying.
            material = deepcopy(base_material)
            material.material_id = uuid.uuid4().hex
            material.material_name = f"片段 {index + 1:02}"
            segment = VideoSegment(
                material,
                Timerange(timeline_cursor, clip_duration_us),
                source_timerange=Timerange(source_start_us, clip_duration_us),
                speed=1.0,
                volume=10 ** (clip.audio_gain_db / 20),
            )
            script.add_segment(segment, "DouyinCut 视频")
            clip_timeline.append((clip.timeline_start_us, clip.duration_us,
                                  timeline_cursor, clip_duration_us))
            timeline_cursor += clip_duration_us
            if progress:
                progress((index + 1) / (len(plan.clips) + 1))

        if plan.subtitles:
            text_track_name = "DouyinCut 字幕"
            script.add_track(TrackType.text, text_track_name, relative_index=999)

            def map_timeline_time(time_us: int) -> int:
                for planned_start, planned_duration, actual_start, actual_duration in clip_timeline:
                    planned_end = planned_start + planned_duration
                    if planned_start <= time_us < planned_end:
                        offset = time_us - planned_start
                        return actual_start + round(offset * actual_duration / planned_duration)
                if time_us == plan.duration_us and clip_timeline:
                    _, _, actual_start, actual_duration = clip_timeline[-1]
                    return actual_start + actual_duration
                raise MediaError("字幕时间超出剪映草稿视频时间线")

            style_config = _resolve_jianying_subtitle_style(store)
            subtitle_style = TextStyle(
                size=style_config.font_size,
                bold=True,
                color=_hex_to_rgb_tuple(style_config.text_color),
                align=1,
                auto_wrapping=True,
                max_line_width=0.86,
            )
            subtitle_position = ClipSettings(transform_y=style_config.transform_y)
            subtitle_border = (
                TextBorder(
                    color=_hex_to_rgb_tuple(style_config.border_color),
                    width=style_config.border_width,
                )
                if style_config.border_enabled
                else None
            )
            subtitle_background = (
                TextBackground(
                    color=style_config.background_color,
                    alpha=style_config.background_alpha,
                )
                if style_config.background_enabled
                else None
            )
            for subtitle in plan.subtitles:
                start_us = map_timeline_time(subtitle.start_us)
                end_us = map_timeline_time(subtitle.end_us)
                if end_us <= start_us:
                    raise MediaError("字幕时间映射后长度无效")
                script.add_segment(TextSegment(
                    wrap_subtitle_text(subtitle.text, style_config.max_chars_per_line),
                    Timerange(start_us, end_us - start_us),
                    style=subtitle_style,
                    clip_settings=subtitle_position,
                    border=subtitle_border,
                    background=subtitle_background,
                ), text_track_name)

        for material in script.materials.videos:
            material_path = Path(material.path).resolve()
            if material_path.parent != resources.resolve() or not material_path.is_file():
                raise MediaError("剪映草稿素材路径未能正确绑定到工程目录")
        if cover_resource is not None:
            # 剪映“设为封面”后的样本将封面片段放在主时间线尾部之后。
            cover_segment = cover_draft["tracks"][0]["segments"][0]
            end_frame = (timeline_cursor * plan.canvas.fps + 999_999) // 1_000_000
            cover_segment["target_timerange"] = {
                "start": (end_frame + plan.canvas.fps + 1) * 1_000_000 // plan.canvas.fps,
                "duration": _COVER_SEGMENT_DURATION_US,
            }
            cover_segment["render_index"] = 101
            cover_segment["track_render_index"] = 101
            cover_draft["materials"]["videos"][0]["check_flag"] = 62978047
        script.content["name"] = name
        script.content["id"] = uuid.uuid4().hex.upper()
        script.content["create_time"] = int(time.time())
        script.content["update_time"] = int(time.time())
        script.save()

        meta_path = draft_path / "draft_meta_info.json"
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        metadata.update({"draft_id": script.content["id"], "draft_name": name,
                         "draft_root_path": str(root), "draft_fold_path": str(root),
                         "tm_duration": plan.duration_us / 1_000_000,
                         "tm_draft_cloud_modified": int(time.time())})
        if cover_resource is not None:
            metadata["draft_cover"] = "draft_cover.jpg"
            local_media.append(_local_media_entry(
                cover_resource_copy, name=image.material_name, media_type="photo",
                duration_us=image.duration, width=image.width, height=image.height,
                local_material_id=image.local_material_id,
            ))
        media_group = next(group for group in metadata["draft_materials"] if group["type"] == _LOCAL_MEDIA_TYPE)
        media_group["value"] = local_media
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        settings_path = draft_path / "draft_settings"
        settings_text = settings_path.read_text(encoding="utf-8")
        settings_text = settings_text.replace("draft_create_time=0", f"draft_create_time={int(time.time())}")
        settings_text = settings_text.replace("draft_last_edit_time=0", f"draft_last_edit_time={int(time.time())}")
        settings_path.write_text(settings_text, encoding="utf-8")
        marker_path = draft_path / "douyincut_draft.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["state"] = "complete"
        if cover_resource is not None:
            marker["timeline_cover_pending"] = script.content["id"]
        marker_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        if checkpoint:
            checkpoint()
        if progress:
            progress(1)
        created = True
        return {"draft_path": str(draft_path), "draft_name": name, "plan_id": plan.id,
                "revision": plan.revision, "clip_count": len(plan.clips),
                "subtitle_count": len(plan.subtitles), "duration_us": plan.duration_us}
    finally:
        if not created:
            shutil.rmtree(draft_path, ignore_errors=True)
