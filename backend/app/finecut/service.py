import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from ..ai import providers
from ..core import credentials
from ..core.domain import Asset, new_id
from ..media.processing import MediaError, probe_stream_bounds
from . import skills as fc_skills
from . import tools as fc_tools
from . import vision
from .agent import (AGENT_ORCHESTRATOR, Agent, COVER_REVISION, COVER_VISION_TOOLS, CREATE, INSPECT,
                    ProtocolDiagnosticError, REVIEW, build_ai_cover_backdrop_prompt)
from .claims import (continuous_promotion, evidence_conflict, inconsistent,
                     price_claim, quantities, risky_claim)
from .media import Renderer, digest, fingerprint
from .protocol import (ALLOWED_REVIEW_KEY_SLOTS, AgentRevisionReply, CoverPatch, Cut, DurationOverflowError, Finding, Inspection, PlannedScene, Proposal, Request, Review,
                       Scene, Shot, ToolTrace, distinctive, is_bailian_url, length,
                       mapped_position, normalize_caption_positions, normalize_chapter_badges,
                       normalize_motion_rhythm,
                       position_window, resolve_cut, restrict,
                       speech_window, strip_emphasis, to_planned_cut,
                       to_planned_scene, validate)
from .scope import inspection_conflict

logger = logging.getLogger(__name__)

_META_CACHE_LOCK = threading.Lock()
_META_CACHE_LIMIT = 256
_VERIFIED_FILE_DIGESTS: dict[tuple[str, int, int], str] = {}
_STREAM_BOUNDS_CACHE: dict[tuple[str, int, int], dict] = {}


def _stat_cache_key(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), st.st_size, st.st_mtime_ns)


def _cached_file_digest(path: Path, checkpoint=None) -> str:
    key = _stat_cache_key(path)
    if key is not None:
        with _META_CACHE_LOCK:
            cached = _VERIFIED_FILE_DIGESTS.get(key)
        if cached is not None:
            return cached
    computed = digest(path, checkpoint)
    if key is not None:
        with _META_CACHE_LOCK:
            if len(_VERIFIED_FILE_DIGESTS) >= _META_CACHE_LIMIT:
                _VERIFIED_FILE_DIGESTS.pop(next(iter(_VERIFIED_FILE_DIGESTS)))
            _VERIFIED_FILE_DIGESTS[key] = computed
    return computed


def _cached_stream_bounds(path: Path, settings) -> dict:
    key = _stat_cache_key(path)
    if key is not None:
        with _META_CACHE_LOCK:
            cached = _STREAM_BOUNDS_CACHE.get(key)
        if cached is not None:
            return dict(cached)
    bounds = probe_stream_bounds(path, settings)
    if key is not None:
        with _META_CACHE_LOCK:
            if len(_STREAM_BOUNDS_CACHE) >= _META_CACHE_LIMIT:
                _STREAM_BOUNDS_CACHE.pop(next(iter(_STREAM_BOUNDS_CACHE)))
            _STREAM_BOUNDS_CACHE[key] = dict(bounds)
    return bounds


# Keep previously paid model responses, but never inherit an older release decision.
# commit_result is insert-only, so the completed work key must change with the rules too.
EVIDENCE_POLICY = "evidence-v6"

_ORIG_CREDENTIALS_READ_SECRET = credentials.read_secret


def _read_secret(name: str) -> str | None:
    if credentials.read_secret is not _ORIG_CREDENTIALS_READ_SECRET:
        return credentials.read_secret(name)
    return providers.read_secret(name)


def _shares_asr_provider(review_base_url: str, asr_base_url: str) -> bool:
    if not review_base_url:
        return False
    if is_bailian_url(review_base_url):
        return True
    if not asr_base_url:
        return False
    return (urlparse(review_base_url).hostname or "").lower() == (urlparse(asr_base_url).hostname or "").lower()


def resolve_reviewer_config_and_key(req: Request, base_cfg: providers.CloudConfig):
    """Build an independent reviewer CloudConfig and API key resolver.

    Priority:
    1. Explicit `req.review_api_key_slot` (whitelisted keyring slot only);
       if `review_base_url` is empty and slot is `finecut_review_api_key`, revert cleanly to creator key.
    2. Cross-provider `req.review_base_url` different from `base_cfg.base_url`:
       read `finecut_review_api_key`, falling back to `asr_api_key` when targeting
       Bailian (e.g. `https://dashscope.aliyuncs.com/compatible-mode/v1` with ASR
       `https://dashscope.aliyuncs.com`) or sharing the ASR host.
    3. Default creator key (`providers.model_api_key`).
    """
    review_cfg = base_cfg.model_copy(deep=True)
    if req.review_base_url:
        review_cfg.base_url = req.review_base_url
    if req.review_model_id:
        review_cfg.planner_model = req.review_model_id

    slot = req.review_api_key_slot.strip()
    if slot and slot not in ALLOWED_REVIEW_KEY_SLOTS:
        raise ValueError(f"不支持的审片密钥槽位：{slot}")

    cross_provider = bool(req.review_base_url and req.review_base_url != base_cfg.base_url)

    def resolve_key(cfg: providers.CloudConfig) -> str:
        if slot:
            if not cross_provider and not req.review_base_url and slot == "finecut_review_api_key":
                return providers.model_api_key(cfg)
            key = _read_secret(slot)
            if not key and slot == "finecut_review_api_key" and _shares_asr_provider(
                req.review_base_url, base_cfg.asr_base_url
            ):
                key = _read_secret("asr_api_key")
            if not key:
                raise providers.ProviderError(
                    f"尚未配置审片密钥（{slot}），请在设置中配置独立审片 API Key"
                )
            cfg.require_text_connection()
            return key
        if cross_provider:
            key = _read_secret("finecut_review_api_key")
            if not key and _shares_asr_provider(req.review_base_url, base_cfg.asr_base_url):
                key = _read_secret("asr_api_key")
            if not key:
                raise providers.ProviderError(
                    "跨供应商独立审片尚未配置审片密钥（finecut_review_api_key），请先在设置中配置"
                )
            cfg.require_text_connection()
            return key
        return providers.model_api_key(cfg)

    return review_cfg, resolve_key


def work_key(job, idx):
    return f"finecut-work:{job}:{idx}:{EVIDENCE_POLICY}"


def evidence_stamp(version):
    fields = ("cut", "video_hash", "cover_hash", "voice_edges", "voice_audible", "speech_units",
              "reviews", "evidence_gap", "approved")
    payload = [EVIDENCE_POLICY, *(version.get(field) for field in fields)]
    if version.get("manual_confirmed") is True:
        payload.extend(["manual_confirmed", True, version.get("manual_confirmed_at")])
    return fingerprint(payload)


def current_evidence(version):
    return version.get("evidence_stamp") == evidence_stamp(version)


def can_handoff(version):
    return bool(
        version
        and version.get("video")
        and version.get("cover")
        and version.get("video_hash")
        and version.get("cover_hash")
    )


def confirm_version(store, version_id: str) -> dict:
    """Explicit human confirmation after inspecting the rendered 9:16 video and 3:4 cover."""
    item = store.get("finecut", version_id)
    verify_pair(item)
    if not current_evidence(item):
        raise ValueError("历史版本缺少当前核验记录，请重新制作后再确认")
    if item.get("manual_confirmed") is True or can_handoff(item):
        return item
    item["manual_confirmed"] = True
    item["manual_confirmed_at"] = round(time.time(), 3)
    item["evidence_stamp"] = evidence_stamp(item)
    with store.connection() as conn:
        conn.execute(
            "UPDATE objects SET body=? WHERE kind='finecut' AND id=?",
            (json.dumps(item, ensure_ascii=False), version_id),
        )
    return item


def versions(store, session):
    with store.connection() as conn:
        rows = conn.execute("SELECT body FROM objects WHERE kind='finecut' AND "
                            "json_extract(body,'$.session')=? ORDER BY created", (session,))
        items = [json.loads(r[0]) for r in rows]
        for item in items:
            if not current_evidence(item):
                gap = "历史版本缺少当前价格、商品或音频核验记录，请重新创作。"
                item.update(approved=False, repair_stop_reason="local_evidence", evidence_gap=gap)
                item.setdefault("reviews", []).append(Review(verdict="待确认", summary=gap, findings=[]).model_dump())
        return items


def _describe_cut_durations(cut, lines) -> str:
    """Summarize exact per-scene durations for in-conversation duration correction feedback."""
    parts: list[str] = []
    total_ms = 0
    for idx, scene in enumerate(cut.scenes, 1):
        voice = getattr(scene, "voice", None)
        label = "无声"
        dur_ms = int(getattr(scene, "duration", 0) or 0)
        if voice is not None and hasattr(voice, "start_index"):
            src_lines = lines.get(voice.source, [])
            if src_lines and 0 <= voice.start_index <= voice.end_index < len(src_lines):
                dur_ms = max(0, src_lines[voice.end_index][1] - src_lines[voice.start_index][0])
            label = (
                f"句{voice.start_index}"
                if voice.start_index == voice.end_index
                else f"句{voice.start_index}-{voice.end_index}"
            )
        elif voice is not None:
            label = "口播"
        total_ms += dur_ms
        parts.append(f"镜{idx}({label}): {dur_ms / 1000:.1f}s")
    return "；".join(parts) + f"（共 {len(parts)} 镜，合计 {total_ms / 1000:.1f}s）"


