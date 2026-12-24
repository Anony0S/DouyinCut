"""Tests for DELETE /api/v1/finecut/{session} and delete_session cleanup boundaries."""
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset
from app.core.storage import Store


def _seed_session(
    tmp_path: Path,
    *,
    session_id: str = "session_del_1",
    job_state: str = "succeeded",
    with_handoff: bool = True,
):
    settings = Settings(tmp_path)
    store = Store(settings.database)
    orig_video = tmp_path / "external_original.mp4"
    orig_video.write_bytes(b"original-video-bytes")

    asset = Asset(
        id="asset_orig_1",
        name="原片.mp4",
        path=str(orig_video),
        sha256="sha_orig_1",
        duration_us=10_000_000,
        width=720,
        height=1280,
        has_audio=True,
    )
    store.put("asset", asset.model_dump())
    store.cache("qwen-audio-v1:sha_orig_1:ep:model:0:10000000", {"status": "succeeded", "segments": []})

    job_id = f"job_{session_id}"
    req_payload = {
        "asset_id": asset.id,
        "product_name": "测试羽绒服",
        "config": {},
        "request": {
            "product": "测试羽绒服",
            "sources": [{"id": asset.id, "start": 0, "end": 10000, "confirmed": True}],
            "session": session_id,
            "authorized": True,
        },
        "names": {asset.id: asset.name},
    }
    now = time.time()
    with store.connection() as conn:
        conn.execute(
            "INSERT INTO jobs (id, kind, state, payload, result, error, progress, attempts, owner, lease, created, updated) "
            "VALUES (?, 'finecut', ?, ?, NULL, NULL, 1.0, 1, NULL, NULL, ?, ?)",
            (job_id, job_state, json.dumps(req_payload, ensure_ascii=False), now, now),
        )
        conn.execute(
            "INSERT INTO attempts (job_id, attempt, owner, started, ended, state, error, error_detail) "
            "VALUES (?, 1, 'worker-1', ?, ?, ?, NULL, NULL)",
            (job_id, now, now, job_state),
        )

    fc_root = settings.data_dir / "finecut"
    job_dir = fc_root / job_id / "attempt_1"
    job_dir.mkdir(parents=True, exist_ok=True)
    out_video = job_dir / "cut.mp4"
    out_cover = job_dir / "cover.jpg"
    out_video.write_bytes(b"rendered-video")
    out_cover.write_bytes(b"rendered-cover")

    # Shared finecut directories must never be deleted by session removal.
    shared_cache = fc_root / "cache" / "shared.bin"
    shared_cache.parent.mkdir(parents=True, exist_ok=True)
    shared_cache.write_bytes(b"keep-shared-cache")

    # User-exported copy outside data_dir/finecut must remain intact.
    exported_copy = tmp_path / "user_exports" / "cut.mp4"
    exported_copy.parent.mkdir(parents=True, exist_ok=True)
    exported_copy.write_bytes(b"exported-copy")

    ver_id = f"ver_{session_id}"
    store.put(
        "finecut",
        {
            "id": ver_id,
            "work": "work_1",
            "session": session_id,
            "revision": 1,
            "job": job_id,
            "asset_id": asset.id,
            "product": "测试羽绒服",
            "duration": 5000,
            "cut": {"title": "测试标题", "angle": "版型", "scenes": []},
            "video": str(out_video),
            "cover": str(out_cover),
        },
    )
    if with_handoff:
        store.put("finecut_handoff", {"id": ver_id, "publish_title": "测试标题"})
    store.cache(f"finecut-progress:{job_id}", {"events": [{"label": "已完成", "time": now}], "usage": []})
    store.cache(f"finecut-work:{job_id}:0:v1", {"id": ver_id})
    store.cache(f"job-result:{job_id}", {"versions": [ver_id]})

    return settings, store, {
        "asset_id": asset.id,
        "orig_video": orig_video,
        "job_id": job_id,
        "job_dir": fc_root / job_id,
        "out_video": out_video,
        "out_cover": out_cover,
        "shared_cache": shared_cache,
        "exported_copy": exported_copy,
        "ver_id": ver_id,
    }


