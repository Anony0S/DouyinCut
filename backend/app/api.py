import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import stat
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import Field

from .core.config import Settings
from .activity import activity_resources, activity_snapshot
from .core.logs import ACTIVE_JOB_STATES, LogLibrary, configure_logging
from .core.credentials import read_secret, secret_preview, storage_status, write_secret
from .cleanup import DEFAULT_RETENTION_DAYS, CleanupPreviewChanged, cleanup_unused_files
from .storage_cleanup import (StorageCleanupSnapshotChanged, execute_storage_cleanup, get_storage_overview)
from .core.domain import Asset, Candidate, Model, Plan, Product, Transcript
from .media.editing import make_batches, remap_subtitles, validate_plan
from .media.processing import diagnostics, probe_stream_timing
from .media.thumbnails import PreviewBusy, ThumbnailCache
from .ai.model_hub import (
    AssignmentsUpdateRequest,
    FetchProviderModelsRequest,
    ModelBinding,
    ModelHubTestRequest,
    ProviderUpsertRequest,
    delete_provider,
    fetch_provider_models,
    resolve_cloud_config,
    serialize_model_hub,
    test_hub_model_connection,
    update_assignments,
    upsert_provider,
)
from .ai.providers import (
    CloudConfig,
    ProviderError,
    asr_api_key,
    image_api_key,
    model_api_key,
    valid_model_secret_slot,
)
from .ai.connection import (ModelConnectionTestRequest, check_model_connection, OssConnectionTestRequest,
                            check_oss_connection)
from .ai.roughcut import DEFAULT_INSTRUCTIONS, RoughcutRequest
from .core.storage import SessionStopping, Store
from .projects.cover_prompts import CoverPromptDraft, change_cover_prompt, list_cover_prompts
from .projects.editing_prompts import (EditingPromptDraft, change_editing_prompt, list_editing_prompts,
                                       set_default_editing_prompt)
from .projects.service import (WorkspaceLayout, workspace_layout, save_workspace_layout, ProjectDraft,
                               delete_plan, delete_project, job_summary, job_event_snapshot, list_jobs_enriched,
                               project_detail, project_list, save_draft)
from .projects.plan_editing import prepare_plan_for_save
from .integrations.jianying import (JianyingSubtitleStyle, draft_root, jianying_drafts_status,
                                   jianying_subtitle_style, save_configured_drafts_dir,
                                   save_jianying_subtitle_style)
from .live_monitoring import (LiveClipOpen, LiveCrossSessionMerge, LivePeriodSplit, LiveProductMerge, LiveMonitorRequest,
                              LiveMonitorSettings, LiveRecordingAction, LiveStore)
from .product_platform import ProductPlatformService
from .product_platform.availability import (
    SessionProductAvailabilityChecker,
    save_platform_product_links,
)
from .product_platform.client import ProductPlatformError
from .product_platform.daduoduo import DaduoduoCatalog
from .product_platform.xingdongli import PRODUCT_IMAGE_HOSTS as XINGDONGLI_IMAGE_HOSTS, XingdongliService
from .product_platform.schemas import (AddToShowcaseRequest, LoginRequest, MobileRequest,
                                       RoomPlatformRequest, ScopeRequest, SearchRequest)
from .publish import (PublishAccountRequest, PublishFolderRequest, PublishStore,
                      PublishVideoOpenRequest, PublishVideoStatusRequest)


_UPLOADED_REFERENCE_ID = re.compile(r"coverref_[0-9a-f]{64}")
_REFERENCE_EXTENSIONS = {".png", ".jpg", ".webp"}
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".ts", ".m4v"}
_MEDIA_CACHE_HEADERS = {"Cache-Control": "private, max-age=3600"}
_STREAM_TIMING_CACHE_LIMIT = 256


class ExportRequest(Model):
    format: Literal["mp4"] = "mp4"


class JianyingDraftRequest(Model):
    revision: int = Field(ge=1)
    cover_id: str | None = Field(default=None, min_length=1, max_length=100)
    reference_ids: list[str] = Field(default_factory=list)


class CoverGenerationRequest(Model):
    plan_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=1)
    reference_id: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=4300)


class ProductImagesRequest(Model):
    asset_id: str = Field(min_length=1, max_length=100)
    product_id: str = Field(min_length=1, max_length=100)
    refresh: bool = False


class LogLocation(Model):
    category: Literal["runtime", "task", "live"]
    name: str | None = Field(None, max_length=200)


class SecretRequest(Model):
    name: Literal["llm_api_key", "image_generation_api_key", "asr_api_key", "oss_access_key_id", "oss_access_key_secret", "douyin_cookie"]
    value: str = Field(max_length=20000)


class OssConfigUpdate(Model):
    oss_endpoint: str = Field(default="", max_length=300)
    oss_bucket: str = Field(default="", max_length=100)


MAX_RETENTION_DAYS = 2**53 - 1


class CleanupRequest(Model):
    clear_expired_data: bool = False
    retention_days: int = Field(DEFAULT_RETENTION_DAYS, ge=1, le=MAX_RETENTION_DAYS)
    preview_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class StorageCleanupRequest(Model):
    retention_days: int = Field(DEFAULT_RETENTION_DAYS, ge=0, le=MAX_RETENTION_DAYS)
    categories: list[Literal[
        "temp_cache",
        "live_recordings",
        "live_unimported_clips",
        "cover_images",
        "projects_unedited",
        "projects_edited",
        "live_history_records",
        "external_originals",
    ]] = Field(min_length=1, max_length=16)
    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")


class LocalVideoRequest(Model):
    path: str = Field(min_length=1, max_length=32767)


class JianyingDraftsSettingsRequest(Model):
    drafts_dir: str | None = Field(default=None, max_length=32767)


class JianyingSubtitleStyleResetRequest(Model):
    reset: Literal[True]


