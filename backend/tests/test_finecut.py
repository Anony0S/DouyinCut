import json
import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.finecut.agent import CREATE, REVIEW, messages
from app.finecut.media import Renderer, lettering, rhythm
from app.finecut.protocol import Cut, Proposal, Request, Review, Source, validate
from app.media.processing import import_asset, run_process
from app.worker import Worker


def example(start=0):
    ref = dict(source=0, start=start, focus=50)
    return dict(angle="版型" + str(start), title="上身效果", music="pulse",
                scenes=[dict(voice=ref, duration=1500, panels=[ref, dict(ref, start=start+300)],
                             caption="实拍画面", line="lower", evidence="前后对照")],
                cover=dict(shot=ref, title="上身效果", line="upper"), changes="拍摄角度", alternatives=[])


def planned_example(start=0, start_index=0, end_index=None):
    ref = dict(source=0, start=start, focus=50)
    voice = dict(source=0, start_index=start_index, end_index=start_index if end_index is None else end_index)
    return dict(angle="版型" + str(start), title="上身效果", music="pulse",
                scenes=[dict(voice=voice, panels=[ref, dict(ref, start=start+300)],
                             caption="实拍画面", line="lower", evidence="前后对照")],
                cover=dict(shot=ref, title="上身效果", line="upper"), changes="拍摄角度", alternatives=[])


def test_ranges_and_isolation(tmp_path):
    req = Request(product="大衣", sources=[Source(confirmed=True, id="a", end=3000)], authorized=True)
    c = Cut.model_validate(example())
    assert validate(c, {0: req.sources[0]}, {0: [[0, 1500, "原话"]]}, req)
    with pytest.raises(ValueError):
        validate(c, {}, {}, req)
    with pytest.raises(ValueError):
        validate(c, {0: req.sources[0]}, {}, req)
    with pytest.raises(ValueError):
        Cut.model_validate(dict(example(), command="arbitrary"))
    with pytest.raises(ValueError):
        Cut.model_validate(dict(example(), cover=dict(example()["cover"], title="x':fontsize=5")))
    c.scenes[0].panels[1].start = 2000
    with pytest.raises(ValueError):
        validate(c, {0: req.sources[0]}, {0: [[0, 1500, "原话"]]}, req)
    a = messages(CREATE, Proposal, {"private": "创作理由"}, [])
    b = messages(REVIEW, Review, {"title": "实拍"}, [])
    assert a[0] != b[0] and "创作理由" not in str(b)
    assert not Review(verdict="通过", summary="重新核对", can_inspect_video=True, can_inspect_audio=True, findings=[dict(
        level="必须修复", where="封面", observation="无依据实测", remedy="改写")]).approved()


