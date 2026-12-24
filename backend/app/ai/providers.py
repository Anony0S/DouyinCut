import hashlib
import http.client
import ipaddress
import json
import logging
import multiprocessing
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
from urllib.parse import urlparse
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from ..core.credentials import read_secret
from ..core.performance import current_performance
from ..core.domain import Model, Transcript
from ..media.processing import extract_audio, probe_stream_timing


TRANSCRIPT_GROUP_MAX_US = 8_000_000
TRANSCRIPT_COMMA_SPLIT_MIN_US = 3_500_000
ASR_CHUNK_CONCURRENCY = 2
ASR_CHUNK_MAX_CONCURRENCY = 16
ASR_EXTRACT_MAX_CONCURRENCY = 4

_PROVIDER_SECRET_RE = re.compile(r"^provider_api_key:[a-z0-9][a-z0-9_-]{1,47}$")
_LEGACY_MODEL_SECRET_SLOTS = frozenset({"llm_api_key", "image_generation_api_key", "asr_api_key"})


def is_loopback_hostname(hostname: str | None) -> bool:
    if not hostname:
        return False
    lowered = hostname.lower()
    if lowered == "localhost":
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def normalize_model_base_url(value: str, *, allow_empty: bool = True) -> str:
    value = value.strip()
    if not value:
        if allow_empty:
            return ""
        raise ValueError("请填写有效的模型 Base URL")
    value = value.rstrip("/")
    parsed = urlparse(value)
    is_https = parsed.scheme == "https"
    is_local_http = parsed.scheme == "http" and is_loopback_hostname(parsed.hostname)
    if (
        not (is_https or is_local_http)
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(c.isspace() for c in value)
    ):
        raise ValueError("模型 Base URL 必须是无用户名、密码或查询参数的 HTTPS 地址（本机反代允许 http://127.0.0.1 或 http://localhost）")
    if parsed.path.endswith(("/chat/completions", "/images/edits", "/images/generations", "/models")):
        raise ValueError("Base URL 不要包含具体模型接口路径")
    if parsed.path.endswith("/api/v1/services/aigc/multimodal-generation/generation"):
        raise ValueError("Base URL 不要包含语音识别接口路径")
    return value


def provider_secret_name(provider_id: str) -> str:
    cleaned = (provider_id or "").strip()
    slot = f"provider_api_key:{cleaned}"
    if not _PROVIDER_SECRET_RE.fullmatch(slot):
        raise ValueError(f"无效的模型服务商 ID：{provider_id}")
    return slot


def valid_model_secret_slot(slot: str) -> bool:
    return slot in _LEGACY_MODEL_SECRET_SLOTS or bool(_PROVIDER_SECRET_RE.fullmatch(slot))


class CloudConfig(Model):
    region: Literal["cn"] = "cn"
    # Empty fields mean unconfigured; saving one card must not require the others.
    base_url: str = Field(default="", max_length=500)
    planner_model: str = Field(default="", max_length=120)
    llm_api_key_slot: str = Field(default="llm_api_key", max_length=80)
    image_base_url: str = Field(default="", max_length=500)
    image_model: str = Field(default="", max_length=120)
    image_api_key_slot: str = Field(default="image_generation_api_key", max_length=80)
    image_timeout_seconds: int = Field(default=240, ge=30, le=900)
    asr_base_url: str = Field(default="", max_length=500)
    asr_model: str = Field(default="", max_length=100,
                           pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*)?$")
    asr_api_key_slot: str = Field(default="asr_api_key", max_length=80)
    oss_endpoint: str = Field(default="", max_length=300)
    oss_bucket: str = Field(default="", max_length=100)
    chat_timeout_seconds: int = Field(default=300, ge=30, le=900)
    asr_timeout_seconds: int = Field(default=300, ge=30, le=900)
    asr_concurrency: int = Field(default=ASR_CHUNK_CONCURRENCY, ge=1, le=ASR_CHUNK_MAX_CONCURRENCY)

    @field_validator("planner_model", "image_model", "asr_model", mode="before")
    @classmethod
    def normalize_model_id(cls, value):
        if not isinstance(value, str):
            return value
        value = value.strip()
        return value

    @field_validator("llm_api_key_slot", "image_api_key_slot", "asr_api_key_slot", mode="before")
    @classmethod
    def normalize_secret_slot(cls, value, info):
        defaults = {
            "llm_api_key_slot": "llm_api_key",
            "image_api_key_slot": "image_generation_api_key",
            "asr_api_key_slot": "asr_api_key",
        }
        if value is None or (isinstance(value, str) and not value.strip()):
            return defaults[info.field_name]
        if not isinstance(value, str):
            raise ValueError("无效的密钥槽位")
        cleaned = value.strip()
        if not valid_model_secret_slot(cleaned):
            raise ValueError(f"不支持的模型密钥槽位：{cleaned}")
        return cleaned

    @field_validator("base_url", "image_base_url", "asr_base_url")
    @classmethod
    def valid_base_url(cls, value):
        return normalize_model_base_url(value)

    def require_text_connection(self):
        if not self.base_url or not self.planner_model:
            raise ProviderError("请先在「云端设置 → 默认模型」中配置对话模型的 Base URL 和模型 ID")

    def require_asr_connection(self):
        if not self.asr_base_url or not self.asr_model:
            raise ProviderError("请先在「云端设置 → 默认模型」中配置语音识别模型的 Base URL 和模型 ID")

    def require_image_connection(self):
        if not self.image_base_url or not self.image_model:
            raise ProviderError("请先在「云端设置 → 默认模型」中配置封面生图模型的 Base URL 和模型 ID")

    @property
    def asr_url(self):
        return f"{self.asr_base_url}/api/v1/services/aigc/multimodal-generation/generation"

    @property
    def chat_url(self):
        return f"{self.base_url}/chat/completions"

    @property
    def image_edits_url(self):
        return f"{self.image_base_url}/images/edits"


def _is_loopback_base_url(url: str) -> bool:
    if not url:
        return False
    return is_loopback_hostname(urlparse(url).hostname)


def model_api_key(config):
    slot = getattr(config, "llm_api_key_slot", "llm_api_key") or "llm_api_key"
    key = read_secret(slot)
    if key:
        config.require_text_connection()
        return key
    if _is_loopback_base_url(getattr(config, "base_url", "")):
        config.require_text_connection()
        return ""
    raise ProviderError("请先为当前对话模型服务商配置 API Key")


def asr_api_key(config):
    slot = getattr(config, "asr_api_key_slot", "asr_api_key") or "asr_api_key"
    key = read_secret(slot)
    if key:
        config.require_asr_connection()
        return key
    if _is_loopback_base_url(getattr(config, "asr_base_url", "")):
        config.require_asr_connection()
        return ""
    raise ProviderError("请先为当前语音识别模型服务商配置 API Key")


