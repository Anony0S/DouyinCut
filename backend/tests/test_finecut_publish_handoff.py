"""Finecut v2 routes (settings, local music scan, library start) & publish handoff integration tests."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.finecut.resources import synthesize_warm_bed


def _require_ffmpeg():
    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe on PATH")
    return s


def test_finecut_settings_secrets_music_library_and_publish_copy_handoff(tmp_path, monkeypatch):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_finecut import isolate, seed

    worker = seed(settings)
    store = worker.store
    isolate(monkeypatch)

    # Isolate OS keyring in-memory so tests never touch real Windows Credential Manager
    keyring_mem = {
        "llm_api_key": "sk-main-llm-123456",
        "asr_api_key": "sk-asr-bailian-654321",
    }
    monkeypatch.setattr("app.finecut.routes.read_secret", lambda name: keyring_mem.get(name))
    monkeypatch.setattr("app.finecut.service._read_secret", lambda name: keyring_mem.get(name))

    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})

    # 1. Settings GET/PUT persists music directory without legacy reviewer secrets
    r0 = client.get("/api/v1/finecut/settings")
    assert r0.status_code == 200
    assert r0.json()["music_dir"] == ""

    music_dir = tmp_path / "local_bgm"
    music_dir.mkdir()
    synthesize_warm_bed("breeze", music_dir / "warm_demo.wav", duration_s=3.0)

    r1 = client.put(
        "/api/v1/finecut/settings",
        json={"music_dir": str(music_dir)},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["music_dir"] == str(music_dir)

    # 2. Local music directory scan endpoint
    scan = client.post("/api/v1/finecut/music-library/scan", json={"directory": str(music_dir)})
    assert scan.status_code == 200, scan.text
    tracks = scan.json()["tracks"]
    assert len(tracks) == 1 and tracks[0]["name"] == "warm_demo.wav"
    track_id = tracks[0]["id"]

    # 3. Start a finecut job using library music WITHOUT confirmed=True, producing publish_title/body/hashtags
    asset = store.list("asset")[0]
    from test_finecut import fake_network as base_fake_network
    import json

    def fake_v2_network(kind, args, *, store, operation_id, cache_key, **kwargs):
        resp = base_fake_network(kind, args, store=store, operation_id=operation_id, cache_key=cache_key, **kwargs)
        if kind != "asr":
            system = args[2]["messages"][0]["content"]
            if "带货短片剪辑师" in system:
                parsed = json.loads(resp["choices"][0]["message"]["content"])
                for w in parsed.get("works", []):
                    w["publish_title"] = "白色收腰羽绒服实拍，显瘦不臃肿"
                    w["publish_body"] = "170 实穿 2 码，可拆卸大毛领与窄绗缝实拍细节。"
                    w["hashtags"] = ["#雪山物语", "#显瘦羽绒服", "#冬季穿搭"]
                resp["choices"][0]["message"]["content"] = json.dumps(parsed, ensure_ascii=False)
                store.cache(cache_key, {"status": "succeeded", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", fake_v2_network)

    started = client.post(
        "/api/v1/finecut",
        json={
            "product": "雪山物语羽绒服",
            "facts": "主播身高170，实穿2码，可拆卸大毛领",
            "sources": [{"id": asset["id"], "start": 0, "end": 4500, "confirmed": False}],
            "music": "library",
            "music_dir": str(music_dir),
            "track": track_id,
            "count": 1,
            "authorized": True,
        },
    )
    assert started.status_code == 202, started.text
    job = started.json()
    assert worker.run_once()
    finished = store.job(job["id"])
    assert finished["state"] == "succeeded", finished["error"]

    session_id = finished["payload"]["request"]["session"]
    detail = client.get(f"/api/v1/finecut/{session_id}").json()
    ver = detail["versions"][-1]
    assert ver["approved"] is True
    assert ver["cut"]["publish_title"] == "白色收腰羽绒服实拍，显瘦不臃肿"
    assert ver["cut"]["hashtags"] == ["#雪山物语", "#显瘦羽绒服", "#冬季穿搭"]

    # 4. Handoff to Publish Assistant syncs video, cover, product, publish_title, publish_body & hashtags
    ho1 = client.post(f"/api/v1/finecut/{ver['id']}/handoff")
    assert ho1.status_code == 200 and ho1.json()["created"] is True
    ho2 = client.post(f"/api/v1/finecut/{ver['id']}/handoff")
    assert ho2.status_code == 200 and ho2.json()["created"] is False

    overview = client.get("/api/v1/publish/overview").json()
    assert len(overview["videos"]) == 1
    card = overview["videos"][0]
    assert card["path"] == ver["video"]
    assert card["cover_path"] == ver["cover"]
    assert card["product_name"] == "雪山物语羽绒服"
    assert card["status"] == "pending"
    assert card["recommended_title"] == "白色收腰羽绒服实拍，显瘦不臃肿"
    assert card["recommended_body"] == "170 实穿 2 码，可拆卸大毛领与窄绗缝实拍细节。"
    assert card["recommended_hashtags"] == ["#雪山物语", "#显瘦羽绒服", "#冬季穿搭"]
    assert card["title_suggestions"] and card["title_suggestions"][0]["title"] == "白色收腰羽绒服实拍，显瘦不臃肿"
    assert card["title_suggestions"][0]["hashtags"] == ["#雪山物语", "#显瘦羽绒服", "#冬季穿搭"]

    # 5. Manual confirmation endpoint unlocks handoff for a 待确认 version while keeping unconfirmed blocked
    from app.finecut.service import evidence_stamp

    pending_ver = dict(ver)
    pending_ver["id"] = "version_manual_check"
    pending_ver["approved"] = False
    pending_ver["evidence_gap"] = "示例待人工核实提示"
    pending_ver["evidence_stamp"] = evidence_stamp(pending_ver)
    store.put("finecut", pending_ver)

    assert client.post("/api/v1/finecut/version_manual_check/handoff").status_code == 422
    confirmed = client.post("/api/v1/finecut/version_manual_check/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["manual_confirmed"] is True and confirmed.json()["can_handoff"] is True
    ho_manual = client.post("/api/v1/finecut/version_manual_check/handoff")
    assert ho_manual.status_code == 200 and ho_manual.json()["created"] is True

    # 6. Export to configured export_dir creates a dedicated subfolder containing both video & cover
    export_root = tmp_path / "finecut_exports"
    saved_export = client.put("/api/v1/finecut/settings", json={"music_dir": "", "export_dir": str(export_root)})
    assert saved_export.status_code == 200 and saved_export.json()["export_dir"] == str(export_root)

    ex1 = client.post(f"/api/v1/finecut/{ver['id']}/export", json={"open_folder": False})
    assert ex1.status_code == 200, ex1.text
    ex1_data = ex1.json()
    ex1_dir = Path(ex1_data["directory"])
    assert ex1_dir.parent == export_root and ex1_dir.is_dir()
    assert Path(ex1_data["video"]).is_file() and Path(ex1_data["video"]).parent == ex1_dir
    assert Path(ex1_data["cover"]).is_file() and Path(ex1_data["cover"]).parent == ex1_dir

    ex2 = client.post(f"/api/v1/finecut/{ver['id']}/export", json={"open_folder": False})
    assert ex2.status_code == 200 and ex2.json()["directory"] != ex1_data["directory"]
