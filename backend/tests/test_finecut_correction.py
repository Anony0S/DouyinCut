"""Tests for in-conversation Proposal auto-correction (max 2 rounds) and human overflow confirmation."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.media.processing import import_asset, run_process
from app.worker import Worker
from test_finecut import isolate


def _seed_22s(tmp_path):
    base = Settings.from_env()
    if not shutil.which(base.ffmpeg) or not shutil.which(base.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    worker = Worker(settings)
    clip = tmp_path / "long_clip.mp4"
    run_process([
        settings.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=22",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=22",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(clip),
    ])
    asset = import_asset(clip, settings)
    worker.store.put("asset", asset.model_dump())
    worker.store.put("config", {"id": "cloud", "config": dict(
        base_url="https://test.invalid", planner_model="fixture",
        asr_base_url="https://test.invalid", asr_model="fixture",
        oss_bucket="test", oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
    )})
    return worker, asset


def _make_work(scene_count: int) -> dict:
    scenes = []
    for i in range(scene_count):
        start_ms = i * 5000
        scenes.append({
            "voice": {"source": 0, "start_index": i, "end_index": i},
            "panels": [{"source": 0, "start": start_ms, "focus": 50, "zoom": 1.05, "push_in": 0}],
            "caption": f"第{i + 1}段实拍讲解",
            "line": "lower",
            "evidence": f"句{i}实拍",
        })
    return {
        "angle": "版型工艺实拍",
        "title": "实拍羽绒服",
        "music": "pulse",
        "scenes": scenes,
        "cover": {
            "shot": {"source": 0, "start": 1000, "focus": 50, "zoom": 1.05},
            "title": "羽绒服实拍",
            "subheadline": "修身显瘦",
            "line": "lower",
        },
        "changes": "首版",
        "alternatives": [],
    }


def _fake_asr_sentences():
    return [
        {"text": f"第{i + 1}段介绍版型与面料细节", "begin_time": i * 5000, "end_time": i * 5000 + 4800}
        for i in range(4)
    ]


def test_proposal_auto_corrects_duration_overflow_within_two_rounds(tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker, asset = _seed_22s(tmp_path)
    planner_payloads: list[dict] = []
    create_calls = 0

    def intercept(kind, args, *, store, operation_id, cache_key, **kwargs):
        nonlocal create_calls
        if kind == "upload":
            store.complete_cloud_operation(operation_id)
            return "https://test.invalid/audio"
        if kind == "asr":
            reply = {"sentences": _fake_asr_sentences()}
            store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": reply})
            return reply
        payload = args[2]
        sys_text = payload["messages"][0]["content"]
        if "选材" in sys_text[:12]:
            result = {"same_product": True, "evidence": "全程实拍羽绒服，未见换款", "moments": [1000, 6000]}
        else:
            planner_payloads.append(payload)
            create_calls += 1
            if create_calls == 1:
                # Verify 5-element speech tuples include per-sentence duration_ms
                user_ctx = json.loads(payload["messages"][1]["content"][0]["text"])
                speech = user_ctx["sources"]["0"]["speech"]
                assert len(speech) == 4
                assert speech[0][3] == 4800
                # 4 scenes * 4.8s = 19.2s > 15s (target=15, tol=0)
                result = {"works": [_make_work(4)], "question": ""}
            else:
                # Correction round must disable tools and include per-scene breakdown
                assert "tools" not in payload
                corr_msg = payload["messages"][-1]["content"]
                assert "第 1/2 轮自动纠偏" in corr_msg
                assert "19.2 秒" in corr_msg and "镜1(句0): 4.8s" in corr_msg
                # Trimmed to 3 scenes * 4.8s = 14.4s <= 15s
                result = {"works": [_make_work(3)], "question": ""}
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": reply})
        return reply

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    with TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"}) as client:
        posted = client.post("/api/v1/finecut", json={
            "product": "修身羽绒服",
            "sources": [{"id": asset.id, "start": 0, "end": 22000, "confirmed": True}],
            "target_duration": 15,
            "duration_tolerance": 0,
            "authorized": True,
        })
        assert posted.status_code == 202, posted.text
        sid = posted.json()["payload"]["request"]["session"]
        assert worker.run_once()
        detail = client.get(f"/api/v1/finecut/{sid}").json()
        assert detail["jobs"][0]["state"] == "succeeded", detail["jobs"][0]["error"]
        assert create_calls == 2
        assert len(detail["versions"]) == 1
        assert detail["versions"][0]["duration"] == 14400
        assert any("第 1/2 轮校验纠偏" in e["label"] for e in detail["jobs"][0]["history"]["events"])


def test_persistent_overflow_after_two_corrections_hands_to_human_and_reuses_cache(tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker, asset = _seed_22s(tmp_path)
    create_calls = 0

    def intercept(kind, args, *, store, operation_id, cache_key, **kwargs):
        nonlocal create_calls
        if kind == "upload":
            store.complete_cloud_operation(operation_id)
            return "https://test.invalid/audio"
        if kind == "asr":
            reply = {"sentences": _fake_asr_sentences()}
            store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": reply})
            return reply
        payload = args[2]
        sys_text = payload["messages"][0]["content"]
        if "选材" in sys_text[:12]:
            result = {"same_product": True, "evidence": "全程实拍羽绒服，未见换款", "moments": [1000, 6000]}
        else:
            create_calls += 1
            # Model persistently returns 19.2s (> 15s cap) across initial + 2 correction rounds
            result = {"works": [_make_work(4)], "question": ""}
        reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": reply})
        return reply

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    with TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"}) as client:
        base_req = {
            "product": "修身羽绒服",
            "sources": [{"id": asset.id, "start": 0, "end": 22000, "confirmed": True}],
            "target_duration": 15,
            "duration_tolerance": 0,
            "authorized": True,
        }
        first = client.post("/api/v1/finecut", json=base_req)
        assert first.status_code == 202, first.text
        sid = first.json()["payload"]["request"]["session"]
        assert worker.run_once()

        # 1 initial + 2 correction rounds = 3 CREATE calls; stops cleanly awaiting human decision
        assert create_calls == 3
        detail = client.get(f"/api/v1/finecut/{sid}").json()
        job1 = detail["jobs"][0]
        assert job1["state"] == "succeeded"
        assert detail["versions"] == []
        assert job1["history"]["confirm_action"] == "allow_duration_overflow"
        assert job1["history"]["overflow_duration_s"] == 19.2
        assert job1["history"]["max_duration_s"] == 15.0
        assert "19.2 秒" in job1["history"]["question"]

        # Human approves keeping the over-limit cut -> 0 extra CREATE LLM calls, renders directly
        second = client.post("/api/v1/finecut", json={
            **base_req,
            "session": sid,
            "allow_duration_overflow": True,
        })
        assert second.status_code == 202, second.text
        assert worker.run_once()
        assert create_calls == 3, "Human-approved overflow must reuse cached proposal with 0 extra LLM calls"

        detail2 = client.get(f"/api/v1/finecut/{sid}").json()
        assert detail2["jobs"][0]["state"] == "succeeded", detail2["jobs"][0]["error"]
        assert len(detail2["versions"]) == 1
        assert detail2["versions"][0]["duration"] == 19200
        assert any("人工确认保留超长版本" in w for w in detail2["versions"][0]["warnings"])