def verify_pair(version):
    for kind in ("video", "cover"):
        path = Path(version[kind])
        if not path.is_file() or digest(path) != version[kind + "_hash"]:
            raise ValueError("成片或封面缺失、内容不符，请重新制作该版本")


_PROTECTED_FINECUT_DIRS = frozenset({"cache", "music", "skills", "_ai_covers"})
_ACTIVE_FINECUT_STATES = ("queued", "running", "pause_requested", "paused", "cancel_requested")


def delete_session(store, session_id: str, data_dir: Path) -> dict:
    """Delete a finecut session's jobs, versions, handoffs, and per-job artifacts.

    Preserves regular source video projects, registered original media files, shared ASR/LLM caches,
    and user-exported folders. Exclusively finecut-imported assets with no remaining references or
    roughcut records are reclaimed together with their working-directory import copies.
    """
    sid = (session_id or "").strip()
    if not sid:
        raise KeyError(session_id)
    data_root = Path(data_dir).resolve()
    root = (data_root / "finecut").resolve()
    paths: list[Path] = []
    asset_paths: list[Path] = []
    candidate_asset_ids: set[str] = set()
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job_rows = conn.execute(
            "SELECT id, state, payload FROM jobs WHERE kind='finecut' AND json_extract(payload,'$.request.session')=?",
            (sid,),
        ).fetchall()
        ver_rows = conn.execute(
            "SELECT id, body FROM objects WHERE kind='finecut' AND json_extract(body,'$.session')=?",
            (sid,),
        ).fetchall()
        if not job_rows and not ver_rows:
            raise KeyError(sid)
        if any(row["state"] in _ACTIVE_FINECUT_STATES for row in job_rows):
            raise ValueError("该精剪项目仍有正在处理或已暂停的任务，请完成或取消任务后再删除")
        job_ids = [row["id"] for row in job_rows]
        version_ids = [row["id"] for row in ver_rows]
        for row in job_rows:
            paths.append(root / row["id"])
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                payload = {}
            aid = payload.get("asset_id")
            if isinstance(aid, str) and aid.strip():
                candidate_asset_ids.add(aid.strip())
            req = payload.get("request") if isinstance(payload, dict) else None
            if isinstance(req, dict):
                for src in req.get("sources") or []:
                    if isinstance(src, dict) and isinstance(src.get("id"), str) and src["id"].strip():
                        candidate_asset_ids.add(src["id"].strip())
        for row in ver_rows:
            try:
                body = json.loads(row["body"])
            except ValueError:
                continue
            aid = body.get("asset_id")
            if isinstance(aid, str) and aid.strip():
                candidate_asset_ids.add(aid.strip())
            for field in ("video", "cover"):
                raw = body.get(field)
                if isinstance(raw, str) and raw.strip():
                    paths.append(Path(raw))
        if version_ids:
            placeholders = ",".join("?" for _ in version_ids)
            conn.execute(
                f"DELETE FROM objects WHERE kind='finecut_handoff' AND id IN ({placeholders})",
                version_ids,
            )
            conn.execute(
                f"DELETE FROM objects WHERE kind='finecut' AND id IN ({placeholders})",
                version_ids,
            )
        conn.execute(
            "DELETE FROM objects WHERE kind='finecut' AND json_extract(body,'$.session')=?",
            (sid,),
        )
        if job_ids:
            placeholders = ",".join("?" for _ in job_ids)
            conn.execute(f"DELETE FROM attempts WHERE job_id IN ({placeholders})", job_ids)
            conn.execute(f"DELETE FROM jobs WHERE id IN ({placeholders})", job_ids)
            for jid in job_ids:
                conn.execute(
                    "DELETE FROM cache WHERE key IN (?, ?) OR key LIKE ?",
                    (f"finecut-progress:{jid}", f"job-result:{jid}", f"finecut-work:{jid}:%"),
                )

        existing_tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        active_placeholders = ",".join("?" for _ in _ACTIVE_FINECUT_STATES)
        for aid in sorted(candidate_asset_ids):
            asset_row = conn.execute(
                "SELECT body FROM objects WHERE kind='asset' AND id=? ORDER BY revision DESC LIMIT 1",
                (aid,),
            ).fetchone()
            if asset_row is None:
                continue
            try:
                asset_body = json.loads(asset_row["body"])
            except ValueError:
                continue
            if asset_body.get("purpose") != "finecut":
                continue
            still_used_in_finecut = (
                conn.execute(
                    "SELECT 1 FROM jobs WHERE kind='finecut' AND ("
                    "json_extract(payload,'$.asset_id')=? OR "
                    "EXISTS (SELECT 1 FROM json_each(payload,'$.request.sources') s WHERE json_extract(s.value,'$.id')=?)"
                    ") LIMIT 1",
                    (aid, aid),
                ).fetchone()
                is not None
                or conn.execute(
                    "SELECT 1 FROM objects WHERE kind='finecut' AND json_extract(body,'$.asset_id')=? LIMIT 1",
                    (aid,),
                ).fetchone()
                is not None
            )
            if still_used_in_finecut:
                continue
            has_roughcut_state = (
                conn.execute("SELECT 1 FROM objects WHERE kind='project' AND id=? LIMIT 1", (aid,)).fetchone() is not None
                or conn.execute(
                    "SELECT 1 FROM objects WHERE kind='plan' AND json_extract(body,'$.clips[0].source_asset_id')=? LIMIT 1",
                    (aid,),
                ).fetchone()
                is not None
                or conn.execute(
                    "SELECT 1 FROM jobs WHERE kind IN ('analyze','preview','export','jianying','cover') "
                    "AND json_extract(payload,'$.asset_id')=? LIMIT 1",
                    (aid,),
                ).fetchone()
                is not None
                or conn.execute(
                    f"SELECT 1 FROM jobs WHERE kind='import' AND json_extract(result,'$.asset_id')=? "
                    f"AND state IN ({active_placeholders}) LIMIT 1",
                    (aid, *_ACTIVE_FINECUT_STATES),
                ).fetchone()
                is not None
            )
            if has_roughcut_state:
                continue
            import_job_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM jobs WHERE kind='import' AND json_extract(result,'$.asset_id')=?",
                    (aid,),
                ).fetchall()
            ]
            if import_job_ids:
                imp_placeholders = ",".join("?" for _ in import_job_ids)
                conn.execute(f"DELETE FROM attempts WHERE job_id IN ({imp_placeholders})", import_job_ids)
                for jid in import_job_ids:
                    conn.execute("DELETE FROM cache WHERE key=?", (f"job-result:{jid}",))
                conn.execute(f"DELETE FROM jobs WHERE id IN ({imp_placeholders})", import_job_ids)
            conn.execute(
                "DELETE FROM objects WHERE kind IN ('asset','transcript') AND ("
                "id=? OR json_extract(body,'$.source_asset_id')=? OR json_extract(body,'$.segment.source_asset_id')=?)",
                (aid, aid, aid),
            )
            sha256 = asset_body.get("sha256")
            if isinstance(sha256, str) and sha256:
                duplicate = conn.execute(
                    "SELECT 1 FROM objects WHERE kind='asset' AND id<>? AND json_extract(body,'$.sha256')=? LIMIT 1",
                    (aid, sha256),
                ).fetchone()
                if duplicate is None:
                    conn.execute("DELETE FROM cache WHERE key LIKE ?", (f"qwen-audio-v1:{sha256}:%",))
            for clip_table in (
                "live_segment_product_clips",
                "live_merged_product_clips",
                "live_cross_session_merged_clips",
            ):
                if clip_table in existing_tables:
                    conn.execute(
                        f"UPDATE {clip_table} SET status='completed', asset_id=NULL, import_job_id=NULL "
                        f"WHERE asset_id=? AND status='imported'",
                        (aid,),
                    )
            if isinstance(asset_body.get("path"), str) and asset_body["path"].strip():
                asset_paths.append(Path(asset_body["path"]))
            asset_paths.append(data_root / "previews" / "assets" / f"{aid}.mp4")
            asset_paths.append(data_root / "previews" / "clip-cache" / aid)
            asset_paths.append(data_root / "previews" / "thumbnails" / f"{aid}.jpg")
            asset_paths.append(data_root / "covers" / aid)

    cleanup_pending: list[str] = []
    seen: set[Path] = set()
    for raw_path in paths:
        try:
            resolved = raw_path.resolve()
        except OSError:
            continue
        if resolved in seen or resolved == root or root not in resolved.parents:
            continue
        top = resolved.relative_to(root).parts[0]
        if top in _PROTECTED_FINECUT_DIRS:
            continue
        seen.add(resolved)
        if not resolved.exists() and not resolved.is_symlink():
            continue
        try:
            if resolved.is_dir() and not resolved.is_symlink():
                shutil.rmtree(resolved)
            else:
                resolved.unlink(missing_ok=True)
        except OSError:
            cleanup_pending.append(str(resolved))

    allowed_asset_roots = [
        (data_root / "recordings" / "imports").resolve(),
        (data_root / "previews").resolve(),
        (data_root / "covers").resolve(),
    ]
    for raw_path in asset_paths:
        try:
            resolved = raw_path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        if not any(resolved != allowed and allowed in resolved.parents for allowed in allowed_asset_roots):
            continue
        seen.add(resolved)
        if not resolved.exists() and not resolved.is_symlink():
            continue
        try:
            if resolved.is_dir() and not resolved.is_symlink():
                shutil.rmtree(resolved)
            else:
                resolved.unlink(missing_ok=True)
        except OSError:
            cleanup_pending.append(str(resolved))

    return {
        "deleted_session_id": sid,
        "deleted_jobs": len(job_ids),
        "deleted_versions": len(version_ids),
        "cleanup_pending": cleanup_pending,
    }


