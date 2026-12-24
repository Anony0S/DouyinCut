"""Finecut failure/retry invariants. Never resolve real credentials or make network calls."""
import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset
from app.finecut.agent import Agent, CREATE, ProtocolDiagnosticError, REVIEW
from app.finecut.media import Renderer, picture_warnings
from app.finecut.protocol import (Cut, PlannedCut, Proposal, Request, Review, Source, length, locate,
                                  mapped_position, resolve_cut, restrict, speech_window, timeline,
                                  to_planned_cut, validate)
from app.finecut.service import Production
from app.storage_cleanup import _build_plan
from app.worker import Context, Worker
from test_finecut import example, planned_example


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(providers, "read_secret", lambda name: "test-secret")
    settings = Settings(tmp_path)
    worker = Worker(settings)
    cfg = providers.CloudConfig(base_url="https://old.invalid", planner_model="old",
                                asr_model="speech", asr_base_url="https://old.invalid")
    worker.store.put("config", {"id":"cloud", "config":dict(base_url="https://new.invalid",
                     planner_model="new", chat_timeout_seconds=410)})
    client = TestClient(create_app(settings, token="local"), headers={"X-Session-Token":"local"})
    yield worker, cfg, client
    client.close()


def claim(worker, cfg, override=""):
    req = Request(product="外套", authorized=True, sources=[Source(confirmed=True, id="main", end=5000)], model_id=override)
    worker.store.enqueue("finecut", dict(request=req.model_dump(), config=cfg.model_dump()))
    job = worker.store.claim(worker.owner)
    return Context(worker.store, job, worker.owner)


@pytest.mark.parametrize("asr", [True, False])
def test_foreign_submission_acknowledgement(env, monkeypatch, asr):
    worker, cfg, client = env
    a = claim(worker, cfg)
    store = worker.store
    asset = Asset(id="main", name="a", path="missing", sha256="abc", duration_us=5000000,
                  width=720, height=1280, has_audio=True)
    if asr:
        endpoint = hashlib.sha256(cfg.asr_url.encode()).hexdigest()
        key = f"qwen-audio-v1:abc:{endpoint}:speech:0:5000000"
        op = store.begin_cloud_operation(a.job["id"], "asr", cfg.model_dump(), key)
    else:
        keys = []
        def fail(*args, **kwargs):
            keys.append((kwargs["cache_key"], kwargs["operation_id"]))
            raise providers.ProviderError("超时")
        monkeypatch.setattr(providers, "interruptible_network_call", fail)
        with pytest.raises(providers.ProviderError, match="不确定"):
            Agent(a, cfg, lambda _: None).ask(CREATE, Proposal, {}, [])
        key, op = keys[0]
    store.fail_cloud_operation(op)
    store.finish(a.job["id"], worker.owner, "failed")
    store.cache(key+":other", {"status":"submitting", "started_at":123})
    b = claim(worker, cfg, "custom" if asr else "")
    job_id = b.job["id"]
    with pytest.raises(providers.ProviderError, match="请求结果不确定"):
        if asr:
            Production(b, worker.settings).speech(0, Source(confirmed=True, id="main", end=5000), asset)
        else:
            Agent(b, cfg, lambda _: None).ask(CREATE, Proposal, {}, [])
    store.finish(job_id, worker.owner, "failed")
    url = f"/jobs/{job_id}/acknowledge_asr_uncertain" if asr else f"/finecut/{job_id}/acknowledge?checked=yes"
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 422
    assert store.job(job_id)["state"] == "failed"
    result = client.post("/api/v1"+url)
    assert result.status_code == 200, result.text
    assert store.cached(key) is None and store.cached(key+":other")["status"] == "submitting"
    config = result.json()["payload"]["config"]
    assert config["base_url"] == "https://new.invalid" and config["chat_timeout_seconds"] == 410
    assert config["planner_model"] == ("custom" if asr else "new")


def test_stale_ack_does_not_unlock_replacement(env):
    worker, cfg, client = env
    ctx = claim(worker, cfg)
    store, job_id = worker.store, ctx.job["id"]
    store.remember_blocker(job_id, "key", {"started_at":123})
    store.cache("key", {"status":"submitting", "started_at":124})
    store.finish(job_id, worker.owner, "failed")
    assert client.post(f"/api/v1/jobs/{job_id}/acknowledge_asr_uncertain").status_code == 422
    assert store.cached("key")["started_at"] == 124
    retried = client.post(f"/api/v1/jobs/{job_id}/retry").json()
    assert retried["payload"]["config"]["planner_model"] == "new"
    assert store.cached("finecut-blocker:" + job_id) is None


