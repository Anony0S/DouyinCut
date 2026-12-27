from __future__ import annotations

import asyncio
import csv
import hashlib
import inspect
import json
import logging
import math
import os
import random
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

from typing import Literal

from pydantic import Field

from ..ai.providers import CloudConfig
from ..ai.roughcut import DEFAULT_INSTRUCTIONS
from ..core import credentials
from ..core.config import Settings
from ..core.domain import Model, new_id
from ..core.storage import DATABASE_BUSY_MESSAGE, Store, is_database_busy, retry_database_busy
from ..product_platform.availability import LiveProductAvailabilityWatcher, resolve_session_period_availability
from ..product_platform.schemas import RoomPlatformBinding
from ..projects.service import finecut_clip_statuses, new_project_draft, project_workflow_statuses, save_draft_in_conn
from ..work_directory import REQUIRED_COLUMNS
from .catalog import ProductCatalogRefresher

SEGMENT_SECONDS = 120
POLL_SECONDS = 20
AUTO_RECONNECT_MAX_ATTEMPTS = 3
AUTO_RECONNECT_BACKOFF_SECONDS = (10, 30, 60)
AUTO_RECONNECT_STABLE_SECONDS = 300
SEGMENT_PROBE_RETRY_SECONDS = 60
# A connected listener that receives nothing is indistinguishable from a working one
# unless it says so; this is how long it stays quiet before the badge explains itself.
LISTENER_SILENCE_SECONDS = 180
PRODUCT_RETRY_STABLE_SECONDS = 60
PRODUCT_RETRY_DELAYS = (5, 10, 20, 40, 60)
COOKIE_WARNING_COOLDOWN_SECONDS = 600
PRODUCT_CLIP_JOB = "live_product_clips"
USED_CLIP_STATUSES = ("completed", "importing", "imported")
ACTIVE_JOB_STATES = ("queued", "running", "pause_requested", "paused", "cancel_requested")


class AutoRoughcutConfigError(ValueError):
    """Raised when cloud/OSS settings or credentials are incomplete for auto roughcut."""


class LiveProductClipImportRequest(Model):
    auto_roughcut: bool = False
    auto_finecut: bool = False


def prepare_auto_roughcut_snapshot(store: Store) -> dict:
    """Validate cloud/OSS prerequisites and snapshot default roughcut settings without secrets."""
    from ..ai.model_hub import resolve_cloud_config
    from ..ai.providers import _is_loopback_base_url

    config = resolve_cloud_config(store, text_role="roughcut")

    if not config.base_url or not config.planner_model:
        raise AutoRoughcutConfigError("自动粗剪需要先在「云端设置 → 默认模型」中配置粗剪决策模型")
    if not _is_loopback_base_url(config.base_url) and not credentials.read_secret(config.llm_api_key_slot):
        raise AutoRoughcutConfigError("自动粗剪需要先在「云端设置 → 模型服务商」中为粗剪模型配置 API Key")

    if not config.asr_base_url or not config.asr_model:
        raise AutoRoughcutConfigError("自动粗剪需要先在「云端设置 → 默认模型」中配置语音识别（ASR）模型")
    if not _is_loopback_base_url(config.asr_base_url) and not credentials.read_secret(config.asr_api_key_slot):
        raise AutoRoughcutConfigError("自动粗剪需要先在「云端设置 → 模型服务商」中为语音识别模型配置 API Key")

    if not config.oss_endpoint or not config.oss_bucket:
        raise AutoRoughcutConfigError("自动粗剪需要先配置 OSS Endpoint 和 Bucket，请前往「云端设置」补全配置")
    if not credentials.read_secret("oss_access_key_id") or not credentials.read_secret("oss_access_key_secret"):
        raise AutoRoughcutConfigError("自动粗剪需要先配置 OSS AccessKey ID 和 AccessKey Secret，请前往「云端设置」补全配置")

    draft = new_project_draft(store)
    return {
        "prompt_id": draft.prompt_id,
        "prompt_name": draft.prompt_name.strip(),
        "instructions": draft.instructions.strip() or DEFAULT_INSTRUCTIONS,
        "target_duration_us": draft.target_duration_us,
        "duration_tolerance_us": draft.duration_tolerance_us,
        "config": config.model_dump(),
    }


def _sanitize_auto_roughcut_snapshot(snapshot: dict) -> dict:
    config = CloudConfig.model_validate(snapshot["config"])
    return {
        "prompt_id": snapshot.get("prompt_id"),
        "prompt_name": str(snapshot.get("prompt_name") or "").strip(),
        "instructions": str(snapshot.get("instructions") or "").strip() or DEFAULT_INSTRUCTIONS,
        "target_duration_us": int(snapshot.get("target_duration_us", 60_000_000)),
        "duration_tolerance_us": int(snapshot.get("duration_tolerance_us", 15_000_000)),
        "config": config.model_dump(),
    }


class LiveMonitorRequest(Model):
    url: str = Field(min_length=8, max_length=2000)
    name: str = Field(default="", max_length=200)
    product_platform: RoomPlatformBinding | None = None


class LiveMonitorSettings(Model):
    auto_record: bool | None = None
    notify_live: bool | None = None
    notify_offline: bool | None = None
    notify_split_complete: bool | None = None


class LiveRecordingAction(Model):
    action: Literal["start", "stop"]


class LiveClipOpen(Model):
    reveal: bool = False


class LivePeriodSplit(Model):
    confirmed_missing_segment_ids: list[str] = Field(default_factory=list, max_length=1000)
    start: float | None = None
    end: float | None = None


class LiveProductMerge(Model):
    period_ids: list[str] = Field(min_length=2, max_length=1000)
    confirmed_missing_sources: list[str] = Field(default_factory=list, max_length=1000)


class LiveCrossSessionMerge(Model):
    period_ids: list[str] = Field(min_length=2, max_length=1000)
    product_name: str = Field(default="", max_length=200)
    confirmed_missing_sources: list[str] = Field(default_factory=list, max_length=1000)


def _source_duration_us(source: dict) -> int:
    return max(0, round((float(source["end"]) - float(source["start"])) * 1_000_000))


def _contiguous_ready_sources(sources: list[dict], *, min_run_seconds: float = 1.0) -> list[dict]:
    """Keep contiguous ready runs whose combined microsecond duration meets min_run_seconds.

    Uses integer microseconds so IEEE-754 epoch timestamp subtraction (e.g. 0.99999976s
    for an exact 1.00s cross-boundary selection) never falsely rejects a 1-second span,
    and sub-millisecond boundary edges still contribute to the contiguous run total.
    """
    min_run_us = round(min_run_seconds * 1_000_000)
    ordered = sorted(
        (
            source for source in sources
            if source.get("state") == "ready" and _source_duration_us(source) > 0
        ),
        key=lambda source: (int(source["segment_index"]), float(source["start"])),
    )
    if not ordered:
        return []
    runs: list[list[dict]] = [[ordered[0]]]
    for source in ordered[1:]:
        prev = runs[-1][-1]
        gap_us = round(abs(float(source["start"]) - float(prev["end"])) * 1_000_000)
        if int(source["segment_index"]) == int(prev["segment_index"]) + 1 and gap_us <= 50_000:
            runs[-1].append(source)
        else:
            runs.append([source])
    kept: list[dict] = []
    for run in runs:
        if sum(_source_duration_us(item) for item in run) >= min_run_us:
            kept.extend(run)
    return kept


def _trim_submillisecond_edges(windows: list[dict]) -> list[dict]:
    """Drop degenerate <=1ms zero-frame edge slivers after contiguous >=1s validation."""
    trimmed = [window for window in windows if _source_duration_us(window) > 1_000]
    return trimmed or windows


def normalize_douyin_url(raw: str) -> str:
    match = re.search(r"https?://[^\s，。；;]+", raw.strip())
    value = (match.group(0) if match else raw.strip()).rstrip(".,，。;；)")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not (
        host == "douyin.com" or host.endswith(".douyin.com")
    ):
        raise ValueError("请输入抖音直播间链接或抖音分享短链")
    if host == "www.douyin.com" and parsed.path.startswith(("/user/", "/share/user/")):
        raise ValueError("暂不支持主播主页链接，请使用直播间链接")
    return value


