import argparse
import json
import logging
import mimetypes
import os
import sqlite3
import threading
import time
from pathlib import Path

from .core.config import Settings
from .core.performance import Performance, attempt, current_performance
from .core.domain import Asset, Candidate, Plan, Product, Transcript, new_id
from .media.editing import build_plan, validate_plan
from .media.exporting import export_plan
from .media.processing import convert_to_mp4, import_asset
from .core.storage import DATABASE_BUSY_MESSAGE, LeaseLost, SessionStopping, Store, is_database_busy, retry_database_busy

logger = logging.getLogger("douyincut.worker")
CLOUD_JOB_KINDS = ("analyze", "cover", "finecut")
LIVE_CLIP_JOB_KINDS = ("live_product_clips",)
FAST_LOCAL_PRIORITY_KINDS = ("import",)


class Paused(Exception):
    pass


class Cancelled(Exception):
    pass


class Context:
    def __init__(self, store: Store, job: dict, owner: str):
        self.store, self.job, self.owner = store, job, owner
        self.lost = False
        self._next_hash_poll = 0.0

    def checkpoint(self):
        if self.lost:
            raise Cancelled("任务租约失效")
        state = retry_database_busy(self.store.job, self.job["id"])["state"]
        self._check_state(state)

    @staticmethod
    def _check_state(state):
        if state == "pause_requested":
            raise Paused()
        if state == "cancel_requested":
            raise Cancelled()

    def _import_control(self):
        with self.store.connection() as conn:
            return conn.execute("SELECT state,owner,lease FROM jobs WHERE id=?",
                                (self.job["id"],)).fetchone()

    def hash_checkpoint(self, *, force=False):
        if self.lost:
            raise Cancelled("任务租约失效")
        now = time.monotonic()
        if not force and now < self._next_hash_poll:
            return
        row = retry_database_busy(self._import_control)
        if (self.lost or not row or row["owner"] != self.owner or not row["lease"]
                or row["lease"] < time.time() or row["state"] not in {"running", "pause_requested", "cancel_requested"}):
            self.lost = True
            raise Cancelled("任务租约失效")
        self._check_state(row["state"])
        self._next_hash_poll = now + 0.1

    def progress(self, value):
        retry_database_busy(self.store.progress, self.job["id"], self.owner, value)


