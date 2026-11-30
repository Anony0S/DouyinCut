from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path
from typing import Literal

from pydantic import Field

from ..core.domain import Model
from ..core.storage import Store

_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".m4v"})
_DRAFT_NAME_RE = re.compile(r"(DC_[A-Za-z0-9]+_[A-Za-z0-9]+_r\d+_[A-Za-z0-9]+)", re.IGNORECASE)
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_MAX_SCAN_DEPTH = 3
ACCOUNT_COLOR_PALETTE = (
    "#3b82f6",
    "#10b981",
    "#f59e0b",
    "#8b5cf6",
    "#ec4899",
    "#06b6d4",
    "#ef4444",
    "#6366f1",
)


def _normalize_color(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = raw.strip().lower()
    if not value:
        return None
    if not _COLOR_RE.match(value):
        raise ValueError("账号颜色格式无效，请使用 #RRGGBB 格式")
    return value


def _pick_default_color(used_colors: list[str]) -> str:
    counts = {color: 0 for color in ACCOUNT_COLOR_PALETTE}
    for color in used_colors:
        key = color.lower()
        if key in counts:
            counts[key] += 1
    return min(ACCOUNT_COLOR_PALETTE, key=lambda color: (counts[color], ACCOUNT_COLOR_PALETTE.index(color)))


def _norm_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _is_accessible_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _clean_monitor_ids(monitor_ids: list[str], valid_monitors: set[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in monitor_ids:
        item = raw.strip()
        if not item or item in seen:
            continue
        if item not in valid_monitors:
            raise ValueError("关联的直播间不存在，请刷新后重试")
        seen.add(item)
        result.append(item)
    return result


class PublishAccountRequest(Model):
    name: str = Field(min_length=1, max_length=60)
    monitor_ids: list[str] = Field(default_factory=list, max_length=100)
    color: str | None = Field(default=None, max_length=16)


class PublishFolderRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    name: str = Field(default="", max_length=80)
    default_account_id: str | None = Field(default=None, max_length=64)
    default_monitor_id: str | None = Field(default=None, max_length=64)


class PublishVideoStatusRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    status: Literal["pending", "published"]
    account_id: str | None = Field(default=None, max_length=64)


class PublishVideoOpenRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    reveal: bool = True


class PublishStore:
    def __init__(self, store: Store, data_dir: Path):
        self.store = store
        self.data_dir = data_dir
        with self.store.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS publish_accounts (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    monitor_ids TEXT NOT NULL DEFAULT '[]',
                    color TEXT NOT NULL DEFAULT '',
                    created REAL NOT NULL,
                    updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS publish_folders (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    path TEXT NOT NULL,
                    path_key TEXT NOT NULL UNIQUE,
                    default_account_id TEXT,
                    default_monitor_id TEXT,
                    created REAL NOT NULL,
                    updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS publish_records (
                    file_key TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    published_account_id TEXT,
                    published_account_name TEXT,
                    published_account_color TEXT,
                    published_at REAL,
                    published_file_size INTEGER,
                    published_file_mtime REAL,
                    updated REAL NOT NULL
                );
            """)
            account_cols = {row["name"] for row in conn.execute("PRAGMA table_info(publish_accounts)").fetchall()}
            if "color" not in account_cols:
                conn.execute("ALTER TABLE publish_accounts ADD COLUMN color TEXT NOT NULL DEFAULT ''")
            record_cols = {row["name"] for row in conn.execute("PRAGMA table_info(publish_records)").fetchall()}
            if "published_account_color" not in record_cols:
                conn.execute("ALTER TABLE publish_records ADD COLUMN published_account_color TEXT")

    def _monitors_map(self, conn) -> dict[str, dict]:
        try:
            rows = conn.execute(
                "SELECT id, name, live_state FROM live_monitors ORDER BY created ASC, id ASC"
            ).fetchall()
        except Exception:
            return {}
        return {
            row["id"]: {"id": row["id"], "name": row["name"], "live_state": row["live_state"]}
            for row in rows
        }

    def list_accounts(self) -> list[dict]:
        with self.store.connection() as conn:
            monitors = self._monitors_map(conn)
            rows = conn.execute(
                "SELECT id, name, monitor_ids, color, created, updated FROM publish_accounts ORDER BY created ASC, id ASC"
            ).fetchall()
            accounts: list[dict] = []
            assigned_colors: list[str] = []
            for row in rows:
                raw_ids = json.loads(row["monitor_ids"] or "[]")
                monitor_ids = [mid for mid in raw_ids if mid in monitors]
                color = (row["color"] or "").strip().lower()
                if not _COLOR_RE.match(color):
                    color = _pick_default_color(assigned_colors)
                    conn.execute("UPDATE publish_accounts SET color=? WHERE id=?", (color, row["id"]))
                assigned_colors.append(color)
                accounts.append({
                    "id": row["id"],
                    "name": row["name"],
                    "color": color,
                    "monitor_ids": monitor_ids,
                    "monitor_names": [monitors[mid]["name"] for mid in monitor_ids],
                    "created": row["created"],
                    "updated": row["updated"],
                })
        return accounts

    def create_account(self, body: PublishAccountRequest) -> dict:
        name = body.name.strip()
        if not name:
            raise ValueError("请输入抖音账号备注名称")
        requested_color = _normalize_color(body.color)
        now = time.time()
        account_id = f"acc_{secrets.token_hex(8)}"
        with self.store.connection() as conn:
            monitors = self._monitors_map(conn)
            monitor_ids = _clean_monitor_ids(body.monitor_ids, set(monitors))
            used = [
                str(row["color"] or "").strip().lower()
                for row in conn.execute("SELECT color FROM publish_accounts ORDER BY created ASC, id ASC").fetchall()
            ]
            color = requested_color or _pick_default_color(used)
            conn.execute(
                "INSERT INTO publish_accounts (id, name, monitor_ids, color, created, updated) VALUES (?, ?, ?, ?, ?, ?)",
                (account_id, name, json.dumps(monitor_ids, ensure_ascii=False), color, now, now),
            )
        return {
            "id": account_id,
            "name": name,
            "color": color,
            "monitor_ids": monitor_ids,
            "monitor_names": [monitors[mid]["name"] for mid in monitor_ids],
            "created": now,
            "updated": now,
        }

    def update_account(self, account_id: str, body: PublishAccountRequest) -> dict:
        name = body.name.strip()
        if not name:
            raise ValueError("请输入抖音账号备注名称")
        requested_color = _normalize_color(body.color)
        now = time.time()
        with self.store.connection() as conn:
            existing = conn.execute(
                "SELECT id, color, created FROM publish_accounts WHERE id=?", (account_id,)
            ).fetchone()
            if existing is None:
                raise KeyError(account_id)
            monitors = self._monitors_map(conn)
            monitor_ids = _clean_monitor_ids(body.monitor_ids, set(monitors))
            existing_color = str(existing["color"] or "").strip().lower()
            color = requested_color or (existing_color if _COLOR_RE.match(existing_color) else ACCOUNT_COLOR_PALETTE[0])
            conn.execute(
                "UPDATE publish_accounts SET name=?, monitor_ids=?, color=?, updated=? WHERE id=?",
                (name, json.dumps(monitor_ids, ensure_ascii=False), color, now, account_id),
            )
        return {
            "id": account_id,
            "name": name,
            "color": color,
            "monitor_ids": monitor_ids,
            "monitor_names": [monitors[mid]["name"] for mid in monitor_ids],
            "created": existing["created"],
            "updated": now,
        }

    def delete_account(self, account_id: str) -> dict:
        with self.store.connection() as conn:
            existing = conn.execute("SELECT id FROM publish_accounts WHERE id=?", (account_id,)).fetchone()
            if existing is None:
                raise KeyError(account_id)
            conn.execute(
                "UPDATE publish_folders SET default_account_id=NULL, updated=? WHERE default_account_id=?",
                (time.time(), account_id),
            )
            conn.execute("DELETE FROM publish_accounts WHERE id=?", (account_id,))
        return {"deleted": True, "id": account_id}

    def _validate_folder_path(self, raw_path: str) -> Path:
        text = raw_path.strip()
        if not text:
            raise ValueError("请选择剪映成片导出文件夹")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise ValueError("导出文件夹必须是绝对路径")
        try:
            exists = candidate.exists()
            is_dir = candidate.is_dir()
        except OSError:
            raise ValueError("无法访问所选文件夹，请检查磁盘或权限后重试") from None
        if exists and not is_dir:
            raise ValueError("所选路径不是文件夹，请选择导出目录")
        if not is_dir:
            raise ValueError("所选导出文件夹不存在，请检查路径后重试")
        return candidate.resolve()

    def _validate_folder_refs(
        self, conn, account_id: str | None, monitor_id: str | None
    ) -> tuple[str | None, str | None]:
        clean_account = (account_id or "").strip() or None
        clean_monitor = (monitor_id or "").strip() or None
        if clean_account is not None:
            row = conn.execute("SELECT 1 FROM publish_accounts WHERE id=?", (clean_account,)).fetchone()
            if row is None:
                raise ValueError("所选默认抖音账号不存在，请刷新后重试")
        if clean_monitor is not None:
            monitors = self._monitors_map(conn)
            if clean_monitor not in monitors:
                raise ValueError("所选关联主播（直播间）不存在，请刷新后重试")
        return clean_account, clean_monitor

    def list_folders(self) -> list[dict]:
        with self.store.connection() as conn:
            monitors = self._monitors_map(conn)
            accounts = {
                row["id"]: row["name"]
                for row in conn.execute("SELECT id, name FROM publish_accounts").fetchall()
            }
            rows = conn.execute(
                "SELECT id, name, path, default_account_id, default_monitor_id, created, updated "
                "FROM publish_folders ORDER BY created ASC, id ASC"
            ).fetchall()
        folders: list[dict] = []
        for row in rows:
            folder_path = Path(row["path"])
            account_id = row["default_account_id"] if row["default_account_id"] in accounts else None
            monitor_id = row["default_monitor_id"] if row["default_monitor_id"] in monitors else None
            folders.append({
                "id": row["id"],
                "name": row["name"],
                "path": row["path"],
                "exists": _is_accessible_dir(folder_path),
                "default_account_id": account_id,
                "default_account_name": accounts[account_id] if account_id else None,
                "default_monitor_id": monitor_id,
                "default_monitor_name": monitors[monitor_id]["name"] if monitor_id else None,
                "created": row["created"],
                "updated": row["updated"],
            })
        return folders

    def create_folder(self, body: PublishFolderRequest) -> dict:
        resolved = self._validate_folder_path(body.path)
        path_key = _norm_key(resolved)
        name = body.name.strip() or resolved.name or str(resolved)
        now = time.time()
        folder_id = f"pdir_{secrets.token_hex(8)}"
        with self.store.connection() as conn:
            dup = conn.execute("SELECT id FROM publish_folders WHERE path_key=?", (path_key,)).fetchone()
            if dup is not None:
                raise ValueError("该导出文件夹已在扫描列表中")
            account_id, monitor_id = self._validate_folder_refs(
                conn, body.default_account_id, body.default_monitor_id
            )
            conn.execute(
                "INSERT INTO publish_folders (id, name, path, path_key, default_account_id, default_monitor_id, created, updated) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (folder_id, name, str(resolved), path_key, account_id, monitor_id, now, now),
            )
        return next(item for item in self.list_folders() if item["id"] == folder_id)

    def update_folder(self, folder_id: str, body: PublishFolderRequest) -> dict:
        resolved = self._validate_folder_path(body.path)
        path_key = _norm_key(resolved)
        name = body.name.strip() or resolved.name or str(resolved)
        now = time.time()
        with self.store.connection() as conn:
            existing = conn.execute("SELECT id FROM publish_folders WHERE id=?", (folder_id,)).fetchone()
            if existing is None:
                raise KeyError(folder_id)
            dup = conn.execute(
                "SELECT id FROM publish_folders WHERE path_key=? AND id<>?", (path_key, folder_id)
            ).fetchone()
            if dup is not None:
                raise ValueError("该导出文件夹已在扫描列表中")
            account_id, monitor_id = self._validate_folder_refs(
                conn, body.default_account_id, body.default_monitor_id
            )
            conn.execute(
                "UPDATE publish_folders SET name=?, path=?, path_key=?, default_account_id=?, default_monitor_id=?, updated=? "
                "WHERE id=?",
                (name, str(resolved), path_key, account_id, monitor_id, now, folder_id),
            )
        return next(item for item in self.list_folders() if item["id"] == folder_id)

    def delete_folder(self, folder_id: str) -> dict:
        with self.store.connection() as conn:
            existing = conn.execute("SELECT id FROM publish_folders WHERE id=?", (folder_id,)).fetchone()
            if existing is None:
                raise KeyError(folder_id)
            conn.execute("DELETE FROM publish_folders WHERE id=?", (folder_id,))
        return {"deleted": True, "id": folder_id}

    def _load_draft_index(self, conn, monitors: dict[str, dict]) -> dict[str, dict]:
        rows = conn.execute(
            "SELECT id, payload, result, updated FROM jobs "
            "WHERE kind='jianying' AND state='succeeded' ORDER BY updated DESC, id DESC"
        ).fetchall()
        if not rows:
            return {}

        assets: dict[str, dict] = {}
        plans: dict[tuple[str, int], dict] = {}
        products: dict[str, dict] = {}
        drafts: dict[str, dict] = {}
        for row in conn.execute(
            "SELECT kind, id, revision, body FROM objects "
            "WHERE kind IN ('asset', 'plan', 'product', 'project_draft') ORDER BY revision ASC"
        ).fetchall():
            kind = row["kind"]
            body = json.loads(row["body"])
            if kind == "asset":
                assets[row["id"]] = body
            elif kind == "plan":
                plans[(row["id"], row["revision"])] = body
            elif kind == "product":
                products[row["id"]] = body
            elif kind == "project_draft":
                drafts[row["id"]] = body

        cover_by_id: dict[str, dict] = {}
        latest_cover_by_plan: dict[tuple[str, int], dict] = {}
        for row in conn.execute(
            "SELECT id, payload, result, updated FROM jobs "
            "WHERE kind='cover' AND state='succeeded' ORDER BY updated DESC, id DESC"
        ).fetchall():
            payload = json.loads(row["payload"] or "{}")
            result = json.loads(row["result"] or "{}")
            asset_id = payload.get("asset_id")
            cover_path = result.get("path")
            if not asset_id or not cover_path:
                continue
            path_obj = Path(cover_path)
            if not path_obj.is_file():
                continue
            info = {
                "cover_id": row["id"],
                "cover_path": str(path_obj.resolve()),
                "cover_url": f"/api/v1/assets/{asset_id}/covers/{row['id']}/media",
            }
            cover_by_id[row["id"]] = info
            plan_key = (str(payload.get("plan_id") or ""), int(payload.get("revision") or 0))
            if plan_key not in latest_cover_by_plan:
                latest_cover_by_plan[plan_key] = info

        index: dict[str, dict] = {}
        for row in rows:
            payload = json.loads(row["payload"] or "{}")
            result = json.loads(row["result"] or "{}")
            draft_name = str(result.get("draft_name") or "").strip()
            if not draft_name:
                continue
            key = draft_name.lower()
            if key in index:
                continue
            plan_id = str(payload.get("plan_id") or result.get("plan_id") or "")
            revision = int(payload.get("revision") or result.get("revision") or 1)
            plan = plans.get((plan_id, revision))
            asset_id = str(payload.get("asset_id") or "")
            if not asset_id and plan and plan.get("clips"):
                asset_id = str(plan["clips"][0].get("source_asset_id") or "")
            asset = assets.get(asset_id) if asset_id else None
            product = products.get(plan["product_id"]) if plan and plan.get("product_id") in products else None
            project_draft = drafts.get(asset_id) if asset_id else None
            draft_product_name = str(((project_draft or {}).get("draft") or {}).get("product_name") or "").strip()
            product_name = (
                draft_product_name
                or str((product or {}).get("name") or "").strip()
                or str((asset or {}).get("name") or "").strip()
                or None
            )
            monitor_id = (asset or {}).get("source_monitor_id")
            if monitor_id not in monitors:
                monitor_id = None
            cover_info = None
            payload_cover_id = payload.get("cover_id")
            if payload_cover_id and payload_cover_id in cover_by_id:
                cover_info = cover_by_id[payload_cover_id]
            elif (plan_id, revision) in latest_cover_by_plan:
                cover_info = latest_cover_by_plan[(plan_id, revision)]
            index[key] = {
                "draft_name": draft_name,
                "job_id": row["id"],
                "asset_id": asset_id or None,
                "plan_id": plan_id or None,
                "revision": revision,
                "product_name": product_name,
                "source_monitor_id": monitor_id,
                "source_monitor_name": monitors[monitor_id]["name"] if monitor_id else None,
                "cover_id": cover_info["cover_id"] if cover_info else None,
                "cover_url": cover_info["cover_url"] if cover_info else None,
                "cover_path": cover_info["cover_path"] if cover_info else None,
                "draft_duration_us": result.get("duration_us"),
            }
        return index

    def _scan_dir_videos(self, root: Path) -> list[Path]:
        found: list[Path] = []

        def walk(current: Path, depth: int):
            if depth > _MAX_SCAN_DEPTH:
                return
            try:
                entries = list(os.scandir(current))
            except OSError:
                return
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        walk(Path(entry.path), depth + 1)
                    elif entry.is_file(follow_symlinks=False):
                        path = Path(entry.path)
                        if path.suffix.lower() in _VIDEO_EXTENSIONS:
                            stat = entry.stat(follow_symlinks=False)
                            if stat.st_size > 0:
                                found.append(path)
                except OSError:
                    continue

        if _is_accessible_dir(root):
            walk(root, 0)
        return found

    def _validate_managed_video_path(self, raw_path: str) -> Path:
        text = raw_path.strip()
        if not text:
            raise ValueError("视频路径不能为空")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            raise ValueError("视频路径必须是绝对路径")
        try:
            resolved = candidate.resolve()
        except OSError:
            raise ValueError("无法解析视频文件路径") from None
        if resolved.suffix.lower() not in _VIDEO_EXTENSIONS:
            raise ValueError("不支持的视频文件格式")
        folders = self.list_folders()
        allowed = False
        for folder in folders:
            try:
                folder_root = Path(folder["path"]).resolve()
                if resolved.is_relative_to(folder_root):
                    allowed = True
                    break
            except OSError:
                continue
        if not allowed:
            raise ValueError("该视频不在已配置的剪映导出扫描目录中")
        if not resolved.is_file():
            raise ValueError("视频文件已移动或删除，请先刷新扫描")
        return resolved

    def overview(self) -> dict:
        scanned_at = time.time()
        with self.store.connection() as conn:
            monitors_map = self._monitors_map(conn)
            draft_index = self._load_draft_index(conn, monitors_map)
            record_rows = conn.execute(
                "SELECT file_key, status, published_account_id, published_account_name, published_account_color, "
                "published_at, published_file_size, published_file_mtime FROM publish_records"
            ).fetchall()
        records = {row["file_key"]: dict(row) for row in record_rows}
        accounts = self.list_accounts()
        folders = self.list_folders()

        accounts_by_id = {account["id"]: account for account in accounts}
        monitor_to_accounts: dict[str, list[str]] = {}
        for account in accounts:
            for monitor_id in account["monitor_ids"]:
                monitor_to_accounts.setdefault(monitor_id, []).append(account["id"])

        videos: list[dict] = []
        seen_files: set[str] = set()
        folder_counts: dict[str, int] = {folder["id"]: 0 for folder in folders}

        for folder in folders:
            folder_root = Path(folder["path"])
            if not folder["exists"]:
                continue
            for video_path in self._scan_dir_videos(folder_root):
                try:
                    resolved = video_path.resolve()
                    stat = resolved.stat()
                except OSError:
                    continue
                file_key = _norm_key(resolved)
                if file_key in seen_files:
                    continue
                seen_files.add(file_key)
                folder_counts[folder["id"]] += 1

                draft_match = _DRAFT_NAME_RE.search(resolved.stem)
                draft_info = draft_index.get(draft_match.group(1).lower()) if draft_match else None

                monitor_id = (
                    (draft_info or {}).get("source_monitor_id")
                    or folder["default_monitor_id"]
                )
                monitor_name = (
                    monitors_map[monitor_id]["name"]
                    if monitor_id and monitor_id in monitors_map
                    else None
                )

                matched_account_id: str | None = None
                account_match_source = "none"
                candidate_account_ids: list[str] = []

                draft_monitor_id = (draft_info or {}).get("source_monitor_id")
                if draft_monitor_id and monitor_to_accounts.get(draft_monitor_id):
                    candidate_account_ids = list(monitor_to_accounts[draft_monitor_id])
                    matched_account_id = candidate_account_ids[0]
                    account_match_source = "monitor"
                elif folder["default_monitor_id"] and monitor_to_accounts.get(folder["default_monitor_id"]):
                    candidate_account_ids = list(monitor_to_accounts[folder["default_monitor_id"]])
                    matched_account_id = candidate_account_ids[0]
                    account_match_source = "folder_monitor"
                elif folder["default_account_id"] and folder["default_account_id"] in accounts_by_id:
                    matched_account_id = folder["default_account_id"]
                    candidate_account_ids = [matched_account_id]
                    account_match_source = "folder"

                record = records.get(file_key)
                status = record["status"] if record and record["status"] in ("pending", "published") else "pending"
                reexported_after_publish = False
                if status == "published" and record:
                    prev_size = record.get("published_file_size")
                    prev_mtime = record.get("published_file_mtime")
                    if (
                        (prev_size is not None and stat.st_size != prev_size)
                        or (prev_mtime is not None and abs(stat.st_mtime - prev_mtime) > 1.0)
                    ):
                        reexported_after_publish = True

                try:
                    relative_path = resolved.relative_to(folder_root.resolve()).as_posix()
                except ValueError:
                    relative_path = resolved.name

                videos.append({
                    "file_key": file_key,
                    "path": str(resolved),
                    "filename": resolved.name,
                    "relative_path": relative_path,
                    "size_bytes": stat.st_size,
                    "modified_at": stat.st_mtime,
                    "folder_id": folder["id"],
                    "folder_name": folder["name"],
                    "matched_draft": draft_info is not None,
                    "draft_name": draft_info["draft_name"] if draft_info else (draft_match.group(1) if draft_match else None),
                    "asset_id": draft_info["asset_id"] if draft_info else None,
                    "plan_id": draft_info["plan_id"] if draft_info else None,
                    "revision": draft_info["revision"] if draft_info else None,
                    "product_name": draft_info["product_name"] if draft_info else None,
                    "monitor_id": monitor_id,
                    "monitor_name": monitor_name,
                    "cover_id": draft_info["cover_id"] if draft_info else None,
                    "cover_url": draft_info["cover_url"] if draft_info else None,
                    "cover_path": draft_info["cover_path"] if draft_info else None,
                    "draft_duration_us": draft_info["draft_duration_us"] if draft_info else None,
                    "matched_account_id": matched_account_id,
                    "matched_account_name": accounts_by_id[matched_account_id]["name"] if matched_account_id else None,
                    "matched_account_color": accounts_by_id[matched_account_id]["color"] if matched_account_id else None,
                    "candidate_account_ids": candidate_account_ids,
                    "account_match_source": account_match_source,
                    "status": status,
                    "reexported_after_publish": reexported_after_publish,
                    "published_account_id": record["published_account_id"] if record and status == "published" else None,
                    "published_account_name": record["published_account_name"] if record and status == "published" else None,
                    "published_account_color": (
                        (
                            accounts_by_id[record["published_account_id"]]["color"]
                            if record["published_account_id"] in accounts_by_id
                            else record["published_account_color"]
                        )
                        if record and status == "published"
                        else None
                    ),
                    "published_at": record["published_at"] if record and status == "published" else None,
                })

        videos.sort(key=lambda item: (item["modified_at"], item["filename"]), reverse=True)
        for folder in folders:
            folder["video_count"] = folder_counts.get(folder["id"], 0)

        return {
            "accounts": accounts,
            "folders": folders,
            "monitors": list(monitors_map.values()),
            "videos": videos,
            "scanned_at": scanned_at,
        }

    def set_video_status(self, body: PublishVideoStatusRequest) -> dict:
        resolved = self._validate_managed_video_path(body.path)
        stat = resolved.stat()
        file_key = _norm_key(resolved)
        now = time.time()
        with self.store.connection() as conn:
            account_id = (body.account_id or "").strip() or None
            account_name: str | None = None
            account_color: str | None = None
            if body.status == "published" and account_id is not None:
                row = conn.execute("SELECT name, color FROM publish_accounts WHERE id=?", (account_id,)).fetchone()
                if row is None:
                    raise ValueError("所选抖音账号不存在，请刷新后重试")
                account_name = row["name"]
                account_color = row["color"] or None
            if body.status == "published":
                conn.execute(
                    "INSERT INTO publish_records "
                    "(file_key, path, status, published_account_id, published_account_name, published_account_color, "
                    "published_at, published_file_size, published_file_mtime, updated) "
                    "VALUES (?, ?, 'published', ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(file_key) DO UPDATE SET "
                    "path=excluded.path, status='published', "
                    "published_account_id=excluded.published_account_id, "
                    "published_account_name=excluded.published_account_name, "
                    "published_account_color=excluded.published_account_color, "
                    "published_at=excluded.published_at, "
                    "published_file_size=excluded.published_file_size, "
                    "published_file_mtime=excluded.published_file_mtime, "
                    "updated=excluded.updated",
                    (file_key, str(resolved), account_id, account_name, account_color, now, stat.st_size, stat.st_mtime, now),
                )
            else:
                conn.execute("DELETE FROM publish_records WHERE file_key=?", (file_key,))
        return {
            "file_key": file_key,
            "path": str(resolved),
            "status": body.status,
            "published_account_id": account_id if body.status == "published" else None,
            "published_account_name": account_name if body.status == "published" else None,
            "published_account_color": account_color if body.status == "published" else None,
            "published_at": now if body.status == "published" else None,
        }

    def open_video(self, body: PublishVideoOpenRequest) -> dict:
        resolved = self._validate_managed_video_path(body.path)
        if os.name != "nt":
            raise ValueError("打开文件位置仅支持 Windows")
        try:
            if body.reveal:
                subprocess.Popen(["explorer", "/select,", str(resolved)])
            else:
                os.startfile(str(resolved))
        except OSError as exc:
            raise ValueError(f"无法打开视频文件：{exc}") from None
        return {"opened": True, "path": str(resolved), "reveal": body.reveal}
