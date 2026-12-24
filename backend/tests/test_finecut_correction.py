"""Tests for advisory suggested duration (no hard target+tolerance overflow blocking) and 180s safety cap."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.finecut.protocol import Cover, Cut, Request, Scene, Shot, Source, validate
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


def test_suggested_duration_renders_directly_without_overflow_correction_or_confirmation(tmp_path, monkeypatch):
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
            user_ctx = json.loads(payload["messages"][1]["content"][0]["text"])
            assert user_ctx["suggested_duration_s"] == 15
            assert user_ctx["max_duration_s"] == 180
            assert "duration_tolerance_s" not in user_ctx
            # 4 scenes * 4.8s = 19.2s > suggested 15s, <= 180s safety cap -> accepted in 1 round!
            result = {"works": [_make_work(4)], "question": ""}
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
        assert create_calls == 1, "Suggested duration must not trigger overflow correction rounds"
        assert len(detail["versions"]) == 1
        assert detail["versions"][0]["duration"] == 19200
        assert not detail["jobs"][0]["history"].get("confirm_action")


def test_validate_allows_exceeding_suggested_duration_but_enforces_180s_safety_cap():
    src = Source(id="a1", start=0, end=240000, confirmed=True)
    req = Request(
        product="修身羽绒服",
        sources=[src],
        target_duration=30,
        duration_tolerance=0,
        authorized=True,
    )

    def build_cut(scene_count: int, scene_dur_ms: int) -> Cut:
        scenes = [
            Scene(
                voice=Shot(source=0, start=i * scene_dur_ms),
                duration=scene_dur_ms,
                panels=[Shot(source=0, start=i * scene_dur_ms)],
                caption=f"第{i + 1}段实拍",
                line="lower",
                evidence="实拍",
            )
            for i in range(scene_count)
        ]
        return Cut(
            angle="版型实拍",
            title="羽绒服实拍",
            music="pulse",
            scenes=scenes,
            cover=Cover(shot=Shot(source=0, start=1000), title="羽绒服实拍", line="lower"),
            changes="首版",
            alternatives=[],
        )

    # 95s > suggested 30s, <= 180s -> passes cleanly
    cut_95s = build_cut(5, 19000)
    transcripts_95 = {0: [(i * 19000, (i + 1) * 19000, f"句{i}") for i in range(5)]}
    validated = validate(cut_95s, {0: src}, transcripts_95, req)
    assert sum(s.duration for s in validated.scenes) == 95000

    # 190s > 180s absolute safety cap -> rejected cleanly
    cut_190s = build_cut(10, 19000)
    transcripts_190 = {0: [(i * 19000, (i + 1) * 19000, f"句{i}") for i in range(10)]}
    with pytest.raises(ValueError, match="180 秒安全上限"):
        validate(cut_190s, {0: src}, transcripts_190, req)