def image_api_key(config):
    slot = getattr(config, "image_api_key_slot", "image_generation_api_key") or "image_generation_api_key"
    key = read_secret(slot)
    if key:
        config.require_image_connection()
        return key
    if _is_loopback_base_url(getattr(config, "image_base_url", "")):
        config.require_image_connection()
        return ""
    raise ProviderError("请先为当前封面生图模型服务商配置 API Key")


class ProviderError(RuntimeError):
    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.details = details


class ProviderHTTPError(ProviderError):
    def __init__(self, status_code: int, details: dict | None = None):
        self.status_code = status_code
        super().__init__(f"云端请求失败（HTTP {status_code}），请检查凭据、模型和服务区域", details)


class ExitInterrupted(RuntimeError):
    """A cloud operation stopped because this desktop session is explicitly exiting."""


_SHUTDOWN = threading.Event()


def begin_shutdown():
    """Let in-flight one-off cloud calls abort; background jobs use their worker checkpoint instead."""
    _SHUTDOWN.set()


def clear_shutdown():
    _SHUTDOWN.clear()


def _oss_error_reason(exc: BaseException) -> str:
    """Return a bounded exception class chain without raw error messages, URLs, or credentials."""
    names: list[str] = []
    cur: BaseException | None = exc
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen and len(names) < 3:
        seen.add(id(cur))
        name = type(cur).__name__
        if re.fullmatch(r"[A-Za-z0-9_]{1,80}", name) and (not names or names[-1] != name):
            names.append(name)
        nxt = getattr(cur, "exception", None)
        if not isinstance(nxt, BaseException):
            nxt = cur.__cause__ if isinstance(cur.__cause__, BaseException) else None
        cur = nxt
    return ": ".join(names) if names else "RequestError"


def _network_child(pipe, kind, args, kwargs):
    try:
        if kind in {"asr", "planner", "model_test"}:
            result = cloud_json(*args, **kwargs)
        elif kind == "image_generation":
            from .image_generation import request_image
            result = request_image(*args, **kwargs)
        elif kind == "oss_test":
            result = _test_oss_request(*args, **kwargs)
        else:
            result = _upload_audio_request(*args, **kwargs)
        pipe.send(("ok", result))
    except ProviderHTTPError as exc:
        pipe.send(("http", exc.status_code, exc.details))
    except ProviderError as exc:
        pipe.send(("provider", str(exc), exc.details))
    except BaseException as exc:
        if kind in {"upload", "oss_test"}:
            # Only expose bounded identifiers; exception text may contain signed URLs or credentials.
            code = getattr(exc, "code", None)
            status = getattr(exc, "status", None)
            details = {"stage": "oss_upload", "error_source": "transport",
                       "reason": _oss_error_reason(exc), "response_body": None}
            if isinstance(status, int) and 100 <= status <= 599:
                details["http_status"] = status
                details["error_source"] = "http_response"
            if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_]{1,80}", code):
                details["oss_error_code"] = code
            pipe.send(("provider", "OSS 上传请求失败", details))
        else:
            pipe.send(("error", type(exc).__name__, str(exc)))
    finally:
        pipe.close()


def interruptible_network_call(kind, args, *, store=None, operation_id=None, cache_key=None, checkpoint=None,
                               kwargs=None, deadline_seconds=None):
    """Run one network call in a child process so an exit can stop it without waiting.

    Background jobs pass the store so the reply is accepted inside the exit gate.
    One-off calls such as the settings model test pass neither and keep no replay state.
    """
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_network_child, args=(send, kind, args, kwargs or {}),
                              name=f"douyincut-cloud-{kind}")
    try:
        process.start()
    except BaseException as exc:
        if store:
            store.fail_cloud_operation(operation_id)
        receive.close()
        send.close()
        process.close()
        raise ProviderError("无法启动可中断的云端请求进程",
                            {"stage": "process_start", "reason": type(exc).__name__,
                             "response_body": None}) from None
    send.close()
    deadline = time.monotonic() + deadline_seconds if deadline_seconds else None
    try:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                if store:
                    store.fail_cloud_operation(operation_id)
                raise ProviderError(f"云端请求超时（{deadline_seconds} 秒）",
                                    {"stage": "process_timeout", "reason": "TimeoutError",
                                     "timeout_seconds": deadline_seconds, "response_body": None})
            if receive.poll(0.05):
                try:
                    message = receive.recv()
                except EOFError:
                    process.join(2)
                    if store:
                        store.fail_cloud_operation(operation_id)
                    raise ProviderError("云端请求进程未返回结果",
                                        {"stage": "process_exit", "reason": f"exit code: {process.exitcode}",
                                         "response_body": None}) from None
                process.join(2)
                if message[0] == "ok":
                    body = None
                    if kind == "asr":
                        body = {"status": "response_received", "response": cached_audio_response(message[1], args[3])}
                    elif kind == "planner" and cache_key:
                        body = {"status": "response_received", "response": cached_audio_response(message[1], args[3])}
                    elif kind == "upload":
                        config, object_id = args[1], args[2]
                        body = {"status": "succeeded", "object_id": object_id,
                                "endpoint": config.oss_endpoint, "bucket": config.oss_bucket}
                    if store and not store.complete_cloud_operation(operation_id, cache_key, body):
                        raise ExitInterrupted("云端响应未被采用：会话正在退出，或任务已由新的执行接管")
                    return message[1]
                if store:
                    store.fail_cloud_operation(operation_id)
                if message[0] == "http":
                    raise ProviderHTTPError(message[1], message[2])
                if message[0] == "provider":
                    raise ProviderError(message[1], message[2])
                raise ProviderError(f"云端子进程失败（{message[1]}）")
            if checkpoint is None and _SHUTDOWN.is_set():
                process.terminate()
                process.join(2)
                raise ExitInterrupted("桌面会话正在退出，已中断本次网络请求")
            if checkpoint:
                try:
                    checkpoint()
                except BaseException:
                    if process.is_alive():
                        process.terminate()
                    process.join(2)
                    if process.is_alive():
                        process.kill()
                        process.join(2)
                    if store:
                        store.fail_cloud_operation(operation_id)
                    raise
            if not process.is_alive():
                if store:
                    store.fail_cloud_operation(operation_id)
                raise ProviderError("云端请求进程提前退出",
                                    {"stage": "process_exit", "reason": f"exit code: {process.exitcode}",
                                     "response_body": None})
    finally:
        receive.close()
        if process.is_alive():
            process.terminate()
            process.join(2)
        if process.is_alive():
            process.kill()
            process.join(2)
        process.close()