def replies(monkeypatch, responses):
    requests = []
    def fake(kind, args, *, store, operation_id, cache_key, **kw):
        requests.append((cache_key, args[2]))
        text = responses.pop(0)
        data = dict(choices=[dict(message=dict(content=text))])
        store.complete_cloud_operation(operation_id, cache_key, {"status":"response_received","response":data})
        return data
    monkeypatch.setattr(providers, "interruptible_network_call", fake)
    return requests


def test_schema_and_business_failure_can_retry(env, monkeypatch):
    worker, cfg, _ = env
    ctx = claim(worker, cfg)
    production = Production(ctx, worker.settings)
    production.allowed = {0:production.req.sources[0]}
    production.lines = {0:[[0,1500,"证据"]]}
    valid = planned_example()
    valid["cover"]["title"] = "实拍：“收腰”"
    calls = replies(monkeypatch, [
        '{"works":42}',
        '{"works":42}',
        '{"works":42}',
        json.dumps(dict(works=[planned_example(5100, 0)], question="")),
        '分析 {"note":"草稿"} 结果：\n```json\n' + json.dumps(dict(works=[valid], question="")) + "\n```",
    ])
    with pytest.raises(ProtocolDiagnosticError, match="模型输出") as exc_info:
        production.propose([])
    assert exc_info.value.details and exc_info.value.details["error_source"] == "response_validation"
    assert "works" in exc_info.value.details["reason"]
    assert len(calls) == 3
    for cache_key, _ in calls:
        assert worker.store.cached(cache_key)["status"] == "invalid_response"
    assert not worker.store.cached("finecut-plan:"+ctx.job["id"])
    # Next retry auto-corrects business failure (5100ms out of bounds) -> valid cut in one propose() call and caches it.
    for _ in range(2):
        assert production.propose([]).works[0].cover.title == "实拍：“收腰”"
    assert len(calls) == 5 and worker.store.cached(calls[3][0])["status"] == "invalid_response"
    assert worker.store.cached(calls[-1][0])["status"] == "succeeded"


def test_review_proxy_cache_and_evidence(env, tmp_path, monkeypatch):
    worker, cfg, _ = env
    production = Production(claim(worker, cfg), worker.settings)
    production.renderer = Renderer(worker.settings, {}, lambda:None, tmp_path)
    production.allowed = {0:Source(confirmed=True, id="a", end=5000), 1:Source(confirmed=True, id="b", end=5000)}
    production.lines = {0:[[0,1000,"前提"], [1000,2500,"原话"], [2500,3000,"否定"]]}
    video, cover = tmp_path/"video.mp4", tmp_path/"cover.jpg"
    video.write_bytes(b"original")
    cover.write_bytes(b"cover")
    production.references = [("0ms", cover)]
    cut = Cut.model_validate(example(1001))
    cut.scenes.append(cut.scenes[0].model_copy(update=dict(voice=None, duration=1010, caption=None)))
    calls = replies(monkeypatch, [json.dumps(dict(verdict="通过", summary="通过", findings=[],
                                                 can_inspect_video=True, can_inspect_audio=True))])
    files = []
    monkeypatch.setattr("app.finecut.media.REVIEW_URI_LIMIT", 32)
    def encode(*args):
        files.append(args[-1])
        files[-1].write_bytes(bytes([len(files)]))
    monkeypatch.setattr(production.renderer, "run", encode)
    for _ in range(2):
        assert production.review(cut, video, cover).approved()
    assert len(calls) == 1 and len(files) == 2 and not any(p.exists() for p in files)
    content = calls[0][1]["messages"][1]["content"]
    data = json.loads(content[0]["text"])
    assert set(data) == {"product", "facts", "requirements", "suggested_duration_s", "target_duration_s"}
    assert [part["type"] for part in content] == ["text", "text", "video_url", "text", "image_url"]
    assert "原话" not in str(content) and "前后对照" not in str(content)
    monkeypatch.setattr("app.finecut.media.REVIEW_URI_LIMIT", 22)
    with pytest.raises(ValueError, match="上限"):
        production.review(cut, video, cover)
    assert len(calls) == 1 and not any(p.exists() for p in files)


