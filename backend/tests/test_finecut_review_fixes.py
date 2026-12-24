"""Regression tests for the 8 Finecut review fix groups (API + Worker + Cache + Handoff).

Uses temporary SQLite databases, synthetic media files, mocked renderer & mocked model responses:
never accesses real credentials, real accounts, user originals, or external networks.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import model_hub, providers
from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset
from app.finecut import resources as fc_resources
from app.finecut import service as fc_service
from app.finecut import tools as fc_tools
from app.finecut.agent import CREATE, Agent
from app.finecut.media import Renderer, digest
from app.finecut.protocol import Cover, Cut, Proposal, Request, Scene, Shot, Source
from app.worker import Context, Worker
from test_finecut import planned_example


def _make_mock_asset(tmp_path: Path, store, name: str, content: bytes, *, asset_id: str | None = None, duration_ms: int = 8000, has_audio: bool = True) -> dict:
    file_path = tmp_path / name
    file_path.write_bytes(content)
    asset = Asset(
        id=asset_id or f"asset_{hashlib.sha256(name.encode()).hexdigest()[:8]}",
        name=name,
        path=str(file_path),
        sha256=digest(file_path),
        duration_us=duration_ms * 1000,
        width=720,
        height=1280,
        has_audio=has_audio,
    ).model_dump()
    store.put("asset", asset)
    return asset


def _patch_mock_media(monkeypatch, *, audible_mix_fn=None, voice_audible: bool = True, render_log: list | None = None):
    """Patch probe_stream_bounds and Renderer methods so tests run deterministically without FFmpeg."""
    monkeypatch.setattr(
        fc_service,
        "probe_stream_bounds",
        lambda path, settings: {
            "has_video": True,
            "video_start_us": 0,
            "video_end_us": 8_000_000,
            "audio_start_us": 0,
        },
    )
    monkeypatch.setattr(
        fc_service.vision,
        "scan_video_features",
        lambda *a, **kw: {"visual_peaks": [], "silent_actions": [], "quality_summary": {}},
    )

    def fake_extract_audio(asset, output, settings, checkpoint, **kwargs):
        out = Path(output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFFMOCKWAVDATA")
        return out

    monkeypatch.setattr(providers, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(
        providers,
        "probe_stream_timing",
        lambda path, settings: {"has_audio": True, "video_start_us": 0, "audio_start_us": 0},
    )

    def fake_frame(self, ref, cover=None):
        p = self.root / f"frame-{ref.source}-{ref.start}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG" + f"{ref.source}:{ref.start}".encode())
        return p

    def fake_cover(self, cover_spec, out_path, backdrop=None):
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(cover_spec.model_dump(), sort_keys=True, ensure_ascii=False).encode()
        out_path.write_bytes(b"\xff\xd8\xff\xe0COVER:" + payload)
        if render_log is not None:
            render_log.append(("cover", str(out_path)))
        return out_path

    def fake_render(self, cut, track, out_dir, cover_backdrop=None, existing_cover=None):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        video = out_dir / "video.mp4"
        cover = out_dir / "cover.jpg"
        track_tag = str(track) if track is not None else "none"
        video_sig = json.dumps(
            {"music": cut.music, "track": track_tag, "scenes": [s.model_dump() for s in cut.scenes]},
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
        video.write_bytes(b"\x00\x00\x00\x18ftypmp42MOCKVIDEO:" + video_sig)
        if existing_cover is not None:
            import shutil as _shutil
            _shutil.copyfile(existing_cover, cover)
            if render_log is not None:
                render_log.append(("reuse_cover", str(cover)))
        else:
            fake_cover(self, cut.cover, cover, backdrop=cover_backdrop)
        self.warnings = []
        self.voice_audible = voice_audible
        if render_log is not None:
            render_log.append(("render", cut.music, track_tag, str(video)))
        return video, cover

    monkeypatch.setattr(Renderer, "adapt", lambda self, cut: None)
    monkeypatch.setattr(Renderer, "frame", fake_frame)
    monkeypatch.setattr(Renderer, "cover", fake_cover)
    monkeypatch.setattr(Renderer, "render", fake_render)
    if audible_mix_fn is None:
        monkeypatch.setattr(Renderer, "audible_mix", lambda self, video: True)
    else:
        monkeypatch.setattr(Renderer, "audible_mix", audible_mix_fn)


def _setup_mock_env(tmp_path: Path, monkeypatch, *, secrets: dict[str, str] | None = None):
    secret_map = dict(secrets or {
        "llm_api_key": "sk-test-llm",
        "asr_api_key": "sk-test-asr",
        "oss_access_key_id": "oss-id",
        "oss_access_key_secret": "oss-secret",
    })
    monkeypatch.setattr(providers, "read_secret", lambda name: secret_map.get(name))
    monkeypatch.setattr(model_hub, "read_secret", lambda name: secret_map.get(name))
    monkeypatch.setattr(model_hub, "write_secret", lambda name, val: secret_map.__setitem__(name, val))
    monkeypatch.setattr("app.finecut.routes.read_secret", lambda name: secret_map.get(name))
    monkeypatch.setattr("app.finecut.service._read_secret", lambda name: secret_map.get(name))
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://oss.invalid/audio.wav")

    settings = Settings(tmp_path)
    worker = Worker(settings)
    worker.store.put("config", {
        "id": "cloud",
        "config": {
            "base_url": "https://test.invalid/v1",
            "planner_model": "fixture-finecut",
            "asr_base_url": "https://asr.invalid",
            "asr_model": "fixture-asr",
            "oss_bucket": "test-bucket",
            "oss_endpoint": "https://oss-cn-hangzhou.aliyuncs.com",
        },
    })
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    return worker, client, secret_map


# ---------------------------------------------------------------------------
# Issue 1: Acknowledge & Retry preserve finecut provider/model/key-slot
# ---------------------------------------------------------------------------

def test_issue1_acknowledge_and_retry_preserve_finecut_provider_and_refuse_silent_fallback(tmp_path, monkeypatch):
    worker, client, secret_map = _setup_mock_env(tmp_path, monkeypatch, secrets={
        "provider_api_key:local-finecut": "sk-local-finecut",
        "provider_api_key:remote-roughcut": "sk-remote-roughcut",
        "provider_api_key:temp-provider": "sk-temp-override",
        "provider_api_key:asr-hub": "sk-asr-hub",
        "oss_access_key_id": "oss-id",
        "oss_access_key_secret": "oss-secret",
    })
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "main.mp4", b"video-main")

    # Configure Model Hub with separate local finecut, remote roughcut, temporary override, and ASR providers.
    hub = model_hub.ModelHubConfig(
        version=1,
        providers=[
            model_hub.ModelProvider(
                id="local-finecut",
                name="本机精剪",
                base_url="http://127.0.0.1:18080/v1",
                models=[model_hub.ProviderModel(id="gemini-2.5-pro", capabilities=["text", "vision"])],
            ),
            model_hub.ModelProvider(
                id="remote-roughcut",
                name="远端粗剪",
                base_url="https://remote.invalid/v1",
                models=[model_hub.ProviderModel(id="qwen3.5-flash", capabilities=["text"])],
            ),
            model_hub.ModelProvider(
                id="temp-provider",
                name="临时指定服务商",
                base_url="http://127.0.0.1:18081/v1",
                models=[model_hub.ProviderModel(id="custom-vision-pro", capabilities=["text", "vision"])],
            ),
            model_hub.ModelProvider(
                id="asr-hub",
                name="语音识别",
                protocol="dashscope",
                asr_base_url="https://asr.invalid",
                models=[model_hub.ProviderModel(id="qwen3-asr-flash", capabilities=["asr"])],
            ),
        ],
        assignments=model_hub.ModelAssignments(
            roughcut=model_hub.ModelBinding(provider_id="remote-roughcut", model_id="qwen3.5-flash"),
            finecut=model_hub.ModelBinding(provider_id="local-finecut", model_id="gemini-2.5-pro"),
            asr=model_hub.ModelBinding(provider_id="asr-hub", model_id="qwen3-asr-flash"),
        ),
    )
    model_hub.save_model_hub(store, hub)

    # 1. Start a default finecut job -> simulate uncertain request failure.
    started = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["payload"]["config"]["base_url"] == "http://127.0.0.1:18080/v1"
    assert job["payload"]["config"]["planner_model"] == "gemini-2.5-pro"
    assert job["payload"]["config"]["llm_api_key_slot"] == "provider_api_key:local-finecut"

    claimed = store.claim(worker.owner)
    ctx = Context(store, claimed, worker.owner)
    cfg = providers.CloudConfig.model_validate(claimed["payload"]["config"])

    def fail_uncertain(*args, **kwargs):
        raise providers.ProviderError("连接超时")

    monkeypatch.setattr(providers, "interruptible_network_call", fail_uncertain)
    with pytest.raises(providers.ProviderError, match="不确定"):
        Agent(ctx, cfg, lambda _: None).ask(CREATE, Proposal, {}, [])
    store.finish(claimed["id"], worker.owner, "failed", error="连接超时")

    # Plain retry MUST remain blocked while uncertain submission blocker is active.
    blocked_retry = client.post(f"/api/v1/jobs/{claimed['id']}/retry")
    assert blocked_retry.status_code == 422
    assert "不确定" in blocked_retry.json()["detail"]

    # Acknowledge via finecut-specific endpoint MUST stay on local-finecut (NOT switch to remote-roughcut!).
    acked = client.post(f"/api/v1/finecut/{claimed['id']}/acknowledge?checked=yes")
    assert acked.status_code == 200, acked.text
    acked_cfg = acked.json()["payload"]["config"]
    assert acked.json()["state"] == "queued"
    assert acked_cfg["base_url"] == "http://127.0.0.1:18080/v1"
    assert acked_cfg["planner_model"] == "gemini-2.5-pro"
    assert acked_cfg["llm_api_key_slot"] == "provider_api_key:local-finecut"

    # 2. Task with explicit per-run provider_id + model_id override.
    override_resp = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "provider_id": "temp-provider",
        "model_id": "custom-vision-pro",
        "authorized": True,
    })
    assert override_resp.status_code == 202, override_resp.text
    ov_id = override_resp.json()["id"]
    store.claim(worker.owner)  # claims first queued job
    ov_claimed = store.claim(worker.owner)
    assert ov_claimed["id"] == ov_id
    store.remember_blocker(ov_id, "finecut-v2:override-key", {"status": "submitting", "started_at": 100})
    store.cache("finecut-v2:override-key", {"status": "submitting", "started_at": 100})
    store.finish(ov_id, worker.owner, "failed", error="超时")

    # Acknowledge preserves temporary provider, model, and key slot.
    ov_ack = client.post(f"/api/v1/finecut/{ov_id}/acknowledge?checked=yes")
    assert ov_ack.status_code == 200, ov_ack.text
    ov_cfg = ov_ack.json()["payload"]["config"]
    assert ov_cfg["base_url"] == "http://127.0.0.1:18081/v1"
    assert ov_cfg["planner_model"] == "custom-vision-pro"
    assert ov_cfg["llm_api_key_slot"] == "provider_api_key:temp-provider"

    # 3. When temp-provider is disabled, BOTH acknowledge and retry MUST fail with 422 (no silent fallback!).
    ov_claimed2 = store.claim(worker.owner)
    assert ov_claimed2["id"] == ov_id
    store.remember_blocker(ov_id, "finecut-v2:override-key-2", {"status": "submitting", "started_at": 200})
    store.cache("finecut-v2:override-key-2", {"status": "submitting", "started_at": 200})
    store.finish(ov_id, worker.owner, "failed", error="超时")

    hub_disabled = model_hub.load_model_hub(store)
    for p in hub_disabled.providers:
        if p.id == "temp-provider":
            p.enabled = False
    model_hub.save_model_hub(store, hub_disabled)

    ack_disabled = client.post(f"/api/v1/finecut/{ov_id}/acknowledge?checked=yes")
    assert ack_disabled.status_code == 422
    assert "停用" in ack_disabled.json()["detail"] or "不存在" in ack_disabled.json()["detail"]
    # Blocker MUST still exist and job MUST remain failed.
    assert store.job(ov_id)["state"] == "failed"
    assert store.cached("finecut-v2:override-key-2")["status"] == "submitting"

    retry_disabled = client.post(f"/api/v1/jobs/{ov_id}/retry")
    assert retry_disabled.status_code == 422
    assert store.job(ov_id)["state"] == "failed"

    # 4. Deleting default finecut provider (clears assignments.finecut=None) MUST NOT silently route retry to remote-roughcut!
    store.finish(claimed["id"], worker.owner, "failed", error="超时")
    model_hub.delete_provider(store, "local-finecut")
    fallback_blocked = client.post(f"/api/v1/finecut/{claimed['id']}/acknowledge?checked=yes")
    assert fallback_blocked.status_code == 422
    assert "重新选择" in fallback_blocked.json()["detail"]
    assert store.job(claimed["id"])["state"] == "failed"


# ---------------------------------------------------------------------------
# Issue 2: Unverified promos & silent mixes blocked from approval & handoff
# ---------------------------------------------------------------------------

def test_issue2_local_evidence_and_audio_checks_block_handoff_and_publish_overview(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "promo.mp4", b"video-promo")
    audible_state = {"mix_ok": True}
    _patch_mock_media(monkeypatch, audible_mix_fn=lambda self, video: audible_state["mix_ok"])

    mode = {"case": "promo_title"}
    asr_calls = []
    review_calls = []

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            asr_calls.append(mode["case"])
            text = "到手只需九十九" if mode["case"] == "promo_voice" else "版型修身实拍"
            resp = {"sentences": [{"text": text, "begin_time": 0, "end_time": 1500}]}
        else:
            sys_msg = args[2]["messages"][0]["content"]
            if "独立审片员" in sys_msg:
                review_calls.append(1)
                raise AssertionError("No cloud review should be called in production flow")
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [500]}
            elif "智能精剪总控 Agent" in sys_msg:
                # Agent revision: update publish_title via tool call on round 0, finish on round 1.
                msgs = args[2]["messages"]
                has_tool_reply = any(m.get("role") == "tool" for m in msgs)
                if not has_tool_reply:
                    new_title = (
                        "今晚拍一送一福利款"
                        if mode["case"] == "agent_bad_copy"
                        else "修身羽绒服实拍版型展示"
                    )
                    resp = {"choices": [{"finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": "",
                        "tool_calls": [{
                            "id": "call_copy",
                            "type": "function",
                            "function": {
                                "name": "update_publish_copy",
                                "arguments": json.dumps({"publish_title": new_title}, ensure_ascii=False),
                            },
                        }],
                    }}]}
                    store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
                    return resp
                result = {"changes": "已更新发布标题", "alternatives": [], "question": ""}
            else:
                work = planned_example(0, 0)
                work["scenes"][0]["caption"] = "版型修身实拍"
                work["publish_title"] = (
                    "今晚拍一送一" if mode["case"] == "promo_title" else "修身外套实拍版型"
                )
                result = {"works": [work], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # A. Unverified promo in publish_title -> approved=False, evidence_gap non-empty, handoff 422
    r_promo = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r_promo.status_code == 202
    assert worker.run_once()
    sid_promo = r_promo.json()["payload"]["request"]["session"]
    v_promo = client.get(f"/api/v1/finecut/{sid_promo}").json()["versions"][0]
    assert v_promo["approved"] is False
    assert v_promo["repair_stop_reason"] == "local_evidence"
    assert v_promo["evidence_gap"]
    assert v_promo["reviews"][-1]["verdict"] == "待确认"
    assert client.post(f"/api/v1/finecut/{v_promo['id']}/handoff").status_code == 422
    assert client.get("/api/v1/publish/overview").json()["videos"] == []

    # B. Silent mix -> approved=False, evidence_gap contains 静音, handoff 422
    mode["case"] = "clean_silent"
    audible_state["mix_ok"] = False
    r_silent = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "instructions": "静音测试",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r_silent.status_code == 202
    assert worker.run_once()
    sid_silent = r_silent.json()["payload"]["request"]["session"]
    v_silent = client.get(f"/api/v1/finecut/{sid_silent}").json()["versions"][0]
    assert v_silent["approved"] is False
    assert "静音" in v_silent["evidence_gap"]
    assert client.post(f"/api/v1/finecut/{v_silent['id']}/handoff").status_code == 422

    # C. Clean base version -> fast copy-only agent edits WITHOUT loading ASR
    mode["case"] = "clean_ok"
    audible_state["mix_ok"] = True
    r_ok = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "instructions": "正常成片",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert worker.run_once()
    sid_ok = r_ok.json()["payload"]["request"]["session"]
    v_ok = client.get(f"/api/v1/finecut/{sid_ok}").json()["versions"][0]
    assert v_ok["approved"] is True and not v_ok["evidence_gap"]

    # Ensure ASR is NOT called on copy-only fast path of a clean base!
    asr_before = len(asr_calls)
    mode["case"] = "agent_bad_copy"
    r_bad_copy = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "session": sid_ok,
        "base": v_ok["id"],
        "target": "agent",
        "music": "keep",
        "instructions": "把标题改成拍一送一",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r_bad_copy.status_code == 202
    assert worker.run_once()
    v_bad_copy = client.get(f"/api/v1/finecut/{sid_ok}").json()["versions"][-1]
    assert len(asr_calls) == asr_before
    assert v_bad_copy["approved"] is False
    assert v_bad_copy["evidence_gap"]
    assert client.post(f"/api/v1/finecut/{v_bad_copy['id']}/handoff").status_code == 422

    # Clean copy-only revision approves with 0 ASR calls and 0 video/cover re-render.
    mode["case"] = "agent_good_copy"
    r_good_copy = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "session": sid_ok,
        "base": v_ok["id"],
        "target": "agent",
        "music": "keep",
        "instructions": "把发布标题改口语一点",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r_good_copy.status_code == 202
    assert worker.run_once()
    v_good_copy = client.get(f"/api/v1/finecut/{sid_ok}").json()["versions"][-1]
    assert len(asr_calls) == asr_before
    assert v_good_copy["approved"] is True and not v_good_copy["evidence_gap"]
    assert v_good_copy["video_hash"] == v_ok["video_hash"]
    assert v_good_copy["cover_hash"] == v_ok["cover_hash"]
    assert client.post(f"/api/v1/finecut/{v_good_copy['id']}/handoff").status_code == 200
    assert review_calls == []

    # D. Spoken-audio promo cannot be laundered to approved via copy-only edit.
    asset_voice = _make_mock_asset(tmp_path, store, "voice_promo.mp4", b"video-voice-promo")
    mode["case"] = "promo_voice"
    r_vp = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "sources": [{"id": asset_voice["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert worker.run_once()
    sid_vp = r_vp.json()["payload"]["request"]["session"]
    v_vp = client.get(f"/api/v1/finecut/{sid_vp}").json()["versions"][0]
    assert v_vp["approved"] is False and "口播" in v_vp["evidence_gap"]

    mode["case"] = "agent_good_copy"
    r_vp_copy = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "facts": "仅确认款式",
        "session": sid_vp,
        "base": v_vp["id"],
        "target": "agent",
        "music": "keep",
        "instructions": "只改发布标题",
        "sources": [{"id": asset_voice["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert worker.run_once()
    v_vp2 = client.get(f"/api/v1/finecut/{sid_vp}").json()["versions"][-1]
    assert v_vp2["approved"] is False and v_vp2["evidence_gap"]
    assert client.post(f"/api/v1/finecut/{v_vp2['id']}/handoff").status_code == 422


# ---------------------------------------------------------------------------
# Issue 3: Wrong-product auxiliary source stays excluded across fast revisions
# ---------------------------------------------------------------------------

def test_issue3_excluded_aux_source_cannot_reenter_fast_revisions_and_legacy_rechecks(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    a0 = _make_mock_asset(tmp_path, store, "main_ok.mp4", b"main-video-bytes")
    a1 = _make_mock_asset(tmp_path, store, "aux_wrong.mp4", b"aux-wrong-product-bytes")
    _patch_mock_media(monkeypatch)

    seen_cover_sources = []
    seen_agent_sources = []
    inspect_calls = []
    force_wrong_cover = {"enabled": False}

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            resp = {"sentences": [{"text": "修身显瘦实拍", "begin_time": 0, "end_time": 1500}]}
        else:
            sys_msg, user_msg = args[2]["messages"][0]["content"], args[2]["messages"][1]["content"]
            ctx_data = json.loads(user_msg[0]["text"])
            if "选材" in sys_msg[:12]:
                src_idx = ctx_data["source"]
                inspect_calls.append(src_idx)
                if src_idx == 0:
                    result = {"same_product": True, "evidence": "主视频为同款外套，未见换款", "moments": [600]}
                else:
                    result = {"same_product": False, "evidence": "辅视频展示的是另一款连衣裙，错款", "moments": [600]}
            elif "独立封面设计师" in sys_msg[:30]:
                seen_cover_sources.append(sorted(int(k) for k in ctx_data["sources"].keys()))
                cover = dict(ctx_data["current_cover"])
                if force_wrong_cover["enabled"]:
                    cover["shot"] = {"source": 1, "start": 500, "focus_x": 50, "focus_y": 50, "zoom": 1.0}
                cover["title"] = "清爽新封面"
                cover["headline"] = "清爽新封面"
                result = {"cover": cover, "changes": "更新封面", "alternatives": [], "question": ""}
            elif "智能精剪总控 Agent" in sys_msg:
                seen_agent_sources.append(sorted(int(k) for k in ctx_data["sources"].keys()))
                msgs = args[2]["messages"]
                has_tool_reply = any(m.get("role") == "tool" for m in msgs)
                if not has_tool_reply:
                    resp = {"choices": [{"finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": "",
                        "tool_calls": [{
                            "id": "call_wrong_src",
                            "type": "function",
                            "function": {
                                "name": "update_cover",
                                "arguments": json.dumps({"source": 1, "start": 500, "headline": "错款封面"}, ensure_ascii=False),
                            },
                        }],
                    }}]}
                    store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
                    return resp
                result = {"changes": "尝试选用辅视频1失败", "alternatives": [], "question": ""}
            else:
                assert list(ctx_data["sources"].keys()) == ["0"]
                work = planned_example(0, 0)
                work["scenes"][0]["caption"] = "修身显瘦实拍"
                result = {"works": [work], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    req_sources = [
        {"id": a0["id"], "start": 0, "end": 4000},
        {"id": a1["id"], "start": 0, "end": 4000},
    ]
    r1 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": req_sources,
        "authorized": True,
    })
    assert r1.status_code == 202
    assert worker.run_once()
    sid = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][0]
    assert [s["index"] for s in v1["verified_sources"]] == [0]
    assert v1["verified_sources"][0]["id"] == a0["id"]
    assert v1["verified_sources"][0]["sha256"] == a0["sha256"]

    # 1. Cover fast revision inherits ONLY verified source 0 (0 extra INSPECT calls).
    inspect_before = len(inspect_calls)
    r_cover = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v1["id"],
        "target": "cover",
        "instructions": "换个封面标题",
        "sources": req_sources,
        "authorized": True,
    })
    assert r_cover.status_code == 202
    assert worker.run_once()
    assert seen_cover_sources[-1] == [0]
    assert len(inspect_calls) == inspect_before

    # 2. If cover model still tries source=1, validation rejects it!
    force_wrong_cover["enabled"] = True
    r_cover_bad = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v1["id"],
        "target": "cover",
        "instructions": "故意选错款封面",
        "sources": req_sources,
        "authorized": True,
    })
    assert worker.run_once()
    assert store.job(r_cover_bad.json()["id"])["state"] == "failed"
    force_wrong_cover["enabled"] = False

    # 3. Natural-language agent revision only sees source 0 and rejects update_cover(source=1).
    r_agent = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v1["id"],
        "target": "agent",
        "instructions": "换辅视频画面当封面",
        "sources": req_sources,
        "authorized": True,
    })
    assert worker.run_once()
    assert seen_agent_sources[-1] == [0]
    assert store.job(r_agent.json()["id"])["state"] == "failed"

    # 4. Legacy version missing verified_sources triggers re-inspection and STILL excludes aux 1!
    legacy_v = dict(v1)
    legacy_v["id"] = "v_legacy_no_verified"
    legacy_v.pop("verified_sources", None)
    legacy_v["evidence_stamp"] = fc_service.evidence_stamp(legacy_v)
    store.put("finecut", legacy_v)
    # Clear inspect cache so we verify re-inspection actually runs.
    with store.connection() as conn:
        conn.execute("DELETE FROM cache WHERE key LIKE 'finecut-v2:%'")
    inspect_calls.clear()
    r_legacy_cover = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": "v_legacy_no_verified",
        "target": "cover",
        "instructions": "旧版改封面",
        "sources": req_sources,
        "authorized": True,
    })
    assert worker.run_once()
    assert store.job(r_legacy_cover.json()["id"])["state"] == "succeeded"
    assert inspect_calls == [0, 1]
    assert seen_cover_sources[-1] == [0]


# ---------------------------------------------------------------------------
# Issue 4: Voice continuity shared budget, dedup, final block, partial multi-work
# ---------------------------------------------------------------------------

def test_issue4_voice_continuity_shared_budget_dedup_and_multiwork_partial_success(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "voice_cont.mp4", b"video-voice-cont")
    _patch_mock_media(monkeypatch)

    def bad_cut_with_adjacent_mute(angle_suffix: str, start_offset: int = 0, voice_idx: int = 0) -> dict:
        v_start = 0 if voice_idx == 0 else 2000
        return {
            "angle": f"错位无声角度{angle_suffix}",
            "title": "修身外套实拍",
            "music": "pulse",
            "scenes": [
                {
                    "voice": {"source": 0, "start_index": voice_idx, "end_index": voice_idx},
                    "panels": [{"source": 0, "start": v_start}],
                    "caption": "开场实拍讲解" if voice_idx == 0 else "面料垂感细节",
                    "line": "lower",
                    "evidence": f"句{voice_idx}",
                },
                {
                    "voice": None,
                    "duration": 1200 + start_offset,
                    "panels": [{"source": 0, "start": 1500}],
                    "caption": "细节一",
                    "line": "lower",
                    "evidence": "空镜1",
                },
                {
                    "voice": None,
                    "duration": 1200,
                    "panels": [{"source": 0, "start": 2700}],
                    "caption": "细节二",
                    "line": "lower",
                    "evidence": "空镜2",
                },
            ],
            "cover": {"shot": {"source": 0, "start": 200}, "title": "修身外套", "line": "lower"},
            "changes": "首版",
            "alternatives": [],
        }

    def good_cut() -> dict:
        return {
            "angle": "全程口播版型讲解",
            "title": "修身外套实拍",
            "music": "pulse",
            "scenes": [
                {
                    "voice": {"source": 0, "start_index": 0, "end_index": 0},
                    "panels": [{"source": 0, "start": 0}],
                    "caption": "开场实拍讲解",
                    "line": "lower",
                    "evidence": "句0",
                },
                {
                    "voice": {"source": 0, "start_index": 1, "end_index": 1},
                    "panels": [{"source": 0, "start": 2000}],
                    "caption": "面料垂感细节",
                    "line": "lower",
                    "evidence": "句1",
                },
            ],
            "cover": {"shot": {"source": 0, "start": 200}, "title": "修身外套", "line": "lower"},
            "changes": "首版",
            "alternatives": [],
        }

    scenario = {"mode": "repeat_same"}
    create_calls = []

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            resp = {"sentences": [
                {"text": "开场实拍讲解", "begin_time": 0, "end_time": 1500},
                {"text": "面料垂感细节", "begin_time": 2000, "end_time": 3500},
            ]}
        else:
            sys_msg = args[2]["messages"][0]["content"]
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [500]}
            else:
                create_calls.append(len(create_calls) + 1)
                n = len(create_calls)
                if scenario["mode"] == "repeat_same":
                    result = {"works": [bad_cut_with_adjacent_mute("重复")], "question": ""}
                elif scenario["mode"] == "distinct_bad":
                    result = {"works": [bad_cut_with_adjacent_mute(f"变体{n}", start_offset=n * 100)], "question": ""}
                else:
                    result = {"works": [good_cut(), bad_cut_with_adjacent_mute(f"多作{n}", start_offset=n * 100, voice_idx=1)], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # A. Identical repeated bad candidate stops early (<= 2 calls), saves 0 versions, reports exact scenes.
    r_rep = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "instructions": "重复候选测试",
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    assert worker.run_once()
    j_rep = store.job(r_rep.json()["id"])
    assert j_rep["state"] == "failed"
    assert len(create_calls) == 2
    assert "2–3" in (j_rep["error"] or "")
    sid_rep = r_rep.json()["payload"]["request"]["session"]
    assert client.get(f"/api/v1/finecut/{sid_rep}").json()["versions"] == []

    # B. Distinct bad candidates exhaust shared budget at 3 calls total (1 initial + 2 corrections, NOT 6!).
    create_calls.clear()
    scenario["mode"] = "distinct_bad"
    r_dist = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "instructions": "不同变体耗尽上限测试",
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    assert worker.run_once()
    j_dist = store.job(r_dist.json()["id"])
    assert j_dist["state"] == "failed"
    assert len(create_calls) == 3
    assert "2–3" in (j_dist["error"] or "")
    sid_dist = r_dist.json()["payload"]["request"]["session"]
    assert client.get(f"/api/v1/finecut/{sid_dist}").json()["versions"] == []

    # C. Multi-work (count=2): work 1 succeeds & is preserved while work 2 fails with exact scene reason.
    create_calls.clear()
    scenario["mode"] = "multi_partial"
    r_multi = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "instructions": "双作品部分成功测试",
        "count": 2,
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    assert worker.run_once()
    j_multi = store.job(r_multi.json()["id"])
    assert j_multi["state"] == "failed"
    assert len(create_calls) == 3
    sid_multi = r_multi.json()["payload"]["request"]["session"]
    detail = client.get(f"/api/v1/finecut/{sid_multi}").json()
    assert len(detail["versions"]) == 1
    assert detail["versions"][0]["approved"] is True
    assert client.post(f"/api/v1/finecut/{detail['versions'][0]['id']}/handoff").status_code == 200
    assert any("2–3" in issue for issue in detail["jobs"][0]["history"]["issues"])


# ---------------------------------------------------------------------------
# Issue 5: Batch subtitle & publish copy tools are atomic on failure
# ---------------------------------------------------------------------------

def test_issue5_batch_subtitle_and_copy_tools_are_atomic_on_failure(tmp_path):
    cut = Cut(
        angle="版型实拍",
        title="原作品标题",
        publish_title="原发布标题",
        publish_body="原正文内容",
        hashtags=["#原话题"],
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=0),
                duration=1500,
                panels=[Shot(source=0, start=0)],
                caption="原第1镜字幕",
                line="lower",
                evidence="句0",
            ),
            Scene(
                voice=Shot(source=0, start=2000),
                duration=1500,
                panels=[Shot(source=0, start=2000)],
                caption="原第2镜字幕",
                line="lower",
                evidence="句1",
            ),
        ],
        cover=Cover(shot=Shot(source=0, start=0), title="原封面", line="lower"),
        changes="首版",
        alternatives=[],
    )

    class _StubProd:
        def __init__(self):
            self.root = tmp_path
            self.settings = type("S", (), {"data_dir": tmp_path})()
            self.allowed = {0: Source(id="a1", start=0, end=5000)}
            self.active_skills = []
            self.lines = {}

    draft = fc_tools.DraftSession(cut=cut.model_copy(deep=True))
    registry = fc_tools.build_production_registry(_StubProd(), draft)
    snapshot_before = draft.cut.model_dump()

    # Batch edit scene 1 (valid) + scene 10 (out-of-range) -> must fail atomically!
    with pytest.raises(ValueError, match="超出范围"):
        registry.dispatch("edit_scene_subtitles", {
            "edits": [
                {"scene_index": 1, "caption": "不应残留的新字幕"},
                {"scene_index": 10, "caption": "越界分镜"},
            ],
        })
    assert draft.cut.model_dump() == snapshot_before
    assert draft.scenes_changed is False

    # Batch edit scene 1 (valid) + scene 2 (forbidden control/shell char in caption) -> must fail atomically!
    with pytest.raises(ValueError):
        registry.dispatch("edit_scene_subtitles", {
            "edits": [
                {"scene_index": 1, "caption": "再次不应残留"},
                {"scene_index": 2, "caption": "bad:caption'quote"},
            ],
        })
    assert draft.cut.model_dump() == snapshot_before
    assert draft.scenes_changed is False

    # Subsequent valid publish-copy edit commits ONLY copy change with zero leaked subtitle changes.
    res = registry.dispatch("update_publish_copy", {"publish_title": "干净新发布标题"})
    assert res["ok"] is True
    assert draft.copy_changed is True
    assert draft.scenes_changed is False
    assert draft.cut.scenes[0].caption == "原第1镜字幕"
    assert draft.cut.publish_title == "干净新发布标题"


# ---------------------------------------------------------------------------
# Issue 6: Multi-round library keep chains & explicit music override in agent
# ---------------------------------------------------------------------------

def test_issue6_music_library_keep_chains_and_explicit_music_override_in_agent(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "music_src.mp4", b"video-music-src")
    render_log = []
    _patch_mock_media(monkeypatch, render_log=render_log)

    bgm_dir = tmp_path / "bgm_lib"
    bgm_dir.mkdir()
    bgm_file = bgm_dir / "warm.wav"
    bgm_file.write_bytes(b"RIFFMOCKWAV")
    track_id = "lib_warm_01"

    resolve_calls = []

    def fake_resolve_library(music_dir, tid, ffmpeg, ffprobe):
        resolve_calls.append((str(music_dir), str(tid)))
        if tid == track_id and Path(music_dir).resolve() == bgm_dir.resolve():
            return {"id": track_id, "name": "warm.wav", "path": str(bgm_file)}
        return None

    monkeypatch.setattr(fc_resources, "resolve_library_track", fake_resolve_library)

    agent_action = {"kind": "copy_only"}

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            resp = {"sentences": [{"text": "实拍外套展示", "begin_time": 0, "end_time": 1500}]}
        else:
            sys_msg, user_msg = args[2]["messages"][0]["content"], args[2]["messages"][1]["content"]
            ctx_data = json.loads(user_msg[0]["text"])
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [400]}
            elif "独立封面设计师" in sys_msg[:30]:
                cover = dict(ctx_data["current_cover"])
                cover["title"] = "曲库作品新封面"
                cover["headline"] = "曲库作品新封面"
                result = {"cover": cover, "changes": "改封面", "alternatives": [], "question": ""}
            elif "智能精剪总控 Agent" in sys_msg:
                msgs = args[2]["messages"]
                has_tool_reply = any(m.get("role") == "tool" for m in msgs)
                if not has_tool_reply:
                    if agent_action["kind"] == "copy_only":
                        tc = {
                            "id": "tc_copy",
                            "type": "function",
                            "function": {
                                "name": "update_publish_copy",
                                "arguments": json.dumps({"publish_title": "优雅显瘦外套实拍"}, ensure_ascii=False),
                            },
                        }
                    else:
                        tc = {
                            "id": "tc_sub",
                            "type": "function",
                            "function": {
                                "name": "edit_scene_subtitles",
                                "arguments": json.dumps({
                                    "edits": [{"scene_index": 1, "caption": "实拍外套展示，利落版型"}],
                                }, ensure_ascii=False),
                            },
                        }
                    resp = {"choices": [{"finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": "", "tool_calls": [tc],
                    }}]}
                    store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
                    return resp
                result = {"changes": "已完成修改", "alternatives": [], "question": ""}
            else:
                work = planned_example(0, 0)
                work["scenes"][0]["caption"] = "实拍外套展示"
                work["music"] = "library" if ctx_data["music"] == "library" else "pulse"
                result = {"works": [work], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # 1. Create v1 with local music library.
    r1 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "music": "library",
        "music_dir": str(bgm_dir),
        "track": track_id,
        "authorized": True,
    })
    assert r1.status_code == 202, r1.text
    assert worker.run_once()
    sid = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v1["cut"]["music"] == "library"

    # 2. Cover revision on library-music work: NO KeyError, skips track read, reuses video_hash!
    resolve_calls.clear()
    render_log.clear()
    r2 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v1["id"],
        "target": "cover",
        "music": "keep",
        "track": track_id,
        "music_dir": str(bgm_dir),
        "instructions": "换个封面标题",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r2.status_code == 202, r2.text
    assert worker.run_once()
    j2 = store.job(r2.json()["id"])
    assert j2["state"] == "succeeded", j2["error"]
    v2 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v2["cut"]["music"] == "library"
    assert v2["video_hash"] == v1["video_hash"]
    assert v2["cover_hash"] != v1["cover_hash"]
    assert resolve_calls == []  # skipped unnecessary library scan when reusing video!

    # 3. Round 3 (2nd consecutive keep!): agent copy-only edit on v2 reuses BOTH video & cover with 0 re-render!
    resolve_calls.clear()
    render_log.clear()
    agent_action["kind"] = "copy_only"
    r3 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v2["id"],
        "target": "agent",
        "music": "keep",
        "track": track_id,
        "music_dir": str(bgm_dir),
        "instructions": "只润色发布标题",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r3.status_code == 202, r3.text
    assert worker.run_once()
    j3 = store.job(r3.json()["id"])
    assert j3["state"] == "succeeded", j3["error"]
    v3 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v3["cut"]["music"] == "library"
    assert v3["cut"]["publish_title"] == "优雅显瘦外套实拍"
    assert v3["video_hash"] == v2["video_hash"]
    assert v3["cover_hash"] == v2["cover_hash"]
    assert render_log == []

    # 4. Round 4 (3rd consecutive keep!): agent edits scene subtitle -> re-renders with resolved library track!
    render_log.clear()
    agent_action["kind"] = "subtitle"
    r4 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid,
        "base": v3["id"],
        "target": "agent",
        "music": "keep",
        "instructions": "调整第1镜字幕",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r4.status_code == 202, r4.text
    assert worker.run_once()
    j4 = store.job(r4.json()["id"])
    assert j4["state"] == "succeeded", j4["error"]
    assert any(entry[0] == "render" and entry[1] == "library" and entry[2] == str(bgm_file) for entry in render_log)

    # 5. Compound edit: base has pulse music; user picks music="none" + asks to rewrite title;
    #    mock Agent ONLY edits copy -> explicit music="none" MUST win and re-render video!
    r_pulse = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "music": "pulse",
        "authorized": True,
    })
    assert worker.run_once()
    sid_p = r_pulse.json()["payload"]["request"]["session"]
    v_pulse = client.get(f"/api/v1/finecut/{sid_p}").json()["versions"][-1]
    assert v_pulse["cut"]["music"] == "pulse"

    agent_action["kind"] = "copy_only"
    render_log.clear()
    r_compound = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "session": sid_p,
        "base": v_pulse["id"],
        "target": "agent",
        "music": "none",
        "instructions": "改一下发布标题，同时不要配乐",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert r_compound.status_code == 202, r_compound.text
    assert worker.run_once()
    j_comp = store.job(r_compound.json()["id"])
    assert j_comp["state"] == "succeeded", j_comp["error"]
    v_comp = client.get(f"/api/v1/finecut/{sid_p}").json()["versions"][-1]
    assert v_comp["cut"]["music"] == "none"
    assert v_comp["cut"]["publish_title"] == "优雅显瘦外套实拍"
    assert v_comp["video_hash"] != v_pulse["video_hash"]
    assert any(entry[0] == "render" and entry[1] == "none" for entry in render_log)


# ---------------------------------------------------------------------------
# Issue 7: Pause/resume and export both enforce verify_pair() integrity
# ---------------------------------------------------------------------------

def test_issue7_resume_rebuilds_damaged_artifact_and_export_rejects_tampered_cover(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "resume_src.mp4", b"video-resume-src")
    render_log = []
    _patch_mock_media(monkeypatch, render_log=render_log)

    cloud_calls = []

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        cloud_calls.append(kind)
        if kind == "asr":
            resp = {"sentences": [
                {"text": "第一句讲解", "begin_time": 0, "end_time": 1500},
                {"text": "第二句讲解", "begin_time": 2000, "end_time": 3500},
            ]}
        else:
            sys_msg = args[2]["messages"][0]["content"]
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [500]}
            else:
                w1 = planned_example(0, 0)
                w1["scenes"][0]["caption"] = "第一句讲解"
                w2 = planned_example(2000, 1)
                w2["scenes"][0]["caption"] = "第二句讲解"
                result = {"works": [w1, w2], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # Pause right after work 0 finishes (before work 1 starts).
    orig_make = fc_service.Production.make
    pause_once = {"armed": True}

    def pausing_make(self, idx, cut, previous, track, *, replace_version=None):
        ver = orig_make(self, idx, cut, previous, track, replace_version=replace_version)
        if idx == 0 and pause_once["armed"]:
            pause_once["armed"] = False
            store.control(self.job, "pause")
        return ver

    monkeypatch.setattr(fc_service.Production, "make", pausing_make)

    r = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "count": 2,
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    assert r.status_code == 202
    job_id = r.json()["id"]
    sid = r.json()["payload"]["request"]["session"]
    assert worker.run_once()
    assert store.job(job_id)["state"] == "paused"

    # Work 0 was committed before pause; now remove work 0's cover on disk!
    v0_before = client.get(f"/api/v1/finecut/{sid}").json()["versions"][0]
    Path(v0_before["cover"]).unlink()
    assert client.get(f"/api/v1/finecut/{v0_before['id']}/cover").status_code == 410

    # Resume -> MUST detect missing cover via verify_pair(), rebuild work 0's cover (0 extra cloud calls!),
    # finish work 1, and succeed with valid cover preview.
    calls_before_resume = len(cloud_calls)
    render_log.clear()
    store.control(job_id, "resume")
    assert worker.run_once()
    assert store.job(job_id)["state"] == "succeeded"
    assert len(cloud_calls) == calls_before_resume  # 0 new cloud calls!
    vers = client.get(f"/api/v1/finecut/{sid}").json()["versions"]
    assert len(vers) == 2
    v0_after = next(v for v in vers if v["id"] == v0_before["id"])
    assert v0_after["video_hash"] == v0_before["video_hash"]  # intact video reused!
    assert client.get(f"/api/v1/finecut/{v0_after['id']}/cover").status_code == 200
    assert client.post(f"/api/v1/finecut/{v0_after['id']}/handoff").status_code == 200

    # Now tamper with work 1's cover bytes on disk -> handoff 422, export 422 (new export dir NOT created!), preview 410!
    v1 = next(v for v in vers if v["id"] != v0_before["id"])
    Path(v1["cover"]).write_bytes(b"TAMPERED-COVER-BYTES")
    export_dir = tmp_path / "exports_check_never_created"
    assert not export_dir.exists()
    assert client.post(f"/api/v1/finecut/{v1['id']}/handoff").status_code == 422
    exp_resp = client.post(f"/api/v1/finecut/{v1['id']}/export", json={"directory": str(export_dir), "open_folder": False})
    assert exp_resp.status_code == 422
    assert not export_dir.exists()
    assert client.get(f"/api/v1/finecut/{v1['id']}/cover").status_code == 410


# ---------------------------------------------------------------------------
# Issue 8: Local recheck target="review" & independent manual confirmation
# ---------------------------------------------------------------------------

def test_issue8_local_recheck_review_target_and_independent_manual_confirm(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "recheck_src.mp4", b"video-recheck-src")
    _patch_mock_media(monkeypatch)

    cloud_calls = []

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        cloud_calls.append(kind)
        if kind == "asr":
            resp = {"sentences": [{"text": "实拍讲解", "begin_time": 0, "end_time": 1500}]}
        else:
            sys_msg = args[2]["messages"][0]["content"]
            if "独立审片员" in sys_msg:
                raise AssertionError("target=review must not invoke removed cloud reviewer")
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [500]}
            else:
                work = planned_example(0, 0)
                work["scenes"][0]["caption"] = "实拍讲解"
                result = {"works": [work], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    req_base = {
        "product": "修身外套",
        "facts": "仅确认款式",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    }
    r1 = client.post("/api/v1/finecut", json=req_base)
    assert worker.run_once()
    sid = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][0]
    assert v1["approved"] is True
    assert not v1.get("manual_confirmed")

    # 1. target="review" on valid version succeeds as 0-LLM local recheck (no "封面镜头越界" crash!).
    cloud_calls.clear()
    # Changing facts is still rejected with 422.
    assert client.post("/api/v1/finecut", json={
        **req_base, "session": sid, "base": v1["id"], "target": "review", "facts": "换了商品资料",
    }).status_code == 422

    r_rev = client.post("/api/v1/finecut", json={
        **req_base, "session": sid, "base": v1["id"], "target": "review",
    })
    assert r_rev.status_code == 202, r_rev.text
    assert worker.run_once()
    j_rev = store.job(r_rev.json()["id"])
    assert j_rev["state"] == "succeeded", j_rev["error"]
    assert cloud_calls == []  # 0 cloud calls!
    v2 = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v2["approved"] is True
    assert v2["video_hash"] == v1["video_hash"]
    assert v2["cover_hash"] == v1["cover_hash"]

    # 2. Manual confirmation on an ALREADY-APPROVED version MUST independently record manual_confirmed=True!
    conf_resp = client.post(f"/api/v1/finecut/{v1['id']}/confirm")
    assert conf_resp.status_code == 200, conf_resp.text
    conf_data = conf_resp.json()
    assert conf_data["manual_confirmed"] is True
    assert isinstance(conf_data["manual_confirmed_at"], float)
    assert conf_data["can_handoff"] is True
    persisted = store.get("finecut", v1["id"])
    assert persisted["manual_confirmed"] is True
    assert fc_service.current_evidence(persisted) is True

    # Calling confirm a second time is idempotent and preserves timestamp.
    conf_resp2 = client.post(f"/api/v1/finecut/{v1['id']}/confirm")
    assert conf_resp2.status_code == 200
    assert conf_resp2.json()["manual_confirmed_at"] == conf_data["manual_confirmed_at"]

    # 3. Manual confirmation on an evidence_gap version unlocks handoff while preserving evidence_gap.
    blocked = dict(v2)
    blocked["id"] = "v_blocked_confirm"
    blocked["approved"] = False
    blocked["evidence_gap"] = "含未经核实的活动描述"
    blocked["evidence_stamp"] = fc_service.evidence_stamp(blocked)
    store.put("finecut", blocked)

    assert client.post("/api/v1/finecut/v_blocked_confirm/handoff").status_code == 422
    assert client.post("/api/v1/finecut", json={
        **req_base, "session": sid, "base": "v_blocked_confirm", "target": "review",
    }).status_code == 422
    c_blk = client.post("/api/v1/finecut/v_blocked_confirm/confirm")
    assert c_blk.status_code == 200
    assert c_blk.json()["manual_confirmed"] is True and c_blk.json()["can_handoff"] is True
    assert store.get("finecut", "v_blocked_confirm")["evidence_gap"] == "含未经核实的活动描述"
    assert client.post("/api/v1/finecut/v_blocked_confirm/handoff").status_code == 200


# ---------------------------------------------------------------------------
# Round-2 Regression 1: Finecut settings image_model_ready & auto snapshot
# ---------------------------------------------------------------------------

def test_round2_item1_settings_image_model_ready_and_auto_finecut_snapshot(tmp_path, monkeypatch):
    from app.finecut.routes import prepare_auto_finecut_snapshot

    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch, secrets={
        "provider_api_key:dashscope": "sk-dash",
        "oss_access_key_id": "oss-id",
        "oss_access_key_secret": "oss-secret",
    })
    store = worker.store
    hub = model_hub.ModelHubConfig(
        version=1,
        providers=[
            model_hub.ModelProvider(
                id="local-image",
                name="本机图像服务",
                base_url="http://127.0.0.1:18082/v1",
                models=[model_hub.ProviderModel(id="local-cover-edit", capabilities=["image_edit"])],
            ),
            model_hub.ModelProvider(
                id="dashscope",
                name="百炼",
                protocol="dashscope",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                asr_base_url="https://dashscope.aliyuncs.com",
                models=[
                    model_hub.ProviderModel(id="qwen3.5-flash", capabilities=["text", "vision"]),
                    model_hub.ProviderModel(id="qwen3-asr-flash", capabilities=["asr"]),
                ],
            ),
        ],
        assignments=model_hub.ModelAssignments(
            roughcut=model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3.5-flash"),
            finecut=model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3.5-flash"),
            asr=model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3-asr-flash"),
            cover_image=model_hub.ModelBinding(provider_id="local-image", model_id="local-cover-edit"),
        ),
    )
    model_hub.save_model_hub(store, hub)

    # Local loopback image model (without API key) MUST report image_model_ready=True and its model name.
    res = client.get("/api/v1/finecut/settings")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["image_model_ready"] is True
    assert body["image_model_name"] == "local-cover-edit"

    # prepare_auto_finecut_snapshot must resolve cleanly without NameError.
    snap = prepare_auto_finecut_snapshot(store)
    assert snap["config"]["planner_model"] == "qwen3.5-flash"
    assert snap["config"]["image_model"] == "local-cover-edit"


# ---------------------------------------------------------------------------
# Round-2 Regression 2: Clearing assignments.finecut still pins retries/ack to original provider
# ---------------------------------------------------------------------------

def test_round2_item2_cleared_finecut_assignment_keeps_original_provider_on_ack_and_retry(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch, secrets={
        "provider_api_key:local-proxy": "sk-local-proxy",
        "provider_api_key:dashscope": "sk-dashscope",
        "oss_access_key_id": "oss-id",
        "oss_access_key_secret": "oss-secret",
    })
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "dual_provider.mp4", b"video-dual")

    hub = model_hub.ModelHubConfig(
        version=1,
        providers=[
            model_hub.ModelProvider(
                id="local-proxy",
                name="本机代理",
                base_url="http://127.0.0.1:18090/v1",
                models=[model_hub.ProviderModel(id="gemini-2.5-pro", capabilities=["text", "vision"])],
            ),
            model_hub.ModelProvider(
                id="dashscope",
                name="百炼远端",
                protocol="dashscope",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                asr_base_url="https://dashscope.aliyuncs.com",
                models=[
                    model_hub.ProviderModel(id="qwen3.5-flash", capabilities=["text", "vision"]),
                    model_hub.ProviderModel(id="qwen3-asr-flash", capabilities=["asr"]),
                ],
            ),
        ],
        assignments=model_hub.ModelAssignments(
            roughcut=model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3.5-flash"),
            finecut=model_hub.ModelBinding(provider_id="local-proxy", model_id="gemini-2.5-pro"),
            asr=model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3-asr-flash"),
        ),
    )
    model_hub.save_model_hub(store, hub)

    # Create job with NO temporary provider/model override (uses default finecut = local-proxy).
    created = client.post("/api/v1/finecut", json={
        "product": "羽绒外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert created.status_code == 202, created.text
    job_id = created.json()["id"]
    claimed = store.claim(worker.owner)
    assert claimed["id"] == job_id
    store.remember_blocker(job_id, "finecut-v2:dual-blocker", {"status": "submitting", "started_at": 100})
    store.cache("finecut-v2:dual-blocker", {"status": "submitting", "started_at": 100})
    store.finish(job_id, worker.owner, "failed", error="超时")

    # Clear assignments.finecut = None while keeping local-proxy ENABLED!
    hub_cleared = model_hub.load_model_hub(store)
    hub_cleared.assignments.finecut = None
    model_hub.save_model_hub(store, hub_cleared)

    # Initial creation with assignments.finecut=None STILL allows default fallback to roughcut.
    fresh = client.post("/api/v1/finecut", json={
        "product": "新建默认任务",
        "sources": [{"id": asset["id"], "start": 0, "end": 4000}],
        "authorized": True,
    })
    assert fresh.status_code == 202, fresh.text
    assert fresh.json()["payload"]["config"]["planner_model"] == "qwen3.5-flash"
    assert fresh.json()["payload"]["config"]["llm_api_key_slot"] == "provider_api_key:dashscope"
    store.control(fresh.json()["id"], "cancel")

    # Acknowledge of the existing failed job MUST remain pinned to local-proxy / gemini-2.5-pro!
    acked = client.post(f"/api/v1/finecut/{job_id}/acknowledge?checked=yes")
    assert acked.status_code == 200, acked.text
    acked_cfg = acked.json()["payload"]["config"]
    assert acked_cfg["base_url"] == "http://127.0.0.1:18090/v1"
    assert acked_cfg["planner_model"] == "gemini-2.5-pro"
    assert acked_cfg["llm_api_key_slot"] == "provider_api_key:local-proxy"

    # Plain retry when assignments.finecut is reassigned to dashscope MUST ALSO stay on local-proxy!
    claimed2 = store.claim(worker.owner)
    assert claimed2["id"] == job_id
    store.finish(job_id, worker.owner, "failed", error="普通失败")
    hub_reassigned = model_hub.load_model_hub(store)
    hub_reassigned.assignments.finecut = model_hub.ModelBinding(provider_id="dashscope", model_id="qwen3.5-flash")
    model_hub.save_model_hub(store, hub_reassigned)

    retried = client.post(f"/api/v1/jobs/{job_id}/retry")
    assert retried.status_code == 200, retried.text
    retry_cfg = retried.json()["payload"]["config"]
    assert retry_cfg["base_url"] == "http://127.0.0.1:18090/v1"
    assert retry_cfg["planner_model"] == "gemini-2.5-pro"
    assert retry_cfg["llm_api_key_slot"] == "provider_api_key:local-proxy"

    # Disabling local-proxy rejects both acknowledge & retry with 422 and preserves blocker.
    claimed3 = store.claim(worker.owner)
    assert claimed3["id"] == job_id
    store.remember_blocker(job_id, "finecut-v2:dual-blocker-2", {"status": "submitting", "started_at": 200})
    store.cache("finecut-v2:dual-blocker-2", {"status": "submitting", "started_at": 200})
    store.finish(job_id, worker.owner, "failed", error="超时")
    hub_off = model_hub.load_model_hub(store)
    for p in hub_off.providers:
        if p.id == "local-proxy":
            p.enabled = False
    model_hub.save_model_hub(store, hub_off)

    assert client.post(f"/api/v1/finecut/{job_id}/acknowledge?checked=yes").status_code == 422
    assert store.job(job_id)["state"] == "failed"
    assert store.cached("finecut-v2:dual-blocker-2")["status"] == "submitting"
    assert client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 422
    assert store.job(job_id)["state"] == "failed"


# ---------------------------------------------------------------------------
# Round-2 Regression 4: Legacy v0.32.0 (evidence-v6) isolation, revision & untrusted sources
# ---------------------------------------------------------------------------

def test_round2_item4_legacy_v032_evidence_v6_isolated_and_untrusted_sources(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    a0 = _make_mock_asset(tmp_path, store, "legacy_main.mp4", b"legacy-main-video")
    a1 = _make_mock_asset(tmp_path, store, "legacy_aux.mp4", b"legacy-aux-wrong-video")
    _patch_mock_media(monkeypatch)

    asr_state = {"spoken": "到手只需九十九"}
    inspect_state = {"main_ok": True}
    inspect_calls = []
    asr_calls = []

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            asr_calls.append(asr_state["spoken"])
            resp = {"sentences": [{"text": asr_state["spoken"], "begin_time": 0, "end_time": 1500}]}
        else:
            sys_msg, user_msg = args[2]["messages"][0]["content"], args[2]["messages"][1]["content"]
            ctx_data = json.loads(user_msg[0]["text"])
            if "选材" in sys_msg[:12]:
                idx = ctx_data["source"]
                inspect_calls.append(idx)
                if idx == 0:
                    result = {
                        "same_product": inspect_state["main_ok"],
                        "evidence": "主视频同款实拍" if inspect_state["main_ok"] else "主视频款式存疑",
                        "moments": [400],
                    }
                else:
                    result = {"same_product": False, "evidence": "辅视频是错款连衣裙", "moments": [400]}
            elif "智能精剪总控 Agent" in sys_msg:
                msgs = args[2]["messages"]
                if not any(m.get("role") == "tool" for m in msgs):
                    resp = {"choices": [{"finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": "",
                        "tool_calls": [{
                            "id": "tc_clean_title",
                            "type": "function",
                            "function": {
                                "name": "update_publish_copy",
                                "arguments": json.dumps({"publish_title": "修身外套实拍版型展示"}, ensure_ascii=False),
                            },
                        }],
                    }}]}
                    store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
                    return resp
                result = {"changes": "已清理促销标题", "alternatives": [], "question": ""}
            else:
                work = planned_example(0, 0)
                work["scenes"][0]["caption"] = "修身外套实拍"
                work["publish_title"] = "修身外套实拍"
                result = {"works": [work], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # Seed a genuine v0.32.0 (evidence-v6) version that skipped local evidence checks (approved=True despite promo!).
    sid = "session_v032_legacy"
    req_sources = [
        {"id": a0["id"], "start": 0, "end": 4000},
        {"id": a1["id"], "start": 0, "end": 4000},
    ]
    orig_req = Request(product="修身外套", facts="仅确认款式", session=sid, sources=[Source(**s) for s in req_sources], authorized=True)
    orig_job = store.enqueue("finecut", {
        "asset_id": a0["id"],
        "product_name": "修身外套",
        "config": store.get("config", "cloud")["config"],
        "request": orig_req.model_dump(),
        "names": {a0["id"]: a0["name"], a1["id"]: a1["name"]},
    })
    claimed = store.claim(worker.owner)
    store.finish(claimed["id"], worker.owner, "succeeded", result={"versions": ["ver_v032_promo"]})

    legacy_dir = worker.settings.data_dir / "finecut" / orig_job["id"] / "att1"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    v_file = legacy_dir / "video.mp4"
    c_file = legacy_dir / "cover.jpg"
    v_file.write_bytes(b"\x00\x00\x00\x18ftypmp42LEGACYVIDEO")
    c_file.write_bytes(b"\xff\xd8\xff\xe0LEGACYCOVER")

    legacy_cut = Cut.model_validate({
        "angle": "版型0",
        "title": "上身效果",
        "publish_title": "今晚拍一送一",
        "publish_body": "实拍外套",
        "hashtags": ["#修身外套"],
        "music": "pulse",
        "scenes": [{
            "voice": {"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0},
            "duration": 1500,
            "layout": "single",
            "panels": [{"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0}],
            "caption": "修身外套实拍",
            "line": "lower",
            "evidence": "实拍",
        }],
        "cover": {
            "shot": {"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0},
            "title": "上身效果",
            "line": "upper",
        },
        "changes": "v0.32.0首版",
        "alternatives": [],
    }).model_dump()

    legacy_v6 = {
        "id": "ver_v032_promo",
        "work": "work_v032",
        "session": sid,
        "revision": 1,
        "job": orig_job["id"],
        "asset_id": a0["id"],
        "product": "修身外套",
        "base": "",
        "position": 0,
        "moved": False,
        "duration": 1500,
        "cut": legacy_cut,
        "warnings": [],
        "reviews": [],
        "approved": True,
        "repair_stop_reason": "approved",
        "evidence_gap": "",
        "voice_edges": ["修身外套实拍", "修身外套实拍"],
        "voice_audible": True,
        "speech_units": [],
        "video": str(v_file),
        "cover": str(c_file),
        "video_hash": digest(v_file),
        "cover_hash": digest(c_file),
        # Also include an untrusted verified_sources list claiming aux 1 & manual_same_product=True on this v6 record!
        "verified_sources": [
            {"index": 0, "id": a0["id"], "sha256": a0["sha256"], "start": 0, "end": 4000, "manual_same_product": True},
            {"index": 1, "id": a1["id"], "sha256": a1["sha256"], "start": 0, "end": 4000, "manual_same_product": False},
        ],
    }
    fields = ("cut", "video_hash", "cover_hash", "voice_edges", "voice_audible", "speech_units",
              "reviews", "evidence_gap", "approved")
    legacy_v6["evidence_stamp"] = fc_service.fingerprint(["evidence-v6", *(legacy_v6.get(k) for k in fields)])
    store.commit_result(
        f"finecut-work:{orig_job['id']}:0:evidence-v6",
        legacy_v6,
        [("finecut", legacy_v6), ("finecut_handoff", {"id": "ver_v032_promo"})],
    )

    # 1. Legacy v6 version stays visible, cannot be trusted/handed off/confirmed/reviewed, and shows up in finecut_issues!
    assert fc_service.current_evidence(legacy_v6) is False
    assert fc_service.can_handoff(legacy_v6) is False
    detail = client.get(f"/api/v1/finecut/{sid}").json()
    assert len(detail["versions"]) == 1
    assert detail["versions"][0]["evidence_status"] == "invalid"
    assert detail["versions"][0]["approved"] is False
    assert detail["versions"][0]["repair_stop_reason"] == "local_evidence"
    assert detail["versions"][0]["evidence_gap"]
    assert detail["handed_off"] == []
    assert client.post("/api/v1/finecut/ver_v032_promo/handoff").status_code == 422
    assert client.post("/api/v1/finecut/ver_v032_promo/confirm").status_code == 422
    assert client.post("/api/v1/finecut", json={
        "product": "修身外套", "facts": "仅确认款式", "session": sid, "base": "ver_v032_promo",
        "target": "review", "sources": req_sources, "authorized": True,
    }).status_code == 422
    ov = client.get("/api/v1/publish/overview").json()
    assert ov["videos"] == [] and ov["finecut_issues"][0]["version"] == "ver_v032_promo"

    # 2. Invalid/legacy record's verified_sources and manual_same_product=True MUST NOT be trusted!
    inspect_state["main_ok"] = False
    inspect_calls.clear()
    r_untrusted = client.post("/api/v1/finecut", json={
        "product": "修身外套", "facts": "仅确认款式", "session": sid, "base": "ver_v032_promo",
        "target": "agent", "music": "keep", "instructions": "清理标题",
        "sources": req_sources, "authorized": True,
    })
    assert r_untrusted.status_code == 202
    assert worker.run_once()
    j_untrusted = store.job(r_untrusted.json()["id"])
    assert j_untrusted["state"] == "succeeded"
    assert not j_untrusted["result"].get("versions")
    assert "请核对主视频" in j_untrusted["result"]["question"]
    assert inspect_calls == [0]  # Re-inspected main source instead of trusting legacy manual_same_product=True!

    # 3. Copy-only revision on v0.32.0 version with spoken promo CANNOT launder it (must reload ASR & block)!
    inspect_state["main_ok"] = True
    with store.connection() as conn:
        conn.execute("DELETE FROM cache WHERE key LIKE 'finecut-v2:%'")
    inspect_calls.clear()
    asr_calls.clear()
    r_launder = client.post("/api/v1/finecut", json={
        "product": "修身外套", "facts": "仅确认款式", "session": sid, "base": "ver_v032_promo",
        "target": "agent", "music": "keep", "instructions": "只把标题改成非促销",
        "sources": req_sources, "authorized": True,
    })
    assert worker.run_once()
    assert inspect_calls == [0, 1]  # Re-inspected both sources and excluded aux 1!
    assert len(asr_calls) >= 1      # Reloaded ASR instead of trusting legacy v6!
    v_launder = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v_launder["approved"] is False
    assert "口播" in v_launder["evidence_gap"]
    assert [s["index"] for s in v_launder["verified_sources"]] == [0]
    assert client.post(f"/api/v1/finecut/{v_launder['id']}/handoff").status_code == 422

    # 4. Same-version revision on clean speech upgrades cleanly to evidence-v7 and unlocks handoff!
    asr_state["spoken"] = "修身外套实拍"
    with store.connection() as conn:
        conn.execute("DELETE FROM cache WHERE key LIKE 'qwen-audio-v1:%'")
    r_clean = client.post("/api/v1/finecut", json={
        "product": "修身外套", "facts": "仅确认款式", "session": sid, "base": "ver_v032_promo",
        "target": "agent", "music": "keep", "instructions": "清理标题并复核",
        "sources": req_sources, "authorized": True,
    })
    assert worker.run_once()
    v_clean = client.get(f"/api/v1/finecut/{sid}").json()["versions"][-1]
    assert v_clean["approved"] is True and not v_clean["evidence_gap"]
    assert fc_service.current_evidence(v_clean) is True
    assert client.post(f"/api/v1/finecut/{v_clean['id']}/handoff").status_code == 200


# ---------------------------------------------------------------------------
# Round-2 Regression 5B: Resume rebuild keeps intact cover & never splices mismatched cut/video
# ---------------------------------------------------------------------------

def test_round2_item5_resume_reuses_intact_cover_and_never_splices_mismatched_cut(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "rebuild_sym.mp4", b"video-rebuild-sym")
    render_log = []
    _patch_mock_media(monkeypatch, render_log=render_log)

    cover_backdrop_calls = []
    monkeypatch.setattr(
        fc_service.Production,
        "_prepare_ai_cover_backdrop",
        lambda self, *a, **kw: (cover_backdrop_calls.append(1), None)[1],
    )

    def transport(kind, args, *, store, operation_id, cache_key, **kwargs):
        if kind == "asr":
            resp = {"sentences": [
                {"text": "第一句讲解", "begin_time": 0, "end_time": 1500},
                {"text": "第二句讲解", "begin_time": 2000, "end_time": 3500},
            ]}
        else:
            sys_msg = args[2]["messages"][0]["content"]
            if "选材" in sys_msg[:12]:
                result = {"same_product": True, "evidence": "同款实拍，未见换款", "moments": [500]}
            else:
                w1 = planned_example(0, 0)
                w1["scenes"][0]["caption"] = "第一句讲解"
                w2 = planned_example(2000, 1)
                w2["scenes"][0]["caption"] = "第二句讲解"
                result = {"works": [w1, w2], "question": ""}
            resp = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result, ensure_ascii=False)}}]}
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", transport)

    # Pause after work 0 commits.
    orig_make = fc_service.Production.make
    pause_once = {"armed": True}

    def pausing_make(self, idx, cut, previous, track, *, replace_version=None):
        ver = orig_make(self, idx, cut, previous, track, replace_version=replace_version)
        if idx == 0 and pause_once["armed"]:
            pause_once["armed"] = False
            store.control(self.job, "pause")
        return ver

    monkeypatch.setattr(fc_service.Production, "make", pausing_make)

    r = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "count": 2,
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    job_id = r.json()["id"]
    sid = r.json()["payload"]["request"]["session"]
    assert worker.run_once()
    assert store.job(job_id)["state"] == "paused"

    # Delete ONLY work 0's video (keep cover intact!).
    v0_before = client.get(f"/api/v1/finecut/{sid}").json()["versions"][0]
    Path(v0_before["video"]).unlink()

    render_log.clear()
    cover_backdrop_calls.clear()
    store.control(job_id, "resume")
    assert worker.run_once()
    assert store.job(job_id)["state"] == "succeeded"

    vers = client.get(f"/api/v1/finecut/{sid}").json()["versions"]
    v0_after = next(v for v in vers if v["id"] == v0_before["id"])
    # Intact cover MUST be reused with exact same hash and ZERO cover redraw / AI backdrop calls for work 0!
    assert v0_after["cover_hash"] == v0_before["cover_hash"]
    assert any(entry[0] == "reuse_cover" for entry in render_log)
    # Only work 1 (newly rendered) should have called _prepare_ai_cover_backdrop (1 call, not 2!).
    assert len(cover_backdrop_calls) == 1
    assert client.get(f"/api/v1/finecut/{v0_after['id']}/video").status_code == 200
    assert client.get(f"/api/v1/finecut/{v0_after['id']}/cover").status_code == 200

    # Also verify make() NEVER splices a different cut onto an existing video when replace_version has a different cut!
    r2 = client.post("/api/v1/finecut", json={
        "product": "修身外套",
        "sources": [{"id": asset["id"], "start": 0, "end": 5000}],
        "authorized": True,
    })
    claimed = store.claim(worker.owner)
    ctx = Context(store, claimed, worker.owner)
    prod = fc_service.Production(ctx, worker.settings)
    assert prod.analyze()
    different_cut = Cut.model_validate(v0_after["cut"])
    different_cut.music = "breeze"  # different music than v0_after ("pulse")
    replace_stub = dict(v0_after, job=claimed["id"])
    replace_stub["evidence_stamp"] = fc_service.evidence_stamp(replace_stub)
    render_log.clear()
    rebuilt = prod.make(0, different_cut, [], None, replace_version=replace_stub)
    assert rebuilt["video_hash"] != v0_after["video_hash"]
    assert any(entry[0] == "render" and entry[1] == "breeze" for entry in render_log)


# ---------------------------------------------------------------------------
# Round-3 Regression: Read-only derived evidence_status for legacy, legacy-manual, and valid versions
# ---------------------------------------------------------------------------

def test_round3_evidence_status_derived_readonly_for_legacy_manual_and_valid_versions(tmp_path, monkeypatch):
    worker, client, _ = _setup_mock_env(tmp_path, monkeypatch)
    store = worker.store
    asset = _make_mock_asset(tmp_path, store, "status_src.mp4", b"video-status-src")
    sid = "session_evidence_status"

    req = Request(
        product="修身外套",
        facts="仅确认款式",
        session=sid,
        sources=[Source(id=asset["id"], start=0, end=4000)],
        authorized=True,
    )
    job = store.enqueue("finecut", {
        "asset_id": asset["id"],
        "product_name": "修身外套",
        "config": store.get("config", "cloud")["config"],
        "request": req.model_dump(),
        "names": {asset["id"]: asset["name"]},
    })
    claimed = store.claim(worker.owner)
    store.finish(claimed["id"], worker.owner, "succeeded", result={"versions": []})

    def _make_version(vid: str, rev: int, *, policy: str, approved: bool, gap: str, manual: bool = False):
        out_dir = worker.settings.data_dir / "finecut" / job["id"] / vid
        out_dir.mkdir(parents=True, exist_ok=True)
        v_file = out_dir / "video.mp4"
        c_file = out_dir / "cover.jpg"
        v_file.write_bytes(f"VIDEO-{vid}".encode())
        c_file.write_bytes(f"COVER-{vid}".encode())
        cut_data = Cut.model_validate({
            "angle": "版型0",
            "title": "上身效果",
            "publish_title": "修身外套实拍",
            "publish_body": "实拍外套",
            "hashtags": ["#修身外套"],
            "music": "pulse",
            "scenes": [{
                "voice": {"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0},
                "duration": 1500,
                "layout": "single",
                "panels": [{"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0}],
                "caption": "修身外套实拍",
                "line": "lower",
                "evidence": "实拍",
            }],
            "cover": {
                "shot": {"source": 0, "start": 0, "focus_x": 50, "focus_y": 50, "zoom": 1.0, "push_in": 0.0},
                "title": "上身效果",
                "line": "upper",
            },
            "changes": "首版",
            "alternatives": [],
        }).model_dump()
        ver = {
            "id": vid,
            "work": "work_status",
            "session": sid,
            "revision": rev,
            "job": job["id"],
            "asset_id": asset["id"],
            "product": "修身外套",
            "base": "",
            "position": 0,
            "moved": False,
            "duration": 1500,
            "cut": cut_data,
            "warnings": [],
            "reviews": [],
            "approved": approved,
            "repair_stop_reason": "approved" if approved else "local_evidence",
            "evidence_gap": gap,
            "voice_edges": ["修身外套实拍", "修身外套实拍"],
            "voice_audible": True,
            "speech_units": [],
            "video": str(v_file),
            "cover": str(c_file),
            "video_hash": digest(v_file),
            "cover_hash": digest(c_file),
        }
        if manual:
            ver["manual_confirmed"] = True
            ver["manual_confirmed_at"] = 1700000123.0
        if policy == fc_service.EVIDENCE_POLICY:
            ver["evidence_stamp"] = fc_service.evidence_stamp(ver)
        else:
            fields = ("cut", "video_hash", "cover_hash", "voice_edges", "voice_audible", "speech_units",
                      "reviews", "evidence_gap", "approved")
            payload = [policy, *(ver.get(k) for k in fields)]
            if manual:
                payload.extend(["manual_confirmed", True, ver["manual_confirmed_at"]])
            ver["evidence_stamp"] = fc_service.fingerprint(payload)
        return ver

    v_legacy = _make_version("ver_legacy_plain", 1, policy="evidence-v6", approved=True, gap="", manual=False)
    v_legacy_manual = _make_version("ver_legacy_manual", 2, policy="evidence-v6", approved=False, gap="旧版缺口", manual=True)
    v_valid_need = _make_version("ver_valid_need", 3, policy=fc_service.EVIDENCE_POLICY, approved=False, gap="含未经核实的价格或优惠", manual=False)
    v_valid_ok = _make_version("ver_valid_ok", 4, policy=fc_service.EVIDENCE_POLICY, approved=True, gap="", manual=False)

    legacy_plain_raw = json.dumps(v_legacy, ensure_ascii=False, sort_keys=True)
    legacy_manual_raw = json.dumps(v_legacy_manual, ensure_ascii=False, sort_keys=True)

    with store.connection() as conn:
        for idx, v in enumerate((v_legacy, v_legacy_manual, v_valid_need, v_valid_ok)):
            conn.execute(
                "INSERT INTO objects VALUES('finecut',?,1,?,?)",
                (v["id"], json.dumps(v, ensure_ascii=False), 1000.0 + idx),
            )
        # Seed a stale handoff row for the legacy manually-confirmed version to ensure it is NOT reported as handed_off.
        conn.execute(
            "INSERT INTO objects VALUES('finecut_handoff',?,1,?,?)",
            (v_legacy_manual["id"], json.dumps({"id": v_legacy_manual["id"]}), 1010.0),
        )

    detail = client.get(f"/api/v1/finecut/{sid}").json()
    by_id = {v["id"]: v for v in detail["versions"]}
    assert by_id["ver_legacy_plain"]["evidence_status"] == "invalid"
    assert by_id["ver_legacy_manual"]["evidence_status"] == "invalid"
    assert by_id["ver_valid_need"]["evidence_status"] == "needs_confirmation"
    assert by_id["ver_valid_ok"]["evidence_status"] == "approved"
    assert detail["handed_off"] == []

    # Stored legacy records must remain completely untouched in SQLite (read-only derivation).
    assert json.dumps(store.get("finecut", "ver_legacy_plain"), ensure_ascii=False, sort_keys=True) == legacy_plain_raw
    assert json.dumps(store.get("finecut", "ver_legacy_manual"), ensure_ascii=False, sort_keys=True) == legacy_manual_raw
    assert "evidence_status" not in store.get("finecut", "ver_valid_need")
    assert "evidence_status" not in store.get("finecut", "ver_valid_ok")

    # Both legacy variants reject confirm & handoff with 422, while keeping preview & intact export working.
    export_dir = tmp_path / "legacy_exports"
    for legacy_id in ("ver_legacy_plain", "ver_legacy_manual"):
        assert client.post(f"/api/v1/finecut/{legacy_id}/confirm").status_code == 422
        assert client.post(f"/api/v1/finecut/{legacy_id}/handoff").status_code == 422
        assert client.get(f"/api/v1/finecut/{legacy_id}/video").status_code == 200
        assert client.get(f"/api/v1/finecut/{legacy_id}/cover").status_code == 200
        exp = client.post(
            f"/api/v1/finecut/{legacy_id}/export",
            json={"directory": str(export_dir), "title": f"exp_{legacy_id}", "open_folder": False},
        )
        assert exp.status_code == 200, exp.text
        assert Path(exp.json()["video"]).is_file() and Path(exp.json()["cover"]).is_file()

    # Valid needs_confirmation version: handoff blocked -> confirm upgrades to manual_confirmed -> handoff succeeds.
    assert client.post("/api/v1/finecut/ver_valid_need/handoff").status_code == 422
    conf = client.post("/api/v1/finecut/ver_valid_need/confirm")
    assert conf.status_code == 200, conf.text
    assert conf.json()["manual_confirmed"] is True
    assert conf.json()["can_handoff"] is True
    assert conf.json()["evidence_status"] == "manual_confirmed"
    assert "evidence_status" not in store.get("finecut", "ver_valid_need")

    detail_after_confirm = client.get(f"/api/v1/finecut/{sid}").json()
    by_id_after = {v["id"]: v for v in detail_after_confirm["versions"]}
    assert by_id_after["ver_valid_need"]["evidence_status"] == "manual_confirmed"
    assert client.post("/api/v1/finecut/ver_valid_need/handoff").status_code == 200
    assert client.post("/api/v1/finecut/ver_valid_ok/handoff").status_code == 200

    detail_after_handoff = client.get(f"/api/v1/finecut/{sid}").json()
    assert set(detail_after_handoff["handed_off"]) == {"ver_valid_need", "ver_valid_ok"}