def create_app(settings: Settings | None = None, token: str | None = None, *, frontend_dir: Path | None = None):
    settings = settings or Settings.from_env()
    if os.environ.get("DOUYINCUT_LOG_FILE"):
        # The development launcher runs this factory under the uvicorn CLI.
        configure_logging("api")
    settings.prepare()
    store = Store(settings.database)
    live_store = LiveStore(store)
    publish_store = PublishStore(store, settings.data_dir)
    thumbnails = ThumbnailCache(settings)
    logs = LogLibrary(settings, store)
    token = token or os.environ.get("DOUYINCUT_SESSION_TOKEN") or secrets.token_urlsafe(32)
    # WebView profiles are shared by development and installed workbenches.
    # Cookies are host-scoped, not port-scoped: a fixed name lets another
    # loopback session replace the credential used by <video> range requests.
    session_cookie = f"douyincut_session_{settings.port}"
    catalog = DaduoduoCatalog(store)
    xingdongli = XingdongliService(store)
    product_platform = ProductPlatformService(store)
    availability = SessionProductAvailabilityChecker(store, product_platform, xingdongli)
    active_mutations = 0
    clearing_data = False
    shutdown_flag = threading.Event()
    shutdown_lock = threading.Lock()
    shutdown_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
    stream_timing_lock = threading.Lock()
    stream_timing_cache: dict[tuple[str, int, int], dict[str, int]] = {}

    def cached_stream_timing(source_path: Path) -> dict[str, int]:
        try:
            st = source_path.stat()
        except OSError:
            return {}
        key = (str(source_path), st.st_size, st.st_mtime_ns)
        with stream_timing_lock:
            cached = stream_timing_cache.get(key)
        if cached is not None:
            return dict(cached)
        timing = probe_stream_timing(source_path, settings)
        with stream_timing_lock:
            if len(stream_timing_cache) >= _STREAM_TIMING_CACHE_LIMIT:
                stream_timing_cache.pop(next(iter(stream_timing_cache)))
            stream_timing_cache[key] = dict(timing)
        return timing

    def signal_shutdown() -> None:
        shutdown_flag.set()
        with shutdown_lock:
            waiters = list(shutdown_waiters)
        for loop, event in waiters:
            if not loop.is_closed():
                loop.call_soon_threadsafe(event.set)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            await asyncio.to_thread(catalog.start)
            yield
        finally:
            signal_shutdown()
            availability.close()
            catalog.close()

    app = FastAPI(title="DouyinCut", version="0.1.0", lifespan=lifespan)
    app.state.store, app.state.settings, app.state.live_store = store, settings, live_store
    app.state.publish_store = publish_store
    app.state.product_platform = product_platform
    app.state.product_availability = availability
    app.state.signal_shutdown = signal_shutdown
    allowed = {f"http://127.0.0.1:{settings.port}"}
    if frontend_dir is None:
        allowed.update({"http://127.0.0.1:5173", "http://tauri.localhost", "https://tauri.localhost"})
    else:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1'])
    app.add_middleware(CORSMiddleware, allow_origins=list(allowed), allow_credentials=True,
                       allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Content-Type", "X-Session-Token"])

    @app.middleware("http")
    async def local_auth(request: Request, call_next):
        nonlocal active_mutations
        trace = secrets.token_hex(8)
        mutating = False
        if request.url.path.startswith("/api/") and request.method != "OPTIONS":
            origin = request.headers.get("origin")
            provided = request.headers.get("x-session-token") or request.cookies.get(session_cookie, "")
            if (origin is not None and origin not in allowed) or not hmac.compare_digest(provided.encode(), token.encode()):
                return JSONResponse({"detail": "本地会话未授权，请通过项目启动器打开界面"}, status_code=401)
            mutating = request.method in {"POST", "PUT", "PATCH", "DELETE"}
            if mutating:
                if clearing_data:
                    return JSONResponse({"detail": "正在清空本地业务数据，请稍后再试"}, status_code=423)
                if store.is_shutting_down():
                    return JSONResponse({"detail": "桌面会话正在退出，不再接受新操作"}, status_code=503)
                active_mutations += 1
        try:
            response = await call_next(request)
        finally:
            if mutating:
                active_mutations -= 1
        response.headers["X-Request-ID"] = trace
        response.headers["X-Content-Type-Options"] = "nosniff"
        if "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        if frontend_dir is not None:
            from .desktop_frontend import PRODUCTION_CSP
            response.headers['Content-Security-Policy'] = PRODUCTION_CSP
            response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "找不到对应记录"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ProviderError)
    async def provider_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ProductPlatformError)
    async def product_platform_error(request, exc):
        return JSONResponse({"detail": {"code": exc.code, "message": str(exc)}}, status_code=exc.status or 502)

    @app.exception_handler(SessionStopping)
    async def runtime_error(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        # Validation errors must not echo submitted secrets in their `input` fields.
        return JSONResponse({"detail": "请求参数无效，请检查字段类型、范围和必填项"}, status_code=422)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        logging.getLogger("douyincut.api").exception(
            "Unhandled API error: %s %s", request.method, request.url.path, exc_info=exc
        )
        return JSONResponse({"detail": "本地服务处理请求失败，请查看运行日志或稍后重试"}, status_code=500)

    @app.get("/health")
    @app.get("/api/v1/health")
    def health():
        return {"status": "ok", "version": "0.1.0"}

    @app.post("/api/v1/auth")
    def authenticate(response: Response):
        response.set_cookie(session_cookie, token, httponly=True, samesite="strict", path="/api/v1")
        return {"authenticated": True}

    @app.get("/api/v1/diagnostics")
    def diagnostic():
        return {**diagnostics(settings), "data_dir": str(settings.data_dir),
                "jianying": {"version": "11.6.0", "status": "untested"},
                "douyin_resolver": "streamget", "cloud_integration": "awaiting_live_validation",
                "credentials": storage_status()}

    @app.post("/api/v1/settings/work-directory/open")
    def open_work_directory():
        if not settings.data_dir.is_dir():
            raise HTTPException(409, "工作目录不存在，请检查存储设备及目录位置")
        if os.name != "nt":
            raise HTTPException(409, "打开工作目录仅支持 Windows")
        try:
            os.startfile(str(settings.data_dir.resolve()))
        except OSError as exc:
            raise HTTPException(409, f"打开工作目录失败：{exc}") from None
        return {"opened": True}

    @app.get("/api/v1/settings/jianying-drafts")
    def get_jianying_drafts_settings():
        return jianying_drafts_status(store)

    @app.put("/api/v1/settings/jianying-drafts")
    def update_jianying_drafts_settings(body: JianyingDraftsSettingsRequest):
        return save_configured_drafts_dir(store, body.drafts_dir)

    @app.post("/api/v1/settings/jianying-drafts/open")
    def open_jianying_drafts_directory():
        try:
            root = draft_root(store)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None
        if os.name != "nt":
            raise HTTPException(409, "打开剪映草稿目录仅支持 Windows")
        try:
            os.startfile(str(root))
        except OSError as exc:
            raise HTTPException(409, f"打开剪映草稿目录失败：{exc}") from None
        return {"opened": True, "path": str(root)}

    @app.get("/api/v1/settings/jianying-subtitle-style")
    def get_jianying_subtitle_style_settings():
        return jianying_subtitle_style(store)

    @app.put("/api/v1/settings/jianying-subtitle-style")
    def update_jianying_subtitle_style_settings(
        body: JianyingSubtitleStyle | JianyingSubtitleStyleResetRequest,
    ):
        if isinstance(body, JianyingSubtitleStyleResetRequest):
            return save_jianying_subtitle_style(store, None)
        return save_jianying_subtitle_style(store, body)

    @app.get("/api/v1/settings/cleanup-unused-files")
    def preview_cleanup(clear_expired_data: bool = False,
                        retention_days: int = Query(DEFAULT_RETENTION_DAYS, ge=1, le=MAX_RETENTION_DAYS)):
        return cleanup_unused_files(store, settings.data_dir, retention_days=retention_days,
                                    clear_expired_data=clear_expired_data, preview=True)

    @app.post("/api/v1/settings/cleanup-unused-files")
    async def cleanup_old_unused_files(body: CleanupRequest):
        nonlocal clearing_data
        if body.clear_expired_data:
            if active_mutations != 1 or clearing_data:
                raise HTTPException(423, "其他本地操作正在写入数据，请稍后再试。")
            clearing_data = True
        try:
            return await asyncio.to_thread(cleanup_unused_files, store, settings.data_dir,
                                           retention_days=body.retention_days, clear_expired_data=body.clear_expired_data,
                                           preview_id=body.preview_id)
        except CleanupPreviewChanged:
            raise HTTPException(409, "可清理的文件或记录已变化，请确认重新统计的结果。") from None
        finally:
            if body.clear_expired_data:
                clearing_data = False

    @app.get("/api/v1/settings/storage-overview")
    def storage_overview(retention_days: int = Query(DEFAULT_RETENTION_DAYS, ge=0, le=MAX_RETENTION_DAYS)):
        return get_storage_overview(store, settings.data_dir, retention_days=retention_days)

    @app.post("/api/v1/settings/storage-cleanup")
    async def run_storage_cleanup(body: StorageCleanupRequest):
        nonlocal clearing_data
        mutates_records = bool(set(body.categories) - {"temp_cache", "cover_images"})
        if mutates_records:
            if active_mutations != 1 or clearing_data:
                raise HTTPException(423, "其他本地操作正在写入数据，请稍后再试。")
            clearing_data = True
        try:
            return await asyncio.to_thread(
                execute_storage_cleanup,
                store,
                settings.data_dir,
                retention_days=body.retention_days,
                categories=list(body.categories),
                snapshot_id=body.snapshot_id,
            )
        except StorageCleanupSnapshotChanged:
            raise HTTPException(409, "可清理的文件或记录已变化，请核对重新统计的结果。") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        finally:
            if mutates_records:
                clearing_data = False

    @app.get("/api/v1/logs")
    def list_logs():
        return {"files": logs.files(), "runtime_available": logs.runtime_dir is not None}

    @app.get("/api/v1/logs/{category}/{name}")
    def read_log(category: Literal["runtime", "task", "live"], name: str, after: int | None = Query(None, ge=0)):
        return logs.read(category, name, after)

    @app.post("/api/v1/logs/open")
    def open_log_location(body: LogLocation):
        try:
            return logs.open_location(body.category, body.name)
        except OSError as exc:
            raise HTTPException(409, f"打开日志位置失败：{exc}") from None

    @app.delete("/api/v1/logs")
    def clear_logs():
        return logs.clear()

    @app.get("/api/v1/product-platform/status")
    def product_platform_status():
        return app.state.product_platform.status()

    @app.post("/api/v1/product-platform/send-code")
    def product_platform_send_code(body: MobileRequest):
        return app.state.product_platform.send_code(body.mobile)

    @app.post("/api/v1/product-platform/login")
    def product_platform_login(body: LoginRequest):
        return app.state.product_platform.login(body.mobile, body.sms_code)

    @app.post("/api/v1/product-platform/scope")
    def product_platform_scope(body: ScopeRequest):
        return app.state.product_platform.select_scope(body.main_ip_id)

    @app.post("/api/v1/product-platform/logout")
    def product_platform_logout():
        return app.state.product_platform.logout()

    @app.get("/api/v1/product-platform/daduoduo")
    def daduoduo_settings():
        return catalog.settings()

    @app.get("/api/v1/product-platform/xingdongli")
    def xingdongli_status():
        return xingdongli.status()

    @app.post("/api/v1/product-platform/xingdongli/send-code")
    def xingdongli_send_code(body: MobileRequest):
        return xingdongli.send_code(body.mobile)

    @app.post("/api/v1/product-platform/xingdongli/login")
    def xingdongli_login(body: LoginRequest):
        return xingdongli.login(body.mobile, body.sms_code)

    @app.post("/api/v1/product-platform/xingdongli/refresh")
    def xingdongli_refresh():
        return xingdongli.refresh()

    @app.post("/api/v1/product-platform/xingdongli/logout")
    def xingdongli_logout():
        return xingdongli.logout()

    @app.get("/api/v1/live/monitors/{monitor_id}/product-catalog")
    def daduoduo_catalog_status(monitor_id: str):
        return catalog.status(monitor_id)

    @app.post("/api/v1/live/monitors/{monitor_id}/product-catalog", status_code=202)
    def update_daduoduo_catalog(monitor_id: str):
        return catalog.update(monitor_id)

    @app.get("/api/v1/live/monitors/{monitor_id}/sessions/{session_id}/product-availability")
    def session_product_availability_status(monitor_id: str, session_id: str):
        return availability.status(monitor_id, session_id)

    @app.post("/api/v1/live/monitors/{monitor_id}/sessions/{session_id}/product-availability", status_code=202)
    def refresh_session_product_availability(monitor_id: str, session_id: str):
        return availability.refresh_session(monitor_id, session_id)

    def resolve_product_platform(monitor_id=None, asset_id=None, *, reference_images=False):
        if monitor_id is not None and asset_id is not None:
            raise HTTPException(422, "请只传直播间或项目 ID")
        if asset_id is not None:
            monitor_id = store.get("asset", asset_id).get("source_monitor_id")
        if monitor_id is None:
            return "xingdou", None
        try:
            binding = live_store.monitor(monitor_id)["product_platform"]
        except KeyError:
            raise ProductPlatformError("来源直播间已移除，无法查询商品", status=409) from None
        if binding is None:
            raise ProductPlatformError("请先为直播间绑定商品平台", code="ROOM_PLATFORM_REQUIRED", status=409)
        platform = binding["platform"]
        if reference_images and platform == "daduoduo":
            raise ProductPlatformError("该直播间绑定的平台暂不支持获取参考图",
                                       code="REFERENCE_IMAGES_UNSUPPORTED", status=409)
        return platform, binding

    @app.post("/api/v1/product-platform/products/search")
    def product_platform_search(body: SearchRequest):
        platform, binding = resolve_product_platform(body.monitor_id, body.asset_id,
                                                     reference_images=body.asset_id is not None)
        if not body.keyword and (platform != "xingdongli" or body.asset_id is not None):
            raise HTTPException(422, "商品名称不能为空")
        if platform == "xingdongli":
            result = xingdongli.search(binding["ip_id"], body.keyword, body.start, body.sort_type, body.sort_order)
            save_platform_product_links(store, "xingdongli", binding["ip_id"], result["products"])
            if body.monitor_id is not None and body.keyword and body.start == 0:
                availability.record_search_result(
                    body.monitor_id, "xingdongli", binding["ip_id"], body.keyword, result["products"]
                )
            if body.asset_id is not None:
                from .ai.image_generation import fetch_xingdongli_product_image

                product = result["product"]
                result["reference_images"] = []
                if product and product["cover"]:
                    try:
                        images = cache_product_reference_images(
                            body.asset_id, local_cover_reference_root(body.asset_id),
                            product["id"], f"{platform}:{binding['ip_id']}", body.refresh,
                            load_urls=lambda: [product["cover"]],
                            download=lambda url: fetch_xingdongli_product_image(url, allowed_hosts=XINGDONGLI_IMAGE_HOSTS),
                        )
                    except HTTPException as exc:
                        if exc.status_code != 502:
                            raise
                        result["reference_image_error"] = exc.detail
                    else:
                        result["reference_images"] = images["images"]
            return result
        if platform == "daduoduo":
            return catalog.search(body.monitor_id, body.keyword)
        if body.monitor_id is not None and body.keyword:
            products, scope_name, main_ip_id = app.state.product_platform.search_items(
                body.keyword, include_promotion_url=True
            )
            save_platform_product_links(store, "xingdou", main_ip_id, products)
            availability.record_search_result(body.monitor_id, "xingdou", main_ip_id, body.keyword, products)
            return {
                "product": products[0] if products else None,
                "scope_name": scope_name,
                "can_add_to_showcase": True,
            }
        products, scope_name, main_ip_id = app.state.product_platform.search_items(
            body.keyword, include_promotion_url=True
        )
        save_platform_product_links(store, "xingdou", main_ip_id, products)
        return {
            "product": products[0] if products else None,
            "scope_name": scope_name,
            "can_add_to_showcase": True,
        }

    @app.post("/api/v1/product-platform/products/images")
    def product_platform_product_images(body: ProductImagesRequest):
        from .ai.image_generation import fetch_product_image
        references = local_cover_reference_root(body.asset_id)
        platform, _ = resolve_product_platform(asset_id=body.asset_id, reference_images=True)
        if platform != "xingdou":
            raise ProductPlatformError("请使用商品查询获取星动力参考图",
                                       code="REFERENCE_IMAGES_UNSUPPORTED", status=409)
        return cache_product_reference_images(
            body.asset_id, references, body.product_id, platform, body.refresh,
            load_urls=lambda: app.state.product_platform.product_images(body.product_id),
            download=fetch_product_image,
        )

    def cache_product_reference_images(asset_id, references, product_id, cache_scope, refresh, *, load_urls, download):
        from .core.domain import new_id

        references.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha256(f"{cache_scope}:{product_id}".encode("utf-8")).hexdigest()
        cache_path = references / f"{cache_key}.json"
        if not refresh and cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                cached_images = cached.get("images", []) if cached.get("product_id") == product_id else []
                result = []
                for item in cached_images:
                    image_id = item.get("id") if isinstance(item, dict) else None
                    if not isinstance(image_id, str) or not image_id.startswith("coverref_") or not image_id[9:].isalnum():
                        result = []
                        break
                    matches = [path for path in references.glob(f"{image_id}.*") if path.is_file()]
                    if len(matches) != 1 or not matches[0].resolve().is_relative_to(references.resolve()):
                        result = []
                        break
                    result.append({"id": image_id, "url": f"/api/v1/assets/{asset_id}/cover-references/{image_id}"})
                if result:
                    return {"images": result, "cached": True}
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        result = []
        cache_images = []
        for url in load_urls():
            try:
                data, content_type = download(url)
            except ValueError as exc:
                raise HTTPException(502, str(exc)) from None
            extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(content_type)
            if extension is None:
                continue
            image_id = new_id("coverref")
            path = references / f"{image_id}{extension}"
            path.write_bytes(data)
            result.append({"id": image_id, "url": f"/api/v1/assets/{asset_id}/cover-references/{image_id}"})
            cache_images.append({"id": image_id})
        if not result:
            raise HTTPException(404, "该商品没有可用图片")
        temporary_cache_path = cache_path.with_suffix(f".{new_id('tmp')}.tmp")
        try:
            temporary_cache_path.write_text(json.dumps({"product_id": product_id, "images": cache_images}),
                                            encoding="utf-8")
            os.replace(temporary_cache_path, cache_path)
        finally:
            temporary_cache_path.unlink(missing_ok=True)
        return {"images": result, "cached": False}

    def local_cover_reference_root(asset_id: str) -> Path:
        if not asset_id.startswith("asset_") or not asset_id[6:].isalnum():
            raise HTTPException(422, "项目标识无效")
        references = settings.data_dir.resolve() / "covers" / asset_id / "references"
        if references.resolve() != references:
            raise HTTPException(409, "项目参考图目录不可用")
        return references

    def resolve_cover_reference(references: Path, image_id: str) -> Path:
        if not image_id.startswith("coverref_") or not image_id[9:].isalnum() or len(image_id) > 100:
            raise HTTPException(422, "参考图片标识无效")
        matches = [path for path in references.glob(f"{image_id}.*")
                   if path.suffix in _REFERENCE_EXTENSIONS and path.is_file()]
        if len(matches) != 1 or matches[0].resolve().parent != references:
            raise HTTPException(410, "商品参考图已移动或删除，请重新获取或上传参考图")
        return matches[0].resolve()

    def local_cover_references(references: Path):
        if not references.is_dir():
            return
        for path in references.iterdir():
            if (path.suffix in _REFERENCE_EXTENSIONS and _UPLOADED_REFERENCE_ID.fullmatch(path.stem)
                    and not path.is_symlink() and path.is_file()):
                yield path

    @app.get("/api/v1/assets/{asset_id}/cover-references")
    def list_uploaded_cover_references(asset_id: str):
        references = local_cover_reference_root(asset_id)
        store.get("asset", asset_id)
        return {"images": [
            {"id": path.stem, "url": f"/api/v1/assets/{asset_id}/cover-references/{path.stem}"}
            for path in sorted(local_cover_references(references))
        ]}

    @app.delete("/api/v1/assets/{asset_id}/cover-references/{image_id}")
    def delete_uploaded_cover_reference(asset_id: str, image_id: str):
        if not _UPLOADED_REFERENCE_ID.fullmatch(image_id):
            raise HTTPException(404, "找不到本地上传的参考图")
        with store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            references = local_cover_reference_root(asset_id)
            paths = [path for path in local_cover_references(references) if path.stem == image_id]
            if not paths:
                return {"deleted": True}
            states = ", ".join("?" for _ in ACTIVE_JOB_STATES)
            if conn.execute(
                f"SELECT 1 FROM jobs WHERE state IN ({states}) AND ("
                "(kind='cover' AND json_extract(payload,'$.reference_path')=?) OR "
                "(kind='jianying' AND EXISTS (SELECT 1 FROM json_each(jobs.payload,'$.reference_paths') "
                "WHERE value=?))) LIMIT 1",
                (*ACTIVE_JOB_STATES, str(paths[0]), str(paths[0])),
            ).fetchone():
                raise HTTPException(409, "参考图正在被封面或剪映草稿任务使用，请在任务结束后删除")
            try:
                paths[0].unlink(missing_ok=True)
            except OSError:
                raise HTTPException(409, "无法删除参考图，请检查文件是否被占用") from None
        return {"deleted": True}

    @app.post("/api/v1/assets/{asset_id}/cover-references", status_code=201)
    async def upload_cover_reference(asset_id: str, request: Request):
        from .ai.image_generation import MAX_IMAGE_BYTES, image_extension

        if not asset_id.startswith("asset_") or not asset_id[6:].isalnum():
            raise HTTPException(422, "项目标识无效")
        await asyncio.to_thread(store.get, "asset", asset_id)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                raise HTTPException(413, "参考图片不能超过 20 MB")
            data.extend(chunk)
        extension = image_extension(data)
        if extension is None:
            raise HTTPException(422, "请选择 PNG、JPEG 或 WebP 图片")

        image_id = f"coverref_{hashlib.sha256(data).hexdigest()}"

        def save_reference():
            with store.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute("SELECT 1 FROM objects WHERE kind='asset' AND id=?",
                                    (asset_id,)).fetchone():
                    raise KeyError(asset_id)
                references = local_cover_reference_root(asset_id)
                references.mkdir(parents=True, exist_ok=True)
                path = references / f"{image_id}{extension}"
                if path.is_symlink() or path.is_junction():
                    raise HTTPException(409, "项目参考图路径不可用")
                temporary = references / f".{image_id}-{secrets.token_hex(8)}.partial"
                try:
                    temporary.write_bytes(data)
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)

        await asyncio.to_thread(save_reference)
        return {"id": image_id, "url": f"/api/v1/assets/{asset_id}/cover-references/{image_id}"}

    @app.get("/api/v1/assets/{asset_id}/cover-references/{image_id}")
    def product_platform_product_image(asset_id: str, image_id: str):
        if not asset_id.startswith("asset_") or not asset_id[6:].isalnum():
            raise HTTPException(404, "找不到图片")
        if not image_id.startswith("coverref_") or not image_id[9:].isalnum():
            raise HTTPException(404, "找不到图片")
        references = (settings.data_dir / "covers" / asset_id / "references").resolve()
        matches = [path for path in references.glob(f"{image_id}.*") if path.is_file()]
        if len(matches) != 1 or not matches[0].resolve().is_relative_to(references):
            raise HTTPException(404, "找不到图片")
        return FileResponse(matches[0], headers=_MEDIA_CACHE_HEADERS)

    @app.post("/api/v1/product-platform/products/add-to-showcase")
    def product_platform_add_to_showcase(body: AddToShowcaseRequest):
        platform, _ = resolve_product_platform(body.monitor_id)
        if platform != "xingdou":
            raise ProductPlatformError("该直播间绑定的平台暂不支持添加橱窗", status=409)
        return app.state.product_platform.add_to_showcase(body.platform_product_id)

    @app.get("/api/v1/live/monitors")
    def live_monitors(window_start: float | None = Query(None, ge=0, allow_inf_nan=False),
                      window_end: float | None = Query(None, gt=0, allow_inf_nan=False),
                      include_end_recording: bool = False):
        if (window_start is None) != (window_end is None):
            raise HTTPException(422, "录制时间窗口必须同时提供开始和结束")
        try:
            return live_store.list_monitors(window_start=window_start, window_end=window_end,
                                            include_end_recording=include_end_recording)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/v1/live/monitors/{monitor_id}/recording-dates")
    def live_recording_dates(
        monitor_id: str,
        window_start: float = Query(..., ge=0, allow_inf_nan=False),
        window_end: float = Query(..., gt=0, allow_inf_nan=False),
    ):
        try:
            return live_store.recording_dates(monitor_id, window_start=window_start, window_end=window_end)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/v1/live/monitors/{monitor_id}/sessions/{session_id}")
    def live_recording_session(monitor_id: str, session_id: str):
        return live_store.recording_session(monitor_id, session_id)

    @app.post("/api/v1/live/monitors/{monitor_id}/sessions/{session_id}/product-listener/retry", status_code=202)
    def retry_live_product_listener(monitor_id: str, session_id: str):
        try:
            return live_store.request_product_listener_retry(monitor_id, session_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.delete("/api/v1/live/monitors/{monitor_id}/sessions/{session_id}")
    def delete_live_recording_session(monitor_id: str, session_id: str):
        try:
            return live_store.delete_session(
                monitor_id, session_id, settings.data_dir / "recordings" / "live"
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/live/monitors", status_code=201)
    def create_live_monitor(body: LiveMonitorRequest):
        if body.product_platform and body.product_platform.platform == "xingdongli":
            xingdongli.scope(body.product_platform.ip_id)
        return live_store.create_monitor(body.url, body.name, body.product_platform)

    @app.patch("/api/v1/live/monitors/{monitor_id}/product-platform")
    def update_room_product_platform(monitor_id: str, body: RoomPlatformRequest):
        if body.binding and body.binding.platform == "xingdongli":
            xingdongli.scope(body.binding.ip_id)
        return live_store.set_product_platform(monitor_id, body.binding)

    @app.patch("/api/v1/live/monitors/{monitor_id}")
    def change_live_monitor(monitor_id: str, body: LiveMonitorSettings):
        return live_store.update_settings(monitor_id, body)

    @app.post("/api/v1/live/monitors/{monitor_id}/recording")
    def control_live_recording(monitor_id: str, body: LiveRecordingAction):
        try:
            return live_store.request_recording(monitor_id, body.action)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.delete("/api/v1/live/monitors/{monitor_id}")
    def remove_live_monitor(monitor_id: str):
        try:
            return live_store.delete_monitor(monitor_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/live/segments/{segment_id}/import", status_code=202)
    def import_live_segment(segment_id: str):
        try:
            return live_store.import_segment(segment_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/live/segments/{segment_id}/open")
    def open_live_segment(segment_id: str, body: LiveClipOpen):
        try:
            return live_store.open_segment(
                segment_id, settings.data_dir / "recordings" / "live", reveal=body.reveal)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    from .live_monitoring.service import (
        AutoRoughcutConfigError,
        LiveProductClipBatchImportRequest,
        LiveProductClipImportRequest,
    )

    @app.post("/api/v1/live/product-clips/batch-import", status_code=202)
    def batch_import_live_product_clips(body: LiveProductClipBatchImportRequest):
        try:
            return live_store.batch_import_product_clips(
                body.clip_ids,
                auto_roughcut=body.auto_roughcut,
            )
        except AutoRoughcutConfigError as exc:
            raise HTTPException(400, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/v1/live/product-clips/{clip_id}/import", status_code=202)
    def import_live_product_clip(clip_id: str, body: LiveProductClipImportRequest | None = None):
        auto_roughcut = bool(body.auto_roughcut) if body is not None else False
        auto_finecut = bool(body.auto_finecut) if body is not None else False
        from .finecut.routes import AutoFinecutConfigError
        try:
            return live_store.import_product_clip(
                clip_id,
                auto_roughcut=auto_roughcut,
                auto_finecut=auto_finecut,
            )
        except (AutoRoughcutConfigError, AutoFinecutConfigError) as exc:
            raise HTTPException(400, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/live/product-clips/{clip_id}/open")
    def open_live_product_clip(clip_id: str, body: LiveClipOpen):
        try:
            return live_store.open_product_clip(
                clip_id, settings.data_dir / "recordings" / "live", reveal=body.reveal)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.delete("/api/v1/live/product-clips/{clip_id}")
    def delete_live_product_clip(clip_id: str):
        try:
            return live_store.delete_product_clip(
                clip_id, settings.data_dir / "recordings" / "live")
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/v1/live/product-periods/{period_id}/split-plan")
    def live_period_split_plan(period_id: str):
        return live_store.period_split_plan(period_id)

    @app.get("/api/v1/live/product-periods/{period_id}/thumbnail")
    def live_period_thumbnail(period_id: str, at: float = Query(ge=0, allow_inf_nan=False)):
        target = live_store.period_thumbnail_source(period_id, at)
        if target is None:
            raise HTTPException(409, "该位置尚未封存或录制文件不可用")
        path = Path(target["path"]).resolve()
        if not path.is_relative_to((settings.data_dir / "recordings" / "live").resolve()):
            raise HTTPException(409, "录制文件不在直播录制目录中")
        try:
            frame = thumbnails.frame(path, target["second"])
        except PreviewBusy:
            raise HTTPException(429, "画面预览繁忙，请稍后重试", headers={"Retry-After": "1"}) from None
        except (OSError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from None
        return Response(frame, media_type="image/jpeg")

    @app.post("/api/v1/live/product-periods/{period_id}/product-clips", status_code=202)
    def split_live_period(period_id: str, body: LivePeriodSplit):
        try:
            return live_store.request_period_product_clips(
                period_id, body.confirmed_missing_segment_ids, body.start, body.end
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/live/sessions/{session_id}/product-clips/merge", status_code=202)
    def merge_live_product_clips(session_id: str, body: LiveProductMerge):
        try:
            return live_store.request_merged_product_clip(
                session_id, body.period_ids, body.confirmed_missing_sources
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/v1/live/monitors/{monitor_id}/product-periods/search")
    def search_live_product_periods(
        monitor_id: str,
        keyword: str = Query(default="", max_length=200),
        days: int | None = Query(default=None, ge=1, le=3650),
        min_duration_seconds: int = Query(default=0, ge=0, le=86400),
        only_available: bool = False,
        sort: Literal["time_desc", "time_asc", "duration_desc"] = "time_desc",
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ):
        return live_store.search_product_periods(
            monitor_id,
            keyword=keyword,
            days=days,
            min_duration_seconds=min_duration_seconds,
            only_available=only_available,
            sort=sort,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/v1/live/monitors/{monitor_id}/cross-session-merges")
    def list_cross_session_merges(monitor_id: str):
        return live_store.list_cross_session_merges(monitor_id)

    @app.post("/api/v1/live/monitors/{monitor_id}/cross-session-merges", status_code=202)
    def create_cross_session_merge(monitor_id: str, body: LiveCrossSessionMerge):
        try:
            return live_store.request_cross_session_merge(
                monitor_id,
                body.period_ids,
                body.product_name,
                body.confirmed_missing_sources,
                settings.data_dir / "recordings" / "live",
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.delete("/api/v1/live/segments/{segment_id}")
    def delete_live_segment(segment_id: str):
        try:
            return live_store.delete_segment(
                segment_id, settings.data_dir / "recordings" / "live"
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/v1/assets/upload", status_code=202)
    async def upload_file(
        request: Request,
        filename: str = Query(min_length=1, max_length=255),
        purpose: Literal["project", "finecut"] = Query(default="project"),
    ):
        display_name = filename.replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(display_name).suffix.lower()
        if suffix not in _VIDEO_EXTENSIONS:
            raise ValueError("请选择支持的视频文件")
        folder = settings.data_dir / "recordings" / "imports"
        final = folder / (secrets.token_hex(16) + suffix)
        temporary = final.with_suffix(suffix + ".partial")
        size = 0
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with temporary.open("wb") as output:
                async for chunk in request.stream():
                    if chunk:
                        await asyncio.to_thread(output.write, chunk)
                        size += len(chunk)
            if not size:
                raise ValueError("所选视频为空文件")
            temporary.rename(final)
            payload = {"path": str(final), "display_name": display_name}
            if purpose == "finecut":
                payload["purpose"] = "finecut"
            return store.enqueue("import", payload)
        except BaseException as exc:
            for owned in (temporary, final):
                try:
                    owned.unlink(missing_ok=True)
                except OSError:
                    pass  # Cleanup failure must not hide the original write error.
            if isinstance(exc, OSError):
                raise HTTPException(503, f'视频导入写入失败：{folder}；请检查权限、磁盘空间或文件占用') from None
            raise

    @app.post("/api/v1/assets/import-local", status_code=202)
    def import_local_video(body: LocalVideoRequest):
        source = Path(body.path)
        suffix = source.suffix.lower()
        if not source.is_absolute() or suffix not in _VIDEO_EXTENSIONS:
            raise ValueError("请选择本机支持的视频文件")
        folder = settings.data_dir / "recordings" / "imports"
        final = folder / (secrets.token_hex(16) + suffix)
        temporary = final.with_suffix(suffix + ".partial")
        try:
            initial = source.stat()
            if not stat.S_ISREG(initial.st_mode) or not initial.st_size:
                raise ValueError("所选视频为空文件或无法读取")
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, temporary)
            current = source.stat()
            identity = (initial.st_dev, initial.st_ino, initial.st_size, initial.st_mtime_ns)
            if identity != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns):
                raise ValueError("视频仍在写入，请等待文件保存后再导入")
            temporary.rename(final)
            os.utime(final, ns=(initial.st_atime_ns, initial.st_mtime_ns))
            return store.enqueue("import", {"path": str(final), "display_name": source.name,
                                            "original_path": str(source), "original_file_id": identity[:2]})
        except BaseException as exc:
            for owned in (temporary, final):
                try:
                    owned.unlink(missing_ok=True)
                except OSError:
                    pass
            if isinstance(exc, OSError):
                raise HTTPException(409, "无法复制视频，请检查原件状态、权限和剩余空间") from None
            raise

    @app.get("/api/v1/assets")
    def assets(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return store.list("asset", limit, offset)

    @app.get("/api/v1/projects")
    def projects(page: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=100),
                 search: str = Query("", max_length=200),
                 status: Literal['all', 'pending', 'processing', 'paused', 'failed', 'attention', 'completed', 'cancelled'] = 'all',
                 sort: Literal['created', 'updated'] = 'created'):
        return project_list(store, page, page_size, search, status, sort)

    @app.get("/api/v1/projects/{asset_id}")
    def get_project(asset_id: str):
        detail = project_detail(store, asset_id)
        source_path = Path(detail["asset"]["path"])
        if source_path.is_file():
            detail["asset"].update(cached_stream_timing(source_path))
        return detail

    @app.patch("/api/v1/projects/{asset_id}")
    def update_project(asset_id: str, body: ProjectDraft):
        return save_draft(store, asset_id, body)

    @app.delete("/api/v1/projects/{asset_id}")
    def remove_project(asset_id: str):
        try:
            return delete_project(store, asset_id, settings.data_dir)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/v1/jobs-summary")
    def summary():
        return job_summary(store)

    @app.get("/api/v1/activity")
    def activity():
        return activity_snapshot(store)

    @app.get("/api/v1/activity/resources")
    def resources():
        return activity_resources(settings.data_dir)

    @app.get("/api/v1/assets/{asset_id}/media")
    def asset_media(asset_id: str):
        asset = Asset.model_validate(store.get("asset", asset_id))
        source = Path(asset.path)
        if not source.is_file():
            raise HTTPException(410, "源素材已移动或删除")
        return FileResponse(asset.path, headers=_MEDIA_CACHE_HEADERS)

    @app.get("/api/v1/assets/{asset_id}/thumbnail")
    def asset_thumbnail(asset_id: str):
        asset = Asset.model_validate(store.get("asset", asset_id))
        source = Path(asset.path)
        if not source.is_file():
            raise HTTPException(410, "源素材已移动或删除")
        cache_path = settings.data_dir / "previews" / "thumbnails" / f"{asset_id}.jpg"
        second = min(1.0, max(0.0, asset.duration_us / 1_000_000 * 0.1))
        try:
            cached = thumbnails.asset_thumbnail(source, cache_path, second=second)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from None
        return FileResponse(cached, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/v1/assets/{asset_id}/batches")
    def asset_batches(asset_id: str):
        asset = Asset.model_validate(store.get("asset", asset_id))
        return [b.model_dump() for b in make_batches([asset], flush=True)]

    @app.post("/api/v1/assets/{asset_id}/analyze", status_code=202)
    def analyze(asset_id: str, body: RoughcutRequest):
        asset = Asset.model_validate(store.get("asset", asset_id))
        if not body.product_name.strip():
            raise ValueError("请先填写商品名称")
        if not asset.has_audio:
            raise ValueError("素材没有音轨，无法进行 ASR 粗剪")
        override = None
        pid = (body.model_provider_id or "").strip()
        mid = (body.model_id or "").strip()
        if pid and mid:
            override = ModelBinding(provider_id=pid, model_id=mid)
        elif pid or mid:
            raise ValueError("临时切换粗剪模型时需同时指定服务商与模型 ID")
        config = resolve_cloud_config(store, text_role="roughcut", text_override=override)
        model_api_key(config)
        asr_api_key(config)
        if not config.oss_bucket or not config.oss_endpoint:
            raise ValueError("Qwen 语音识别需要 OSS 上传配置")
        with store.connection() as conn:
            active = conn.execute("SELECT 1 FROM jobs WHERE kind='analyze' AND json_extract(payload,'$.asset_id')=? "
                                  "AND state IN ('queued','running','pause_requested','paused','cancel_requested') LIMIT 1", (asset_id,)).fetchone()
        if active:
            raise HTTPException(409, "该素材已有粗剪任务，请先完成或取消原任务")
        save_draft(store, asset_id, ProjectDraft(**{field: getattr(body, field) for field in ProjectDraft.model_fields}))
        return store.enqueue("analyze", {"asset_id": asset_id, "config": config.model_dump(),
                             **body.model_dump(), "product_name": body.product_name.strip(),
                             "prompt_name": body.prompt_name.strip(),
                             "instructions": body.instructions.strip() or DEFAULT_INSTRUCTIONS,
                             "supplement": body.supplement.strip()})

    @app.get("/api/v1/jobs")
    def jobs(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
             before_created: float | None = Query(None, ge=0, allow_inf_nan=False),
             before_id: str | None = Query(None, min_length=1, max_length=200),
             scope: Literal['all', 'active', 'attention', 'live_clips'] = 'all',
             asset_id: str | None = Query(None, min_length=1, max_length=200)):
        if (before_created is None) != (before_id is None):
            raise HTTPException(422, "任务游标必须同时包含创建时间和任务 ID")
        if before_created is not None and offset:
            raise HTTPException(422, "任务游标不能与偏移量同时使用")
        return list_jobs_enriched(store, limit, offset, before_created, before_id, scope=scope, asset_id=asset_id)

    @app.get("/api/v1/jobs/{job_id}")
    def job(job_id: str):
        return store.job(job_id)

    @app.get("/api/v1/jobs/{job_id}/transcript")
    def job_transcript(job_id: str):
        task = store.job(job_id)
        if task["kind"] != "analyze":
            raise HTTPException(422, "该任务没有 ASR 转写")
        saved = store.cached(f"roughcut-transcript:{job_id}")
        if saved:
            return saved
        asset_id = task["payload"].get("asset_id")
        if task["state"] == "succeeded" and isinstance(asset_id, str) and asset_id:
            with store.connection() as conn:
                rows = conn.execute(
                    "SELECT body FROM objects WHERE kind='transcript' "
                    "AND json_extract(body,'$.segment.source_asset_id')=?",
                    (asset_id,),
                ).fetchall()
            sentences = sorted(
                (Transcript.model_validate(json.loads(row[0])["segment"]).model_dump() for row in rows),
                key=lambda item: (item["start_us"], item["end_us"]),
            )
            if sentences:
                return {"job_id": job_id, "source_asset_id": asset_id, "ready": True, "sentences": sentences}
        return {"job_id": job_id, "source_asset_id": asset_id, "ready": False, "sentences": []}

    @app.get("/api/v1/jobs/{job_id}/error-detail")
    def job_error_detail(job_id: str):
        return store.job_error_detail(job_id)

    @app.post("/api/v1/jobs/{job_id}/{action}")
    def control(job_id: str, action: Literal["pause", "resume", "cancel", "retry", "acknowledge_asr_uncertain"]):
        config = None
        if action in {"retry", "acknowledge_asr_uncertain"}:
            existing_job = store.job(job_id)
            if existing_job["kind"] == "analyze":
                config = resolve_cloud_config(store, text_role="roughcut").model_dump()
            elif existing_job["kind"] == "finecut":
                req_data = existing_job.get("payload", {}).get("request") or {}
                pid = str(req_data.get("provider_id") or "").strip()
                mid = str(req_data.get("model_id") or "").strip()
                override = ModelBinding(provider_id=pid, model_id=mid) if (pid and mid) else None
                try:
                    resolved = resolve_cloud_config(store, text_role="finecut", text_override=override)
                except ProviderError:
                    resolved = resolve_cloud_config(store, text_role="finecut")
                config = resolved.model_dump()
        updated = store.control(job_id, action, retry_config=config)
        if updated["kind"] == "live_product_clips" and updated["payload"].get("cross_merge_clip_id"):
            clip_id = updated["payload"]["cross_merge_clip_id"]
            if action == "cancel" and updated["state"] == "cancelled":
                live_store.fail_cross_session_merged_clip(clip_id, "任务已取消")
            elif action == "retry" and updated["state"] == "queued":
                with store.connection() as conn:
                    conn.execute("UPDATE live_cross_session_merged_clips SET status='processing',error='' WHERE id=?", (clip_id,))
        return updated

    @app.get("/api/v1/products")
    def products(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return store.list("product", limit, offset)

    @app.get("/api/v1/candidates")
    def candidates(product_id: str | None = None, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        data = store.list("candidate", limit=10000)
        if product_id:
            data = [c for c in data if c["product_id"] == product_id]
        return data[offset:offset + limit]

    @app.get("/api/v1/plans")
    def plans(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
        return store.list("plan", limit, offset)

    @app.delete("/api/v1/plans/{plan_id}")
    def remove_plan(plan_id: str):
        try:
            return delete_plan(store, plan_id, settings.data_dir)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    def plan_dependencies(plan: Plan):
        product = Product.model_validate(store.get("product", plan.product_id))
        assets = {c.source_asset_id: Asset.model_validate(store.get("asset", c.source_asset_id)) for c in plan.clips}
        candidates = {c.candidate_id: Candidate.model_validate(store.get("candidate", c.candidate_id)) for c in plan.clips}
        validate_plan(plan, product, candidates, assets)

    @app.patch("/api/v1/plans/{plan_id}")
    def change_plan(plan_id: str, body: Plan):
        if body.id != plan_id:
            raise ValueError("方案 ID 不一致")
        previous = store.get("plan", plan_id)
        if previous["revision"] != body.revision:
            raise HTTPException(409, "方案已被其他操作更新，请刷新后重试")
        body = prepare_plan_for_save(store, Plan.model_validate(previous), body)
        plan_dependencies(body)
        asset_ids = list({clip.source_asset_id for clip in body.clips})
        with store.connection() as conn:
            rows = conn.execute("SELECT body FROM objects WHERE kind='transcript' AND "
                                "json_extract(body,'$.segment.source_asset_id') IN (" +
                                ",".join("?" for _ in asset_ids) + ")", asset_ids).fetchall()
        transcripts = [Transcript.model_validate(json.loads(t[0])["segment"]) for t in rows]
        clips_changed = previous["clips"] != [c.model_dump() for c in body.clips]
        subtitles = remap_subtitles(body.clips, transcripts) if clips_changed else body.subtitles
        body = Plan.model_validate({**body.model_dump(), "status": "needs_review",
                                    "subtitles": [s.model_dump() for s in subtitles]})
        result = store.next_revision("plan", plan_id, body.model_dump(), expected_revision=body.revision)
        store.enqueue("preview", {"plan_id": plan_id, "revision": result["revision"], "format": "mp4"})
        return result

    @app.post("/api/v1/plans/{plan_id}/approve")
    def approve_plan(plan_id: str):
        plan = Plan.model_validate(store.get("plan", plan_id))
        plan_dependencies(plan)
        return store.next_revision("plan", plan_id, plan.model_copy(update={"status": "approved"}).model_dump(), expected_revision=plan.revision)

    @app.post("/api/v1/plans/{plan_id}/exports", status_code=202)
    def export(plan_id: str, body: ExportRequest):
        plan = Plan.model_validate(store.get("plan", plan_id))
        plan_dependencies(plan)
        if plan.status != "approved":
            raise ValueError("请先审核确认方案")
        return store.enqueue("export", {"plan_id": plan.id, "revision": plan.revision, "format": body.format})

    @app.post("/api/v1/plans/{plan_id}/jianying-drafts", status_code=202)
    def jianying_draft(plan_id: str, body: JianyingDraftRequest):
        plan = Plan.model_validate(store.get("plan", plan_id, body.revision))
        product = Product.model_validate(store.get("product", plan.product_id))
        assets = {clip.source_asset_id: Asset.model_validate(store.get("asset", clip.source_asset_id))
                  for clip in plan.clips}
        candidates = {clip.candidate_id: Candidate.model_validate(store.get("candidate", clip.candidate_id))
                      for clip in plan.clips}
        validate_plan(plan, product, candidates, assets)
        with store.connection() as conn:
            active = conn.execute("SELECT 1 FROM jobs WHERE kind='jianying' "
                                  "AND json_extract(payload,'$.plan_id')=? "
                                  "AND json_extract(payload,'$.revision')=? "
                                  "AND state IN ('queued','running','pause_requested','paused','cancel_requested') LIMIT 1",
                                  (plan_id, body.revision)).fetchone()
        if active:
            raise HTTPException(409, "该方案修订已有剪映草稿生成任务")
        payload = {"plan_id": plan_id, "revision": body.revision}
        if not body.cover_id:
            return store.enqueue("jianying", payload)
        cover = store.job(body.cover_id)
        asset_id = plan.clips[0].source_asset_id
        if (cover["kind"] != "cover" or cover["state"] != "succeeded"
                or cover["payload"].get("plan_id") != plan_id
                or cover["payload"].get("revision") != body.revision
                or cover["payload"].get("asset_id") != asset_id):
            raise HTTPException(422, "所选封面不属于当前方案修订")
        cover_path = Path(cover["result"]["path"]).resolve()
        covers_root = (settings.data_dir / "covers").resolve()
        if not cover_path.is_file() or not cover_path.is_relative_to(covers_root):
            raise HTTPException(410, "所选封面文件已移动或删除")
        reference_root = local_cover_reference_root(asset_id)
        reference_paths = [resolve_cover_reference(reference_root, image_id)
                           for image_id in dict.fromkeys(body.reference_ids)]
        used_reference = Path(cover["payload"]["reference_path"]).resolve()
        if (used_reference.parent == reference_root and used_reference.suffix in _REFERENCE_EXTENSIONS
                and used_reference.is_file() and used_reference not in reference_paths):
            reference_paths.append(used_reference)
        payload.update(asset_id=asset_id, cover_path=str(cover_path),
                       reference_paths=[str(path) for path in reference_paths])
        try:
            return store.enqueue("jianying", payload, required_files=(cover_path, *reference_paths))
        except FileNotFoundError:
            raise HTTPException(410, "封面或商品参考图已移动或删除，请重新打开封面弹窗") from None

    @app.post("/api/v1/assets/{asset_id}/covers", status_code=202)
    def generate_cover(asset_id: str, body: CoverGenerationRequest):
        from .ai.providers import ProviderError
        asset = Asset.model_validate(store.get("asset", asset_id))
        plan = Plan.model_validate(store.get("plan", body.plan_id, body.revision))
        if not plan.clips or any(clip.source_asset_id != asset_id for clip in plan.clips):
            raise HTTPException(422, "方案不属于当前视频项目")
        config = cloud_config()
        config.require_image_connection()
        image_api_key(config)
        reference_path = resolve_cover_reference(local_cover_reference_root(asset_id), body.reference_id)
        try:
            return store.enqueue("cover", {
                "asset_id": asset.id, "plan_id": plan.id, "revision": plan.revision,
                "reference_path": str(reference_path), "prompt": body.prompt.strip(),
                "config": config.model_dump(),
            }, required_files=(reference_path,))
        except FileNotFoundError:
            raise HTTPException(410, "参考图片已移动或删除，请重新获取或上传参考图") from None

    @app.get("/api/v1/exports")
    def exports():
        return store.list("export")

    @app.get("/api/v1/exports/{export_id}/media")
    def export_media(export_id: str):
        artifact = store.get("export", export_id)
        path = Path(artifact["video_path"]).resolve()
        if not any(path.is_relative_to(settings.data_dir / root) for root in ("exports", "previews")) or not path.is_file():
            raise HTTPException(410, "导出文件已移动或删除")
        return FileResponse(path, media_type="video/mp4", headers=_MEDIA_CACHE_HEADERS)

    @app.get("/api/v1/assets/{asset_id}/covers/{cover_id}/media")
    def generated_cover_media(asset_id: str, cover_id: str):
        job = store.job(cover_id)
        if job["kind"] != "cover" or job["state"] != "succeeded" or job["payload"].get("asset_id") != asset_id:
            raise HTTPException(404, "找不到封面")
        path = Path(job["result"]["path"]).resolve()
        root = (settings.data_dir / "covers" / asset_id).resolve()
        if not path.is_file() or not path.is_relative_to(root):
            raise HTTPException(410, "封面文件已移动或删除")
        return FileResponse(path, media_type=job["result"].get("content_type", "image/png"), headers=_MEDIA_CACHE_HEADERS)

    @app.get("/api/v1/assets/{asset_id}/covers/{cover_id}/original")
    def generated_cover_original(asset_id: str, cover_id: str):
        job = store.job(cover_id)
        if job["kind"] != "cover" or job["state"] != "succeeded" or job["payload"].get("asset_id") != asset_id:
            raise HTTPException(404, "找不到封面")
        original = job["result"].get("original_path")
        if not isinstance(original, str) or not original:
            raise HTTPException(410, "原图不可用，请重新生成封面")
        path = Path(original).resolve()
        root = (settings.data_dir / "covers" / asset_id).resolve()
        if not path.is_file() or not path.is_relative_to(root):
            raise HTTPException(410, "原图已移动或删除，请重新生成封面")
        return FileResponse(
            path,
            media_type=job["result"].get("original_content_type", "application/octet-stream"),
            headers=_MEDIA_CACHE_HEADERS,
        )

    def cloud_config():
        return resolve_cloud_config(store, text_role="roughcut")

    @app.get("/api/v1/settings/cover-prompts")
    def get_cover_prompts():
        return list_cover_prompts(store)

    @app.post("/api/v1/settings/cover-prompts", status_code=201)
    def add_cover_prompt(body: CoverPromptDraft):
        return change_cover_prompt(store, None, body)

    @app.put("/api/v1/settings/cover-prompts/{prompt_id}")
    def update_cover_prompt(prompt_id: str, body: CoverPromptDraft):
        return change_cover_prompt(store, prompt_id, body)

    @app.delete("/api/v1/settings/cover-prompts/{prompt_id}")
    def delete_cover_prompt(prompt_id: str):
        return change_cover_prompt(store, prompt_id, None)

    @app.get("/api/v1/settings/editing-prompts")
    def get_editing_prompts():
        return list_editing_prompts(store)

    @app.post("/api/v1/settings/editing-prompts", status_code=201)
    def add_editing_prompt(body: EditingPromptDraft):
        return change_editing_prompt(store, None, body)

    @app.put("/api/v1/settings/editing-prompts/{prompt_id}")
    def update_editing_prompt(prompt_id: str, body: EditingPromptDraft):
        return change_editing_prompt(store, prompt_id, body)

    @app.post("/api/v1/settings/editing-prompts/{prompt_id}/default")
    def mark_default_editing_prompt(prompt_id: str):
        return set_default_editing_prompt(store, prompt_id)

    @app.delete("/api/v1/settings/editing-prompts/{prompt_id}")
    def delete_editing_prompt(prompt_id: str):
        return change_editing_prompt(store, prompt_id, None)

    @app.get("/api/v1/settings/workspace-layout")
    def get_workspace_layout():
        return workspace_layout(store)

    @app.put("/api/v1/settings/workspace-layout")
    def set_workspace_layout(body: WorkspaceLayout):
        return save_workspace_layout(store, body)

    @app.get("/api/v1/settings/cloud")
    def get_cloud_config():
        values = {name: read_secret(name) for name in
                  ["llm_api_key", "image_generation_api_key", "asr_api_key", "oss_access_key_id", "oss_access_key_secret"]}
        try:
            values["douyin_cookie"] = store.get("config", "douyin_cookie")["value"]
        except KeyError:
            values["douyin_cookie"] = None
        return {"config": cloud_config().model_dump(),
                "secrets": {name: bool(value) for name, value in values.items()},
                "secret_previews": {name: secret_preview(value) for name, value in values.items()}}

    @app.post("/api/v1/settings/cloud/test-model")
    def test_cloud_model(body: ModelConnectionTestRequest):
        return check_model_connection(body)

    @app.post("/api/v1/settings/cloud/test-oss")
    def test_cloud_oss(body: OssConnectionTestRequest):
        return check_oss_connection(body)

    @app.get("/api/v1/settings/models")
    def get_model_hub():
        return serialize_model_hub(store)

    @app.post("/api/v1/settings/models/providers", status_code=201)
    def create_model_provider(body: ProviderUpsertRequest):
        return upsert_provider(store, body)

    @app.patch("/api/v1/settings/models/providers/{provider_id}")
    def update_model_provider(provider_id: str, body: ProviderUpsertRequest):
        return upsert_provider(store, body, provider_id=provider_id)

    @app.delete("/api/v1/settings/models/providers/{provider_id}")
    def remove_model_provider(provider_id: str):
        return delete_provider(store, provider_id)

    @app.post("/api/v1/settings/models/fetch-models")
    def fetch_models_from_provider(body: FetchProviderModelsRequest):
        return fetch_provider_models(store, body)

    @app.post("/api/v1/settings/models/test")
    def test_hub_model(body: ModelHubTestRequest):
        return test_hub_model_connection(store, body)

    @app.put("/api/v1/settings/models/assignments")
    def save_model_assignments(body: AssignmentsUpdateRequest):
        return update_assignments(store, body)

    @app.patch("/api/v1/settings/cloud/oss")
    def set_cloud_oss_config(body: OssConfigUpdate):
        current = cloud_config()
        updated = current.model_copy(update={
            "oss_endpoint": body.oss_endpoint.strip(),
            "oss_bucket": body.oss_bucket.strip(),
        })
        data = {"id": "cloud", "config": updated.model_dump()}
        try:
            store.next_revision("config", "cloud", data)
        except KeyError:
            store.put("config", data)
        return updated

    @app.patch("/api/v1/settings/cloud")
    def set_cloud_config(body: CloudConfig):
        data = {"id": "cloud", "config": body.model_dump()}
        try:
            store.next_revision("config", "cloud", data)
        except KeyError:
            store.put("config", data)
        return body

    @app.post("/api/v1/settings/secrets")
    def set_secret(body: SecretRequest):
        try:
            if body.name == "douyin_cookie":
                record = {"id": "douyin_cookie", "value": body.value}
                try:
                    store.next_revision("config", "douyin_cookie", record)
                except KeyError:
                    store.put("config", record)
            else:
                write_secret(body.name, body.value)
        except Exception:
            message = "应用设置保存失败，请检查本机数据目录权限" if body.name == "douyin_cookie" else \
                "系统凭据存储不可用，请检查 keyring 依赖"
            raise HTTPException(503, message) from None
        return {"saved": True, "preview": secret_preview(body.value)}

    @app.post("/api/v1/settings/secrets/{name}/reveal")
    def reveal_secret(name: str):
        allowed_fixed = {
            "llm_api_key",
            "image_generation_api_key",
            "asr_api_key",
            "oss_access_key_id",
            "oss_access_key_secret",
            "douyin_cookie",
        }
        if name not in allowed_fixed and not valid_model_secret_slot(name):
            raise HTTPException(422, "不支持的密钥名称")
        if name == "douyin_cookie":
            try:
                value = store.get("config", "douyin_cookie")["value"]
            except KeyError:
                value = None
        else:
            value = read_secret(name)
        if not value:
            raise HTTPException(404, "该密钥尚未配置")
        return {"value": value}

    from .finecut.routes import register as register_finecut
    register_finecut(app, settings, store, cloud_config)

    @app.get("/api/v1/publish/overview")
    def publish_overview():
        return publish_store.overview()

    @app.post("/api/v1/publish/accounts", status_code=201)
    def create_publish_account(body: PublishAccountRequest):
        return publish_store.create_account(body)

    @app.patch("/api/v1/publish/accounts/{account_id}")
    def update_publish_account(account_id: str, body: PublishAccountRequest):
        return publish_store.update_account(account_id, body)

    @app.delete("/api/v1/publish/accounts/{account_id}")
    def delete_publish_account(account_id: str):
        return publish_store.delete_account(account_id)

    @app.post("/api/v1/publish/folders", status_code=201)
    def create_publish_folder(body: PublishFolderRequest):
        return publish_store.create_folder(body)

    @app.patch("/api/v1/publish/folders/{folder_id}")
    def update_publish_folder(folder_id: str, body: PublishFolderRequest):
        return publish_store.update_folder(folder_id, body)

    @app.delete("/api/v1/publish/folders/{folder_id}")
    def delete_publish_folder(folder_id: str):
        return publish_store.delete_folder(folder_id)

    @app.patch("/api/v1/publish/videos/status")
    def update_publish_video_status(body: PublishVideoStatusRequest):
        return publish_store.set_video_status(body)

    @app.post("/api/v1/publish/videos/open")
    def open_publish_video(body: PublishVideoOpenRequest):
        try:
            return publish_store.open_video(body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    from .publish.service import PublishProductLinkRequest, PublishTitleSuggestionsRequest

    @app.post("/api/v1/publish/videos/title-suggestions")
    def generate_publish_title_suggestions(body: PublishTitleSuggestionsRequest):
        try:
            return publish_store.generate_title_suggestions(body.path, refresh=body.refresh)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.post("/api/v1/publish/videos/product-link")
    def resolve_publish_video_product_link(body: PublishProductLinkRequest):
        try:
            return publish_store.resolve_video_product_link(
                body.path,
                product_platform=app.state.product_platform,
                xingdongli=xingdongli,
                refresh=body.refresh,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/v1/events")
    async def events(request: Request):
        async def stream():
            loop = asyncio.get_running_loop()
            stop_event = asyncio.Event()
            with shutdown_lock:
                if shutdown_flag.is_set():
                    return
                shutdown_waiters.append((loop, stop_event))
            try:
                previous = None
                while not shutdown_flag.is_set() and not await request.is_disconnected():
                    if await asyncio.to_thread(store.is_shutting_down):
                        break
                    snapshot = await asyncio.to_thread(job_event_snapshot, store, previous)
                    changes = snapshot.changes_since(previous)
                    if changes is not None:
                        yield f"event: jobs\ndata: {json.dumps(changes, ensure_ascii=False)}\n\n"
                    else:
                        yield ": heartbeat\n\n"
                    if previous is not None and snapshot.revision != previous.revision:
                        yield "event: job-status-changed\ndata: {}\n\n"
                    previous = snapshot
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=2)
                        break
                    except TimeoutError:
                        continue
            finally:
                with shutdown_lock:
                    try:
                        shutdown_waiters.remove((loop, stop_event))
                    except ValueError:
                        pass
        return StreamingResponse(stream(), media_type="text/event-stream")

    if frontend_dir is not None:
        from .desktop_frontend import WorkbenchFiles
        app.mount('/', WorkbenchFiles(directory=frontend_dir, html=True), name='workbench')

    return app