@pytest.mark.parametrize("status", ["queued","running","paused","pause_requested","cancel_requested"])
def test_storage_protects_active_auxiliary(env, status):
    worker, _, _ = env
    store = worker.store
    store.put("asset", dict(id="aux", name="辅助", path="missing", sha256="abc"))
    store.enqueue("finecut", dict(asset_id="main",request={"sources":[{"id":"main"},{"id":"aux"}]}))
    with store.connection() as conn:
        conn.execute("UPDATE jobs SET state=?", (status,))
        plan = _build_plan(conn, worker.settings.data_dir, retention_days=7, now=time.time()+30*86400)
        assert "aux" in plan.active_asset_ids and not plan.asset_records["aux"]["eligible"]


def test_frame_alignment_and_keep():
    req = Request(product="外套", authorized=True, sources=[Source(confirmed=True, id="a", end=5000)],
                  music="keep", target="position")
    base = Cut.model_validate(example())
    edited = Cut.model_validate(dict(example(),music="import"))
    validated = validate(restrict(edited, base, req), {0:req.sources[0]}, {0:[[0,1500,"口播"]]}, req)
    assert validated.music == "pulse"
    scenes = [dict(example(i*500)["scenes"][0],duration=315) for i in range(48)]
    cut = Cut.model_validate(dict(example(), scenes=scenes))
    assert length(cut) == 14400 and locate(cut, 14100) == (47,0)
    assert mapped_position(cut, cut, 14101) == (14101,False)
    assert len(picture_warnings("lavfi.black_start=0\nlavfi.black_end=1\nlavfi.freezedetect.freeze_start=2", 5)) == 2


def test_review_http_rejection_not_uncertain(env, tmp_path, monkeypatch):
    worker, cfg, _ = env
    ctx = claim(worker, cfg)
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"cover")
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")

    def reject_415(*args, **kwargs):
        store = kwargs["store"]
        store.fail_cloud_operation(kwargs["operation_id"])
        raise providers.ProviderHTTPError(415, {"reason": "unsupported media"})

    monkeypatch.setattr(providers, "interruptible_network_call", reject_415)
    agent = Agent(ctx, cfg, lambda _: None)
    with pytest.raises(providers.ProviderError, match="接口拒绝含音频的内联 MP4 审片请求") as exc_info:
        agent.ask(REVIEW, Review, {"title": "测试"}, [("成片", video), ("封面", cover)], video_hash="vh")
    assert "不确定" not in str(exc_info.value)
    assert not worker.store.cached("finecut-blocker:" + ctx.job["id"])


def test_stream_offset_aligns_speech_and_reuses_full_asr_cache(tmp_path, monkeypatch):
    from app.finecut import service
    from app.finecut.protocol import Inspection
    from app.core.domain import Transcript

    worker = Worker(Settings(tmp_path))
    store = worker.store
    file = tmp_path / "offset.mp4"
    file.write_bytes(b"offset-video")
    store.put("asset", Asset(
        id="offset", name="偏移素材", path=str(file), sha256=service.digest(file),
        duration_us=8_000_000, width=720, height=1280, has_audio=True,
        video_start_us=0, audio_start_us=0,
    ).model_dump())
    req = Request(product="风衣", sources=[Source(confirmed=True, id="offset", start=0, end=8000)], authorized=True)
    store.enqueue("finecut", dict(request=req.model_dump(), config={}))
    ctx = Context(store, store.claim(worker.owner), worker.owner)
    production = service.Production(ctx, worker.settings)
    monkeypatch.setattr(service, "probe_stream_bounds", lambda *a: dict(
        has_video=True, video_start_us=1_400_000, video_end_us=7_200_000, audio_start_us=200_000,
    ))
    monkeypatch.setattr(Renderer, "frame", lambda self, ref, cover=None: file)
    monkeypatch.setattr(production.agent, "ask", lambda *a, **kw: Inspection(
        same_product=True, evidence="款式一致", moments=[2000],
    ))
    ranges = []

    def fake_transcribe(asset, *args, **kwargs):
        ranges.append(kwargs["source_range"])
        return [
            Transcript(source_asset_id="offset", start_us=100_000, end_us=900_000, text="早于画面", timing="sentence"),
            Transcript(source_asset_id="offset", start_us=1_200_000, end_us=2_500_000, text="有效原话", timing="sentence"),
            Transcript(source_asset_id="offset", start_us=6_800_000, end_us=7_500_000, text="超出尾帧", timing="sentence"),
        ]

    monkeypatch.setattr(providers, "transcribe", fake_transcribe)
    assert production.analyze()
    assert ranges == [(1_200_000, 7_000_000)]
    assert production.renderer.assets[0].audio_start_us == 200_000
    assert production.renderer.assets[0].video_start_us == 1_400_000
    assert production.allowed[0].start == 1200 and production.allowed[0].end == 7000
    assert production.index[0]["speech"] == [[0, 1200, 2500, 1300, "有效原话"]]
    assert production.lines[0] == [[1200, 2500, "有效原话"]]