def redact_cloud_text(value: str, api_key: str | None = None) -> str:
    if api_key:
        value = value.replace(api_key, "[已隐藏密钥]")
    value = re.sub(r'https?://[^\s<>"\']+', lambda match:
                   match[0].split("?", 1)[0] + "?[已隐藏查询参数]" if "?" in match[0] else match[0], value)
    value = re.sub(r'(?i)\bBearer\s+[^\s"\'<>]+', 'Bearer [已隐藏密钥]', value)
    value = re.sub(r'\b(?:sk-[A-Za-z0-9_-]{8,}|LTAI[A-Za-z0-9]{8,})\b', '[已隐藏密钥]', value)
    value = re.sub(r'(?i)(["\']?(?:api[_-]?key|access[_-]?key[_-]?(?:id|secret)|'
                   r'authorization|signature)["\']?\s*[:=]\s*)["\']?[^\s,"\'<>}]+["\']?',
                   r'\1"[已隐藏密钥]"', value)
    return value


def cloud_error_details(url, payload, stage, *, api_key=None, status=None, body=None,
                        request_id=None, content_type=None, reason=None,
                        request_method=None, request_headers=None, request_body=None):
    detail = {
        "error_source": "response_validation" if stage == "response_validation" else
                        "http_response" if stage in {"http_error", "json_decode"} else "transport",
        "stage": stage, "endpoint": redact_cloud_text(url),
        "model": payload.get("model") if isinstance(payload, dict) else None,
        "http_status": status, "request_id": request_id, "content_type": content_type,
        "reason": redact_cloud_text(reason, api_key) if reason else None,
        "response_body": redact_cloud_text(body, api_key) if body is not None else None,
    }
    if request_method:
        detail["request_method"] = request_method
    if request_headers:
        detail["request_headers"] = request_headers
    if request_body is not None:
        detail["request_body"] = request_body
    return detail


def parsed_response_details(response, url, model, api_key):
    output = response.get("output") if isinstance(response, dict) else None
    request_id = response.get("request_id") if isinstance(response, dict) else None
    if not request_id and isinstance(output, dict):
        request_id = output.get("request_id")
    return cloud_error_details(url, {"model": model}, "response_validation", api_key=api_key,
                               status=200, request_id=request_id, content_type="application/json",
                               body=json.dumps(response, ensure_ascii=False, indent=2))


def cached_audio_response(value, api_key):
    """Redact values before JSON serialization so transcript quoting stays valid."""
    if isinstance(value, dict):
        private = {"authorization", "apikey", "accesskeyid", "accesskeysecret", "signature"}
        return {name: "[已隐藏密钥]" if re.sub(r"[_-]", "", name).lower() in private
                else cached_audio_response(item, api_key) for name, item in value.items()}
    if isinstance(value, list):
        return [cached_audio_response(item, api_key) for item in value]
    return redact_cloud_text(value, api_key) if isinstance(value, str) else value


def sanitized_request_payload(value, api_key, path=()):
    """Redact request secrets while preserving the ASR input_audio URL for diagnosis."""
    if isinstance(value, dict):
        return {name: (item if path and path[-1] == "input_audio" and name == "data"
                       else sanitized_request_payload(item, api_key, path + (name,)))
                for name, item in value.items()}
    if isinstance(value, list):
        return [sanitized_request_payload(item, api_key, path) for item in value]
    return redact_cloud_text(value, api_key) if isinstance(value, str) else value


# These responses explicitly reject the request; timeouts and server errors remain uncertain.
ASR_REJECTED_HTTP_STATUSES = {400, 401, 403, 404, 405, 413, 415, 422, 429}


def cloud_json(method: str, url: str, payload=None, api_key: str | None = None,
               sse: bool | None = None, *, timeout_seconds: int = 90,
               operation: str | None = None):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if sse is not None:
        headers["X-DashScope-SSE"] = "enable" if sse else "disable"
    request = urllib.request.Request(url, data=json.dumps(payload).encode() if payload is not None else None,
                                     headers=headers, method=method)
    started = time.monotonic()
    image_count = sum(1 for message in payload.get("messages", [])
                      if isinstance(message.get("content"), list)
                      for item in message["content"] if isinstance(item, dict)
                      and item.get("type") == "image_url") if isinstance(payload, dict) else 0

    def diagnostic(stage, **kwargs):
        safe_headers = {name: "[已隐藏密钥]" if name.lower() == "authorization" else value
                        for name, value in headers.items()}
        safe_body = None
        if operation == "asr" and payload is not None:
            safe_body = json.dumps(sanitized_request_payload(payload, api_key),
                                   ensure_ascii=False, indent=2)
        detail = cloud_error_details(url, payload, stage, api_key=api_key,
                                     request_method=method, request_headers=safe_headers,
                                     request_body=safe_body, **kwargs)
        detail.update(operation=operation, timeout_seconds=timeout_seconds,
                      elapsed_seconds=round(time.monotonic() - started, 2),
                      request_bytes=len(request.data or b""), image_count=image_count)
        return detail
    raw = None
    status, response_headers = None, {}
    try:
        if api_key:
            # Do not forward a credential to a redirected endpoint.
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None
            response = urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout_seconds)
        else:
            response = urllib.request.urlopen(request, timeout=timeout_seconds)
        with response:
            status = getattr(response, "status", 200)
            response_headers = getattr(response, "headers", {})
            raw = response.read()
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            details = diagnostic("json_decode", status=status,
                                         body=raw.decode("utf-8", errors="replace"),
                                         request_id=response_headers.get("X-Request-Id"),
                                         content_type=response_headers.get("Content-Type"), reason=str(exc))
            raise ProviderError("云端响应不是有效 JSON，悬停错误图标查看完整返回内容", details) from None
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except http.client.IncompleteRead as read_error:
            body = read_error.partial.decode("utf-8", errors="replace")
        except (OSError, AttributeError):
            body = None
        details = diagnostic("http_error", status=exc.code,
                                     body=body, request_id=exc.headers.get("X-Request-Id") if exc.headers else None,
                                     content_type=exc.headers.get("Content-Type") if exc.headers else None)
        raise ProviderHTTPError(exc.code, details) from None
    except http.client.IncompleteRead as exc:
        details = diagnostic("incomplete_response",
                                     status=status, body=exc.partial.decode("utf-8", errors="replace"),
                                     request_id=response_headers.get("X-Request-Id"),
                                     content_type=response_headers.get("Content-Type"), reason=str(exc))
        raise ProviderError("云端响应传输中断，悬停错误图标查看已收到的内容", details) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        timeout = isinstance(reason, TimeoutError)
        disconnected = isinstance(reason, http.client.RemoteDisconnected)
        details = diagnostic("remote_disconnected" if disconnected else
                             "timeout" if timeout else "connection_error", status=status,
                                     content_type=response_headers.get("Content-Type"),
                                     reason=f"{type(reason).__name__}: {reason}")
        details["exception_type"] = type(reason).__name__
        message = ("对端在返回 HTTP 响应前断开连接" if disconnected else
                   f"云端连接超时（{timeout_seconds} 秒）" if timeout else "云端连接失败")
        raise ProviderError(message + "，悬停错误图标查看详情", details) from None


def required_secret(name: str):
    value = read_secret(name)
    if not value:
        raise ProviderError(f"尚未配置 {name}")
    return value


