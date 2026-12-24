from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from ..ai.providers import CloudConfig, ProviderError, cloud_json, model_api_key
from ..core.domain import Model
from ..core.storage import Store
from ..product_platform.availability import (
    MIN_CONTAINS_MATCH_LEN,
    current_xingdou_scope,
    match_platform_product,
    save_platform_product_links,
)
from ..product_platform.client import ProductPlatformError
from ..product_platform.daduoduo import search_text

_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".m4v"})
_DRAFT_NAME_RE = re.compile(r"(DC_[A-Za-z0-9]+_[A-Za-z0-9]+_r\d+_[A-Za-z0-9]+)", re.IGNORECASE)
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_MAX_SCAN_DEPTH = 3
_MAX_TITLE_CONTEXT_CHARS = 3000
_MAX_TITLE_SUGGESTIONS = 3
_MAX_HASHTAGS_PER_SUGGESTION = 5
_PLATFORM_LABELS = {
    "xingdongli": "星动力",
    "xingdou": "星斗",
    "daduoduo": "达多多",
    "douyin_live": "直播讲解",
}
_TITLE_SUGGESTION_SYSTEM_PROMPT = (
    "你是抖音电商带货短视频运营专家。请严格根据提供的商品名称和真实口播内容，"
    "生成 3 条适合抖音发布的带货短视频标题与话题标签组合。\n"
    "要求：\n"
    "1. 只基于提供的真实商品名称与口播卖点提炼，禁止编造价格、折扣、赠品、销量、功效或任何虚假承诺。\n"
    "2. 每条标题简短吸睛、自然口语化（建议 12-30 字），3 条切入角度各有侧重（如痛点场景、核心卖点、穿搭/使用体验），标题正文不要重复堆砌话题标签。\n"
    "3. 每条配 3-5 个高相关抖音话题，均以 # 开头，不重复、不空泛。\n"
    "4. 只输出严格 JSON，不要输出解释或额外文字，格式为：\n"
    '{"suggestions":[{"title":"标题正文","hashtags":["#话题1","#话题2","#话题3"]}]}'
)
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
    status: Literal["pending", "published", "discarded"]
    account_id: str | None = Field(default=None, max_length=64)


class PublishVideoOpenRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    reveal: bool = True


class PublishTitleSuggestionsRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    refresh: bool = False


class PublishProductLinkRequest(Model):
    path: str = Field(min_length=1, max_length=32767)
    refresh: bool = False


