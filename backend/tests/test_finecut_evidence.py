"""Offline evidence checks at the real worker, cache and handoff boundaries."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset
from app.finecut.claims import risky_claim
from app.finecut.media import Renderer, fingerprint
from app.finecut.protocol import Cut, Review, Shot
from app.finecut.service import Production
from app.media.processing import import_asset, run_process
from test_finecut import example, fake_network, isolate, planned_example, seed


@pytest.mark.parametrize("case", [
    "advice", "promo", "silent", "music_only", "caption", "repair",
    "coupon_cover", "coupon_title", "coupon_caption", "coupon_advice", "coupon_voice",
])
def test_unsafe_work_cannot_escape_through_review_cache_or_handoff(case, tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker = seed(Settings(tmp_path))
    store = worker.store
    calls = []
    spoken = "我穿的是二号" if case in ("advice", "caption", "repair") else "实拍"

    if case == "coupon_voice":
        spoken = "到手只需九十九"

    def transport(kind, args, **kw):
        if kind == "asr":
            calls.append("asr")
            response = dict(sentences=[dict(text=spoken, begin_time=t, end_time=t+1500) for t in (0, 2000)])
        else:
            system = args[2]["messages"][0]["content"]
            if "选材" in system[:12]:
                calls.append("inspect")
                return fake_network(kind, args, **kw)
            if "独立审片员" in system:
                calls.append("review")
                result = dict(verdict="通过", summary="音画清楚", can_inspect_video=True, can_inspect_audio=True,
                              findings=[], heard_opening=spoken[:2], heard_ending=spoken[-2:])
                if case in ("silent", "music_only"):
                    result.update(heard_opening="", heard_ending="")
                if case == "coupon_advice":
                    result.update(verdict="返修", findings=[dict(
                        level="必须修复", where="独立封面", observation="标题缺购买理由",
                        remedy="请加上用券后只要９９")])
                if case in ("advice", "repair") and calls.count("review") == 1:
                    conflict = case == "advice"
                    result.update(verdict="返修", findings=[dict(
                        level="必须修复", where="开场",
                        observation="主播说自己穿二号，画面贴纸标的是三号" if conflict else "字幕遮挡",
                        remedy="以贴纸为准，把试穿字幕改为三号" if conflict else "字幕上移")])
            else:
                calls.append("create")
                item = planned_example()
                scene = item["scenes"][0]
                scene["caption"] = spoken
                if case == "caption" or (case in ("advice", "repair") and "review" in calls):
                    scene["caption"] = "主播试穿三号"
                if case == "coupon_cover":
                    item["cover"]["title"] = "券后只要99"
                if case == "coupon_title":
                    item["title"] = "今晚直降50"
                if case == "coupon_caption":
                    scene["caption"] = "现在只要99.9"
                if case == "coupon_voice":
                    scene["caption"] = "实拍"
                if case == "promo":
                    item["cover"]["title"] = "今晚拍一送一"
                if case in ("silent", "music_only"):
                    scene.update(voice=None, duration=1500)
                    item["music"] = "none" if case == "silent" else "pulse"
                result = dict(works=[item], question="")
            response = dict(choices=[dict(message=dict(content=json.dumps(result)))])
        assert store.complete_cloud_operation(kw["operation_id"], kw["cache_key"],
                                              dict(status="response_received", response=response))
        return response

    monkeypatch.setattr(providers, "interruptible_network_call", transport)
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"})
    path = "/api/v1/finecut"
    req = dict(product="测试外套", authorized=True, facts="仅确认款式，未确认价格和活动",
               sources=[dict(id=store.list("asset")[0]["id"], end=4000, confirmed=True)])
    for repeat in range(2):
        job = client.post(path, json=req).json()
        sid = job["payload"]["request"]["session"]
        assert worker.run_once()
        version, = client.get(path+"/"+sid).json()["versions"]
        assert not version["approved"] and version["evidence_gap"]
        assert version["reviews"][-1]["verdict"] == "待确认"
        assert client.post(f"{path}/{version['id']}/handoff").status_code == 422
        assert calls.count("create") == (2 if case == "repair" else 1)
        assert calls.count("review") == (1 if case in ("advice", "repair", "coupon_advice") else 0)
        if case in ("advice", "repair"):
            assert version["cut"]["scenes"][0]["caption"] == spoken
        if case == "silent":
            assert "静音" in version["evidence_gap"]
        if not repeat:
            first_calls = calls.copy()
        else:
            assert calls == first_calls
        # The same blocked media must not be charged again under another reviewer.
        response = client.post(path, json=dict(req, session=sid, base=version["id"], target="review",
                                               review_model_id="another"))
        assert response.status_code == 422 and not worker.run_once()
    assert client.get("/api/v1/publish/overview").json()["videos"] == []


@pytest.mark.parametrize("claim", ["今晚拍一送一", "买２赠１", "下单就送围巾", "满两件减五十",
                                   "全场送围巾", "额外赠腰带",
                                   "贴纸标三号，改为3号", "以角标为准，将口播改成三号"])
def test_review_cannot_approve_or_request_unsupported_claims(claim):
    review = Review(verdict="返修", summary="调整文案", can_inspect_audio=True, can_inspect_video=True,
                    findings=[dict(level="必须修复", where="封面", observation="请调整", remedy=claim)])
    assert review.verdict == "待确认"


@pytest.mark.parametrize("spoken, caption, facts, held", [
    ("我穿的是二号", "我穿的是２号", "主播穿2号", False),
    ("我穿的是二号", "我穿的是二号", "主播穿三号", True),
    ("衣长六十厘米", "衣长60 cm", "衣长60公分", False),
    ("衣长六十厘米", "衣长60毫米", "", True),
    ("衣长六十厘米", "衣长61cm", "衣长60厘米", True),
    ("下单就送围巾", "实拍效果", "只确认款式", True),
    ("上身效果", "拍一送一", "活动待核实", True),
])
def test_compare_claims_to_this_scene(spoken, caption, facts, held):
    job = Production.__new__(Production)
    job.req = SimpleNamespace(facts=facts, target="all")
    job.lines = {0: [[0, 1500, spoken]]}
    cut = Cut.model_validate(example())
    cut.scenes[0].caption = caption
    assert bool(job.evidence_gap(cut)) == held
    review = Review(verdict="通过", summary="应为三号", can_inspect_audio=True,
                    can_inspect_video=True, findings=[])
    assert job.review_gap(review, job.speech_units(cut))
    assert not job.heard_matches(review, [])


def test_silent_broll_is_valid_but_music_cannot_mask_silent_voice(tmp_path):
    settings = Settings(tmp_path)
    asset = Asset.model_validate(seed(settings).store.list("asset")[0])
    panel, muted = tmp_path/"panel.mp4", tmp_path/"muted.mp4"
    run_process([settings.ffmpeg, "-v", "error", "-i", asset.path, "-an", "-c:v", "copy", str(panel)])
    run_process([settings.ffmpeg, "-v", "error", "-i", str(panel), "-f", "lavfi", "-i",
                 "anullsrc=r=48000:cl=stereo", "-shortest", "-c:v", "copy", "-c:a", "aac", str(muted)])
    assets = {0: asset, 1: import_asset(panel, settings), 2: import_asset(muted, settings)}
    assert not assets[1].has_audio
    renderer = Renderer(settings, assets, lambda: None, tmp_path/"cache")
    cut = Cut.model_validate(example())
    cut.scenes[0].panels = [Shot(source=1, start=0)]
    for source in (0, 2):
        cut.scenes[0].voice.source = source
        video, _ = renderer.render(cut, None, tmp_path/f"render-{source}")
        assert renderer.audible_mix(video)
        assert renderer.voice_audible == (source == 0)


@pytest.mark.parametrize("text", [
    "券后只要99", "用 券 后 ９９", "叠券再减20", "直降五十", "立减30", "折后89.9", "到手只需九十九",
    "直播间专享价129", "原价199现价99", "价格是九十九", "只要99", "仅售９９．９", "售价99",
    "一件99", "99一件", "直播间仅99", "99就能带回家", "只要99下单", "到手不到一百",
    "拍下只需89", "99到手", "99拿下", "两件只要一百", "今天卖99", "实付89", "下单省20",
])
def test_unverified_price_without_currency(text):
    assert risky_claim(text)


@pytest.mark.parametrize("text", [
    "99", "第99个镜头", "07白色", "身高165", "60秒看3种穿法", "衣长99厘米", "只要3步",
    "只要一抬手", "只要2分钟", "货号99款", "一件99厘米", "只需2秒", "只要一件就够了", "货号A99", "2026春款", "手臂抬高90度", "温度直降5度",
])
def test_ordinary_numbers_are_not_prices(text):
    assert not risky_claim(text)


@pytest.mark.parametrize("policy", ["evidence-v2", "evidence-v3"])
def test_old_price_approval_cannot_be_reused_or_published(policy, tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker = seed(Settings(tmp_path))
    store = worker.store
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"})
    api = "/api/v1/finecut"
    req = dict(product="外套", authorized=True, facts="只确认款式",
               sources=[dict(id=store.list("asset")[0]["id"], end=4000, confirmed=True)])
    original = client.post(api, json=req).json()
    assert worker.run_once()
    baseline, = client.get(api+"/"+original["payload"]["request"]["session"]).json()["versions"]
    assert baseline["approved"]

    # A previously completed item in a resumable job, including the exact old evidence digest.
    job = client.post(api, json=req).json()
    sid = job["payload"]["request"]["session"]
    old = dict(baseline, id="legacy", job=job["id"], session=sid)
    key = f"finecut-work:{job['id']}:0"
    if policy == "evidence-v2":
        old["cut"]["cover"]["title"] = "券后只要99"
    else:
        key += ":" + policy
        old["cut"]["scenes"][0]["caption"] = "这件现在只要"
        old["cut"]["scenes"].append(dict(example(2000)["scenes"][0], caption="99就可以买回去"))
        old["duration"] = 3000
    fields = ("cut", "video_hash", "cover_hash", "voice_edges", "voice_audible", "speech_units",
              "reviews", "evidence_gap", "approved")
    old["evidence_stamp"] = fingerprint([policy, *(old.get(k) for k in fields)])
    store.commit_result(key, old, [("finecut", old), ("finecut_handoff", {"id": "legacy"})])
    store.cache("finecut-progress:"+job["id"], dict(events=[], usage=[], issues=[], completed=["legacy"]))
    assert client.post(api+"/legacy/handoff").status_code == 422
    assert client.post(api, json=dict(req, session=sid, base="legacy", target="review")).status_code == 422
    overview = client.get("/api/v1/publish/overview").json()
    assert not overview["videos"] and overview["finecut_issues"][0]["version"] == "legacy"

    def no_new_calls(*args, **kwargs):
        pytest.fail("successful model responses should still be reusable")

    monkeypatch.setattr(providers, "interruptible_network_call", no_new_calls)
    assert worker.run_once()
    detail = client.get(api+"/"+sid).json()
    legacy, fresh = detail["versions"]
    assert not legacy["approved"] and legacy["evidence_gap"] and not detail["handed_off"]
    assert fresh["approved"] and fresh["cut"]["cover"]["title"] == "上身效果"
    assert detail["jobs"][0]["history"]["completed"] == [fresh["id"]]


@pytest.mark.parametrize("parts, held", [
    (["这件现在只要", "99就可以买回去"], True),
    (["这件现在只", "要", "９９就可以买回去"], True),
    (["只要", "99！", "款式丰富"], True),
    (["现在只要。", "九十九就能带回家"], True),
    (["只需", "八十", "九"], True),
    (["今天拍", "一", "送围巾"], True),
    (["限", "时活动"], True),
    (["全场包", "邮"], True),
    (["立", "减", "二十"], True),
    (["操作只需", "2秒就够了"], False),
    (["操作只需", "２", "步就行"], False),
    (["99就可以买回去", "这件现在只要"], False),
])
@pytest.mark.parametrize("track", ["voice", "caption"])
def test_continuous_claims_follow_playback_not_source_order(parts, held, track):
    job = Production.__new__(Production)
    job.req = SimpleNamespace(facts="", target="all")
    job.lines = {0: [], 1: []}
    cut = Cut.model_validate(example())
    cut.scenes.clear()
    for i, part in enumerate(parts):
        # Alternate sources and reverse timestamps. Leave unselected promotions between uses.
        start = (len(parts)-i)*3000
        scene = Cut.model_validate(example(start)).scenes[0]
        scene.voice.source = i % 2
        scene.caption = part if track == "caption" else "同款细节"
        spoken = part if track == "voice" else "同款细节"
        job.lines[i % 2][:0] = [[start, start+1500, spoken], [start+1500, start+2500, "券后仅99"]]
        cut.scenes.append(scene)
    assert bool(job.evidence_gap(cut)) == held


@pytest.mark.parametrize("phrase, held", [
    ("这件现在只要99就可以买回去", True),
    ("现在用券后九十九", True),
    ("今天拍一送围巾", True),
    ("操作只需2秒就够了", False),
    ("操作只需３步就够了", False),
])
def test_claim_is_invariant_at_every_scene_break(phrase, held):
    job = Production.__new__(Production)
    job.req = SimpleNamespace(facts="", target="all")
    cut = Cut.model_validate(example())
    cut.scenes.append(Cut.model_validate(example(1500)).scenes[0])
    for i in range(1, len(phrase)):
        first, second = phrase[:i], phrase[i:]
        job.lines = {0: [[0, 1500, first], [1500, 3000, second]]}
        cut.scenes[0].caption, cut.scenes[1].caption = first, second
        assert bool(job.evidence_gap(cut)) == held, (first, second)


def test_never_join_different_evidence_fields():
    job = Production.__new__(Production)
    job.req = SimpleNamespace(facts="", target="all")
    job.lines = {0: [[0, 1500, "这件只要"], [1500, 3000, "看面料"]]}
    cut = Cut.model_validate(example())
    cut.scenes.append(Cut.model_validate(example(1500)).scenes[0])
    cut.title, cut.cover.title = "只要", "99"
    cut.scenes[0].evidence, cut.scenes[1].evidence = "只需", "99"
    cut.scenes[1].caption = "99"
    assert not job.evidence_gap(cut)


@pytest.mark.parametrize("case", ["both", "voice", "caption", "repair", "subtitle", "ordinary"])
def test_cross_scene_claim_worker(case, tmp_path, monkeypatch):
    isolate(monkeypatch)
    worker = seed(Settings(tmp_path))
    store = worker.store
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"})
    api = "/api/v1/finecut"
    price = ["这件现在只要", "99就可以买回去"]
    normal = ["操作只需", "2秒就够了"]
    spoken = price if case in ("both", "voice") else normal
    calls = []

    def transport(kind, args, **kw):
        if kind == "asr":
            calls.append("asr")
            response = dict(sentences=[dict(text=s, begin_time=i*1500, end_time=(i+1)*1500)
                                       for i, s in enumerate(spoken)])
        else:
            system, user = args[2]["messages"]
            if "选材" in system["content"][:12]:
                calls.append("inspect")
                return fake_network(kind, args, **kw)
            if "独立审片员" in system["content"]:
                calls.append("review")
                result = dict(verdict="通过", summary="音画清楚", can_inspect_video=True,
                              can_inspect_audio=True, heard_opening=spoken[0][:2],
                              heard_ending=spoken[-1][-3:], findings=[])
                if case == "repair" and calls.count("review") == 1:
                    result.update(verdict="返修", findings=[dict(level="必须修复", where="字幕",
                                                              observation="遮挡", remedy="上移")])
            else:
                calls.append("create")
                data = json.loads(user["content"][0]["text"])
                captions = price if case in ("both", "caption") or data["repair"] else normal
                if case == "subtitle":
                    # Only the second subtitle may change. Inspect the actual restricted cut.
                    captions = ["无关改动", price[1]] if data["base"] else [price[0], normal[1]]
                item = planned_example()
                item["scenes"] = [dict(planned_example(i*1500, i)["scenes"][0], caption=s)
                                  for i, s in enumerate(captions)]
                result = dict(works=[item], question="")
            response = dict(choices=[dict(message=dict(content=json.dumps(result)))])
        assert store.complete_cloud_operation(kw["operation_id"], kw["cache_key"],
                                              dict(status="response_received", response=response))
        return response

    monkeypatch.setattr(providers, "interruptible_network_call", transport)
    req = dict(product="外套", authorized=True, facts="仅确认款式，未确认价格和活动",
               sources=[dict(id=store.list("asset")[0]["id"], end=4000, confirmed=True)])

    def make():
        resp = client.post(api, json=req)
        assert resp.status_code == 202, resp.text
        sid = resp.json()["payload"]["request"]["session"]
        assert worker.run_once()
        return client.get(api+"/"+sid).json()["versions"][-1]

    if case == "subtitle":
        base = make()
        assert base["approved"]
        req.update(session=base["session"], base=base["id"], target="subtitle", position=1600)

    for repeat in range(2):
        version = make()
        assert version["duration"] == 3000
        if case == "ordinary":
            assert version["approved"] and not version["evidence_gap"]
        else:
            assert not version["approved"] and version["evidence_gap"]
            assert version["reviews"][-1]["verdict"] == "待确认"
            assert client.post(f"{api}/{version['id']}/handoff").status_code == 422
            assert client.get("/api/v1/publish/overview").json()["videos"] == []
            recheck = dict(req, target="review", session=version["session"], base=version["id"],
                           review_model_id="other")
            assert client.post(api, json=recheck).status_code == 422
            assert not worker.run_once()
        if case in ("repair", "subtitle"):
            assert [s["caption"] for s in version["cut"]["scenes"]] == (normal if case == "repair" else price)
        assert calls.count("review") == int(case in ("repair", "subtitle", "ordinary"))
        assert calls.count("create") == (2 if case in ("repair", "subtitle") else 1)
        if repeat:
            assert calls == first_calls
        else:
            first_calls = calls.copy()
