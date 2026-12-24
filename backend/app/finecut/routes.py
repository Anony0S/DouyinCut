import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import HTTPException, Request as HttpRequest
from fastapi.responses import FileResponse
from pydantic import Field, field_validator

from ..ai import providers
from ..ai.providers import asr_api_key, model_api_key
from ..core.credentials import read_secret, secret_preview, write_secret
from ..core.domain import Asset, Model, new_id
from ..media.processing import MediaError, run_process
from . import skills as fc_skills
from . import tools as fc_tools
from .media import digest
from .protocol import (
    ALLOWED_REVIEW_KEY_SLOTS,
    Request,
    Source,
    _normalize_review_base_url,
    is_bailian_url as _is_bailian_url,
)
from .scope import inspect_range
from .service import _read_secret, can_handoff, confirm_version, current_evidence, delete_session, sources, verify_pair, versions

_ORIG_ROUTE_READ_SECRET = read_secret


def _read_route_secret(name: str) -> str | None:
    if read_secret is not _ORIG_ROUTE_READ_SECRET:
        return read_secret(name)
    return _read_secret(name)

FINECUT_SETTINGS_CACHE_KEY = "finecut-settings"
FINECUT_REVIEW_KEY_SLOT = "finecut_review_api_key"
DEFAULT_FINECUT_TARGET_DURATION = 60
DEFAULT_FINECUT_DURATION_TOLERANCE = 15
DEFAULT_FINECUT_COUNT = 1
DEFAULT_FINECUT_MUSIC = "auto"
DEFAULT_FINECUT_AI_COVER_ENABLED = True
ALLOWED_DEFAULT_FINECUT_MUSIC = frozenset({"auto", "pulse", "breeze", "none"})


class AutoFinecutConfigError(ValueError):
    """Raised when cloud/OSS/review prerequisites are incomplete for auto finecut."""