def test_remix_skips_inspect_create_and_publish_surfaces_missing_cover(tmp_path, monkeypatch):
    import shutil as _shutil
    from app.media.processing import import_asset, run_process
    from test_finecut import isolate, seed

    s = Settings.from_env()
    if not _shutil.which(s.ffmpeg) or not _shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    isolate(monkeypatch)

    roles = []
    orig_fake = providers.interruptible_network_call

    def tracked_network(kind, args, **kwargs):
        if kind == "planner":
            sys_text = args[2]["messages"][0]["content"]
            roles.append("INSPECT" if "选材" in sys_text[:12] else "REVIEW" if "独立审片员" in sys_text else "CREATE")
        return orig_fake(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", tracked_network)
    client = TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"})
    asset = store.list("asset")[0]

    # Whitespace-only product rejected; padded product trimmed.
    assert client.post("/api/v1/finecut", json=dict(
        product="   ", sources=[dict(id=asset["id"], confirmed=True, end=4000)], authorized=True,
    )).status_code == 422

    # Too-short music upload rejected and leaves zero files in music folder.
    short_wav = tmp_path / "tiny.wav"
    run_process([settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.05", str(short_wav)])
    assert client.post("/api/v1/finecut/music?licensed=yes", content=short_wav.read_bytes()).status_code == 422
    music_dir = settings.data_dir / "finecut" / "music"
    assert not music_dir.exists() or list(music_dir.iterdir()) == []

    # Initial creation
    r = client.post("/api/v1/finecut", json=dict(
        product="  羊毛外套  ", sources=[dict(id=asset["id"], confirmed=True, end=4000)], count=1, authorized=True,
    ))
    assert r.status_code == 202
    assert r.json()["payload"]["product_name"] == "羊毛外套"
    assert worker.run_once()
    session_id = r.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][0]

    # Deterministic music change with a brand-new model_id must make 0 cloud calls.
    roles.clear()
    r2 = client.post("/api/v1/finecut", json=dict(
        product="羊毛外套", session=session_id, base=v1["id"], target="music", music="breeze",
        model_id="another-model", sources=[dict(id=asset["id"], confirmed=True, end=4000)], count=1, authorized=True,
    ))
    assert r2.status_code == 202
    assert worker.run_once()
    assert roles == []
    cache_dir = settings.data_dir / "finecut" / "cache"
    assert not list(cache_dir.glob("*.txt")) and not list(cache_dir.glob("*.wav"))

    # Handoff to publish assistant -> virtual folder "finecut", then missing cover -> finecut_issues.
    assert client.post(f"/api/v1/finecut/{v1['id']}/handoff").json()["created"]
    session_list = client.get("/api/v1/finecut").json()
    assert len(session_list) == 1
    assert session_list[0]["work_count"] == 1
    assert session_list[0]["version_count"] == 2
    assert session_list[0]["cover_version_id"]
    session_detail = client.get(f"/api/v1/finecut/{session_id}").json()
    assert session_detail["handed_off"] == [v1["id"]]
    assert session_detail["source_info"][asset["id"]]["has_audio"] is True
    assert session_detail["source_info"][asset["id"]]["has_transcript"] is True
    # Clear ASR cache so only roughcut transcript objects (stored under $.segment.source_asset_id) determine has_transcript.
    with worker.store.connection() as conn:
        conn.execute("DELETE FROM cache WHERE key LIKE 'qwen-audio-v1:%'")
    assert client.get(f"/api/v1/finecut/{session_id}").json()["source_info"][asset["id"]]["has_transcript"] is False
    worker.store.put("transcript", {
        "id": "tr_1",
        "segment": {"source_asset_id": asset["id"], "start_us": 0, "end_us": 1500_000, "text": "实拍讲解"},
    })
    assert client.get(f"/api/v1/finecut/{session_id}").json()["source_info"][asset["id"]]["has_transcript"] is True
    overview = client.get("/api/v1/publish/overview").json()
    assert len(overview["videos"]) == 1
    assert overview["videos"][0]["folder_id"] == "finecut"
    assert overview["videos"][0]["finecut_session"] == session_id
    assert overview["finecut_issues"] == []

    Path(v1["cover"]).unlink()
    overview_broken = client.get("/api/v1/publish/overview").json()
    assert overview_broken["videos"] == []
    assert len(overview_broken["finecut_issues"]) == 1
    assert overview_broken["finecut_issues"][0]["version"] == v1["id"]

    # Real FFmpeg blackdetect + freezedetect warning verification
    anomaly_clip = tmp_path / "anomaly.mp4"
    run_process([
        settings.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=720x1280:r=30:d=3",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(anomaly_clip),
    ])
    warnings = Renderer(settings, {}, lambda: None, tmp_path).verify(anomaly_clip, 3000, audio=True)
    assert any("黑画面" in w for w in warnings) and any("定格" in w for w in warnings)


def test_sentence_index_voice_mapping_and_prompt_consistency():
    # Simulate a 16m35s / 401-sentence video with 6-digit ms timestamps.
    lines = [[i * 2400 + 210, i * 2400 + 2190, f"第{i}句口播"] for i in range(401)]
    # Model references sentence indices 250..252 (600210..606990 => 6780ms) without computing ms delta,
    # and even passes a deliberately inaccurate duration guess (5000) which backend must override accurately.
    planned = PlannedCut.model_validate(dict(
        angle="实拍三防细节",
        title="奶芙羽绒三防展示",
        music="pulse",
        scenes=[
            dict(
                voice=dict(source=0, start_index=250, end_index=252),
                duration=5000,
                panels=[dict(source=0, start=lines[250][0], focus=50)],
                caption="奶芙羽绒｜S/M/L",
                line="lower",
                evidence="第250-252句口播实拍",
            ),
            dict(
                voice=None,
                duration=2400,
                panels=[dict(source=0, start=lines[300][0], focus=50)],
                caption="",
                line="upper",
                evidence="无声细节补镜",
            ),
        ],
        cover=dict(shot=dict(source=0, start=lines[250][0], focus=50), title="三防零压羽绒", line="upper"),
        changes="首版",
        alternatives=[],
    ))
    req = Request(product="奶芙羽绒服", authorized=True, sources=[Source(confirmed=True, id="long", start=0, end=995000)])
    resolved = validate(planned, {0: req.sources[0]}, {0: lines}, req)
    assert resolved.scenes[0].voice.start == lines[250][0] == 600210
    assert resolved.scenes[0].duration == lines[252][1] - lines[250][0] == 6780
    assert resolved.scenes[1].voice is None and resolved.scenes[1].duration == 2400
    assert resolved.scenes[1].caption is None
    # speech_window & timeline & round-trip to_planned_cut remain 100% consistent.
    win = speech_window(resolved.scenes[0], lines, scene_num=1)
    assert len(win["used"]) == 3 and win["used"][0] == lines[250] and win["used"][-1] == lines[252]
    assert win["before"] == [lines[249]] and win["after"] == [lines[253]]
    assert len(list(timeline(resolved))) == 2
    rt = to_planned_cut(resolved, {0: lines})
    assert rt["scenes"][0]["voice"] == {"source": 0, "start_index": 250, "end_index": 252}

    # Single-scene 30s limit, out-of-range sentence index, and missing silent duration give clear per-scene errors.
    too_long = planned.model_copy(deep=True)
    too_long.scenes[0].voice.end_index = 270
    with pytest.raises(ValueError, match="第 1 镜口播句号 250..270.*超出单镜允许范围"):
        resolve_cut(too_long, {0: lines})
    oob = planned.model_copy(deep=True)
    oob.scenes[0].voice.end_index = 500
    with pytest.raises(ValueError, match="第 1 镜口播句号范围 250..500 无效"):
        resolve_cut(oob, {0: lines})
    silent_bad = planned.model_copy(deep=True)
    silent_bad.scenes[1].duration = None
    with pytest.raises(ValueError, match="第 2 镜无声镜头 duration"):
        resolve_cut(silent_bad, {0: lines})

    # CREATE prompt must document sentence-index format without conflicting breath-offset advice.
    assert "[句号index, 句首毫秒, 句尾毫秒, 单句时长毫秒, 口播文本]" in CREATE
    assert "start_index" in CREATE and "end_index" in CREATE
    assert "保留气口" not in CREATE


def test_diagnostics_preserved_and_stage2_failure_has_no_preserved_result_event(tmp_path, monkeypatch):
    import shutil
    from test_finecut import seed

    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    asset = store.list("asset")[0]
    monkeypatch.setattr(providers, "read_secret", lambda name: "test")
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")

    # Case 1: Truncated length response in Agent.ask preserves diagnostics & does not poison cache.
    ctx = claim(worker, providers.CloudConfig(base_url="https://test.invalid", planner_model="fixture"))

    def truncated_call(kind, args, *, store, operation_id, cache_key, **kw):
        data = dict(choices=[dict(finish_reason="length", message=dict(content='{"works":[{"angle":"截断'))])
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": data})
        return data

    monkeypatch.setattr(providers, "interruptible_network_call", truncated_call)
    with pytest.raises(ProtocolDiagnosticError, match="截断") as exc_info:
        Agent(ctx, providers.CloudConfig(base_url="https://test.invalid", planner_model="fixture"), lambda _: None).ask(
            CREATE, Proposal, {}, []
        )
    assert exc_info.value.details["error_source"] == "response_validation"
    assert "截断" in exc_info.value.details["reason"]
    assert "截断" in (exc_info.value.details["response_body"] or "")

    # Case 2: End-to-end job failing during Stage 2 (invalid voice index) keeps error_detail
    # and MUST NOT emit "已保留本次结果" when 0 works completed.
    def fail_at_create(kind, args, *, store, operation_id, cache_key, **kw):
        if kind == "asr":
            resp = dict(sentences=[dict(text="实拍", begin_time=0, end_time=1500)])
        else:
            system = args[2]["messages"][0]["content"]
            if "选材" in system[:12]:
                res = dict(same_product=True, evidence="一致", moments=[500])
            else:
                bad = planned_example(0, 0, 99)  # sentence index 99 out of range
                res = dict(works=[bad], question="")
            resp = dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(res, ensure_ascii=False)))])
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", fail_at_create)
    client = TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"})
    r = client.post("/api/v1/finecut", json=dict(
        product="羽绒服", sources=[dict(id=asset["id"], confirmed=True, end=4000)], count=1, authorized=True,
    ))
    assert r.status_code == 202
    job_id = r.json()["id"]
    session_id = r.json()["payload"]["request"]["session"]
    assert worker.run_once()
    job = store.job(job_id)
    assert job["state"] == "failed"
    assert "第 1 镜口播句号范围 0..99 无效" in (job["error"] or "")
    detail_api = client.get(f"/api/v1/finecut/{session_id}").json()
    events = [ev["label"] for ev in detail_api["jobs"][0]["history"].get("events", [])]
    assert any("规划作品" in e for e in events)
    assert not any("已保留本次结果" in e for e in events)
    assert detail_api["jobs"][0]["has_error_detail"] is True
    err_detail = client.get(f"/api/v1/jobs/{job_id}/error-detail").json()
    assert err_detail["error_source"] == "response_validation"
    assert "0..99" in (err_detail["reason"] or "")


