"""Storage usage breakdown and category-based cleanup for the work directory."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .core.logs import ACTIVE_JOB_STATES
from .core.storage import Store

DEFAULT_RETENTION_DAYS = 7
SECONDS_PER_DAY = 24 * 60 * 60
_VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".avi", ".wmv", ".flv", ".ts", ".m4v", ".webm", ".mpeg", ".mpg"}
_JOB_ID = re.compile(r"job_[0-9a-f]{32}")
_COVER_TEMP = re.compile(r"^(job_[0-9a-f]{32})\.(?:source\.(?:png|jpg|webp)|tmp\.jpg)$")

CLEANABLE_CATEGORIES = (
    "temp_cache",
    "live_recordings",
    "live_unimported_clips",
    "cover_images",
    "projects_unedited",
    "projects_edited",
    "live_history_records",
    "external_originals",
)

CATEGORY_META: tuple[dict, ...] = (
    {
        "id": "live_recordings",
        "label": "直播原始录制（TS）",
        "description": "已结束场次的整场录屏源文件；清理不影响已切分的商品片段和已导入项目，但无法再回原场次补切",
        "risk": "medium",
        "default_selected": False,
        "cleanable": True,
        "color": "#3b82f6",
    },
    {
        "id": "live_unimported_clips",
        "label": "未导入的商品片段",
        "description": "直播切分及跨场次合并生成的 MP4 中尚未导入剪辑的片段及记录",
        "risk": "medium",
        "default_selected": False,
        "cleanable": True,
        "color": "#8b5cf6",
    },
    {
        "id": "projects_unedited",
        "label": "未剪辑视频项目",
        "description": "已导入但尚未生成粗剪方案的视频项目、导入副本（含切分源 MP4）、转写与任务记录",
        "risk": "high",
        "default_selected": False,
        "cleanable": True,
        "color": "#f59e0b",
    },
    {
        "id": "projects_edited",
        "label": "已剪辑 / 已出草稿项目",
        "description": "已有粗剪方案或剪映草稿的视频项目及本地素材与预览（已生成的独立剪映草稿目录会保留）",
        "risk": "high",
        "default_selected": False,
        "cleanable": True,
        "color": "#ef4444",
    },
    {
        "id": "temp_cache",
        "label": "预览与中间缓存",
        "description": "ASR 分析临时文件、未被引用的预览与历史导出、非活动任务与录制日志，可随时安全清理",
        "risk": "safe",
        "default_selected": True,
        "cleanable": True,
        "color": "#10b981",
    },
    {
        "id": "cover_images",
        "label": "图片与封面缓存",
        "description": "平台参考图缓存、本地参考图与已生成的 3:4 封面原图/成品（跳过活动封面与草稿任务）",
        "risk": "low",
        "default_selected": False,
        "cleanable": True,
        "color": "#ec4899",
    },
    {
        "id": "live_history_records",
        "label": "到期直播场次记录",
        "description": "清理已结束历史场次的讲解区间、商品事件与场次目录记录（始终保留直播间监控配置与平台绑定）",
        "risk": "high",
        "default_selected": False,
        "cleanable": True,
        "color": "#6366f1",
    },
    {
        "id": "system_database",
        "label": "数据库与系统配置",
        "description": "工作目录数据库、身份标识与应用运行日志（不可清理）",
        "risk": "none",
        "default_selected": False,
        "cleanable": False,
        "color": "#64748b",
    },
)


class StorageCleanupSnapshotChanged(Exception):
    """The eligible storage entries changed after the user saw the preview."""


@dataclass
class FileEntry:
    path: Path
    stat_info: os.stat_result
    category: str
    eligible: bool
    owner_id: str | None = None


@dataclass
class ExternalOriginalEntry:
    path: Path
    stat_info: os.stat_result
    identity: tuple[int, int] | str
    asset_id: str
    project_name: str
    project_category: str


@dataclass
class StoragePlan:
    root: Path
    retention_days: int
    cutoff: float | None
    files: dict[Path, FileEntry] = field(default_factory=dict)
    total_bytes: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    total_files: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    eligible_bytes: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    eligible_files: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    eligible_records: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    eligible_segment_ids: set[str] = field(default_factory=set)
    eligible_unimported_clips: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    eligible_project_ids: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    eligible_session_ids: set[str] = field(default_factory=set)
    external_originals: list[ExternalOriginalEntry] = field(default_factory=list)
    active_asset_ids: set[str] = field(default_factory=set)
    retained_asset_paths: set[str] = field(default_factory=set)
    asset_records: dict[str, dict] = field(default_factory=dict)
    snapshot_id: str = ""


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _safe_stat(path: Path) -> os.stat_result | None:
    try:
        for part in (*reversed(path.parents), path):
            if _is_link(part):
                return None
        return path.lstat()
    except OSError:
        return None


def _abs_path(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        return None
    return Path(os.path.abspath(str(candidate)))


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _same_file(path: Path, info: os.stat_result, root: Path | None) -> bool:
    current = _safe_stat(path)
    if current is None or not stat.S_ISREG(current.st_mode):
        return False
    if root is not None and not path.is_relative_to(root):
        return False
    return _identity(current) == _identity(info)


def _original_matches(path: Path, info: os.stat_result, identity: tuple[int, int] | str) -> bool:
    if not isinstance(identity, str):
        return identity == (info.st_dev, info.st_ino)
    try:
        with path.open("rb") as source:
            current = os.fstat(source.fileno())
            if _identity(current) != _identity(info):
                return False
            return hashlib.file_digest(source, "sha256").hexdigest() == identity
    except OSError:
        return False


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _walk_managed_files(root: Path) -> list[tuple[Path, os.stat_result]]:
    found: list[tuple[Path, os.stat_result]] = []
    if not root.is_dir() or _is_link(root):
        return found
    for directory, subdirs, filenames in os.walk(root, followlinks=False):
        parent = Path(directory)
        subdirs[:] = [name for name in subdirs if not _is_link(parent / name)]
        for filename in filenames:
            path = parent / filename
            try:
                if _is_link(path):
                    continue
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    found.append((Path(os.path.abspath(str(path))), info))
            except OSError:
                continue
    return found


def _build_plan(conn, root: Path, *, retention_days: int, now: float) -> StoragePlan:
    cutoff = None if retention_days == 0 else now - retention_days * SECONDS_PER_DAY
    plan = StoragePlan(root=root, retention_days=retention_days, cutoff=cutoff)

    def is_old(ts: float | None) -> bool:
        if cutoff is None:
            return True
        return ts is not None and ts <= cutoff

    # 1. Inspect jobs to identify all active tasks and referenced paths/segments.
    job_rows = conn.execute("SELECT id, kind, state, payload, result, created, updated FROM jobs").fetchall()
    active_job_ids: set[str] = set()
    active_asset_ids: set[str] = set()
    active_segment_ids: set[str] = set()
    active_session_ids: set[str] = set()
    active_clip_ids: set[str] = set()
    active_paths: set[str] = set()
    jobs_by_asset: dict[str, list[dict]] = defaultdict(list)
    export_job_asset: dict[str, str] = {}

    for row in job_rows:
        job_id = row["id"]
        payload = json.loads(row["payload"]) if row["payload"] else {}
        result = json.loads(row["result"]) if row["result"] else {}
        is_active = row["state"] in ACTIVE_JOB_STATES
        asset_id = payload.get("asset_id") or result.get("asset_id")
        if isinstance(asset_id, str) and asset_id:
            jobs_by_asset[asset_id].append(dict(row))
            if row["kind"] in ("preview", "export"):
                export_job_asset[job_id] = asset_id
        if row["kind"] == "finecut":
            for source in payload.get("request", {}).get("sources", []):
                aid = source.get("id")
                if aid and aid != asset_id:
                    jobs_by_asset[aid].append(dict(row))
                    if is_active:
                        active_asset_ids.add(aid)
        if is_active:
            active_job_ids.add(job_id)
            if isinstance(asset_id, str) and asset_id:
                active_asset_ids.add(asset_id)
            if isinstance(payload.get("session_id"), str):
                active_session_ids.add(payload["session_id"])
            if isinstance(payload.get("live_segment_id"), str):
                active_segment_ids.add(payload["live_segment_id"])
            if isinstance(payload.get("live_product_clip_id"), str):
                active_clip_ids.add(payload["live_product_clip_id"])
            if isinstance(payload.get("merge_clip_id"), str):
                active_clip_ids.add(payload["merge_clip_id"])
            if isinstance(payload.get("cross_merge_clip_id"), str):
                active_clip_ids.add(payload["cross_merge_clip_id"])
            for window in payload.get("windows", []) if isinstance(payload.get("windows"), list) else []:
                if isinstance(window, dict):
                    if isinstance(window.get("segment_id"), str):
                        active_segment_ids.add(window["segment_id"])
                    if isinstance(window.get("session_id"), str):
                        active_session_ids.add(window["session_id"])
            for container in (payload, result):
                if isinstance(container, dict):
                    for key in ("path", "cover_path", "reference_path", "target_path", "video_path"):
                        p = _abs_path(container.get(key))
                        if p:
                            active_paths.add(_norm(p))
                    for ref_path in container.get("reference_paths", []) if isinstance(container.get("reference_paths"), list) else []:
                        p = _abs_path(ref_path)
                        if p:
                            active_paths.add(_norm(p))

    plan.active_asset_ids = active_asset_ids

    # 2. Inspect projects (assets, plans, exports, candidates, transcripts).
    object_rows = conn.execute("SELECT rowid, kind, id, revision, body, created FROM objects WHERE kind<>'config'").fetchall()
    assets: dict[str, dict] = {}
    plans_by_asset: dict[str, list[dict]] = defaultdict(list)
    plan_to_asset: dict[str, str] = {}
    exports_by_plan: dict[str, list[dict]] = defaultdict(list)
    export_paths_by_asset: dict[str, set[str]] = defaultdict(set)
    referenced_export_paths: set[str] = set()
    object_counts_by_asset: dict[str, int] = defaultdict(int)
    project_latest_ts: dict[str, float] = defaultdict(float)

    for row in object_rows:
        kind, oid, created = row["kind"], row["id"], float(row["created"])
        body = json.loads(row["body"])
        if kind == "asset":
            assets[oid] = {"id": oid, "body": body, "created": created}
            object_counts_by_asset[oid] += 1
            project_latest_ts[oid] = max(project_latest_ts[oid], created)
        elif kind == "project":
            object_counts_by_asset[oid] += 1
            project_latest_ts[oid] = max(project_latest_ts[oid], created)
        elif kind == "plan":
            clips = body.get("clips") or []
            src = clips[0].get("source_asset_id") if clips and isinstance(clips[0], dict) else None
            if isinstance(src, str) and src:
                plans_by_asset[src].append({"id": oid, "body": body, "created": created})
                plan_to_asset[oid] = src
                object_counts_by_asset[src] += 1
                project_latest_ts[src] = max(project_latest_ts[src], created)
        elif kind == "transcript":
            src = (body.get("segment") or {}).get("source_asset_id")
            if isinstance(src, str) and src:
                object_counts_by_asset[src] += 1
        elif kind == "candidate":
            src = body.get("source_asset_id")
            if isinstance(src, str) and src:
                object_counts_by_asset[src] += 1
        elif kind == "export":
            pid = body.get("plan_id")
            if isinstance(pid, str) and pid:
                exports_by_plan[pid].append({"id": oid, "body": body, "created": created})
            for key in ("path", "video_path"):
                p = _abs_path(body.get(key))
                if p:
                    referenced_export_paths.add(_norm(p))

    for pid, export_list in exports_by_plan.items():
        aid = plan_to_asset.get(pid)
        if not aid:
            continue
        for item in export_list:
            object_counts_by_asset[aid] += 1
            project_latest_ts[aid] = max(project_latest_ts[aid], item["created"])
            for key in ("path", "video_path"):
                p = _abs_path(item["body"].get(key))
                if p:
                    export_paths_by_asset[aid].add(_norm(p))

    # Map every asset's jobs and preview folders.
    for aid, job_list in jobs_by_asset.items():
        for job in job_list:
            project_latest_ts[aid] = max(project_latest_ts[aid], float(job["updated"]))
            object_counts_by_asset[aid] += 1

    # Also match plans -> jobs (preview / export / jianying / cover).
    for row in job_rows:
        payload = json.loads(row["payload"]) if row["payload"] else {}
        pid = payload.get("plan_id")
        if isinstance(pid, str) and pid in plan_to_asset:
            aid = plan_to_asset[pid]
            project_latest_ts[aid] = max(project_latest_ts[aid], float(row["updated"]))
            if row["state"] in ACTIVE_JOB_STATES:
                active_asset_ids.add(aid)
            if row["kind"] in ("preview", "export"):
                export_job_asset[row["id"]] = aid

    # Determine each project's category (projects_unedited vs projects_edited) & eligibility.
    asset_path_owner: dict[str, tuple[str, str, bool]] = {}  # norm_path -> (category, asset_id, eligible)
    project_preview_dir_owner: dict[str, tuple[str, str, bool]] = {}  # norm_dir -> (category, asset_id, eligible)

    for aid, info in assets.items():
        body = info["body"]
        has_plans = bool(plans_by_asset.get(aid))
        cat = "projects_edited" if has_plans else "projects_unedited"
        src_path = _abs_path(body.get("path"))
        src_stat = _safe_stat(src_path) if src_path else None
        ts = project_latest_ts[aid]
        if src_stat is not None:
            ts = max(ts, src_stat.st_mtime)
        eligible = (aid not in active_asset_ids) and is_old(ts)
        plan.asset_records[aid] = {
            "category": cat,
            "eligible": eligible,
            "name": body.get("name") or aid,
            "path": src_path,
            "record_count": object_counts_by_asset[aid],
        }
        if eligible:
            plan.eligible_project_ids[cat].add(aid)
            plan.eligible_records[cat] += object_counts_by_asset[aid]
        if src_path and src_path.is_relative_to(root):
            asset_path_owner[_norm(src_path)] = (cat, aid, eligible)
            if not eligible:
                plan.retained_asset_paths.add(_norm(src_path))
        preview_asset = Path(os.path.abspath(str(root / "previews" / "assets" / f"{aid}.mp4")))
        asset_path_owner[_norm(preview_asset)] = (cat, aid, eligible)
        for ep in export_paths_by_asset.get(aid, set()):
            project_preview_dir_owner[ep] = (cat, aid, eligible)

        # Register external original videos (outside work directory).
        original = _abs_path(body.get("original_path")) or (src_path if src_path and not src_path.is_relative_to(root) else None)
        if original and not original.is_relative_to(root) and original.suffix.lower() in _VIDEO_SUFFIXES:
            orig_id = tuple(body["original_file_id"]) if body.get("original_file_id") else body.get("sha256")
            orig_stat = _safe_stat(original)
            if orig_id and orig_stat and stat.S_ISREG(orig_stat.st_mode) and _original_matches(original, orig_stat, orig_id):
                if eligible and is_old(orig_stat.st_mtime):
                    plan.external_originals.append(ExternalOriginalEntry(
                        path=original,
                        stat_info=orig_stat,
                        identity=orig_id,
                        asset_id=aid,
                        project_name=body.get("name") or aid,
                        project_category=cat,
                    ))

    for job_id, aid in export_job_asset.items():
        if aid in plan.asset_records:
            rec = plan.asset_records[aid]
            for folder in ("previews", "exports"):
                folder_path = Path(os.path.abspath(str(root / folder / f"export_{job_id}")))
                project_preview_dir_owner[_norm(folder_path)] = (rec["category"], aid, rec["eligible"])

    # 3. Inspect live sessions, segments, and product clips.
    has_live = _table_exists(conn, "live_sessions")
    recording_session_ids: set[str] = set()
    segments_by_path: dict[str, dict] = {}
    unimported_clips_by_path: dict[str, tuple[str, dict]] = {}  # norm_path -> (table, row)
    session_rows: dict[str, dict] = {}

    if has_live:
        for row in conn.execute("SELECT * FROM live_sessions"):
            s = dict(row)
            session_rows[s["id"]] = s
            if s["status"] == "recording":
                recording_session_ids.add(s["id"])
                active_session_ids.add(s["id"])

        for row in conn.execute("SELECT * FROM live_segments"):
            seg = dict(row)
            if seg["status"] in ("recording", "importing"):
                active_segment_ids.add(seg["id"])
                active_session_ids.add(seg["session_id"])
            p = _abs_path(seg["path"])
            if p:
                segments_by_path[_norm(p)] = seg
                converted = p.with_name(f"{p.stem}_剪辑源.mp4")
                segments_by_path[_norm(converted)] = seg

        clip_tables = ["live_segment_product_clips"]
        if _table_exists(conn, "live_merged_product_clips"):
            clip_tables.append("live_merged_product_clips")
        if _table_exists(conn, "live_cross_session_merged_clips"):
            clip_tables.append("live_cross_session_merged_clips")

        for table in clip_tables:
            for row in conn.execute(f"SELECT * FROM {table}"):
                clip = dict(row)
                if clip["status"] in ("processing", "importing"):
                    active_clip_ids.add(clip["id"])
                    if "session_id" in clip and clip["session_id"]:
                        active_session_ids.add(clip["session_id"])
                elif clip["status"] in ("completed", "failed"):
                    p = _abs_path(clip["path"])
                    if p:
                        unimported_clips_by_path[_norm(p)] = (table, clip)
                    else:
                        # Record with missing file can still be eligible if expired.
                        ts = clip.get("created") or clip.get("end") or 0
                        if is_old(ts) and clip["id"] not in active_clip_ids:
                            plan.eligible_unimported_clips[table].append(clip["id"])
                            plan.eligible_records["live_unimported_clips"] += 1

        # Determine expired live sessions for `live_history_records`.
        for sid, s in session_rows.items():
            if sid in active_session_ids or s["status"] == "recording":
                continue
            ts = float(s["ended"] or s["started"])
            if not is_old(ts):
                continue
            plan.eligible_session_ids.add(sid)
            # Count database rows belonging to this session.
            rec_count = 1
            for tbl in ("live_segments", "live_product_events", "live_product_periods",
                        "live_segment_product_clips", "live_merged_product_clips",
                        "live_session_current_product", "live_session_product_catalog_state",
                        "live_product_listener_state", "live_product_listener_retries"):
                if _table_exists(conn, tbl):
                    rec_count += conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE session_id=?", (sid,)).fetchone()[0]
            plan.eligible_records["live_history_records"] += rec_count

    # 4. Walk every regular file in the work directory and assign it to exactly ONE category.
    live_root = Path(os.path.abspath(str(root / "recordings" / "live")))
    imports_root = Path(os.path.abspath(str(root / "recordings" / "imports")))
    analysis_root = Path(os.path.abspath(str(root / "analysis")))
    previews_root = Path(os.path.abspath(str(root / "previews")))
    clip_cache_root = Path(os.path.abspath(str(root / "previews" / "clip-cache")))
    exports_root = Path(os.path.abspath(str(root / "exports")))
    covers_root = Path(os.path.abspath(str(root / "covers")))
    logs_root = Path(os.path.abspath(str(root / "logs")))
    db_root = Path(os.path.abspath(str(root / "database")))
    runtime_logs_root = Path(os.path.abspath(str(root / "runtime-logs")))

    def find_project_dir_owner(path: Path):
        for candidate in (path, *path.parents):
            if candidate == root:
                break
            hit = project_preview_dir_owner.get(_norm(candidate))
            if hit is not None:
                return hit
        return None

    for path, info in _walk_managed_files(root):
        np = _norm(path)
        size = info.st_size
        mtime = info.st_mtime
        in_active_paths = np in active_paths

        # System & database files are always read-only.
        if (path.parent == root or path.is_relative_to(db_root) or path.is_relative_to(runtime_logs_root)):
            cat, eligible, owner_id = "system_database", False, None

        # Files directly owned by an existing project (asset.path / previews/assets/<id>.mp4).
        elif np in asset_path_owner:
            cat, owner_id, proj_eligible = asset_path_owner[np]
            eligible = proj_eligible and not in_active_paths

        # Files inside a project's preview/export directory.
        elif (path.is_relative_to(previews_root) or path.is_relative_to(exports_root)) and find_project_dir_owner(path) is not None:
            cat, owner_id, proj_eligible = find_project_dir_owner(path)
            jobs_in_path = _JOB_ID.findall(str(path))
            eligible = proj_eligible and not in_active_paths and not any(j in active_job_ids for j in jobs_in_path)

        # Cover images directory.
        elif path.is_relative_to(covers_root):
            cat = "cover_images"
            rel_parts = path.relative_to(covers_root).parts
            asset_folder = rel_parts[0] if rel_parts else ""
            owner_id = asset_folder or None
            jobs_in_name = _JOB_ID.findall(path.name)
            is_temp = bool(_COVER_TEMP.fullmatch(path.name))
            is_busy = (
                in_active_paths
                or asset_folder in active_asset_ids
                or any(j in active_job_ids for j in jobs_in_name)
            )
            if is_busy:
                eligible = False
            elif asset_folder not in assets or is_temp:
                eligible = is_old(mtime)
            else:
                eligible = is_old(mtime)

        # Analysis / Logs / Unreferenced Previews & Exports.
        elif path.is_relative_to(analysis_root) or path.is_relative_to(logs_root) or path.is_relative_to(previews_root) or path.is_relative_to(exports_root):
            cat = "temp_cache"
            owner_id = None
            jobs_in_path = _JOB_ID.findall(str(path))
            is_busy = in_active_paths or any(j in active_job_ids for j in jobs_in_path)
            if path.is_relative_to(clip_cache_root):
                rel_parts = path.relative_to(clip_cache_root).parts
                asset_folder = rel_parts[0] if rel_parts else ""
                if asset_folder and asset_folder in active_asset_ids:
                    is_busy = True
            if path.is_relative_to(logs_root):
                # Protect active product clip FFmpeg logs.
                if any(cid in path.name for cid in active_clip_ids):
                    is_busy = True
            eligible = (not is_busy) and is_old(mtime)

        # Orphan files under recordings/imports (not referenced by any asset).
        elif path.is_relative_to(imports_root):
            cat = "temp_cache"
            owner_id = None
            eligible = (not in_active_paths) and is_old(mtime)

        # Live recordings directory.
        elif path.is_relative_to(live_root):
            rel = path.relative_to(live_root).parts
            sess_id = rel[1] if len(rel) >= 2 and rel[1] != "cross_merged" else None
            if np in segments_by_path:
                seg = segments_by_path[np]
                cat = "live_recordings"
                owner_id = seg["id"]
                is_busy = (
                    in_active_paths
                    or seg["id"] in active_segment_ids
                    or seg["session_id"] in recording_session_ids
                    or seg["status"] in ("recording", "importing")
                )
                eligible = (not is_busy) and is_old(mtime)
                if eligible:
                    plan.eligible_segment_ids.add(seg["id"])
            elif np in unimported_clips_by_path:
                table, clip = unimported_clips_by_path[np]
                cat = "live_unimported_clips"
                owner_id = f"{table}:{clip['id']}"
                is_busy = in_active_paths or clip["id"] in active_clip_ids
                eligible = (not is_busy) and is_old(mtime)
                if eligible:
                    plan.eligible_unimported_clips[table].append(clip["id"])
                    plan.eligible_records["live_unimported_clips"] += 1
            elif path.name == "ffmpeg.log":
                cat = "temp_cache"
                owner_id = sess_id
                is_busy = in_active_paths or (sess_id in recording_session_ids)
                eligible = (not is_busy) and is_old(mtime)
            elif path.suffix.lower() == ".ts":
                cat = "live_recordings"
                owner_id = None
                is_busy = in_active_paths or (sess_id in active_session_ids)
                eligible = (not is_busy) and is_old(mtime)
            else:
                cat = "live_unimported_clips"
                owner_id = None
                is_busy = in_active_paths or (sess_id in active_session_ids)
                eligible = (not is_busy) and is_old(mtime)
        else:
            cat, eligible, owner_id = "system_database", False, None

        plan.files[path] = FileEntry(path=path, stat_info=info, category=cat, eligible=eligible, owner_id=owner_id)
        plan.total_bytes[cat] += size
        plan.total_files[cat] += 1
        if eligible:
            plan.eligible_bytes[cat] += size
            plan.eligible_files[cat] += 1

    # Add external originals stats separately (not part of managed work_dir bytes).
    for ext in plan.external_originals:
        plan.total_bytes["external_originals"] += ext.stat_info.st_size
        plan.total_files["external_originals"] += 1
        plan.eligible_bytes["external_originals"] += ext.stat_info.st_size
        plan.eligible_files["external_originals"] += 1

    # Deduplicate unimported clip ids.
    for table in list(plan.eligible_unimported_clips):
        plan.eligible_unimported_clips[table] = sorted(set(plan.eligible_unimported_clips[table]))

    # Compute deterministic snapshot_id covering all eligible files and records for this retention_days.
    digest = hashlib.sha256(json.dumps([retention_days]).encode())
    for path in sorted(plan.files):
        entry = plan.files[path]
        if entry.eligible:
            digest.update(json.dumps([entry.category, str(path), *_identity(entry.stat_info)]).encode())
    for cat in sorted(plan.eligible_project_ids):
        digest.update(json.dumps([cat, sorted(plan.eligible_project_ids[cat])]).encode())
    digest.update(json.dumps(["sessions", sorted(plan.eligible_session_ids)]).encode())
    digest.update(json.dumps(["segments", sorted(plan.eligible_segment_ids)]).encode())
    for table in sorted(plan.eligible_unimported_clips):
        digest.update(json.dumps([table, plan.eligible_unimported_clips[table]]).encode())
    for ext in sorted(plan.external_originals, key=lambda item: str(item.path)):
        digest.update(json.dumps(["external", str(ext.path), *_identity(ext.stat_info)]).encode())
    plan.snapshot_id = digest.hexdigest()
    return plan


def get_storage_overview(store: Store, data_dir: Path, *, retention_days: int = DEFAULT_RETENTION_DAYS,
                         now: float | None = None) -> dict:
    root = Path(os.path.abspath(str(data_dir)))
    now_ts = time.time() if now is None else now
    with store.connection() as conn:
        conn.execute("BEGIN")
        plan = _build_plan(conn, root, retention_days=retention_days, now=now_ts)

    try:
        usage = shutil.disk_usage(root)
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        disk_total, disk_free = 0, 0

    categories = []
    managed_total_bytes = 0
    for meta in CATEGORY_META:
        cid = meta["id"]
        t_bytes = plan.total_bytes[cid]
        managed_total_bytes += t_bytes
        categories.append({
            **meta,
            "total_bytes": t_bytes,
            "total_files": plan.total_files[cid],
            "eligible_bytes": plan.eligible_bytes[cid],
            "eligible_files": plan.eligible_files[cid],
            "eligible_records": plan.eligible_records[cid],
            "eligible_items": (
                len(plan.eligible_project_ids.get(cid, set())) if cid in ("projects_unedited", "projects_edited")
                else len(plan.eligible_session_ids) if cid == "live_history_records"
                else plan.eligible_files[cid]
            ),
        })

    external_originals = [
        {
            "path": str(item.path),
            "size_bytes": item.stat_info.st_size,
            "project_name": item.project_name,
            "project_category": item.project_category,
            "asset_id": item.asset_id,
        }
        for item in sorted(plan.external_originals, key=lambda entry: str(entry.path))
    ]

    return {
        "work_dir": str(root),
        "retention_days": retention_days,
        "disk_total_bytes": disk_total,
        "disk_free_bytes": disk_free,
        "managed_total_bytes": managed_total_bytes,
        "categories": categories,
        "external_originals": external_originals,
        "external_originals_bytes": plan.eligible_bytes["external_originals"],
        "snapshot_id": plan.snapshot_id,
    }


def _delete_project_records(conn, asset_ids: set[str]) -> int:
    if not asset_ids:
        return 0
    deleted = 0
    for asset_id in sorted(asset_ids):
        plan_rows = conn.execute(
            "SELECT id, body FROM objects WHERE kind='plan' "
            "AND json_extract(body,'$.clips[0].source_asset_id')=?",
            (asset_id,),
        ).fetchall()
        plan_ids = list(dict.fromkeys(row["id"] for row in plan_rows))
        product_ids = list(dict.fromkeys(
            json.loads(row["body"]).get("product_id")
            for row in plan_rows if json.loads(row["body"]).get("product_id")
        ))
        clauses = [
            "(kind IN ('import','analyze','cover') AND json_extract(payload,'$.asset_id')=?)",
            "(kind='import' AND json_extract(result,'$.asset_id')=?)",
        ]
        params: list[object] = [asset_id, asset_id]
        if plan_ids:
            marks = ",".join("?" * len(plan_ids))
            clauses.append(f"(kind IN ('preview','export','jianying','cover') AND json_extract(payload,'$.plan_id') IN ({marks}))")
            params.extend(plan_ids)
        job_ids = [row["id"] for row in conn.execute(
            f"SELECT id FROM jobs WHERE {' OR '.join(clauses)}", params
        ).fetchall()]
        if plan_ids:
            marks = ",".join("?" * len(plan_ids))
            deleted += conn.execute(
                f"DELETE FROM objects WHERE kind IN ('plan','export') AND (id IN ({marks}) OR json_extract(body,'$.plan_id') IN ({marks}))",
                (*plan_ids, *plan_ids),
            ).rowcount
            for pid in product_ids:
                still_used = conn.execute(
                    f"SELECT 1 FROM objects WHERE kind='plan' AND id NOT IN ({marks}) "
                    f"AND json_extract(body,'$.product_id')=? LIMIT 1",
                    (*plan_ids, pid),
                ).fetchone()
                if not still_used:
                    deleted += conn.execute("DELETE FROM objects WHERE kind='product' AND id=?", (pid,)).rowcount
        deleted += conn.execute(
            "DELETE FROM objects WHERE (kind IN ('asset','project') AND id=?) "
            "OR (kind='candidate' AND json_extract(body,'$.source_asset_id')=?) "
            "OR (kind='transcript' AND json_extract(body,'$.segment.source_asset_id')=?)",
            (asset_id, asset_id, asset_id),
        ).rowcount
        if job_ids:
            marks = ",".join("?" * len(job_ids))
            for table in ("attempts", "cloud_operations"):
                if _table_exists(conn, table):
                    deleted += conn.execute(f"DELETE FROM {table} WHERE job_id IN ({marks})", job_ids).rowcount
            for jid in job_ids:
                deleted += conn.execute(
                    "DELETE FROM cache WHERE key IN (?,?,?)",
                    (f"job-result:{jid}", f"roughcut-timestamps-v1:{jid}", f"roughcut-transcript:{jid}"),
                ).rowcount
            deleted += conn.execute(f"DELETE FROM jobs WHERE id IN ({marks})", job_ids).rowcount
        # Also remove clip monitoring records pointing to this deleted asset.
        for clip_table in ("live_segment_product_clips", "live_merged_product_clips", "live_cross_session_merged_clips"):
            if _table_exists(conn, clip_table):
                deleted += conn.execute(f"DELETE FROM {clip_table} WHERE asset_id=?", (asset_id,)).rowcount
    return deleted


def _delete_empty_dirs(root: Path, candidates: set[Path]) -> int:
    removed = 0
    protected_roots = {
        root,
        root / "analysis",
        root / "previews",
        root / "exports",
        root / "covers",
        root / "logs",
        root / "recordings",
        root / "recordings" / "imports",
        root / "recordings" / "live",
        root / "database",
        root / "runtime-logs",
    }
    protected_norms = {_norm(p) for p in protected_roots}
    all_dirs: set[Path] = set()
    for folder in candidates:
        current = folder
        while current.is_relative_to(root) and _norm(current) not in protected_norms:
            all_dirs.add(current)
            current = current.parent
    for folder in sorted(all_dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            if _is_link(folder) or not folder.is_dir():
                continue
            if (folder / "douyincut_draft.json").is_file():
                continue
            folder.rmdir()
            removed += 1
        except OSError:
            continue
    return removed


def execute_storage_cleanup(
    store: Store,
    data_dir: Path,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    categories: list[str],
    snapshot_id: str,
    now: float | None = None,
) -> dict:
    selected = {cat for cat in categories if cat in CLEANABLE_CATEGORIES}
    if not selected:
        raise ValueError("请至少选择一个要清理的分类")
    root = Path(os.path.abspath(str(data_dir)))
    now_ts = time.time() if now is None else now
    cutoff = None if retention_days == 0 else now_ts - retention_days * SECONDS_PER_DAY

    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = _build_plan(conn, root, retention_days=retention_days, now=now_ts)
        if plan.snapshot_id != snapshot_id:
            raise StorageCleanupSnapshotChanged

        # Collect managed files to delete based on selected categories.
        files_to_delete: dict[Path, FileEntry] = {}
        selected_project_ids: set[str] = set()
        for cat in ("projects_unedited", "projects_edited"):
            if cat in selected:
                selected_project_ids.update(plan.eligible_project_ids.get(cat, set()))

        for path, entry in plan.files.items():
            if entry.category == "cover_images" and entry.owner_id and entry.owner_id in selected_project_ids:
                # Deleting a project always cleans its non-active cover folder.
                files_to_delete[path] = entry
                continue
            if not entry.eligible:
                continue
            if entry.category in selected:
                files_to_delete[path] = entry

        # External original videos are deleted ONLY when explicitly selected AND their owning project is selected.
        external_to_delete: list[ExternalOriginalEntry] = []
        if "external_originals" in selected:
            for ext in plan.external_originals:
                if ext.asset_id in selected_project_ids:
                    external_to_delete.append(ext)

        deleted_files = 0
        retained_files = 0
        bytes_reclaimed = 0
        touched_dirs: set[Path] = set()
        failed_paths: set[str] = set()

        # Delete managed files first.
        for path in sorted(files_to_delete):
            entry = files_to_delete[path]
            try:
                if not _same_file(path, entry.stat_info, root):
                    retained_files += 1
                    failed_paths.add(_norm(path))
                    continue
                path.unlink()
            except OSError:
                retained_files += 1
                failed_paths.add(_norm(path))
            else:
                deleted_files += 1
                bytes_reclaimed += entry.stat_info.st_size
                touched_dirs.add(path.parent)

        # Delete external original videos only when their owning project had no retained files.
        for ext in external_to_delete:
            if retained_files:
                retained_files += 1
                continue
            try:
                if not _same_file(ext.path, ext.stat_info, None) or not _original_matches(ext.path, ext.stat_info, ext.identity):
                    retained_files += 1
                    continue
                ext.path.unlink()
            except OSError:
                retained_files += 1
            else:
                deleted_files += 1
                bytes_reclaimed += ext.stat_info.st_size

        deleted_records = 0

        # 1. Update live_segments status for deleted live recordings (keeps duration_us intact).
        if "live_recordings" in selected and _table_exists(conn, "live_segments"):
            for seg_id in sorted(plan.eligible_segment_ids):
                row = conn.execute("SELECT path FROM live_segments WHERE id=?", (seg_id,)).fetchone()
                if row and _norm(Path(row["path"])) not in failed_paths and not Path(row["path"]).exists():
                    conn.execute("UPDATE live_segments SET status='deleted', size_bytes=0 WHERE id=?", (seg_id,))

        # 2. Delete unimported product clip records whose files were removed (or already missing).
        if "live_unimported_clips" in selected:
            for table, clip_ids in plan.eligible_unimported_clips.items():
                if not _table_exists(conn, table):
                    continue
                for cid in clip_ids:
                    row = conn.execute(f"SELECT path FROM {table} WHERE id=?", (cid,)).fetchone()
                    if row and _norm(Path(row["path"])) in failed_paths:
                        continue
                    deleted_records += conn.execute(f"DELETE FROM {table} WHERE id=?", (cid,)).rowcount

        # 3. Delete selected expired projects (only if their own asset file wasn't locked/retained).
        if selected_project_ids:
            deletable_assets = set()
            for aid in selected_project_ids:
                asset_path = plan.asset_records[aid]["path"]
                if asset_path and _norm(asset_path) in failed_paths:
                    continue
                deletable_assets.add(aid)
            deleted_records += _delete_project_records(conn, deletable_assets)

        # 4. Delete expired live session history records (keeps live_monitors & platform bindings!).
        if "live_history_records" in selected and plan.eligible_session_ids and _table_exists(conn, "live_sessions"):
            # Refresh still-referenced asset paths so we never remove a retained project's file inside a session dir.
            still_referenced = {
                _norm(Path(row[0])) for row in conn.execute(
                    "SELECT json_extract(body,'$.path') FROM objects WHERE kind='asset'"
                ).fetchall() if row[0]
            }
            live_root = Path(os.path.abspath(str(root / "recordings" / "live")))
            for sid in sorted(plan.eligible_session_ids):
                sess = conn.execute("SELECT monitor_id FROM live_sessions WHERE id=?", (sid,)).fetchone()
                if sess is None:
                    continue
                session_dir = Path(os.path.abspath(str(live_root / sess["monitor_id"] / sid)))
                for tbl in ("live_segments", "live_segment_product_clips", "live_merged_product_clips",
                            "live_product_periods", "live_product_events", "live_session_current_product",
                            "live_session_product_catalog_state", "live_product_listener_state",
                            "live_product_listener_retries"):
                    if _table_exists(conn, tbl):
                        deleted_records += conn.execute(f"DELETE FROM {tbl} WHERE session_id=?", (sid,)).rowcount
                deleted_records += conn.execute("DELETE FROM live_sessions WHERE id=?", (sid,)).rowcount
                conn.execute(
                    "UPDATE live_monitors SET current_session_id=NULL WHERE id=? AND current_session_id=?",
                    (sess["monitor_id"], sid),
                )
                if session_dir.is_dir() and not _is_link(session_dir):
                    touched_dirs.add(session_dir)
                    # Clean any remaining unprotected non-media leftovers (e.g. stray temp files) inside deleted session dir.
                    for leftover in list(session_dir.rglob("*")):
                        if _is_link(leftover) or not leftover.is_file():
                            continue
                        if _norm(leftover) in still_referenced:
                            continue
                        if leftover in plan.files and not plan.files[leftover].eligible:
                            continue
                        if leftover in plan.files and plan.files[leftover].category not in selected:
                            continue
                        try:
                            size = leftover.stat().st_size
                            leftover.unlink()
                            deleted_files += 1
                            bytes_reclaimed += size
                            touched_dirs.add(leftover.parent)
                        except OSError:
                            retained_files += 1

        # 5. Remove empty directories left behind.
        deleted_directories = _delete_empty_dirs(root, touched_dirs)

    return {
        "deleted_files": deleted_files,
        "deleted_directories": deleted_directories,
        "retained_files": retained_files,
        "deleted_records": deleted_records,
        "bytes_reclaimed": bytes_reclaimed,
        "cutoff_timestamp": cutoff,
    }