class FinecutSettingsUpdate(Model):
    music_dir: str = Field(default="", max_length=500)
    export_dir: str | None = Field(default=None, max_length=500)
    review_base_url: str = Field(default="", max_length=500)
    review_model_id: str = Field(default="", max_length=100)
    review_api_key_slot: str = Field(default="", max_length=64)
    review_api_key: str | None = Field(default=None, max_length=20000)
    clear_review_api_key: bool = False
    default_target_duration: int | None = Field(default=None, ge=15, le=150)
    default_duration_tolerance: int | None = Field(default=None, ge=0, le=30)
    default_count: int | None = Field(default=None, ge=1, le=6)
    default_music: Literal["auto", "pulse", "breeze", "none"] | None = None
    default_instructions: str | None = Field(default=None, max_length=2000)
    ai_cover_enabled: bool | None = None
    ai_cover_prompt: str | None = Field(default=None, max_length=2000)
    default_skills: list[str] | None = Field(default=None, max_length=12)

    @field_validator("review_base_url", mode="before")
    @classmethod
    def _validate_review_base_url(cls, value):
        if value is None:
            return ""
        if isinstance(value, str):
            return _normalize_review_base_url(value)
        return value

    @field_validator("music_dir", mode="before")
    @classmethod
    def _validate_music_dir(cls, value):
        if value is None:
            return ""
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("本地音乐目录路径包含无效字符")
        if cleaned:
            candidate = Path(cleaned).expanduser()
            try:
                if candidate.exists() and not candidate.is_dir():
                    raise ValueError("本地音乐路径必须是文件夹")
            except OSError:
                raise ValueError("无法访问所填本地音乐目录") from None
        return cleaned

    @field_validator("export_dir", mode="before")
    @classmethod
    def _validate_export_dir(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("导出文件夹路径包含无效字符")
        if cleaned:
            candidate = Path(cleaned).expanduser()
            try:
                if candidate.exists() and not candidate.is_dir():
                    raise ValueError("导出路径必须是文件夹")
            except OSError:
                raise ValueError("无法访问所填导出文件夹") from None
        return cleaned

    @field_validator("review_model_id", mode="before")
    @classmethod
    def _validate_review_model_id(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("review_api_key_slot", mode="before")
    @classmethod
    def _validate_review_api_key_slot(cls, value):
        if value is None:
            return ""
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if cleaned and cleaned not in ALLOWED_REVIEW_KEY_SLOTS:
            raise ValueError(f"不支持的审片密钥槽位：{cleaned}")
        return cleaned


class ReviewConnectionTestRequest(Model):
    review_base_url: str = Field(default="", max_length=500)
    review_model_id: str = Field(default="", max_length=100)
    review_api_key_slot: str = Field(default="", max_length=64)
    review_api_key: str | None = Field(default=None, max_length=20000)

    @field_validator("review_base_url", mode="before")
    @classmethod
    def _validate_url(cls, value):
        if value is None:
            return ""
        return _normalize_review_base_url(value) if isinstance(value, str) else value

    @field_validator("review_model_id", mode="before")
    @classmethod
    def _strip_model(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("review_api_key_slot", mode="before")
    @classmethod
    def _validate_slot(cls, value):
        if value is None:
            return ""
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and cleaned not in ALLOWED_REVIEW_KEY_SLOTS:
                raise ValueError(f"不支持的审片密钥槽位：{cleaned}")
            return cleaned
        return value


class MusicLibraryScanRequest(Model):
    directory: str = Field(min_length=1, max_length=500)


class ExportVersionRequest(Model):
    directory: str | None = Field(default=None, max_length=500)
    title: str | None = Field(default=None, max_length=120)
    open_folder: bool = True


class SkillUpsertRequest(Model):
    name: str = Field(min_length=1, max_length=80)
    category: Literal["editing", "cover", "copy"] = "editing"
    description: str = Field(default="", max_length=240)
    body: str = Field(min_length=1, max_length=8000)
    default: bool = False
    ai_cover_prompt: str = Field(default="", max_length=3000)
    tags: list[str] = Field(default_factory=list, max_length=8)


_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


def _sanitize_export_name(raw: str, fallback: str = "精剪成片") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > 64:
        cleaned = cleaned[:64].rstrip(" .")
    if not cleaned or cleaned.upper() in _WIN_RESERVED_NAMES:
        return fallback
    return cleaned


def _load_finecut_settings(store) -> dict:
    raw = store.cached(FINECUT_SETTINGS_CACHE_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    try:
        duration = int(raw.get("default_target_duration", DEFAULT_FINECUT_TARGET_DURATION))
    except (TypeError, ValueError):
        duration = DEFAULT_FINECUT_TARGET_DURATION
    duration = max(15, min(150, duration))
    try:
        tolerance = int(raw.get("default_duration_tolerance", DEFAULT_FINECUT_DURATION_TOLERANCE))
    except (TypeError, ValueError):
        tolerance = DEFAULT_FINECUT_DURATION_TOLERANCE
    tolerance = max(0, min(30, tolerance))
    try:
        count = int(raw.get("default_count", DEFAULT_FINECUT_COUNT))
    except (TypeError, ValueError):
        count = DEFAULT_FINECUT_COUNT
    count = max(1, min(6, count))
    music = str(raw.get("default_music") or DEFAULT_FINECUT_MUSIC).strip()
    if music not in ALLOWED_DEFAULT_FINECUT_MUSIC:
        music = DEFAULT_FINECUT_MUSIC
    instructions = str(raw.get("default_instructions") or "").strip()[:2000]
    ai_cover_enabled = bool(raw.get("ai_cover_enabled", DEFAULT_FINECUT_AI_COVER_ENABLED))
    ai_cover_prompt = str(raw.get("ai_cover_prompt") or "").strip()[:2000]
    raw_skills = raw.get("default_skills")
    default_skills = (
        [str(s).strip().lower() for s in raw_skills if str(s).strip()][:12]
        if isinstance(raw_skills, list)
        else []
    )
    return {
        "music_dir": str(raw.get("music_dir") or "").strip(),
        "export_dir": str(raw.get("export_dir") or "").strip(),
        "review_base_url": str(raw.get("review_base_url") or "").strip(),
        "review_model_id": str(raw.get("review_model_id") or "").strip(),
        "review_api_key_slot": str(raw.get("review_api_key_slot") or "").strip(),
        "default_target_duration": duration,
        "default_duration_tolerance": tolerance,
        "default_count": count,
        "default_music": music,
        "default_instructions": instructions,
        "ai_cover_enabled": ai_cover_enabled,
        "ai_cover_prompt": ai_cover_prompt,
        "default_skills": default_skills,
    }


def _finecut_settings_response(store, cloud_config=None) -> dict:
    saved = _load_finecut_settings(store)
    raw_key = read_secret(FINECUT_REVIEW_KEY_SLOT) or ""
    image_model = ""
    image_ready = False
    if cloud_config is not None:
        try:
            cfg = cloud_config()
            image_model = str(getattr(cfg, "image_model", "") or "").strip()
            image_ready = bool(
                getattr(cfg, "image_base_url", "")
                and image_model
                and read_secret("image_generation_api_key")
            )
        except Exception:
            image_ready = False
    return {
        **saved,
        "has_review_api_key": bool(raw_key),
        "review_api_key_preview": secret_preview(raw_key),
        "image_model_ready": image_ready,
        "image_model_name": image_model,
    }


def prepare_auto_finecut_snapshot(store) -> dict:
    """Validate prerequisites and snapshot default finecut settings without secrets."""
    from ..ai.providers import CloudConfig

    try:
        config = CloudConfig.model_validate(store.get("config", "cloud")["config"])
    except KeyError:
        config = CloudConfig()

    if not config.base_url or not config.planner_model:
        raise AutoFinecutConfigError("智能精剪需要先配置文本剪辑模型的 Base URL 和模型 ID，请前往「设置 → 文本剪辑模型」补全配置")
    if not read_secret("llm_api_key"):
        raise AutoFinecutConfigError("智能精剪需要先配置文本剪辑模型 API Key，请前往「设置 → 文本剪辑模型」补全配置")

    if not config.asr_base_url or not config.asr_model:
        raise AutoFinecutConfigError("智能精剪需要先配置语音识别模型的 Base URL 和模型 ID，请前往「设置 → 语音识别模型」补全配置")
    if not read_secret("asr_api_key"):
        raise AutoFinecutConfigError("智能精剪需要先配置语音识别模型 API Key，请前往「设置 → 语音识别模型」补全配置")

    if not config.oss_endpoint or not config.oss_bucket:
        raise AutoFinecutConfigError("智能精剪需要先配置 OSS Endpoint 和 Bucket，请前往「设置 → OSS 存储」补全配置")
    if not read_secret("oss_access_key_id") or not read_secret("oss_access_key_secret"):
        raise AutoFinecutConfigError("智能精剪需要先配置 OSS AccessKey ID 和 AccessKey Secret，请前往「设置 → OSS 存储」补全配置")

    saved = _load_finecut_settings(store)
    return {
        "config": config.model_dump(),
        "finecut_settings": saved,
    }


def sanitize_auto_finecut_snapshot(snapshot: dict) -> dict:
    from ..ai.providers import CloudConfig

    config = CloudConfig.model_validate(snapshot["config"])
    raw = snapshot.get("finecut_settings") or {}
    if not isinstance(raw, dict):
        raw = {}
    try:
        duration = int(raw.get("default_target_duration", DEFAULT_FINECUT_TARGET_DURATION))
    except (TypeError, ValueError):
        duration = DEFAULT_FINECUT_TARGET_DURATION
    duration = max(15, min(150, duration))
    try:
        tolerance = int(raw.get("default_duration_tolerance", DEFAULT_FINECUT_DURATION_TOLERANCE))
    except (TypeError, ValueError):
        tolerance = DEFAULT_FINECUT_DURATION_TOLERANCE
    tolerance = max(0, min(30, tolerance))
    try:
        count = int(raw.get("default_count", DEFAULT_FINECUT_COUNT))
    except (TypeError, ValueError):
        count = DEFAULT_FINECUT_COUNT
    count = max(1, min(6, count))
    music = str(raw.get("default_music") or DEFAULT_FINECUT_MUSIC).strip()
    if music not in ALLOWED_DEFAULT_FINECUT_MUSIC:
        music = DEFAULT_FINECUT_MUSIC
    raw_skills = raw.get("default_skills")
    default_skills = (
        [str(s).strip().lower() for s in raw_skills if str(s).strip()][:12]
        if isinstance(raw_skills, list)
        else []
    )
    return {
        "config": config.model_dump(),
        "finecut_settings": {
            "music_dir": str(raw.get("music_dir") or "").strip(),
            "review_base_url": str(raw.get("review_base_url") or "").strip(),
            "review_model_id": str(raw.get("review_model_id") or "").strip(),
            "review_api_key_slot": str(raw.get("review_api_key_slot") or "").strip(),
            "default_target_duration": duration,
            "default_duration_tolerance": tolerance,
            "default_count": count,
            "default_music": music,
            "default_skills": default_skills,
        },
    }


def enqueue_auto_finecut_for_asset(store, asset_id: str, product_name: str, snapshot: dict) -> dict:
    """Create and enqueue a background finecut session for an imported asset (idempotent while active)."""
    clean_product = product_name.strip()[:200]
    if not clean_product:
        raise ValueError("该商品片段暂无商品名称，无法自动精剪")
    asset = Asset.model_validate(store.get("asset", asset_id))
    with store.connection() as conn:
        active = conn.execute(
            "SELECT id FROM jobs WHERE kind='finecut' AND json_extract(payload,'$.asset_id')=? "
            "AND state IN ('queued','running','pause_requested','paused','cancel_requested') "
            "ORDER BY created DESC LIMIT 1",
            (asset_id,),
        ).fetchone()
    if active is not None:
        return store.job(active["id"])

    clean = sanitize_auto_finecut_snapshot(snapshot)
    fc = clean["finecut_settings"]
    end_ms = asset.duration_us // 1000
    if end_ms < 300:
        raise ValueError("素材时长不足 0.3 秒，无法进行智能精剪")
    req = Request(
        product=clean_product,
        sources=[Source(id=asset.id, start=0, end=end_ms, confirmed=True)],
        instructions="",
        skills=list(fc.get("default_skills") or []),
        count=fc["default_count"],
        target_duration=fc["default_target_duration"],
        duration_tolerance=fc["default_duration_tolerance"],
        music=fc["default_music"],
        music_dir=fc["music_dir"],
        review_base_url=fc["review_base_url"],
        review_model_id=fc["review_model_id"],
        review_api_key_slot=fc["review_api_key_slot"],
        session=new_id("session"),
        authorized=True,
    )
    return store.enqueue(
        "finecut",
        dict(
            asset_id=asset.id,
            product_name=req.product,
            config=clean["config"],
            request=req.model_dump(),
            names={asset.id: asset.name},
        ),
    )


def _check_review_credentials(req: Request, cfg) -> None:
    review_url = req.review_base_url.strip()
    slot = req.review_api_key_slot.strip()
    separate_url = bool(review_url and review_url.rstrip("/") != (cfg.base_url or "").rstrip("/"))
    if not separate_url and not slot:
        return
    effective_slot = slot or FINECUT_REVIEW_KEY_SLOT
    if read_secret(effective_slot):
        return
    if effective_slot in (FINECUT_REVIEW_KEY_SLOT, "asr_api_key"):
        if _is_bailian_url(review_url) and read_secret("asr_api_key"):
            return
        if not review_url and effective_slot == "asr_api_key" and read_secret("asr_api_key"):
            return
    if not separate_url and effective_slot == "llm_api_key" and read_secret("llm_api_key"):
        return
    raise ValueError("独立审片连接缺少可用 API Key，请在精剪设置中填写独立审片 API Key 或配置百炼语音识别密钥")


def register(app, settings, store, cloud_config):
    root = settings.data_dir / "finecut"

    @app.get("/api/v1/finecut/settings")
    def get_finecut_settings():
        return _finecut_settings_response(store, cloud_config)

    @app.put("/api/v1/finecut/settings")
    def update_finecut_settings(body: FinecutSettingsUpdate):
        existing = _load_finecut_settings(store)
        slot = body.review_api_key_slot
        if body.clear_review_api_key:
            write_secret(FINECUT_REVIEW_KEY_SLOT, "")
            if slot == FINECUT_REVIEW_KEY_SLOT:
                slot = ""
        elif body.review_api_key is not None and body.review_api_key.strip():
            write_secret(FINECUT_REVIEW_KEY_SLOT, body.review_api_key.strip())
            if not slot:
                slot = FINECUT_REVIEW_KEY_SLOT
        # Never persist any raw API key in SQLite cache; secrets live strictly in the OS credential store.
        store.cache(
            FINECUT_SETTINGS_CACHE_KEY,
            {
                "music_dir": body.music_dir,
                "export_dir": body.export_dir if body.export_dir is not None else existing["export_dir"],
                "review_base_url": body.review_base_url,
                "review_model_id": body.review_model_id,
                "review_api_key_slot": slot,
                "default_target_duration": (
                    body.default_target_duration
                    if body.default_target_duration is not None
                    else existing["default_target_duration"]
                ),
                "default_duration_tolerance": (
                    body.default_duration_tolerance
                    if body.default_duration_tolerance is not None
                    else existing["default_duration_tolerance"]
                ),
                "default_count": (
                    body.default_count
                    if body.default_count is not None
                    else existing["default_count"]
                ),
                "default_music": (
                    body.default_music
                    if body.default_music is not None
                    else existing["default_music"]
                ),
                "default_instructions": (
                    body.default_instructions.strip()
                    if body.default_instructions is not None
                    else existing["default_instructions"]
                ),
                "ai_cover_enabled": (
                    bool(body.ai_cover_enabled)
                    if body.ai_cover_enabled is not None
                    else existing["ai_cover_enabled"]
                ),
                "ai_cover_prompt": (
                    body.ai_cover_prompt.strip()
                    if body.ai_cover_prompt is not None
                    else existing["ai_cover_prompt"]
                ),
                "default_skills": (
                    [str(s).strip().lower() for s in body.default_skills if str(s).strip()][:12]
                    if body.default_skills is not None
                    else existing["default_skills"]
                ),
            },
        )
        return _finecut_settings_response(store, cloud_config)

    @app.get("/api/v1/finecut/skills")
    def get_finecut_skills():
        saved = _load_finecut_settings(store)
        skills_list = fc_skills.list_skills(settings.data_dir)
        active = fc_skills.resolve_active_skills(settings.data_dir, None, saved.get("default_skills"))
        return {
            "skills": [s.to_dict() for s in skills_list],
            "active_default_ids": [s.id for s in active],
            "categories": [
                {"id": cat, "label": fc_skills.SKILL_CATEGORY_LABELS[cat]}
                for cat in fc_skills.SKILL_CATEGORIES
            ],
        }

    @app.put("/api/v1/finecut/skills/{skill_id}")
    def upsert_finecut_skill(skill_id: str, body: SkillUpsertRequest):
        saved_skill = fc_skills.save_user_skill(
            settings.data_dir,
            skill_id=skill_id,
            name=body.name,
            category=body.category,
            description=body.description,
            body=body.body,
            default=body.default,
            ai_cover_prompt=body.ai_cover_prompt,
            tags=body.tags,
        )
        return saved_skill.to_dict()

    @app.delete("/api/v1/finecut/skills/{skill_id}")
    def remove_finecut_skill(skill_id: str):
        try:
            return fc_skills.delete_user_skill(settings.data_dir, skill_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.get("/api/v1/finecut/tools")
    def get_finecut_tools():
        return {"tools": fc_tools.list_tool_catalog()}

    @app.post("/api/v1/finecut/settings/test-review")
    async def test_review_connection(body: ReviewConnectionTestRequest):
        saved = _load_finecut_settings(store)
        base_cfg = cloud_config().model_copy(deep=True)
        review_url = body.review_base_url or saved["review_base_url"] or base_cfg.base_url
        review_model = body.review_model_id or saved["review_model_id"] or base_cfg.planner_model
        slot = body.review_api_key_slot or saved["review_api_key_slot"]
        if not review_url or not review_model:
            raise ValueError("请先填写审片 Base URL 和审片模型 ID（或在云端设置中配置主文本模型）")

        cross_provider = bool(review_url.rstrip("/") != (base_cfg.base_url or "").rstrip("/"))
        secret = (body.review_api_key or "").strip()
        key_source = "本次输入密钥"
        if not secret:
            if slot and (cross_provider or slot != FINECUT_REVIEW_KEY_SLOT):
                secret = read_secret(slot) or ""
                key_source = f"密钥槽 {slot}"
            if not secret and cross_provider:
                secret = read_secret(FINECUT_REVIEW_KEY_SLOT) or ""
                key_source = "独立审片密钥"
                if not secret and _is_bailian_url(review_url):
                    secret = read_secret("asr_api_key") or ""
                    key_source = "复用百炼语音密钥"
            if not secret and not cross_provider:
                secret = read_secret("llm_api_key") or ""
                key_source = "复用主模型密钥"
        if not secret:
            raise ValueError("未找到可用的独立审片 API Key，请先填写并保存")

        endpoint = f"{review_url.rstrip('/')}/chat/completions"
        payload = {
            "model": review_model,
            "messages": [{"role": "user", "content": "请回复 OK"}],
            "max_tokens": 16,
            "stream": False,
        }
        started = time.monotonic()
        try:
            response = await asyncio.to_thread(
                providers.interruptible_network_call,
                "model_test",
                ("POST", endpoint, payload, secret),
                kwargs={"timeout_seconds": 30, "operation": "finecut_review_test"},
                deadline_seconds=35,
            )
        except providers.ProviderError as exc:
            detail = exc.details or {}
            status = detail.get("http_status")
            hint = ""
            if status == 404 and not review_url.rstrip("/").endswith("/v1"):
                hint = "（提示：OpenAI 兼容接口的 Base URL 通常需要以 /v1 或 /compatible-mode/v1 结尾）"
            raise HTTPException(
                status_code=502,
                detail=f"独立审片连接测试失败：{exc}{hint}",
            ) from None

        elapsed_ms = round((time.monotonic() - started) * 1000)
        reply_text = ""
        if isinstance(response, dict):
            try:
                content = response["choices"][0]["message"].get("content", "")
                reply_text = content if isinstance(content, str) else str(content)
            except (KeyError, IndexError, TypeError):
                pass
        return {
            "ok": True,
            "endpoint": endpoint,
            "model": review_model,
            "key_source": key_source,
            "elapsed_ms": elapsed_ms,
            "reply_preview": reply_text.strip()[:80],
        }

    @app.post("/api/v1/finecut/music-library/scan")
    def scan_music_library(body: MusicLibraryScanRequest):
        raw_dir = body.directory.strip()
        if not raw_dir:
            raise ValueError("请填写本地音乐目录路径")
        candidate = Path(raw_dir).expanduser()
        try:
            exists = candidate.exists()
            is_dir = candidate.is_dir()
        except OSError:
            raise ValueError("无法访问所选本地音乐目录，请检查路径或权限") from None
        if not exists or not is_dir:
            raise ValueError("本地音乐目录不存在，请检查路径后重试")
        try:
            with os.scandir(candidate) as entries:
                next(entries, None)
        except OSError:
            raise ValueError("本地音乐目录不可读取，请检查访问权限") from None
        resolved = candidate.resolve()
        from .resources import scan_music_directory

        raw_tracks = scan_music_directory(str(resolved), settings.ffmpeg, settings.ffprobe)
        tracks = [
            item.model_dump() if hasattr(item, "model_dump") else dict(item)
            for item in (raw_tracks or [])
        ]
        return {"directory": str(resolved), "tracks": tracks}

    @app.post("/api/v1/finecut/music")
    async def music(request: HttpRequest, licensed: Literal["yes"]):
        folder = root / "music"
        folder.mkdir(parents=True, exist_ok=True)
        key = new_id("track")
        path = folder / (key + ".wav")
        raw = folder / (key + ".audio")
        try:
            with raw.open("xb") as output:
                async for chunk in request.stream():
                    if output.tell() + len(chunk) > 60 * 1024**2:
                        raise ValueError("请导入 60 MB 以内的曲目")
                    output.write(chunk)
            try:
                await asyncio.to_thread(run_process, [settings.ffmpeg, "-v", "error", "-protocol_whitelist", "file",
                             "-format_whitelist", "mp3,wav,flac,ogg,mov,aac", "-i", str(raw),
                             "-map", "0:a:0", "-t", "180", "-ac", "2", "-ar", "48000", str(path)])
            except MediaError:
                raise ValueError("请使用有效 MP3、WAV 或 FLAC 音乐") from None
            if path.stat().st_size < 48000:
                raise ValueError("曲目过短")
            store.put("finecut_music", dict(id=key, path=str(path), hash=digest(path)))
            return {"id": key}
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            raw.unlink(missing_ok=True)

    @app.post("/api/v1/finecut/scope")
    def scope(source: Source):
        asset = store.get("asset", source.id)
        return inspect_range(store, Asset.model_validate(asset), source)

    @app.post("/api/v1/finecut", status_code=202)
    def start(req: Request):
        req.product = req.product.strip()
        if not req.product:
            raise ValueError("请填写商品名称")
        assets = sources(store, req)
        if req.session:
            with store.connection() as conn:
                row = conn.execute("SELECT payload FROM jobs WHERE kind='finecut' AND "
                                   "json_extract(payload,'$.request.session')=? LIMIT 1", (req.session,)).fetchone()
            if not row:
                raise ValueError("会话不存在")
            prior = json.loads(row[0])
            if prior["asset_id"] != assets[0].id or prior["product_name"] != req.product:
                raise ValueError("更换主视频或商品请新建会话")
        else:
            req.session = new_id("session")
        parent = None
        if req.base:
            base = store.get("finecut", req.base)
            parent = store.job(base["job"])["payload"]["request"]
            if req.target == "review" and req.facts != parent.get("facts", ""):
                raise ValueError("仅复审不能更换商品资料，请按新资料修改作品")
            if req.target == "review" and (not current_evidence(base) or base.get("evidence_gap")):
                raise ValueError("原版存在未解决的本机核验问题，请先修改作品，未提交复审")
            if (base["session"] != req.session or req.count != 1 or req.position >= base["duration"]
                    or req.sources != Request.model_validate(parent).sources):
                raise ValueError("修改与原作品或素材范围不匹配")
            if req.target in ("subtitle", "cover", "cover_redraw", "review"):
                req.music = "keep"
            if req.music == "keep":
                req.track = parent.get("track", "")
                if not req.music_dir:
                    req.music_dir = parent.get("music_dir", "")
        elif req.target != "all" or req.music == "keep":
            raise ValueError("请指定修改基线")

        saved = _load_finecut_settings(store)
        if not req.music_dir and saved["music_dir"]:
            req.music_dir = saved["music_dir"]
        if not req.review_base_url and saved["review_base_url"]:
            req.review_base_url = saved["review_base_url"]
        if not req.review_model_id and saved["review_model_id"]:
            req.review_model_id = saved["review_model_id"]
        if not req.review_api_key_slot and saved["review_api_key_slot"]:
            req.review_api_key_slot = saved["review_api_key_slot"]
        if not req.skills and saved.get("default_skills"):
            req.skills = list(saved["default_skills"])

        effective_music = parent.get("music", "auto") if (parent is not None and req.music == "keep") else req.music
        if effective_music == "library":
            if not req.music_dir:
                raise ValueError("使用本地曲库需要先配置音乐目录")
            if not req.track:
                raise ValueError("请先从本地音乐目录选择一首曲目")
            from .resources import resolve_library_track

            try:
                resolved_track = resolve_library_track(req.music_dir, req.track, settings.ffmpeg, settings.ffprobe)
            except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
                raise ValueError(f"本地曲目不可用：{exc}") from None
            if not resolved_track:
                raise ValueError("所选本地曲目不存在或无法读取，请重新扫描曲库")
        elif req.music == "import" or (effective_music == "import" and req.track) or req.track:
            store.get("finecut_music", req.track)

        cfg = cloud_config().model_copy(deep=True)
        if req.model_id.strip():
            cfg.planner_model = req.model_id.strip()
        if req.target == "cover_redraw":
            if saved.get("ai_cover_enabled") is False or not (cfg.image_base_url and cfg.image_model) or not _read_route_secret("image_generation_api_key"):
                raise ValueError("当前未开启或未配置 AI 封面重绘模型，请先在设置中配置封面生图模型，或改为重新规划封面")
        else:
            model_api_key(cfg)
            if req.target != "review" and any(a.has_audio for a in assets.values()):
                asr_api_key(cfg)
                if not cfg.oss_endpoint or not cfg.oss_bucket:
                    raise ValueError("语音识别需要配置私有 OSS")
        return store.enqueue("finecut", dict(asset_id=assets[0].id, product_name=req.product,
                             config=cfg.model_dump(), request=req.model_dump(),
                             names={a.id: a.name for a in assets.values()}))

    @app.get("/api/v1/finecut")
    def sessions():
        with store.connection() as conn:
            rows = conn.execute(
                "SELECT id,created,updated,payload,result,state FROM jobs WHERE kind='finecut' ORDER BY created DESC"
            ).fetchall()
            ver_rows = conn.execute("SELECT body FROM objects WHERE kind='finecut' ORDER BY created DESC").fetchall()
        works_by_session: dict[str, set[str]] = {}
        versions_by_session: dict[str, int] = {}
        approved_by_session: dict[str, int] = {}
        cover_by_session: dict[str, str] = {}
        duration_by_session: dict[str, int] = {}
        pending_jobs = set()
        for r in ver_rows:
            item = json.loads(r["body"])
            sid = item.get("session")
            if not sid:
                continue
            if can_handoff(item):
                approved_by_session[sid] = approved_by_session.get(sid, 0) + 1
            else:
                pending_jobs.add(item["job"])
            works_by_session.setdefault(sid, set()).add(item.get("work", ""))
            versions_by_session[sid] = versions_by_session.get(sid, 0) + 1
            cover_by_session.setdefault(sid, item.get("id", ""))
            if sid not in duration_by_session and isinstance(item.get("duration"), (int, float)):
                duration_by_session[sid] = int(item["duration"])
        result = {}
        for r in rows:
            payload = json.loads(r["payload"])
            req = payload["request"]
            sid = req["session"]
            if sid in result:
                continue
            history = store.cached("finecut-progress:" + r["id"]) or {}
            res_body = json.loads(r["result"]) if r["result"] else {}
            res_question = res_body.get("question") if isinstance(res_body, dict) else ""
            asset_id = payload.get("asset_id", "")
            names = payload.get("names") or {}
            result[sid] = dict(
                id=sid,
                product=req["product"],
                created=r["created"],
                updated=r["updated"],
                state=r["state"],
                asset_id=asset_id,
                source_name=names.get(asset_id, ""),
                source_count=len(req.get("sources") or []),
                work_count=len(works_by_session.get(sid, ())),
                version_count=versions_by_session.get(sid, 0),
                approved_count=approved_by_session.get(sid, 0),
                duration_ms=duration_by_session.get(sid),
                cover_version_id=cover_by_session.get(sid, ""),
                has_question=bool(history.get("question") or res_question) or r["id"] in pending_jobs,
            )
        return list(result.values())

    @app.get("/api/v1/finecut/{session}")
    def details(session: str):
        with store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE kind='finecut' AND "
                "json_extract(payload,'$.request.session')=? ORDER BY created DESC",
                (session,),
            ).fetchall()
            jobs = [store.decode_job(r) for r in rows]
            handoff_rows = conn.execute("SELECT id FROM objects WHERE kind='finecut_handoff'").fetchall()
        handoff_ids = {r["id"] for r in handoff_rows}
        info = {}
        for job in jobs:
            payload = job.pop("payload")
            job["request"] = payload["request"]
            for source in job["request"]["sources"]:
                sid = source["id"]
                if sid in info:
                    continue
                try:
                    asset = store.get("asset", sid)
                except KeyError:
                    info[sid] = dict(
                        name=payload.get("names", {}).get(sid, "已移除素材"),
                        available=False,
                        duration_us=0,
                        has_audio=False,
                        has_transcript=False,
                    )
                else:
                    sha = asset.get("sha256", "")
                    with store.connection() as conn:
                        has_transcript = bool(
                            conn.execute(
                                "SELECT 1 FROM objects WHERE kind='transcript' AND json_extract(body,'$.segment.source_asset_id')=? LIMIT 1",
                                (sid,),
                            ).fetchone()
                            or (
                                sha
                                and conn.execute(
                                    "SELECT 1 FROM cache WHERE key LIKE ? AND json_extract(body,'$.status') IN ('succeeded','response_received') LIMIT 1",
                                    (f"qwen-audio-v1:{sha}:%",),
                                ).fetchone()
                            )
                        )
                    info[sid] = dict(
                        name=asset["name"],
                        duration_us=asset["duration_us"],
                        available=Path(asset["path"]).is_file(),
                        has_audio=bool(asset.get("has_audio", True)),
                        has_transcript=has_transcript,
                    )
            history = dict(store.cached("finecut-progress:" + job["id"]) or {})
            res = job.get("result")
            if not history.get("question") and isinstance(res, dict) and res.get("question"):
                history["question"] = res["question"]
            job["history"] = history
        items = versions(store, session)
        handed_off = [v["id"] for v in items if v["id"] in handoff_ids and can_handoff(v)]
        return dict(jobs=jobs, versions=items, source_info=info, handed_off=handed_off)

    @app.delete("/api/v1/finecut/{session}")
    def remove_session(session: str):
        try:
            return delete_session(store, session, settings.data_dir)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/v1/finecut/{version}/{kind}")
    def media(version: str, kind: Literal["video", "cover"], download: bool = False):
        item = store.get("finecut", version)
        path = Path(item[kind])
        if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            raise HTTPException(410, "文件已失效，请重新制作")
        return FileResponse(
            path,
            filename=f"{version}{path.suffix}" if download else None,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.post("/api/v1/finecut/{version}/export")
    def export_version(version: str, body: ExportVersionRequest | None = None):
        req_body = body or ExportVersionRequest()
        saved = _load_finecut_settings(store)
        raw_dir = (req_body.directory if req_body.directory is not None else saved.get("export_dir") or "").strip()
        if not raw_dir:
            raise ValueError("请先设置导出文件夹")
        if any(ord(ch) < 32 for ch in raw_dir):
            raise ValueError("导出文件夹路径包含无效字符")
        base_dir = Path(raw_dir).expanduser()
        try:
            if base_dir.exists() and not base_dir.is_dir():
                raise ValueError("导出路径必须是文件夹")
            base_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"无法创建或访问导出文件夹：{exc}") from None

        item = store.get("finecut", version)
        video_src = Path(item["video"])
        cover_src = Path(item["cover"])
        root_resolved = root.resolve()
        if (
            not video_src.is_file()
            or not cover_src.is_file()
            or not video_src.resolve().is_relative_to(root_resolved)
            or not cover_src.resolve().is_relative_to(root_resolved)
        ):
            raise HTTPException(410, "成片或封面文件已失效，请重新制作")

        cut = item.get("cut") or {}
        rev = int(item.get("revision") or 1)
        custom_title = (req_body.title or "").strip()
        if custom_title:
            clean_title = _sanitize_export_name(custom_title, fallback=f"精剪成片_V{rev}")
            folder_base = clean_title
            video_stem = clean_title
            cover_stem = f"{clean_title}_封面"
        else:
            base_name = _sanitize_export_name(
                str(item.get("product") or cut.get("publish_title") or cut.get("title") or version)
            )
            stamp = time.strftime("%Y%m%d-%H%M%S")
            folder_base = f"{base_name}_V{rev}_{stamp}"
            video_stem = f"{base_name}_V{rev}"
            cover_stem = f"{base_name}_V{rev}_封面"
        target_dir = base_dir / folder_base
        suffix_idx = 2
        while target_dir.exists():
            target_dir = base_dir / f"{folder_base}_{suffix_idx}"
            suffix_idx += 1
        try:
            target_dir.mkdir(parents=True, exist_ok=False)
            video_dst = target_dir / f"{video_stem}{video_src.suffix or '.mp4'}"
            cover_dst = target_dir / f"{cover_stem}{cover_src.suffix or '.jpg'}"
            shutil.copy2(video_src, video_dst)
            shutil.copy2(cover_src, cover_dst)
        except OSError as exc:
            raise ValueError(f"导出文件失败：{exc}") from None

        opened = False
        if req_body.open_folder and os.name == "nt":
            try:
                os.startfile(str(target_dir))
                opened = True
            except OSError:
                opened = False

        return {
            "version": version,
            "directory": str(target_dir),
            "video": str(video_dst),
            "cover": str(cover_dst),
            "opened": opened,
        }

    @app.post("/api/v1/finecut/{version}/confirm")
    def confirm(version: str):
        item = confirm_version(store, version)
        return {
            "version": item["id"],
            "manual_confirmed": bool(item.get("manual_confirmed")),
            "manual_confirmed_at": item.get("manual_confirmed_at"),
            "can_handoff": can_handoff(item),
        }

    @app.post("/api/v1/finecut/{version}/handoff")
    def handoff(version: str):
        item = store.get("finecut", version)
        if not can_handoff(item):
            raise ValueError("成片或封面信息不完整，无法交给发布助手")
        verify_pair(item)
        job = store.job(item["job"])
        if item["asset_id"] != job["payload"]["asset_id"] or item["product"] != job["payload"]["product_name"]:
            raise ValueError("商品与修订不匹配")
        cut = item.get("cut") or {}
        publish_title = str(cut.get("publish_title") or cut.get("title") or "").strip()
        publish_body = str(cut.get("publish_body") or "").strip()
        hashtags = [str(tag).strip() for tag in (cut.get("hashtags") or []) if str(tag).strip()]
        handoff_meta = {
            "id": version,
            "publish_title": publish_title,
            "publish_body": publish_body,
            "hashtags": hashtags,
            "product": str(item.get("product") or "").strip(),
        }
        with store.connection() as conn:
            created = conn.execute(
                "INSERT OR IGNORE INTO objects VALUES('finecut_handoff',?,1,?,?)",
                (version, json.dumps(handoff_meta, ensure_ascii=False), time.time()),
            ).rowcount
        return {
            "version": version,
            "created": bool(created),
            "publish_title": publish_title,
            "publish_body": publish_body,
            "hashtags": hashtags,
        }

    @app.post("/api/v1/finecut/{job_id}/acknowledge")
    def acknowledge(job_id: str, checked: Literal["yes"]):
        job = store.job(job_id)
        if job["kind"] != "finecut" or job["state"] != "failed":
            raise ValueError("只能核查失败的精剪任务")
        return store.control(job_id, "acknowledge_asr_uncertain", retry_config=cloud_config().model_dump())