def _extract_top_level_json_objects(content: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    index = 0
    length = len(content)
    while index < length:
        start = content.find("{", index)
        if start == -1:
            break
        try:
            value, end = decoder.raw_decode(content, start)
        except json.JSONDecodeError:
            index = start + 1
            continue
        if isinstance(value, dict):
            objects.append(value)
            index = end
        else:
            index = start + 1
    return objects


def _extract_chat_content(response: Any) -> str:
    if not isinstance(response, dict):
        raise ProviderError("文本模型返回格式无效，请检查模型配置后重试")
    try:
        message = response["choices"][0]["message"]
        content = message.get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("文本模型返回格式无效，未找到生成内容") from None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(item.get("text") or "")
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "\n".join(parts).strip()
    raise ProviderError("文本模型返回内容为空，请重试")


def _clean_suggestions_list(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
        if not title:
            continue
        title_key = title.casefold()
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)

        raw_tags = item.get("hashtags")
        if isinstance(raw_tags, str):
            tag_candidates = re.split(r"[\s,，、]+", raw_tags)
        elif isinstance(raw_tags, list):
            tag_candidates = raw_tags
        else:
            tag_candidates = []

        hashtags: list[str] = []
        seen_tags: set[str] = set()
        for raw_tag in tag_candidates:
            if not isinstance(raw_tag, (str, int)):
                continue
            token = re.sub(r"\s+", "", str(raw_tag)).lstrip("#").strip()
            if not token:
                continue
            tag_key = token.casefold()
            if tag_key in seen_tags:
                continue
            seen_tags.add(tag_key)
            hashtags.append(f"#{token}")
            if len(hashtags) >= _MAX_HASHTAGS_PER_SUGGESTION:
                break

        cleaned.append({"title": title, "hashtags": hashtags})
        if len(cleaned) >= _MAX_TITLE_SUGGESTIONS:
            break
    return cleaned


def _parse_title_suggestions(content: str) -> list[dict[str, Any]]:
    if not content:
        raise ProviderError("文本模型返回了空内容，未生成推荐标题")
    parsed_candidates: list[dict[str, Any]] = []
    try:
        direct = json.loads(content)
        if isinstance(direct, dict):
            parsed_candidates.append(direct)
    except json.JSONDecodeError:
        pass

    if not parsed_candidates:
        for block in _JSON_FENCE_RE.findall(content):
            try:
                value = json.loads(block.strip())
                if isinstance(value, dict):
                    parsed_candidates.append(value)
            except json.JSONDecodeError:
                continue

    if not parsed_candidates:
        objects = _extract_top_level_json_objects(content)
        with_key = [obj for obj in objects if "suggestions" in obj]
        parsed_candidates.extend(with_key or objects)

    for candidate in parsed_candidates:
        suggestions = _clean_suggestions_list(candidate.get("suggestions"))
        if suggestions:
            return suggestions

    raise ProviderError("文本模型返回的标题建议格式无效，未解析出有效标题，请重试")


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
                CREATE TABLE IF NOT EXISTS publish_title_suggestions (
                    file_key TEXT PRIMARY KEY,
                    suggestions_json TEXT NOT NULL,
                    updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS platform_product_links (
                    platform TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    platform_product_id TEXT NOT NULL,
                    promotion_url TEXT NOT NULL,
                    updated REAL NOT NULL,
                    PRIMARY KEY(platform, scope_key, platform_product_id)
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
        project_drafts: dict[str, dict] = {}
        for row in conn.execute(
            "SELECT kind, id, revision, body FROM objects "
            "WHERE kind IN ('asset', 'plan', 'product', 'project', 'project_draft') ORDER BY revision ASC"
        ).fetchall():
            kind = row["kind"]
            body = json.loads(row["body"])
            if kind == "asset":
                assets[row["id"]] = body
            elif kind == "plan":
                plans[(row["id"], row["revision"])] = body
            elif kind == "product":
                products[row["id"]] = body
            elif kind == "project":
                drafts[row["id"]] = body
            elif kind == "project_draft":
                project_drafts[row["id"]] = body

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
            project_draft = (project_drafts.get(asset_id) or drafts.get(asset_id)) if asset_id else None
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

    @staticmethod
    def _safe_fetchall(conn, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []

    @staticmethod
    def _table_columns(conn, table_name: str) -> set[str]:
        try:
            return {row["name"] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
        except sqlite3.OperationalError:
            return set()

    def _load_cart_context(self, conn) -> dict[str, Any]:
        clip_by_asset: dict[str, dict[str, str]] = {}

        def _record_clip(asset_id: Any, promotion_id: Any, product_name: Any, monitor_id: Any) -> None:
            aid = str(asset_id or "").strip()
            if not aid:
                return
            promo = str(promotion_id or "").strip()
            pname = str(product_name or "").strip()
            mid = str(monitor_id or "").strip()
            prev = clip_by_asset.get(aid)
            if prev is None:
                clip_by_asset[aid] = {"promotion_id": promo, "product_name": pname, "monitor_id": mid}
                return
            if not prev["promotion_id"] and promo:
                prev["promotion_id"] = promo
            if not prev["product_name"] and pname:
                prev["product_name"] = pname
            if not prev["monitor_id"] and mid:
                prev["monitor_id"] = mid

        for row in self._safe_fetchall(
            conn,
            "SELECT c.asset_id, c.promotion_id, c.product_name, s.monitor_id "
            "FROM live_segment_product_clips c "
            "LEFT JOIN live_sessions s ON s.id = c.session_id "
            "WHERE c.asset_id IS NOT NULL AND c.asset_id <> ''",
        ):
            _record_clip(row["asset_id"], row["promotion_id"], row["product_name"], row["monitor_id"])

        for row in self._safe_fetchall(
            conn,
            "SELECT c.asset_id, c.promotion_id, c.product_name, s.monitor_id "
            "FROM live_merged_product_clips c "
            "LEFT JOIN live_sessions s ON s.id = c.session_id "
            "WHERE c.asset_id IS NOT NULL AND c.asset_id <> ''",
        ):
            _record_clip(row["asset_id"], row["promotion_id"], row["product_name"], row["monitor_id"])

        for row in self._safe_fetchall(
            conn,
            "SELECT asset_id, promotion_id, product_name, monitor_id "
            "FROM live_cross_session_merged_clips "
            "WHERE asset_id IS NOT NULL AND asset_id <> ''",
        ):
            _record_clip(row["asset_id"], row["promotion_id"], row["product_name"], row["monitor_id"])

        room_platforms: dict[str, dict[str, str]] = {}
        for row in self._safe_fetchall(conn, "SELECT monitor_id, binding_id, body FROM live_room_platforms"):
            try:
                body = json.loads(row["body"] or "{}")
            except (ValueError, TypeError):
                continue
            if not isinstance(body, dict):
                continue
            platform = str(body.get("platform") or "").strip()
            if platform:
                room_platforms[row["monitor_id"]] = {
                    "binding_id": str(row["binding_id"] or "").strip(),
                    "platform": platform,
                    "ip_id": str(body.get("ip_id") or "").strip(),
                }

        daduoduo_catalogs: dict[str, list[dict[str, Any]]] = {}
        for row in self._safe_fetchall(conn, "SELECT binding_id, products FROM daduoduo_catalogs"):
            try:
                products = json.loads(row["products"] or "[]")
            except (ValueError, TypeError):
                continue
            if isinstance(products, list):
                daduoduo_catalogs[row["binding_id"]] = [item for item in products if isinstance(item, dict)]

        platform_cache_by_monitor: dict[str, list[dict[str, Any]]] = {}
        cache_cols = self._table_columns(conn, "live_platform_product_cache")
        if {
            "monitor_id",
            "platform",
            "scope_key",
            "query_key",
            "state",
            "matched_title",
            "platform_product_id",
            "checked_at",
        } <= cache_cols:
            promo_expr = "promotion_url" if "promotion_url" in cache_cols else "'' AS promotion_url"
            for row in self._safe_fetchall(
                conn,
                f"SELECT monitor_id, platform, scope_key, query_key, state, matched_title, "
                f"platform_product_id, {promo_expr}, checked_at "
                f"FROM live_platform_product_cache ORDER BY checked_at DESC",
            ):
                pid = str(row["platform_product_id"] or "").strip()
                promo_url = str(row["promotion_url"] or "").strip()
                if not pid and not promo_url:
                    continue
                platform_cache_by_monitor.setdefault(row["monitor_id"], []).append({
                    "platform": str(row["platform"] or "").strip(),
                    "scope_key": str(row["scope_key"] or "").strip(),
                    "query_key": str(row["query_key"] or "").strip(),
                    "state": str(row["state"] or "").strip(),
                    "matched_title": str(row["matched_title"] or "").strip(),
                    "platform_product_id": pid,
                    "promotion_url": promo_url,
                    "checked_at": float(row["checked_at"] or 0.0),
                })

        product_links: dict[tuple[str, str, str], str] = {}
        for row in self._safe_fetchall(
            conn,
            "SELECT platform, scope_key, platform_product_id, promotion_url "
            "FROM platform_product_links ORDER BY updated DESC",
        ):
            plat = str(row["platform"] or "").strip()
            scope = str(row["scope_key"] or "").strip()
            pid = str(row["platform_product_id"] or "").strip()
            url = str(row["promotion_url"] or "").strip()
            if plat and scope and pid and url.startswith("https://"):
                product_links.setdefault((plat, scope, pid), url)

        try:
            xingdou_scope = current_xingdou_scope(conn)
        except sqlite3.OperationalError:
            xingdou_scope = ""

        monitor_products: dict[str, list[dict[str, str]]] = {}
        for row in self._safe_fetchall(
            conn,
            "SELECT monitor_id, promotion_id, product_name FROM live_monitor_products ORDER BY updated_at DESC",
        ):
            promo = str(row["promotion_id"] or "").strip()
            pname = str(row["product_name"] or "").strip()
            if promo and pname:
                monitor_products.setdefault(row["monitor_id"], []).append({
                    "promotion_id": promo,
                    "product_name": pname,
                    "norm_name": search_text(pname),
                })

        for row in self._safe_fetchall(
            conn,
            "SELECT s.monitor_id, p.promotion_id, p.product_name "
            "FROM live_product_periods p "
            "JOIN live_sessions s ON s.id = p.session_id "
            "ORDER BY p.started DESC",
        ):
            promo = str(row["promotion_id"] or "").strip()
            pname = str(row["product_name"] or "").strip()
            if promo and pname:
                monitor_products.setdefault(row["monitor_id"], []).append({
                    "promotion_id": promo,
                    "product_name": pname,
                    "norm_name": search_text(pname),
                })

        return {
            "clip_by_asset": clip_by_asset,
            "room_platforms": room_platforms,
            "daduoduo_catalogs": daduoduo_catalogs,
            "platform_cache_by_monitor": platform_cache_by_monitor,
            "product_links": product_links,
            "xingdou_scope": xingdou_scope,
            "monitor_products": monitor_products,
        }

    @staticmethod
    def _match_platform_cache_row(
        rows: list[dict[str, Any]],
        *,
        promotion_id: str,
        candidate_queries: list[str],
    ) -> dict[str, Any] | None:
        if promotion_id:
            for row in rows:
                if row["platform_product_id"] == promotion_id:
                    return row
        for query in candidate_queries:
            if not query:
                continue
            for row in rows:
                if row["query_key"] == query:
                    return row
        for query in candidate_queries:
            if not query:
                continue
            for row in rows:
                matched_norm = search_text(row["matched_title"]) if row["matched_title"] else ""
                if matched_norm and matched_norm == query:
                    return row
        for query in candidate_queries:
            if len(query) < MIN_CONTAINS_MATCH_LEN:
                continue
            for row in rows:
                matched_norm = search_text(row["matched_title"]) if row["matched_title"] else ""
                if (row["query_key"] and (query in row["query_key"] or (len(row["query_key"]) >= MIN_CONTAINS_MATCH_LEN and row["query_key"] in query))) or (
                    matched_norm and (query in matched_norm or (len(matched_norm) >= MIN_CONTAINS_MATCH_LEN and matched_norm in query))
                ):
                    return row
        return None

    def _resolve_product_cart(
        self,
        cart_ctx: dict[str, Any],
        *,
        asset_id: str | None,
        monitor_id: str | None,
        product_name: str | None,
    ) -> dict[str, Any] | None:
        clean_product_name = (product_name or "").strip()
        if not asset_id and not clean_product_name:
            return None

        clip = cart_ctx["clip_by_asset"].get(asset_id) if asset_id else None
        clip_promo_id = clip["promotion_id"] if clip else ""
        clip_product_name = clip["product_name"] if clip else ""
        eff_monitor_id = monitor_id or (clip["monitor_id"] if clip else "") or None

        candidate_names: list[str] = []
        for raw_name in (clip_product_name, clean_product_name):
            if raw_name and raw_name not in candidate_names:
                candidate_names.append(raw_name)
        candidate_queries = [search_text(name) for name in candidate_names if search_text(name)]

        if not clip_promo_id and eff_monitor_id and candidate_queries:
            catalog_items = cart_ctx["monitor_products"].get(eff_monitor_id, [])
            for query in candidate_queries:
                hit = next((item for item in catalog_items if item["norm_name"] == query), None)
                if hit is not None:
                    clip_promo_id = hit["promotion_id"]
                    if not clip_product_name:
                        clip_product_name = hit["product_name"]
                    break

        binding = cart_ctx["room_platforms"].get(eff_monitor_id) if eff_monitor_id else None
        if binding and binding["platform"] == "daduoduo":
            products = cart_ctx["daduoduo_catalogs"].get(binding["binding_id"], [])
            if products:
                matched_item = None
                for name in candidate_names or [""]:
                    matched_item, _ = match_platform_product(
                        products,
                        promotion_id=clip_promo_id,
                        product_name=name,
                        allow_short_query_contains=True,
                    )
                    if matched_item is not None:
                        break
                if matched_item is not None:
                    pid = str(matched_item.get("platform_product_id") or matched_item.get("id") or clip_promo_id).strip()
                    promo_url = str(matched_item.get("promotion_url") or "").strip()
                    matched_title = str(matched_item.get("title") or clip_product_name or clean_product_name).strip()
                    if pid or promo_url:
                        return {
                            "platform": "daduoduo",
                            "platform_label": _PLATFORM_LABELS["daduoduo"],
                            "product_id": pid,
                            "promotion_url": promo_url,
                            "matched_title": matched_title,
                        }

        if eff_monitor_id and eff_monitor_id in cart_ctx["platform_cache_by_monitor"]:
            cache_rows = cart_ctx["platform_cache_by_monitor"][eff_monitor_id]
            preferred_platform = (
                binding["platform"]
                if binding and binding["platform"] in ("xingdongli", "xingdou")
                else None
            )
            if preferred_platform:
                cache_rows = [row for row in cache_rows if row["platform"] == preferred_platform]
                preferred_scope = binding["ip_id"] if preferred_platform == "xingdongli" else cart_ctx["xingdou_scope"]
                if preferred_scope:
                    cache_rows = sorted(
                        cache_rows,
                        key=lambda row: (row["scope_key"] != preferred_scope, -row["checked_at"]),
                    )
            matched_row = self._match_platform_cache_row(
                cache_rows,
                promotion_id=clip_promo_id,
                candidate_queries=candidate_queries,
            )
            if matched_row is not None:
                pid = matched_row["platform_product_id"] or clip_promo_id
                plat = matched_row["platform"] if matched_row["platform"] in _PLATFORM_LABELS else None
                product_links = cart_ctx.get("product_links") or {}
                promo_url = matched_row["promotion_url"]
                if not promo_url and plat and pid:
                    promo_url = product_links.get((plat, matched_row["scope_key"], pid), "")
                    if not promo_url and preferred_platform == plat:
                        p_scope = binding["ip_id"] if plat == "xingdongli" else cart_ctx["xingdou_scope"]
                        if p_scope:
                            promo_url = product_links.get((plat, p_scope, pid), "")
                matched_title = matched_row["matched_title"] or clip_product_name or clean_product_name
                if pid or promo_url:
                    return {
                        "platform": plat,
                        "platform_label": _PLATFORM_LABELS.get(plat or "", ""),
                        "product_id": pid,
                        "promotion_url": promo_url,
                        "matched_title": matched_title,
                    }

        if clip_promo_id:
            if binding and binding["platform"] in ("xingdou", "xingdongli"):
                b_plat = binding["platform"]
                b_scope = binding["ip_id"] if b_plat == "xingdongli" else cart_ctx["xingdou_scope"]
                cached_url = (cart_ctx.get("product_links") or {}).get((b_plat, b_scope, clip_promo_id), "") if b_scope else ""
                if cached_url:
                    return {
                        "platform": b_plat,
                        "platform_label": _PLATFORM_LABELS[b_plat],
                        "product_id": clip_promo_id,
                        "promotion_url": cached_url,
                        "matched_title": clip_product_name or clean_product_name,
                    }
            return {
                "platform": "douyin_live",
                "platform_label": _PLATFORM_LABELS["douyin_live"],
                "product_id": clip_promo_id,
                "promotion_url": "",
                "matched_title": clip_product_name or clean_product_name,
            }
        return None

    def _load_title_suggestions_map(self, conn) -> dict[str, tuple[list[dict[str, Any]], float | None]]:
        result: dict[str, tuple[list[dict[str, Any]], float | None]] = {}
        for row in self._safe_fetchall(
            conn,
            "SELECT file_key, suggestions_json, updated FROM publish_title_suggestions",
        ):
            try:
                parsed = json.loads(row["suggestions_json"] or "[]")
            except (ValueError, TypeError):
                continue
            cleaned = _clean_suggestions_list(parsed)
            if cleaned:
                result[row["file_key"]] = (cleaned, float(row["updated"]))
        return result

    def _collect_speech_context(
        self,
        conn,
        *,
        asset_id: str | None,
        plan_id: str | None,
        revision: int | None,
    ) -> str:
        plan_body: dict[str, Any] | None = None
        if plan_id:
            if revision is not None:
                row = conn.execute(
                    "SELECT body FROM objects WHERE kind='plan' AND id=? AND revision=?",
                    (plan_id, revision),
                ).fetchone()
            else:
                row = None
            if row is None:
                row = conn.execute(
                    "SELECT body FROM objects WHERE kind='plan' AND id=? ORDER BY revision DESC LIMIT 1",
                    (plan_id,),
                ).fetchone()
            if row is not None:
                try:
                    plan_body = json.loads(row["body"])
                except (ValueError, TypeError):
                    plan_body = None

        if plan_body is None and asset_id:
            row = conn.execute(
                "SELECT body FROM objects WHERE kind='plan' AND json_extract(body,'$.clips[0].source_asset_id')=? "
                "ORDER BY created DESC, revision DESC LIMIT 1",
                (asset_id,),
            ).fetchone()
            if row is not None:
                try:
                    plan_body = json.loads(row["body"])
                except (ValueError, TypeError):
                    plan_body = None

        lines: list[str] = []
        if isinstance(plan_body, dict) and isinstance(plan_body.get("subtitles"), list):
            for sub in plan_body["subtitles"]:
                if isinstance(sub, dict):
                    text = str(sub.get("text") or "").strip()
                    if text:
                        lines.append(text)

        if not lines and asset_id:
            transcript_rows = conn.execute(
                "SELECT body FROM objects WHERE kind='transcript' "
                "AND (json_extract(body,'$.segment.source_asset_id')=? OR json_extract(body,'$.source_asset_id')=?)",
                (asset_id, asset_id),
            ).fetchall()
            segments: list[tuple[int, str]] = []
            for row in transcript_rows:
                try:
                    body = json.loads(row["body"])
                except (ValueError, TypeError):
                    continue
                if not isinstance(body, dict):
                    continue
                seg = body.get("segment") if isinstance(body.get("segment"), dict) else body
                text = str(seg.get("text") or "").strip()
                if text:
                    start_us = int(seg.get("start_us") or 0)
                    segments.append((start_us, text))
            segments.sort(key=lambda item: item[0])
            lines = [text for _, text in segments]

        combined = "\n".join(lines).strip()
        if len(combined) > _MAX_TITLE_CONTEXT_CHARS:
            combined = combined[:_MAX_TITLE_CONTEXT_CHARS]
        return combined

    def _load_text_model_config(self) -> tuple[CloudConfig, str]:
        try:
            stored = self.store.get("config", "cloud")
            config = CloudConfig.model_validate(stored.get("config") or {})
        except (KeyError, ValueError):
            config = CloudConfig()
        if not config.base_url or not config.planner_model:
            raise ValueError("尚未配置文本模型，请先前往「云端设置」配置文本模型的 Base URL 和模型 ID")
        try:
            api_key = model_api_key(config)
        except ProviderError:
            raise ValueError("尚未配置文本模型 API Key，请先前往「云端设置」配置文本模型") from None
        return config, api_key

    def generate_title_suggestions(self, path: str, *, refresh: bool = False) -> dict[str, Any]:
        resolved = self._validate_managed_video_path(path)
        file_key = _norm_key(resolved)

        with self.store.connection() as conn:
            if not refresh:
                cached_row = conn.execute(
                    "SELECT suggestions_json, updated FROM publish_title_suggestions WHERE file_key=?",
                    (file_key,),
                ).fetchone()
                if cached_row is not None:
                    try:
                        parsed = json.loads(cached_row["suggestions_json"] or "[]")
                    except (ValueError, TypeError):
                        parsed = []
                    cleaned = _clean_suggestions_list(parsed)
                    if cleaned:
                        return {
                            "file_key": file_key,
                            "suggestions": cleaned,
                            "updated": float(cached_row["updated"]),
                            "cached": True,
                        }

            monitors_map = self._monitors_map(conn)
            draft_index = self._load_draft_index(conn, monitors_map)
            draft_match = _DRAFT_NAME_RE.search(resolved.stem)
            draft_info = draft_index.get(draft_match.group(1).lower()) if draft_match else self._finecut_index().get(file_key)
            asset_id = (draft_info or {}).get("asset_id")
            plan_id = (draft_info or {}).get("plan_id")
            revision = (draft_info or {}).get("revision")
            product_name = (draft_info or {}).get("product_name") or ""
            if draft_info and draft_info.get("version"):
                version = self.store.get("finecut", draft_info["version"])
                cut = version.get("cut") or {}
                parts: list[str] = []
                if cut.get("publish_body"):
                    parts.append(str(cut["publish_body"]).strip())
                for s in cut.get("scenes") or []:
                    timed = s.get("captions") or []
                    if timed:
                        parts.extend(str(c.get("text") or "").strip() for c in timed if isinstance(c, dict) and c.get("text"))
                    elif s.get("caption"):
                        parts.append(str(s["caption"]).strip())
                speech_text = "\n".join(p for p in parts if p)
            else:
                speech_text = self._collect_speech_context(
                    conn, asset_id=asset_id, plan_id=plan_id, revision=revision,
                )

        config, api_key = self._load_text_model_config()

        context_lines = [
            f"商品名称：{product_name or '（未标注，请参考文件名）'}",
            f"视频文件名：{resolved.stem}",
        ]
        if speech_text:
            context_lines.append(f"视频口播内容：\n{speech_text}")
        else:
            context_lines.append("视频口播内容：（无转写文本，请仅依据商品名称与文件名合理提炼，切勿编造细节）")
        user_prompt = "\n".join(context_lines)

        response = cloud_json(
            "POST",
            config.chat_url,
            {
                "model": config.planner_model,
                "messages": [
                    {"role": "system", "content": _TITLE_SUGGESTION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.7,
                "stream": False,
                "max_tokens": 1024,
            },
            api_key,
            timeout_seconds=min(config.chat_timeout_seconds, 120),
            operation="publish_title_suggestions",
        )
        content = _extract_chat_content(response)
        suggestions = _parse_title_suggestions(content)
        now = time.time()

        with self.store.connection() as conn:
            conn.execute(
                "INSERT INTO publish_title_suggestions (file_key, suggestions_json, updated) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(file_key) DO UPDATE SET "
                "suggestions_json=excluded.suggestions_json, updated=excluded.updated",
                (file_key, json.dumps(suggestions, ensure_ascii=False), now),
            )

        return {
            "file_key": file_key,
            "suggestions": suggestions,
            "updated": now,
            "cached": False,
        }

    def resolve_video_product_link(
        self,
        video_path: str,
        *,
        product_platform,
        xingdongli,
        refresh: bool = False,
    ) -> dict[str, Any]:
        resolved = self._validate_managed_video_path(video_path)
        file_key = _norm_key(resolved)

        with self.store.connection() as conn:
            monitors_map = self._monitors_map(conn)
            draft_index = self._load_draft_index(conn, monitors_map)
            cart_ctx = self._load_cart_context(conn)
        folders = self.list_folders()

        matched_folder = None
        for folder in folders:
            try:
                resolved.relative_to(Path(folder["path"]).resolve())
                matched_folder = folder
                break
            except (ValueError, OSError):
                continue

        draft_match = _DRAFT_NAME_RE.search(resolved.stem)
        draft_info = draft_index.get(draft_match.group(1).lower()) if draft_match else self._finecut_index().get(file_key)
        asset_id = (draft_info or {}).get("asset_id")
        product_name = (draft_info or {}).get("product_name")
        monitor_id = (
            (draft_info or {}).get("source_monitor_id")
            or (matched_folder["default_monitor_id"] if matched_folder else None)
        )

        product_cart = self._resolve_product_cart(
            cart_ctx,
            asset_id=asset_id,
            monitor_id=monitor_id,
            product_name=product_name,
        )
        if product_cart is None:
            return {"file_key": file_key, "product_cart": None, "cached": False}
        if not refresh and product_cart.get("promotion_url"):
            return {"file_key": file_key, "product_cart": product_cart, "cached": True}

        clip = cart_ctx["clip_by_asset"].get(asset_id) if asset_id else None
        eff_monitor_id = monitor_id or (clip["monitor_id"] if clip else "") or None
        binding = cart_ctx["room_platforms"].get(eff_monitor_id) if eff_monitor_id else None
        target_platform = (
            binding["platform"]
            if binding and binding["platform"] in ("xingdou", "xingdongli")
            else (product_cart["platform"] if product_cart["platform"] in ("xingdou", "xingdongli") else None)
        )
        if target_platform not in ("xingdou", "xingdongli"):
            return {"file_key": file_key, "product_cart": product_cart, "cached": False}

        pid = str(product_cart.get("product_id") or "").strip()
        resolved_url = ""
        resolved_scope = ""
        resolved_pid = pid
        resolved_title = str(product_cart.get("matched_title") or product_name or "").strip()

        if target_platform == "xingdou" and product_platform is not None:
            if pid:
                url, scope_key = product_platform.product_promotion_url(pid)
                if url:
                    resolved_url = url
                    resolved_scope = scope_key
        elif target_platform == "xingdongli" and xingdongli is not None and binding and binding.get("ip_id"):
            ip_id = str(binding["ip_id"]).strip()
            if ip_id:
                candidates: list[str] = []
                for term in (pid, resolved_title, str(product_name or "").strip()):
                    if term and term not in candidates:
                        candidates.append(term)
                for keyword in candidates:
                    try:
                        search_res = xingdongli.search(ip_id, keyword, 0)
                    except ProductPlatformError:
                        break
                    products = search_res.get("products") or []
                    save_platform_product_links(self.store, "xingdongli", ip_id, products)
                    matched, _ = match_platform_product(
                        products,
                        promotion_id=pid,
                        product_name=resolved_title or str(product_name or ""),
                    )
                    if matched and matched.get("promotion_url"):
                        resolved_url = str(matched["promotion_url"]).strip()
                        resolved_scope = ip_id
                        resolved_pid = str(matched.get("platform_product_id") or pid).strip()
                        resolved_title = str(matched.get("title") or resolved_title).strip()
                        break

        if resolved_url and resolved_scope and resolved_pid:
            save_platform_product_links(
                self.store,
                target_platform,
                resolved_scope,
                [{"platform_product_id": resolved_pid, "promotion_url": resolved_url}],
            )
            product_cart = {
                **product_cart,
                "platform": target_platform,
                "platform_label": _PLATFORM_LABELS[target_platform],
                "product_id": resolved_pid,
                "promotion_url": resolved_url,
                "matched_title": resolved_title or product_cart["matched_title"],
            }
        return {"file_key": file_key, "product_cart": product_cart, "cached": False}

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

    @staticmethod
    def _normalize_finecut_hashtags(raw_tags: Any) -> list[str]:
        if isinstance(raw_tags, str):
            candidates = re.split(r"[\s,，、]+", raw_tags)
        elif isinstance(raw_tags, list):
            candidates = raw_tags
        else:
            candidates = []
        result: list[str] = []
        seen: set[str] = set()
        for raw_tag in candidates:
            if not isinstance(raw_tag, (str, int)):
                continue
            token = re.sub(r"\s+", "", str(raw_tag)).lstrip("#").strip()
            if not token:
                continue
            key = token.casefold()
            if key in seen:
                continue
            seen.add(key)
            result.append(f"#{token}")
        return result

    def _finecut_index(self, issues=None):
        from ..finecut.service import can_handoff, verify_pair

        with self.store.connection() as conn:
            rows = conn.execute("""SELECT h.body AS handoff, v.body, a.body AS asset FROM objects h
                JOIN objects v ON v.kind='finecut' AND h.id=v.id
                LEFT JOIN objects a ON a.kind='asset' AND a.id=json_extract(v.body,'$.asset_id')
                WHERE h.kind='finecut_handoff'""").fetchall()
        entries = {}
        for row in rows:
            v = json.loads(row["body"])
            handoff = json.loads(row["handoff"] or "{}") if row["handoff"] else {}
            if not isinstance(handoff, dict):
                handoff = {}
            path = Path(v["video"])
            valid = can_handoff(v)
            if valid and issues is not None:
                try:
                    verify_pair(v)
                except (ValueError, OSError):
                    valid = False
            if not valid or not path.is_file() or not Path(v["cover"]).is_file():
                if issues is not None:
                    issues.append(dict(session=v["session"], version=v["id"], product=v["product"],
                                       revision=v["revision"], angle=v["cut"]["angle"]))
                continue
            cut = v.get("cut") or {}
            publish_title = (
                str(cut.get("publish_title") or "").strip()
                or str(handoff.get("publish_title") or "").strip()
                or str(cut.get("title") or "").strip()
            )
            publish_body = (
                str(cut.get("publish_body") or "").strip()
                or str(handoff.get("publish_body") or "").strip()
            )
            hashtags = self._normalize_finecut_hashtags(
                cut.get("hashtags") if cut.get("hashtags") else handoff.get("hashtags")
            )
            entries[_norm_key(path)] = dict(
                version=v["id"], session=v["session"], asset_id=v["asset_id"], product_name=v["product"],
                revision=v["revision"], plan_id=None, draft_name=None, path=path,
                source_monitor_id=json.loads(row["asset"] or "{}").get("source_monitor_id"),
                cover_id=v["id"], cover_path=v["cover"], cover_url=f"/api/v1/finecut/{v['id']}/cover",
                draft_duration_us=v["duration"] * 1000, title=cut.get("title") or publish_title,
                publish_title=publish_title, publish_body=publish_body, hashtags=hashtags,
                angle=cut.get("angle") or "")
        return entries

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
        if resolved.is_relative_to((self.data_dir / "finecut").resolve()):
            entry = self._finecut_index().get(_norm_key(resolved))
            if not entry:
                raise ValueError("该精剪版本尚未交接或缺件")
            from ..finecut.service import verify_pair
            verify_pair(self.store.get("finecut", entry["version"]))
            return resolved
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
            cart_ctx = self._load_cart_context(conn)
            title_suggestions_map = self._load_title_suggestions_map(conn)
            record_rows = conn.execute(
                "SELECT file_key, status, published_account_id, published_account_name, published_account_color, "
                "published_at, published_file_size, published_file_mtime, updated FROM publish_records"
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

        issues = []
        finecuts = self._finecut_index(issues)
        virtual = dict(id="finecut", name="精剪 Agent", path=str(self.data_dir / "finecut"),
                       exists=True, default_monitor_id=None, default_account_id=None)
        folder_counts["finecut"] = 0
        for folder in [virtual, *folders]:
            folder_root = Path(folder["path"])
            if not folder["exists"]:
                continue
            paths = ([v["path"] for v in finecuts.values()] if folder is virtual
                     else self._scan_dir_videos(folder_root))
            for video_path in paths:
                try:
                    resolved = video_path.resolve()
                    stat = resolved.stat()
                except OSError:
                    continue
                file_key = _norm_key(resolved)
                if folder is not virtual and resolved.is_relative_to((self.data_dir / "finecut").resolve()):
                    continue
                if file_key in seen_files:
                    continue
                seen_files.add(file_key)
                folder_counts[folder["id"]] += 1

                draft_match = _DRAFT_NAME_RE.search(resolved.stem)
                finecut = finecuts.get(file_key)
                draft_info = finecut or (draft_index.get(draft_match.group(1).lower()) if draft_match else None)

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
                status = (
                    record["status"]
                    if record and record["status"] in ("pending", "published", "discarded")
                    else "pending"
                )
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

                product_cart = self._resolve_product_cart(
                    cart_ctx,
                    asset_id=draft_info["asset_id"] if draft_info else None,
                    monitor_id=monitor_id,
                    product_name=draft_info["product_name"] if draft_info else None,
                )
                cached_titles, cached_titles_updated = title_suggestions_map.get(file_key, ([], None))

                if finecut and not cached_titles:
                    preset_title = finecut["publish_title"] or finecut["title"]
                    preset_entry: dict[str, Any] = {
                        "title": preset_title,
                        "hashtags": list(finecut["hashtags"]),
                    }
                    if finecut["publish_body"]:
                        preset_entry["body"] = finecut["publish_body"]
                    cached_titles = [preset_entry]
                videos.append({
                    "file_key": file_key,
                    "path": str(resolved),
                    "filename": resolved.name,
                    "relative_path": relative_path,
                    "size_bytes": stat.st_size,
                    "modified_at": stat.st_mtime,
                    "folder_id": folder["id"],
                    "folder_name": folder["name"],
                    "matched_draft": draft_info is not None and not finecut,
                    "finecut_session": finecut["session"] if finecut else None,
                    "finecut_version": finecut["version"] if finecut else None,
                    "finecut_angle": finecut["angle"] if finecut else None,
                    "recommended_title": finecut["publish_title"] if finecut else None,
                    "recommended_body": finecut["publish_body"] if finecut else None,
                    "recommended_hashtags": list(finecut["hashtags"]) if finecut else [],
                    "draft_name": draft_info["draft_name"] if draft_info else (draft_match.group(1) if draft_match else None),
                    "asset_id": draft_info["asset_id"] if draft_info else None,
                    "plan_id": draft_info["plan_id"] if draft_info else None,
                    "revision": draft_info["revision"] if draft_info else None,
                    "product_name": draft_info["product_name"] if draft_info else None,
                    "product_cart": product_cart,
                    "title_suggestions": cached_titles,
                    "title_suggestions_updated": cached_titles_updated,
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
                    "discarded_at": record["updated"] if record and status == "discarded" else None,
                })

        videos.sort(key=lambda item: (item["modified_at"], item["filename"]), reverse=True)
        for folder in folders:
            folder["video_count"] = folder_counts.get(folder["id"], 0)

        return {
            "accounts": accounts,
            "folders": folders,
            "finecut_issues": issues,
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
            elif body.status == "discarded":
                conn.execute(
                    "INSERT INTO publish_records "
                    "(file_key, path, status, published_account_id, published_account_name, published_account_color, "
                    "published_at, published_file_size, published_file_mtime, updated) "
                    "VALUES (?, ?, 'discarded', NULL, NULL, NULL, NULL, NULL, NULL, ?) "
                    "ON CONFLICT(file_key) DO UPDATE SET "
                    "path=excluded.path, status='discarded', "
                    "published_account_id=NULL, "
                    "published_account_name=NULL, "
                    "published_account_color=NULL, "
                    "published_at=NULL, "
                    "published_file_size=NULL, "
                    "published_file_mtime=NULL, "
                    "updated=excluded.updated",
                    (file_key, str(resolved), now),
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
            "discarded_at": now if body.status == "discarded" else None,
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
