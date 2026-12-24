"""Production safety regressions. Only mock transport, never use real credentials."""
import base64
import hashlib
import json
import os
from pathlib import Path
import wave

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.finecut.media import Renderer
from app.finecut.protocol import Review, Shot
from app.media.processing import import_asset
from test_finecut import fake_network, isolate, seed, planned_example


@pytest.mark.parametrize("claim", [
    "手持比裙就是换装，建议强调已穿上半裙",
    "贴片写B1或3码，请将主播二码改成三码",
    "直播领券优惠时效未核实",
    "无法听到原声，按字幕推测",
])
@pytest.mark.parametrize("verdict", ["通过", "返修"])
def test_conflicting_advice_is_not_actionable(claim, verdict):
    review = Review(verdict=verdict, can_inspect_audio=True, can_inspect_video=True,
                    summary=claim, findings=[dict(where="开场", level="必须修复" if verdict=="返修" else "建议优化",
                                                observation=claim, remedy="照此修改")])
    assert review.verdict == "待确认" and not review.approved()


@pytest.mark.parametrize("evidence, conflict", [
    ("款式前后一致，未见换款。后半段可以做封面。", False),
    ("全程未发现明显换款迹象", False),
    ("无换款，未见错款。", False),
    ("未见换款，但片尾出现疑似换款。", True),
    ("未见换款。后段是不同款。", True),
    ("无法确认同款，未见换款。", True),
    ("不能说未见换款", True),
    ("未见换款前的画面", True),
    ("没有换款证据，款式存疑", True),
    ("换款后未见错款", True),
])
def test_inspection_conflict(evidence, conflict):
    from app.finecut.scope import inspection_conflict
    assert inspection_conflict(evidence) is conflict


def test_local_scope_moves_with_transcript():
    from app.finecut.scope import boundary
    for offset in (0, 13572):
        assert boundary([(offset+6000, offset+7000, "下一款开始")]) == offset+6000


def test_extract_schema_json_repairs_unescaped_inner_quotes():
    from app.finecut.agent import _extract_schema_json
    from app.finecut.protocol import Inspection

    raw = (
        '{"same_product":true,"evidence":"直播间主播实穿两色羽绒服，与商品名"轻羽小蛮腰修身显瘦羽绒服"品类一致。'
        '右侧固定贴片含"紫紫163/130斤B1/Z码"模特信息；右上角"点我抢券"促销贴片全程固定。",'
        '"moments":[12498,362469,462461,612448,762436,1162403]}'
    )
    parsed = _extract_schema_json(raw, Inspection)
    assert parsed.same_product is True
    assert '"轻羽小蛮腰修身显瘦羽绒服"' in parsed.evidence
    assert '"点我抢券"' in parsed.evidence
    assert parsed.moments == [12498, 362469, 462461, 612448, 762436, 1162403]

    # Quote immediately before closing quote/comma/brace and raw newline inside string
    edge = '{"same_product":true,"evidence":"主打"显瘦"\n无遮挡"","moments":[1000]}'
    parsed_edge = _extract_schema_json(edge, Inspection)
    assert parsed_edge.same_product is True
    assert '"显瘦"' in parsed_edge.evidence and parsed_edge.moments == [1000]

    # Truly invalid non-JSON text is still rejected
    with pytest.raises(ValueError, match="未找到唯一 JSON 对象"):
        _extract_schema_json("我无法查看图片，请重试。", Inspection)


def test_transcript_switch_cue_is_non_blocking(tmp_path, monkeypatch):
    # Finecut v2 removes both the pre-cut checkbox gate and text-regex hard blocking:
    # /finecut/scope still returns an advisory boundary hint, while POST /finecut and worker
    # execution proceed directly without blocking on transcript keywords.
    isolate(monkeypatch)
    worker = seed(Settings(tmp_path))
    assets = worker.store.list("asset")
    monkeypatch.setattr(providers, "interruptible_network_call", fake_network)
    with TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"}) as client:
        sources = [dict(id=a["id"], end=4000, confirmed=False) for a in assets]
        posted = client.post("/api/v1/finecut", json=dict(product="外套", authorized=True, sources=sources))
        assert posted.status_code == 202, posted.text

        worker.store.put("transcript", dict(
            id="tr_switch",
            segment=dict(source_asset_id=assets[0]["id"], start_us=2500_000, end_us=3200_000,
                         text="接下来看下一款外套", timing="sentence"),
        ))
        scoped = client.post("/api/v1/finecut/scope", json=dict(id=assets[0]["id"], start=0, end=4000))
        assert scoped.status_code == 200
        assert scoped.json() == {"boundary": 2500, "has_speech": True}

        allowed = client.post("/api/v1/finecut", json=dict(product="外套", authorized=True, sources=[sources[0]]))
        assert allowed.status_code == 202, allowed.text
        # Run worker through queued jobs; the job with switch-keyword transcript must succeed without regex pause/error.
        while worker.run_once():
            pass
        job = worker.store.job(allowed.json()["id"])
        assert job["state"] == "succeeded", job.get("error")
        history = worker.store.cached("finecut-progress:" + job["id"]) or {}
        assert not history.get("question")