def _test_oss_request(config: CloudConfig, object_id: str, access_key_id: str, access_key_secret: str):
    import oss2
    bucket = oss2.Bucket(oss2.Auth(access_key_id, access_key_secret), config.oss_endpoint, config.oss_bucket,
                         connect_timeout=10)
    bucket.put_object(f"douyincut/audio/test-{object_id}.txt", b"DouyinCut OSS test")
    return True


OSS_UPLOAD_CONNECT_TIMEOUT = 30
OSS_UPLOAD_RETRY_DELAYS = (0.6, 1.5, 3.0)
_OSS_RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


def _is_retryable_oss_error(exc: BaseException, oss2_mod) -> bool:
    if isinstance(exc, oss2_mod.exceptions.RequestError):
        return True
    if isinstance(exc, oss2_mod.exceptions.ServerError):
        return getattr(exc, "status", None) in _OSS_RETRYABLE_STATUSES
    return False


def _upload_audio_request(audio: Path, config: CloudConfig, object_id: str, access_key_id: str,
                         access_key_secret: str) -> str:
    import oss2
    auth = oss2.Auth(access_key_id, access_key_secret)
    key = f"douyincut/audio/{object_id}.wav"
    total_attempts = len(OSS_UPLOAD_RETRY_DELAYS) + 1
    for attempt in range(total_attempts):
        # Fresh session per attempt so a dropped/corrupted TLS socket is never reused on retry.
        oss_session = oss2.Session()
        try:
            bucket = oss2.Bucket(
                auth,
                config.oss_endpoint,
                config.oss_bucket,
                session=oss_session,
                connect_timeout=OSS_UPLOAD_CONNECT_TIMEOUT,
            )
            bucket.put_object_from_file(key, str(audio))
            return bucket.sign_url("GET", key, 24 * 3600)
        except Exception as exc:
            if attempt + 1 < total_attempts and _is_retryable_oss_error(exc, oss2):
                time.sleep(OSS_UPLOAD_RETRY_DELAYS[attempt])
                continue
            raise
        finally:
            try:
                oss_session.session.close()
            except Exception:
                pass
    raise RuntimeError("OSS upload loop exited unexpectedly")


def _signed_audio_url(config: CloudConfig, object_id: str, access_key_id: str, access_key_secret: str) -> str:
    import oss2
    auth = oss2.Auth(access_key_id, access_key_secret)
    bucket = oss2.Bucket(auth, config.oss_endpoint, config.oss_bucket)
    return bucket.sign_url("GET", f"douyincut/audio/{object_id}.wav", 24 * 3600)


def upload_audio(audio: Path, config: CloudConfig, object_id: str, *, operation=None) -> str:
    if not config.oss_endpoint or not config.oss_bucket:
        raise ProviderError("Qwen 语音识别需要 OSS 音频地址，请先配置 OSS")
    endpoint = urlparse(config.oss_endpoint)
    if endpoint.scheme != "https" or not endpoint.hostname or not endpoint.hostname.endswith(".aliyuncs.com") or endpoint.username or endpoint.password:
        raise ProviderError("OSS endpoint 必须是阿里云 HTTPS 地址")
    access_key_id = required_secret("oss_access_key_id")
    access_key_secret = required_secret("oss_access_key_secret")
    try:
        # Overwrite deterministic keys so a previous empty/corrupt upload cannot
        # be reused after local extraction has been fixed.
        if operation is None:
            return _upload_audio_request(audio, config, object_id, access_key_id, access_key_secret)
        store, job_id, checkpoint = operation
        upload_cache_key = f"oss-upload:{config.oss_endpoint}:{config.oss_bucket}:{object_id}"
        uploaded = store.cached(upload_cache_key)
        if (uploaded and uploaded.get("status") == "succeeded" and uploaded.get("object_id") == object_id
                and uploaded.get("endpoint") == config.oss_endpoint and uploaded.get("bucket") == config.oss_bucket):
            return _signed_audio_url(config, object_id, access_key_id, access_key_secret)
        operation_id = store.begin_cloud_operation(job_id, "oss_upload", config.model_dump())
        return interruptible_network_call("upload", (audio, config, object_id, access_key_id, access_key_secret),
                                            store=store, operation_id=operation_id, cache_key=upload_cache_key,
                                            checkpoint=checkpoint, deadline_seconds=300)
    except ImportError:
        raise ProviderError("尚未安装 OSS 客户端依赖") from None
    except ExitInterrupted:
        raise
    except ProviderError as exc:
        raise ProviderError("OSS 上传失败，请检查任务错误详情", exc.details) from None
    except Exception as exc:
        raise ProviderError("OSS 上传失败，请检查任务错误详情",
                            {"stage": "oss_upload", "reason": type(exc).__name__,
                             "response_body": None}) from None


ASR_CHUNK_US = 120_000_000
ASR_MIN_CHUNK_US = 1_000_000
ASR_WORD_FALLBACK_DURATION_MS = 200
ASR_WORD_TAIL_SNAP_MAX_MS = 1000

logger = logging.getLogger(__name__)


class _ChunkAborted(Exception):
    """Internal signal to stop unstarted ASR chunks after another chunk aborts."""


def _is_control_interrupt(exc: BaseException) -> bool:
    if isinstance(exc, (ExitInterrupted, KeyboardInterrupt, SystemExit)):
        return True
    return any(cls.__name__ in {"Paused", "Cancelled"} for cls in type(exc).__mro__)


def _select_primary_error(errors: list[tuple[int, BaseException]]) -> BaseException:
    ordered = sorted(errors, key=lambda item: item[0])
    for _, exc in ordered:
        if _is_control_interrupt(exc):
            return exc
    return ordered[0][1]


def _acquire_semaphore(semaphore: threading.Semaphore | None, abort_event: threading.Event, check_interrupt) -> bool:
    if semaphore is None:
        return False
    while not semaphore.acquire(timeout=0.05):
        if abort_event.is_set():
            raise _ChunkAborted()
        check_interrupt()
    if abort_event.is_set():
        semaphore.release()
        raise _ChunkAborted()
    return True


def qwen_audio_payload(model: str, audio_url: str) -> dict:
    """Build the native Qwen Audio request exactly as documented by Bailian."""
    return {
        "model": model,
        "input": {
            "messages": [{
                "role": "user",
                "content": [{
                    "type": "input_audio",
                    "input_audio": {"data": audio_url},
                }],
            }],
        },
        "parameters": {"format": "wav", "sample_rate": "16000"},
    }


def audio_payload(response) -> dict:
    if isinstance(response, dict):
        # Native responses can repeat the same result at the root and under output.
        # Choose one representation, never concatenate both.
        output = response.get("output")
        for payload in (output, response):
            if isinstance(payload, dict) and any(
                    name in payload for name in ("sentence", "sentences", "text", "choices")):
                return payload
    raise ProviderError("Qwen 语音模型返回格式无效，未找到转写文本；请检查模型与多模态接口支持")