class LiveStore:
    def __init__(self, store):
        self.store = store
        with store.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS live_monitors (
                    id TEXT PRIMARY KEY, url TEXT NOT NULL, name TEXT NOT NULL,
                    live_state TEXT NOT NULL DEFAULT 'unknown',
                    last_checked REAL, error TEXT, retry_blocked INTEGER NOT NULL DEFAULT 0,
                    current_session_id TEXT,
                    created REAL NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_room_platforms (
                    monitor_id TEXT PRIMARY KEY, binding_id TEXT NOT NULL UNIQUE, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS daduoduo_catalogs (
                    binding_id TEXT PRIMARY KEY, products TEXT NOT NULL, synced_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_platform_product_cache (
                    monitor_id TEXT NOT NULL, platform TEXT NOT NULL, scope_key TEXT NOT NULL,
                    query_key TEXT NOT NULL, state TEXT NOT NULL, match_kind TEXT, stock TEXT,
                    matched_title TEXT, platform_product_id TEXT, error TEXT NOT NULL DEFAULT '',
                    checked_at REAL NOT NULL,
                    PRIMARY KEY(monitor_id, platform, scope_key, query_key),
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                -- record_requested: manual start for the current broadcast;
                -- record_held: user stopped recording, suppress until the room goes offline.
                CREATE TABLE IF NOT EXISTS live_monitor_controls (
                    monitor_id TEXT PRIMARY KEY, auto_record INTEGER NOT NULL DEFAULT 1,
                    notify_live INTEGER NOT NULL DEFAULT 1, notify_offline INTEGER NOT NULL DEFAULT 1,
                    notify_split_complete INTEGER NOT NULL DEFAULT 1, record_requested INTEGER NOT NULL DEFAULT 0,
                    record_held INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL,
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_sessions (
                    id TEXT PRIMARY KEY, monitor_id TEXT NOT NULL, status TEXT NOT NULL,
                    started REAL NOT NULL, ended REAL, ffmpeg_pid INTEGER,
                    end_time_source TEXT CHECK(end_time_source IN ('observed', 'recovery_check')),
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_segments (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                    segment_index INTEGER NOT NULL, status TEXT NOT NULL,
                    started REAL NOT NULL, ended REAL, size_bytes INTEGER NOT NULL DEFAULT 0,
                    duration_us INTEGER, asset_id TEXT, import_job_id TEXT,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_product_events (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, event_key TEXT NOT NULL UNIQUE,
                    promotion_id TEXT NOT NULL, product_name TEXT NOT NULL DEFAULT '',
                    explain_type INTEGER, event_time REAL NOT NULL, received_at REAL NOT NULL,
                    source TEXT NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_product_periods (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, promotion_id TEXT NOT NULL,
                    product_name TEXT NOT NULL DEFAULT '', started REAL NOT NULL, ended REAL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_segment_product_clips (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, segment_id TEXT NOT NULL,
                    segment_index INTEGER NOT NULL, period_id TEXT NOT NULL,
                    promotion_id TEXT NOT NULL, product_name TEXT NOT NULL DEFAULT '',
                    start REAL NOT NULL, end REAL NOT NULL, path TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0,
                    duration_us INTEGER, asset_id TEXT, import_job_id TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    UNIQUE(segment_id, period_id),
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id),
                    FOREIGN KEY(period_id) REFERENCES live_product_periods(id)
                );
                CREATE TABLE IF NOT EXISTS live_merged_product_clips (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL, period_ids TEXT NOT NULL,
                    promotion_id TEXT NOT NULL, product_name TEXT NOT NULL DEFAULT '',
                    start REAL NOT NULL, end REAL NOT NULL, path TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0,
                    duration_us INTEGER, asset_id TEXT, import_job_id TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE INDEX IF NOT EXISTS live_merged_clips_session
                    ON live_merged_product_clips(session_id,start DESC);
                CREATE TABLE IF NOT EXISTS live_cross_session_merged_clips (
                    id TEXT PRIMARY KEY, monitor_id TEXT NOT NULL,
                    product_name TEXT NOT NULL DEFAULT '', promotion_id TEXT NOT NULL DEFAULT '',
                    source_periods TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0,
                    duration_us INTEGER, asset_id TEXT, import_job_id TEXT,
                    error TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE INDEX IF NOT EXISTS live_cross_merged_clips_monitor
                    ON live_cross_session_merged_clips(monitor_id,created DESC);
                CREATE TABLE IF NOT EXISTS live_product_clip_timestamps (
                    clip_id TEXT PRIMARY KEY, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_monitor_liveness (
                    monitor_id TEXT PRIMARY KEY, is_live INTEGER, checked REAL NOT NULL,
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_session_current_product (
                    session_id TEXT PRIMARY KEY, promotion_id TEXT NOT NULL,
                    product_name TEXT NOT NULL DEFAULT '', event_time REAL NOT NULL,
                    received_at REAL NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_monitor_products (
                    monitor_id TEXT NOT NULL, promotion_id TEXT NOT NULL,
                    product_name TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(monitor_id,promotion_id),
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_monitor_product_catalog (
                    monitor_id TEXT PRIMARY KEY, fetched REAL, attempted REAL,
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_monitor_product_misses (
                    monitor_id TEXT NOT NULL, promotion_id TEXT NOT NULL, retry_at REAL NOT NULL,
                    PRIMARY KEY(monitor_id,promotion_id),
                    FOREIGN KEY(monitor_id) REFERENCES live_monitors(id)
                );
                CREATE TABLE IF NOT EXISTS live_session_product_catalog_state (
                    session_id TEXT PRIMARY KEY, error_detail TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_product_listener_state (
                    session_id TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                    updated REAL NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE TABLE IF NOT EXISTS live_product_listener_retries (
                    session_id TEXT PRIMARY KEY, monitor_id TEXT NOT NULL, requested REAL NOT NULL,
                    refresh_catalog INTEGER NOT NULL, reconnect INTEGER NOT NULL,
                    FOREIGN KEY(session_id) REFERENCES live_sessions(id)
                );
                CREATE INDEX IF NOT EXISTS live_sessions_monitor ON live_sessions(monitor_id,started DESC);
                CREATE INDEX IF NOT EXISTS live_segments_session ON live_segments(session_id,segment_index);
                CREATE INDEX IF NOT EXISTS live_product_events_session ON live_product_events(session_id,event_time);
            """)
            for table, required in REQUIRED_COLUMNS.items():
                if not table.startswith("live_"):
                    continue
                present = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
                missing = required - present
                if missing:
                    raise RuntimeError(
                        f"直播监控数据库结构不符合当前项目规格：{table} 缺少字段 {', '.join(sorted(missing))}。"
                        "请先备份并修复当前工作目录数据库后重新启动。"
                    )
            merged_clip_columns = {row["name"] for row in conn.execute(
                "PRAGMA table_info(live_merged_product_clips)")}
            required_merged_clip_columns = {
                "id", "session_id", "period_ids", "promotion_id", "product_name", "start", "end",
                "path", "status", "size_bytes", "duration_us", "asset_id", "import_job_id", "error",
            }
            if not required_merged_clip_columns <= merged_clip_columns:
                raise RuntimeError("合并商品片段表结构不完整，请备份并修复当前工作目录数据库后重新启动。")
            cross_merged_columns = {row["name"] for row in conn.execute(
                "PRAGMA table_info(live_cross_session_merged_clips)")}
            required_cross_merged_columns = {
                "id", "monitor_id", "product_name", "promotion_id", "source_periods", "path",
                "status", "size_bytes", "duration_us", "asset_id", "import_job_id", "error", "created",
            }
            if not required_cross_merged_columns <= cross_merged_columns:
                raise RuntimeError("跨场次合并商品片段表结构不完整，请备份并修复当前工作目录数据库后重新启动。")

    def create_monitor(self, url: str, name: str, product_platform: RoomPlatformBinding | None = None):
        url = normalize_douyin_url(url)
        now, monitor_id = time.time(), new_id("live")
        with self.store.connection() as conn:
            duplicate = conn.execute("SELECT id FROM live_monitors WHERE url=?", (url,)).fetchone()
            if duplicate:
                raise ValueError("该直播链接已经在监控中")
            conn.execute("INSERT INTO live_monitors(id,url,name,created,updated) VALUES(?,?,?,?,?)",
                         (monitor_id, url, name.strip(), now, now))
            conn.execute("INSERT INTO live_monitor_controls(monitor_id,updated) VALUES(?,?)", (monitor_id, now))
            self._save_platform(conn, monitor_id, product_platform)
        return self.monitor(monitor_id)

    @staticmethod
    def _save_platform(conn, monitor_id: str, binding: RoomPlatformBinding | None):
        body = binding.model_dump_json() if binding else None
        previous = conn.execute("SELECT binding_id,json_extract(body,'$.platform') AS platform,"
                                "json_extract(body,'$.ip_id') AS ip_id FROM live_room_platforms WHERE monitor_id=?",
                                (monitor_id,)).fetchone()
        if previous and binding and (previous["platform"], previous["ip_id"]) == (binding.platform, binding.ip_id):
            conn.execute("UPDATE live_room_platforms SET body=? WHERE monitor_id=?", (body, monitor_id))
            return
        if previous:
            conn.execute("DELETE FROM daduoduo_catalogs WHERE binding_id=?", (previous["binding_id"],))
            conn.execute("DELETE FROM live_platform_product_cache WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_room_platforms WHERE monitor_id=?", (monitor_id,))
        if binding:
            conn.execute("INSERT INTO live_room_platforms VALUES (?,?,?)", (monitor_id, new_id("binding"), body))

    def set_product_platform(self, monitor_id: str, binding: RoomPlatformBinding | None):
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM live_monitors WHERE id=?", (monitor_id,)).fetchone():
                raise KeyError(monitor_id)
            self._save_platform(conn, monitor_id, binding)
        return self.monitor(monitor_id)

    def set_auto_name(self, monitor_id: str, name: str):
        name = name.strip()[:200]
        if not name:
            return
        with self.store.connection() as conn:
            conn.execute("UPDATE live_monitors SET name=?,updated=? WHERE id=? AND name=''",
                         (name, time.time(), monitor_id))

    _MONITOR_COLUMNS = (
        "m.id,m.url,m.name,m.live_state,m.last_checked,m.error,m.retry_blocked,m.current_session_id,"
        "m.created,m.updated,COALESCE(c.auto_record,1) AS auto_record,COALESCE(c.notify_live,1) AS notify_live,"
        "COALESCE(c.notify_offline,1) AS notify_offline,COALESCE(c.notify_split_complete,1) AS notify_split_complete,"
        "COALESCE(c.record_requested,0) AS record_requested,COALESCE(c.record_held,0) AS record_held,"
        "COALESCE(c.updated,0) AS updated_controls,l.is_live,l.checked AS live_checked,"
        "CASE WHEN p.monitor_id IS NOT NULL THEN json_object('platform',json_extract(p.body,'$.platform'),"
        "'ip_id',json_extract(p.body,'$.ip_id')) END AS product_platform"
    )
    _MONITOR_JOINS = ("FROM live_monitors m LEFT JOIN live_monitor_controls c ON c.monitor_id=m.id "
                      "LEFT JOIN live_monitor_liveness l ON l.monitor_id=m.id "
                      "LEFT JOIN live_room_platforms p ON p.monitor_id=m.id")

    @staticmethod
    def _decode_monitor(row) -> dict:
        result = dict(row)
        for field in ("auto_record", "notify_live", "notify_offline", "notify_split_complete",
                      "record_requested", "record_held", "retry_blocked"):
            result[field] = bool(result[field])
        result["is_live"] = None if result["is_live"] is None else bool(result["is_live"])
        result["product_platform"] = json.loads(result["product_platform"]) if result["product_platform"] else None
        return result

    def monitor(self, monitor_id: str):
        with self.store.connection() as conn:
            row = conn.execute(f"SELECT {self._MONITOR_COLUMNS} {self._MONITOR_JOINS} WHERE m.id=?",
                               (monitor_id,)).fetchone()
        if row is None:
            raise KeyError(monitor_id)
        return self._decode_monitor(row)

    def all_monitors(self):
        with self.store.connection() as conn:
            return [self._decode_monitor(row) for row in conn.execute(
                f"SELECT {self._MONITOR_COLUMNS} {self._MONITOR_JOINS} ORDER BY m.created").fetchall()]

    def list_monitors(self, *, window_start: float | None = None, window_end: float | None = None,
                      include_end_recording: bool = False):
        if window_end is None:
            include_end_recording = True
        window_end = time.time() if window_end is None else window_end
        window_start = window_end - 86400 if window_start is None else window_start
        if window_start >= window_end:
            raise ValueError("录制时间窗口的开始必须早于结束")
        with self.store.connection() as conn:
            monitors = [self._decode_monitor(row) for row in conn.execute(
                f"SELECT {self._MONITOR_COLUMNS} {self._MONITOR_JOINS} "
                "ORDER BY m.updated DESC,m.created DESC").fetchall()]
            by_id = {monitor["id"]: monitor for monitor in monitors}
            for monitor in monitors:
                monitor["sessions"] = []
            # This list is polled every few seconds for every room, so it carries only what the
            # timeline and attention markers need; full detail is read per selected session.
            for row in conn.execute(
                    "SELECT s.id,s.monitor_id,s.status,s.started,s.ended,s.end_time_source,"
                    "(c.session_id IS NOT NULL OR COALESCE(l.status,'')='error') AS product_error "
                    "FROM live_sessions s "
                    "LEFT JOIN live_session_product_catalog_state c ON c.session_id=s.id "
                    "LEFT JOIN live_product_listener_state l ON l.session_id=s.id "
                    "WHERE (s.started<? AND s.ended>?) OR (s.status='recording' AND "
                    "(s.started<? OR (? AND s.started=?))) "
                    "ORDER BY s.started DESC,s.id",
                    (window_end, window_start, window_end, include_end_recording, window_end)).fetchall():
                session = dict(row)
                session["product_error"] = bool(session["product_error"])
                monitor = by_id.get(session.pop("monitor_id"))
                if monitor is not None:
                    monitor["sessions"].append(session)
        return monitors

    def recording_dates(self, monitor_id: str, window_start: float, window_end: float) -> dict:
        if window_start >= window_end:
            raise ValueError("录制时间窗口的开始必须早于结束")
        if window_end - window_start > 400 * 86400:
            raise ValueError("录制日期查询范围不能超过 400 天")
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT status,started,ended FROM live_sessions "
                "WHERE monitor_id=? AND ((started<? AND ended>?) OR (status='recording' AND started<?)) "
                "ORDER BY started ASC",
                (monitor_id, window_end, window_start, window_end),
            ).fetchall()
        if not rows:
            return {"monitor_id": monitor_id, "dates": []}
        now = time.time()
        dates: list[str] = []
        day = datetime.fromtimestamp(window_start).date()
        while True:
            day_start = datetime(day.year, day.month, day.day).timestamp()
            if day_start >= window_end:
                break
            next_day = day + timedelta(days=1)
            day_end = datetime(next_day.year, next_day.month, next_day.day).timestamp()
            if day_end > window_start:
                for row in rows:
                    started = float(row["started"])
                    ended = None if row["ended"] is None else float(row["ended"])
                    if row["status"] == "recording":
                        effective_end = max(now, started)
                        if started < day_end and day_start <= effective_end:
                            dates.append(day.isoformat())
                            break
                    elif ended is not None and started < day_end and ended > day_start:
                        dates.append(day.isoformat())
                        break
            day = next_day
        return {"monitor_id": monitor_id, "dates": dates}

    def recording_session(self, monitor_id: str, session_id: str):
        with self.store.connection() as conn:
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM live_sessions WHERE monitor_id=? AND id=?",
                               (monitor_id, session_id)).fetchone()
            if row is None:
                return None
            detail = self._session_detail(conn, row)
            clips = detail["product_clips"]
            imported_asset_ids = {clip["asset_id"] for clip in clips if clip["status"] == "imported" and clip["asset_id"]}
            statuses = project_workflow_statuses(conn, imported_asset_ids)
            fc_statuses = finecut_clip_statuses(conn, imported_asset_ids)
            for clip in clips:
                clip["project_status"] = (
                    statuses.get(clip["asset_id"], "project_missing") if clip["status"] == "imported" else None
                )
                clip["finecut_status"] = (
                    fc_statuses.get(clip["asset_id"]) if clip["status"] == "imported" and clip["asset_id"] else None
                )
            availability = resolve_session_period_availability(conn, monitor_id, detail["product_periods"])
            for period in detail["product_periods"]:
                period["platform_product"] = availability.get(period["id"])
            return detail

    @staticmethod
    def _unlink_with_retry(path: Path, retries: int = 3, delay: float = 0.12) -> tuple[bool, int]:
        for attempt in range(retries):
            try:
                size = path.stat().st_size
                path.unlink()
                return True, size
            except FileNotFoundError:
                return True, 0
            except PermissionError:
                if attempt + 1 < retries:
                    time.sleep(delay)
                    continue
                return False, 0
            except OSError:
                return False, 0
        return False, 0

    def delete_session(self, monitor_id: str, session_id: str, recordings_root: Path):
        recordings_root = recordings_root.resolve()
        normalize_path = lambda value: os.path.normcase(str(Path(value).resolve()))
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            session = conn.execute(
                "SELECT * FROM live_sessions WHERE monitor_id=? AND id=?", (monitor_id, session_id)
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            if session["status"] == "recording":
                raise ValueError("录制中的场次不能删除，请先停止录制并等待文件封存")

            segments = conn.execute(
                "SELECT * FROM live_segments WHERE session_id=?", (session_id,)
            ).fetchall()
            clips = conn.execute(
                "SELECT * FROM live_segment_product_clips WHERE session_id=?", (session_id,)
            ).fetchall()
            merged_clips = conn.execute(
                "SELECT * FROM live_merged_product_clips WHERE session_id=?", (session_id,)
            ).fetchall()
            active = conn.execute(
                "SELECT 1 FROM jobs WHERE state IN (" + ",".join("?" for _ in ACTIVE_JOB_STATES) + ") AND ("
                "(kind=? AND (json_extract(payload,'$.session_id')=? OR EXISTS ("
                "SELECT 1 FROM json_each(jobs.payload,'$.windows') AS window "
                "WHERE json_extract(window.value,'$.segment_id') IN "
                "(SELECT id FROM live_segments WHERE session_id=?)))) OR "
                "(kind='import' AND (json_extract(payload,'$.live_segment_id') IN "
                "(SELECT id FROM live_segments WHERE session_id=?) OR "
                "json_extract(payload,'$.live_product_clip_id') IN "
                "(SELECT id FROM live_segment_product_clips WHERE session_id=?) OR "
                "json_extract(payload,'$.live_product_clip_id') IN "
                "(SELECT id FROM live_merged_product_clips WHERE session_id=?)))) LIMIT 1",
                (*ACTIVE_JOB_STATES, PRODUCT_CLIP_JOB, session_id, session_id, session_id, session_id, session_id),
            ).fetchone()
            if active or any(row["status"] in {"recording", "importing"} for row in segments) \
                    or any(row["status"] in {"processing", "importing"} for row in clips) \
                    or any(row["status"] in {"processing", "importing"} for row in merged_clips):
                raise ValueError("该场次仍有录制、导入或商品片段任务，请完成或取消后再删除")

            session_dir = (recordings_root / monitor_id / session_id).resolve()
            if not session_dir.is_relative_to(recordings_root):
                raise ValueError("场次目录不在直播录制目录中，拒绝删除")
            if session_dir.exists() and not session_dir.is_dir():
                raise ValueError("场次路径不是目录，拒绝删除")

            referenced = {
                normalize_path(row[0]) for row in conn.execute(
                    "SELECT json_extract(body,'$.path') FROM objects WHERE kind='asset'"
                ).fetchall() if row[0]
            }
            retained = set(referenced)
            retained.update(normalize_path(row["path"]) for row in segments if row["status"] == "imported" and row["path"])
            retained.update(normalize_path(row["path"]) for row in clips if row["status"] == "imported" and row["path"])
            retained.update(normalize_path(row["path"]) for row in merged_clips if row["status"] == "imported" and row["path"])

            conn.execute("DELETE FROM live_segments WHERE session_id=?", (session_id,))
            conn.execute(
                "DELETE FROM live_product_clip_timestamps WHERE clip_id IN ("
                "SELECT id FROM live_segment_product_clips WHERE session_id=? "
                "UNION SELECT id FROM live_merged_product_clips WHERE session_id=?)",
                (session_id, session_id),
            )
            conn.execute("DELETE FROM live_segment_product_clips WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_merged_product_clips WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_product_periods WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_product_events WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_session_current_product WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_session_product_catalog_state WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_product_listener_state WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_product_listener_retries WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM live_sessions WHERE id=?", (session_id,))
            conn.execute("UPDATE live_monitors SET current_session_id=NULL WHERE id=? AND current_session_id=?",
                         (monitor_id, session_id))

        files: list[Path] = []
        if session_dir.exists():
            try:
                for path in session_dir.rglob("*"):
                    try:
                        if path.is_symlink() or not path.is_file():
                            continue
                        resolved = normalize_path(path)
                    except OSError:
                        continue
                    if resolved in retained:
                        continue
                    files.append(path)
            except OSError as exc:
                logging.getLogger("douyincut.live").warning("扫描待删除场次目录失败 %s: %s", session_dir, exc)

        deleted_files = 0
        deleted_bytes = 0
        cleanup_pending: list[str] = []
        for path in files:
            ok, size = self._unlink_with_retry(path)
            if ok:
                deleted_files += 1
                deleted_bytes += size
            else:
                cleanup_pending.append(str(path))
                logging.getLogger("douyincut.live").warning("删除场次文件被占用，延后清理：%s", path)

        if session_dir.exists():
            try:
                subdirs = sorted(
                    (path for path in session_dir.rglob("*") if path.is_dir() and not path.is_symlink()),
                    key=lambda path: len(path.parts), reverse=True,
                )
            except OSError:
                subdirs = []
            for directory in subdirs:
                try:
                    directory.rmdir()
                except OSError:
                    pass
            try:
                session_dir.rmdir()
            except OSError:
                pass

        retained_files = 0
        if session_dir.exists():
            try:
                retained_files = len(retained.intersection(
                    normalize_path(path) for path in session_dir.rglob("*") if path.is_file()
                ))
            except OSError:
                retained_files = 0

        return {
            "deleted_session_id": session_id,
            "deleted_segments": len(segments),
            "deleted_product_clips": len(clips) + len(merged_clips),
            "deleted_files": deleted_files,
            "bytes_reclaimed": deleted_bytes,
            "retained_files": retained_files,
            "cleanup_pending": cleanup_pending,
        }

    def request_product_listener_retry(self, monitor_id: str, session_id: str):
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            session = conn.execute(
                "SELECT status FROM live_sessions WHERE id=? AND monitor_id=?", (session_id, monitor_id)
            ).fetchone()
            if session is None:
                raise KeyError(session_id)
            if session["status"] != "recording":
                raise ValueError("只有录制中的场次可以重试商品连接")
            listener = conn.execute(
                "SELECT status FROM live_product_listener_state WHERE session_id=?", (session_id,)
            ).fetchone()
            catalog_error = conn.execute(
                "SELECT 1 FROM live_session_product_catalog_state WHERE session_id=?", (session_id,)
            ).fetchone()
            queued = conn.execute("SELECT 1 FROM live_product_listener_retries WHERE session_id=?",
                                  (session_id,)).fetchone()
            if queued or (listener and listener["status"] == "retrying"):
                raise ValueError("商品连接正在重试，请稍候")
            if not catalog_error and (not listener or listener["status"] != "error"):
                raise ValueError("当前商品连接没有可重试的错误")
            now = time.time()
            conn.execute(
                "INSERT INTO live_product_listener_retries "
                "(session_id,monitor_id,requested,refresh_catalog,reconnect) VALUES(?,?,?,?,?)",
                (session_id, monitor_id, now, int(bool(catalog_error)),
                 int(not listener or listener["status"] != "listening")),
            )
            conn.execute(
                "INSERT INTO live_product_listener_state(session_id,status,detail,updated) VALUES(?,?,?,?) "
                "ON CONFLICT(session_id) DO UPDATE SET status=excluded.status,detail=excluded.detail,updated=excluded.updated",
                (session_id, "retrying", "正在重试商品连接或刷新商品列表", now),
            )
        return {"session_id": session_id, "state": "retrying"}

    def take_product_listener_retries(self):
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            requests = [dict(row) for row in conn.execute(
                "SELECT session_id,monitor_id,requested,refresh_catalog,reconnect "
                "FROM live_product_listener_retries ORDER BY requested"
            ).fetchall()]
            conn.execute("DELETE FROM live_product_listener_retries")
        return requests

    @staticmethod
    def _session_detail(conn, session):
        item = dict(session)
        clip_jobs = [dict(job) for job in conn.execute(
            "SELECT id,state,error,payload FROM jobs "
            "WHERE kind=? AND json_extract(payload,'$.session_id')=? ORDER BY created DESC",
            (PRODUCT_CLIP_JOB, session["id"]),
        ).fetchall()]
        locked_segments = set()
        period_jobs = {}
        for job in clip_jobs:
            payload = json.loads(job.pop("payload"))
            for period_id in payload.get("period_ids", [payload.get("period_id")]):
                if period_id:
                    period_jobs.setdefault(period_id, job)
            if job["state"] in ACTIVE_JOB_STATES:
                locked_segments.update(window["segment_id"] for window in payload["windows"])
        all_segments = [dict(row) for row in conn.execute(
            "SELECT * FROM live_segments WHERE session_id=? ORDER BY segment_index", (session["id"],))]
        item["segments"] = [{**segment, "splitting": segment["id"] in locked_segments}
                            for segment in reversed(all_segments) if segment["status"] != "deleted"]
        item["product_events"] = [dict(event) for event in conn.execute(
            "SELECT id,promotion_id,product_name,explain_type,event_time,received_at,source "
            "FROM live_product_events WHERE session_id=? ORDER BY event_time,event_key",
            (session["id"],)).fetchall()]
        item["product_clips"] = [dict(clip) for clip in conn.execute(
            "SELECT * FROM live_segment_product_clips WHERE session_id=? "
            "ORDER BY segment_index DESC,start DESC",
            (session["id"],)).fetchall()]
        session_periods = {row["id"]: dict(row) for row in conn.execute(
            "SELECT id,started,ended FROM live_product_periods WHERE session_id=?", (session["id"],)
        )}
        for clip in item["product_clips"]:
            period = session_periods.get(clip["period_id"])
            if period is None:
                row = conn.execute(
                    "SELECT id,started,ended FROM live_product_periods WHERE id=?", (clip["period_id"],)
                ).fetchone()
                period = dict(row) if row else None
            clip["source_periods"] = [period] if period else []
            clip["clip_kind"] = "single"
        for clip_row in conn.execute(
            "SELECT * FROM live_merged_product_clips WHERE session_id=? ORDER BY start DESC,id DESC",
            (session["id"],),
        ):
            clip = dict(clip_row)
            period_ids = json.loads(clip.pop("period_ids"))
            clip["source_periods"] = [session_periods[period_id] for period_id in period_ids
                                      if period_id in session_periods]
            clip["period_id"] = period_ids[0]
            clip["segment_id"] = ""
            clip["segment_index"] = 0
            clip["clip_kind"] = "merged"
            item["product_clips"].append(clip)
        clip_ids = [clip["id"] for clip in item["product_clips"]]
        clip_timestamps = {}
        if clip_ids:
            placeholders = ",".join("?" for _ in clip_ids)
            clip_timestamps = {
                row["clip_id"]: float(row["created"])
                for row in conn.execute(
                    f"SELECT clip_id, created FROM live_product_clip_timestamps WHERE clip_id IN ({placeholders})",
                    clip_ids,
                )
            }
        for clip in item["product_clips"]:
            recorded_ts = clip_timestamps.get(clip["id"])
            if recorded_ts is None:
                try:
                    clip_path = Path(clip["path"])
                    recorded_ts = clip_path.stat().st_mtime if clip_path.is_file() else 0.0
                except OSError:
                    recorded_ts = 0.0
            clip["created"] = recorded_ts
        item["product_clips"].sort(key=lambda clip: (clip["created"], clip["start"], clip["id"]), reverse=True)
        used_period_ids = LiveStore._cross_session_used_period_ids(conn, session["monitor_id"])
        for clip in item["product_clips"]:
            if clip["status"] not in USED_CLIP_STATUSES:
                continue
            if clip["clip_kind"] == "merged":
                used_period_ids.update(source["id"] for source in clip["source_periods"] if source.get("id"))
            elif clip.get("period_id"):
                used_period_ids.add(clip["period_id"])
        item["product_periods"] = LiveStore._period_details(
            conn, session, all_segments,
            [clip for clip in item["product_clips"] if clip["clip_kind"] == "single"], period_jobs)
        for period in item["product_periods"]:
            period["clip_used"] = period["id"] in used_period_ids
        current_product = conn.execute(
            "SELECT promotion_id,product_name,event_time,received_at "
            "FROM live_session_current_product WHERE session_id=?",
            (session["id"],),
        ).fetchone()
        item["current_product"] = dict(current_product) if current_product else None
        listener = conn.execute("SELECT status,detail,updated FROM live_product_listener_state WHERE session_id=?",
                                (session["id"],)).fetchone()
        item["product_listener"] = dict(listener) if listener else None
        if listener is not None:
            # "listening" alone says nothing about whether messages arrive. A session that
            # has connected but recorded no product message for a while is reported here
            # so the page can explain an empty lecture list instead of showing nothing.
            events = conn.execute("SELECT COUNT(*) FROM live_product_events WHERE session_id=?",
                                  (session["id"],)).fetchone()[0]
            quiet = (listener["status"] == "listening" and events == 0
                     and session["status"] == "recording"
                     and time.time() - float(listener["updated"]) >= LISTENER_SILENCE_SECONDS)
            item["product_listener"].update(
                event_count=events,
                silent=quiet,
                silent_detail=("商品消息连接已建立，但本场尚未收到商品消息；"
                               "可能主播未讲解商品，或抖音消息未送达，可重试商品连接")
                if quiet else "",
            )
        catalog_state = conn.execute(
            "SELECT error_detail,updated FROM live_session_product_catalog_state WHERE session_id=?",
            (session["id"],),
        ).fetchone()
        item["product_catalog_error"] = (
            {"detail": json.loads(catalog_state["error_detail"]),
             "updated": catalog_state["updated"]}
            if catalog_state else None
        )
        return item

    def record_product_event(self, session_id: str, *, event_key: str, promotion_id: str,
                             product_name: str = "", explain_type: int | None = None,
                             event_time: float | None = None, received_at: float | None = None,
                             source: str = "websocket"):
        event_key, promotion_id = event_key.strip(), str(promotion_id).strip()
        if not event_key or not promotion_id:
            raise ValueError("商品变更事件缺少事件标识或商品 ID")
        event_key = f"{session_id}:{event_key}"
        received_at = received_at or time.time()
        event_time = event_time or received_at
        product_name = product_name.strip()[:500]
        with self.store.connection() as conn:
            conn.execute("INSERT OR IGNORE INTO live_product_events "
                         "(id,session_id,event_key,promotion_id,product_name,explain_type,event_time,received_at,source) "
                         "SELECT ?,id,?,?,?,?,?,?,? FROM live_sessions WHERE id=?",
                         (new_id("product_event"), event_key, promotion_id, product_name,
                          explain_type, event_time, received_at, source, session_id))
            row = conn.execute("SELECT id FROM live_product_events WHERE event_key=?", (event_key,)).fetchone()
        return row["id"] if row else None

    def update_product_name(self, session_id: str, promotion_id: str, product_name: str) -> bool:
        product_name = product_name.strip()[:500]
        if not product_name:
            return False
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE live_product_events SET product_name=? WHERE session_id=? "
                "AND promotion_id=? AND product_name=''",
                (product_name, session_id, str(promotion_id)),
            )
            conn.execute(
                "UPDATE live_session_current_product SET product_name=? "
                "WHERE session_id=? AND promotion_id=? AND product_name=''",
                (product_name, session_id, str(promotion_id)),
            )
            cursor = conn.execute(
                "UPDATE live_product_periods SET product_name=? "
                "WHERE session_id=? AND promotion_id=? AND product_name=''",
                (product_name, session_id, str(promotion_id)),
            )
        return cursor.rowcount > 0

    def monitor_products(self, monitor_id: str) -> dict[str, str]:
        with self.store.connection() as conn:
            return {row["promotion_id"]: row["product_name"] for row in conn.execute(
                "SELECT promotion_id,product_name FROM live_monitor_products WHERE monitor_id=?",
                (monitor_id,),
            )}

    def product_name(self, monitor_id: str, promotion_id: str) -> str:
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT product_name FROM live_monitor_products WHERE monitor_id=? AND promotion_id=?",
                (monitor_id, str(promotion_id)),
            ).fetchone()
        return row["product_name"] if row else ""

    def current_product(self, session_id: str):
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT promotion_id,product_name,event_time,received_at "
                "FROM live_session_current_product WHERE session_id=?", (session_id,)
            ).fetchone()
        return dict(row) if row else None

    def session_started(self, session_id: str) -> float | None:
        with self.store.connection() as conn:
            row = conn.execute("SELECT started FROM live_sessions WHERE id=?", (session_id,)).fetchone()
        return float(row["started"]) if row else None

    def listener_counts(self, session_id: str, monitor_id: str) -> tuple[int, int]:
        """Confirmed product messages and cached catalog entries for the stop summary."""
        with self.store.connection() as conn:
            events = conn.execute("SELECT COUNT(*) FROM live_product_events WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
            catalog = conn.execute("SELECT COUNT(*) FROM live_monitor_products WHERE monitor_id=?",
                                   (monitor_id,)).fetchone()[0]
        return events, catalog

    def listener_detail(self, session_id: str, monitor_id: str) -> str:
        events, catalog = self.listener_counts(session_id, monitor_id)
        return (f"商品监听已停止：本场收到 {events} 条商品消息，商品目录 {catalog} 条"
                + ("；本场没有讲解记录，可能主播未讲解商品，也可能抖音消息未送达" if not events else ""))

    def product_catalog_state(self, monitor_id: str):
        with self.store.connection() as conn:
            row = conn.execute("SELECT fetched,attempted FROM live_monitor_product_catalog WHERE monitor_id=?",
                               (monitor_id,)).fetchone()
            misses = {row["promotion_id"]: row["retry_at"] for row in conn.execute(
                "SELECT promotion_id,retry_at FROM live_monitor_product_misses WHERE monitor_id=?", (monitor_id,)
            )}
        return {"fetched": row["fetched"] if row else None,
                "attempted": row["attempted"] if row else None, "misses": misses}

    def mark_product_catalog_attempt(self, monitor_id: str, now: float):
        with self.store.connection() as conn:
            conn.execute("INSERT INTO live_monitor_product_catalog(monitor_id,attempted) "
                         "SELECT id,? FROM live_monitors WHERE id=? "
                         "ON CONFLICT(monitor_id) DO UPDATE SET attempted=excluded.attempted", (now, monitor_id))

    def defer_missing_products(self, monitor_id: str, products: set[str], retry_at: float):
        with self.store.connection() as conn:
            conn.executemany("INSERT INTO live_monitor_product_misses(monitor_id,promotion_id,retry_at) "
                             "SELECT id,?,? FROM live_monitors WHERE id=? "
                             "ON CONFLICT(monitor_id,promotion_id) DO UPDATE SET retry_at=excluded.retry_at",
                             [(product_id, retry_at, monitor_id) for product_id in products])

    def finish_product_listener_retry(self, session_id: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_product_listener_state SET status='listening',detail=?,updated=? "
                         "WHERE session_id=? AND status='retrying'",
                         ("商品消息连接已建立", time.time(), session_id))

    def replace_monitor_products(self, monitor_id: str, products: dict[str, str]):
        rows = [
            (monitor_id, str(promotion_id).strip(), str(name).strip()[:500])
            for promotion_id, name in products.items()
            if str(promotion_id).strip() and str(name).strip()
        ]
        now = time.time()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM live_monitors WHERE id=?", (monitor_id,)).fetchone():
                return 0
            conn.execute("DELETE FROM live_monitor_products WHERE monitor_id=?", (monitor_id,))
            conn.executemany(
                "INSERT INTO live_monitor_products(monitor_id,promotion_id,product_name,updated_at) "
                "VALUES(?,?,?,?)",
                [(mid, promotion_id, name, now) for mid, promotion_id, name in rows],
            )
            conn.execute("INSERT INTO live_monitor_product_catalog(monitor_id,fetched) VALUES(?,?) "
                         "ON CONFLICT(monitor_id) DO UPDATE SET fetched=excluded.fetched", (monitor_id, now))
            conn.executemany("DELETE FROM live_monitor_product_misses WHERE monitor_id=? AND promotion_id=?",
                             [(monitor_id, product_id) for _, product_id, _ in rows])
        return len(rows)

    def set_product_catalog_error(self, session_id: str, detail: dict | None):
        with self.store.connection() as conn:
            if detail is None:
                conn.execute("DELETE FROM live_session_product_catalog_state WHERE session_id=?", (session_id,))
                return
            conn.execute(
                "INSERT INTO live_session_product_catalog_state(session_id,error_detail,updated) "
                "SELECT id,?,? FROM live_sessions WHERE id=? ON CONFLICT(session_id) DO UPDATE SET "
                "error_detail=excluded.error_detail,updated=excluded.updated",
                (json.dumps(detail, ensure_ascii=False)[:10000], time.time(), session_id),
            )

    def set_current_product(self, session_id: str, *, promotion_id: str,
                            event_time: float, received_at: float, product_name: str = "") -> bool:
        promotion_id = str(promotion_id).strip()
        if not promotion_id:
            raise ValueError("当前商品缺少商品 ID")
        product_name = product_name.strip()[:500]
        ready_for_platform_check = False
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT promotion_id,received_at FROM live_session_current_product WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if current and received_at < current["received_at"]:
                return False
            changed = current is None or current["promotion_id"] != promotion_id
            if changed:
                session = conn.execute("SELECT started FROM live_sessions WHERE id=?", (session_id,)).fetchone()
                if session is None:
                    raise KeyError(session_id)
                start = float(session["started"]) if current is None else received_at
                if current:
                    conn.execute(
                        "UPDATE live_product_periods SET ended=? WHERE session_id=? AND ended IS NULL",
                        (received_at, session_id),
                    )
                conn.execute(
                    "INSERT INTO live_product_periods(id,session_id,promotion_id,product_name,started) "
                    "VALUES(?,?,?,?,?)",
                    (new_id("product_period"), session_id, promotion_id, product_name, start),
                )
                ready_for_platform_check = bool(product_name)
            elif product_name:
                cursor = conn.execute(
                    "UPDATE live_product_periods SET product_name=? WHERE session_id=? AND ended IS NULL "
                    "AND promotion_id=? AND product_name=''",
                    (product_name, session_id, promotion_id),
                )
                ready_for_platform_check = cursor.rowcount > 0
            conn.execute(
                "INSERT INTO live_session_current_product "
                "(session_id,promotion_id,product_name,event_time,received_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
                "promotion_id=excluded.promotion_id,product_name=excluded.product_name, "
                "event_time=excluded.event_time,received_at=excluded.received_at "
                "WHERE excluded.received_at>=live_session_current_product.received_at",
                (session_id, promotion_id, product_name, event_time, received_at),
            )
        return ready_for_platform_check

    def set_product_listener_state(self, session_id: str, status: str, detail: str = ""):
        with self.store.connection() as conn:
            conn.execute("INSERT INTO live_product_listener_state(session_id,status,detail,updated) "
                         "SELECT id,?,?,? FROM live_sessions WHERE id=? "
                         "ON CONFLICT(session_id) DO UPDATE SET status=excluded.status,detail=excluded.detail,updated=excluded.updated",
                         (status, detail[:1000], time.time(), session_id))

    def mark_product_listener_stopped(self, session_id: str, detail: str) -> bool:
        """Record the stop without discarding an unresolved error.

        Returns False only when an error is kept, so the caller leaves the row alone.
        """
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT status FROM live_product_listener_state WHERE session_id=?",
                               (session_id,)).fetchone()
            if row is not None and row["status"] == "error":
                return False
            if row is None:
                conn.execute("INSERT INTO live_product_listener_state(session_id,status,detail,updated) "
                             "SELECT id,'stopped',?,? FROM live_sessions WHERE id=?",
                             (detail[:1000], time.time(), session_id))
                return True
            conn.execute("UPDATE live_product_listener_state SET status='stopped',detail=?,updated=? "
                         "WHERE session_id=?", (detail[:1000], time.time(), session_id))
        return True

    def set_monitor_state(self, monitor_id: str, state: str, error: str | None = None,
                          retry_blocked: bool | None = None):
        now = time.time()
        with self.store.connection() as conn:
            if retry_blocked is None:
                conn.execute("UPDATE live_monitors SET live_state=?,last_checked=?,error=?,updated=? WHERE id=?",
                             (state, now, error[:1000] if error else None, now, monitor_id))
            else:
                conn.execute("UPDATE live_monitors SET live_state=?,last_checked=?,error=?,retry_blocked=?,updated=? WHERE id=?",
                             (state, now, error[:1000] if error else None, int(retry_blocked), now, monitor_id))

    def _update_controls(self, conn, monitor_id: str, **fields):
        if conn.execute("SELECT 1 FROM live_monitors WHERE id=?", (monitor_id,)).fetchone() is None:
            raise KeyError(monitor_id)
        now = time.time()
        conn.execute("INSERT OR IGNORE INTO live_monitor_controls(monitor_id,updated) VALUES(?,?)", (monitor_id, now))
        assignments = ",".join(f"{name}=?" for name in fields)
        conn.execute(f"UPDATE live_monitor_controls SET {assignments},updated=? WHERE monitor_id=?",
                     (*(int(value) for value in fields.values()), now, monitor_id))

    def update_settings(self, monitor_id: str, settings: LiveMonitorSettings):
        fields = {name: value for name, value in settings.model_dump().items() if value is not None}
        if fields:
            with self.store.connection() as conn:
                self._update_controls(conn, monitor_id, **fields)
        return self.monitor(monitor_id)

    def request_recording(self, monitor_id: str, action: str):
        """Record a start / stop request; the monitor process applies it within about a second."""
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if action == "start":
                live = conn.execute("SELECT is_live FROM live_monitor_liveness WHERE monitor_id=?",
                                    (monitor_id,)).fetchone()
                if not live or not live["is_live"]:
                    raise ValueError("直播间当前未开播，开播后才能开始录制")
                self._update_controls(conn, monitor_id, record_requested=True, record_held=False)
                # An explicit start also lifts the crash guard for this broadcast.
                conn.execute("UPDATE live_monitors SET retry_blocked=0,error=NULL WHERE id=?", (monitor_id,))
            else:
                self._update_controls(conn, monitor_id, record_requested=False, record_held=True)
        return self.monitor(monitor_id)

    def clear_broadcast_requests(self, monitor_id: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_monitor_controls SET record_requested=0,record_held=0 WHERE monitor_id=?",
                         (monitor_id,))

    def set_liveness(self, monitor_id: str, is_live: bool | None):
        with self.store.connection() as conn:
            return conn.execute("INSERT INTO live_monitor_liveness(monitor_id,is_live,checked) "
                                "SELECT id,?,? FROM live_monitors WHERE id=? "
                                "ON CONFLICT(monitor_id) DO UPDATE SET is_live=excluded.is_live,checked=excluded.checked",
                                (None if is_live is None else int(is_live), time.time(), monitor_id)).rowcount == 1

    def delete_monitor(self, monitor_id: str):
        with self.store.connection() as conn:
            row = conn.execute("SELECT id FROM live_monitors WHERE id=?", (monitor_id,)).fetchone()
            if row is None:
                raise KeyError(monitor_id)
            active = conn.execute("SELECT 1 FROM live_sessions WHERE monitor_id=? AND status='recording' LIMIT 1",
                                  (monitor_id,)).fetchone()
            if active:
                raise ValueError("该直播间正在录制，请先停止录制并等待文件封存")
            active_cross = conn.execute(
                "SELECT 1 FROM live_cross_session_merged_clips WHERE monitor_id=? AND status IN ('processing','importing') LIMIT 1",
                (monitor_id,),
            ).fetchone()
            if active_cross:
                raise ValueError("该直播间仍有跨场次合并或导入任务进行中，请等待完成后再移除")
            conn.execute("DELETE FROM live_segments WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute(
                "DELETE FROM live_product_clip_timestamps WHERE clip_id IN ("
                "SELECT id FROM live_segment_product_clips WHERE session_id IN "
                "(SELECT id FROM live_sessions WHERE monitor_id=?) "
                "UNION SELECT id FROM live_merged_product_clips WHERE session_id IN "
                "(SELECT id FROM live_sessions WHERE monitor_id=?))",
                (monitor_id, monitor_id),
            )
            conn.execute("DELETE FROM live_segment_product_clips WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_merged_product_clips WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_cross_session_merged_clips WHERE monitor_id=?",
                         (monitor_id,))
            conn.execute("DELETE FROM live_product_periods WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_product_events WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_session_current_product WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_monitor_products WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_platform_product_cache WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_monitor_product_catalog WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_monitor_product_misses WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_session_product_catalog_state WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_product_listener_state WHERE session_id IN (SELECT id FROM live_sessions WHERE monitor_id=?)",
                         (monitor_id,))
            conn.execute("DELETE FROM live_product_listener_retries WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_sessions WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_monitor_liveness WHERE monitor_id=?", (monitor_id,))
            conn.execute("DELETE FROM live_monitor_controls WHERE monitor_id=?", (monitor_id,))
            self._save_platform(conn, monitor_id, None)
            conn.execute("DELETE FROM live_monitors WHERE id=?", (monitor_id,))
        return {"deleted_monitor_id": monitor_id, "recordings_retained": True}

    def start_session(self, monitor_id: str, directory: Path):
        now, session_id = time.time(), new_id("session")
        directory.mkdir(parents=True, exist_ok=True)
        with self.store.connection() as conn:
            current = conn.execute("SELECT current_session_id FROM live_monitors WHERE id=?",
                                   (monitor_id,)).fetchone()
            if current is None:
                raise KeyError(monitor_id)
            if current[0]:
                active = conn.execute("SELECT id FROM live_sessions WHERE id=? AND status='recording'",
                                      (current[0],)).fetchone()
                if active:
                    return current[0]
            conn.execute("INSERT INTO live_sessions(id,monitor_id,status,started) VALUES(?,?,'recording',?)",
                         (session_id, monitor_id, now))
            conn.execute("UPDATE live_monitors SET current_session_id=?,live_state='recording',updated=? WHERE id=?",
                         (session_id, now, monitor_id))
        return session_id

    def set_session_pid(self, session_id: str, pid: int):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET ffmpeg_pid=? WHERE id=?", (pid, session_id))

    def upsert_segment(self, session_id: str, path: Path, index: int, status: str,
                       size_bytes: int, duration_us: int | None = None):
        path_text = str(path.resolve())
        now = time.time()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM live_sessions WHERE id=?", (session_id,)).fetchone():
                return None
            row = conn.execute("SELECT id,status FROM live_segments WHERE path=?", (path_text,)).fetchone()
            if row:
                if row["status"] == "deleted":
                    return row["id"]
                final_status = row["status"] if row["status"] in {"importing", "imported"} else status
                conn.execute("UPDATE live_segments SET status=?,size_bytes=?,duration_us=COALESCE(?,duration_us),"
                             "ended=CASE WHEN ?='recording' THEN NULL ELSE COALESCE(ended,?) END WHERE id=?",
                             (final_status, size_bytes, duration_us, final_status, now, row["id"]))
                return row["id"]
            segment_id = new_id("segment")
            conn.execute("INSERT INTO live_segments(id,session_id,path,segment_index,status,started,ended,size_bytes,duration_us) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (segment_id, session_id, path_text, index, status,
                         now, now if status != "recording" else None, size_bytes, duration_us))
            return segment_id

    def session_segment_states(self, session_id: str):
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT id,path,status,size_bytes,duration_us FROM live_segments WHERE session_id=?",
                (session_id,)).fetchall()
        return {row["path"]: row for row in rows}

    def refresh_sealed_size(self, segment_id: str, previous: int, size: int):
        # Import may have finished or rolled back since the scan. Never replay its status.
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET size_bytes=? WHERE id=? AND size_bytes=? "
                         "AND status IN ('completed','importing','imported','failed')",
                         (size, segment_id, previous))

    def segment_status(self, path: Path):
        with self.store.connection() as conn:
            row = conn.execute("SELECT status,duration_us FROM live_segments WHERE path=?",
                               (str(path.resolve()),)).fetchone()
        return dict(row) if row else None

    def stop_session(self, monitor_id: str, session_id: str, status: str = "stopped", *,
                     ended: float | None = None):
        if ended is None:
            ended = time.time()
        with self.store.connection() as conn:
            conn.execute("UPDATE live_sessions SET status=?,ended=?,end_time_source='observed' "
                         "WHERE id=? AND monitor_id=? AND status='recording'",
                         (status, ended, session_id, monitor_id))
            conn.execute("UPDATE live_monitors SET current_session_id=NULL,live_state=?,updated=? "
                         "WHERE id=? AND current_session_id=?",
                         ("offline" if status == "stopped" else "error", time.time(), monitor_id, session_id))
            conn.execute("UPDATE live_product_periods SET ended=MAX(?,started) "
                         "WHERE session_id=? AND ended IS NULL",
                         (ended, session_id))

    @staticmethod
    def _cross_session_used_period_ids(conn, monitor_id: str) -> set[str]:
        used: set[str] = set()
        rows = conn.execute(
            "SELECT source_periods FROM live_cross_session_merged_clips "
            "WHERE monitor_id=? AND status IN ('completed','importing','imported')",
            (monitor_id,),
        ).fetchall()
        for row in rows:
            try:
                sources = json.loads(row["source_periods"])
            except (TypeError, ValueError):
                continue
            if not isinstance(sources, list):
                continue
            for source in sources:
                if isinstance(source, dict) and source.get("period_id"):
                    used.add(str(source["period_id"]))
        return used

    @staticmethod
    def _period_details(conn, session, segments, clips, period_jobs):
        """Use one media timeline for both the lecture list and its split requests.

        Deleted segments retain their duration, so later offsets never close the gap.
        A missing/unknown duration is an error, never a guessed segment boundary.
        """
        timeline, offset_us, mapping_error = [], 0, ""
        unmapped_start = None
        now = time.time()
        for expected_index, segment in enumerate(segments, 1):
            if segment["segment_index"] != expected_index:
                mapping_error = "录制分段时间范围不完整，无法准确定位商品讲解"
                unmapped_start = float(session["started"]) + offset_us / 1_000_000
                break
            start = float(session["started"]) + offset_us / 1_000_000
            length = segment["duration_us"]
            if length is None:
                if segment["status"] != "recording":
                    mapping_error = "录制分段时长未知，无法准确定位商品讲解"
                    unmapped_start = start
                    break
                end = max(start, now)
            else:
                end = start + length / 1_000_000
                offset_us += length
            state = ("deleted" if segment["status"] == "deleted" else
                     "missing" if not Path(segment["path"]).is_file() else
                     "recording" if segment["status"] == "recording" else
                     "ready" if segment["status"] in {"completed", "importing", "imported"} else "failed")
            timeline.append((segment, start, end, state))
        clips_by_period = {}
        for clip in clips:
            clips_by_period.setdefault(clip["period_id"], []).append(clip)
        periods = []
        for row in conn.execute("SELECT * FROM live_product_periods WHERE session_id=? ORDER BY started DESC,id DESC",
                                (session["id"],)):
            period = dict(row)
            end = float(period["ended"] if period["ended"] is not None else now)
            sources = []
            for segment, segment_start, segment_end, state in timeline:
                start, stop = max(float(period["started"]), segment_start), min(end, segment_end)
                if stop <= start:
                    continue
                # A single output can span multiple internal media files. Reflect
                # that output on every source it covers, not just its anchor file.
                clip = next((clip for clip in clips_by_period.get(period["id"], [])
                             if clip["start"] < stop and clip["end"] > start), None)
                sources.append({"segment_id": segment["id"], "segment_index": segment["segment_index"],
                                "state": state, "start": start, "end": stop,
                                "clip_start": start - segment_start, "clip_end": stop - segment_start,
                                "clip_status": clip["status"] if clip else None,
                                "clip_id": clip["id"] if clip else None})
            period.update(sources=sources, mapping_error=mapping_error if unmapped_start is not None and end > unmapped_start else "",
                          clip_job=period_jobs.get(period["id"]))
            periods.append(period)
        return periods

    def period_split_plan(self, period_id: str):
        with self.store.connection() as conn:
            return self._period_split_plan(conn, period_id)

    def period_thumbnail_source(self, period_id: str, at: float) -> dict | None:
        """Resolve only the sealed segment path and seek offset for hover thumbnails."""
        with self.store.connection() as conn:
            period = conn.execute(
                "SELECT id,session_id,started,ended FROM live_product_periods WHERE id=?",
                (period_id,),
            ).fetchone()
            if period is None:
                raise KeyError(period_id)
            session = conn.execute(
                "SELECT started FROM live_sessions WHERE id=?",
                (period["session_id"],),
            ).fetchone()
            if session is None:
                raise KeyError(period_id)
            segments = [dict(row) for row in conn.execute(
                "SELECT id,segment_index,duration_us,status,path FROM live_segments "
                "WHERE session_id=? ORDER BY segment_index",
                (period["session_id"],),
            ).fetchall()]
        now = time.time()
        period_start = float(period["started"])
        period_end = float(period["ended"] if period["ended"] is not None else now)
        session_started = float(session["started"])
        offset_us = 0
        for expected_index, segment in enumerate(segments, 1):
            if segment["segment_index"] != expected_index:
                break
            segment_start = session_started + offset_us / 1_000_000
            length = segment["duration_us"]
            if length is None:
                if segment["status"] != "recording":
                    break
                segment_end = max(segment_start, now)
            else:
                segment_end = segment_start + length / 1_000_000
                offset_us += length
            start = max(period_start, segment_start)
            stop = min(period_end, segment_end)
            if stop <= start:
                continue
            if start <= at < stop:
                if segment["status"] not in {"completed", "importing", "imported"}:
                    return None
                path = Path(segment["path"])
                if not path.is_file():
                    return None
                clip_start = start - segment_start
                return {
                    "path": str(path),
                    "second": clip_start + int(at - start + 0.000001),
                }
        return None

    def _period_split_plan(self, conn, period_id):
        row = conn.execute("SELECT session_id FROM live_product_periods WHERE id=?", (period_id,)).fetchone()
        if row is None:
            raise KeyError(period_id)
        session = conn.execute("SELECT * FROM live_sessions WHERE id=?", (row["session_id"],)).fetchone()
        detail = self._session_detail(conn, session)
        return next(period for period in detail["product_periods"] if period["id"] == period_id)

    def request_period_product_clips(self, period_id: str, confirmed_missing_segment_ids: list[str],
                                     start: float | None = None, end: float | None = None):
        """Freeze only this lecture's sealed intersections, after checking missing-source consent."""
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            period = self._period_split_plan(conn, period_id)
            active = period["clip_job"]
            if active and active["state"] in ACTIVE_JOB_STATES:
                return self.store.job(active["id"])
            if period["mapping_error"]:
                raise ValueError(period["mapping_error"])
            period_start = float(period["started"])
            period_end = float(period["ended"] if period["ended"] is not None else time.time())
            selected_start = period_start if start is None else start
            selected_end = period_end if end is None else end
            if (start is not None or end is not None) and (
                not math.isfinite(selected_start) or not math.isfinite(selected_end)
                or selected_start < period_start or selected_end > period_end
                or round((selected_end - selected_start) * 1_000_000) < 1_000_000
            ):
                raise ValueError("切分范围必须位于该次商品讲解内，且至少 1 秒")
            sources = period["sources"]
            sources = [{**source,
                        "start": max(source["start"], selected_start),
                        "end": min(source["end"], selected_end),
                        "clip_start": source["clip_start"] + max(0, selected_start - source["start"]),
                        "clip_end": source["clip_end"] - max(0, source["end"] - selected_end)}
                       for source in sources if min(source["end"], selected_end) > max(source["start"], selected_start)]
            missing = [source for source in sources if source["state"] in {"deleted", "missing", "failed"}]
            available = [
                {**source, "session_id": period["session_id"]}
                for source in _contiguous_ready_sources(sources)
            ]
            pending = any(source["state"] == "recording" for source in sources)
            if not available and missing and not pending:
                raise ValueError("没有对应的可用录制分段，无法切分商品（源分段已删除、文件不存在或文件异常）")
            if missing and {source["segment_id"] for source in missing} != set(confirmed_missing_segment_ids):
                return {"state": "confirmation_required", "missing_segments": missing,
                        "available_count": len(available)}
            windows = _contiguous_ready_sources([
                source for source in available
                if source["clip_status"] not in {"completed", "importing", "imported"}
            ])
            if not windows:
                return {"state": "noop", "message": "已封存部分均已生成，其他部分等待封存后可补切" if pending and available
                        else "等待对应录制分段封存后再切分" if pending
                        else "该次讲解的可用片段均已生成，无需重复切分" if available
                        else "没有至少 1 秒的可切分讲解区间"}
            windows = _trim_submillisecond_edges(windows)
            target_segments = {source["segment_id"] for source in windows}
            placeholders = ",".join("?" * len(ACTIVE_JOB_STATES))
            for row in conn.execute(f"SELECT payload FROM jobs WHERE kind=? AND state IN ({placeholders})",
                                    (PRODUCT_CLIP_JOB, *ACTIVE_JOB_STATES)):
                if any(window["segment_id"] in target_segments for window in json.loads(row["payload"])["windows"]):
                    raise ValueError("对应分段正在切分其他讲解，请等待该任务完成后重试")
            job_id, now = new_id("job"), time.time()
            payload = {"period_id": period_id, "session_id": period["session_id"],
                       "selection": {"start": selected_start, "end": selected_end}, "windows": windows}
            conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                         (job_id, PRODUCT_CLIP_JOB, json.dumps(payload, ensure_ascii=False), now, now))
        return self.store.job(job_id)

    def request_merged_product_clip(self, session_id: str, period_ids: list[str],
                                    confirmed_missing_sources: list[str]):
        if len(set(period_ids)) != len(period_ids) or len(period_ids) < 2:
            raise ValueError("请选择至少两次不同的商品讲解")
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            session = conn.execute("SELECT * FROM live_sessions WHERE id=?", (session_id,)).fetchone()
            if session is None:
                raise KeyError(session_id)
            detail = self._session_detail(conn, session)
            by_id = {period["id"]: period for period in detail["product_periods"]}
            selected = [by_id.get(period_id) for period_id in period_ids]
            if any(period is None for period in selected):
                raise ValueError("所选讲解不属于当前录制场次")
            selected.sort(key=lambda period: (period["started"], period["id"]))
            promotion_ids = {period["promotion_id"] for period in selected}
            if len(promotion_ids) != 1:
                raise ValueError("只能合并同一商品 ID 的多次讲解")
            if any(period["mapping_error"] for period in selected):
                raise ValueError(next(period["mapping_error"] for period in selected if period["mapping_error"]))

            windows, missing, waiting_periods = [], [], []
            for period in selected:
                period_windows = []
                period_missing = False
                for source in period["sources"]:
                    if source["state"] in {"missing", "deleted", "failed"}:
                        missing.append({"period_id": period["id"], **source})
                        period_missing = True
                for source in _trim_submillisecond_edges(_contiguous_ready_sources(period["sources"])):
                    period_windows.append({"period_id": period["id"], "session_id": session_id,
                                           "segment_id": source["segment_id"],
                                           "segment_index": source["segment_index"],
                                           "start": source["start"], "end": source["end"],
                                           "clip_start": source["clip_start"], "clip_end": source["clip_end"],
                                           "promotion_id": period["promotion_id"],
                                           "product_name": period["product_name"]})
                if not period_windows and not period_missing:
                    waiting_periods.append(period["id"])
                windows.extend(period_windows)
            missing_keys = {f"{source['period_id']}:{source['segment_id']}" for source in missing}
            if missing_keys != set(confirmed_missing_sources):
                return {"state": "confirmation_required", "missing_sources": missing,
                        "available_count": len(windows)}
            if waiting_periods:
                return {"state": "noop", "message": "所选讲解尚无已封存内容，请等待封存后再合并"}
            if not windows:
                raise ValueError("没有可用的已封存讲解来源")
            segment_ids = {window["segment_id"] for window in windows}
            placeholders = ",".join("?" * len(ACTIVE_JOB_STATES))
            for row in conn.execute(
                f"SELECT id,payload FROM jobs WHERE kind=? AND state IN ({placeholders})",
                (PRODUCT_CLIP_JOB, *ACTIVE_JOB_STATES),
            ):
                active_payload = json.loads(row["payload"])
                if any(window["segment_id"] in segment_ids for window in active_payload.get("windows", [])):
                    if (active_payload.get("session_id") == session_id
                            and active_payload.get("merge_clip_id")
                            and active_payload.get("period_ids") == [period["id"] for period in selected]):
                        return self.store.job(row["id"])
                    raise ValueError("对应录制来源正在执行其他切分任务，请等待完成后重试")
            job_id, clip_id, now = new_id("job"), new_id("liveclip"), time.time()
            first = selected[0]
            payload = {"session_id": session_id, "period_ids": [period["id"] for period in selected],
                       "merge_clip_id": clip_id, "promotion_id": first["promotion_id"],
                       "product_name": first["product_name"], "windows": windows}
            conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                         (job_id, PRODUCT_CLIP_JOB, json.dumps(payload, ensure_ascii=False), now, now))
        return self.store.job(job_id)

    def begin_segment_product_clip(self, segment: dict, window: dict, path: Path):
        """Return the clip id to (re)generate, or None when a usable clip already exists."""
        path_text = str(path.resolve())
        now = time.time()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id,status FROM live_segment_product_clips WHERE segment_id=? AND period_id=?",
                               (segment["id"], window["id"])).fetchone()
            if row:
                if row["status"] in {"completed", "importing", "imported"}:
                    return None
                conn.execute("UPDATE live_segment_product_clips SET status='processing',error='',product_name=?,"
                             "start=?,end=?,path=? WHERE id=?",
                             (window["product_name"], window["abs_start"], window["abs_end"], path_text, row["id"]))
                conn.execute("INSERT OR REPLACE INTO live_product_clip_timestamps(clip_id,created) VALUES(?,?)",
                             (row["id"], now))
                return row["id"]
            clip_id = new_id("product_clip")
            conn.execute(
                "INSERT INTO live_segment_product_clips(id,session_id,segment_id,segment_index,period_id,promotion_id,"
                "product_name,start,end,path,status) VALUES(?,?,?,?,?,?,?,?,?,?,'processing')",
                (clip_id, segment["session_id"], segment["id"], segment["segment_index"], window["id"],
                 window["promotion_id"], window["product_name"], window["abs_start"], window["abs_end"], path_text),
            )
            conn.execute("INSERT OR REPLACE INTO live_product_clip_timestamps(clip_id,created) VALUES(?,?)",
                         (clip_id, now))
            return clip_id

    def finish_segment_product_clip(self, clip_id: str, path: Path, duration_us: int):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segment_product_clips SET status='completed',size_bytes=?,duration_us=?,error='' "
                         "WHERE id=?", (path.stat().st_size, duration_us, clip_id))

    def fail_segment_product_clip(self, clip_id: str, error: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segment_product_clips SET status='failed',error=? "
                         "WHERE id=? AND status='processing'", (error[:1000], clip_id))

    def begin_merged_product_clip(self, clip_id: str, session_id: str, period_ids: list[str],
                                  promotion_id: str, product_name: str, start: float, end: float,
                                  path: Path):
        now = time.time()
        with self.store.connection() as conn:
            conn.execute("INSERT INTO live_merged_product_clips(id,session_id,period_ids,promotion_id,product_name,"
                         "start,end,path,status) VALUES(?,?,?,?,?,?,?,?,'processing') "
                         "ON CONFLICT(id) DO UPDATE SET status='processing',error='',path=excluded.path",
                         (clip_id, session_id, json.dumps(period_ids), promotion_id, product_name,
                          start, end, str(path.resolve())))
            conn.execute("INSERT OR REPLACE INTO live_product_clip_timestamps(clip_id,created) VALUES(?,?)",
                         (clip_id, now))

    def finish_merged_product_clip(self, clip_id: str, path: Path, duration_us: int):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_merged_product_clips SET status='completed',size_bytes=?,duration_us=?,error='' "
                         "WHERE id=?", (path.stat().st_size, duration_us, clip_id))

    def fail_merged_product_clip(self, clip_id: str, error: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_merged_product_clips SET status='failed',error=? "
                         "WHERE id=? AND status='processing'", (error[:1000], clip_id))

    def search_product_periods(
        self,
        monitor_id: str,
        *,
        keyword: str = "",
        days: int | None = None,
        min_duration_seconds: int = 0,
        only_available: bool = False,
        sort: Literal["time_desc", "time_asc", "duration_desc"] = "time_desc",
        limit: int = 100,
        offset: int = 0,
    ):
        cleaned_keyword = keyword.strip()
        cutoff = time.time() - days * 86400 if days is not None else None
        now = time.time()
        with self.store.connection() as conn:
            conn.execute("BEGIN")
            monitor = conn.execute("SELECT id,name FROM live_monitors WHERE id=?", (monitor_id,)).fetchone()
            if monitor is None:
                raise KeyError(monitor_id)
            where = ["s.monitor_id=?"]
            params: list[object] = [monitor_id]
            if cleaned_keyword:
                like = f"%{cleaned_keyword.lower()}%"
                where.append("(lower(p.product_name) LIKE ? OR lower(p.promotion_id) LIKE ?)")
                params.extend([like, like])
            if cutoff is not None:
                where.append("(p.started >= ? OR COALESCE(p.ended, ?) >= ?)")
                params.extend([cutoff, now, cutoff])
            matched_rows = conn.execute(
                "SELECT p.id, p.session_id FROM live_product_periods p "
                "JOIN live_sessions s ON s.id=p.session_id "
                f"WHERE {' AND '.join(where)} ORDER BY p.started DESC, p.id DESC",
                params,
            ).fetchall()
            if not matched_rows:
                return {
                    "monitor_id": monitor["id"],
                    "monitor_name": monitor["name"] or "抖音直播间",
                    "total": 0,
                    "items": [],
                }
            matched_ids = {row["id"] for row in matched_rows}
            session_ids = list(dict.fromkeys(row["session_id"] for row in matched_rows))
            cross_used_period_ids = self._cross_session_used_period_ids(conn, monitor_id)
            items = []
            for session_id in session_ids:
                session = conn.execute("SELECT * FROM live_sessions WHERE id=?", (session_id,)).fetchone()
                if session is None:
                    continue
                all_segments = [dict(row) for row in conn.execute(
                    "SELECT * FROM live_segments WHERE session_id=? ORDER BY segment_index", (session_id,)
                )]
                single_clips = [dict(row) for row in conn.execute(
                    "SELECT * FROM live_segment_product_clips WHERE session_id=?", (session_id,)
                )]
                used_period_ids = set(cross_used_period_ids)
                used_period_ids.update(
                    clip["period_id"] for clip in single_clips
                    if clip["status"] in USED_CLIP_STATUSES and clip.get("period_id")
                )
                for merged_row in conn.execute(
                    "SELECT period_ids FROM live_merged_product_clips "
                    "WHERE session_id=? AND status IN ('completed','importing','imported')",
                    (session_id,),
                ):
                    try:
                        merged_ids = json.loads(merged_row["period_ids"])
                    except (TypeError, ValueError):
                        continue
                    if isinstance(merged_ids, list):
                        used_period_ids.update(str(pid) for pid in merged_ids if pid)
                periods = self._period_details(conn, session, all_segments, single_clips, {})
                for period in periods:
                    if period["id"] not in matched_ids:
                        continue
                    end_time = float(period["ended"] if period["ended"] is not None else now)
                    duration_seconds = max(0.0, end_time - float(period["started"]))
                    if min_duration_seconds > 0 and duration_seconds < min_duration_seconds:
                        continue
                    ready_sources = _contiguous_ready_sources(period["sources"])
                    available_seconds = sum(source["end"] - source["start"] for source in ready_sources)
                    has_missing = any(source["state"] in {"missing", "deleted", "failed"} for source in period["sources"])
                    has_recording = any(source["state"] == "recording" for source in period["sources"])
                    can_merge = not period["mapping_error"] and bool(ready_sources)
                    if only_available and not can_merge:
                        continue
                    first_ready = ready_sources[0] if ready_sources else None
                    items.append({
                        "id": period["id"],
                        "session_id": session["id"],
                        "session_started": session["started"],
                        "session_ended": session["ended"],
                        "session_status": session["status"],
                        "promotion_id": period["promotion_id"],
                        "product_name": period["product_name"],
                        "started": period["started"],
                        "ended": period["ended"],
                        "duration_seconds": duration_seconds,
                        "available_seconds": available_seconds,
                        "can_merge": can_merge,
                        "has_missing_sources": has_missing,
                        "has_recording_sources": has_recording,
                        "mapping_error": period["mapping_error"],
                        "sources": period["sources"],
                        "first_ready_source": first_ready,
                        "clip_used": period["id"] in used_period_ids,
                    })
            if sort == "time_asc":
                items.sort(key=lambda item: (item["started"], item["id"]))
            elif sort == "duration_desc":
                items.sort(key=lambda item: (-item["duration_seconds"], -item["started"], item["id"]))
            else:
                items.sort(key=lambda item: (-item["started"], item["id"]))
            total = len(items)
            page_items = items[offset:offset + limit]
            availability = resolve_session_period_availability(conn, monitor_id, page_items)
            for item in page_items:
                item["platform_product"] = availability.get(item["id"])
            return {
                "monitor_id": monitor["id"],
                "monitor_name": monitor["name"] or "抖音直播间",
                "total": total,
                "items": page_items,
            }

    def list_cross_session_merges(self, monitor_id: str):
        with self.store.connection() as conn:
            conn.execute("BEGIN")
            monitor = conn.execute("SELECT id,name FROM live_monitors WHERE id=?", (monitor_id,)).fetchone()
            if monitor is None:
                raise KeyError(monitor_id)
            rows = conn.execute(
                "SELECT * FROM live_cross_session_merged_clips WHERE monitor_id=? ORDER BY created DESC, id DESC",
                (monitor_id,),
            ).fetchall()
            clips = [dict(row) for row in rows]
            imported_asset_ids = {
                clip["asset_id"] for clip in clips if clip["status"] == "imported" and clip["asset_id"]
            }
            statuses = project_workflow_statuses(conn, imported_asset_ids)
            fc_statuses = finecut_clip_statuses(conn, imported_asset_ids)
            active_jobs = {}
            placeholders = ",".join("?" * len(ACTIVE_JOB_STATES))
            for row in conn.execute(
                f"SELECT id,state,progress,payload FROM jobs WHERE kind=? AND state IN ({placeholders})",
                (PRODUCT_CLIP_JOB, *ACTIVE_JOB_STATES),
            ):
                payload = json.loads(row["payload"])
                clip_id = payload.get("cross_merge_clip_id")
                if clip_id:
                    active_jobs[clip_id] = {"id": row["id"], "state": row["state"], "progress": row["progress"]}
            for clip in clips:
                clip["source_periods"] = json.loads(clip["source_periods"])
                clip["project_status"] = (
                    statuses.get(clip["asset_id"], "project_missing") if clip["status"] == "imported" else None
                )
                clip["finecut_status"] = (
                    fc_statuses.get(clip["asset_id"]) if clip["status"] == "imported" and clip["asset_id"] else None
                )
                clip["job"] = active_jobs.get(clip["id"])
            return {
                "monitor_id": monitor["id"],
                "monitor_name": monitor["name"] or "抖音直播间",
                "items": clips,
            }

    def request_cross_session_merge(
        self,
        monitor_id: str,
        period_ids: list[str],
        product_name: str,
        confirmed_missing_sources: list[str],
        recordings_root: Path,
    ):
        if len(set(period_ids)) != len(period_ids) or len(period_ids) < 2:
            raise ValueError("请选择至少两次不同的商品讲解")
        recordings_root = recordings_root.resolve()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            monitor = conn.execute("SELECT id FROM live_monitors WHERE id=?", (monitor_id,)).fetchone()
            if monitor is None:
                raise KeyError(monitor_id)
            placeholders_p = ",".join("?" * len(period_ids))
            rows = conn.execute(
                f"SELECT p.id, p.session_id FROM live_product_periods p "
                f"JOIN live_sessions s ON s.id=p.session_id "
                f"WHERE s.monitor_id=? AND p.id IN ({placeholders_p})",
                (monitor_id, *period_ids),
            ).fetchall()
            if len(rows) != len(period_ids):
                raise ValueError("所选讲解不存在或不属于当前直播间")
            session_ids = list(dict.fromkeys(row["session_id"] for row in rows))
            periods_by_id = {}
            session_map = {}
            for session_id in session_ids:
                session = conn.execute("SELECT * FROM live_sessions WHERE id=?", (session_id,)).fetchone()
                if session is None:
                    raise ValueError("所选讲解所属录制场次已不存在")
                session_map[session_id] = dict(session)
                all_segments = [dict(row) for row in conn.execute(
                    "SELECT * FROM live_segments WHERE session_id=? ORDER BY segment_index", (session_id,)
                )]
                single_clips = [dict(row) for row in conn.execute(
                    "SELECT * FROM live_segment_product_clips WHERE session_id=?", (session_id,)
                )]
                for period in self._period_details(conn, session, all_segments, single_clips, {}):
                    periods_by_id[period["id"]] = period
            selected = [periods_by_id[period_id] for period_id in period_ids]
            selected.sort(key=lambda period: (period["started"], period["id"]))
            if any(period["mapping_error"] for period in selected):
                raise ValueError(next(period["mapping_error"] for period in selected if period["mapping_error"]))

            windows, missing, waiting_periods = [], [], []
            for period in selected:
                session = session_map[period["session_id"]]
                period_windows = []
                period_missing = False
                for source in period["sources"]:
                    if source["state"] in {"missing", "deleted", "failed"}:
                        missing.append({
                            "period_id": period["id"],
                            "session_id": period["session_id"],
                            "session_started": session["started"],
                            "period_started": period["started"],
                            "product_name": period["product_name"],
                            **source,
                        })
                        period_missing = True
                for source in _trim_submillisecond_edges(_contiguous_ready_sources(period["sources"])):
                    period_windows.append({
                        "period_id": period["id"],
                        "session_id": period["session_id"],
                        "segment_id": source["segment_id"],
                        "segment_index": source["segment_index"],
                        "start": source["start"],
                        "end": source["end"],
                        "clip_start": source["clip_start"],
                        "clip_end": source["clip_end"],
                        "promotion_id": period["promotion_id"],
                        "product_name": period["product_name"],
                    })
                if not period_windows and not period_missing:
                    waiting_periods.append(period["id"])
                windows.extend(period_windows)
            missing_keys = {f"{source['period_id']}:{source['segment_id']}" for source in missing}
            if missing_keys != set(confirmed_missing_sources):
                return {"state": "confirmation_required", "missing_sources": missing,
                        "available_count": len(windows)}
            if waiting_periods:
                return {"state": "noop", "message": "所选讲解尚无已封存可用内容，请等待封存或取消勾选后再合并"}
            if not windows:
                raise ValueError("没有可用的已封存讲解来源")

            chosen_name = product_name.strip()[:200]
            if not chosen_name:
                chosen_name = next((period["product_name"].strip() for period in selected if period["product_name"].strip()), "")
            promotion_ids = list(dict.fromkeys(period["promotion_id"] for period in selected if period["promotion_id"]))
            primary_promotion_id = promotion_ids[0] if len(promotion_ids) == 1 else (promotion_ids[0] if promotion_ids else "")

            segment_ids = {window["segment_id"] for window in windows}
            placeholders_s = ",".join("?" * len(ACTIVE_JOB_STATES))
            ordered_period_ids = [period["id"] for period in selected]
            for row in conn.execute(
                f"SELECT id,payload FROM jobs WHERE kind=? AND state IN ({placeholders_s})",
                (PRODUCT_CLIP_JOB, *ACTIVE_JOB_STATES),
            ):
                active_payload = json.loads(row["payload"])
                if any(window["segment_id"] in segment_ids for window in active_payload.get("windows", [])):
                    if (active_payload.get("cross_merge_clip_id")
                            and active_payload.get("monitor_id") == monitor_id
                            and active_payload.get("period_ids") == ordered_period_ids
                            and active_payload.get("product_name", "") == chosen_name):
                        return self.store.job(row["id"])
                    raise ValueError("对应录制来源正在执行其他切分或合并任务，请等待完成后重试")

            job_id, clip_id, now = new_id("job"), new_id("crossclip"), time.time()
            safe_product = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", chosen_name).strip(" ._")[:48]
            label = safe_product or primary_promotion_id or "商品合并"
            target_dir = (recordings_root / monitor_id / "cross_merged").resolve()
            if not target_dir.is_relative_to(recordings_root):
                raise ValueError("跨场次合并目录不在直播录制目录中")
            target = (target_dir / f"跨场次合并_{label}_{clip_id[-8:]}.mp4").resolve()
            source_snapshots = [
                {
                    "period_id": period["id"],
                    "session_id": period["session_id"],
                    "session_started": session_map[period["session_id"]]["started"],
                    "promotion_id": period["promotion_id"],
                    "product_name": period["product_name"],
                    "started": period["started"],
                    "ended": period["ended"],
                    "duration_seconds": max(
                        0.0,
                        float(period["ended"] if period["ended"] is not None else now) - float(period["started"]),
                    ),
                }
                for period in selected
            ]
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,created"
                ") VALUES(?,?,?,?,?,?,'processing',?)",
                (clip_id, monitor_id, chosen_name, primary_promotion_id,
                 json.dumps(source_snapshots, ensure_ascii=False), str(target), now),
            )
            payload = {
                "monitor_id": monitor_id,
                "period_ids": ordered_period_ids,
                "cross_merge_clip_id": clip_id,
                "promotion_id": primary_promotion_id,
                "product_name": chosen_name,
                "source_periods": source_snapshots,
                "target_path": str(target),
                "windows": windows,
            }
            conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                         (job_id, PRODUCT_CLIP_JOB, json.dumps(payload, ensure_ascii=False), now, now))
        return self.store.job(job_id)

    def begin_cross_session_merged_clip(
        self,
        clip_id: str,
        monitor_id: str,
        product_name: str,
        promotion_id: str,
        source_periods: list[dict],
        path: Path,
    ):
        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO live_cross_session_merged_clips("
                "id,monitor_id,product_name,promotion_id,source_periods,path,status,created"
                ") VALUES(?,?,?,?,?,?,'processing',?) "
                "ON CONFLICT(id) DO UPDATE SET status='processing',error='',path=excluded.path",
                (clip_id, monitor_id, product_name, promotion_id,
                 json.dumps(source_periods, ensure_ascii=False), str(path.resolve()), time.time()),
            )

    def finish_cross_session_merged_clip(self, clip_id: str, path: Path, duration_us: int):
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE live_cross_session_merged_clips SET status='completed',size_bytes=?,duration_us=?,error='' "
                "WHERE id=?",
                (path.stat().st_size, duration_us, clip_id),
            )

    def fail_cross_session_merged_clip(self, clip_id: str, error: str):
        with self.store.connection() as conn:
            conn.execute(
                "UPDATE live_cross_session_merged_clips SET status='failed',error=? "
                "WHERE id=? AND status='processing'",
                (error[:1000], clip_id),
            )

    def import_product_clip(
        self,
        clip_id: str,
        *,
        auto_roughcut: bool = False,
        auto_roughcut_snapshot: dict | None = None,
        auto_finecut: bool = False,
        auto_finecut_snapshot: dict | None = None,
    ):
        if auto_roughcut and auto_finecut:
            raise ValueError("不能同时开启自动粗剪与智能精剪")
        snapshot = None
        if auto_roughcut:
            snapshot = (
                _sanitize_auto_roughcut_snapshot(auto_roughcut_snapshot)
                if auto_roughcut_snapshot is not None
                else prepare_auto_roughcut_snapshot(self.store)
            )
        fc_snapshot = None
        if auto_finecut:
            from ..finecut.routes import (
                enqueue_auto_finecut_for_asset,
                prepare_auto_finecut_snapshot,
                sanitize_auto_finecut_snapshot,
            )
            fc_snapshot = (
                sanitize_auto_finecut_snapshot(auto_finecut_snapshot)
                if auto_finecut_snapshot is not None
                else prepare_auto_finecut_snapshot(self.store)
            )
        imported_asset_for_finecut: tuple[str, str] | None = None
        imported_result: dict | None = None
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM live_segment_product_clips WHERE id=?", (clip_id,)).fetchone()
            table = "live_segment_product_clips"
            if row is None:
                row = conn.execute("SELECT * FROM live_merged_product_clips WHERE id=?", (clip_id,)).fetchone()
                table = "live_merged_product_clips"
            if row is None:
                row = conn.execute("SELECT * FROM live_cross_session_merged_clips WHERE id=?", (clip_id,)).fetchone()
                table = "live_cross_session_merged_clips"
            if row is None:
                raise KeyError(clip_id)
            clip = dict(row)
            if clip["status"] == "imported":
                if auto_finecut:
                    asset_id = clip.get("asset_id") or ""
                    if not asset_id:
                        raise ValueError("已导入的视频项目不存在，请重新切分或删除记录")
                    exists = conn.execute("SELECT 1 FROM objects WHERE kind='asset' AND id=? LIMIT 1", (asset_id,)).fetchone()
                    if exists is None:
                        raise ValueError("已导入的视频项目不存在，请重新切分或删除记录")
                    product_name = (clip.get("product_name") or "").strip()
                    if not product_name:
                        raise ValueError("该商品片段暂无商品名称，无法自动精剪")
                    imported_asset_for_finecut = (asset_id, product_name)
                else:
                    if auto_roughcut:
                        raise ValueError("该商品视频片段已导入")
                    asset_id = clip.get("asset_id") or ""
                    if not asset_id:
                        raise ValueError("已导入的视频素材不存在，请重新切分或删除记录")
                    asset_row = conn.execute(
                        "SELECT revision, body FROM objects WHERE kind='asset' AND id=? ORDER BY revision DESC LIMIT 1",
                        (asset_id,),
                    ).fetchone()
                    if asset_row is None:
                        raise ValueError("已导入的视频素材不存在，请重新切分或删除记录")
                    try:
                        asset_body = json.loads(asset_row["body"])
                    except ValueError:
                        asset_body = {}
                    promoted = False
                    if asset_body.get("purpose") == "finecut":
                        asset_body["purpose"] = "project"
                        conn.execute(
                            "INSERT INTO objects VALUES ('asset',?,?,?,?)",
                            (
                                asset_id,
                                int(asset_row["revision"]) + 1,
                                json.dumps(asset_body, ensure_ascii=False),
                                time.time(),
                            ),
                        )
                        promoted = True
                        has_draft = (
                            conn.execute(
                                "SELECT 1 FROM objects WHERE kind='project' AND id=? LIMIT 1",
                                (asset_id,),
                            ).fetchone()
                            is not None
                        )
                        product_name = (clip.get("product_name") or "").strip()
                        if not has_draft and product_name:
                            draft = new_project_draft(self.store, conn=conn, product_name=product_name)
                            save_draft_in_conn(conn, asset_id, draft)
                    imported_result = {"asset_id": asset_id, "state": "imported"}
                    if promoted:
                        imported_result["promoted_to_project"] = True
            else:
                if clip["status"] not in {"completed", "importing"}:
                    raise ValueError("只有已生成的商品视频片段可以导入")
                if clip["status"] == "importing" and (auto_roughcut or auto_finecut):
                    raise ValueError("该商品视频片段正在导入中")
                if not Path(clip["path"]).is_file():
                    raise ValueError("商品视频片段文件已不存在")
                if clip["status"] == "importing":
                    return self.store.job(clip["import_job_id"])
                if (auto_roughcut or auto_finecut) and not (clip.get("product_name") or "").strip():
                    raise ValueError("该商品片段暂无商品名称，无法自动精剪" if auto_finecut else "该商品片段暂无商品名称，无法自动粗剪")
                job_id, now = new_id("job"), time.time()
                if table == "live_cross_session_merged_clips":
                    source_monitor_id = clip["monitor_id"]
                else:
                    room = conn.execute("SELECT monitor_id FROM live_sessions WHERE id=?", (clip["session_id"],)).fetchone()
                    source_monitor_id = room["monitor_id"]
                payload = {"path": clip["path"], "display_name": Path(clip["path"]).name,
                           "live_product_clip_id": clip_id, "product_name": clip["product_name"],
                           "source_monitor_id": source_monitor_id}
                if auto_roughcut:
                    payload["auto_roughcut"] = True
                    payload["auto_roughcut_snapshot"] = snapshot
                if auto_finecut:
                    payload["purpose"] = "finecut"
                    payload["auto_finecut"] = True
                    payload["auto_finecut_snapshot"] = fc_snapshot
                conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                             (job_id, "import", json.dumps(payload, ensure_ascii=False), now, now))
                conn.execute(f"UPDATE {table} SET status='importing',import_job_id=? WHERE id=?", (job_id, clip_id))
        if imported_result is not None:
            return imported_result
        if imported_asset_for_finecut is not None:
            asset_id, product_name = imported_asset_for_finecut
            return enqueue_auto_finecut_for_asset(self.store, asset_id, product_name, fc_snapshot)
        return self.store.job(job_id)

    def finish_product_clip_import(self, clip_id: str, asset_id: str):
        with self.store.connection() as conn:
            for table in ("live_segment_product_clips", "live_merged_product_clips", "live_cross_session_merged_clips"):
                cursor = conn.execute(f"UPDATE {table} SET status='imported',asset_id=? WHERE id=?",
                                      (asset_id, clip_id))
                if cursor.rowcount:
                    break

    def retry_product_clip_import(self, clip_id: str):
        with self.store.connection() as conn:
            for table in ("live_segment_product_clips", "live_merged_product_clips", "live_cross_session_merged_clips"):
                cursor = conn.execute(f"UPDATE {table} SET status='completed',import_job_id=NULL "
                                      "WHERE id=? AND status='importing'", (clip_id,))
                if cursor.rowcount:
                    break

    def import_segment(self, segment_id: str):
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM live_segments WHERE id=?", (segment_id,)).fetchone()
            if row is None:
                raise KeyError(segment_id)
            segment = dict(row)
            if segment["status"] == "imported":
                return {"asset_id": segment["asset_id"], "state": "imported"}
            if segment["status"] not in {"completed", "importing"}:
                raise ValueError("只有已封存的分段可以进入剪辑")
            if not Path(segment["path"]).is_file():
                raise ValueError("录制分段文件已不存在")
            if segment["status"] == "importing":
                job_id = segment["import_job_id"]
                return self.store.job(job_id)
            job_id, now = new_id("job"), time.time()
            payload = {"path": segment["path"], "display_name": Path(segment["path"]).name,
                       "live_segment_id": segment_id}
            conn.execute("INSERT INTO jobs(id,kind,payload,state,created,updated) VALUES(?,?,?,'queued',?,?)",
                         (job_id, "import", json.dumps(payload, ensure_ascii=False), now, now))
            conn.execute("UPDATE live_segments SET status='importing',import_job_id=? WHERE id=?",
                         (job_id, segment_id))
        return self.store.job(job_id)

    def open_product_clip(self, clip_id: str, recordings_root: Path, reveal: bool = False):
        """Open a generated clip in the system player, or select it in Explorer."""
        with self.store.connection() as conn:
            row = conn.execute("SELECT path FROM live_segment_product_clips WHERE id=?", (clip_id,)).fetchone()
            if row is None:
                row = conn.execute("SELECT path FROM live_merged_product_clips WHERE id=?", (clip_id,)).fetchone()
            if row is None:
                row = conn.execute("SELECT path FROM live_cross_session_merged_clips WHERE id=?", (clip_id,)).fetchone()
        if row is None:
            raise KeyError(clip_id)
        path = Path(row["path"]).resolve()
        if not path.is_relative_to(recordings_root.resolve()):
            raise ValueError("商品片段不在直播录制目录中，拒绝打开")
        if not path.is_file():
            raise ValueError("商品片段文件已不存在")
        try:
            if os.name == "nt":
                if reveal:
                    subprocess.Popen(["explorer", "/select,", str(path)])
                else:
                    os.startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path.parent if reveal else path)])
        except OSError as exc:
            raise ValueError("没有可打开该文件的程序，请改用“所在文件夹”") from exc
        return {"opened": True, "revealed": reveal, "path": str(path)}

    def open_segment(self, segment_id: str, recordings_root: Path, reveal: bool = False):
        """Open a recording segment in the system player, or select it in Explorer."""
        with self.store.connection() as conn:
            row = conn.execute("SELECT path FROM live_segments WHERE id=? AND status!='deleted'", (segment_id,)).fetchone()
        if row is None:
            raise KeyError(segment_id)
        path = Path(row["path"]).resolve()
        if not path.is_relative_to(recordings_root.resolve()):
            raise ValueError("分段文件不在直播录制目录中，拒绝打开")
        if not path.is_file():
            raise ValueError("录制分段文件已不存在")
        try:
            if os.name == "nt":
                if reveal:
                    subprocess.Popen(["explorer", "/select,", str(path)])
                else:
                    os.startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path.parent if reveal else path)])
        except OSError as exc:
            raise ValueError("没有可打开该文件的程序，请改用“所在文件夹”") from exc
        return {"opened": True, "revealed": reveal, "path": str(path)}

    def delete_product_clip(self, clip_id: str, recordings_root: Path):
        recordings_root = recordings_root.resolve()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM live_segment_product_clips WHERE id=?", (clip_id,)).fetchone()
            table = "live_segment_product_clips"
            if row is None:
                row = conn.execute("SELECT * FROM live_merged_product_clips WHERE id=?", (clip_id,)).fetchone()
                table = "live_merged_product_clips"
            if row is None:
                row = conn.execute("SELECT * FROM live_cross_session_merged_clips WHERE id=?", (clip_id,)).fetchone()
                table = "live_cross_session_merged_clips"
            if row is None:
                raise KeyError(clip_id)
            clip = dict(row)
            if clip["status"] in {"processing", "importing"}:
                raise ValueError("生成中或导入中的商品片段不能删除")
            path = Path(clip["path"]).resolve()
            if not path.is_relative_to(recordings_root):
                raise ValueError("商品片段不在直播录制目录中，拒绝删除")
            file_deleted = False
            if clip["status"] != "imported" and path.exists():
                if not path.is_file():
                    raise ValueError("商品片段路径不是普通文件，拒绝删除")
                ok, _ = self._unlink_with_retry(path)
                if not ok:
                    raise ValueError("商品片段文件正被其他程序占用，请关闭播放器或稍后重试")
                file_deleted = True
            conn.execute(f"DELETE FROM {table} WHERE id=?", (clip_id,))
            conn.execute("DELETE FROM live_product_clip_timestamps WHERE clip_id=?", (clip_id,))
        return {"deleted_clip_id": clip_id, "file_deleted": file_deleted,
                "project_file_retained": clip["status"] == "imported"}

    def delete_segment(self, segment_id: str, recordings_root: Path):
        recordings_root = recordings_root.resolve()
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM live_segments WHERE id=?", (segment_id,)).fetchone()
            if row is None:
                raise KeyError(segment_id)
            segment = dict(row)
            if segment["status"] == "deleted":
                return {"deleted_segment_id": segment_id, "file_deleted": False}
            if segment["status"] in {"recording", "importing"}:
                raise ValueError("录制中或导入中的分段不能删除")
            placeholders = ",".join("?" * len(ACTIVE_JOB_STATES))
            if conn.execute(
                f"SELECT 1 FROM jobs,json_each(jobs.payload,'$.windows') AS window WHERE kind=? "
                f"AND json_extract(window.value,'$.segment_id')=? "
                f"AND state IN ({placeholders}) LIMIT 1",
                (PRODUCT_CLIP_JOB, segment_id, *ACTIVE_JOB_STATES),
            ).fetchone():
                raise ValueError("该分段正在切分商品片段，请等待任务完成或取消后再删除")
            path = Path(segment["path"]).resolve()
            if not path.is_relative_to(recordings_root):
                raise ValueError("分段文件不在直播录制目录中，拒绝删除")
            referenced = conn.execute(
                "SELECT 1 FROM objects WHERE kind='asset' AND json_extract(body,'$.path')=? LIMIT 1",
                (str(path),),
            ).fetchone()
            if referenced:
                raise ValueError("该分段已被视频项目引用，请先删除关联视频项目")
            file_deleted = False
            if path.exists():
                if not path.is_file():
                    raise ValueError("分段路径不是普通文件，拒绝删除")
                path.unlink()
                file_deleted = True
            converted = path.with_name(f"{path.stem}_剪辑源.mp4")
            if converted.is_file() and converted.parent == path.parent:
                converted.unlink()
            conn.execute("UPDATE live_segments SET status='deleted',size_bytes=0 WHERE id=?", (segment_id,))
        return {"deleted_segment_id": segment_id, "file_deleted": file_deleted}

    def finish_import(self, segment_id: str, asset_id: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='imported',asset_id=? WHERE id=?",
                         (asset_id, segment_id))

    def retry_import(self, segment_id: str):
        with self.store.connection() as conn:
            conn.execute("UPDATE live_segments SET status='completed',import_job_id=NULL WHERE id=? AND status='importing'",
                         (segment_id,))


def generate_period_product_clips(store, settings: Settings, payload: dict,
                                 checkpoint=None, progress=None) -> dict:
    """Render one output for the frozen selection, joining internal source files."""
    from ..media.processing import probe
    from ..media.live_clips import cut_product_clip

    live = LiveStore(store)
    recordings_root = (settings.data_dir / "recordings" / "live").resolve()
    cross_merged = "cross_merge_clip_id" in payload
    merged = "merge_clip_id" in payload
    if cross_merged:
        monitor_id = payload["monitor_id"]
        clip_id = payload["cross_merge_clip_id"]
        period_ids = payload.get("period_ids", [])
        windows = sorted(payload["windows"], key=lambda piece: (piece["start"], piece["segment_id"]))
        if not windows:
            raise ValueError("没有可合并的商品讲解区间")
        target = Path(payload["target_path"]).resolve()
        if not target.is_relative_to(recordings_root):
            raise ValueError("跨场次合并输出路径不在直播录制目录中，拒绝切分")
        live.begin_cross_session_merged_clip(
            clip_id, monitor_id, payload.get("product_name", ""),
            payload.get("promotion_id", ""), payload.get("source_periods", []), target,
        )
        try:
            sources = []
            for piece in windows:
                if checkpoint:
                    checkpoint()
                with store.connection() as conn:
                    row = conn.execute(
                        "SELECT seg.* FROM live_segments seg "
                        "JOIN live_sessions s ON s.id=seg.session_id "
                        "WHERE seg.id=? AND s.monitor_id=?",
                        (piece["segment_id"], monitor_id),
                    ).fetchone()
                if row is None or row["status"] not in {"completed", "importing", "imported"}:
                    raise ValueError("对应录制分段已不可用，无法合并商品片段")
                segment = dict(row)
                original = Path(segment["path"]).resolve()
                if not original.is_relative_to(recordings_root):
                    raise ValueError("录制分段不在直播录制目录中，拒绝切分")
                if not original.is_file():
                    raise ValueError("对应录制分段文件已不存在")
                enriched_piece = {
                    **piece,
                    "session_id": segment["session_id"],
                    "segment_index": segment["segment_index"],
                }
                sources.append((segment, original, enriched_piece))
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".cross-merge-", dir=target.parent) as directory:
                stage = Path(directory)
                output = stage / "selected.mp4"
                cut_product_clip([(original, piece) for _segment, original, piece in sources],
                                 output, settings, checkpoint=checkpoint, progress=progress,
                                 log_prefix=settings.data_dir / "logs" / f"product-clip-{clip_id}")
                duration_us = probe(output, settings)["duration_us"]
                if checkpoint:
                    checkpoint()
                output.replace(target)
                retry_database_busy(live.finish_cross_session_merged_clip, clip_id, target, duration_us)
            if progress:
                progress(1)
        except Exception as exc:
            error = DATABASE_BUSY_MESSAGE if is_database_busy(exc) else f"{type(exc).__name__}: {str(exc)[:800]}"
            retry_database_busy(live.fail_cross_session_merged_clip, clip_id, error)
            raise
        return {"cross_merge_clip_id": clip_id, "period_ids": period_ids, "created": 1, "skipped": 0, "failed": 0}

    period_ids = payload.get("period_ids", [payload.get("period_id")])
    with store.connection() as conn:
        rows = [conn.execute("SELECT * FROM live_product_periods WHERE id=? AND session_id=?",
                             (period_id, payload["session_id"])).fetchone() for period_id in period_ids]
        if any(row is None for row in rows):
            raise ValueError("商品讲解记录已不存在")
        periods = [dict(row) for row in rows]
    period = periods[0]
    windows = sorted(payload["windows"], key=lambda piece: piece["start"])
    if not windows:
        raise ValueError("没有可切分的商品讲解区间")
    sources = []
    for piece in windows:
        if checkpoint:
            checkpoint()
        with store.connection() as conn:
            row = conn.execute("SELECT * FROM live_segments WHERE id=? AND session_id=?",
                               (piece["segment_id"], payload["session_id"])).fetchone()
        if row is None or row["status"] not in {"completed", "importing", "imported"}:
            raise ValueError("对应录制分段已不可用，无法切分商品")
        segment = dict(row)
        original = Path(segment["path"]).resolve()
        if not original.is_relative_to(recordings_root):
            raise ValueError("录制分段不在直播录制目录中，拒绝切分")
        if not original.is_file():
            raise ValueError("对应录制分段文件已不存在")
        enriched_piece = {
            **piece,
            "session_id": segment["session_id"],
            "segment_index": segment["segment_index"],
        }
        sources.append((segment, original, enriched_piece))
    # The first source anchors the database record; start/end describe the whole
    # output. Source parts are never independent clip records.
    anchor = sources[0][0]
    safe_product = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", payload.get("product_name", period["product_name"])).strip(" ._")[:48]
    label = safe_product or period["promotion_id"]
    if merged:
        clip_id = payload["merge_clip_id"]
        target = sources[0][1].parent / f"商品片段_{anchor['segment_index']:02d}_{label}_合并_{clip_id[-8:]}.mp4"
        live.begin_merged_product_clip(clip_id, payload["session_id"], period_ids,
                                       payload["promotion_id"], payload.get("product_name", ""),
                                       windows[0]["start"], windows[-1]["end"], target)
    else:
        window = {**period, "abs_start": windows[0]["start"], "abs_end": windows[-1]["end"]}
        target = sources[0][1].parent / f"商品片段_{anchor['segment_index']:02d}_{label}_{period['id'][-8:]}.mp4"
        clip_id = live.begin_segment_product_clip(anchor, window, target)
        if clip_id is None:
            return {"period_id": period["id"], "created": 0, "skipped": 1, "failed": 0}
    try:
        with tempfile.TemporaryDirectory(prefix=".product-clip-", dir=target.parent) as directory:
            stage = Path(directory)
            output = stage / "selected.mp4"
            cut_product_clip([(original, piece) for _segment, original, piece in sources],
                             output, settings, checkpoint=checkpoint, progress=progress,
                             log_prefix=settings.data_dir / "logs" / f"product-clip-{clip_id}")
            duration_us = probe(output, settings)["duration_us"]
            if checkpoint:
                checkpoint()
            output.replace(target)
            if merged:
                retry_database_busy(live.finish_merged_product_clip, clip_id, target, duration_us)
            else:
                retry_database_busy(live.finish_segment_product_clip, clip_id, target, duration_us)
        if progress:
            progress(1)
    except Exception as exc:
        error = DATABASE_BUSY_MESSAGE if is_database_busy(exc) else f"{type(exc).__name__}: {str(exc)[:800]}"
        if merged:
            retry_database_busy(live.fail_merged_product_clip, clip_id, error)
        else:
            retry_database_busy(live.fail_segment_product_clip, clip_id, error)
        raise
    return ({"period_ids": period_ids, "created": 1, "skipped": 0, "failed": 0} if merged
            else {"period_id": period["id"], "created": 1, "skipped": 0, "failed": 0})


def _clean_douyin_cookie(raw: str | None) -> str:
    value = str(raw or "").strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    if "\r" in value or "\n" in value:
        value = re.sub(r"[\r\n]+", " ", value).strip()
    return value


_DOUYIN_OFFLINE_PROMPTS = frozenset({
    "直播已结束",
    "该直播已结束",
    "本场直播已结束",
    "主播已下播",
    "直播未开始",
})


def _is_douyin_offline_prompt_error(exc: BaseException) -> bool:
    if not isinstance(exc, Exception) or isinstance(exc, (OSError, TimeoutError, ImportError)):
        return False
    message = str(exc).strip().rstrip("。！!.")
    return message in _DOUYIN_OFFLINE_PROMPTS


def _sanitize_stream_error(exc: BaseException) -> str:
    text = re.sub(r"https?://[^\s'\"<>]+", "<url>", str(exc))
    text = re.sub(r"(?i)(cookie\s*[:=]\s*)[^\s;,'\"<>]+", r"\1<redacted>", text)
    text = " ".join(text.split())
    return f"{type(exc).__name__}: {text[:240]}" if text else type(exc).__name__


def _detect_stream_protocol(stream_url: str) -> str:
    lower = (stream_url or "").lower()
    if ".flv" in lower:
        return "FLV"
    if ".m3u8" in lower:
        return "HLS"
    return "其他"


def _parse_json_object(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _extract_stream_info(raw: dict, data: object, stream_url: str, *, auth_mode: str) -> dict:
    protocol = _detect_stream_protocol(stream_url)
    info: dict[str, object] = {
        "protocol": protocol,
        "auth_mode": auth_mode,
        "quality_key": "",
        "quality_name": "",
        "sdk_key": "",
        "resolution": "",
        "fps": None,
        "vbitrate": None,
        "vcodec": "",
        "degraded": False,
    }
    if not isinstance(raw, dict):
        info["quality_key"] = str(getattr(data, "quality", "") or "")
        return info

    stream_obj = raw.get("stream_url") or raw.get("streamUrl") or {}
    if not isinstance(stream_obj, dict):
        info["quality_key"] = str(getattr(data, "quality", "") or "")
        return info

    flv_map = stream_obj.get("flv_pull_url") or stream_obj.get("flvPullUrl") or {}
    hls_map = stream_obj.get("hls_pull_url_map") or stream_obj.get("hlsPullUrlMap") or {}
    if not isinstance(flv_map, dict):
        flv_map = {}
    if not isinstance(hls_map, dict):
        hls_map = {}

    quality_key = ""
    for mapping in (flv_map, hls_map):
        for key, candidate in mapping.items():
            if candidate == stream_url:
                quality_key = str(key)
                break
        if quality_key:
            break
    if not quality_key:
        quality_key = str(getattr(data, "quality", "") or "")
    info["quality_key"] = quality_key
    if ("ORIGIN" in flv_map or "ORIGIN" in hls_map) and quality_key and quality_key.upper() != "ORIGIN":
        info["degraded"] = True

    sdk_container = stream_obj.get("live_core_sdk_data") or stream_obj.get("liveCoreSdkData") or {}
    pull_data = (sdk_container.get("pull_data") or sdk_container.get("pullData") or {}) if isinstance(sdk_container, dict) else {}
    sdk_json = _parse_json_object(pull_data.get("stream_data") or pull_data.get("streamData"))
    sdk_entries = sdk_json.get("data") if isinstance(sdk_json.get("data"), dict) else {}

    options = pull_data.get("options") if isinstance(pull_data, dict) else {}
    qualities = options.get("qualities") if isinstance(options, dict) else []
    options_by_sdk: dict[str, dict] = {}
    if isinstance(qualities, list):
        for item in qualities:
            if isinstance(item, dict) and item.get("sdk_key"):
                options_by_sdk[str(item["sdk_key"])] = item

    target_path = urlparse(stream_url).path if stream_url else ""

    def _entry_matches_path(entry_obj: dict) -> bool:
        if not target_path or not isinstance(entry_obj, dict):
            return False
        main = entry_obj.get("main") if isinstance(entry_obj.get("main"), dict) else {}
        for field in ("flv", "hls"):
            candidate = main.get(field)
            if isinstance(candidate, str) and candidate and urlparse(candidate).path == target_path:
                return True
        return False

    sdk_key = ""
    preferred_sdk_keys = {
        "ORIGIN": ("origin",),
        "FULL_HD1": ("uhd", "full_hd1", "origin"),
        "HD1": ("hd", "hd1"),
        "SD1": ("ld", "sd1"),
        "SD2": ("sd", "sd2"),
    }.get(quality_key.upper(), ())

    for candidate_key in preferred_sdk_keys:
        entry = sdk_entries.get(candidate_key)
        if isinstance(entry, dict) and (not target_path or _entry_matches_path(entry)):
            sdk_key = candidate_key
            break
    if not sdk_key and quality_key.upper() == "ORIGIN" and isinstance(sdk_entries.get("origin"), dict):
        sdk_key = "origin"
    if not sdk_key and target_path:
        for candidate_key, entry in sdk_entries.items():
            if candidate_key == "ao":
                continue
            if _entry_matches_path(entry):
                sdk_key = str(candidate_key)
                break

    if sdk_key:
        info["sdk_key"] = sdk_key
        entry = sdk_entries.get(sdk_key) if isinstance(sdk_entries.get(sdk_key), dict) else {}
        main = entry.get("main") if isinstance(entry.get("main"), dict) else {}
        sdk_params = _parse_json_object(main.get("sdk_params"))
        option = options_by_sdk.get(sdk_key, {})

        quality_name = str(option.get("name") or "").strip()
        resolution = str(sdk_params.get("resolution") or option.get("resolution") or "").strip()
        vcodec = str(sdk_params.get("VCodec") or sdk_params.get("vcodec") or "").strip()

        raw_fps = sdk_params.get("fps") if sdk_params.get("fps") is not None else option.get("fps")
        try:
            fps = int(float(raw_fps)) if raw_fps not in (None, "") else None
            if fps is not None and fps <= 0:
                fps = None
        except (TypeError, ValueError):
            fps = None

        raw_bitrate = sdk_params.get("vbitrate") if sdk_params.get("vbitrate") is not None else option.get("v_bit_rate")
        try:
            vbitrate = int(float(raw_bitrate)) if raw_bitrate not in (None, "") else None
            if vbitrate is not None and vbitrate <= 0:
                vbitrate = None
        except (TypeError, ValueError):
            vbitrate = None

        info["quality_name"] = quality_name
        info["resolution"] = resolution
        info["fps"] = fps
        info["vbitrate"] = vbitrate
        info["vcodec"] = vcodec

    return info


def _format_stream_log_details(stream_url: str, stream_info: dict | None) -> str:
    protocol = (stream_info or {}).get("protocol") or _detect_stream_protocol(stream_url)
    parts = [f"协议={protocol}"]
    if not isinstance(stream_info, dict):
        return "，".join(parts)

    quality_name = str(stream_info.get("quality_name") or "").strip()
    quality_key = str(stream_info.get("quality_key") or "").strip()
    if quality_name and quality_key:
        quality_label = f"{quality_name}({quality_key})"
    else:
        quality_label = quality_name or quality_key
    if quality_label:
        if stream_info.get("degraded"):
            quality_label += "[已降级]"
        parts.append(f"清晰度={quality_label}")

    resolution = str(stream_info.get("resolution") or "").strip()
    fps = stream_info.get("fps")
    if resolution and fps:
        parts.append(f"{resolution}@{fps}fps")
    elif resolution:
        parts.append(resolution)
    elif fps:
        parts.append(f"{fps}fps")

    vbitrate = stream_info.get("vbitrate")
    if isinstance(vbitrate, (int, float)) and vbitrate > 0:
        if vbitrate >= 1_000_000:
            parts.append(f"{vbitrate / 1_000_000:.1f}Mbps")
        else:
            parts.append(f"{int(vbitrate // 1000)}kbps")

    vcodec = str(stream_info.get("vcodec") or "").strip()
    if vcodec:
        parts.append(vcodec)

    auth_labels = {
        "cookie": "已带登录Cookie",
        "cookie_fallback_anonymous": "Cookie失效已回退未登录",
        "anonymous_missing_ttwid": "Cookie缺少ttwid已回退未登录",
        "anonymous": "未登录",
        "app_api": "移动端接口",
    }
    auth_mode = str(stream_info.get("auth_mode") or "").strip()
    if auth_mode in auth_labels:
        parts.append(f"鉴权={auth_labels[auth_mode]}")

    return "，".join(parts)


class DouyinResolver:
    def __init__(self, cookie_provider=None, *, warning_cooldown_seconds: float = COOKIE_WARNING_COOLDOWN_SECONDS):
        self.cookie_provider = cookie_provider
        self.warning_cooldown_seconds = max(0.0, float(warning_cooldown_seconds))
        self._warning_last_logged: dict[tuple[str, str, str], float] = {}

    def _read_cookie(self) -> str:
        if self.cookie_provider is None:
            return ""
        try:
            return _clean_douyin_cookie(self.cookie_provider())
        except Exception as exc:
            logging.getLogger("douyincut.live-monitor").warning(
                "读取本机抖音 Cookie 失败，改用未登录模式解析直播流：%s",
                _sanitize_stream_error(exc),
            )
            return ""

    def _log_cookie_warning(self, url: str, cookie: str, kind: str, message: str, *args):
        cookie_hash = hashlib.sha256(cookie.encode("utf-8", "ignore")).hexdigest()[:12] if cookie else ""
        key = (url, cookie_hash, kind)
        now = time.monotonic()
        last = self._warning_last_logged.get(key)
        if last is not None and now - last < self.warning_cooldown_seconds:
            return
        self._warning_last_logged[key] = now
        logging.getLogger("douyincut.live-monitor").warning(message, *args)

    def _clear_cookie_warnings(self, url: str):
        for key in [k for k in self._warning_last_logged if k[0] == url]:
            self._warning_last_logged.pop(key, None)

    @staticmethod
    async def _fetch_once(streamget_mod, url: str, *, cookie: str = ""):
        live = streamget_mod.DouyinLiveStream(cookies=cookie) if cookie else streamget_mod.DouyinLiveStream()
        try:
            if "v.douyin.com" in url:
                raw = await live.fetch_app_stream_data(url=url)
            else:
                raw = await live.fetch_web_stream_data(url=url)
        except Exception as exc:
            # streamget raises `Exception(json_data["prompts"])` when Douyin's
            # web/enter returns empty room data with a prompt like "直播已结束".
            if _is_douyin_offline_prompt_error(exc):
                logging.getLogger("douyincut.live-monitor").debug(
                    "直播间解析返回已下播提示（%s），按未开播处理",
                    str(exc).strip(),
                )
                is_short_link = "v.douyin.com" in url
                room_id = "" if is_short_link else urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
                live_url = "" if is_short_link else url
                raw = {"status": 4, "live_url": live_url}
                if room_id:
                    raw["room_id"] = room_id
                return raw, SimpleNamespace(
                    is_live=False,
                    anchor_name="",
                    live_url=live_url,
                    flv_url=None,
                    record_url=None,
                )
            raise
        data = await live.fetch_stream_url(raw, None)
        return raw, data

    async def resolve(self, url: str, *, use_cookie: bool = True, allow_anonymous_fallback: bool = True):
        try:
            import streamget
        except ImportError as exc:
            raise RuntimeError("缺少抖音直播解析依赖，请运行 uv sync") from exc

        is_short_link = "v.douyin.com" in url
        cookie = self._read_cookie() if use_cookie else ""
        auth_mode = "app_api" if is_short_link else "anonymous"
        active_cookie = ""
        if use_cookie and cookie:
            if "ttwid=" in cookie:
                active_cookie = cookie
                auth_mode = "app_api" if is_short_link else "cookie"
            else:
                self._log_cookie_warning(
                    url, cookie, "missing_ttwid",
                    "本机保存的抖音 Cookie 缺少 ttwid 字段，无法用于 Web 原画拉流，已回退未登录模式（请在设置中重新登录抖音以获取完整 Cookie）",
                )
                auth_mode = "app_api" if is_short_link else "anonymous_missing_ttwid"
                if not allow_anonymous_fallback:
                    return {
                        "is_live": False,
                        "stream_url": None,
                        "anchor_name": "",
                        "room_id": "",
                        "stream_info": {"auth_mode": auth_mode},
                    }

        raw = None
        data = None
        if active_cookie:
            try:
                raw, data = await self._fetch_once(streamget, url, cookie=active_cookie)
                stream_candidate = getattr(data, "flv_url", None) or getattr(data, "record_url", None)
                if bool(getattr(data, "is_live", False)) and not stream_candidate:
                    self._log_cookie_warning(
                        url, active_cookie, "empty_stream",
                        "使用本机抖音 Cookie 解析到已开播但未返回可用流地址，正在回退未登录模式重试",
                    )
                    if not allow_anonymous_fallback:
                        return {
                            "is_live": True,
                            "stream_url": None,
                            "anchor_name": getattr(data, "anchor_name", "") or "",
                            "room_id": "",
                            "stream_info": {"auth_mode": "cookie_fallback_anonymous"},
                        }
                    raw, data = await self._fetch_once(streamget, url, cookie="")
                    auth_mode = "cookie_fallback_anonymous"
                else:
                    self._clear_cookie_warnings(url)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log_cookie_warning(
                    url, active_cookie, "cookie_error",
                    "使用本机抖音 Cookie 解析直播流失败，已回退未登录模式重试：%s",
                    _sanitize_stream_error(exc),
                )
                if not allow_anonymous_fallback:
                    return {
                        "is_live": False,
                        "stream_url": None,
                        "anchor_name": "",
                        "room_id": "",
                        "stream_info": {"auth_mode": "cookie_fallback_anonymous"},
                    }
                raw, data = await self._fetch_once(streamget, url, cookie="")
                auth_mode = "cookie_fallback_anonymous"
        else:
            raw, data = await self._fetch_once(streamget, url, cookie="")

        raw = raw or {}
        room_id = str(raw.get("id_str") or raw.get("id") or raw.get("room_id") or "")
        if not room_id:
            owner = raw.get("owner") or {}
            room_id = str(owner.get("web_rid") or owner.get("webRid") or "")
        if not room_id:
            live_url = str(raw.get("live_url") or getattr(data, "live_url", "") or "")
            room_id = urlparse(live_url).path.rstrip("/").rsplit("/", 1)[-1]
        # Prefer FLV over HLS: Douyin edge-sliced HLS playlists can switch PMT
        # mid-stream (e.g. h264 -> broken hevc 0x0 / NALU type 50), causing
        # FFmpeg stream-copy to drop the video track while audio keeps recording.
        stream_url = getattr(data, "flv_url", None) or getattr(data, "record_url", None)
        is_live = bool(getattr(data, "is_live", False))
        stream_info = (
            _extract_stream_info(raw, data, stream_url, auth_mode=auth_mode)
            if is_live and stream_url else None
        )
        return {
            "is_live": is_live,
            "stream_url": stream_url,
            "anchor_name": getattr(data, "anchor_name", "") or "",
            "room_id": room_id,
            "stream_info": stream_info,
        }


def probe_current_product(live, session_id: str, monitor_id: str, resolver,
                          stop_event: threading.Event, *, on_product_ready=None) -> bool:
    """Seed this session's current product from one catalog page, once per session.

    The room catalog is cached per monitor and reused across sessions, so a session
    otherwise only learns its current product from a WebSocket message. Reading
    `top_promotion` here means a host whose messages never arrive still gets a first
    lecture interval instead of a silently empty list.
    """
    if stop_event.is_set():
        return False
    if live.current_product(session_id) is not None:
        return False
    lookup = getattr(resolver, "lookup_current", None)
    if lookup is None:
        return False
    try:
        current = lookup()
    except Exception as exc:
        # The catalog refresh owns the visible error; this probe stays quiet so a
        # failed seed never reports a second, competing failure.
        logging.getLogger(__name__).debug("直播间当前商品探测失败 (%s)", type(exc).__name__)
        return False
    if stop_event.is_set() or not isinstance(current, (tuple, list)) or len(current) < 1:
        return False
    promotion_id = str(current[0] or "").strip()
    title = str(current[1] or "").strip() if len(current) > 1 else ""
    if not promotion_id:
        return False
    # Seeded at the session's start, matching the "first lecture starts when recording
    # started" rule. Any real message arrives later, so it always overwrites this seed
    # instead of being replaced by it.
    seeded_at = live.session_started(session_id) or time.time()
    resolved_name = title or live.product_name(monitor_id, promotion_id)
    if live.set_current_product(
        session_id, promotion_id=promotion_id,
        product_name=resolved_name,
        event_time=seeded_at, received_at=seeded_at,
    ) and on_product_ready is not None:
        on_product_ready(promotion_id, resolved_name)
    return True


def _safe_listener_exception(exc: Exception) -> str:
    if hasattr(exc, "stage"):
        return json.dumps({
            "type": type(exc).__name__,
            "stage": getattr(exc, "stage", ""),
            "http_status": getattr(exc, "status_code", None),
            "reason": str(exc)[:300],
        }, ensure_ascii=False)
    if isinstance(exc, ValueError) and str(exc):
        return f"商品事件会话准备失败：{str(exc)[:300]}"
    return f"商品事件会话准备失败：{type(exc).__name__}"


class LiveMonitorWorker:
    def __init__(self, settings: Settings, resolver=None, poll_seconds: int = POLL_SECONDS,
                 platform_watcher=None,
                 auto_reconnect_max_attempts: int = AUTO_RECONNECT_MAX_ATTEMPTS,
                 auto_reconnect_backoff_seconds: tuple[int | float, ...] = AUTO_RECONNECT_BACKOFF_SECONDS,
                 auto_reconnect_stable_seconds: int | float = AUTO_RECONNECT_STABLE_SECONDS):
        self.settings = settings
        self.store = Store(settings.database)
        self.live = LiveStore(self.store)
        self.resolver = resolver or DouyinResolver(cookie_provider=self._load_douyin_cookie)
        self.platform_watcher = platform_watcher or LiveProductAvailabilityWatcher(self.store)
        self.poll_seconds = poll_seconds
        self.auto_reconnect_max_attempts = max(0, int(auto_reconnect_max_attempts))
        self.auto_reconnect_backoff_seconds = tuple(auto_reconnect_backoff_seconds) or AUTO_RECONNECT_BACKOFF_SECONDS
        self.auto_reconnect_stable_seconds = max(0.0, float(auto_reconnect_stable_seconds))
        self.processes: dict[str, tuple[subprocess.Popen, str]] = {}
        self.pending_recording_stops: dict[str, tuple[str, float]] = {}
        self._pending_stream_info: dict[str, dict | None] = {}
        self.product_threads: dict[str, tuple[threading.Thread, threading.Event, str]] = {}
        self.product_clients: dict[str, object] = {}
        self.product_catalogs: dict[str, ProductCatalogRefresher] = {}
        self.product_retry_state: dict[str, dict] = {}
        self.reconnect_state: dict[str, dict] = {}
        self.last_check: dict[str, float] = {}
        self.seen_controls: dict[str, float] = {}
        self.segment_probe_retry_at: dict[str, float] = {}
        # Rooms already announced for the current broadcast; cleared when a room is seen offline.
        self.notified_live: set[str] = set()
        self._recover_interrupted_sessions()

    def _recover_interrupted_sessions(self):
        with self.store.connection() as conn:
            rows = conn.execute("SELECT s.id,s.monitor_id,s.ffmpeg_pid FROM live_sessions s WHERE s.status='recording'").fetchall()
            for row in rows:
                pid = row["ffmpeg_pid"]
                if pid:
                    try:
                        if os.name == "nt":
                            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                           capture_output=True, timeout=10)
                        else:
                            os.kill(pid, 15)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                recovered_at = time.time()
                conn.execute("UPDATE live_sessions SET status='failed',ended=?,end_time_source='recovery_check' WHERE id=?",
                             (recovered_at, row["id"]))
                conn.execute("UPDATE live_segments SET status='failed',ended=? WHERE session_id=? AND status='recording'",
                             (recovered_at, row["id"]))
                conn.execute("UPDATE live_product_periods SET ended=MAX(?,started) "
                             "WHERE session_id=? AND ended IS NULL",
                             (recovered_at, row["id"]))
                conn.execute("UPDATE live_monitors SET current_session_id=NULL,live_state='unknown',updated=? WHERE id=?",
                             (recovered_at, row["monitor_id"]))
                conn.execute("UPDATE live_monitors SET retry_blocked=1 WHERE id=?", (row["monitor_id"],))

    def _load_douyin_cookie(self) -> str:
        try:
            return str(self.store.get("config", "douyin_cookie").get("value") or "")
        except KeyError:
            return ""

    @staticmethod
    def _callable_supports_param(fn, param_name: str) -> bool:
        if fn is None:
            return False
        try:
            return param_name in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _with_fallback_auth_mode(resolved: dict, auth_mode: str) -> dict:
        updated = dict(resolved)
        info = dict(resolved.get("stream_info") or {})
        info["auth_mode"] = auth_mode
        updated["stream_info"] = info
        return updated

    async def _resolve(self, url: str, *, use_cookie: bool = False, allow_anonymous_fallback: bool = True):
        resolve_fn = getattr(self.resolver, "resolve", None)
        if self._callable_supports_param(resolve_fn, "use_cookie"):
            kwargs = {"use_cookie": use_cookie}
            if self._callable_supports_param(resolve_fn, "allow_anonymous_fallback"):
                kwargs["allow_anonymous_fallback"] = allow_anonymous_fallback
            return await resolve_fn(url, **kwargs)
        return await resolve_fn(url)

    async def _resolve_for_recording(self, url: str, fallback_resolved: dict) -> dict:
        # Routine 20s liveness polling stays anonymous to protect the Douyin cookie.
        # Only upgrade to an authenticated origin stream when actually starting or
        # reconnecting a recording.
        if "v.douyin.com" in url and fallback_resolved.get("stream_url"):
            return fallback_resolved
        if not self._callable_supports_param(self._resolve, "use_cookie"):
            return fallback_resolved
        if not self._callable_supports_param(getattr(self.resolver, "resolve", None), "use_cookie"):
            return fallback_resolved
        if not _clean_douyin_cookie(self._load_douyin_cookie()):
            return fallback_resolved
        try:
            upgraded = await asyncio.wait_for(
                self._resolve(url, use_cookie=True, allow_anonymous_fallback=False),
                timeout=8,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.getLogger("douyincut.live-monitor").warning(
                "开录前使用本机抖音 Cookie 获取原画流失败，已沿用未登录流开录：%s",
                _sanitize_stream_error(exc),
            )
            if fallback_resolved.get("stream_url"):
                return self._with_fallback_auth_mode(fallback_resolved, "cookie_fallback_anonymous")
            return fallback_resolved

        if isinstance(upgraded, dict) and upgraded.get("is_live") and upgraded.get("stream_url"):
            return upgraded

        fallback_auth = ((upgraded or {}).get("stream_info") or {}).get("auth_mode") or "cookie_fallback_anonymous"
        if fallback_auth not in ("anonymous_missing_ttwid", "cookie_fallback_anonymous"):
            fallback_auth = "cookie_fallback_anonymous"
        if fallback_resolved.get("stream_url"):
            return self._with_fallback_auth_mode(fallback_resolved, fallback_auth)
        return upgraded if isinstance(upgraded, dict) else fallback_resolved

    def _start_recorder(self, monitor: dict, stream_url: str, stream_info: dict | None = None):
        if stream_info is None:
            stream_info = self._pending_stream_info.pop(monitor["id"], None)
        else:
            self._pending_stream_info.pop(monitor["id"], None)
        session_id = new_id("session")
        directory = self.settings.data_dir / "recordings" / "live" / monitor["id"] / session_id
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", monitor["name"]).strip(" ._")[:60] or "douyin"
        prefix = f"{safe_name}_{datetime.now():%Y%m%d-%H%M%S}"
        pattern = directory / f"{prefix}-%06d.ts"
        segment_list = directory / "segments.csv"
        input_options = (
            ["-rw_timeout", "15000000", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
            if stream_url.lower().startswith(("http://", "https://")) else []
        )
        args = [self.settings.ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
                *input_options,
                "-i", stream_url, "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-f", "segment", "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1",
                "-segment_list", str(segment_list), "-segment_list_type", "csv",
                "-segment_format", "mpegts", str(pattern)]
        process = None
        try:
            # Persist before exposing the child process to the loop.
            with self.store.connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if not conn.execute("SELECT 1 FROM live_monitors WHERE id=?", (monitor["id"],)).fetchone():
                    return
                directory.mkdir(parents=True, exist_ok=True)
                with (directory / "ffmpeg.log").open("ab") as stderr_handle:
                    process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                               stderr=stderr_handle,
                                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                now = time.time()
                conn.execute("INSERT INTO live_sessions(id,monitor_id,status,started,ffmpeg_pid) VALUES(?,?,'recording',?,?)",
                             (session_id, monitor["id"], now, process.pid))
                conn.execute("UPDATE live_monitors SET current_session_id=?,live_state='recording',last_checked=?,error=NULL,updated=? WHERE id=?",
                             (session_id, now, now, monitor["id"]))
                # A manual start covers this broadcast only; auto recording keeps its own flag.
                conn.execute("UPDATE live_monitor_controls SET record_requested=0,record_held=0 WHERE monitor_id=?",
                             (monitor["id"],))
        except BaseException:
            if process is not None:
                process.terminate()
                process.wait(timeout=5)
            raise
        self.processes[monitor["id"]] = (process, session_id)
        stream_details = _format_stream_log_details(stream_url, stream_info)
        logging.getLogger("douyincut.live-monitor").info(
            "开始录制直播间：%s（session=%s，%s，pid=%s）",
            monitor.get("name") or monitor["id"], session_id, stream_details, process.pid,
        )
        self._start_python_product_listener(monitor, session_id)

    def _stop_product_listener(self, monitor_id: str):
        managed = self.product_threads.get(monitor_id)
        if managed is None:
            return True
        thread, stop_event, session_id = managed
        stop_event.set()
        client = self.product_clients.get(monitor_id)
        if client is not None:
            client.stop()
        if thread.is_alive():
            thread.join(timeout=10)
        if thread.is_alive():
            return False
        self._mark_listener_stopped(session_id, monitor_id)
        self.product_threads.pop(monitor_id, None)
        return True

    def _mark_listener_stopped(self, session_id: str, monitor_id: str):
        """Record why listening ended without erasing a real connection error.

        The previous code wrote an unconditional empty `stopped`, so a session whose
        listener had failed showed neither a list nor any explanation.
        """
        detail = self.live.listener_detail(session_id, monitor_id)
        if not self.live.mark_product_listener_stopped(session_id, detail):
            self.live.set_product_listener_state(session_id, "stopped", detail)

    def _start_python_product_listener(self, monitor: dict, session_id: str, *, refresh_catalog: bool = False):
        if not self._stop_product_listener(monitor["id"]):
            raise RuntimeError("旧商品连接尚未结束，请稍后重试")
        stop_event = threading.Event()
        self.live.set_product_listener_state(session_id, "preparing", "正在准备 Python 商品消息连接")
        thread = threading.Thread(
            target=self._run_python_product_listener,
            args=(monitor["id"], session_id, monitor["url"], stop_event),
            kwargs={"refresh_catalog": refresh_catalog},
            name=f"douyin-products-{monitor['id']}",
            daemon=True,
        )
        self.product_threads[monitor["id"]] = (thread, stop_event, session_id)
        thread.start()

    def _process_product_listener_retries(self):
        for request in self.live.take_product_listener_retries():
            try:
                monitor = self.live.monitor(request["monitor_id"])
            except KeyError:
                continue
            session_id = request["session_id"]
            if monitor["current_session_id"] != session_id:
                continue
            if monitor["record_held"]:
                continue
            with self.store.connection() as conn:
                active = conn.execute(
                    "SELECT 1 FROM live_sessions WHERE id=? AND monitor_id=? AND status='recording'",
                    (session_id, monitor["id"]),
                ).fetchone()
            if not active:
                continue
            try:
                catalog = self.product_catalogs.get(monitor["id"])
                if not request["reconnect"] and catalog is not None:
                    catalog.request_refresh(requested_at=request["requested"])
                else:
                    retry = self.product_retry_state.get(monitor["id"])
                    if retry is not None:
                        retry["due"] = None
                    self._start_python_product_listener(
                        monitor, session_id, refresh_catalog=bool(request["refresh_catalog"])
                    )
            except Exception as exc:
                detail = f"商品监听重试失败：{type(exc).__name__}"
                self.live.set_product_listener_state(session_id, "error", detail)

    def _process_automatic_product_retry(self, monitor: dict, session_id: str):
        monitor_id = monitor["id"]
        managed = self.product_threads.get(monitor_id)
        if managed is not None and managed[2] != session_id:
            return
        thread = managed[0] if managed is not None else None
        now = time.monotonic()
        retry = self.product_retry_state.get(monitor_id)
        if retry is None or retry["session_id"] != session_id:
            retry = {"session_id": session_id, "failures": 0, "thread": object(), "due": None}
            self.product_retry_state[monitor_id] = retry
        if thread is not None and thread.is_alive():
            with self.store.connection() as conn:
                listener = conn.execute(
                    "SELECT status,updated FROM live_product_listener_state WHERE session_id=?", (session_id,)
                ).fetchone()
            if listener and listener["status"] == "listening" and time.time() - listener["updated"] >= PRODUCT_RETRY_STABLE_SECONDS:
                retry["failures"] = 0
            return
        if retry["thread"] is not thread:
            retry["thread"] = thread
            failures = retry["failures"]
            delay = 0 if failures == 0 else random.uniform(0.8, 1.0) * PRODUCT_RETRY_DELAYS[min(failures - 1, len(PRODUCT_RETRY_DELAYS) - 1)]
            retry["failures"] = failures + 1
            retry["due"] = now + delay
            detail = "商品连接中断，正在自动重试" if not delay else f"商品连接中断，自动重试等待中（间隔约 {math.ceil(delay)} 秒）"
            self.live.set_product_listener_state(session_id, "error", detail)
        if retry["due"] is not None and now >= retry["due"]:
            retry["due"] = None
            try:
                self._start_python_product_listener(monitor, session_id)
            except Exception as exc:
                retry["thread"] = object()
                self.live.set_product_listener_state(session_id, "error", f"商品监听重试失败：{type(exc).__name__}")

    def _run_python_product_listener(self, monitor_id: str, session_id: str,
                                     room_url: str, stop_event: threading.Event, *, refresh_catalog: bool = False):
        from ..douyin_product_events import DouyinProductEventClient, DouyinWebcastSessionPreparer
        from ..douyin_product_events.promotions import DouyinPromotionNameResolver

        client = None
        preparer = None
        failed = False
        try:
            try:
                cookie = self.store.get("config", "douyin_cookie")["value"]
            except KeyError:
                cookie = ""
            preparer = DouyinWebcastSessionPreparer(cookie=cookie)
            session = preparer.prepare(room_url)
        except Exception as exc:
            failed = True
            detail = _safe_listener_exception(exc)
            self.live.set_product_listener_state(session_id, "error", detail)
            return
        finally:
            if preparer is not None:
                preparer.close()

        if stop_event.is_set():
            self._mark_listener_stopped(session_id, monitor_id)
            return

        def notify_platform_product(promotion_id: str, product_name: str):
            if not stop_event.is_set() and product_name.strip():
                self.platform_watcher.schedule(monitor_id, session_id, promotion_id, product_name)

        self.live.set_product_listener_state(session_id, "connecting", "正在连接 Python 商品消息流")
        resolver = DouyinPromotionNameResolver(
            session.room, session.user_agent, session.cookie, timeout=8
        )
        catalog = ProductCatalogRefresher(
            self.live, monitor_id, session_id, resolver, stop_event, force=refresh_catalog,
            on_product_ready=notify_platform_product,
        )
        self.product_catalogs[monitor_id] = catalog

        def on_state(state: str, detail: str):
            if stop_event.is_set():
                return
            if state == "listening":
                catalog.on_listening()
            elif state in {"error", "disconnected"}:
                safe_detail = detail if state == "disconnected" else "WebSocket 客户端连接异常"
                message = f"Python 商品 WebSocket 连接异常：{safe_detail[:300]}"
                self.live.set_product_listener_state(session_id, "error", message)

        def on_product_observed(promotion_id: str):
            if not stop_event.is_set() and not self.live.product_name(monitor_id, promotion_id):
                catalog.request_missing(promotion_id)

        def on_current_product(event):
            if stop_event.is_set():
                return ""
            product_name = self.live.product_name(monitor_id, event.promotion_id)
            if self.live.set_current_product(
                session_id, promotion_id=event.promotion_id,
                event_time=event.event_time, received_at=event.received_at,
                product_name=product_name,
            ):
                notify_platform_product(event.promotion_id, product_name)
            if not product_name:
                catalog.request_missing(event.promotion_id)
            return product_name

        def on_event(event):
            if stop_event.is_set() or event.source != "live_shopping":
                return
            product_name = on_current_product(event)
            key = f"live-shopping:{event.message_id}:{event.promotion_id}"
            self.live.record_product_event(
                session_id, event_key=key, promotion_id=event.promotion_id,
                product_name=product_name,
                explain_type=event.explain_type, event_time=event.event_time,
                received_at=event.received_at, source="python_live_shopping",
            )
            if not product_name:
                # A fast catalog response may have finished before this event was inserted.
                resolved_name = self.live.product_name(monitor_id, event.promotion_id)
                if self.live.update_product_name(session_id, event.promotion_id, resolved_name):
                    notify_platform_product(event.promotion_id, resolved_name)

        try:
            catalog.tick()
            # Seeded before the message stream starts, stamped with the session start so
            # any real message is later and always overwrites it. Costs one request per
            # session; the catalog itself is still reused and never re-fetched.
            probe_current_product(
                self.live, session_id, monitor_id, resolver, stop_event,
                on_product_ready=notify_platform_product,
            )
            client = DouyinProductEventClient(
                on_event, on_current_product=on_current_product,
                on_product_observed=on_product_observed,
                on_state=on_state, include_samples=False,
            )
            self.product_clients[monitor_id] = client
            client.start_prepared(session)
            while not stop_event.wait(0.5):
                catalog.tick()
                websocket_thread = getattr(client, "_thread", None)
                if websocket_thread is not None and not websocket_thread.is_alive():
                    failed = True
                    detail = "Python 商品 WebSocket 监听已退出"
                    self.live.set_product_listener_state(session_id, "error", detail)
                    return
        except Exception as exc:
            failed = True
            detail = f"Python 商品监听启动失败：{type(exc).__name__}: {str(exc)[:300]}"
            self.live.set_product_listener_state(session_id, "error", detail)
        finally:
            stop_event.set()
            catalog.close()
            resolver.close()
            if self.product_catalogs.get(monitor_id) is catalog:
                self.product_catalogs.pop(monitor_id, None)
            if self.product_clients.get(monitor_id) is client:
                self.product_clients.pop(monitor_id, None)
            if client is not None:
                client.stop()
            if stop_event.is_set() and not failed:
                self._mark_listener_stopped(session_id, monitor_id)

    @staticmethod
    def _segment_list_duration_us(path: Path) -> int | None:
        list_path = path.parent / "segments.csv"
        if not list_path.is_file():
            return None
        try:
            text = list_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for row in csv.reader(text.splitlines()):
            if len(row) < 3 or row[0].strip() != path.name:
                continue
            try:
                span = float(row[2]) - float(row[1])
            except ValueError:
                continue
            if span > 0:
                return round(span * 1_000_000)
        return None

    def _probe_sealed_segment(self, session_id: str, path: Path, index: int, size: int, *,
                              timeout: int = 60, force: bool = False):
        key = str(path.resolve())
        if not force and time.monotonic() < self.segment_probe_retry_at.get(key, 0):
            return
        duration_us = None
        try:
            from ..media.processing import probe
            info = probe(path, self.settings, timeout=timeout)
            # Prefer the primary video stream duration over container duration so per-segment
            # B-frame audio lead offsets never accumulate into timeline drift across long sessions.
            duration_us = info.get("video_duration_us")
            if duration_us is None:
                duration_us = self._segment_list_duration_us(path)
            if duration_us is None:
                duration_us = info["duration_us"]
        except Exception as exc:
            self.segment_probe_retry_at[key] = time.monotonic() + SEGMENT_PROBE_RETRY_SECONDS
            logging.getLogger("douyincut.live-monitor").warning(
                "录制媒体块时长探测失败，将重试：session=%s segment=%s %s: %s",
                session_id, index, type(exc).__name__, str(exc)[:300])
        else:
            self.segment_probe_retry_at.pop(key, None)
        self.live.upsert_segment(session_id, path, index,
                                 "completed" if duration_us is not None else "failed", size, duration_us)

    def _retry_unknown_segment_duration(self):
        # Repair current recording metadata in the worker, never during a GET.
        # At most one sealed file per idle cycle; bad files cannot starve later files.
        with self.store.connection() as conn:
            rows = conn.execute(
                "SELECT g.session_id,g.path,g.segment_index FROM live_segments g "
                "JOIN live_sessions s ON s.id=g.session_id "
                "WHERE s.status!='recording' AND g.status IN ('completed','failed','importing','imported') "
                "AND g.duration_us IS NULL ORDER BY s.started DESC,g.segment_index").fetchall()
        root = (self.settings.data_dir / "recordings" / "live").resolve()
        for row in rows:
            path = Path(row["path"]).resolve()
            if not path.is_relative_to(root) or time.monotonic() < self.segment_probe_retry_at.get(str(path), 0):
                continue
            try:
                if not path.is_file() or not (size := path.stat().st_size):
                    continue
            except OSError:
                continue
            self._probe_sealed_segment(row["session_id"], path, row["segment_index"], size, timeout=5)
            break

    def _scan_segments(self, monitor_id: str, session_id: str, final: bool = False):
        directory = self.settings.data_dir / "recordings" / "live" / monitor_id / session_id
        files = sorted(path for path in directory.glob("*.ts")
                       if not path.name.startswith("商品片段_"))
        if not files:
            return
        states = self.live.session_segment_states(session_id)
        for file_index, path in enumerate(files):
            active = not final and file_index == len(files) - 1
            index = int(path.stem.rsplit("-", 1)[-1])
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                # A sealed segment can be deleted after directory enumeration.
                continue
            known = states.get(str(path.resolve()))
            if known and known["status"] == "deleted":
                continue
            if (not active and known and known["duration_us"] is not None
                    and known["status"] in {"completed", "importing", "imported", "failed"}):
                if size != known["size_bytes"]:
                    self.live.refresh_sealed_size(known["id"], known["size_bytes"], size)
                continue
            if active:
                if known and known["status"] == "recording" and known["size_bytes"] == size:
                    continue
                self.live.upsert_segment(session_id, path, index + 1, "recording", size)
            else:
                self._probe_sealed_segment(session_id, path, index + 1, size, force=final)

    @staticmethod
    def _stop_process(process: subprocess.Popen):
        if process.poll() is not None:
            return
        try:
            if process.stdin:
                process.stdin.write(b"q\n")
                process.stdin.flush()
            process.wait(timeout=20)
        except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def _sanitize_ffmpeg_log(self, monitor_id: str, session_id: str):
        log_path = self.settings.data_dir / "recordings" / "live" / monitor_id / session_id / "ffmpeg.log"
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        sanitized = re.sub(r"https?://[^\s'\"<>]+", "<stream-url>", text)
        if sanitized != text:
            try:
                log_path.write_text(sanitized, encoding="utf-8")
            except OSError:
                pass
        return sanitized

    def _ffmpeg_exit_detail(self, monitor_id: str, session_id: str, returncode: int | None):
        detail = f"录制进程退出（退出码 {returncode if returncode is not None else '未知'}）"
        text = self._sanitize_ffmpeg_log(monitor_id, session_id)
        if text.strip():
            # Keep the monitor error compact while retaining the useful log tail.
            detail += f"：{' '.join(text.strip().split())[-800:]}"
        return detail

    @staticmethod
    def _compose_monitor_error(detail: str, suffix: str) -> str:
        full = f"{detail}；{suffix}"
        if len(full) <= 1000:
            return full
        budget = max(0, 1000 - len(suffix) - 1)
        return f"{detail[:budget]}；{suffix}"

    @staticmethod
    def _format_delay_seconds(delay: int | float) -> str:
        value = float(delay)
        return str(int(value)) if value.is_integer() else f"{value:g}"

    def _end_recorder(self, monitor: dict, status: str, *, now: float | None = None,
                      allow_reconnect: bool = False):
        monitor_id = monitor["id"]
        managed = self.processes.get(monitor_id)
        if not managed:
            return
        process, session_id = managed
        if monitor_id not in self.pending_recording_stops:
            self._stop_process(process)
            self.pending_recording_stops[monitor_id] = (status, time.time())
        status, ended = self.pending_recording_stops[monitor_id]
        self.product_retry_state.pop(monitor_id, None)
        returncode = process.poll()
        self._stop_product_listener(monitor_id)
        sanitized_log = self._sanitize_ffmpeg_log(monitor_id, session_id)
        self._scan_segments(monitor_id, session_id, final=True)
        abnormal = status == "error" and returncode != 0
        self.live.stop_session(monitor_id, session_id, "failed" if abnormal else "stopped", ended=ended)
        room_label = monitor.get("name") or monitor_id
        log_summary = " ".join(sanitized_log.strip().split())[-300:] if sanitized_log.strip() else ""
        live_logger = logging.getLogger("douyincut.live-monitor")
        if abnormal:
            detail = self._ffmpeg_exit_detail(monitor_id, session_id, returncode)
            try:
                current_monitor = self.live.monitor(monitor_id)
            except KeyError:
                current_monitor = monitor
            prev_state = self.reconnect_state.get(monitor_id)
            manual_broadcast = bool(
                (prev_state and prev_state.get("manual_broadcast"))
                or (not current_monitor["auto_record"] and current_monitor["record_requested"])
            )
            wants_recording = (
                current_monitor["auto_record"] or current_monitor["record_requested"] or manual_broadcast
            ) and not current_monitor["record_held"]
            if allow_reconnect and wants_recording and self.auto_reconnect_max_attempts > 0:
                attempts = int(prev_state["attempts"]) if prev_state else 0
                if attempts < self.auto_reconnect_max_attempts:
                    next_attempt = attempts + 1
                    delay = self.auto_reconnect_backoff_seconds[
                        min(next_attempt - 1, len(self.auto_reconnect_backoff_seconds) - 1)
                    ]
                    retry_base = now if now is not None else time.time()
                    delay_text = self._format_delay_seconds(delay)
                    message = self._compose_monitor_error(
                        detail,
                        f"将在 {delay_text} 秒后自动重连（第 {next_attempt}/{self.auto_reconnect_max_attempts} 次）",
                    )
                    self.reconnect_state[monitor_id] = {
                        "attempts": next_attempt,
                        "next_retry_at": retry_base + delay,
                        "last_error": detail,
                        "pending_error": message,
                        "session_id": None,
                        "session_started": None,
                        "manual_broadcast": manual_broadcast,
                    }
                    live_logger.error(
                        "直播录制异常退出：%s（session=%s，退出码=%s），将在 %s 秒后自动重连（第 %d/%d 次）%s",
                        room_label, session_id, returncode, delay_text,
                        next_attempt, self.auto_reconnect_max_attempts,
                        f"：{log_summary}" if log_summary else "",
                    )
                    self.live.set_monitor_state(monitor_id, "error", message, retry_blocked=False)
                else:
                    self.reconnect_state.pop(monitor_id, None)
                    message = self._compose_monitor_error(
                        detail,
                        f"连续自动重连 {self.auto_reconnect_max_attempts} 次后仍失败，直播间离线后恢复自动录制，当前直播可手动开始录制",
                    )
                    live_logger.error(
                        "直播录制连续自动重连 %d 次后仍失败，已停止自动重连：%s（session=%s，退出码=%s）%s",
                        self.auto_reconnect_max_attempts, room_label, session_id, returncode,
                        f"：{log_summary}" if log_summary else "",
                    )
                    self.live.set_monitor_state(monitor_id, "error", message, retry_blocked=True)
                    if current_monitor["notify_offline"] or current_monitor["notify_live"]:
                        self._notify_reconnect_exhausted(current_monitor, session_id=session_id)
            else:
                self.reconnect_state.pop(monitor_id, None)
                live_logger.error("直播录制异常退出：%s（session=%s，退出码=%s）%s",
                                  room_label, session_id, returncode,
                                  f"：{log_summary}" if log_summary else "")
                self.live.set_monitor_state(
                    monitor_id, "error",
                    self._compose_monitor_error(detail, "直播间离线后恢复自动录制，当前直播可手动开始录制"),
                    retry_blocked=True,
                )
        elif status == "error":
            self.reconnect_state.pop(monitor_id, None)
            if log_summary:
                live_logger.warning("直播录制进程已结束（含 FFmpeg 诊断输出）：%s（session=%s，退出码=%s）：%s",
                                    room_label, session_id, returncode, log_summary)
            else:
                live_logger.info("直播录制进程正常结束：%s（session=%s，退出码=%s）",
                                 room_label, session_id, returncode)
            self.live.set_monitor_state(monitor_id, "live", retry_blocked=False)
        else:
            self.reconnect_state.pop(monitor_id, None)
            if status == "manual":
                self.live.set_monitor_state(monitor_id, "live")
            if log_summary:
                live_logger.warning("直播录制已停止（含 FFmpeg 诊断输出）：%s（session=%s，原因=%s）：%s",
                                    room_label, session_id, status, log_summary)
            else:
                live_logger.info("直播录制已停止：%s（session=%s，原因=%s）",
                                 room_label, session_id, status)
        self.pending_recording_stops.pop(monitor_id)
        self.processes.pop(monitor_id)

    def _notify_live(self, monitor: dict, *, session_id: str | None = None):
        from .notifications import show_toast
        action = {"kind": "live-monitoring", "roomId": monitor["id"]}
        if session_id:
            action["sessionId"] = session_id
        show_toast(
            f"{monitor['name'] or '抖音直播间'} 开播了",
            "正在自动录制" if monitor["auto_record"] and not monitor["retry_blocked"]
            else "点击打开 DouyinCut 直播监控可开始录制",
            action=action,
        )

    def _notify_offline(self, monitor: dict, *, session_id: str | None = None):
        from .notifications import show_toast
        action = {"kind": "live-monitoring", "roomId": monitor["id"]}
        if session_id:
            action["sessionId"] = session_id
        show_toast(
            f"{monitor['name'] or '抖音直播间'} 已下播",
            "本场直播录制已结束并完成收尾",
            action=action,
        )

    def _notify_reconnect_exhausted(self, monitor: dict, *, session_id: str | None = None):
        from .notifications import show_toast
        action = {"kind": "live-monitoring", "roomId": monitor["id"]}
        if session_id:
            action["sessionId"] = session_id
        show_toast(
            f"{monitor['name'] or '抖音直播间'} 录制异常中断",
            f"连续自动重连 {self.auto_reconnect_max_attempts} 次后仍失败，当前直播可手动开始录制",
            action=action,
        )

    def run_once(self, now: float | None = None, stop: threading.Event | None = None):
        if stop and stop.is_set():
            return
        now = now if now is not None else time.time()
        self._process_product_listener_retries()
        monitors = self.live.all_monitors()
        known_ids = {item["id"] for item in monitors}
        for stale_id in list(self.reconnect_state):
            if stale_id not in known_ids and stale_id not in self.processes:
                self.reconnect_state.pop(stale_id, None)
        for monitor in monitors:
            if stop and stop.is_set():
                break
            monitor_id = monitor["id"]
            active = self.processes.get(monitor_id)
            pending_stop = self.pending_recording_stops.get(monitor_id)
            if active:
                process, session_id = active
                if pending_stop:
                    self._end_recorder(
                        monitor, pending_stop[0], now=now,
                        allow_reconnect=(pending_stop[0] == "error"),
                    )
                    if pending_stop[0] == "manual":
                        continue
                    monitor = self.live.monitor(monitor_id)
                elif monitor["record_held"]:
                    # A manual stop takes effect on the next loop instead of waiting for the poll.
                    self._end_recorder(monitor, "manual", now=now, allow_reconnect=False)
                    continue
                elif process.poll() is not None:
                    self._end_recorder(monitor, "error", now=now, allow_reconnect=True)
                    monitor = self.live.monitor(monitor_id)
                else:
                    self._scan_segments(monitor_id, session_id)
                    self._process_automatic_product_retry(monitor, session_id)
                    state = self.reconnect_state.get(monitor_id)
                    if state is None or state.get("session_id") != session_id:
                        self.reconnect_state[monitor_id] = {
                            "attempts": int(state["attempts"]) if state else 0,
                            "next_retry_at": None,
                            "last_error": state.get("last_error", "") if state else "",
                            "pending_error": "",
                            "session_id": session_id,
                            "session_started": now,
                            "manual_broadcast": bool(state.get("manual_broadcast")) if state else False,
                        }
                    else:
                        if monitor["record_requested"]:
                            state["attempts"] = 0
                        session_started = state.get("session_started")
                        if (state["attempts"] > 0 and session_started is not None
                                and now - session_started >= self.auto_reconnect_stable_seconds):
                            state["attempts"] = 0
                            state["last_error"] = ""
                            logging.getLogger("douyincut.live-monitor").info(
                                "直播录制稳定运行达到 %d 秒，重置自动重连计数：%s（session=%s）",
                                int(self.auto_reconnect_stable_seconds),
                                monitor.get("name") or monitor_id, session_id,
                            )
            elif monitor["record_requested"] or monitor["record_held"]:
                self.reconnect_state.pop(monitor_id, None)

            reconnect = self.reconnect_state.get(monitor_id)
            reconnect_due = bool(
                monitor_id not in self.processes
                and reconnect is not None
                and reconnect.get("next_retry_at") is not None
                and now >= reconnect["next_retry_at"]
            )
            # A settings change, start / stop request, or due reconnect is checked right away instead of waiting for the poll.
            requested = (
                pending_stop is not None
                or reconnect_due
                or monitor["updated_controls"] != self.seen_controls.get(monitor_id)
            )
            if not requested and now - self.last_check.get(monitor_id, 0) < self.poll_seconds:
                continue
            self.seen_controls[monitor_id] = monitor["updated_controls"]
            self.last_check[monitor_id] = now
            try:
                # Network calls can block for 30+ seconds; use a shorter timeout so exit is responsive.
                async def resolve_with_timeout():
                    return await asyncio.wait_for(self._resolve(monitor["url"]), timeout=8)
                resolved = asyncio.run(resolve_with_timeout())
                is_live = bool(resolved.get("is_live"))
                ended_session_id = self.processes[monitor_id][1] if (not is_live and monitor_id in self.processes) else None
                if not is_live and monitor_id in self.processes:
                    self._end_recorder(monitor, "offline", now=now, allow_reconnect=False)
                if not self.live.set_liveness(monitor_id, is_live):
                    continue
                if not monitor["name"] and resolved.get("anchor_name"):
                    self.live.set_auto_name(monitor_id, resolved["anchor_name"])
                    monitor = self.live.monitor(monitor_id)
                if not is_live:
                    was_live = monitor["is_live"] is True
                    self.notified_live.discard(monitor_id)
                    self.reconnect_state.pop(monitor_id, None)
                    self.live.clear_broadcast_requests(monitor_id)
                    self.live.set_monitor_state(monitor_id, "offline", retry_blocked=False)
                    if was_live and monitor["notify_offline"]:
                        self._notify_offline(monitor, session_id=ended_session_id)
                    continue
                if monitor_id not in self.notified_live:
                    self.notified_live.add(monitor_id)
                    if monitor["notify_live"]:
                        self._notify_live(monitor)
                reconnect = self.reconnect_state.get(monitor_id)
                waiting_reconnect = bool(
                    reconnect is not None
                    and reconnect.get("next_retry_at") is not None
                    and now < reconnect["next_retry_at"]
                )
                wants_recording = (
                    monitor["auto_record"]
                    or monitor["record_requested"]
                    or bool(reconnect and reconnect.get("manual_broadcast"))
                ) and not monitor["record_held"]
                if monitor_id in self.processes:
                    self.live.set_monitor_state(monitor_id, "recording")
                elif not wants_recording:
                    self.reconnect_state.pop(monitor_id, None)
                    self.live.set_monitor_state(monitor_id, "live")
                elif waiting_reconnect:
                    self.live.set_monitor_state(
                        monitor_id, "error",
                        reconnect.get("pending_error") or monitor["error"],
                        retry_blocked=False,
                    )
                elif monitor["retry_blocked"]:
                    detail = monitor["error"] or "录制曾中断"
                    if "当前直播可手动开始录制" not in detail:
                        detail += "；当前直播可手动开始录制"
                    self.live.set_monitor_state(monitor_id, "error",
                                                detail, retry_blocked=True)
                else:
                    resolved = asyncio.run(self._resolve_for_recording(monitor["url"], resolved))
                    if not resolved.get("stream_url"):
                        if reconnect is not None and reconnect.get("next_retry_at") is not None:
                            reconnect["next_retry_at"] = now + self.poll_seconds
                        self.live.set_monitor_state(monitor_id, "error", "直播间已开播，但暂时无法解析媒体流地址")
                        continue
                    is_reconnect = bool(reconnect and reconnect.get("attempts", 0) > 0)
                    manual_broadcast = bool(
                        (reconnect and reconnect.get("manual_broadcast"))
                        or (not monitor["auto_record"] and monitor["record_requested"])
                    )
                    self._pending_stream_info[monitor_id] = resolved.get("stream_info")
                    try:
                        self._start_recorder(monitor, resolved["stream_url"])
                    finally:
                        self._pending_stream_info.pop(monitor_id, None)
                    active_after = self.processes.get(monitor_id)
                    if active_after is not None:
                        started_session_id = active_after[1]
                        self.reconnect_state[monitor_id] = {
                            "attempts": int(reconnect["attempts"]) if is_reconnect else 0,
                            "next_retry_at": None,
                            "last_error": reconnect.get("last_error", "") if is_reconnect else "",
                            "pending_error": "",
                            "session_id": started_session_id,
                            "session_started": now,
                            "manual_broadcast": manual_broadcast,
                        }
                        if is_reconnect:
                            logging.getLogger("douyincut.live-monitor").info(
                                "自动重连成功，继续录制直播间：%s（session=%s，第 %d/%d 次重连）",
                                monitor.get("name") or monitor_id,
                                started_session_id,
                                reconnect["attempts"],
                                self.auto_reconnect_max_attempts,
                            )
            except Exception as exc:
                if is_database_busy(exc):
                    raise
                reconnect = self.reconnect_state.get(monitor_id)
                if reconnect is not None and reconnect.get("next_retry_at") is not None and now >= reconnect["next_retry_at"]:
                    reconnect["next_retry_at"] = now + self.poll_seconds
                self.live.set_liveness(monitor_id, None)
                self.live.set_monitor_state(monitor_id, "error", f"{type(exc).__name__}: {exc}")

        if not self.processes and not (stop and stop.is_set()):
            self._retry_unknown_segment_duration()

    def run(self, stop=None):
        stop = stop if stop is not None else threading.Event()
        try:
            while not stop.is_set():
                try:
                    self.run_once(stop=stop)
                except Exception:
                    logging.getLogger("douyincut.live-monitor").exception("Live monitor cycle failed")
                stop.wait(1)
        except KeyboardInterrupt:
            pass
        for monitor_id in list(self.processes):
            monitor = self.live.monitor(monitor_id)
            self._end_recorder(monitor, "offline")
            self.live.set_monitor_state(monitor_id, "unknown")
        for monitor_id in list(self.product_threads):
            self._stop_product_listener(monitor_id)
        self.platform_watcher.close()


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    from ..core.logs import configure_logging
    configure_logging("live_monitor")
    settings = Settings.from_env()
    settings.prepare()
    worker = LiveMonitorWorker(settings)
    worker.run_once() if args.once else worker.run()


if __name__ == "__main__":
    main()