def test_delete_finecut_session_cleans_records_and_preserves_source(tmp_path):
    settings, store, refs = _seed_session(tmp_path, session_id="session_done", job_state="succeeded")
    with TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"}) as client:
        assert len(client.get("/api/v1/finecut").json()) == 1

        resp = client.delete("/api/v1/finecut/session_done")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body == {
            "deleted_session_id": "session_done",
            "deleted_jobs": 1,
            "deleted_versions": 1,
            "cleanup_pending": [],
        }

        assert client.get("/api/v1/finecut").json() == []
        # Session artifacts & DB rows removed
        assert not refs["job_dir"].exists()
        assert not refs["out_video"].exists()
        assert not refs["out_cover"].exists()
        with store.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM jobs WHERE id=?", (refs["job_id"],)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM attempts WHERE job_id=?", (refs["job_id"],)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM objects WHERE kind='finecut' AND id=?", (refs["ver_id"],)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM objects WHERE kind='finecut_handoff' AND id=?", (refs["ver_id"],)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM cache WHERE key=?", (f"finecut-progress:{refs['job_id']}",)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM cache WHERE key LIKE ?", (f"finecut-work:{refs['job_id']}:%",)).fetchone()[0] == 0
            # Source asset & shared ASR cache preserved
            assert conn.execute("SELECT COUNT(*) FROM objects WHERE kind='asset' AND id=?", (refs["asset_id"],)).fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM cache WHERE key LIKE 'qwen-audio-v1:sha_orig_1:%'").fetchone()[0] == 1

        # Original video, shared cache, and user exports preserved
        assert refs["orig_video"].is_file()
        assert refs["shared_cache"].is_file()
        assert refs["exported_copy"].is_file()

        # Deleting again returns 404
        again = client.delete("/api/v1/finecut/session_done")
        assert again.status_code == 404


def test_delete_finecut_session_blocks_active_and_paused_jobs(tmp_path):
    for state in ("queued", "running", "paused"):
        sub = tmp_path / state
        settings, store, refs = _seed_session(sub, session_id=f"session_{state}", job_state=state)
        with TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"}) as client:
            resp = client.delete(f"/api/v1/finecut/session_{state}")
            assert resp.status_code == 409, resp.text
            assert "任务" in resp.text
            assert refs["out_video"].is_file()
            with store.connection() as conn:
                assert conn.execute("SELECT COUNT(*) FROM jobs WHERE id=?", (refs["job_id"],)).fetchone()[0] == 1