def test_extra_work_range_and_aux_changes_do_not_crash_or_mismap(env, monkeypatch):
    from app.finecut.protocol import to_planned_scene

    worker, cfg, _ = env
    ctx = claim(worker, cfg)
    production = Production(ctx, worker.settings)
    # Current task uses main [2000..5000] (no sentence at 0..1500) and a replaced aux_b at source=1.
    production.req = Request(
        product="外套",
        authorized=True,
        sources=[Source(confirmed=True, id="main", start=2000, end=5000), Source(confirmed=True, id="aux_b", start=0, end=4000)],
    )
    production.allowed = {0: production.req.sources[0], 1: production.req.sources[1]}
    production.lines = {
        0: [[2000, 3500, "后半段口播"]],
        1: [[0, 1500, "新辅助视频口播"]],
    }
    production.index = {
        0: dict(start=2000, end=5000, evidence="主", speech=[[0, 2000, 3500, "后半段口播"]]),
        1: dict(start=0, end=4000, evidence="辅B", speech=[[0, 0, 1500, "新辅助视频口播"]]),
    }
    prior_main_cut = Cut.model_validate(example(0))  # opening voice at source=0, 0..1500 (outside new 2000..5000)
    prior_aux_raw = example(0)
    prior_aux_raw["angle"] = "辅助角度"
    prior_aux_raw["scenes"][0]["voice"]["source"] = 1
    prior_aux_cut = Cut.model_validate(prior_aux_raw)  # opening voice at source=1 from aux_a
    production.previous_sources = {
        id(prior_main_cut): ["main", "aux_a"],
        id(prior_aux_cut): ["main", "aux_a"],
    }

    captured = []
    valid_reply = planned_example(2000, 0)
    valid_reply["angle"] = "后半段新角度"

    def fake_ask(role, schema, data, files, **kw):
        captured.append(data)
        return Proposal.model_validate(dict(works=[valid_reply], question=""))

    monkeypatch.setattr(production.agent, "ask_with_tools", fake_ask)
    res = production.propose([prior_main_cut, prior_aux_cut])
    assert len(res.works) == 1
    existing = captured[0]["existing"]
    assert existing == []  # old evidence must never be sent outside the new scope
    # Removed aux (only source 0 remains) also falls back cleanly.
    removed_out = to_planned_scene(
        prior_aux_cut.scenes[0], {0: [[2000, 3500, "后半段"]]},
        strict=False, source_ids=["main"], prior_source_ids=["main", "aux_a"],
    )
    assert removed_out["voice"]["source"] == 1 and removed_out["voice"]["start"] == 0 and removed_out["voice"]["focus_x"] == 50.0


