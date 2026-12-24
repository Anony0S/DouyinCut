from __future__ import annotations

import ipaddress
import re
import time
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator

from ..core.credentials import read_secret, secret_preview, write_secret
from ..core.domain import Model, new_id
from .providers import (
    ASR_CHUNK_CONCURRENCY,
    ASR_CHUNK_MAX_CONCURRENCY,
    CloudConfig,
    ExitInterrupted,
    ProviderError,
    ProviderHTTPError,
    interruptible_network_call,
    normalize_model_base_url,
    provider_secret_name,
    valid_model_secret_slot,
)

ModelCapability = Literal["text", "vision", "image_edit", "asr"]
ModelRole = Literal["roughcut", "finecut", "asr", "cover_image", "publish_copy"]
ProviderProtocol = Literal["openai_compatible", "dashscope"]

PROVIDER_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,47}$"
MODEL_ID_PATTERN = r"^[^\s\x00-\x1f]{1,120}$"
ALL_CAPABILITIES: tuple[ModelCapability, ...] = ("text", "vision", "image_edit", "asr")
ALL_ROLES: tuple[ModelRole, ...] = ("roughcut", "finecut", "asr", "cover_image", "publish_copy")


_ASR_PATTERNS = (
    "asr",
    "qwen-audio",
    "qwen2-audio",
    "qwen3-asr",
    "whisper",
    "paraformer",
    "sensevoice",
    "fun-asr",
    "speech-to-text",
    "transcribe",
)
_IMAGE_PATTERNS = (
    "gpt-image",
    "dall-e",
    "imagen",
    "flux",
    "sdxl",
    "stable-diffusion",
    "seedream",
    "wanx",
    "qwen-image",
    "image-edit",
    "kolors",
    "nano-banana",
    "ideogram",
    "recraft",
    "midjourney",
)
_VISION_PATTERNS = (
    "-vl",
    "_vl",
    "vl-",
    "vision",
    "omni",
    "gpt-4o",
    "gpt-4.1",
    "gpt-5",
    "o3",
    "o4-mini",
    "gemini-2",
    "gemini-3",
    "gemini-1.5",
    "claude-3",
    "claude-4",
    "claude-sonnet",
    "claude-opus",
    "qwen3.5",
    "qwen2.5-vl",
    "qwen3-vl",
    "glm-4v",
    "glm-4.5v",
    "internvl",
    "minicpm-v",
    "pixtral",
    "kimi-vl",
)


def infer_model_capabilities(model_id: str) -> list[ModelCapability]:
    lowered = (model_id or "").strip().lower()
    if not lowered:
        return ["text"]
    if any(token in lowered for token in _ASR_PATTERNS):
        return ["asr"]
    if any(token in lowered for token in _IMAGE_PATTERNS) or (
        "gemini" in lowered and "image" in lowered
    ):
        return ["image_edit"]
    if any(token in lowered for token in _VISION_PATTERNS):
        return ["text", "vision"]
    return ["text"]


def _dedupe_capabilities(items: list[ModelCapability]) -> list[ModelCapability]:
    seen: list[ModelCapability] = []
    for item in items:
        if item in ALL_CAPABILITIES and item not in seen:
            seen.append(item)
    return seen or ["text"]