def sources(store, req):
    assets = {}
    for i, src in enumerate(req.sources):
        try:
            asset = Asset.model_validate(store.get("asset", src.id))
        except KeyError:
            raise ValueError(f"素材 {i + 1} 已移除，请重新选择") from None
        if not Path(asset.path).is_file():
            raise ValueError(f"素材 {i + 1} 失效，请恢复原件或移除引用")
        if not src.start + 300 <= src.end <= asset.duration_us // 1000:
            raise ValueError(f"素材 {i + 1} 超出可用范围")
        if any(a.sha256 == asset.sha256 for a in assets.values()):
            raise ValueError("请不要重复添加同一素材")
        assets[i] = asset
    return assets


class Production:
    def __init__(self, ctx, settings):
        self.ctx, self.store, self.settings = ctx, ctx.store, settings
        self.job = ctx.job["id"]
        self.payload = ctx.job["payload"]
        self.req = Request.model_validate(self.payload["request"])
        self.key = "finecut-progress:" + self.job
        self.state = self.store.cached(self.key) or dict(
            events=[], usage=[], issues=[], completed=[], tool_traces=[],
        )
        self.state.setdefault("tool_traces", [])
        self.root = settings.data_dir / "finecut"
        self.cfg = providers.CloudConfig.model_validate(self.payload["config"])
        self.agent = Agent(ctx, self.cfg, self.usage)
        review_cfg, review_key_resolver = resolve_reviewer_config_and_key(self.req, self.cfg)
        self.reviewer = Agent(ctx, review_cfg, self.usage, api_key_resolver=review_key_resolver)
        self.folder = self.root / self.job / new_id("attempt")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.allowed, self.lines, self.files, self.index = {}, {}, [], {}
        self._assets, self._limits = {}, {}
        self._full_analyzed = False
        self._active_draft: fc_tools.DraftSession | None = None
        self.previous_sources = {}
        self.base = self.store.get("finecut", self.req.base) if self.req.base else None
        self.original = Cut.model_validate(self.base["cut"]) if self.base else None
        raw_settings = self.store.cached("finecut-settings") or {}
        default_skill_ids = raw_settings.get("default_skills") if isinstance(raw_settings, dict) else None
        self.active_skills = fc_skills.resolve_active_skills(
            self.settings.data_dir,
            getattr(self.req, "skills", None),
            default_skill_ids,
        )
        self.state["active_skills"] = [s.summary_dict() for s in self.active_skills]
        self.requirements = [self.req.instructions]
        node = self.base
        while node and len(self.requirements) < 12:
            prior = self.store.job(node["job"])["payload"]["request"]
            self.requirements.insert(0, prior["instructions"])
            node = self.store.get("finecut", node["base"]) if node["base"] else None

    def save(self):
        with self.store.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT owner,lease FROM jobs WHERE id=?", (self.job,)).fetchone()
            if not row or row["owner"] != self.ctx.owner or (row["lease"] or 0) < time.time():
                self.ctx.lost = True
                self.ctx.checkpoint()
            conn.execute("INSERT OR REPLACE INTO cache VALUES(?,?)", (self.key, json.dumps(self.state)))

    def usage(self, event):
        self.state["usage"].append(event)
        self.save()

    def stage(self, label):
        self.ctx.hash_checkpoint(force=True)
        self.state["events"].append({"label": label, "time": time.time()})
        self.save()

    def speech(self, i, source, asset, allowed=None):
        if not asset.has_audio:
            return []
        allowed = allowed or source
        starts = {}

        def record(start, end, cached, response):
            if response is None:
                starts[start] = time.monotonic()
            else:
                usage = response.get("usage") or {}
                self.usage(dict(stage="ASR", cached=cached, seconds=0 if cached else (end-start)/1e6,
                                ms=0 if cached else round((time.monotonic()-starts[start])*1000),
                                input=0 if cached else usage.get("input_tokens"),
                                output=0 if cached else usage.get("output_tokens")))

        end = allowed.end * 1000
        segments = providers.transcribe(
            asset, self.cfg, self.settings, self.store, self.folder, self.ctx.checkpoint,
            require_sentence_timing=True, job_id=self.job, max_concurrency=1,
            source_range=(allowed.start * 1000, end), on_chunk=record, finish_inflight=True)
        lines = []
        last_end = None
        for item in segments:
            a, b = item.start_us // 1000, item.end_us // 1000
            if (item.timing != "sentence" or not item.text.strip() or item.source_asset_id != asset.id
                    or not source.start <= a < b <= source.end or (last_end is not None and last_end > a)):
                raise ValueError(f"素材 {i+1} 的转写缺少可靠句界，请检查识别配置")
            last_end = b
            if allowed.start * 1000 <= item.start_us and item.end_us <= allowed.end * 1000:
                lines.append([a, b, item.text])
        return lines

    def analyze(self):
        assets = sources(self.store, self.req)
        self.agent.scope = self.reviewer.scope = fingerprint([
            (assets[i].sha256, src.start, src.end) for i, src in enumerate(self.req.sources)])
        self.renderer = Renderer(self.settings, assets, self.ctx.checkpoint, self.root / "cache")
        is_base_revision = self._is_base_revision()
        for i, asset in assets.items():
            if not is_base_revision:
                self.stage(f"核验素材 {i+1} · 原件与授权范围")
            if _cached_file_digest(Path(asset.path), self.ctx.hash_checkpoint) != asset.sha256:
                raise ValueError(f"素材 {i+1} 已被替换，请重新导入")
        # Resolve every stream before the first model call, including auxiliaries.
        limits = {}
        for i, src in enumerate(self.req.sources):
            asset = assets[i]
            bounds = _cached_stream_bounds(Path(asset.path), self.settings)
            asset.video_start_us = bounds["video_start_us"]
            asset.audio_start_us = bounds.get("audio_start_us", 0)
            origin = asset.audio_start_us if asset.has_audio else asset.video_start_us
            first = max(src.start, (bounds["video_start_us"] - origin + 999)//1000)
            end = min(src.end, (bounds["video_end_us"] - origin)//1000) if bounds["video_end_us"] else src.end
            if end <= first + 100:
                raise ValueError("范围内没有可用画面，请调整区间")
            limits[i] = src.model_copy(update=dict(start=first, end=end))
        self.renderer.limits = limits
        self._assets = assets
        self._limits = limits
        if self.req.target == "review":
            if not current_evidence(self.base) or self.base.get("evidence_gap"):
                raise ValueError("原版证据不足，请先核实并修改作品")
            verify_pair(self.base)
            return True
        if self.cover_redraw_only():
            verify_pair(self.base)
            self.allowed = dict(limits)
            return True
        if self.agent_only():
            verify_pair(self.base)
            self.allowed = dict(limits)
            return True
        if self.cover_only():
            verify_pair(self.base)
            self.allowed = dict(limits)
            for i, src in enumerate(self.req.sources):
                self.lines[i] = self.speech(i, src, assets[i], limits[i])
            self._prepare_cover_reference_frames(limits)
            return True
        return self.ensure_full_analysis()

    def ensure_speech_loaded(self, source_idx: int) -> list:
        """Lazily load verified ASR lines for one source (hits local ASR cache)."""
        if source_idx in self.lines:
            return self.lines[source_idx]
        if source_idx not in self._assets or source_idx not in self._limits:
            return []
        src = self.req.sources[source_idx]
        self.lines[source_idx] = self.speech(source_idx, src, self._assets[source_idx], self._limits[source_idx])
        return self.lines[source_idx]

    def ensure_full_analysis(self) -> bool:
        """Run full visual inspection + ASR + local motion scan (idempotent; skips if already done)."""
        if self._full_analyzed:
            return True
        assets = self._assets
        limits = self._limits
        is_base_revision = self._is_base_revision()
        references = []
        for i, src in enumerate(self.req.sources):
            if not is_base_revision:
                self.stage(f"分析素材 {i+1} · 检查款式与无声动作")
            asset = assets[i]
            first, end = limits[i].start, limits[i].end
            if self.remix_only():
                self.allowed[i] = limits[i]
                self.lines[i] = (self.speech(i, src, asset, limits[i]) if any(
                    s.voice and s.voice.source == i for s in self.original.scenes) else [])
                continue
            n = min(24, max(1, (end-first)//2500))
            times = [first + int((end-first-100)*(j+.25)/n) for j in range(n)]

            def sample(t):
                return (f"source={i} {t}ms", self.renderer.frame(Shot(source=i, start=t)))

            sparse = [sample(t) for t in times if src.start <= t < src.end-34]
            if not sparse:
                raise ValueError("范围内没有可用画面，请调整区间")
            observed = self.agent.ask(INSPECT, Inspection, dict(
                product=self.req.product, facts=self.req.facts, source=i, range=dict(start=first, end=end)), references + sparse)
            if not observed.same_product or inspection_conflict(observed.evidence):
                if i == 0:
                    if not self.req.skip_product_check:
                        self.state["question"] = "请核对主视频和商品。" + observed.evidence
                        self.save()
                        return False
                    self.stage("素材 1 · 已人工确认同款，跳过款式拦截继续剪辑")
                else:
                    self.stage(f"排除辅助素材 {i} · " + observed.evidence)
                    continue
            if not i:
                references = sparse[::max(1, n//4)][:4]
            self.allowed[i] = src.model_copy(update=dict(start=first, end=end))
            if not is_base_revision:
                self.stage(f"素材 {i+1} · " + observed.evidence)
            lines = self.speech(i, src, asset, self.allowed[i])
            self.lines[i] = lines
            if not is_base_revision:
                self.stage(f"初筛素材 {i+1} · 本地扫描无声动作与亮度特征")
            try:
                features = vision.scan_video_features(
                    asset, self.settings, first, end, lines, self.ctx.checkpoint, self.root / "cache"
                )
            except (MediaError, OSError, ValueError) as exc:
                logger.warning("Finecut local vision scan skipped (job=%s, source=%s): %s", self.job, i, exc)
                features = {"visual_peaks": [], "silent_actions": [], "quality_summary": {}}
            dense = sorted({t+delta for t in observed.moments for delta in (-400, 0, 400)
                            if first <= t+delta < end-100})
            budget = max(6, 32 // len(self.req.sources))
            take = min(len(sparse), budget//2)
            overview = [sparse[round(k*(len(sparse)-1)/max(1, take-1))] for k in range(take)]
            if self.req.target != "subtitle":
                seen = set(times)
                extra = [t for t in dense if t not in seen][:budget-len(overview)]
                self.files.extend(overview + [sample(t) for t in extra])
            self.index[i] = dict(
                start=first,
                end=end,
                evidence=observed.evidence,
                speech=[[idx, a, b, max(0, b - a), text] for idx, (a, b, text) in enumerate(lines)],
                silent_actions=features.get("silent_actions", []),
                visual_peaks=features.get("visual_peaks", []),
                quality_summary=features.get("quality_summary", {}),
            )
        self._full_analyzed = True
        return True

    def _prepare_cover_reference_frames(self, limits: dict[int, object]) -> None:
        """Prepare a compact frame set (current cover + up to 5 overview frames) for fast cover-only planning."""
        frames: list[tuple[str, Path]] = []
        seen: set[tuple[int, int]] = set()
        if self.original is not None:
            shot = self.original.cover.shot
            scope = limits.get(shot.source)
            if scope and scope.start <= shot.start < scope.end - 34:
                frames.append((f"当前封面帧 source={shot.source} {shot.start}ms", self.renderer.frame(shot)))
                seen.add((shot.source, shot.start))
        primary = limits.get(0)
        if primary:
            span = max(1, primary.end - primary.start - 100)
            count = 5
            for k in range(count):
                t = primary.start + int(span * (k + 0.5) / count)
                if primary.start <= t < primary.end - 34 and (0, t) not in seen:
                    frames.append((f"候选参考帧 source=0 {t}ms", self.renderer.frame(Shot(source=0, start=t))))
                    seen.add((0, t))
        self.files = frames

    def propose_cover(self) -> CoverPatch:
        """Lightweight cover-only LLM call returning only CoverPatch (~150 output tokens)."""
        req = self.req
        assert self.original is not None
        speech_highlights = [
            line[2]
            for lines in self.lines.values()
            for line in lines[:12]
        ][:16]
        cover_data = dict(
            product=req.product,
            facts=req.facts,
            instructions=self.requirements[-3:],
            current_instruction=(req.instructions or "重新优化 3:4 独立封面").strip(),
            current_cover=self.original.cover.model_dump(),
            cut_summary=dict(
                angle=self.original.angle,
                title=self.original.title,
                publish_title=self.original.publish_title,
                publish_body=self.original.publish_body,
            ),
            sources={
                i: dict(start=scope.start, end=scope.end)
                for i, scope in self.allowed.items()
            },
            speech_highlights=speech_highlights,
        )

        def check_cover(patch: CoverPatch):
            candidate = self.original.model_copy(deep=True)
            candidate.cover = patch.cover
            candidate.changes = patch.changes
            candidate.alternatives = list(patch.alternatives)
            self.checked_cut(candidate, [])
            return True

        self.state["tool_traces"] = []

        def on_tool_trace(trace: ToolTrace):
            self.state.setdefault("tool_traces", []).append(trace.model_dump())
            tag = "（缓存）" if trace.cached else f"（{trace.ms}ms）"
            suffix = "" if trace.ok else " [失败]"
            self.state["events"].append({
                "label": f"看片工具 · {trace.summary}{tag}{suffix}",
                "time": time.time(),
            })
            self.save()

        cover_prompt = COVER_REVISION + fc_skills.render_skills_prompt(self.active_skills, categories=("cover",))
        return self.agent.ask_with_tools(
            cover_prompt,
            CoverPatch,
            cover_data,
            self.files,
            tools_handler=self._make_tool_handler(),
            tools=COVER_VISION_TOOLS,
            max_rounds=2,
            max_tokens=2000,
            check=check_cover,
            on_tool_trace=on_tool_trace,
        )

    def recompose_cut_on_demand(self, instruction: str) -> tuple[Cut | None, str]:
        """Lazily triggered by the Orchestrator Agent's `recompose_full_cut` tool."""
        self.stage("加载完整素材分析并重剪整片")
        if not self.ensure_full_analysis():
            return None, self.state.get("question", "")
        saved_req_instructions = self.req.instructions
        saved_requirements = list(self.requirements)
        try:
            self.req = self.req.model_copy(update={"instructions": instruction, "target": "all"})
            if instruction and (not self.requirements or self.requirements[-1] != instruction):
                self.requirements = [*self.requirements, instruction]
            plan = self.propose([])
        finally:
            self.req = self.req.model_copy(update={"instructions": saved_req_instructions, "target": "agent"})
            self.requirements = saved_requirements
        if not plan.works:
            return None, plan.question
        resolved = resolve_cut(plan.works[0], self.lines)
        return resolved, plan.question

    def _build_agent_version_summary(self) -> dict:
        assert self.original is not None
        scenes_summary = []
        cursor = 0
        for idx, sc in enumerate(self.original.scenes, 1):
            scenes_summary.append({
                "scene_index": idx,
                "start_ms": cursor,
                "duration_ms": sc.duration,
                "layout": sc.layout,
                "has_voice": sc.voice is not None,
                "caption": sc.all_caption_text(),
                "badge": sc.badge,
                "line": sc.line,
            })
            cursor += sc.duration
        return {
            "angle": self.original.angle,
            "title": self.original.title,
            "duration_ms": length(self.original),
            "music": self.original.music,
            "publish_title": self.original.publish_title,
            "publish_body": self.original.publish_body,
            "hashtags": list(self.original.hashtags),
            "cover": self.original.cover.model_dump(),
            "scenes": scenes_summary,
        }

    def propose_agent(self) -> tuple[fc_tools.DraftSession, str, dict | None]:
        """Thin Orchestrator Agent loop: compact context + unified inspect/action ToolRegistry + Skills."""
        assert self.original is not None
        draft = fc_tools.DraftSession(cut=self.original.model_copy(deep=True))
        registry = fc_tools.build_production_registry(self, draft)
        all_skills = fc_skills.list_skills(self.settings.data_dir)
        active_ids = {s.id for s in self.active_skills}
        agent_data = {
            "product": self.req.product,
            "facts": self.req.facts,
            "current_instruction": (self.req.instructions or "").strip(),
            "recent_instructions": self.requirements[-4:],
            "current_version": self._build_agent_version_summary(),
            "sources": {
                i: {"start": scope.start, "end": scope.end}
                for i, scope in self.allowed.items()
            },
            "active_skills": [s.summary_dict() for s in self.active_skills],
            "available_skills": [s.summary_dict() for s in all_skills if s.id not in active_ids],
        }
        files: list[tuple[str, Path]] = []
        shot = self.original.cover.shot
        scope = self.allowed.get(shot.source)
        if scope and scope.start <= shot.start < scope.end - 34:
            files.append((f"当前封面参考帧 source={shot.source} {shot.start}ms", self.renderer.frame(shot)))

        self.state["tool_traces"] = []
        action_names = registry.action_names()

        def on_tool_trace(trace: ToolTrace):
            self.state.setdefault("tool_traces", []).append(trace.model_dump())
            tag = "（缓存）" if trace.cached else f"（{trace.ms}ms）"
            suffix = "" if trace.ok else " [失败]"
            prefix = "精剪工具" if trace.tool in action_names else "看片工具"
            self.state["events"].append({
                "label": f"{prefix} · {trace.summary}{tag}{suffix}",
                "time": time.time(),
            })
            self.save()

        role_prompt = AGENT_ORCHESTRATOR + fc_skills.render_skills_prompt(
            self.active_skills, categories=("cover", "copy")
        )
        reply = self.agent.ask_with_tools(
            role_prompt,
            AgentRevisionReply,
            agent_data,
            files,
            tools_handler=registry.dispatch,
            tools=registry.openai_schemas(),
            uncacheable_tools=action_names,
            max_rounds=5,
            max_tokens=3000,
            on_tool_trace=on_tool_trace,
        )
        draft.cut.changes = reply.changes
        draft.cut.alternatives = list(reply.alternatives)
        question = reply.question or draft.full_recompose_question
        return draft, question, self.agent.last_details

    def _require_allowed_range(self, source: int, start_ms: int, end_ms: int):
        scope = self.allowed.get(source)
        if not scope:
            raise ValueError(f"素材 {source} 未授权或不可用")
        if not (scope.start <= start_ms < end_ms <= scope.end):
            raise ValueError(
                f"区间 {start_ms}..{end_ms}ms 超出素材 {source + 1} 授权范围 {scope.start}..{scope.end}ms"
            )
        return scope

    def _resolve_preview_scene(self, raw_scene) -> Scene:
        if not isinstance(raw_scene, dict):
            raise ValueError("scene 必须是分镜对象")
        data = dict(raw_scene)
        data.setdefault("evidence", "分镜构图预览")
        voice_data = data.get("voice")
        if isinstance(voice_data, dict) and "start_index" in voice_data:
            planned = PlannedScene.model_validate(data)
            v = planned.voice
            lines = self.lines.get(v.source, [])
            if not lines or v.end_index < v.start_index or v.end_index >= len(lines):
                raise ValueError(f"预览分镜口播句号范围 {v.start_index}..{v.end_index} 无效")
            start_ms = lines[v.start_index][0]
            end_ms = lines[v.end_index][1]
            duration = end_ms - start_ms
            scene = Scene(
                voice=Shot(source=v.source, start=start_ms),
                duration=duration,
                layout=planned.layout,
                panels=list(planned.panels),
                sub_shots=list(planned.sub_shots),
                caption=planned.caption,
                captions=list(planned.captions),
                badge=planned.badge,
                editorial_title=planned.editorial_title,
                line=planned.line,
                evidence=planned.evidence,
                locked=planned.locked,
            )
        else:
            if data.get("duration") is None:
                data["duration"] = 1500
            scene = Scene.model_validate(data)

        for shot in scene.panels:
            self._require_allowed_range(shot.source, shot.start, shot.start + scene.duration)
        for idx, sub in enumerate(scene.sub_shots):
            next_off = scene.sub_shots[idx + 1].offset_ms if idx + 1 < len(scene.sub_shots) else scene.duration
            slice_dur = max(34, next_off - sub.offset_ms)
            self._require_allowed_range(sub.shot.source, sub.shot.start, sub.shot.start + slice_dur)
        return scene

    def _make_tool_handler(self):
        return fc_tools.build_production_registry(self, draft=None).dispatch

    def _overflow_cache_key(self, data: dict) -> str:
        return "finecut-v2-overflow:" + fingerprint([
            self.agent.scope,
            self.cfg.chat_url,
            self.cfg.planner_model,
            data["product"],
            data["facts"],
            data["instructions"],
            data["count"],
            data["target_duration_s"],
            data["duration_tolerance_s"],
            data["target"],
            data["base"],
        ])

    def _check_only_duration_overflow(self, works, previous) -> tuple[DurationOverflowError | None, float]:
        """Return (max_overflow_err, max_actual_s) iff every work is valid once overflow is allowed."""
        if not works or self.req.target != "all" or self.req.allow_duration_overflow:
            return None, 0.0
        overflow_err: DurationOverflowError | None = None
        max_actual_ms = 0
        seen = list(previous)
        relaxed_req = self.req.model_copy(update={"allow_duration_overflow": True})
        for item in works:
            try:
                seen.append(self.checked_cut(item.model_copy(deep=True), seen))
            except DurationOverflowError as exc:
                if exc.actual_ms > max_actual_ms:
                    max_actual_ms = exc.actual_ms
                    overflow_err = exc
                # Verify there are no other blocking errors besides duration ceiling.
                try:
                    relaxed_cut = validate(
                        restrict(resolve_cut(item.model_copy(deep=True), self.lines), self.original, relaxed_req),
                        self.allowed,
                        self.lines,
                        relaxed_req,
                    )
                    if not self.base and not distinctive(relaxed_cut, seen):
                        return None, 0.0
                    seen.append(relaxed_cut)
                except ValueError:
                    return None, 0.0
            except ValueError:
                return None, 0.0
        return overflow_err, max_actual_ms / 1000.0

    def propose(self, previous, repair=None):
        req = self.req
        current_source_ids = [s.id for s in req.sources]
        target_sec = max(15, min(150, int(getattr(req, "target_duration", 60) or 60)))
        tol_raw = getattr(req, "duration_tolerance", 15)
        tolerance_sec = max(0, min(30, 15 if tol_raw is None else int(tol_raw)))
        avail_speech_s = round(
            sum(max(0, b - a) for lines in self.lines.values() for a, b, _ in lines) / 1000.0, 1
        )
        max_sec = min(180, target_sec + tolerance_sec)
        if avail_speech_s > 0 and avail_speech_s < target_sec:
            eff_target = max(12, round(avail_speech_s))
            min_sec = max(10, eff_target - tolerance_sec)
        else:
            min_sec = max(10, target_sec - tolerance_sec)
        data = dict(
            product=req.product,
            facts=req.facts,
            instructions=self.requirements,
            position=req.position,
            target=req.target,
            target_duration_s=target_sec,
            duration_tolerance_s=tolerance_sec,
            max_duration_s=max_sec,
            target_duration_range_s=[min_sec, max_sec],
            available_speech_s=avail_speech_s,
            user_confirmed_same_product=bool(req.skip_product_check),
            music=req.music,
            has_track=bool(req.track),
            sources=self.index,
            count=1 if repair else req.count,
            existing=[dict(
                angle=c.angle,
                opening=to_planned_scene(
                    c.scenes[0],
                    self.lines,
                    strict=False,
                    source_ids=current_source_ids,
                    prior_source_ids=self.previous_sources.get(id(c)),
                ),
            ) for c in previous if self.previous_sources.get(id(c)) == current_source_ids],
            base=to_planned_cut(self.original, self.lines) if self.original else None,
            repair=repair,
        )
        if self.original is not None and req.target in ("position", "subtitle"):
            anchor, lo, hi = position_window(self.original, req.position)
            data["reference_position_ms"] = int(req.position)
            data["reference_scene"] = anchor + 1
            if req.target == "position":
                data["locked_scenes"] = [
                    idx + 1 for idx in range(len(self.original.scenes))
                    if idx < lo or idx > hi
                ]
                data["editable_scene_range"] = [lo + 1, hi + 1]
                data["anchor_scene"] = anchor + 1
        if len(json.dumps(data, ensure_ascii=False)) > 100000:
            raise ValueError("口播上下文过长，请缩小素材范围")

        self._last_overflow_key = self._overflow_cache_key(data) if repair is None else None
        if repair is None and req.target == "all" and req.allow_duration_overflow and self._last_overflow_key:
            saved_overflow = self.store.cached(self._last_overflow_key)
            if isinstance(saved_overflow, dict) and isinstance(saved_overflow.get("proposal"), dict):
                try:
                    cached_plan = Proposal.model_validate(saved_overflow["proposal"])
                    if cached_plan.works:
                        if not self.state.get("tool_traces") and isinstance(saved_overflow.get("tool_traces"), list):
                            self.state["tool_traces"] = list(saved_overflow["tool_traces"])
                        self.stage("规划作品 · 已按人工确认复用超长方案")
                        return cached_plan
                except ValueError:
                    pass

        def diagnose(reply) -> str | None:
            if len(reply.works) > data["count"]:
                return f"返回作品数量（{len(reply.works)}）超出授权数量（{data['count']}），请只保留 {data['count']} 条。"
            if req.skip_product_check and not reply.works:
                return "用户已人工确认主视频为同款商品，请直接基于实拍画面与主播原话生成作品，不要返回空作品。"
            seen = list(previous)
            problems: list[str] = []
            for idx, item in enumerate(reply.works, 1):
                try:
                    validated = self.checked_cut(item.model_copy(deep=True), seen)
                except DurationOverflowError as exc:
                    breakdown = _describe_cut_durations(item, self.lines)
                    excess_s = max(0.1, (exc.actual_ms - exc.max_ms) / 1000.0)
                    problems.append(
                        f"作品 {idx} 总时长 {exc.actual_ms / 1000:.1f} 秒，超出目标 {exc.target_s} 秒允许上限 "
                        f"{exc.max_ms / 1000:g} 秒（多出 {excess_s:.1f} 秒）。各镜实际时长：{breakdown}。"
                        f"请删减或合并次要分镜至少 {excess_s:.1f} 秒，使总时长严格 ≤ {exc.max_ms / 1000:g} 秒（尽量贴近 {exc.target_s} 秒）。"
                    )
                    continue
                except ValueError as exc:
                    problems.append(f"作品 {idx} 未通过校验：{exc}")
                    continue
                voice_issue = self.voice_continuity_issue(validated)
                if voice_issue:
                    problems.append(f"作品 {idx} 口播不连贯：{voice_issue}")
                    continue
                seen.append(validated)
            return "\n".join(problems) if problems else None

        def check(reply):
            if len(reply.works) > data["count"]:
                raise ValueError("返回作品数量超出授权")
            if req.skip_product_check and not reply.works:
                raise ValueError("用户已人工确认主视频为同款商品，请直接基于实拍画面与主播原话生成作品，不要返回空作品或再询问是否同款")
            seen = list(previous)
            valid = True
            for idx, item in enumerate(reply.works, 1):
                try:
                    seen.append(self.checked_cut(item.model_copy(deep=True), seen))
                except ValueError as exc:
                    # Preserve valid siblings, but never promote a bad batch to the paid cache.
                    logger.warning("Finecut proposal work %s validation failed (job=%s): %s", idx, self.job, exc)
                    valid = False
            return valid

        if repair is None:
            # Avoid duplicating cached tool traces across retries of the same job.
            self.state["tool_traces"] = []

        def on_tool_trace(trace: ToolTrace):
            self.state.setdefault("tool_traces", []).append(trace.model_dump())
            tag = "（缓存）" if trace.cached else f"（{trace.ms}ms）"
            suffix = "" if trace.ok else " [失败]"
            self.state["events"].append({
                "label": f"看片工具 · {trace.summary}{tag}{suffix}",
                "time": time.time(),
            })
            self.save()

        def on_correction(attempt: int, total: int, feedback: str):
            first_line = (feedback.splitlines()[0] if feedback else "").strip()
            short = first_line[:90] + ("…" if len(first_line) > 90 else "")
            self.stage(f"规划作品 · 第 {attempt}/{total} 轮校验纠偏：{short}")

        create_prompt = CREATE + fc_skills.render_skills_prompt(
            self.active_skills, categories=("editing", "cover", "copy")
        )
        return self.agent.ask_with_tools(
            create_prompt,
            Proposal,
            data,
            self.files,
            tools_handler=self._make_tool_handler(),
            max_rounds=6,
            check=check,
            diagnose=diagnose,
            max_corrections=2,
            on_correction=on_correction,
            on_tool_trace=on_tool_trace,
        )

    def checked_cut(self, cut, previous):
        resolved = resolve_cut(cut, self.lines)
        if self.cover_redraw_only():
            return restrict(resolved, self.original, self.req)
        if self.agent_only():
            draft = self._active_draft
            if draft is not None and not draft.scenes_changed:
                # Scenes are untouched from verified base: validate cover bounds & Cut schema without needing ASR lines.
                scope = self.allowed.get(resolved.cover.shot.source)
                if not scope or not scope.start <= resolved.cover.shot.start < resolved.cover.shot.start + 34 <= scope.end:
                    raise ValueError("封面镜头越界或来自未核实素材")
                return Cut.model_validate(resolved.model_dump())
            for scene in resolved.scenes:
                if scene.voice:
                    self.ensure_speech_loaded(scene.voice.source)
        cut = validate(restrict(resolved, self.original, self.req), self.allowed, self.lines, self.req)
        if self.req.target not in ("cover", "cover_redraw", "music", "review") and not (
            self.agent_only() and self._active_draft is not None and not self._active_draft.full_recomposed
        ):
            cut = normalize_motion_rhythm(cut)
            cut = normalize_chapter_badges(cut)
            cut = normalize_caption_positions(cut, self.req.instructions)
        if not self.base and not distinctive(cut, previous):
            raise ValueError("缺少差异化切入或开场，请补充另一角度的素材")
        return cut

    def review(self, cut, video, cover):
        req = self.req
        tol_raw = getattr(req, "duration_tolerance", 15)
        context = dict(
            product=req.product,
            facts=req.facts,
            requirements=[req.instructions],
            target_duration_s=int(getattr(req, "target_duration", 60) or 60),
            duration_tolerance_s=max(0, min(30, 15 if tol_raw is None else int(tol_raw))),
        )
        with self.renderer.review_media(video, length(cut)) as media:
            files = [("本版混音成片", media), ("独立封面", cover)]
            return self.reviewer.ask(REVIEW, Review, context, files, video_hash=digest(video))

    def voice_edges(self, cut):
        # Keep this comparison on the machine. The reviewer never receives the ASR.
        base = getattr(self, "base", None)
        if base is not None and (
            self.req.target in ("review", "cover", "cover_redraw")
            or (self.agent_only() and getattr(self, "_active_draft", None) is not None and not self._active_draft.scenes_changed)
        ):
            return base.get("voice_edges", [])
        voiced = [s for s in cut.scenes if s.voice]
        if not voiced:
            return []
        return ["".join(line[2] for line in speech_window(s, self.lines[s.voice.source])["used"])
                for s in (voiced[0], voiced[-1])]

    @staticmethod
    def heard_matches(review, edges):
        def clean(value):
            return re.sub(r"[\W_]", "", value).lower()

        if len(edges) != 2:
            return False
        for phrase, original in zip((review.heard_opening, review.heard_ending), edges):
            if len(clean(phrase)) < 2 or clean(phrase) not in clean(original):
                return False
        return True

    def speech_units(self, cut):
        base = getattr(self, "base", None)
        if base is not None and (
            self.req.target in ("review", "cover", "cover_redraw")
            or (self.agent_only() and getattr(self, "_active_draft", None) is not None and not self._active_draft.scenes_changed)
        ):
            return {tuple(item) for item in base["speech_units"]}
        return {value for scene in cut.scenes if scene.voice
                for row in speech_window(scene, self.lines[scene.voice.source])["used"]
                for value in quantities(row[2])}

    def _wants_silent_video(self) -> bool:
        inst = (getattr(self.req, "instructions", "") or "").strip()
        return bool(re.search(r"(不要口播|不要原声|去掉口播|去掉原声|无口播|纯配乐|仅配乐|只要音乐|纯画面)", inst))

    def voice_continuity_issue(self, cut) -> str:
        """Detect consecutive or excessive mute scenes in a voiced talking-head cut."""
        if self._wants_silent_video():
            return ""
        scenes = cut.scenes
        if not scenes or not any(s.voice for s in scenes):
            return ""
        max_run_count = 0
        max_run_ms = 0
        max_run_start = 0
        max_run_end = 0
        cur_count = 0
        cur_ms = 0
        cur_start = 0
        silent_indices: list[int] = []
        silent_ms = 0
        total_ms = 0
        for idx, scene in enumerate(scenes):
            total_ms += scene.duration
            if scene.voice is None:
                silent_indices.append(idx + 1)
                silent_ms += scene.duration
                if cur_count == 0:
                    cur_start = idx
                cur_count += 1
                cur_ms += scene.duration
                if (cur_count, cur_ms) > (max_run_count, max_run_ms):
                    max_run_count, max_run_ms = cur_count, cur_ms
                    max_run_start, max_run_end = cur_start, idx
            else:
                cur_count = 0
                cur_ms = 0
        if max_run_count >= 2:
            return (
                f"第 {max_run_start + 1}–{max_run_end + 1} 镜连续 {max_run_count} 个分镜缺少主播原声"
                f"（共 {max_run_ms / 1000:.1f} 秒），请用主播讲解原声配合分屏/补镜画面，或删去多余无声空镜。"
            )
        if max_run_ms > 4500:
            return (
                f"第 {max_run_start + 1} 镜存在 {max_run_ms / 1000:.1f} 秒无原声长空镜，"
                "请用主播原声配补镜衔接或缩短转场。"
            )
        if len(scenes) >= 4 and (
            len(silent_indices) >= 3
            or (len(silent_indices) >= 2 and total_ms > 0 and silent_ms / total_ms > 0.18)
        ):
            nums = "、".join(f"#{n}" for n in silent_indices)
            return (
                f"全片有 {len(silent_indices)} 个分镜（{nums}，共 {silent_ms / 1000:.1f} 秒）缺少主播原声，"
                "请改为声画分离补镜保留主播讲解，或删去多余无声空镜。"
            )
        return ""

    def evidence_gap(self, cut):
        if self.req.target == "review":
            return self.base["evidence_gap"]
        facts = quantities(self.req.facts)
        spoken = self.speech_units(cut)
        if inconsistent(spoken, facts):
            return "原声与商品资料中的数值或单位不一致，请核实。"
        cover_texts = list(dict.fromkeys([strip_emphasis(cut.cover.title), *cut.cover.all_texts()]))
        publish_texts = [
            strip_emphasis(cut.publish_title),
            strip_emphasis(cut.publish_body),
            *(strip_emphasis(tag) for tag in cut.hashtags),
        ]
        # Check consumer-facing labels only (exclude internal notes in cut.alternatives and
        # scene.evidence so honest notes like "删除领券话术/不带直播链接" never self-trigger a block).
        labels = [
            strip_emphasis(cut.title),
            *cover_texts,
            *(t for t in publish_texts if t),
        ]
        if any(quantities(label) - (spoken | facts) for label in labels):
            return "标题、封面或发布文案含缺少同款证据的数值，请核实。"
        # Use the final, scope-restricted edit order, never source timestamps
        # or the before/after context supplied to the creator.
        voice_parts = []
        caption_parts = []
        for scene in cut.scenes:
            caption = scene.all_caption_text()
            caption_parts.append(caption)
            for extra_label in (scene.badge, scene.editorial_title):
                if extra_label:
                    clean_extra = strip_emphasis(extra_label)
                    labels.append(clean_extra)
                    if quantities(clean_extra) - (spoken | facts):
                        return "角标或对照卡标题含缺少同款证据的数值，请核实。"
            if evidence_conflict(caption):
                return "字幕中的实拍动作或商品条件待核实，请与原声对照。"
            if scene.voice:
                used = speech_window(scene, self.lines[scene.voice.source])["used"]
                voice_parts.extend(line[2] for line in used)
                original = "".join(line[2] for line in used)
                if evidence_conflict(original):
                    return "入选原话中的实拍动作或商品条件待核实。"
                if quantities(caption) - quantities(original):
                    return "字幕的数值或单位与本镜原声不符，请保留主播原话。"
                if not caption or any(b[0] - a[1] > 1500 for a, b in zip(used, used[1:])):
                    return "口播缺字幕或句间存在长停顿，请核对原声。"
            else:
                voice_parts.append(None)
                if quantities(caption) - (spoken | facts):
                    return "无口播字幕的数值缺少已核实商品资料或原声依据。"
        voiced = any(scene.voice for scene in cut.scenes)
        if voiced:
            voice_issue = self.voice_continuity_issue(cut)
            if voice_issue:
                return voice_issue
        if not voiced and (any(self.lines.values()) or self.remix_only()):
            if not self._wants_silent_video():
                return "有可用口播但方案未安排原声，请保留讲解或明确要求纯配乐。"
        if any(map(price_claim, [strip_emphasis(cut.angle), *labels])):
            return "含未经核实的价格或优惠，请核对原声、标题、字幕、封面与发布文案。"
        if any(map(risky_claim, labels)):
            return "标题、封面或文案含待核实的活动或商品条件，请核对。"
        if continuous_promotion(voice_parts):
            return "连续口播中含未经核实的价格或活动，请核对入选原话。"
        if continuous_promotion(caption_parts):
            return "连续字幕中含未经核实的价格或活动，请核对相邻镜头的字幕。"
        return ""

    def review_gap(self, review, spoken):
        claims = review.assertions()
        if any(map(price_claim, claims)):
            return "审片涉及未经核实的价格或优惠，不能自动采用。"
        facts = quantities(self.req.facts)
        for claim in claims:
            values = quantities(claim)
            if values - (spoken | facts) or inconsistent(values, spoken) or inconsistent(values, facts):
                return "审片中的数值或单位与原声、商品资料不符，请勿据贴片修改。"
        if any(risky_claim(claim, check_hearing=False) for claim in claims):
            return "审片涉及待核实的商品、活动或音画证据，不能自动采用。"
        return ""

    def _is_base_revision(self) -> bool:
        return self.base is not None and self.original is not None

    def agent_only(self) -> bool:
        return bool(getattr(self, "base", None) and getattr(self, "original", None) and self.req.target == "agent")

    def cover_redraw_only(self) -> bool:
        return bool(self.base and self.original and self.req.target == "cover_redraw")

    def cover_only(self) -> bool:
        return bool(self.base and self.original and self.req.target == "cover")

    def remix_only(self):
        return self.base and self.req.target == "music" and self.req.music not in {"auto", "keep"}

    @staticmethod
    def render_key(cut):
        return fingerprint([cut.music, cut.cover.model_dump(),
                            [s.model_dump(exclude={"evidence", "locked"}) for s in cut.scenes]])

    @staticmethod
    def _video_signature(cut):
        return fingerprint([cut.music, [s.model_dump(exclude={"evidence", "locked"}) for s in cut.scenes]])

    def _can_reuse_base_video(self, cut, track) -> bool:
        if not self.base or self.original is None or track is not None:
            return False
        return self._video_signature(cut) == self._video_signature(self.original)

    def _prepare_ai_cover_backdrop(
        self,
        idx: int,
        cut: Cut,
        *,
        force_redraw: bool = False,
        style_hint: str = "",
    ) -> Path | None:
        """Generate or reuse a cached AI-cleaned 3:4 backdrop from the sharpest cover frame (Plan A).

        Gracefully returns None (falling back to local frame cover) if disabled, unconfigured,
        or if the image generation provider fails.
        """
        raw_settings = self.store.cached("finecut-settings") or {}
        if isinstance(raw_settings, dict) and raw_settings.get("ai_cover_enabled") is False:
            return None
        if not (self.cfg.image_base_url and self.cfg.image_model):
            return None
        api_key = _read_secret("image_generation_api_key")
        if not api_key:
            return None

        from ..ai.image_generation import MAX_IMAGE_BYTES, image_extension

        skill_prompt = fc_skills.resolve_cover_backdrop_prompt_from_skills(self.active_skills)
        prompt = build_ai_cover_backdrop_prompt(
            self.req.product,
            self.req.facts,
            skill_prompt=skill_prompt,
            style_hint=style_hint,
        )
        try:
            sharp_shot = self.renderer.pick_sharp_cover_shot(cut.cover.shot)
            ref_frame = self.renderer.extract_clean_cover_frame(sharp_shot)
            cache_dir = self.root / "_ai_covers"
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_key = fingerprint([
                "finecut-ai-cover-backdrop-v2",
                digest(ref_frame),
                self.cfg.image_base_url,
                self.cfg.image_model,
                prompt,
            ])
            if not force_redraw:
                for ext in (".png", ".jpg", ".webp"):
                    existing = cache_dir / f"{cache_key}{ext}"
                    if existing.is_file() and existing.stat().st_size > 0:
                        self.stage(f"作品 {idx+1} · 复用已缓存的 AI 封面背景")
                        self.usage(dict(stage="cover_image", cached=True, input=0, output=0, ms=0))
                        return existing

            self.stage(f"作品 {idx+1} · AI 净化重绘封面背景")
            t0 = time.monotonic()
            image_bytes, _content_type = providers.interruptible_network_call(
                "image_generation",
                (self.cfg.model_dump(), api_key, str(ref_frame), prompt),
                checkpoint=self.ctx.checkpoint,
                deadline_seconds=self.cfg.image_timeout_seconds,
            )
            if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
                raise providers.ProviderError("封面生图返回内容为空或超出大小限制")
            ext = image_extension(image_bytes)
            if ext is None:
                raise providers.ProviderError("封面生图返回内容不是有效的 PNG、JPEG 或 WebP 图片")
            cached_path = cache_dir / f"{cache_key}{ext}"
            tmp_path = cache_dir / f"{cache_key}.{new_id('tmp')}{ext}"
            try:
                tmp_path.write_bytes(image_bytes)
                if force_redraw:
                    for old_ext in (".png", ".jpg", ".webp"):
                        if old_ext != ext:
                            (cache_dir / f"{cache_key}{old_ext}").unlink(missing_ok=True)
                tmp_path.replace(cached_path)
            finally:
                tmp_path.unlink(missing_ok=True)
            self.usage(dict(
                stage="cover_image",
                cached=False,
                input=0,
                output=0,
                ms=round((time.monotonic() - t0) * 1000),
            ))
            return cached_path
        except (providers.ProviderError, ValueError, MediaError, OSError) as exc:
            logger.warning("Finecut AI cover backdrop failed, falling back to local frame (job=%s): %s", self.job, exc)
            self.stage(f"作品 {idx+1} · AI 封面背景重绘失败，已自动回退本地实拍封面（{str(exc)[:100]}）")
            return None

    def make(self, idx, cut, previous, track):
        req = self.req
        reviews: list[dict] = []
        stop_reason = "approved"
        seen = set()
        for cycle in range(3):
            cut = self.checked_cut(cut, previous)
            self.renderer.adapt(cut)
            if (
                cycle < 2
                and req.target not in ("review", "cover", "cover_redraw", "music")
                and not (self.agent_only() and self._active_draft is not None and not self._active_draft.full_recomposed)
                and not self.remix_only()
            ):
                voice_issue = self.voice_continuity_issue(cut)
                if voice_issue:
                    self.stage(f"作品 {idx+1} · 检测到过多无原声分镜，自动返修补齐主播口播")
                    seen.add(self.render_key(cut))
                    silent_nums = "、".join(
                        f"#{i + 1}" for i, s in enumerate(cut.scenes) if s.voice is None
                    )
                    auto_review = Review(
                        verdict="返修",
                        summary=voice_issue[:300],
                        findings=[
                            Finding(
                                level="必须修复",
                                where=f"分镜 {silent_nums}" if silent_nums else "全片口播衔接",
                                observation=voice_issue[:300],
                                remedy=(
                                    "将分屏、对照卡与细节特写改为声画分离补镜（保留主播讲解原声 voice，"
                                    "只换 panels 或在有声镜内加 sub_shots），不要插入连续无声分镜；"
                                    "若干净口播时长不足目标时长，直接删去多余无声空镜保留紧凑全程有声成片。"
                                ),
                            )
                        ],
                        can_inspect_video=True,
                        can_inspect_audio=True,
                    )
                    try:
                        reply = self.propose(
                            previous,
                            dict(
                                current=to_planned_cut(cut, self.lines),
                                review=auto_review.model_dump(),
                                cycle=cycle + 1,
                            ),
                        )
                        if reply.works:
                            candidate = self.checked_cut(reply.works[0], previous)
                            if self.render_key(candidate) not in seen:
                                cut = candidate
                                continue
                    except providers.ProviderError:
                        self.state["question"] = "返修请求异常，结果待确认。请核查服务商记录后恢复。"
                        self.save()
                        raise
                    except ValueError as exc:
                        logger.warning("Auto voice-continuity repair skipped (job=%s): %s", self.job, exc)
            out = self.folder / f"work-{idx+1}-{cycle}"
            draft = self._active_draft
            force_redraw = req.target == "cover_redraw" or bool(draft and draft.force_cover_redraw)
            style_hint = draft.cover_style_hint if draft else ""
            reuse_base_video = bool(
                self.base and (req.target in ("cover", "cover_redraw", "review") or self._can_reuse_base_video(cut, track))
            )
            if reuse_base_video:
                verify_pair(self.base)
                out.mkdir()
                video, cover = out / "video.mp4", out / "cover.jpg"
                shutil.copyfile(self.base["video"], video)
                cover_unchanged = (
                    req.target == "review"
                    or (
                        not force_redraw
                        and req.target not in ("cover", "cover_redraw")
                        and self.original is not None
                        and cut.cover.model_dump() == self.original.cover.model_dump()
                    )
                )
                if cover_unchanged:
                    shutil.copyfile(self.base["cover"], cover)
                else:
                    backdrop = self._prepare_ai_cover_backdrop(
                        idx, cut, force_redraw=force_redraw, style_hint=style_hint
                    )
                    if req.target == "cover_redraw" and backdrop is None:
                        raise ValueError("AI 封面背景重绘失败或未配置，请检查封面生图模型设置")
                    if backdrop is None:
                        self.stage(f"作品 {idx+1} · 合成 3:4 封面")
                    self.renderer.cover(cut.cover, cover, backdrop=backdrop)
            else:
                self.stage(f"作品 {idx+1} · 剪辑与混音 · " + cut.angle)
                backdrop = self._prepare_ai_cover_backdrop(
                    idx, cut, force_redraw=force_redraw, style_hint=style_hint
                )
                video, cover = self.renderer.render(cut, track, out, cover_backdrop=backdrop)
            warnings = list(self.base.get("warnings", []) if reuse_base_video else self.renderer.warnings)
            if req.target == "all" and req.allow_duration_overflow:
                target_s = max(15, min(150, int(getattr(req, "target_duration", 60) or 60)))
                tol_raw = getattr(req, "duration_tolerance", 15)
                tol_s = max(0, min(30, 15 if tol_raw is None else int(tol_raw)))
                max_ms = min(180000, (target_s + tol_s) * 1000)
                if length(cut) > max_ms:
                    warnings.append(
                        f"已按人工确认保留超长版本（总时长 {length(cut) / 1000:.1f} 秒，超出原设定上限 {max_ms / 1000:g} 秒）"
                    )
            for warning in warnings:
                self.stage(f"作品 {idx+1} · {warning}")
            edges = self.voice_edges(cut)
            spoken = self.speech_units(cut)
            voice_audible = (self.base.get("voice_audible", False) if reuse_base_video
                             else self.renderer.voice_audible)
            gap = ""
            if not self.renderer.audible_mix(video):
                gap = "成片静音或音量过低，请核实音轨。"
            elif edges and not voice_audible:
                gap = "混音前的原声静音或音量过低，配乐不能代替口播。"
            break
        work = self.base["work"] if self.base else new_id("work")
        revision = 1 + sum(v["work"] == work for v in versions(self.store, req.session))
        at, moved = mapped_position(self.original, cut, req.position) if self.base else (0, False)
        version = dict(id=new_id("version"), work=work, session=req.session, revision=revision,
                       job=self.job, asset_id=req.sources[0].id, product=req.product,
                       base=req.base, position=at, moved=moved, duration=length(cut),
                       cut=cut.model_dump(), warnings=warnings, reviews=reviews, approved=True,
                       repair_stop_reason=stop_reason, evidence_gap=gap, voice_edges=edges,
                       voice_audible=voice_audible, speech_units=[list(pair) for pair in sorted(spoken)],
                       video=str(video), cover=str(cover), video_hash=digest(video), cover_hash=digest(cover))
        self.ctx.hash_checkpoint(force=True)
        version["evidence_stamp"] = evidence_stamp(version)
        self.store.commit_result(work_key(self.job, idx), version, [("finecut", version)],
                                 job_id=self.job, owner=self.ctx.owner)
        return version

    def run(self):
        req = self.req
        track = None
        if req.target != "review":
            if req.music == "library":
                if not req.track:
                    raise ValueError("请先从本地音乐库选择曲目")
                from . import resources
                resolved = resources.resolve_library_track(
                    req.music_dir, req.track, self.settings.ffmpeg, self.settings.ffprobe
                )
                track = Path(resolved["path"]) if isinstance(resolved, dict) else Path(resolved)
                if not track.is_file():
                    raise ValueError("所选本地音乐库曲目不存在")
            elif req.track:
                audio = self.store.get("finecut_music", req.track)
                track = Path(audio["path"])
                if not track.is_file() or digest(track) != audio["hash"]:
                    raise ValueError("音乐文件已变更，请重新导入")
        if not self.analyze():
            return {"question": self.state["question"]}
        current_source_ids = [s.id for s in req.sources]
        previous = []
        self.previous_sources = {}
        if not req.base:
            for v in versions(self.store, req.session):
                if v["job"] == self.job:
                    continue
                prior_cut = Cut.model_validate(v["cut"])
                previous.append(prior_cut)
                prior_req = self.store.job(v["job"])["payload"]["request"]
                if (Request.model_validate(prior_req).sources == req.sources
                        and len(self.allowed) == len(req.sources)):
                    self.previous_sources[id(prior_cut)] = current_source_ids
                else:
                    previous.pop()
        if req.target == "review":
            cut = self.original.model_copy(deep=True)
            cut.changes = "仅复审，沿用原版成片与封面"
            plan_works, plan_question, plan_details = [cut], "", None
        elif self.remix_only():
            cut = self.original.model_copy(deep=True)
            cut.music = req.music
            cut.changes = "仅调整全片配乐"
            plan_works, plan_question, plan_details = [cut], "", None
        elif self.cover_redraw_only():
            cut = self.original.model_copy(deep=True)
            cut.changes = (req.instructions or "重新绘制 3:4 封面 AI 棚拍背景").strip()[:300]
            plan_works, plan_question, plan_details = [cut], "", None
        elif self.agent_only():
            self.stage("Agent 决策 · 按需调用工具修改作品")
            draft, agent_question, plan_details = self.propose_agent()
            self._active_draft = draft
            if not draft.any_mutation() and agent_question:
                plan_works, plan_question = [], agent_question
            else:
                plan_works, plan_question = [draft.cut], agent_question
        elif self.cover_only():
            self.stage("规划封面 · 挑选封面画面与四层文案")
            patch = self.propose_cover()
            cut = self.original.model_copy(deep=True)
            cut.cover = patch.cover
            cut.changes = patch.changes
            cut.alternatives = list(patch.alternatives)
            plan_works, plan_question, plan_details = [cut], patch.question, self.agent.last_details
        else:
            self.stage("规划作品 · 筛选购买疑问与实拍依据")
            # The validated CREATE response is the checkpoint, scoped to model and input.
            plan = self.propose(previous)
            plan_works, plan_question, plan_details = plan.works, plan.question, self.agent.last_details
            if req.target == "all" and not req.allow_duration_overflow and plan_works:
                overflow_err, actual_s = self._check_only_duration_overflow(plan_works, previous)
                if overflow_err is not None:
                    max_s = overflow_err.max_ms / 1000.0
                    if getattr(self, "_last_overflow_key", None):
                        self.store.cache(
                            self._last_overflow_key,
                            {
                                "proposal": plan.model_dump(),
                                "tool_traces": list(self.state.get("tool_traces") or []),
                            },
                        )
                    self.state["question"] = (
                        f"已自动精简 2 轮，当前方案总时长仍为 {actual_s:.1f} 秒"
                        f"（超出目标 {overflow_err.target_s} 秒允许上限 {max_s:g} 秒，多出 {actual_s - max_s:.1f} 秒）。"
                        "是否保留该超长版本直接出片，或调整目标时长 / 补充精简要求后重试？"
                    )
                    self.state["confirm_action"] = "allow_duration_overflow"
                    self.state["overflow_duration_s"] = round(actual_s, 1)
                    self.state["max_duration_s"] = round(max_s, 1)
                    self.state["issues"] = []
                    self.save()
                    return {"question": self.state["question"]}
        self.state.pop("confirm_action", None)
        self.state.pop("overflow_duration_s", None)
        self.state.pop("max_duration_s", None)
        self.state["question"] = plan_question or ("缺少可信的不同角度，请补充素材或减少数量"
                                                   if len(plan_works) < req.count else "")
        self.state["issues"] = []
        # Reconstruct completed IDs from this policy's per-work checkpoints on resume.
        self.state["completed"] = []
        self.save()
        last_error = None
        for i, cut in enumerate(plan_works):
            try:
                version = self.store.cached(work_key(self.job, i))
                if not version or not current_evidence(version):
                    version = self.make(i, cut, previous, track)
                if version["id"] not in self.state["completed"]:
                    self.state["completed"].append(version["id"])
                added = Cut.model_validate(version["cut"])
                previous.append(added)
                self.previous_sources[id(added)] = current_source_ids
                self.stage(f"作品 {i+1} · 已完成")
            except (ValueError, MediaError, providers.ProviderError) as exc:
                last_error = exc
                logger.warning("Finecut work %s failed (job=%s): %s", i + 1, self.job, exc)
                self.state["issues"].append(f"作品 {i+1} · {exc}")
                self.save()
                if isinstance(exc, providers.ProviderError):
                    # An uncertain submission must stop further spending in this job.
                    raise
        if self.state["completed"]:
            self.stage("已保留本次结果")
        if self.state["issues"]:
            details = getattr(last_error, "details", None) or self.agent.last_details or plan_details
            if isinstance(details, dict):
                details = {**details, "reason": "；".join(self.state["issues"])}
            if not self.state["completed"]:
                msg = self.state["issues"][0] if len(self.state["issues"]) == 1 else "；".join(self.state["issues"])
                raise ProtocolDiagnosticError(msg, details)
            raise ProtocolDiagnosticError("部分作品制作失败，请查看精剪 Agent 中的处理提示", details)
        return dict(versions=self.state["completed"], question=self.state["question"])


def produce(ctx, settings):
    return Production(ctx, settings).run()