def test_multiwork_partial_failure_preserves_proposal_error_detail_and_tail_frame(tmp_path, monkeypatch):
    import shutil
    from test_finecut import seed

    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    asset = store.list("asset")[0]  # 5.0s video
    monkeypatch.setattr(providers, "read_secret", lambda name: "test")
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")

    # Work 1 uses a tail sentence [3510, 5000] (1490ms -> 45 frames = 1500ms, 10ms 30fps rounding overshoot)
    # and passes render + independent review; Work 2 has an invalid sentence index 0..99.
    def partial_network(kind, args, *, store, operation_id, cache_key, **kw):
        if kind == "asr":
            resp = dict(sentences=[
                dict(text="前段讲解", begin_time=0, end_time=1500),
                dict(text="尾句紧贴结尾", begin_time=3510, end_time=5000),
            ])
        else:
            system = args[2]["messages"][0]["content"]
            if "选材" in system[:12]:
                res = dict(same_product=True, evidence="一致", moments=[500, 3600])
            elif "独立审片员" in system:
                res = dict(verdict="通过", summary="实拍可核对", heard_opening="尾句", heard_ending="结尾", findings=[],
                           can_inspect_video=True, can_inspect_audio=True)
            else:
                good = planned_example(3510, 1, 1)
                good["scenes"][0]["panels"] = [dict(source=0, start=3510, focus=50)]
                good["cover"]["shot"] = dict(source=0, start=3510, focus=50)
                bad = planned_example(0, 0, 99)
                bad["angle"] = "越界角度"
                res = dict(works=[good, bad], question="")
            resp = dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(res, ensure_ascii=False)))])
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", partial_network)
    client = TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"})
    r = client.post("/api/v1/finecut", json=dict(
        product="羽绒服", sources=[dict(id=asset["id"], confirmed=True, end=5000)], count=2, authorized=True,
    ))
    assert r.status_code == 202
    job_id = r.json()["id"]
    session_id = r.json()["payload"]["request"]["session"]
    assert worker.run_once()

    job = store.job(job_id)
    assert job["state"] == "failed"
    assert "部分作品制作失败" in (job["error"] or "")
    detail_api = client.get(f"/api/v1/finecut/{session_id}").json()
    # Work 1 (tail sentence 3510..5000, 1490ms -> 45 frames) rendered & passed review!
    assert len(detail_api["versions"]) == 1
    assert detail_api["versions"][0]["duration"] == 1500
    assert detail_api["versions"][0]["approved"] is True
    # Error detail from Proposal MUST survive Work 1's successful REVIEW call!
    assert detail_api["jobs"][0]["has_error_detail"] is True
    err_detail = client.get(f"/api/v1/jobs/{job_id}/error-detail").json()
    assert err_detail["error_source"] == "response_validation"
    assert "0..99" in (err_detail["reason"] or "")
    assert "越界角度" in (err_detail["response_body"] or "")