class Worker:
    def __init__(self, settings: Settings, *, interruptible_cloud: bool = False):
        from .integrations.jianying.cover_sync import CoverTracker
        self.cover_tracker = CoverTracker()
        self.settings = settings
        self.interruptible_cloud = interruptible_cloud
        settings.prepare()
        self.store = Store(settings.database)
        self.owner = new_id("worker")

    def _finalize_live_import(self, job: dict, result: dict) -> dict:
        store = self.store
        payload = job["payload"]
        asset_id = result["asset_id"]
        snapshot = payload.get("auto_roughcut_snapshot") if payload.get("auto_roughcut") else None
        finecut_only_import = bool(payload.get("auto_finecut") or payload.get("purpose") == "finecut")
        if payload.get("live_product_clip_id") and payload.get("product_name") and not finecut_only_import:
            from .ai.roughcut import DEFAULT_INSTRUCTIONS
            from .projects.service import ProjectDraft, new_project_draft, save_draft
            if isinstance(snapshot, dict):
                draft = ProjectDraft(
                    product_name=str(payload["product_name"]).strip(),
                    prompt_id=snapshot.get("prompt_id"),
                    prompt_name=str(snapshot.get("prompt_name") or "").strip(),
                    instructions=str(snapshot.get("instructions") or "").strip() or DEFAULT_INSTRUCTIONS,
                    supplement="",
                    target_duration_us=int(snapshot.get("target_duration_us", 60_000_000)),
                    duration_tolerance_us=int(snapshot.get("duration_tolerance_us", 15_000_000)),
                )
            else:
                draft = new_project_draft(store, product_name=payload["product_name"])
            save_draft(store, asset_id, draft)
        if payload.get("live_segment_id"):
            from .live_monitoring import LiveStore
            LiveStore(store).finish_import(payload["live_segment_id"], asset_id)
        if payload.get("live_product_clip_id"):
            from .live_monitoring import LiveStore
            LiveStore(store).finish_product_clip_import(payload["live_product_clip_id"], asset_id)
        if payload.get("auto_roughcut") and isinstance(snapshot, dict):
            result = self._enqueue_auto_roughcut(job, asset_id, payload, snapshot, result)
        fc_snapshot = payload.get("auto_finecut_snapshot") if payload.get("auto_finecut") else None
        if payload.get("auto_finecut") and isinstance(fc_snapshot, dict):
            result = self._enqueue_auto_finecut(job, asset_id, payload, fc_snapshot, result)
        return result

    def _enqueue_auto_finecut(self, job: dict, asset_id: str, payload: dict, snapshot: dict, result: dict) -> dict:
        store = self.store
        if result.get("finecut_job_id"):
            return result
        product_name = str(payload.get("product_name") or "").strip()
        if not product_name:
            logger.warning("Skipping auto finecut for asset %s: missing product name", asset_id)
            return result
        from .finecut.routes import enqueue_auto_finecut_for_asset
        try:
            fc_job = retry_database_busy(enqueue_auto_finecut_for_asset, store, asset_id, product_name, snapshot)
        except SessionStopping:
            logger.warning("Skipping auto finecut for asset %s because desktop session is stopping", asset_id)
            return result
        session_id = ((fc_job.get("payload") or {}).get("request") or {}).get("session") or ""
        updated = {**result, "finecut_job_id": fc_job["id"], "finecut_session_id": session_id}
        retry_database_busy(store.cache, f"job-result:{job['id']}", updated)
        return updated

    def _enqueue_auto_roughcut(self, job: dict, asset_id: str, payload: dict, snapshot: dict, result: dict) -> dict:
        store = self.store
        if result.get("analyze_job_id"):
            return result
        asset = Asset.model_validate(store.get("asset", asset_id))
        if not asset.has_audio:
            logger.warning("Skipping auto roughcut for asset %s: source media has no audio track", asset_id)
            return result
        product_name = str(payload.get("product_name") or "").strip()
        if not product_name:
            logger.warning("Skipping auto roughcut for asset %s: missing product name", asset_id)
            return result
        from .ai.roughcut import DEFAULT_INSTRUCTIONS
        with store.connection() as conn:
            active = conn.execute(
                "SELECT id FROM jobs WHERE kind='analyze' AND json_extract(payload,'$.asset_id')=? "
                "AND state IN ('queued','running','pause_requested','paused','cancel_requested') LIMIT 1",
                (asset_id,),
            ).fetchone()
        if active is not None:
            updated = {**result, "analyze_job_id": active["id"]}
            retry_database_busy(store.cache, f"job-result:{job['id']}", updated)
            return updated
        analyze_payload = {
            "asset_id": asset_id,
            "config": snapshot["config"],
            "product_name": product_name,
            "prompt_id": snapshot.get("prompt_id"),
            "prompt_name": str(snapshot.get("prompt_name") or "").strip(),
            "instructions": str(snapshot.get("instructions") or "").strip() or DEFAULT_INSTRUCTIONS,
            "supplement": "",
            "target_duration_us": int(snapshot.get("target_duration_us", 60_000_000)),
            "duration_tolerance_us": int(snapshot.get("duration_tolerance_us", 15_000_000)),
            "refresh_asr": False,
        }
        try:
            analyze_job = retry_database_busy(store.enqueue, "analyze", analyze_payload)
        except SessionStopping:
            logger.warning("Skipping auto roughcut for asset %s because desktop session is stopping", asset_id)
            return result
        updated = {**result, "analyze_job_id": analyze_job["id"]}
        retry_database_busy(store.cache, f"job-result:{job['id']}", updated)
        return updated

    def execute(self, job, ctx):
        store, settings = self.store, self.settings
        key = f"job-result:{job['id']}"
        cached = store.cached(key)
        current_performance().cache("job", cached is not None)
        if cached is not None:
            if job["kind"] == "import":
                return self._finalize_live_import(job, cached)
            return cached
        payload = job["payload"]
        objects, followup = [], None
        if job["kind"] == "import":
            original_source = Path(payload["path"])
            source_path = original_source
            display_name = payload.get("display_name")
            if source_path.suffix.lower() == ".ts":
                converted_path = settings.data_dir / "recordings" / "imports" / f"{job['id']}.mp4"
                convert_to_mp4(source_path, converted_path, settings, ctx.checkpoint)
                source_path = converted_path
                if display_name:
                    display_name = f"{Path(display_name).stem}.mp4"
            asset = import_asset(source_path, settings, ctx.hash_checkpoint,
                                 final_checkpoint=lambda: ctx.hash_checkpoint(force=True))
            asset.source_monitor_id = payload.get("source_monitor_id")
            asset.original_path = payload.get("original_path")
            asset.original_file_id = payload.get("original_file_id")
            if payload.get("purpose") == "finecut" or payload.get("auto_finecut"):
                asset.purpose = "finecut"
            if display_name:
                asset.name = display_name
            objects.append(("asset", asset.model_dump()))
            result = {"asset_id": asset.id}
        elif job["kind"] in {"export", "preview"}:
            plan = Plan.model_validate(store.get("plan", payload["plan_id"], payload["revision"]))
            if job["kind"] == "export" and plan.status != "approved":
                raise ValueError("最终导出需要先审核确认方案")
            assets = {clip.source_asset_id: Asset.model_validate(store.get("asset", clip.source_asset_id)) for clip in plan.clips}
            candidates = {clip.candidate_id: Candidate.model_validate(store.get("candidate", clip.candidate_id)) for clip in plan.clips}
            product = Product.model_validate(store.get("product", plan.product_id))
            validate_plan(plan, product, candidates, assets)
            result = export_plan(plan, assets, settings, job["id"], package=payload["format"] == "package",
                                 checkpoint=ctx.checkpoint, progress=ctx.progress, preview=job["kind"] == "preview")
            objects.append(("export", result))
        elif job["kind"] == "live_product_clips":
            from .live_monitoring.service import generate_period_product_clips
            result = generate_period_product_clips(store, settings, payload,
                                                    checkpoint=ctx.checkpoint, progress=ctx.progress)
        elif job["kind"] == "finecut":
            from .finecut.service import produce
            result = produce(ctx, settings)
        elif job["kind"] == "cover":
            from .ai.image_generation import MAX_IMAGE_BYTES
            from .ai.providers import CloudConfig, ProviderError, image_api_key, interruptible_network_call
            config = CloudConfig.model_validate(payload["config"])
            config.require_image_connection()
            api_key = image_api_key(config)
            plan = Plan.model_validate(store.get("plan", payload["plan_id"], payload["revision"]))
            if payload["asset_id"] != plan.clips[0].source_asset_id:
                raise ValueError("封面任务的视频项目与方案不匹配")
            ctx.progress(0.05)
            image_bytes, content_type = interruptible_network_call(
                "image_generation",
                (config.model_dump(), api_key, payload["reference_path"], payload["prompt"]),
                checkpoint=ctx.checkpoint,
                deadline_seconds=config.image_timeout_seconds,
            )
            if len(image_bytes) > MAX_IMAGE_BYTES:
                raise ProviderError("封面生图服务返回的图片文件过大")
            extension = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}[content_type]
            output_dir = settings.data_dir / "covers" / payload["asset_id"]
            output_dir.mkdir(parents=True, exist_ok=True)
            from .media.processing import prepare_cover_jpeg
            source_path = output_dir / f"{job['id']}.source{extension}"
            original_path = output_dir / f"{job['id']}.original{extension}"
            output_path = output_dir / f"{job['id']}.jpg"
            temporary_path = output_dir / f"{job['id']}.tmp.jpg"
            source_path.write_bytes(image_bytes)
            width, height = prepare_cover_jpeg(source_path, temporary_path, settings, checkpoint=ctx.checkpoint)
            if not temporary_path.is_file() or temporary_path.stat().st_size > MAX_IMAGE_BYTES:
                raise ProviderError("3:4 封面转换失败或结果文件过大")
            os.replace(temporary_path, output_path)
            os.replace(source_path, original_path)
            result = {"cover_id": job["id"], "path": str(output_path.resolve()),
                      "content_type": "image/jpeg", "plan_id": plan.id,
                      "revision": plan.revision, "size": f"{width}x{height}",
                      "original_path": str(original_path.resolve()), "original_content_type": content_type}
        elif job["kind"] == "jianying":
            from .integrations.jianying.service import create_jianying_draft
            plan = Plan.model_validate(store.get("plan", payload["plan_id"], payload["revision"]))
            assets = {clip.source_asset_id: Asset.model_validate(store.get("asset", clip.source_asset_id))
                      for clip in plan.clips}
            candidates = {clip.candidate_id: Candidate.model_validate(store.get("candidate", clip.candidate_id))
                          for clip in plan.clips}
            product = Product.model_validate(store.get("product", plan.product_id))
            validate_plan(plan, product, candidates, assets)
            result = create_jianying_draft(plan, assets, settings, job["id"],
                                           checkpoint=ctx.checkpoint, progress=ctx.progress,
                                           cover_image_path=Path(payload["cover_path"]) if payload.get("cover_path") else None,
                                           reference_image_paths=tuple(Path(path) for path in payload.get("reference_paths", ())),
                                           store=store)
            if payload.get("cover_path"):
                self.cover_tracker.created.put(Path(result["draft_path"]))
        elif job["kind"] == "analyze":
            from .ai.providers import CloudConfig, transcribe
            from .ai.roughcut import (RoughcutRequest, TimeSelection, candidates_from_intervals,
                                   combine_instructions, select_intervals, validate_selection_duration,
                                   validate_transcripts)
            asset = Asset.model_validate(store.get("asset", payload["asset_id"]))
            config = CloudConfig.model_validate(payload["config"])
            workdir = settings.data_dir / "analysis" / job["id"]
            workdir.mkdir(parents=True, exist_ok=True)
            request = RoughcutRequest.model_validate({field: payload[field] for field in RoughcutRequest.model_fields
                                                     if field in payload})
            transcripts = validate_transcripts(transcribe(asset, config, settings, store, workdir, ctx.checkpoint,
                                                          lambda p: ctx.progress(p * 0.7), require_sentence_timing=True,
                                                          refresh_scope=job["id"] if request.refresh_asr else None,
                                                          job_id=job["id"] if self.interruptible_cloud else None,
                                                          max_concurrency=config.asr_concurrency), asset)
            # Publish the complete source dialogue before calling the planner, even if it later fails.
            retry_database_busy(
                store.cache,
                f"roughcut-transcript:{job['id']}",
                {"job_id": job["id"], "source_asset_id": asset.id,
                 "duration_us": asset.duration_us, "ready": True,
                 "sentences": [t.model_dump() for t in transcripts]},
            )
            ctx.progress(0.7)
            ctx.checkpoint()
            selection_key = f"roughcut-timestamps-v1:{job['id']}"
            selected = store.cached(selection_key)
            current_performance().cache("decision", selected is not None)
            if selected is None:
                operation = (store, job["id"], ctx.checkpoint) if self.interruptible_cloud else None
                selected = select_intervals(transcripts, request, config, asset.duration_us,
                                            operation=operation).model_dump()
                store.cache(selection_key, selected)
            ctx.checkpoint()
            product = Product(name=request.product_name, confirmed=True)
            decision = TimeSelection.model_validate(selected)
            validate_selection_duration(decision, request.target_duration_us, request.duration_tolerance_us)
            candidates = candidates_from_intervals(decision, transcripts, product.id)
            plan = build_plan(product, candidates, {asset.id: asset}, transcripts, request.target_duration_us,
                              combine_instructions(request.instructions, request.supplement),
                              ordered_ids=[c.id for c in candidates],
                              tolerance_us=request.duration_tolerance_us,
                              prompt_name=request.prompt_name)
            result = {"asset_id": asset.id, "product_id": product.id, "plan_id": plan.id,
                      "candidate_ids": [c.id for c in candidates], "transcript_count": len(transcripts),
                      "selected_intervals": decision.model_dump()["clips"], "timestamp_unit": "milliseconds",
                      "mode": "asr_text_roughcut"}
            rows = [("product", product.model_dump()), ("plan", plan.model_dump())]
            rows += [("candidate", c.model_dump()) for c in candidates]
            rows += [("transcript", {"id": new_id("transcript"), "segment": t.model_dump()}) for t in transcripts]
            retry_database_busy(
                store.commit_result,
                key,
                result,
                rows,
                ("preview", {"plan_id": plan.id, "revision": plan.revision, "format": "mp4"}),
                job_id=job["id"],
                owner=ctx.owner,
                replace_transcripts_for=asset.id,
            )
            return result
        else:
            raise ValueError("未知任务类型")
        retry_database_busy(store.commit_result, key, result, objects, followup, job_id=job["id"], owner=ctx.owner)
        if job["kind"] == "import":
            original_source = Path(payload["path"]).resolve()
            imports_root = (settings.data_dir / "recordings" / "imports").resolve()
            converted_path = (settings.data_dir / "recordings" / "imports" / f"{job['id']}.mp4").resolve()
            if (original_source.suffix.lower() == ".ts"
                    and original_source != converted_path
                    and original_source.is_relative_to(imports_root)):
                original_source.unlink(missing_ok=True)
            result = self._finalize_live_import(job, result)
        return result

    def run_once(
        self,
        *,
        owner: str | None = None,
        kinds: tuple[str, ...] | None = None,
        exclude_kinds: tuple[str, ...] | None = None,
        prioritize_kinds: tuple[str, ...] | None = None,
    ):
        slot_owner = owner or self.owner
        if kinds is None and exclude_kinds is None and prioritize_kinds is None:
            job = self.store.claim(slot_owner)
        else:
            job = self.store.claim(
                slot_owner,
                kinds=kinds,
                exclude_kinds=exclude_kinds,
                prioritize_kinds=prioritize_kinds,
            )
        if job is None:
            return False
        ctx = Context(self.store, job, slot_owner)
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(10):
                try:
                    renewed = retry_database_busy(self.store.heartbeat, job["id"], slot_owner)
                except sqlite3.OperationalError as exc:
                    if not is_database_busy(exc):
                        raise
                    logger.warning("Job %s heartbeat blocked by %s (%s)", job["id"],
                                   exc.sqlite_errorname, exc.sqlite_errorcode, exc_info=True)
                    continue
                if not renewed:
                    ctx.lost = True
                    return

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        metrics = Performance()
        token = attempt.set(metrics)
        outcome = None

        def finish(state, **kwargs):
            nonlocal outcome
            try:
                outcome = retry_database_busy(self.store.finish, job["id"], slot_owner, state, **kwargs)
            except LeaseLost:
                ctx.lost = True
                return False
            return True

        try:
            ctx.checkpoint()
            result = self.execute(job, ctx)
            if not finish("succeeded", result=result):
                return True
        except Paused:
            finish("paused")
        except Cancelled:
            if not ctx.lost:
                if not finish("cancelled"):
                    return True
                if job["kind"] == "import" and job["payload"].get("live_segment_id"):
                    from .live_monitoring import LiveStore
                    LiveStore(self.store).retry_import(job["payload"]["live_segment_id"])
                if job["kind"] == "import" and job["payload"].get("live_product_clip_id"):
                    from .live_monitoring import LiveStore
                    LiveStore(self.store).retry_product_clip_import(job["payload"]["live_product_clip_id"])
                if job["kind"] == "live_product_clips" and job["payload"].get("cross_merge_clip_id"):
                    from .live_monitoring import LiveStore
                    LiveStore(self.store).fail_cross_session_merged_clip(
                        job["payload"]["cross_merge_clip_id"], "任务已取消"
                    )
        except Exception as exc:
            from .ai.providers import ProviderError
            sqlite_failure = isinstance(exc, sqlite3.Error)
            if sqlite_failure:
                logger.exception("Job %s (%s) SQLite failure: %s (%s)", job["id"], job["kind"],
                                 getattr(exc, "sqlite_errorname", type(exc).__name__),
                                 getattr(exc, "sqlite_errorcode", "unknown"))
            # A cloud reply that already failed is a real failure, even if exit was confirmed meanwhile.
            if (not isinstance(exc, ProviderError) and retry_database_busy(self.store.is_shutting_down)
                    and retry_database_busy(self.store.job, job["id"])["state"] == "pause_requested"):
                finish("paused")
                return True
            # Expected errors are sanitized by providers and media handlers.
            message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else f"任务失败（{type(exc).__name__}）"
            if is_database_busy(exc):
                message = DATABASE_BUSY_MESSAGE
            if isinstance(exc, OSError) and job['kind'] in {'export', 'preview'}:
                output_root = self.settings.data_dir / ('previews' if job['kind'] == 'preview' else 'exports')
                message = f'媒体输出写入失败：{output_root}；请检查权限、磁盘空间或文件占用（{type(exc).__name__}）'
            if not finish("failed", error=message[:1000], error_detail=getattr(exc, "details", None)):
                return True
            if job["kind"] == "import" and job["payload"].get("live_segment_id"):
                from .live_monitoring import LiveStore
                LiveStore(self.store).retry_import(job["payload"]["live_segment_id"])
            if job["kind"] == "import" and job["payload"].get("live_product_clip_id"):
                from .live_monitoring import LiveStore
                LiveStore(self.store).retry_product_clip_import(job["payload"]["live_product_clip_id"])
            if job["kind"] == "finecut" or (job["kind"] == "import" and job["payload"].get("auto_finecut")):
                try:
                    self._notify_finecut_failed(job, message)
                except Exception:
                    logger.exception("Failed to notify failure of finecut job %s", job["id"])
            if not sqlite_failure:
                logger.error("job %s (%s) failed: %s: %s", job["id"], job["kind"], type(exc).__name__, message[:300],
                             exc_info=isinstance(exc, OSError) and job['kind'] in {'export', 'preview'})
        else:
            if job["kind"] == "live_product_clips":
                try:
                    self._notify_live_product_split(job["payload"])
                except Exception:
                    logger.exception("Failed to notify completion of product clip job %s", job["id"])
            elif job["kind"] == "finecut":
                try:
                    self._notify_finecut_complete(job, result)
                except Exception:
                    logger.exception("Failed to notify completion of finecut job %s", job["id"])
        finally:
            stop.set()
            thread.join(timeout=2)
            attempt.reset(token)
            if job["kind"] in {"analyze", "export", "preview"}:
                # A renewal after commit sees owner=NULL. The committed state wins.
                metrics.log(job, outcome or ("lease_lost" if ctx.lost else "failed"))
        return True

    def _notify_live_product_split(self, payload):
        monitor_id = payload.get("monitor_id")
        session_id = payload.get("session_id")
        if monitor_id:
            with self.store.connection() as conn:
                row = conn.execute(
                    "SELECT m.id AS monitor_id,m.name,c.notify_split_complete FROM live_monitors m "
                    "JOIN live_monitor_controls c ON c.monitor_id=m.id WHERE m.id=?",
                    (monitor_id,),
                ).fetchone()
        else:
            period_id = payload.get("period_id") or next(iter(payload.get("period_ids", [])), None)
            if period_id is None:
                return
            with self.store.connection() as conn:
                row = conn.execute(
                    "SELECT m.id AS monitor_id,m.name,s.id AS session_id,c.notify_split_complete "
                    "FROM live_product_periods p "
                    "JOIN live_sessions s ON s.id=p.session_id "
                    "JOIN live_monitors m ON m.id=s.monitor_id "
                    "JOIN live_monitor_controls c ON c.monitor_id=m.id WHERE p.id=?",
                    (period_id,),
                ).fetchone()
            if row is not None and not session_id:
                session_id = row["session_id"]
        if row is None or not row["notify_split_complete"]:
            return
        from .live_monitoring.notifications import show_toast
        action = {"kind": "live-monitoring", "roomId": row["monitor_id"]}
        if session_id:
            action["sessionId"] = session_id
        show_toast(
            f"{row['name'] or '抖音直播间'} 商品切分完成",
            "商品视频片段已生成，点击查看直播监控",
            action=action,
        )

    def _notify_finecut_complete(self, job: dict, result):
        payload = job.get("payload") or {}
        product = str(payload.get("product_name") or (payload.get("request") or {}).get("product") or "商品视频").strip()
        session_id = str(
            (payload.get("request") or {}).get("session")
            or (result.get("session") if isinstance(result, dict) else "")
            or ""
        ).strip()
        history = self.store.cached("finecut-progress:" + job["id"]) or {}
        res_question = result.get("question") if isinstance(result, dict) else ""
        needs_confirm = bool(history.get("question") or res_question)
        version_ids = result.get("versions") if isinstance(result, dict) else None
        if not needs_confirm and isinstance(version_ids, list) and version_ids:
            from .finecut.service import can_handoff
            for vid in version_ids:
                try:
                    ver = self.store.get("finecut", vid)
                except KeyError:
                    continue
                if not can_handoff(ver):
                    needs_confirm = True
                    break
        action = {"kind": "finecut"}
        if session_id:
            action["sessionId"] = session_id
        from .live_monitoring.notifications import show_toast
        if needs_confirm:
            body = (
                "成片已生成但有待确认项，点击进入智能精剪处理"
                if version_ids
                else "素材核对未自动通过，点击进入智能精剪确认并继续剪辑"
            )
            show_toast(f"「{product[:40]}」智能精剪待确认", body, action=action)
        else:
            show_toast(
                f"「{product[:40]}」智能精剪已完成",
                "成片已就绪，点击进入智能精剪查看预览并发布",
                action=action,
            )

    def _notify_finecut_failed(self, job: dict, message: str):
        payload = job.get("payload") or {}
        product = str(payload.get("product_name") or (payload.get("request") or {}).get("product") or "商品视频").strip()
        session_id = str((payload.get("request") or {}).get("session") or "").strip()
        prefix = "导入失败，无法开始智能精剪" if job.get("kind") == "import" else "智能精剪失败"
        detail = (message or "请打开智能精剪查看详情").strip()
        action = {"kind": "finecut", "sessionId": session_id} if session_id else {"kind": "projects", "scope": "attention"}
        from .live_monitoring.notifications import show_toast
        show_toast(f"「{product[:40]}」{prefix}", detail[:160], action=action)

    def _run_slot(
        self,
        stop: threading.Event,
        *,
        slot_name: str,
        owner: str,
        kinds: tuple[str, ...] | None = None,
        exclude_kinds: tuple[str, ...] | None = None,
        prioritize_kinds: tuple[str, ...] | None = None,
    ):
        while not stop.is_set():
            try:
                if self.run_once(
                    owner=owner,
                    kinds=kinds,
                    exclude_kinds=exclude_kinds,
                    prioritize_kinds=prioritize_kinds,
                ):
                    continue
            except sqlite3.OperationalError as exc:
                if not is_database_busy(exc):
                    raise
                logger.warning(
                    "Worker %s slot polling interrupted by %s (%s)",
                    slot_name,
                    getattr(exc, "sqlite_errorname", "SQLITE_BUSY"),
                    getattr(exc, "sqlite_errorcode", "unknown"),
                    exc_info=True,
                )
            stop.wait(0.5)

    def run(self, stop=None):
        stop = stop if stop is not None else threading.Event()
        def sync_covers():
            while not stop.wait(2):
                try:
                    self.cover_tracker.sync_pending_covers(self.store)
                except Exception:
                    logger.exception("Failed to synchronize Jianying cover thumbnails")

        cover_thread = threading.Thread(target=sync_covers, name="worker-cover-sync", daemon=True)
        cloud_thread = threading.Thread(
            target=self._run_slot,
            args=(stop,),
            kwargs={
                "slot_name": "cloud",
                "owner": f"{self.owner}:cloud",
                "kinds": CLOUD_JOB_KINDS,
            },
            name="worker-cloud-slot",
            daemon=True,
        )
        live_clip_thread = threading.Thread(
            target=self._run_slot,
            args=(stop,),
            kwargs={
                "slot_name": "live_clip",
                "owner": f"{self.owner}:live_clip",
                "kinds": LIVE_CLIP_JOB_KINDS,
            },
            name="worker-live-clip-slot",
            daemon=True,
        )
        cover_thread.start()
        cloud_thread.start()
        live_clip_thread.start()
        try:
            self._run_slot(
                stop,
                slot_name="local",
                owner=f"{self.owner}:local",
                exclude_kinds=CLOUD_JOB_KINDS + LIVE_CLIP_JOB_KINDS,
                prioritize_kinds=FAST_LOCAL_PRIORITY_KINDS,
            )
        finally:
            stop.set()
            cloud_thread.join(timeout=5)
            live_clip_thread.join(timeout=5)
            cover_thread.join(timeout=3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    from .core.logs import configure_logging
    configure_logging("worker")
    worker = Worker(Settings.from_env())
    worker.run_once() if args.once else worker.run()


if __name__ == "__main__":
    main()