def seed(settings):
    worker = Worker(settings)
    store = worker.store
    if not store.list("asset"):
        for i in range(2):
            path = settings.data_dir / f"测试素材{i}.mp4"
            run_process([settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                         f"testsrc2=size=360x640:rate=30:duration={5+i}",
                         "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                         "-shortest", "-c:v", "libx264", "-c:a", "aac", str(path)])
            store.put("asset", import_asset(path, settings).model_dump())
        store.put("config", {"id": "cloud", "config": dict(base_url="https://test.invalid",
                  planner_model="fixture", asr_base_url="https://test.invalid", asr_model="fixture",
                  oss_bucket="test", oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com")})
    return worker


def fake_network(kind, args, *, store, operation_id, cache_key, **kwargs):
    if kind == "asr":
        response = dict(sentences=[dict(text="实拍", begin_time=i, end_time=i+1500) for i in (0, 2000)])
    else:
        system, user = args[2]["messages"]
        data = json.loads(user["content"][0]["text"])
        if "选材" in system["content"][:12]:
            result = dict(same_product=True, evidence="同款试穿", moments=[1200])
        elif "独立封面设计师" in system["content"][:30]:
            cover = dict(data["current_cover"])
            cover["title"] = "新版封面"
            cover["headline"] = "新版封面"
            result = dict(cover=cover, changes="按要求优化封面", alternatives=[], question="")
        elif "独立审片员" in system["content"]:
            assert "repair" not in data and "base" not in data
            assert user["content"][2]["type"] == "video_url"
            result = dict(verdict="通过", summary="实拍可核对", heard_opening="实拍", heard_ending="实拍", findings=[], can_inspect_video=True, can_inspect_audio=True)
        else:
            works = [planned_example(i*2000, i) for i in range(min(data["count"], 2))]
            if data["base"]:
                works[0] = data["base"]
                works[0]["scenes"][0]["line"] = "upper"
                works[0]["cover"]["title"] = "新版封面"
                works[0]["changes"] = "按要求修改"
            result = dict(works=works, question="")
        response = dict(choices=[dict(message=dict(content=json.dumps(result)))])
    assert store.complete_cloud_operation(operation_id, cache_key, {"status": "succeeded", "response": response})
    return response


def isolate(monkeypatch):
    monkeypatch.setattr(providers, "read_secret", lambda name: "test")
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")
    monkeypatch.setattr(providers, "interruptible_network_call", fake_network)


def test_real_worker(tmp_path, monkeypatch):
    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")
    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    isolate(monkeypatch)
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    root = "/api/v1/finecut"
    asset = store.list("asset")[0]
    data = dict(product="外套", sources=[dict(id=asset["id"], confirmed=True, end=4500)], count=2)
    assert client.post(root, json=data).status_code == 422
    data["authorized"] = True

    def make(**changes):
        r = client.post(root, json={**data, **changes})
        assert r.status_code == 202, r.text
        job = r.json()
        store.control(job["id"], "pause")
        assert not worker.run_once()
        store.control(job["id"], "resume")
        assert worker.run_once()
        job = store.job(job["id"])
        assert job["state"] == "succeeded", job["error"]
        data["session"] = job["payload"]["request"]["session"]
        return client.get(root + "/" + data["session"]).json()

    first = make(count=3)
    assert first["jobs"][0]["history"]["question"]
    one, two = first["versions"]
    assert client.get("/api/v1/publish/overview").json()["videos"] == []
    data.update(count=1, base=one["id"], position=500)
    revision = make(target="subtitle", instructions="把字幕放到上面")
    edit = revision["versions"][-1]
    assert edit["revision"] == 2 and edit["work"] == one["work"] != two["work"]
    assert edit["cover_hash"] == one["cover_hash"] and edit["video_hash"] != one["video_hash"]
    assert any(u["cached"] and u["stage"]=="ASR" for u in revision["jobs"][0]["history"]["usage"])
    cover = make(target="cover")["versions"][-1]
    assert cover["video_hash"] == one["video_hash"] and cover["cover_hash"] != one["cover_hash"]
    assert cover["revision"] == 3 and cover["base"] == one["id"]
    rhythm("breeze", tmp_path / "song.wav")
    imported = client.post(root + "/music?licensed=yes", content=(tmp_path/"song.wav").read_bytes())
    track = imported.json()["id"]
    remix = make(target="music", music="import", track=track)["versions"][-1]
    assert remix["video_hash"] != one["video_hash"]
    assert make(target="music", music="none")["versions"][-1]["cut"]["music"] == "none"
    url = root + "/" + one["id"]
    assert client.get(url + "/video", headers={"Range": "bytes=0-99"}).status_code == 206
    assert client.post(url + "/handoff").json()["created"]
    assert not client.post(url + "/handoff").json()["created"]
    videos = client.get("/api/v1/publish/overview").json()["videos"]
    assert len(videos) == 1 and videos[0]["path"] == one["video"] and not videos[0]["matched_draft"]
    assert videos[0]["status"] == "pending" and videos[0]["cover_path"] == one["cover"]
    assert client.post(root, json={**data, "product":"其他商品"}).status_code == 422
    assert client.post(root, json={**data, "sources":[{"id":asset["id"],"end":999999}]}).status_code == 422

    from app.finecut.service import Production
    count = []
    def reject(self, cut, video, cover):
        count.append(1)
        return Review(verdict="返修", summary="不应调用云端审片", heard_opening="实拍", heard_ending="实拍", can_inspect_video=True, can_inspect_audio=True, findings=[])
    monkeypatch.setattr(Production, "review", reject)
    direct = make(target="cover")["versions"][-1]
    assert len(count) == 0 and direct["approved"]
    assert client.post(root + "/" + direct["id"] + "/handoff").status_code == 200
    cancelled = client.post(root, json=data).json()
    assert store.control(cancelled["id"], "cancel")["state"] == "cancelled"
    assert not worker.run_once()
    # Simulate a corrupted version missing file integrity hashes -> handoff must reject.
    with store.connection() as conn:
        conn.execute("""UPDATE objects SET body=json_remove(body,'$.video_hash')
                        WHERE kind='finecut' AND id=?""", (one["id"],))
    assert client.post(url + "/handoff").status_code == 422
    with store.connection() as conn:
        conn.execute("UPDATE objects SET body=? WHERE kind='finecut' AND id=?",
                     (json.dumps(one), one["id"]))
    Path(one["cover"]).unlink()
    assert client.post(url + "/handoff").status_code == 422
    Path(asset["path"]).unlink()
    assert client.post(root, json=data).status_code == 422
    assert client.get(root + "/" + two["id"] + "/video").status_code == 200


@pytest.mark.skipif(os.name != "nt", reason="Windows font lookup")
def test_windows_drawtext_uses_installed_font(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    fonts = tmp_path / "Fonts"
    fonts.mkdir()
    assert not lettering(None, "lower")
    with pytest.raises(ValueError, match="中文字体"):
        lettering("试穿", "lower")
    (fonts / "simsun.ttc").touch()
    assert "simsun.ttc" in lettering("试穿", "lower")
    (fonts / "msyh.ttc").touch()
    for cover in (False, True):
        label = lettering("暖色外套", "lower", cover)
        assert "fontfile=" in label and "msyh.ttc" in label and r"\:/" in label


def test_fallback(tmp_path, monkeypatch):
    cut = Cut.model_validate(example())
    monkeypatch.setattr("app.finecut.media.run_process", lambda *a: "")
    Renderer(Settings(tmp_path), {}, lambda: None, tmp_path).adapt(cut)
    assert len(cut.scenes[0].panels) == 1 and "hstack" in cut.alternatives[0]


def test_uncertain_and_exit(tmp_path, monkeypatch):
    from app.finecut.agent import Agent
    from app.worker import Context
    worker = Worker(Settings(tmp_path))
    store = worker.store
    job = store.enqueue("finecut", {})
    store.claim(worker.owner)
    ctx = Context(store, job, worker.owner)
    cfg = providers.CloudConfig(base_url="https://test.invalid", planner_model="fixture")
    calls = []
    def timeout(*args, **kwargs):
        calls.append(kwargs["cache_key"])
        raise providers.ProviderError("超时")
    monkeypatch.setattr(providers, "read_secret", lambda *a: "test")
    monkeypatch.setattr(providers, "interruptible_network_call", timeout)
    agent = Agent(ctx, cfg, lambda event: None)
    with pytest.raises(providers.ProviderError, match="超时"):
        agent.ask(CREATE, Proposal, {}, [])
    with pytest.raises(providers.ProviderError, match="不确定"):
        agent.ask(CREATE, Proposal, {}, [])
    assert len(calls) == 1
    store.pause_for_shutdown()
    store.start_session()
    assert not store.cached(calls[0]) and store.job(job["id"])["state"] == "queued"


def test_auxiliary_exclusion_before_speech(tmp_path, monkeypatch):
    from app.core.domain import Asset
    from app.finecut import service
    from app.finecut.protocol import Inspection
    from app.worker import Context

    worker = Worker(Settings(tmp_path))
    store = worker.store
    allowed = [Source(confirmed=True, id=str(i), start=1000, end=5000) for i in range(3)]
    for i, src in enumerate(allowed):
        file = tmp_path / str(i)
        file.write_text(src.id)
        store.put("asset", Asset(id=src.id, name=src.id, path=str(file), sha256=service.digest(file),
                                 duration_us=8000000, width=720, height=1280, has_audio=i!=2).model_dump())
    req = Request(product="单款", sources=allowed, authorized=True)
    store.enqueue("finecut", dict(request=req.model_dump(), config={}))
    ctx = Context(store, store.claim(worker.owner), worker.owner)
    production = service.Production(ctx, worker.settings)
    sampled = []
    monkeypatch.setattr(service, "probe_stream_bounds", lambda *a: dict(video_start_us=0, video_end_us=8000000))
    monkeypatch.setattr(Renderer, "frame", lambda self, ref: sampled.append(ref))
    monkeypatch.setattr(production.agent, "ask", lambda role, schema, data, files:
                        Inspection(same_product=data["source"]!=1,
                                   evidence="连帽宽领、横向绗缝、双头拉链及斜插袋前后一致，未见换款。219105可作独立封面。",
                                   moments=[100,3000,9000]))
    called = []
    def speech(asset, *args, **kwargs):
        called.append((asset.id, kwargs["source_range"]))
        return []
    monkeypatch.setattr(providers, "transcribe", speech)
    assert production.analyze()
    assert all(1000 <= m.start < 5000 for m in sampled)
    assert set(production.allowed) == {0,2}
    assert called == [("0",(1000000,5000000))]
    assert any(s.source == 2 and s.start == 3400 for s in sampled)
    assert not any(s.source == 1 and s.start == 3400 for s in sampled)


def test_skip_product_check_allows_main_source_when_confirmed(tmp_path, monkeypatch):
    from app.core.domain import Asset
    from app.finecut import service
    from app.finecut.protocol import Inspection
    from app.worker import Context

    worker = Worker(Settings(tmp_path))
    store = worker.store
    file = tmp_path / "main.mp4"
    file.write_text("main")
    store.put("asset", Asset(id="m0", name="main.mp4", path=str(file), sha256=service.digest(file),
                             duration_us=8000000, width=720, height=1280, has_audio=False).model_dump())

    req_strict = Request(product="连帽卫衣", sources=[Source(confirmed=True, id="m0", start=0, end=5000)],
                         authorized=True, skip_product_check=False)
    store.enqueue("finecut", dict(request=req_strict.model_dump(), config={}))
    ctx_strict = Context(store, store.claim(worker.owner), worker.owner)
    prod_strict = service.Production(ctx_strict, worker.settings)
    monkeypatch.setattr(service, "probe_stream_bounds", lambda *a: dict(video_start_us=0, video_end_us=8000000))
    monkeypatch.setattr(Renderer, "frame", lambda self, ref: b"frame")
    monkeypatch.setattr(prod_strict.agent, "ask", lambda *a, **kw:
                        Inspection(same_product=False, evidence="长发遮挡帽子，无法确认同款", moments=[1000]))
    assert prod_strict.analyze() is False
    assert "请核对主视频和商品" in prod_strict.state["question"]

    req_override = Request(product="连帽卫衣", sources=[Source(confirmed=True, id="m0", start=0, end=5000)],
                           authorized=True, skip_product_check=True)
    store.enqueue("finecut", dict(request=req_override.model_dump(), config={}))
    ctx_override = Context(store, store.claim(worker.owner), worker.owner)
    prod_override = service.Production(ctx_override, worker.settings)
    monkeypatch.setattr(prod_override.agent, "ask", lambda *a, **kw:
                        Inspection(same_product=False, evidence="长发遮挡帽子，无法确认同款", moments=[1000]))
    assert prod_override.analyze() is True
    assert 0 in prod_override.allowed


def test_propose_saves_question_to_progress_and_rejects_empty_works_when_confirmed(tmp_path, monkeypatch):
    from app.core.domain import Asset
    from app.finecut import service
    from app.finecut.protocol import Inspection, Proposal
    from app.worker import Context

    worker = Worker(Settings(tmp_path))
    store = worker.store
    file = tmp_path / "main.mp4"
    file.write_text("main")
    store.put("asset", Asset(id="m0", name="main.mp4", path=str(file), sha256=service.digest(file),
                             duration_us=8000000, width=720, height=1280, has_audio=False).model_dump())

    # 1. When Proposal returns empty works + question, finecut-progress MUST persist question
    req_q = Request(product="连帽卫衣", sources=[Source(confirmed=True, id="m0", start=0, end=5000)],
                    authorized=True, skip_product_check=False)
    job_q = store.enqueue("finecut", dict(request=req_q.model_dump(), config={}))
    ctx_q = Context(store, store.claim(worker.owner), worker.owner)
    prod_q = service.Production(ctx_q, worker.settings)
    monkeypatch.setattr(service, "probe_stream_bounds", lambda *a: dict(video_start_us=0, video_end_us=8000000))
    monkeypatch.setattr(Renderer, "frame", lambda self, ref: b"frame")
    monkeypatch.setattr(prod_q.agent, "ask", lambda *a, **kw:
                        Inspection(same_product=True, evidence="实拍卫衣，未见换款", moments=[1000]))
    monkeypatch.setattr(prod_q.agent, "ask_with_tools", lambda *a, **kw:
                        Proposal(works=[], question="请确认是否按小立领款剪辑"))
    res = prod_q.run()
    assert res["versions"] == []
    assert res["question"] == "请确认是否按小立领款剪辑"
    cached_progress = store.cached("finecut-progress:" + job_q["id"])
    assert cached_progress["question"] == "请确认是否按小立领款剪辑"

    # 2. When skip_product_check=True, propose passes user_confirmed_same_product=True and rejects empty works
    req_ok = Request(product="连帽卫衣", sources=[Source(confirmed=True, id="m0", start=0, end=5000)],
                     authorized=True, skip_product_check=True)
    store.enqueue("finecut", dict(request=req_ok.model_dump(), config={}))
    ctx_ok = Context(store, store.claim(worker.owner), worker.owner)
    prod_ok = service.Production(ctx_ok, worker.settings)
    monkeypatch.setattr(prod_ok.agent, "ask", lambda *a, **kw:
                        Inspection(same_product=True, evidence="实拍卫衣，未见换款", moments=[1000]))
    captured = {}
    def fake_ask_with_tools(role, schema, data, files, **kwargs):
        captured["user_confirmed"] = data.get("user_confirmed_same_product")
        captured["check"] = kwargs["check"]
        return Proposal(works=[], question="还是想问")
    monkeypatch.setattr(prod_ok.agent, "ask_with_tools", fake_ask_with_tools)
    prod_ok.analyze()
    prod_ok.propose([])
    assert captured["user_confirmed"] is True
    with pytest.raises(ValueError, match="不要返回空作品"):
        captured["check"](Proposal(works=[], question="还是想问"))


def test_export_version_custom_title_and_collision(tmp_path):
    settings = Settings(tmp_path)
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    store = app.state.store
    media_dir = settings.data_dir / "finecut" / "s_exp"
    media_dir.mkdir(parents=True, exist_ok=True)
    video_src = media_dir / "v1.mp4"
    cover_src = media_dir / "v1.jpg"
    video_src.write_bytes(b"fake-mp4-data")
    cover_src.write_bytes(b"fake-jpg-data")
    from app.finecut.media import digest
    store.put("finecut", {
        "id": "v_exp",
        "session": "s_exp",
        "work": "w1",
        "job": "j1",
        "revision": 1,
        "product": "原商品名",
        "video": str(video_src),
        "cover": str(cover_src),
        "video_hash": digest(video_src),
        "cover_hash": digest(cover_src),
        "cut": {"title": "原标题", "publish_title": "原发布标题"},
    })
    export_root = tmp_path / "user-exports"

    first = client.post(
        "/api/v1/finecut/v_exp/export",
        json={"directory": str(export_root), "title": "秋冬羽绒服:显瘦/实拍", "open_folder": False},
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    first_dir = Path(first_body["directory"])
    assert first_dir.name == "秋冬羽绒服 显瘦 实拍"
    assert (first_dir / "秋冬羽绒服 显瘦 实拍.mp4").read_bytes() == b"fake-mp4-data"
    assert (first_dir / "秋冬羽绒服 显瘦 实拍_封面.jpg").read_bytes() == b"fake-jpg-data"

    second = client.post(
        "/api/v1/finecut/v_exp/export",
        json={"directory": str(export_root), "title": "秋冬羽绒服:显瘦/实拍", "open_folder": False},
    )
    assert second.status_code == 200, second.text
    second_dir = Path(second.json()["directory"])
    assert second_dir.name == "秋冬羽绒服 显瘦 实拍_2"
    assert (second_dir / "秋冬羽绒服 显瘦 实拍.mp4").is_file()
    assert (second_dir / "秋冬羽绒服 显瘦 实拍_封面.jpg").is_file()