def audio_sentences(payload) -> list[dict]:
    value = payload.get("sentences", payload.get("sentence"))
    if value is None:
        return []
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(
            isinstance(item, dict) and isinstance(item.get("text"), str) for item in value):
        raise ProviderError("Qwen 语音模型返回的句子格式无效")
    if any(item.get("sentence_end", True) is not True for item in value):
        raise ProviderError("Qwen 语音模型返回了未完成的句子，未保存为完整转写")
    return value


def audio_text(response) -> str:
    """Accept native ASR sentence/text results and chat-compatible content."""
    payload = audio_payload(response)
    sentences = audio_sentences(payload)
    if isinstance(payload.get("text"), str):
        return payload["text"].strip()
    if sentences:
        return "\n".join(item["text"] for item in sentences).strip()
    try:
        message = payload["choices"][0]["message"]
        content = message["content"]
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list) and content and all(
                isinstance(item, dict) and isinstance(item.get("text"), str) for item in content):
            return "\n".join(item["text"] for item in content).strip()
    except (KeyError, IndexError, TypeError):
        pass
    raise ProviderError("Qwen 语音模型返回格式无效，未找到转写文本；请检查模型与多模态接口支持")


def aggregate_transcript(segment: Transcript) -> bool:
    """A paragraph-level ASR timestamp cannot locate individual sentences inside it."""
    duration = segment.end_us - segment.start_us
    stops = len(re.findall(r"[。！？!?]", segment.text))
    return duration > 45_000_000 or (duration > 20_000_000 and (stops > 1 or len(segment.text) > 120))