class ProviderModel(Model):
    id: str = Field(min_length=1, max_length=120)
    display_name: str = Field(default="", max_length=120)
    enabled: bool = True
    capabilities: list[ModelCapability] = Field(default_factory=lambda: ["text"], min_length=1, max_length=4)

    @field_validator("id", mode="before")
    @classmethod
    def _clean_id(cls, value):
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if not re.fullmatch(MODEL_ID_PATTERN, cleaned):
            raise ValueError("模型 ID 不能为空，且不能包含空白或控制字符")
        return cleaned

    @field_validator("display_name", mode="before")
    @classmethod
    def _clean_display_name(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("capabilities", mode="after")
    @classmethod
    def _clean_capabilities(cls, value):
        return _dedupe_capabilities(value)


class ModelProvider(Model):
    id: str = Field(pattern=PROVIDER_ID_PATTERN)
    name: str = Field(min_length=1, max_length=80)
    preset: str = Field(default="custom", max_length=40)
    protocol: ProviderProtocol = "openai_compatible"
    enabled: bool = True
    base_url: str = Field(default="", max_length=500)
    asr_base_url: str = Field(default="", max_length=500)
    image_base_url: str = Field(default="", max_length=500)
    models: list[ProviderModel] = Field(default_factory=list, max_length=200)

    @field_validator("name", "preset", mode="before")
    @classmethod
    def _strip_text(cls, value):
        if value is None:
            return ""
        return value.strip() if isinstance(value, str) else value

    @field_validator("base_url", "asr_base_url", "image_base_url", mode="before")
    @classmethod
    def _clean_urls(cls, value):
        if value is None:
            return ""
        if not isinstance(value, str):
            return value
        return normalize_model_base_url(value)

    @model_validator(mode="after")
    def _dedupe_models_and_check_urls(self):
        if not self.base_url and not self.asr_base_url and not self.image_base_url:
            raise ValueError("服务商至少需要填写一个有效的 Base URL")
        seen: set[str] = set()
        unique: list[ProviderModel] = []
        for item in self.models:
            if item.id not in seen:
                seen.add(item.id)
                unique.append(item)
        self.models = unique
        return self

    def effective_image_base_url(self) -> str:
        return self.image_base_url or self.base_url

    def effective_asr_base_url(self) -> str:
        if self.asr_base_url:
            return self.asr_base_url
        if self.protocol == "dashscope" and self.base_url:
            parsed = urlparse(self.base_url)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
        return ""

    def secret_name(self) -> str:
        return provider_secret_name(self.id)


class ModelBinding(Model):
    provider_id: str = Field(pattern=PROVIDER_ID_PATTERN)
    model_id: str = Field(min_length=1, max_length=120)

    @field_validator("model_id", mode="before")
    @classmethod
    def _clean_model_id(cls, value):
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if not re.fullmatch(MODEL_ID_PATTERN, cleaned):
            raise ValueError("模型 ID 不能为空或包含空白字符")
        return cleaned


class ModelAssignments(Model):
    roughcut: ModelBinding | None = None
    finecut: ModelBinding | None = None
    asr: ModelBinding | None = None
    cover_image: ModelBinding | None = None
    publish_copy: ModelBinding | None = None


class ModelRuntimeSettings(Model):
    chat_timeout_seconds: int = Field(default=300, ge=30, le=900)
    image_timeout_seconds: int = Field(default=240, ge=30, le=900)
    asr_timeout_seconds: int = Field(default=300, ge=30, le=900)
    asr_concurrency: int = Field(default=ASR_CHUNK_CONCURRENCY, ge=1, le=ASR_CHUNK_MAX_CONCURRENCY)


class ModelHubConfig(Model):
    version: int = 1
    providers: list[ModelProvider] = Field(default_factory=list, max_length=50)
    assignments: ModelAssignments = Field(default_factory=ModelAssignments)
    runtime: ModelRuntimeSettings = Field(default_factory=ModelRuntimeSettings)

    def provider_map(self) -> dict[str, ModelProvider]:
        return {p.id: p for p in self.providers}


class ProviderUpsertRequest(Model):
    id: str | None = Field(default=None, pattern=PROVIDER_ID_PATTERN)
    name: str = Field(min_length=1, max_length=80)
    preset: str = Field(default="custom", max_length=40)
    protocol: ProviderProtocol = "openai_compatible"
    enabled: bool = True
    base_url: str = Field(default="", max_length=500)
    asr_base_url: str = Field(default="", max_length=500)
    image_base_url: str = Field(default="", max_length=500)
    models: list[ProviderModel] = Field(default_factory=list, max_length=200)
    api_key: str | None = Field(default=None, max_length=20000, repr=False)
    clear_api_key: bool = False


class FetchProviderModelsRequest(Model):
    provider_id: str | None = Field(default=None, pattern=PROVIDER_ID_PATTERN)
    base_url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(default="", max_length=20000, repr=False)

    @field_validator("base_url", mode="before")
    @classmethod
    def _clean_base_url(cls, value):
        if not isinstance(value, str):
            return value
        cleaned = normalize_model_base_url(value, allow_empty=False)
        return cleaned


class ModelHubTestRequest(Model):
    provider_id: str | None = Field(default=None, pattern=PROVIDER_ID_PATTERN)
    base_url: str = Field(default="", max_length=500)
    asr_base_url: str = Field(default="", max_length=500)
    image_base_url: str = Field(default="", max_length=500)
    protocol: ProviderProtocol = "openai_compatible"
    model_id: str = Field(min_length=1, max_length=120)
    capability: ModelCapability = "text"
    api_key: str = Field(default="", max_length=20000, repr=False)
    timeout_seconds: int = Field(default=60, ge=10, le=900)

    @field_validator("base_url", "asr_base_url", "image_base_url", mode="before")
    @classmethod
    def _clean_urls(cls, value):
        if value is None:
            return ""
        return normalize_model_base_url(value) if isinstance(value, str) else value

    @field_validator("model_id", mode="before")
    @classmethod
    def _clean_model_id(cls, value):
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if not re.fullmatch(MODEL_ID_PATTERN, cleaned):
            raise ValueError("请填写有效的模型 ID")
        return cleaned


class AssignmentsUpdateRequest(Model):
    assignments: ModelAssignments
    runtime: ModelRuntimeSettings | None = None


PROVIDER_PRESETS: tuple[dict, ...] = (
    {
        "id": "dashscope",
        "name": "阿里云百炼（DashScope）",
        "protocol": "dashscope",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "asr_base_url": "https://dashscope.aliyuncs.com",
        "image_base_url": "",
        "description": "一份 API Key 同时支持 Qwen 文本/多模态视觉与原生语音识别 ASR",
        "suggested_models": [
            {"id": "qwen3.5-flash", "display_name": "Qwen 3.5 Flash", "capabilities": ["text", "vision"]},
            {"id": "qwen3.5-plus", "display_name": "Qwen 3.5 Plus", "capabilities": ["text", "vision"]},
            {"id": "qwen-vl-max", "display_name": "Qwen VL Max", "capabilities": ["text", "vision"]},
            {"id": "qwen3-asr-flash", "display_name": "Qwen3 ASR Flash", "capabilities": ["asr"]},
            {"id": "qwen-audio-3.1-asr-flash", "display_name": "Qwen Audio 3.1 ASR Flash", "capabilities": ["asr"]},
        ],
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "protocol": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "官方 OpenAI 文本、视觉多模态与 /images/edits 封面生图接口",
        "suggested_models": [
            {"id": "gpt-4.1-mini", "display_name": "GPT-4.1 mini", "capabilities": ["text", "vision"]},
            {"id": "gpt-4.1", "display_name": "GPT-4.1", "capabilities": ["text", "vision"]},
            {"id": "gpt-image-1", "display_name": "GPT Image 1", "capabilities": ["image_edit"]},
        ],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "高性价比文本模型，适合口播粗剪选段与抖音发布标题生成",
        "suggested_models": [
            {"id": "deepseek-chat", "display_name": "DeepSeek Chat", "capabilities": ["text"]},
            {"id": "deepseek-reasoner", "display_name": "DeepSeek Reasoner", "capabilities": ["text"]},
        ],
    },
    {
        "id": "volcengine",
        "name": "火山方舟（豆包）",
        "protocol": "openai_compatible",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "字节跳动火山引擎方舟 OpenAI 兼容接口",
        "suggested_models": [],
    },
    {
        "id": "siliconflow",
        "name": "硅基流动（SiliconFlow）",
        "protocol": "openai_compatible",
        "base_url": "https://api.siliconflow.cn/v1",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "聚合多款开源文本、多模态视觉与生图模型",
        "suggested_models": [],
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "统一聚合 Gemini / Claude / GPT / Qwen 等多家模型",
        "suggested_models": [
            {"id": "google/gemini-2.5-flash", "display_name": "Gemini 2.5 Flash", "capabilities": ["text", "vision"]},
            {"id": "google/gemini-2.5-pro", "display_name": "Gemini 2.5 Pro", "capabilities": ["text", "vision"]},
            {"id": "openai/gpt-4.1-mini", "display_name": "GPT-4.1 mini", "capabilities": ["text", "vision"]},
        ],
    },
    {
        "id": "local_proxy",
        "name": "本机反代 / 本地网关",
        "protocol": "openai_compatible",
        "base_url": "http://127.0.0.1:8045/v1",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "连接本机代理或本地 OpenAI 兼容服务（仅允许本机回环 HTTP）",
        "suggested_models": [],
    },
    {
        "id": "custom",
        "name": "自定义服务商",
        "protocol": "openai_compatible",
        "base_url": "",
        "asr_base_url": "",
        "image_base_url": "",
        "description": "填写任意 OpenAI 兼容中转站、独立封面生图或语音识别服务",
        "suggested_models": [],
    },
)


def _is_dashscope_host(url: str) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").lower()
    return host == "dashscope.aliyuncs.com" or host.endswith(".dashscope.aliyuncs.com")


def _slugify_provider_id(seed: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", (seed or "").lower()).strip("-_")
    if len(base) < 2 or not base[0].isalnum():
        base = f"prov-{new_id('p')[-8:].lower()}"
    base = base[:40]
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base[:36]}-{suffix}"
        suffix += 1
    return candidate


def _load_legacy_cloud(store) -> CloudConfig | None:
    try:
        return CloudConfig.model_validate(store.get("config", "cloud")["config"])
    except (KeyError, ValueError):
        return None


def _save_model_hub_record(store, hub: ModelHubConfig) -> None:
    record = {"id": "model_hub", "hub": hub.model_dump()}
    try:
        store.next_revision("config", "model_hub", record)
    except KeyError:
        store.put("config", record)


def _sync_hub_to_cloud_config(store, hub: ModelHubConfig) -> CloudConfig:
    """Keep `config/cloud` in sync with active ModelHub defaults while preserving OSS fields."""
    existing_cloud = _load_legacy_cloud(store) or CloudConfig()
    resolved = _build_cloud_config_from_hub(hub, existing_cloud, text_role="roughcut")
    data = {"id": "cloud", "config": resolved.model_dump()}
    try:
        store.next_revision("config", "cloud", data)
    except KeyError:
        store.put("config", data)
    return resolved


def has_model_hub(store) -> bool:
    try:
        store.get("config", "model_hub")
        return True
    except KeyError:
        return False


def _migrate_legacy_cloud(store, legacy: CloudConfig) -> ModelHubConfig:
    """Synthesize initial ModelHubConfig from legacy CloudConfig + keyring without deleting legacy keys."""
    providers_list: list[ModelProvider] = []
    used_ids: set[str] = set()
    assignments = ModelAssignments()

    llm_key = read_secret(legacy.llm_api_key_slot) or read_secret("llm_api_key") or ""
    asr_key = read_secret(legacy.asr_api_key_slot) or read_secret("asr_api_key") or ""
    img_key = read_secret(legacy.image_api_key_slot) or read_secret("image_generation_api_key") or ""

    def register_provider(
        *,
        preferred_id: str,
        name: str,
        preset: str,
        protocol: ProviderProtocol,
        base_url: str,
        asr_base_url: str,
        image_base_url: str,
        models: list[ProviderModel],
        secret_value: str,
    ) -> ModelProvider:
        pid = _slugify_provider_id(preferred_id, used_ids)
        used_ids.add(pid)
        provider = ModelProvider(
            id=pid,
            name=name,
            preset=preset,
            protocol=protocol,
            enabled=True,
            base_url=base_url,
            asr_base_url=asr_base_url,
            image_base_url=image_base_url,
            models=models,
        )
        providers_list.append(provider)
        if secret_value:
            try:
                write_secret(provider.secret_name(), secret_value)
            except Exception:
                pass
        return provider

    text_provider: ModelProvider | None = None
    asr_provider: ModelProvider | None = None

    has_text = bool(legacy.base_url or legacy.planner_model)
    has_asr = bool(legacy.asr_base_url or legacy.asr_model)
    has_img = bool(legacy.image_base_url or legacy.image_model)

    can_merge_dashscope = (
        has_text
        and has_asr
        and _is_dashscope_host(legacy.base_url)
        and _is_dashscope_host(legacy.asr_base_url)
        and (not llm_key or not asr_key or llm_key == asr_key)
    )

    if can_merge_dashscope:
        models: list[ProviderModel] = []
        if legacy.planner_model:
            caps = infer_model_capabilities(legacy.planner_model)
            if "text" not in caps:
                caps = ["text", *caps]
            models.append(ProviderModel(id=legacy.planner_model, capabilities=caps))
        if legacy.asr_model and legacy.asr_model != legacy.planner_model:
            models.append(ProviderModel(id=legacy.asr_model, capabilities=["asr"]))
        elif legacy.asr_model and models:
            models[0].capabilities = _dedupe_capabilities([*models[0].capabilities, "asr"])
        merged = register_provider(
            preferred_id="dashscope",
            name="阿里云百炼（DashScope）",
            preset="dashscope",
            protocol="dashscope",
            base_url=legacy.base_url,
            asr_base_url=legacy.asr_base_url,
            image_base_url="",
            models=models,
            secret_value=llm_key or asr_key,
        )
        text_provider = merged
        asr_provider = merged
    else:
        if has_text and legacy.base_url:
            is_ds = _is_dashscope_host(legacy.base_url)
            text_models = (
                [ProviderModel(id=legacy.planner_model, capabilities=_dedupe_capabilities(["text", *infer_model_capabilities(legacy.planner_model)]))]
                if legacy.planner_model
                else []
            )
            text_provider = register_provider(
                preferred_id="dashscope" if is_ds else "legacy-text",
                name="阿里云百炼（DashScope）" if is_ds else "原文本剪辑服务商",
                preset="dashscope" if is_ds else "custom",
                protocol="dashscope" if is_ds else "openai_compatible",
                base_url=legacy.base_url,
                asr_base_url="https://dashscope.aliyuncs.com" if is_ds else "",
                image_base_url="",
                models=text_models,
                secret_value=llm_key,
            )
        if has_asr and legacy.asr_base_url:
            is_ds = _is_dashscope_host(legacy.asr_base_url)
            asr_models = [ProviderModel(id=legacy.asr_model, capabilities=["asr"])] if legacy.asr_model else []
            asr_provider = register_provider(
                preferred_id="dashscope-asr" if is_ds else "legacy-asr",
                name="阿里云百炼（语音）" if is_ds else "原语音识别服务商",
                preset="dashscope" if is_ds else "custom",
                protocol="dashscope" if is_ds else "openai_compatible",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1" if is_ds else "",
                asr_base_url=legacy.asr_base_url,
                image_base_url="",
                models=asr_models,
                secret_value=asr_key,
            )

    if text_provider and legacy.planner_model:
        assignments.roughcut = ModelBinding(provider_id=text_provider.id, model_id=legacy.planner_model)
    if asr_provider and legacy.asr_model:
        assignments.asr = ModelBinding(provider_id=asr_provider.id, model_id=legacy.asr_model)

    if has_img and legacy.image_base_url:
        can_merge_img = (
            text_provider is not None
            and text_provider.base_url == legacy.image_base_url
            and (not img_key or not llm_key or img_key == llm_key)
        )
        if can_merge_img and text_provider is not None:
            if legacy.image_model:
                existing_model = next((m for m in text_provider.models if m.id == legacy.image_model), None)
                if existing_model:
                    existing_model.capabilities = _dedupe_capabilities([*existing_model.capabilities, "image_edit"])
                else:
                    text_provider.models.append(ProviderModel(id=legacy.image_model, capabilities=["image_edit"]))
                assignments.cover_image = ModelBinding(provider_id=text_provider.id, model_id=legacy.image_model)
        else:
            img_models = [ProviderModel(id=legacy.image_model, capabilities=["image_edit"])] if legacy.image_model else []
            img_provider = register_provider(
                preferred_id="legacy-image",
                name="原封面生图服务商",
                preset="custom",
                protocol="openai_compatible",
                base_url=legacy.image_base_url,
                asr_base_url="",
                image_base_url="",
                models=img_models,
                secret_value=img_key,
            )
            if legacy.image_model:
                assignments.cover_image = ModelBinding(provider_id=img_provider.id, model_id=legacy.image_model)

    hub = ModelHubConfig(
        version=1,
        providers=providers_list,
        assignments=assignments,
        runtime=ModelRuntimeSettings(
            chat_timeout_seconds=legacy.chat_timeout_seconds,
            image_timeout_seconds=legacy.image_timeout_seconds,
            asr_timeout_seconds=legacy.asr_timeout_seconds,
            asr_concurrency=legacy.asr_concurrency,
        ),
    )
    if providers_list:
        _save_model_hub_record(store, hub)
        _sync_hub_to_cloud_config(store, hub)
    return hub


def load_model_hub(store, *, auto_migrate: bool = True) -> ModelHubConfig:
    try:
        stored = store.get("config", "model_hub")
        return ModelHubConfig.model_validate(stored["hub"])
    except KeyError:
        pass
    if auto_migrate:
        legacy = _load_legacy_cloud(store)
        if legacy is not None and any(
            (legacy.base_url, legacy.planner_model, legacy.image_base_url, legacy.image_model, legacy.asr_base_url, legacy.asr_model)
        ):
            return _migrate_legacy_cloud(store, legacy)
    return ModelHubConfig()


def save_model_hub(store, hub: ModelHubConfig) -> ModelHubConfig:
    _save_model_hub_record(store, hub)
    _sync_hub_to_cloud_config(store, hub)
    return hub


def _resolve_binding_for_role(
    hub: ModelHubConfig,
    role: ModelRole,
    override: ModelBinding | None = None,
) -> tuple[ModelProvider | None, str]:
    by_id = hub.provider_map()
    binding = override
    if binding is None:
        binding = getattr(hub.assignments, role)
        if binding is None and role in ("finecut", "publish_copy"):
            binding = hub.assignments.roughcut
    if binding is None:
        return None, ""
    provider = by_id.get(binding.provider_id)
    if provider is None or not provider.enabled:
        return None, ""
    return provider, binding.model_id


def _build_cloud_config_from_hub(
    hub: ModelHubConfig,
    oss_source: CloudConfig,
    *,
    text_role: ModelRole = "roughcut",
    text_override: ModelBinding | None = None,
    image_override: ModelBinding | None = None,
    asr_override: ModelBinding | None = None,
) -> CloudConfig:
    text_provider, text_model = _resolve_binding_for_role(hub, text_role, text_override)
    image_provider, image_model = _resolve_binding_for_role(hub, "cover_image", image_override)
    asr_provider, asr_model = _resolve_binding_for_role(hub, "asr", asr_override)

    return CloudConfig(
        region="cn",
        base_url=text_provider.base_url if text_provider else "",
        planner_model=text_model if text_provider else "",
        llm_api_key_slot=text_provider.secret_name() if text_provider else "llm_api_key",
        image_base_url=image_provider.effective_image_base_url() if image_provider else "",
        image_model=image_model if image_provider else "",
        image_api_key_slot=image_provider.secret_name() if image_provider else "image_generation_api_key",
        image_timeout_seconds=hub.runtime.image_timeout_seconds,
        asr_base_url=asr_provider.effective_asr_base_url() if asr_provider else "",
        asr_model=asr_model if asr_provider else "",
        asr_api_key_slot=asr_provider.secret_name() if asr_provider else "asr_api_key",
        asr_timeout_seconds=hub.runtime.asr_timeout_seconds,
        asr_concurrency=hub.runtime.asr_concurrency,
        oss_endpoint=oss_source.oss_endpoint,
        oss_bucket=oss_source.oss_bucket,
        chat_timeout_seconds=hub.runtime.chat_timeout_seconds,
    )


def resolve_cloud_config(
    store,
    *,
    text_role: ModelRole = "roughcut",
    text_override: ModelBinding | None = None,
    image_override: ModelBinding | None = None,
    asr_override: ModelBinding | None = None,
) -> CloudConfig:
    """Resolve effective CloudConfig for a business role, supporting ModelHub and legacy CloudConfig."""
    legacy = _load_legacy_cloud(store) or CloudConfig()
    if has_model_hub(store) or text_override or image_override or asr_override:
        hub = load_model_hub(store, auto_migrate=True)
        if text_override is not None:
            provider = hub.provider_map().get(text_override.provider_id)
            if provider is None or not provider.enabled:
                raise ProviderError("所选模型服务商不存在或已停用，请重新选择模型")
            if not provider.base_url:
                raise ProviderError(f"服务商「{provider.name}」未配置对话 Base URL")
        return _build_cloud_config_from_hub(
            hub,
            legacy,
            text_role=text_role,
            text_override=text_override,
            image_override=image_override,
            asr_override=asr_override,
        )
    return legacy


def resolve_finecut_cloud_config(
    store,
    req_data: dict | None,
    *,
    previous_config: dict | None = None,
) -> CloudConfig:
    """Resolve effective CloudConfig for finecut creation, retry, and uncertain-acknowledge.

    - Initial creation (`previous_config is None`) honors explicit `provider_id`/`model_id`
      overrides, validates an assigned `finecut` provider if configured, and otherwise
      preserves the default Hub fallback to `roughcut`.
    - Retry / acknowledge (`previous_config` provided) pins to the task's original provider
      and model (even if `assignments.finecut` was later cleared or reassigned) and refuses
      to silently switch to another provider if the original provider is disabled or removed.
    """
    req = req_data if isinstance(req_data, dict) else {}
    pid = str(req.get("provider_id") or "").strip()
    mid = str(req.get("model_id") or "").strip()
    if pid and not mid:
        raise ValueError("临时切换精剪模型时需同时指定服务商与模型 ID")
    if pid and mid:
        override = ModelBinding(provider_id=pid, model_id=mid)
        return resolve_cloud_config(store, text_role="finecut", text_override=override).model_copy(deep=True)

    if has_model_hub(store):
        hub = load_model_hub(store, auto_migrate=True)
        by_id = hub.provider_map()
        if isinstance(previous_config, dict):
            prev_slot = str(previous_config.get("llm_api_key_slot") or "").strip()
            prev_model = str(previous_config.get("planner_model") or "").strip()
            prev_base = str(previous_config.get("base_url") or "").strip()
            secret_prefix = "provider_api_key:"
            if prev_slot.startswith(secret_prefix):
                prev_pid = prev_slot[len(secret_prefix):]
                prev_provider = by_id.get(prev_pid)
                if prev_provider is None or not prev_provider.enabled:
                    raise ProviderError("原精剪任务使用的模型服务商已停用或移除，请在云端设置中重新选择精剪模型后再试")
                if not prev_provider.base_url:
                    raise ProviderError(f"服务商「{prev_provider.name}」未配置对话 Base URL")
                target_model = mid or prev_model
                if not target_model:
                    raise ProviderError("原精剪任务缺少可用模型 ID，请重新选择精剪模型后再试")
                return resolve_cloud_config(
                    store,
                    text_role="finecut",
                    text_override=ModelBinding(provider_id=prev_pid, model_id=target_model),
                ).model_copy(deep=True)
            # Legacy job created before Model Hub migration: never silently switch to an unrelated roughcut provider.
            finecut_binding = hub.assignments.finecut
            if finecut_binding is not None:
                provider = by_id.get(finecut_binding.provider_id)
                if provider is None or not provider.enabled:
                    raise ProviderError("精剪默认模型服务商不存在或已停用，请在云端设置中重新选择精剪模型")
                if not provider.base_url:
                    raise ProviderError(f"服务商「{provider.name}」未配置对话 Base URL")
            elif prev_base:
                roughcut_binding = hub.assignments.roughcut
                roughcut_provider = by_id.get(roughcut_binding.provider_id) if roughcut_binding else None
                if roughcut_provider is None or roughcut_provider.base_url != prev_base:
                    raise ProviderError("精剪默认模型未配置且与原任务服务商不一致，请重新选择精剪模型后再试")
        else:
            finecut_binding = hub.assignments.finecut
            if finecut_binding is not None:
                provider = by_id.get(finecut_binding.provider_id)
                if provider is None or not provider.enabled:
                    raise ProviderError("精剪默认模型服务商不存在或已停用，请在云端设置中重新选择精剪模型")
                if not provider.base_url:
                    raise ProviderError(f"服务商「{provider.name}」未配置对话 Base URL")

    cfg = resolve_cloud_config(store, text_role="finecut").model_copy(deep=True)
    if mid:
        cfg.planner_model = mid
    return cfg


def _read_provider_key(provider_id: str) -> str:
    return read_secret(provider_secret_name(provider_id)) or ""


def serialize_model_hub(store) -> dict:
    hub = load_model_hub(store, auto_migrate=True)
    providers_out = []
    for p in hub.providers:
        key_val = _read_provider_key(p.id)
        providers_out.append({
            **p.model_dump(),
            "secret_name": p.secret_name(),
            "has_api_key": bool(key_val),
            "api_key_preview": secret_preview(key_val),
        })
    return {
        "version": hub.version,
        "providers": providers_out,
        "assignments": hub.assignments.model_dump(),
        "runtime": hub.runtime.model_dump(),
        "presets": list(PROVIDER_PRESETS),
    }


def upsert_provider(store, body: ProviderUpsertRequest, *, provider_id: str | None = None) -> dict:
    hub = load_model_hub(store, auto_migrate=True)
    existing_ids = {p.id for p in hub.providers}

    target_id = provider_id or body.id
    if provider_id is not None:
        if provider_id not in existing_ids:
            raise KeyError(provider_id)
        target_id = provider_id
    elif target_id is None:
        seed = body.preset if body.preset and body.preset != "custom" else body.name
        target_id = _slugify_provider_id(seed, existing_ids)
    elif target_id in existing_ids:
        raise ValueError(f"服务商 ID「{target_id}」已存在")

    provider = ModelProvider(
        id=target_id,
        name=body.name,
        preset=body.preset or "custom",
        protocol=body.protocol,
        enabled=body.enabled,
        base_url=body.base_url,
        asr_base_url=body.asr_base_url,
        image_base_url=body.image_base_url,
        models=body.models,
    )

    if body.clear_api_key:
        write_secret(provider.secret_name(), "")
    elif body.api_key is not None and body.api_key.strip():
        write_secret(provider.secret_name(), body.api_key.strip())

    replaced = False
    next_providers: list[ModelProvider] = []
    for existing in hub.providers:
        if existing.id == target_id:
            next_providers.append(provider)
            replaced = True
        else:
            next_providers.append(existing)
    if not replaced:
        next_providers.append(provider)

    hub.providers = next_providers

    # Clean up any assignment referencing a removed/disabled model on this provider only if provider deleted;
    # keep assignments intact when editing so users don't lose bindings unexpectedly.
    save_model_hub(store, hub)
    return serialize_model_hub(store)


def delete_provider(store, provider_id: str) -> dict:
    hub = load_model_hub(store, auto_migrate=True)
    if not any(p.id == provider_id for p in hub.providers):
        raise KeyError(provider_id)

    hub.providers = [p for p in hub.providers if p.id != provider_id]
    for role in ALL_ROLES:
        binding = getattr(hub.assignments, role)
        if binding is not None and binding.provider_id == provider_id:
            setattr(hub.assignments, role, None)

    try:
        write_secret(provider_secret_name(provider_id), "")
    except Exception:
        pass

    save_model_hub(store, hub)
    return serialize_model_hub(store)


def update_assignments(store, body: AssignmentsUpdateRequest) -> dict:
    hub = load_model_hub(store, auto_migrate=True)
    by_id = hub.provider_map()
    for role in ALL_ROLES:
        binding = getattr(body.assignments, role)
        if binding is None:
            continue
        provider = by_id.get(binding.provider_id)
        if provider is None:
            raise ValueError(f"场景「{role}」所选服务商不存在")
        if not provider.enabled:
            raise ValueError(f"服务商「{provider.name}」已停用，请先启用后再分配")
        if role == "asr" and not provider.effective_asr_base_url():
            raise ValueError(f"服务商「{provider.name}」未配置语音识别（ASR）Base URL")
        if role == "cover_image" and not provider.effective_image_base_url():
            raise ValueError(f"服务商「{provider.name}」未配置封面生图 Base URL")
        if role in ("roughcut", "finecut", "publish_copy") and not provider.base_url:
            raise ValueError(f"服务商「{provider.name}」未配置对话 Base URL")

    hub.assignments = body.assignments
    if body.runtime is not None:
        hub.runtime = body.runtime
    save_model_hub(store, hub)
    return serialize_model_hub(store)


def fetch_provider_models(store, request: FetchProviderModelsRequest) -> dict:
    started = time.monotonic()
    api_key = request.api_key.strip()
    if not api_key and request.provider_id:
        api_key = _read_provider_key(request.provider_id)
    url = f"{request.base_url}/models"
    try:
        response = interruptible_network_call(
            "model_test",
            ("GET", url, None, api_key or None),
            kwargs={"timeout_seconds": 15, "operation": "fetch_models"},
            deadline_seconds=20,
        )
    except ExitInterrupted as exc:
        raise ProviderError(str(exc)) from None
    except ProviderHTTPError as exc:
        hints = {
            401: "API Key 无效或未填写",
            403: "当前 API Key 无权获取模型列表",
            404: "该服务商未提供 OpenAI /models 接口，请手动添加模型 ID",
            429: "请求过于频繁，请稍后重试",
        }
        hint = hints.get(exc.status_code, "服务商未能返回模型列表，可改为手动添加模型 ID")
        raise ProviderError(f"{hint}（HTTP {exc.status_code}）") from None
    except ProviderError as exc:
        raise ProviderError(str(exc).split("，悬停", 1)[0]) from None

    raw_items = None
    if isinstance(response, dict):
        raw_items = response.get("data")
        if not isinstance(raw_items, list):
            raw_items = response.get("models")
    elif isinstance(response, list):
        raw_items = response

    if not isinstance(raw_items, list):
        raise ProviderError("服务商返回的模型列表格式无法识别，请手动添加模型 ID")

    models: list[dict] = []
    seen: set[str] = set()
    for item in raw_items:
        mid = ""
        display = ""
        owned_by = ""
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            mid = str(item.get("id") or item.get("name") or "").strip()
            raw_name = item.get("display_name") or item.get("name")
            if isinstance(raw_name, str) and raw_name.strip() and raw_name.strip() != mid:
                display = raw_name.strip()[:120]
            raw_owner = item.get("owned_by")
            if isinstance(raw_owner, str):
                owned_by = raw_owner.strip()[:60]
        if not mid or mid in seen or not re.fullmatch(MODEL_ID_PATTERN, mid):
            continue
        seen.add(mid)
        models.append({
            "id": mid,
            "display_name": display,
            "owned_by": owned_by,
            "capabilities": infer_model_capabilities(mid),
        })

    models.sort(key=lambda m: m["id"].lower())
    return {
        "models": models,
        "count": len(models),
        "elapsed_ms": round((time.monotonic() - started) * 1000),
    }


def test_hub_model_connection(store, request: ModelHubTestRequest) -> dict:
    started = time.monotonic()
    result = {"ok": False, "model": request.model_id, "capability": request.capability}
    try:
        base_url = request.base_url
        asr_base_url = request.asr_base_url
        image_base_url = request.image_base_url
        protocol = request.protocol
        api_key = request.api_key.strip()

        if request.provider_id:
            hub = load_model_hub(store, auto_migrate=True)
            provider = hub.provider_map().get(request.provider_id)
            if provider is not None:
                if not base_url:
                    base_url = provider.base_url
                if not asr_base_url:
                    asr_base_url = provider.effective_asr_base_url()
                if not image_base_url:
                    image_base_url = provider.effective_image_base_url()
                protocol = provider.protocol
            if not api_key:
                api_key = _read_provider_key(request.provider_id)

        if request.capability in ("text", "vision"):
            if not base_url:
                raise ProviderError("请先填写服务商的 Base URL")
            if not api_key and not _is_loopback_url(base_url):
                raise ProviderError("请先填写服务商 API Key")
            response = interruptible_network_call(
                "model_test",
                (
                    "POST",
                    f"{base_url}/chat/completions",
                    {
                        "model": request.model_id,
                        "messages": [{"role": "user", "content": "这是连接测试，请只回复 OK，不要解释。"}],
                        "stream": False,
                        "max_tokens": 64,
                    },
                    api_key or None,
                ),
                kwargs={"timeout_seconds": min(request.timeout_seconds, 60), "operation": "model_test"},
                deadline_seconds=min(request.timeout_seconds, 60) + 5,
            )
            try:
                content = response["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                content = None
            if not isinstance(content, str) or not content.strip():
                raise ProviderError("模型未返回有效文本，请检查模型 ID 与接口兼容性")
            result.update(ok=True, message="模型连接可用，已收到有效回复")
        else:
            probe_base = (image_base_url or base_url) if request.capability == "image_edit" else base_url
            if not probe_base and protocol == "dashscope" and asr_base_url:
                parsed = urlparse(asr_base_url)
                if parsed.scheme and parsed.netloc:
                    probe_base = f"{parsed.scheme}://{parsed.netloc}/compatible-mode/v1"
            if not probe_base:
                raise ProviderError("无法发起轻量探测：请先填写服务商 Base URL")
            if not api_key and not _is_loopback_url(probe_base):
                raise ProviderError("请先填写服务商 API Key")
            response = interruptible_network_call(
                "model_test",
                ("GET", f"{probe_base}/models", None, api_key or None),
                kwargs={"timeout_seconds": min(request.timeout_seconds, 20), "operation": "model_probe"},
                deadline_seconds=25,
            )
            ids: set[str] = set()
            if isinstance(response, dict) and isinstance(response.get("data"), list):
                for item in response["data"]:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        ids.add(item["id"])
            kind_label = "封面生图" if request.capability == "image_edit" else "语音识别"
            if request.model_id in ids:
                result.update(ok=True, message=f"服务商连接与密钥有效，模型列表中已找到该{kind_label}模型（未产生调用费用）")
            else:
                result.update(ok=True, message=f"服务商连接与密钥有效（/models 未列出该{kind_label}模型，不影响实际调用，未产生费用）")
    except ExitInterrupted as exc:
        result.update(message=str(exc))
    except ProviderHTTPError as exc:
        hints = {
            401: "API Key 无效或已失效",
            403: "无权访问该模型，请检查模型权限",
            404: "模型或接口不存在，请检查 Base URL 和模型 ID",
            429: "请求受限，请检查余额、配额或稍后重试",
        }
        hint = hints.get(exc.status_code, "云端拒绝或未能完成请求，请检查服务状态与模型配置")
        result.update(message=f"{hint}（HTTP {exc.status_code}）")
    except ProviderError as exc:
        result.update(message=str(exc).split("，悬停", 1)[0])
    result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return result


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