def test_finecut_exclusive_asset_hidden_from_projects_and_reclaimed_on_delete(tmp_path):
    settings = Settings(tmp_path)
    store = Store(settings.database)
    imports_dir = settings.data_dir / "recordings" / "imports"
    imports_dir.mkdir(parents=True, exist_ok=True)
    imported_copy = imports_dir / "finecut_upload_copy.mp4"
    imported_copy.write_bytes(b"finecut-only-video")

    live_dir = settings.data_dir / "recordings" / "live"
    live_dir.mkdir(parents=True, exist_ok=True)
    live_clip_file = live_dir / "clip_1.mp4"
    live_clip_file.write_bytes(b"live-clip-keep")

    thumb_dir = settings.data_dir / "previews" / "thumbnails"
    thumb_dir.mkdir(parents=True, exist_ok=True)

    fc_asset = Asset(
        id="asset_fc_only",
        name="精剪上传.mp4",
        path=str(imported_copy),
        sha256="sha_fc_only",
        duration_us=10_000_000,
        width=720,
        height=1280,
        has_audio=True,
        purpose="finecut",
    )
    live_fc_asset = Asset(
        id="asset_live_fc_only",
        name="直播片段.mp4",
        path=str(live_clip_file),
        sha256="sha_live_fc_only",
        duration_us=10_000_000,
        width=720,
        height=1280,
        has_audio=True,
        purpose="finecut",
    )
    store.put("asset", fc_asset.model_dump())
    store.put("asset", live_fc_asset.model_dump())
    thumb_file = thumb_dir / f"{fc_asset.id}.jpg"
    thumb_file.write_bytes(b"thumb")
    store.cache("qwen-audio-v1:sha_fc_only:ep:model:0:10000000", {"status": "succeeded", "segments": []})

    now = time.time()
    app = create_app(settings, token="local")
    with store.connection() as conn:
        # Pending finecut import must not appear in project list pending_imports
        conn.execute(
            "INSERT INTO jobs (id, kind, state, payload, result, error, progress, attempts, owner, lease, created, updated) "
            "VALUES ('job_imp_fc_queued', 'import', 'queued', ?, NULL, NULL, 0, 0, NULL, NULL, ?, ?)",
            (json.dumps({"path": str(imported_copy), "display_name": "排队精剪.mp4", "purpose": "finecut"}), now, now),
        )
        # Completed import jobs for both finecut assets
        conn.execute(
            "INSERT INTO jobs (id, kind, state, payload, result, error, progress, attempts, owner, lease, created, updated) "
            "VALUES ('job_imp_fc_done', 'import', 'succeeded', ?, ?, NULL, 1, 1, NULL, NULL, ?, ?)",
            (
                json.dumps({"path": str(imported_copy), "display_name": "精剪上传.mp4", "purpose": "finecut"}),
                json.dumps({"asset_id": fc_asset.id}),
                now,
                now,
            ),
        )
        # Live clip referencing live_fc_asset
        conn.execute(
            "INSERT INTO live_monitors (id, url, name, live_state, created, updated) VALUES ('mon_1', 'https://live.douyin.com/1', '测试直播间', 'offline', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO live_sessions (id, monitor_id, status, started, ended) VALUES ('ls_1', 'mon_1', 'ended', ?, ?)",
            (now - 60, now),
        )
        conn.execute(
            "INSERT INTO live_segment_product_clips "
            "(id, session_id, segment_id, segment_index, period_id, promotion_id, product_name, start, end, path, status, size_bytes, asset_id, import_job_id) "
            "VALUES ('clip_1', 'ls_1', 'seg_1', 1, 'per_1', 'promo_1', '测试连衣裙', 0, 10, ?, 'imported', 100, ?, 'job_imp_live')",
            (str(live_clip_file), live_fc_asset.id),
        )
        # One finecut session referencing both finecut-only assets
        req_payload = {
            "asset_id": fc_asset.id,
            "product_name": "测试连衣裙",
            "config": {},
            "request": {
                "product": "测试连衣裙",
                "sources": [
                    {"id": fc_asset.id, "start": 0, "end": 10000, "confirmed": True},
                    {"id": live_fc_asset.id, "start": 0, "end": 10000, "confirmed": True},
                ],
                "session": "session_fc_only",
                "authorized": True,
            },
            "names": {fc_asset.id: fc_asset.name, live_fc_asset.id: live_fc_asset.name},
        }
        conn.execute(
            "INSERT INTO jobs (id, kind, state, payload, result, error, progress, attempts, owner, lease, created, updated) "
            "VALUES ('job_fc_only', 'finecut', 'succeeded', ?, NULL, NULL, 1, 1, NULL, NULL, ?, ?)",
            (json.dumps(req_payload, ensure_ascii=False), now, now),
        )

    with TestClient(app, headers={"X-Session-Token": "local"}) as client:
        # Both finecut-only assets & queued finecut import are hidden from GET /api/v1/projects
        proj_resp = client.get("/api/v1/projects")
        assert proj_resp.status_code == 200, proj_resp.text
        proj_body = proj_resp.json()
        assert proj_body["items"] == []
        assert proj_body["total"] == 0
        assert proj_body["pending_imports"] == []

        # Deleting the finecut session reclaims exclusive finecut assets & working-dir import copy,
        # resets the live clip back to completed, and preserves the live recording clip file.
        del_resp = client.delete("/api/v1/finecut/session_fc_only")
        assert del_resp.status_code == 200, del_resp.text
        assert del_resp.json()["cleanup_pending"] == []

        assert not imported_copy.exists()
        assert not thumb_file.exists()
        assert live_clip_file.is_file()
        with store.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM objects WHERE kind='asset' AND id=?", (fc_asset.id,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM objects WHERE kind='asset' AND id=?", (live_fc_asset.id,)).fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM jobs WHERE id='job_imp_fc_done'").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM cache WHERE key LIKE 'qwen-audio-v1:sha_fc_only:%'").fetchone()[0] == 0
            clip_row = conn.execute(
                "SELECT status, asset_id, import_job_id FROM live_segment_product_clips WHERE id='clip_1'"
            ).fetchone()
            assert clip_row["status"] == "completed"
            assert clip_row["asset_id"] is None
            assert clip_row["import_job_id"] is None