def _distribute_word_span(texts: list[str], start_ms: int, end_ms: int) -> list[tuple[int, int, str]]:
    gap = end_ms - start_ms
    if len(texts) == 1 or gap < len(texts):
        return [(start_ms, end_ms, "".join(texts))]
    weights = [max(1, len(text.strip())) for text in texts]
    total_weight = sum(weights)
    extra = gap - len(texts)
    allocated = [1 + (extra * weight) // total_weight for weight in weights]
    remainder = gap - sum(allocated)
    for idx in range(remainder):
        allocated[idx % len(allocated)] += 1
    spans: list[tuple[int, int, str]] = []
    cursor = start_ms
    for text, duration in zip(texts, allocated):
        spans.append((cursor, cursor + duration, text))
        cursor += duration
    return spans


def _select_monotonic_anchors(candidates: list[tuple[int, int, int]]) -> list[int]:
    """Return candidate indices forming the longest non-overlapping monotonic word chain."""
    if not candidates:
        return []
    coords = sorted({value for _, cb, ce in candidates for value in (cb, ce)})
    rank = {value: index for index, value in enumerate(coords, start=1)}
    size = len(coords)
    tree: list[tuple[int, int, int]] = [(0, -1, -1)] * (size + 1)
    prev_pos = [-1] * len(candidates)
    best_overall = (0, -1, -1)

    for pos, (_, cb, ce) in enumerate(candidates):
        best_key = (0, -1, -1)
        idx = rank[cb]
        while idx > 0:
            if tree[idx] > best_key:
                best_key = tree[idx]
            idx -= idx & -idx

        cur_key = (best_key[0] + 1, ce, pos)
        prev_pos[pos] = best_key[2]
        if cur_key > best_overall:
            best_overall = cur_key

        idx = rank[ce]
        while idx <= size:
            if cur_key > tree[idx]:
                tree[idx] = cur_key
            idx += idx & -idx

    chosen: list[int] = []
    pos = best_overall[2]
    while pos != -1:
        chosen.append(pos)
        pos = prev_pos[pos]
    chosen.reverse()
    return chosen


def _normalize_word_tokens(raw_tokens: list[tuple[int, int, str]], chunk_end_ms: int,
                           *, asset_id: str, start_us: int) -> list[tuple[int, int, str]]:
    if chunk_end_ms <= 0:
        raise ProviderError("ASR 音频段时长无效")

    # Fast path: keep completely clean, monotonic, in-range word timings untouched.
    clean = True
    prev_end = 0
    for begin, end, _ in raw_tokens:
        if not (0 <= begin < end <= chunk_end_ms) or begin < prev_end:
            clean = False
            break
        prev_end = end
    if clean:
        return raw_tokens

    candidates: list[tuple[int, int, int]] = []
    for index, (begin, end, _) in enumerate(raw_tokens):
        if begin < end:
            clamped_begin = max(0, min(begin, chunk_end_ms))
            clamped_end = max(0, min(end, chunk_end_ms))
            if clamped_begin < clamped_end:
                candidates.append((index, clamped_begin, clamped_end))

    chosen_positions = _select_monotonic_anchors(candidates)
    if not chosen_positions:
        raise ProviderError(
            f"ASR 词级时间戳全部无效或超出音频段范围（段长 {chunk_end_ms} ms，共 {len(raw_tokens)} 个词）"
        )

    anchors = [candidates[pos] for pos in chosen_positions]
    tokens: list[tuple[int, int, str]] = []
    repaired_words = len(raw_tokens) - len(anchors)
    clamped_anchors = sum(
        1 for orig_idx, cb, ce in anchors
        if cb != raw_tokens[orig_idx][0] or ce != raw_tokens[orig_idx][1]
    )

    # 1. Leading outliers before the first anchor.
    first_idx, first_begin, first_end = anchors[0]
    first_text = raw_tokens[first_idx][2]
    if first_idx > 0:
        leading_texts = [raw_tokens[i][2] for i in range(first_idx)]
        if first_begin > 0:
            raw_lead_begin = raw_tokens[0][0]
            lead_limit = max(5000, len(leading_texts) * 1000)
            if 0 <= raw_lead_begin < first_begin and first_begin - raw_lead_begin <= lead_limit:
                lead_start = raw_lead_begin
            else:
                lead_start = max(0, first_begin - len(leading_texts) * ASR_WORD_FALLBACK_DURATION_MS)
            tokens.extend(_distribute_word_span(leading_texts, lead_start, first_begin))
            tokens.append((first_begin, first_end, first_text))
        else:
            tokens.append((first_begin, first_end, "".join(leading_texts) + first_text))
    else:
        tokens.append((first_begin, first_end, first_text))

    # 2. Anchors and any anomalous outlier runs between consecutive anchors.
    for (prev_idx, _, prev_anchor_end), (cur_idx, cur_begin, cur_end) in zip(anchors, anchors[1:]):
        if cur_idx > prev_idx + 1:
            mid_texts = [raw_tokens[i][2] for i in range(prev_idx + 1, cur_idx)]
            if cur_begin > prev_anchor_end:
                tokens.extend(_distribute_word_span(mid_texts, prev_anchor_end, cur_begin))
            else:
                pb, pe, pt = tokens[-1]
                tokens[-1] = (pb, pe, pt + "".join(mid_texts))
        tokens.append((cur_begin, cur_end, raw_tokens[cur_idx][2]))

    # 3. Trailing outliers after the last anchor.
    last_idx, _, last_anchor_end = anchors[-1]
    if last_idx + 1 < len(raw_tokens):
        tail_texts = [raw_tokens[i][2] for i in range(last_idx + 1, len(raw_tokens))]
        if last_anchor_end < chunk_end_ms:
            last_raw_end = raw_tokens[-1][1]
            remaining_ms = chunk_end_ms - last_anchor_end
            snap_limit = max(ASR_WORD_TAIL_SNAP_MAX_MS, len(tail_texts) * 500)
            if last_anchor_end < last_raw_end <= chunk_end_ms:
                tail_end = last_raw_end
            elif last_raw_end > chunk_end_ms and remaining_ms <= snap_limit:
                tail_end = chunk_end_ms
            else:
                tail_end = min(chunk_end_ms, last_anchor_end + len(tail_texts) * ASR_WORD_FALLBACK_DURATION_MS)
            tokens.extend(_distribute_word_span(tail_texts, last_anchor_end, tail_end))
        else:
            pb, pe, pt = tokens[-1]
            tokens[-1] = (pb, pe, pt + "".join(tail_texts))

    logger.warning(
        "已自动修正 ASR 词级时间戳异常：asset=%s start_ms=%d chunk_ms=%d total_words=%d repaired=%d clamped=%d",
        asset_id, start_us // 1000, chunk_end_ms, len(raw_tokens), repaired_words, clamped_anchors,
    )
    return tokens


def _resolve_sentence_overlaps(ordered: list[Transcript]) -> list[Transcript]:
    """Ensure sorted sentence segments are strictly monotonic and non-overlapping."""
    if len(ordered) <= 1:
        return ordered
    resolved: list[Transcript] = [ordered[0]]
    adjusted = 0
    for segment in ordered[1:]:
        prev = resolved[-1]
        if segment.start_us >= prev.end_us:
            resolved.append(segment)
            continue
        adjusted += 1
        if prev.end_us < segment.end_us:
            resolved.append(segment.model_copy(update={"start_us": prev.end_us}))
        elif prev.start_us < segment.start_us:
            resolved[-1] = prev.model_copy(update={"end_us": segment.start_us})
            resolved.append(segment)
        else:
            merged_text = prev.text + segment.text
            if len(merged_text) <= 5000:
                resolved[-1] = prev.model_copy(update={"text": merged_text})
    if adjusted:
        logger.warning("已自动修正 %d 处 ASR 句级时间重叠（asset=%s）", adjusted, ordered[0].source_asset_id)
    return resolved


def word_timed_sentences(sentence, asset_id, start_us, end_us):
    words = sentence.get("words")
    if not words:
        return None
    if not isinstance(words, list):
        raise ProviderError("ASR 词级时间戳格式无效")
    chunk_end_ms = (end_us - start_us) // 1000
    raw_tokens: list[tuple[int, int, str]] = []
    for word in words:
        if not isinstance(word, dict):
            raise ProviderError("ASR 词级时间戳格式无效")
        begin, end = word.get("begin_time"), word.get("end_time")
        text, punctuation = word.get("text"), word.get("punctuation", "")
        if (type(begin) is not int or type(end) is not int
                or not isinstance(text, str) or not isinstance(punctuation, str)):
            raise ProviderError("ASR 词级时间戳格式无效")
        if word.get("fixed", True) is not True:
            raise ProviderError("ASR 返回未完成的词级结果")
        if text.strip():
            word_text = text + (punctuation if not text.endswith(punctuation) else "")
            raw_tokens.append((begin, end, word_text))
    # Never replace a full paragraph with an incomplete words list.
    normalize = lambda value: re.sub(r"[\W_]", "", value, flags=re.UNICODE).casefold()
    if not raw_tokens or normalize("".join(t[2] for t in raw_tokens)) != normalize(sentence["text"]):
        raise ProviderError("ASR 词级结果与完整转写不一致，无法精确拆分口播")
    tokens = _normalize_word_tokens(raw_tokens, chunk_end_ms, asset_id=asset_id, start_us=start_us)
    result, group = [], []

    def flush():
        if group:
            result.append(Transcript(source_asset_id=asset_id, start_us=start_us + group[0][0] * 1000,
                                     end_us=start_us + group[-1][1] * 1000,
                                     text="".join(t[2] for t in group).strip(), timing="sentence"))
            group.clear()

    for token in tokens:
        if group and token[0] - group[-1][1] >= 600:
            flush()
        if group and (token[1] - group[0][0]) * 1000 > TRANSCRIPT_GROUP_MAX_US:
            flush()
        group.append(token)
        if re.search(r"[。！？!?；;.]$", token[2].strip()):
            flush()
        elif ((token[1] - group[0][0]) * 1000 >= TRANSCRIPT_COMMA_SPLIT_MIN_US
              and re.search(r"[，,、：:]$", token[2].strip())):
            flush()
    flush()
    return result


def audio_segments(response, asset_id: str, start_us: int, end_us: int) -> list[Transcript]:
    payload = audio_payload(response)
    sentences = audio_sentences(payload)
    timed = []
    all_timed = bool(sentences)
    for sentence in sentences:
        text = sentence["text"].strip()
        precise = word_timed_sentences(sentence, asset_id, start_us, end_us)
        if precise is not None:
            timed.extend(precise)
            continue
        if len(text) > 5000:
            raise ProviderError("Qwen 语音返回文本过长，请检查模型输出")
        if "begin_time" not in sentence and "end_time" not in sentence:
            all_timed = False
            continue
        begin, end = sentence.get("begin_time"), sentence.get("end_time")
        # Provider times are milliseconds relative to the uploaded WAV, not the video.
        if (type(begin) is not int or type(end) is not int
                or not 0 <= begin < end or end * 1000 > end_us - start_us):
            raise ProviderError("Qwen 语音模型返回无效或超出音频段范围的句级时间戳")
        if text:
            timed.append(Transcript(source_asset_id=asset_id, start_us=start_us + begin * 1000,
                                    end_us=start_us + end * 1000, text=text, timing="sentence"))
    if all_timed:
        unique = {(t.start_us, t.end_us, t.text): t for t in timed}
        ordered = sorted(unique.values(), key=lambda t: (t.start_us, t.end_us))
        return _resolve_sentence_overlaps(ordered)
    text = audio_text(response)
    if len(text) > 5000:
        raise ProviderError("Qwen 语音返回文本过长，请检查模型输出")
    return [Transcript(source_asset_id=asset_id, start_us=start_us, end_us=end_us,
                       text=text, timing="audio_chunk")] if text else []


def transcribe(asset, config, settings, store, workdir, checkpoint, progress=None, *, require_sentence_timing=False,
               refresh_scope: str | None = None, job_id: str | None = None,
               max_concurrency: int | None = None, source_range: tuple[int, int] | None = None,
               on_chunk=None, finish_inflight=False):
    key = asr_api_key(config)
    metrics = current_performance()
    configured_concurrency = getattr(config, "asr_concurrency", ASR_CHUNK_CONCURRENCY)
    worker_limit = max(1, int(configured_concurrency if max_concurrency is None else max_concurrency))
    audio_start_us = (probe_stream_timing(Path(asset.path), settings)["audio_start_us"]
                      if Path(asset.path).is_file() else getattr(asset, "audio_start_us", 0))
    endpoint_hash = hashlib.sha256(config.asr_url.encode()).hexdigest()
    first, last = source_range or (0, asset.duration_us)
    if not 0 <= first < last <= asset.duration_us:
        raise ValueError("无效的语音识别范围")
    total = (last - first + ASR_CHUNK_US - 1) // ASR_CHUNK_US
    if total <= 0:
        return []

    results: list[list[Transcript] | None] = [None] * total
    pending: list[tuple[int, int, int, str, str]] = []
    skipped_tail_count = 0
    completed_chunks = 0
    has_verified_chunk = False
    store_lock = threading.Lock()
    checkpoint_lock = threading.Lock()
    abort_event = threading.Event()
    control_state: dict[str, BaseException | None] = {"error": None}

    def cached_read(cache_key: str):
        with store_lock:
            return store.cached(cache_key)

    def cached_write(cache_key: str, value):
        with store_lock:
            store.cache(cache_key, value)

    def record_abort(exc: BaseException):
        if isinstance(exc, _ChunkAborted):
            return
        with checkpoint_lock:
            if _is_control_interrupt(exc) and control_state["error"] is None:
                control_state["error"] = exc
        abort_event.set()

    def report_progress():
        nonlocal completed_chunks
        completed_chunks += 1
        if progress:
            progress(completed_chunks / total)

    def validate_chunk_segments(chunk_segments: list[Transcript], state, cache_key: str):
        if require_sentence_timing and any(t.timing != "sentence" for t in chunk_segments):
            # Keep a received text-only result cached so retries cannot silently charge again.
            cached_state = cached_read(cache_key) or {}
            raise ProviderError("ASR 仅返回整段文本，缺少句级时间戳，无法精确粗剪；请检查长音频接口的多句返回格式",
                                cached_state.get("error_detail"))
        if require_sentence_timing and any(aggregate_transcript(t) for t in chunk_segments):
            details = (parsed_response_details(state["response"], config.asr_url, config.asr_model, key)
                       if state and "response" in state else (cached_read(cache_key) or {}).get("error_detail"))
            raise ProviderError("ASR 返回的是长段口播的整体时间戳，缺少可裁剪的短句 / 词级时间；"
                                "请检查接口是否返回完整 words 或短句时间戳", details)

    # Pre-scan cache and anti-resubmission state before launching any workers so cached
    # chunks do not occupy concurrency slots and submitting/invalid cached states fail fast.
    for index, start in enumerate(range(first, last, ASR_CHUNK_US)):
        end = min(start + ASR_CHUNK_US, last)
        if end - start < ASR_MIN_CHUNK_US:
            # Ignore ffprobe rounding noise at the end of a file instead of
            # producing and uploading a header-only WAV.
            checkpoint()
            results[index] = []
            skipped_tail_count += 1
            continue
        base_key = f"qwen-audio-v1:{asset.sha256}:{endpoint_hash}:{config.asr_model}:{start}:{end}"
        # Explicit refresh is scoped to one task: retries still reuse its paid results.
        cache_key = f"{base_key}:refresh:{refresh_scope}" if refresh_scope else base_key
        state = cached_read(cache_key)
        previous = cached_read(base_key) if refresh_scope else None
        if previous and previous.get("status") == "submitting" and previous.get("refresh_scope") != refresh_scope:
            checkpoint()
            raise ProviderError("之前的 ASR 请求结果不确定，请先核查云端记录，不能通过重新识别绕过防重复计费保护",
                                previous.get("error_detail"))
        if state and state.get("status") in {"succeeded", "response_received"}:
            checkpoint()
            chunk_segments = audio_segments(state["response"], asset.id, start, end)
            if state.get("status") == "response_received":
                state = {"status": "succeeded", "response": state["response"],
                         "segments": [t.model_dump(exclude={"source_asset_id"}) for t in chunk_segments],
                         "text": "\n".join(t.text for t in chunk_segments)}
                cached_write(cache_key, state)
            validate_chunk_segments(chunk_segments, state, cache_key)
            metrics.cache("asr", True)
            if on_chunk:
                on_chunk(start, end, True, state["response"])
            results[index] = chunk_segments
            has_verified_chunk = True
            report_progress()
            continue
        if state and state.get("status") == "submitting":
            checkpoint()
            if job_id and finish_inflight:
                store.remember_blocker(job_id, cache_key, state)
            raise ProviderError(f"Qwen 语音片段 {index + 1} 的请求结果不确定，停止自动重提以避免重复计费；请核查该模型请求记录",
                                state.get("error_detail"))
        metrics.cache("asr", False)
        pending.append((index, start, end, base_key, cache_key))

    def process_chunk(
        chunk: tuple[int, int, int, str, str],
        *,
        extract_semaphore: threading.Semaphore | None = None,
    ) -> list[Transcript]:
        index, start, end, base_key, cache_key = chunk

        def chunk_checkpoint(*, abort_on_any: bool = True):
            with checkpoint_lock:
                control_error = control_state["error"]
                if control_error is not None:
                    raise control_error
                if abort_on_any and abort_event.is_set():
                    raise _ChunkAborted()
                try:
                    checkpoint()
                except BaseException as exc:
                    if _is_control_interrupt(exc) and control_state["error"] is None:
                        control_state["error"] = exc
                    abort_event.set()
                    raise

        def asr_checkpoint():
            if finish_inflight and operation_id:
                if store.interruptible_operation(operation_id):
                    raise ExitInterrupted("显式退出中断语音识别")
                return
            chunk_checkpoint(abort_on_any=False)

        try:
            chunk_checkpoint()
            acquired = _acquire_semaphore(extract_semaphore, abort_event, chunk_checkpoint)
            try:
                if abort_event.is_set():
                    raise _ChunkAborted()
                audio = workdir / f"audio-{index:04d}-{start}-{end}.wav"
                with metrics.measure("extract"):
                    if audio_start_us:
                        extract_audio(asset, audio, settings, chunk_checkpoint, start_us=start, end_us=end,
                                      audio_start_us=audio_start_us)
                    else:
                        extract_audio(asset, audio, settings, chunk_checkpoint, start_us=start, end_us=end)
            finally:
                if acquired and extract_semaphore is not None:
                    extract_semaphore.release()

            chunk_checkpoint()
            if abort_event.is_set():
                raise _ChunkAborted()
            operation = (store, job_id, chunk_checkpoint) if job_id else None
            with metrics.measure("upload"):
                file_url = upload_audio(audio, config, f"{asset.sha256}-qwen-audio-v1-{start}-{end}",
                                        operation=operation)

            chunk_checkpoint()
            if abort_event.is_set():
                raise _ChunkAborted()

            operation_id = None
            with store_lock:
                if abort_event.is_set():
                    raise _ChunkAborted()
                if job_id:
                    operation_id = store.begin_cloud_operation(job_id, "asr", config.model_dump(), cache_key)
                    if refresh_scope:
                        store.cache(base_key, {"status": "submitting", "exit_operation_id": operation_id,
                                               "refresh_scope": refresh_scope})
                else:
                    submitting = {"status": "submitting", "started_at": time.time()}
                    if refresh_scope:
                        submitting["refresh_scope"] = refresh_scope
                        store.cache(base_key, submitting)
                    store.cache(cache_key, submitting)

            try:
                if on_chunk:
                    on_chunk(start, end, False, None)
                args = ("POST", config.asr_url, qwen_audio_payload(config.asr_model, file_url), key)
                with metrics.measure("asr_wait"):
                    if operation_id:
                        response = interruptible_network_call(
                            "asr", args, store=store, operation_id=operation_id, cache_key=cache_key,
                            checkpoint=asr_checkpoint,
                            kwargs={"sse": False, "operation": "asr",
                                    "timeout_seconds": config.asr_timeout_seconds})
                    else:
                        response = cloud_json(*args, sse=False, operation="asr",
                                              timeout_seconds=config.asr_timeout_seconds)
                if on_chunk:
                    on_chunk(start, end, False, response)
            except ProviderHTTPError as exc:
                if exc.status_code in ASR_REJECTED_HTTP_STATUSES:
                    rejection = {"status": "rejected", "http_status": exc.status_code}
                    if exc.details:
                        rejection["error_detail"] = exc.details
                    with store_lock:
                        store.cache(cache_key, rejection)
                        if refresh_scope:
                            store.cache(base_key, rejection)
                    hint = "请检查语音识别模型卡片中的 API Key" if exc.status_code == 401 else "请检查语音识别连接、模型权限或配额"
                    raise ProviderError(f"Qwen 语音请求被拒绝（HTTP {exc.status_code}），{hint}，修正后可重试", exc.details) from None
                with store_lock:
                    updated = {**(store.cached(cache_key) or {"status": "submitting"}), "error_detail": exc.details}
                    store.cache(cache_key, updated)
                    if refresh_scope:
                        store.cache(base_key, updated)
                if job_id and finish_inflight:
                    store.remember_blocker(job_id, cache_key, updated)
                    raise ProviderError("语音请求结果不确定，请核查云端记录", exc.details) from None
                raise
            except ProviderError as exc:
                with store_lock:
                    updated = {**(store.cached(cache_key) or {"status": "submitting"}), "error_detail": exc.details}
                    store.cache(cache_key, updated)
                    if refresh_scope:
                        store.cache(base_key, updated)
                if job_id and finish_inflight:
                    store.remember_blocker(job_id, cache_key, updated)
                    raise ProviderError("语音请求结果不确定，请核查云端记录", exc.details) from None
                raise

            try:
                chunk_segments = audio_segments(response, asset.id, start, end)
            except ProviderError as exc:
                # The response arrived, so a user-triggered retry can request it again.
                details = parsed_response_details(response, config.asr_url, config.asr_model, key)
                invalid = {"status": "invalid_response", "error_detail": details}
                with store_lock:
                    store.cache(cache_key, invalid)
                    if refresh_scope:
                        store.cache(base_key, invalid)
                raise ProviderError(str(exc), details) from None

            completed = {"status": "succeeded", "text": "\n".join(t.text for t in chunk_segments),
                         "segments": [t.model_dump(exclude={"source_asset_id"}) for t in chunk_segments]}
            completed["response"] = cached_audio_response(response, key)
            if any(t.timing != "sentence" for t in chunk_segments):
                completed["error_detail"] = parsed_response_details(response, config.asr_url, config.asr_model, key)
            with store_lock:
                store.cache(cache_key, completed)
                if refresh_scope:
                    store.cache(base_key, completed)
            validate_chunk_segments(chunk_segments, None, cache_key)
            return chunk_segments
        except BaseException as exc:
            record_abort(exc)
            raise

    if pending:
        if len(pending) <= 1 or worker_limit <= 1:
            for chunk in pending:
                results[chunk[0]] = process_chunk(chunk)
                report_progress()
        else:
            remaining = pending
            if not has_verified_chunk:
                # Probe the first uncached chunk before fanning out so credential, model,
                # timestamp-format, or outage errors fail fast without double-billing.
                first = pending[0]
                results[first[0]] = process_chunk(first)
                report_progress()
                remaining = pending[1:]
            if len(remaining) <= 1:
                for chunk in remaining:
                    results[chunk[0]] = process_chunk(chunk)
                    report_progress()
            else:
                max_workers = min(worker_limit, len(remaining))
                extract_semaphore = threading.Semaphore(min(max_workers, ASR_EXTRACT_MAX_CONCURRENCY))
                in_flight: dict = {}
                errors: list[tuple[int, BaseException]] = []
                next_idx = 0

                with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="asr-chunk") as executor:
                    def submit_next():
                        nonlocal next_idx
                        chunk = remaining[next_idx]
                        next_idx += 1
                        future = executor.submit(
                            process_chunk,
                            chunk,
                            extract_semaphore=extract_semaphore,
                        )
                        in_flight[future] = chunk[0]

                    while next_idx < len(remaining) and len(in_flight) < max_workers and not abort_event.is_set():
                        submit_next()

                    while in_flight:
                        done, _ = wait_futures(in_flight, return_when=FIRST_COMPLETED)
                        for future in sorted(done, key=lambda item: in_flight[item]):
                            chunk_index = in_flight.pop(future)
                            try:
                                chunk_segments = future.result()
                            except _ChunkAborted:
                                continue
                            except BaseException as exc:
                                record_abort(exc)
                                errors.append((chunk_index, exc))
                                continue
                            results[chunk_index] = chunk_segments
                            if not abort_event.is_set():
                                try:
                                    report_progress()
                                except BaseException as exc:
                                    record_abort(exc)
                                    errors.append((chunk_index, exc))
                        if abort_event.is_set():
                            for future in list(in_flight):
                                if future.cancel():
                                    in_flight.pop(future, None)
                        else:
                            while next_idx < len(remaining) and len(in_flight) < max_workers and not abort_event.is_set():
                                submit_next()

                if errors:
                    raise _select_primary_error(errors)
                if control_state["error"] is not None:
                    raise control_state["error"]

    for _ in range(skipped_tail_count):
        report_progress()

    segments: list[Transcript] = []
    for chunk_segments in results:
        if chunk_segments:
            segments.extend(chunk_segments)
    return segments