def test_label_unicode_punctuation_and_injection_guard(tmp_path):
    import shutil
    from app.finecut.media import lettering
    from app.finecut.protocol import Cover, Shot
    from test_finecut import seed

    # Real cloud outputs with fullwidth/Unicode punctuation (＋, ｜, 「」, ％, ℃, ASCII comma/parens) must pass.
    valid_labels = [
        "高立领＋两侧插袋",
        "短款｜连帽设计，后背分格绗缝",
        "「实拍」100％纯棉｜-10℃",
        "轻盈, 显瘦 & (S/M/L)",
        "  大码羽绒服，长短款怎么选？  ",
    ]
    for label in valid_labels:
        item = planned_example(0, 0, 0)
        item["scenes"][0]["caption"] = label
        item["cover"]["title"] = label
        parsed = Proposal.model_validate(dict(works=[item], question=""))
        assert parsed.works[0].scenes[0].caption == label.strip()
        assert parsed.works[0].cover.title == label.strip()

    # Injection / filtergraph / control characters must be blocked by both schema and lettering().
    for bad in ("x':fontsize=5", "换行\n注入", "反斜杠\\注入", "赋值=1", "分号;注入", "变量$x", '双引号"x', "方括号[v]"):
        item = planned_example(0, 0, 0)
        item["scenes"][0]["caption"] = bad
        with pytest.raises(ValueError):
            Proposal.model_validate(dict(works=[item], question=""))
        with pytest.raises(ValueError):
            lettering(bad, "lower")

    # Real FFmpeg drawtext render with fullwidth ＋ and Unicode punctuation.
    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    asset = Asset.model_validate(worker.store.list("asset")[0])
    renderer = Renderer(settings, {0: asset}, lambda: None, tmp_path / "cache")
    cover_out = tmp_path / "cover_unicode.jpg"
    renderer.cover(Cover(shot=Shot(source=0, start=500, focus=50), title="高立领＋两侧插袋", line="lower"), cover_out)
    assert cover_out.is_file() and cover_out.stat().st_size > 1000
    cut = Cut.model_validate(dict(example(0), scenes=[
        dict(example(0)["scenes"][0], caption="「实拍」100％纯棉｜-10℃")
    ]))
    seg_out = renderer.segment(cut.scenes[0])
    assert seg_out.is_file() and seg_out.stat().st_size > 1000