def test_review_error_and_explicit_recheck(tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker = seed(Settings(tmp_path))
    store = worker.store
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token":"local"})
    path = "/api/v1/finecut"
    source = dict(id=store.list("asset")[0]["id"], end=4000, confirmed=True)
    req = dict(product="外套", sources=[source], authorized=True)
    requests = []

    def intercept(kind, args, **kwargs):
        requests.append(kind)
        if kind == "planner" and "独立审片员" in args[2]["messages"][0]["content"]:
            if args[2]["model"] in ("fixture", "conflict"):
                reply = {"choices": []}
                if args[2]["model"] == "conflict":
                    result = dict(verdict="通过", summary="建议加上试穿三号", can_inspect_video=True,
                                  can_inspect_audio=True, findings=[], heard_opening="实拍", heard_ending="实拍")
                    reply = dict(choices=[dict(message=dict(content=json.dumps(result)))])
                store.complete_cloud_operation(kwargs["operation_id"], kwargs["cache_key"],
                                               dict(status="response_received", response=reply))
                return reply
        return fake_network(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    response = client.post(path, json=req).json()
    sid = response["payload"]["request"]["session"]
    assert worker.run_once()
    first, = client.get(path+"/"+sid).json()["versions"]
    assert first["repair_stop_reason"] == "review_error"
    assert client.get(path).json()[0]["has_question"]
    assert first["reviews"][0]["verdict"] == "待确认" and not first["approved"]
    assert client.post(path+"/"+first["id"]+"/handoff").status_code == 422
    requests.clear()
    req.update(session=sid, base=first["id"], target="review", review_model_id="second")
    assert client.post(path, json=req).status_code == 202
    assert worker.run_once()
    _, second = client.get(path+"/"+sid).json()["versions"]
    assert requests == ["planner"] and second["approved"]
    for field in ("video_hash", "cover_hash"):
        assert second[field] == first[field]
    requests.clear()
    req.update(base=second["id"], review_model_id="conflict")
    assert client.post(path, json=dict(req, facts="试穿三号")).status_code == 422
    assert not requests
    assert client.post(path, json=req).status_code == 202
    assert worker.run_once()
    held = client.get(path+"/"+sid).json()["versions"][-1]
    assert requests == ["planner"] and not held["approved"] and held["evidence_gap"]
    assert client.post(path+"/"+held["id"]+"/handoff").status_code == 422
    assert client.post(path, json=dict(req, base=held["id"])).status_code == 422


def test_claim_of_listening_needs_matching_quotes():
    from app.finecut.service import Production
    result = Review(verdict="通过", summary="音画已检查", findings=[], can_inspect_audio=True,
                    can_inspect_video=True)
    assert not Production.heard_matches(result, ["首句", "尾句"])
    result.heard_opening, result.heard_ending = "首句", "错句"
    assert not Production.heard_matches(result, ["首句", "尾句"])
    result.heard_ending = "尾句"
    assert Production.heard_matches(result, ["首句", "尾句"])


@pytest.mark.parametrize("number,folder,start,end,forbidden", [
    ("06", "auto06-r1", 0, 371585, "给你找一下"),
    ("07", "full07-r1", 34, 883685, "一个是我们的紫色"),
])
def test_real_local_boundary(number, folder, start, end, forbidden, tmp_path, monkeypatch):
    """Read-only recording replay. Capture OSS WAV and HTTP input before transport."""
    root = os.environ.get("DOUYINCUT_FINECUT_FIXTURES")
    if not root:
        pytest.skip("set DOUYINCUT_FINECUT_FIXTURES to local commerce-finecut directory")
    root = Path(root)
    manifest = json.loads((root/"examples/manifest.json").read_text("utf-8-sig"))
    parent = Path(manifest["10"]["original"]).parent
    video, = parent.glob(f"商品片段_{number}_*.mp4")
    lines = json.loads((root/folder/"speech.json").read_text("utf8"))
    worker = seed(Settings(tmp_path))
    store = worker.store
    asset = import_asset(video, worker.settings)
    store.put("asset", asset.model_dump())
    store.cache(f"qwen-audio-v1:{asset.sha256}:other:other:0:{asset.duration_us}", dict(
        status="succeeded", segments=[dict(start_us=a*1000, end_us=b*1000, text=t, timing="sentence")
                                     for a,b,t in lines]))
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token":"local"})
    path = "/api/v1/finecut"
    src = dict(id=asset.id, start=start, end=asset.duration_us//1000, confirmed=True)
    req = dict(product="单款实拍", authorized=True, sources=[src], review_model_id="review-only")
    calls, audio, frames = [], [], []
    monkeypatch.setattr(providers, "read_secret", lambda name: "fake-"+name)
    hashes, reviewed = {}, {}
    # Decode an excluded frame in a separate, local test cache for byte comparison.
    outside = Renderer(worker.settings, {0: asset}, lambda: None, tmp_path/"negative")
    negative = outside.frame(Shot(source=0, start=943477 if number == "07" else end+60000)).read_bytes()
    render_frame = Renderer.frame

    def capture_frame(renderer, shot, cover=None):
        assert start <= shot.start < end
        path = render_frame(renderer, shot, cover)
        if not cover:
            hashes[shot.start] = hashlib.sha256(path.read_bytes()).hexdigest()
        return path

    monkeypatch.setattr(Renderer, "frame", capture_frame)

    def intercept(kind, args, *, store, operation_id, cache_key, **kwargs):
        calls.append(kind)
        if kind == "upload":
            wav, _, oid, key, secret = args
            assert key == "fake-oss_access_key_id" and secret == "fake-oss_access_key_secret"
            a, b = map(int, oid.split("-")[-2:])
            assert start*1000 <= a < b <= end*1000
            with wave.open(str(wav), "rb") as data:
                assert 0 < data.getnframes() <= (b-a)*data.getframerate()//1000000
            audio.append((a//1000,b//1000))
            store.complete_cloud_operation(operation_id)
            return "https://test.invalid/audio"
        body = json.loads(json.dumps(args[2]).encode())
        assert forbidden not in str(body) and "943477" not in str(body)
        if kind == "asr":
            assert args[3] == "fake-asr_api_key" and "https://test.invalid/audio" in str(body)
            a,b = audio[-1]
            reply = dict(sentences=[dict(text=t, begin_time=l-a, end_time=r-a)
                                    for l,r,t in lines if a <= l < r <= b])
        else:
            assert args[3] == "fake-llm_api_key"
            system, user = body["messages"]
            parts = user["content"]
            ctx = json.loads(parts[0]["text"])
            for label, item in zip(parts[1::2], parts[2::2]):
                raw = base64.b64decode(item[item["type"]]["url"].split(",")[1])
                assert raw != negative
                if label["text"].startswith("source="):
                    stamp = int(label["text"].split()[1][:-2])
                    assert start <= stamp < end
                    assert raw.startswith(b"\xff\xd8")
                    assert hashlib.sha256(raw).hexdigest() == hashes[stamp]
                    frames.append(stamp)
                elif item["type"] == "video_url":
                    assert raw[4:8] == b"ftyp"
                    reviewed["video_hash"] = hashlib.sha256(raw).hexdigest()
                else:
                    assert raw.startswith(b"\xff\xd8")
                    reviewed["cover_hash"] = hashlib.sha256(raw).hexdigest()
            if "选材" in system["content"][:12]:
                assert ctx["range"] == dict(start=start, end=end)
                result = dict(same_product=True, evidence="本款", moments=[start+2000, end+50000])
            elif "独立审片员" in system["content"]:
                assert body["model"] == "review-only"
                assert set(ctx) == {"product","facts","requirements"} and len(parts) == 5
                result = dict(verdict="返修", summary="贴片三码覆盖二码", can_inspect_audio=True,
                              can_inspect_video=True, findings=[dict(level="必须修复", where="开头",
                              observation="手持比裙", remedy="改为换装")])
            else:
                speech = ctx["sources"]["0"]["speech"]
                assert len(speech) > 100 and all(start <= row[1] < row[2] <= end and row[3] == row[2] - row[1] for row in speech)
                result = dict(works=[planned_example(speech[0][1])], question="")
            reply = dict(choices=[dict(message=dict(content=json.dumps(result)))])
        assert store.complete_cloud_operation(operation_id, cache_key, dict(status="response_received", response=reply))
        return reply

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    assert client.post(path+"/scope", json=src).json()["boundary"] == end
    src["end"] = end
    for _ in range(2):
        posted = client.post(path, json=req)
        assert posted.status_code == 202, posted.text
        job = posted.json()
        assert worker.run_once()
        assert store.job(job["id"])["state"] == "succeeded", store.job(job["id"])["error"]
        version, = client.get(path+"/"+job["payload"]["request"]["session"]).json()["versions"]
        assert not version["approved"] and version["reviews"][-1]["verdict"] == "待确认"
        assert all(reviewed[k] == version[k] for k in ("video_hash", "cover_hash"))
        assert calls.count("planner") == 3
    assert calls.count("asr") == calls.count("upload") == (end-start+119999)//120000
    assert audio[0][0] == start and audio[-1][1] == end and max(frames) < end
    assert store.get("config", "cloud")["config"]["planner_model"] == "fixture"
    print(number, len(audio), len(frames), max(frames), calls.count("planner"))