@pytest.mark.parametrize("verdict", ["通过", "返修"])
@pytest.mark.parametrize("flags", [{}, {"can_inspect_video": True}, {"can_inspect_audio": True},
                                   {"can_inspect_video": False, "can_inspect_audio": True},
                                   {"can_inspect_video": True, "can_inspect_audio": False}])
def test_review_needs_explicit_media_confirmation(verdict, flags):
    result = Review(verdict=verdict, summary="审片", findings=[], **flags)
    assert result.verdict == "待确认"
    assert not result.approved()


def test_review_media_unreadable_and_auto_repair_stop_reasons(tmp_path, monkeypatch):
    import shutil
    from test_finecut import seed

    # Even if a model mistakenly sets verdict="通过", unreadable video/audio MUST NOT approve.
    assert not Review(verdict="通过", summary="未看成片", findings=[], can_inspect_video=False).approved()
    assert not Review(verdict="通过", summary="未听音轨", findings=[], can_inspect_audio=False).approved()

    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    asset = store.list("asset")[0]
    monkeypatch.setattr(providers, "read_secret", lambda name: "test")
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")

    # Case 1: Model silently ignores video_url -> sets can_inspect_video=False -> stops auto-repair immediately.
    create_calls = []

    def unreadable_network(kind, args, *, store, operation_id, cache_key, **kw):
        if kind == "asr":
            resp = dict(sentences=[dict(text="实拍", begin_time=0, end_time=1500)])
        else:
            system = args[2]["messages"][0]["content"]
            if "选材" in system[:12]:
                res = dict(same_product=True, evidence="一致", moments=[500])
            elif "独立审片员" in system:
                res = dict(
                    verdict="待确认",
                    summary="未收到可播放成片",
                    can_inspect_video=False,
                    can_inspect_audio=False,
                    findings=[dict(level="必须修复", where="独立封面", observation="有挂件", remedy="换干净实拍")],
                )
            else:
                create_calls.append(1)
                res = dict(works=[planned_example(0, 0, 0)], question="")
            resp = dict(choices=[dict(finish_reason="stop", message=dict(content=json.dumps(res, ensure_ascii=False)))])
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", unreadable_network)
    client = TestClient(create_app(settings, token="local"), headers={"X-Session-Token": "local"})
    r = client.post("/api/v1/finecut", json=dict(
        product="羽绒服", sources=[dict(id=asset["id"], confirmed=True, end=4000)], count=1, authorized=True,
    ))
    assert r.status_code == 202
    sid = r.json()["payload"]["request"]["session"]
    assert worker.run_once()
    # Cloud review step is removed from production make(): outputs commit directly with 0 review calls.
    detail = client.get(f"/api/v1/finecut/{sid}").json()
    assert len(create_calls) == 1
    v = detail["versions"][0]
    assert v["approved"] is True
    assert v["repair_stop_reason"] == "approved"
    assert v["reviews"] == []
