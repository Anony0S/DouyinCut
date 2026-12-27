"""Finecut v2 vision pre-screening, 4-tool creator loop, cross-provider reviewer & de-overblocked claims tests."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from app.ai import providers
from app.core.config import Settings
from app.finecut.agent import CREATE, Agent
from app.finecut.claims import evidence_conflict, risky_claim
from app.finecut.protocol import (
    Cover,
    Cut,
    Proposal,
    Request,
    Scene,
    Shot,
    Source,
    position_window,
    restrict,
)
from app.finecut.scope import inspect_range
from app.finecut.service import Production, resolve_reviewer_config_and_key
from app.finecut.vision import (
    render_action_strip,
    render_contact_sheet,
    scan_video_features,
)
from app.media.processing import import_asset, run_process


def _require_ffmpeg():
    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe on PATH")
    return s


def test_claims_allow_normal_sizing_and_block_real_risks():
    # Normal apparel sizing and live-selling descriptions must NOT be false-positive blocked.
    for safe in (
        "我身高170穿2码",
        "主播穿3码刚刚好显瘦",
        "建议120斤以内选1码，140斤选2码",
        "主播手持展示面料和拉链细节",
        "旁边比搭一条阔腿裤看配色",
        "白色配上这个*大毛领*，170cm穿*2码*",
    ):
        assert not evidence_conflict(safe), f"Unexpected conflict block: {safe}"
        assert not risky_claim(safe), f"Unexpected risky_claim block: {safe}"

    # Real risks (unverified promos, bare prices, real contradictions) MUST stay blocked.
    for blocked in (
        "只要99到手",
        "今天下单拍一送一",
        "券后直降50",
        "口播与尺码牌存在尺码冲突",
        "贴纸为准把二号改成三号",
        "主播手持比搭当成已穿上换装效果",
        "疑似错款不同款待核实",
    ):
        assert risky_claim(blocked), f"Expected risky_claim to block: {blocked}"


def test_scope_boundary_hint_is_non_blocking(tmp_path):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_finecut import seed

    worker = seed(settings)
    store = worker.store
    from app.core.domain import Asset

    assets = {i: Asset.model_validate(a) for i, a in enumerate(store.list("asset"))}
    src = Source(id=assets[0].id, start=0, end=4000, confirmed=False)
    assert inspect_range(store, assets[0], src) == {"boundary": None, "has_speech": False}

    # Explicit switch-cue transcript surfaces as an advisory boundary hint without hard-blocking.
    store.put("transcript", {
        "id": "tr_next",
        "segment": {
            "source_asset_id": assets[0].id,
            "start_us": 2600_000,
            "end_us": 3400_000,
            "text": "好我们看下一款羽绒服",
            "timing": "sentence",
        },
    })
    assert inspect_range(store, assets[0], src) == {"boundary": 2600, "has_speech": True}


def test_vision_prescreen_contact_sheet_and_action_strip(tmp_path):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    # Build a 6s clip: static color (0-2.5s), high-motion testsrc2 (2.5-4.5s), static blue (4.5-6s)
    video = tmp_path / "motion.mp4"
    run_process([
        base.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0x223344:s=360x640:r=30:d=2.5",
        "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=2.0",
        "-f", "lavfi", "-i", "color=c=0x8899aa:s=360x640:r=30:d=1.5",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map", "[v]", "-map", "3:a", "-shortest",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(video),
    ])
    asset = import_asset(video, settings)
    cache_dir = tmp_path / "vision_cache"
    speech_lines = [[0, 2200, "开头讲解版型"]]

    first = scan_video_features(asset, settings, 0, 6000, speech_lines, lambda: None, cache_dir)
    assert first["frame_count"] > 0
    assert first["quality_summary"]["avg_luma"] is not None
    assert len(first["visual_peaks"]) >= 1
    # Silent action gap 2200..6000ms contains the visual jump around 2500ms & 4500ms
    assert len(first["silent_actions"]) >= 1
    assert any(a["start_ms"] >= 2200 for a in first["silent_actions"])

    # Second call hits disk cache
    second = scan_video_features(asset, settings, 0, 6000, speech_lines, lambda: None, cache_dir)
    assert second == first

    sheet = render_contact_sheet(asset, settings, 0, 6000, tmp_path / "sheet.jpg", lambda: None, cols=4, rows=4)
    assert sheet.is_file() and sheet.stat().st_size > 2000

    strip = render_action_strip(asset, settings, 2200, 4600, tmp_path / "strip.jpg", lambda: None, fps=3.5, max_frames=8)
    assert strip.is_file() and strip.stat().st_size > 2000


def test_cross_provider_reviewer_config_and_bailian_fallback(monkeypatch):
    from pydantic import ValidationError

    base_cfg = providers.CloudConfig(
        base_url="https://creator.example.com/v1",
        planner_model="gpt-5-creator",
        # Real Bailian ASR base URL (does NOT end with /compatible-mode/v1)
        asr_base_url="https://dashscope.aliyuncs.com",
        asr_model="qwen-audio-asr",
    )
    secrets = {
        "llm_api_key": "sk-creator-main",
        "finecut_review_api_key": "sk-reviewer-dedicated",
        "asr_api_key": "sk-bailian-asr",
    }
    monkeypatch.setattr("app.finecut.service._read_secret", lambda name: secrets.get(name))

    # 0. Non-whitelisted key slot must be rejected at Request validation (HTTP 422)
    with pytest.raises(ValidationError):
        Request(
            product="雪山物语",
            sources=[Source(id="a1", start=0, end=5000)],
            review_api_key_slot="oss_access_key_secret",
            authorized=True,
        )

    # 1. Explicit cross-provider review URL + dedicated review secret
    req1 = Request(
        product="雪山物语",
        sources=[Source(id="a1", start=0, end=5000)],
        review_base_url="https://omni.example.com/v1",
        review_model_id="qwen-omni-turbo",
        review_api_key_slot="finecut_review_api_key",
        authorized=True,
    )
    rcfg1, key_fn1 = resolve_reviewer_config_and_key(req1, base_cfg)
    assert rcfg1.base_url == "https://omni.example.com/v1"
    assert rcfg1.planner_model == "qwen-omni-turbo"
    assert key_fn1(rcfg1) == "sk-reviewer-dedicated"

    # 2. Real Bailian fallback: asr_base_url="https://dashscope.aliyuncs.com" with
    # review_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1" falls back to asr_api_key
    secrets.pop("finecut_review_api_key")
    req2 = Request(
        product="雪山物语",
        sources=[Source(id="a1", start=0, end=5000)],
        review_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        review_model_id="qwen-omni-turbo",
        authorized=True,
    )
    rcfg2, key_fn2 = resolve_reviewer_config_and_key(req2, base_cfg)
    assert rcfg2.chat_url == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert key_fn2(rcfg2) == "sk-bailian-asr"


def test_agent_four_tool_loop_caching_traces_and_max_rounds(tmp_path, monkeypatch):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_finecut import planned_example, seed

    worker = seed(settings)
    store = worker.store
    asset = store.list("asset")[0]
    cfg = providers.CloudConfig(
        base_url="https://creator.example.com/v1",
        planner_model="creator-v2",
        asr_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        asr_model="qwen-audio",
        oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        oss_bucket="bucket",
    )
    monkeypatch.setattr(providers, "read_secret", lambda name: "sk-test")

    job = store.enqueue("finecut", {"asset_id": asset["id"], "product_name": "外套", "config": cfg.model_dump(), "request": {}})
    job = store.claim("w1")
    assert job is not None
    ctx = type("Ctx", (), {
        "job": job,
        "store": store,
        "owner": "w1",
        "lost": False,
        "checkpoint": lambda self: None,
        "hash_checkpoint": lambda self, force=False: None,
    })()

    # Create a real tiny jpg for visual tools
    dummy_jpg = tmp_path / "tool_frame.jpg"
    run_process([
        base.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=160x160:d=0.1",
        "-frames:v", "1", str(dummy_jpg),
    ])

    tool_invocations = []

    def handler(tool_name, args):
        tool_invocations.append((tool_name, args))
        if tool_name == "search_speech":
            return {"ok": True, "summary": "命中 1 句原话", "result": {"matches": [[0, 0, 1500, "白色大毛领收腰显瘦"]]}, "images": []}
        if tool_name == "browse_contact_sheet":
            return {"ok": True, "summary": "生成 4×4 网格", "result": {"grid": "4x4", "start_ms": args["start_ms"], "end_ms": args["end_ms"]}, "images": [("4x4网格", dummy_jpg)]}
        if tool_name == "inspect_action_strip":
            return {"ok": True, "summary": "展开连续动作条", "result": {"fps": 3.5}, "images": [("动作条", dummy_jpg)]}
        if tool_name == "preview_scene_frame":
            return {"ok": True, "summary": "构图自检无裁头", "result": {"ok": True}, "images": [("单帧预览", dummy_jpg)]}
        raise ValueError(f"unknown tool {tool_name}")

    rounds = []
    valid_work = planned_example(0, 0)
    valid_work["publish_title"] = "白色大毛领羽绒服实拍"
    valid_work["publish_body"] = "收腰显瘦版型，正面实穿细节展示。"
    valid_work["hashtags"] = ["#雪山物语", "#羽绒服穿搭"]

    scripted_responses = [
        # Round 1: search_speech + browse_contact_sheet
        {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "tc1", "type": "function", "function": {"name": "search_speech", "arguments": json.dumps({"source": 0, "keyword": "大毛领"})}},
                        {"id": "tc2", "type": "function", "function": {"name": "browse_contact_sheet", "arguments": json.dumps({"source": 0, "start_ms": 0, "end_ms": 4000})}},
                    ],
                },
            }],
        },
        # Round 2: duplicate search_speech (must hit request-level tool cache!) + inspect_action_strip + preview_scene_frame
        {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "tc3", "type": "function", "function": {"name": "search_speech", "arguments": json.dumps({"source": 0, "keyword": "大毛领"})}},
                        {"id": "tc4", "type": "function", "function": {"name": "inspect_action_strip", "arguments": json.dumps({"source": 0, "start_ms": 500, "end_ms": 2000})}},
                        {"id": "tc5", "type": "function", "function": {"name": "preview_scene_frame", "arguments": json.dumps({"scene": valid_work["scenes"][0], "at_ms": 200})}},
                    ],
                },
            }],
        },
        # Round 3: final Proposal JSON
        {
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps({"works": [valid_work], "question": ""}),
                },
            }],
        },
    ]

    def fake_net(kind, args, *, store, operation_id, cache_key, **kwargs):
        rounds.append(args[2])
        resp = scripted_responses.pop(0)
        store.complete_cloud_operation(operation_id, cache_key, {"status": "succeeded", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", fake_net)

    traces = []
    usage = []
    agent = Agent(ctx, cfg, usage.append)
    agent.scope = "test-scope"
    reply = agent.ask_with_tools(
        CREATE, Proposal, {"product": "外套"}, [],
        tools_handler=handler,
        max_rounds=6,
        on_tool_trace=traces.append,
    )
    assert len(reply.works) == 1
    assert reply.works[0].publish_title == "白色大毛领羽绒服实拍"
    assert len(rounds) == 3
    # 5 tool calls requested, but duplicate search_speech hit tool cache so handler ran only 4 times!
    assert len(tool_invocations) == 4
    assert len(traces) == 5
    assert all(t.ok for t in traces)
    assert any(t.tool == "search_speech" and t.cached is True for t in traces)
    assert {t.tool for t in traces} == {
        "search_speech",
        "browse_contact_sheet",
        "inspect_action_strip",
        "preview_scene_frame",
    }
    # Visual tool images were appended as multimodal user image_url messages
    assert any(
        isinstance(m.get("content"), list)
        and any(part.get("type") == "image_url" for part in m["content"])
        for m in rounds[1]["messages"]
    )


def test_position_target_locks_unrelated_scenes(tmp_path):
    base = _require_ffmpeg()
    settings = Settings(tmp_path, base.ffmpeg, base.ffprobe)
    from app.finecut.media import Renderer

    clip = tmp_path / "src.mp4"
    run_process([
        base.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(clip),
    ])
    asset = import_asset(clip, settings)
    renderer = Renderer(settings, {0: asset}, lambda: None, tmp_path / "cache")

    def mk_scene(start_ms, text):
        return Scene(
            voice=Shot(source=0, start=start_ms),
            duration=1000,
            panels=[Shot(source=0, start=start_ms)],
            caption=text,
            line="lower",
            evidence=f"证据{text}",
        )

    base_cut = Cut(
        angle="原角度",
        title="原标题",
        music="pulse",
        scenes=[mk_scene(i * 1000, f"第{i+1}镜") for i in range(5)],
        cover=Cover(shot=Shot(source=0, start=0), title="原封面"),
        changes="首版",
        alternatives=[],
    )
    # Render base scene 0 & scene 4 once to populate segment cache
    seg0_base = renderer.segment(base_cut.scenes[0])
    seg4_base = renderer.segment(base_cut.scenes[4])

    # Pause at 2200ms -> anchor is scene index 2 (#3), mutable window is [1, 2, 3], locked are 0 and 4.
    anchor, lo, hi = position_window(base_cut, 2200)
    assert (anchor, lo, hi) == (2, 1, 3)

    # Even if the model tries to rewrite ALL 5 scenes, restrict() locks scenes 0 and 4 back to base_cut!
    edited_cut = Cut(
        angle="原角度",
        title="原标题",
        music="breeze",
        scenes=[mk_scene(i * 1000, f"被改{i+1}镜") for i in range(5)],
        cover=Cover(shot=Shot(source=0, start=500), title="被改封面"),
        changes="仅调整第3镜",
        alternatives=[],
    )
    req = Request(
        product="外套",
        sources=[Source(id="a1", start=0, end=6000)],
        target="position",
        position=2200,
        music="keep",
        authorized=True,
    )
    restricted = restrict(edited_cut, base_cut, req)
    assert restricted.scenes[0].caption == "第1镜" and restricted.scenes[0].locked is True
    assert restricted.scenes[4].caption == "第5镜" and restricted.scenes[4].locked is True
    assert restricted.scenes[2].caption == "被改3镜" and restricted.scenes[2].locked is False
    assert restricted.music == "pulse"
    assert restricted.cover.title == "原封面"

    # Locked scenes MUST hit the exact same cached segment file with ZERO FFmpeg invocations!
    ffmpeg_calls = []
    orig_run = renderer.run

    def guarded_run(*args):
        ffmpeg_calls.append(args)
        return orig_run(*args)

    renderer.run = guarded_run
    assert renderer.segment(restricted.scenes[0]) == seg0_base
    assert renderer.segment(restricted.scenes[4]) == seg4_base
    assert ffmpeg_calls == [], "Locked scenes must reuse 100% of segment cache without re-encoding"

    # Regression: PlannedCut (duration=None, voice=VoiceRange) passed through restrict(target="position") + validate()
    # must resolve PlannedScenes cleanly instead of crashing with TypeError on None * 30.
    from app.finecut.protocol import PlannedCut, PlannedScene, VoiceRange, validate

    transcripts = {0: [[i * 1000, (i + 1) * 1000, f"第{i + 1}句原话"] for i in range(5)]}
    planned_edited = PlannedCut(
        angle="原角度",
        title="原标题",
        music="pulse",
        scenes=[
            PlannedScene(
                voice=VoiceRange(source=0, start_index=i, end_index=i),
                duration=None,
                panels=[Shot(source=0, start=i * 1000)],
                caption=f"改后第{i + 1}镜",
                line="lower",
                evidence=f"证据{i + 1}",
            )
            for i in range(5)
        ],
        cover=Cover(shot=Shot(source=0, start=0), title="原封面"),
        changes="局部修改第3镜",
        alternatives=[],
    )
    validated_pos = validate(restrict(planned_edited, base_cut, req), {0: req.sources[0]}, transcripts, req)
    assert validated_pos.scenes[0].caption == "第1镜" and validated_pos.scenes[0].locked is True
    assert validated_pos.scenes[2].caption == "改后第3镜" and validated_pos.scenes[2].duration == 1000
    assert validated_pos.scenes[4].caption == "第5镜" and validated_pos.scenes[4].locked is True


def test_target_duration_default_and_alternatives_not_false_blocked():
    from types import SimpleNamespace
    from pydantic import ValidationError
    from app.finecut.protocol import validate

    req_default = Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], authorized=True)
    assert req_default.target_duration == 60
    assert req_default.duration_tolerance == 15
    req_90 = Request(
        product="外套",
        sources=[Source(id="a1", start=0, end=5000)],
        target_duration=90,
        duration_tolerance=10,
        authorized=True,
    )
    assert req_90.target_duration == 90
    assert req_90.duration_tolerance == 10
    assert Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], duration_tolerance=0, authorized=True).duration_tolerance == 0
    assert Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], duration_tolerance=30, authorized=True).duration_tolerance == 30
    with pytest.raises(ValidationError):
        Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], target_duration=5, authorized=True)
    with pytest.raises(ValidationError):
        Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], duration_tolerance=-1, authorized=True)
    with pytest.raises(ValidationError):
        Request(product="外套", sources=[Source(id="a1", start=0, end=5000)], duration_tolerance=31, authorized=True)

    # Soft target_duration: 36s with target_duration=30 + duration_tolerance=5 is allowed (under 180s safety cap)
    src_long = Source(id="a1", start=0, end=200000)
    req_30_tol5 = Request(
        product="外套",
        sources=[src_long],
        target_duration=30,
        duration_tolerance=5,
        authorized=True,
    )
    ok_scenes = [
        Scene(voice=None, duration=17500, panels=[Shot(source=0, start=0)], caption="实拍一", line="lower", evidence="实拍"),
        Scene(voice=None, duration=17500, panels=[Shot(source=0, start=20000)], caption="实拍二", line="lower", evidence="实拍"),
    ]
    cut_ok = Cut(
        angle="版型", title="版型", music="pulse", scenes=ok_scenes,
        cover=Cover(shot=Shot(source=0, start=0), title="外套"), changes="首版", alternatives=[],
    )
    assert validate(cut_ok, {0: src_long}, {0: []}, req_30_tol5)
    soft_over_scenes = [
        Scene(voice=None, duration=18000, panels=[Shot(source=0, start=0)], caption="实拍一", line="lower", evidence="实拍"),
        Scene(voice=None, duration=18000, panels=[Shot(source=0, start=20000)], caption="实拍二", line="lower", evidence="实拍"),
    ]
    cut_soft_over = cut_ok.model_copy(update={"scenes": soft_over_scenes})
    assert validate(cut_soft_over, {0: src_long}, {0: []}, req_30_tol5)
    # Hard safety cap (> 180s) still raises ValueError
    cap_over_scenes = [
        Scene(voice=None, duration=30000, panels=[Shot(source=0, start=i * 30000)], caption=f"实拍{i + 1}", line="lower", evidence="实拍")
        for i in range(6)
    ] + [
        Scene(voice=None, duration=5000, panels=[Shot(source=0, start=180000)], caption="实拍7", line="lower", evidence="实拍"),
    ]
    cut_cap_over = cut_ok.model_copy(update={"scenes": cap_over_scenes})
    with pytest.raises(ValueError, match="超出 180 秒安全上限"):
        validate(cut_cap_over, {0: src_long}, {0: []}, req_30_tol5)

    # Internal model notes in cut.alternatives (e.g. "未用促销话术凑时长") must NOT false-trigger local_evidence block.
    prod = Production.__new__(Production)
    prod.req = SimpleNamespace(facts="主播穿2码", target="all", instructions="")
    prod.lines = {0: [[0, 1500, "小立领正肩版型显瘦"]]}
    cut = Cut(
        angle="小立领正肩显瘦",
        title="正肩小立领实拍",
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=0),
                duration=1500,
                panels=[Shot(source=0, start=0)],
                caption="小立领*正肩*显瘦",
                line="lower",
                evidence="正面上身实拍，删除此前领券和上车话术，不带直播链接和促销催单",
            )
        ],
        cover=Cover(shot=Shot(source=0, start=0), title="小立领显瘦实拍"),
        changes="首版",
        alternatives=["有效同款讲解约45秒，未用直播互动和促销话术凑满一分钟。"],
    )
    assert prod.evidence_gap(cut) == ""

    # Adjacent timed captions ending/starting with digits must NOT fuse (e.g. "衣长是78" + "175克" != "78175克")
    from app.finecut.protocol import TimedCaption

    prod2 = Production.__new__(Production)
    prod2.req = SimpleNamespace(facts="", target="all", instructions="")
    prod2.lines = {0: [[0, 3000, "然后我们这件呢给大家做衣长是78，175克的高倍充绒。"]]}
    cut2 = Cut(
        angle="高倍充绒实拍",
        title="羽绒服高倍充绒实拍",
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=0),
                duration=3000,
                panels=[Shot(source=0, start=0)],
                captions=[
                    TimedCaption(start_ms=0, end_ms=1400, text="然后我们这件呢衣长是78"),
                    TimedCaption(start_ms=1400, end_ms=2950, text="*175克*的高倍充绒"),
                ],
                line="lower",
                evidence="衣长与充绒讲解",
            )
        ],
        cover=Cover(shot=Shot(source=0, start=0), title="175克高倍充绒"),
        changes="首版",
        alternatives=[],
    )
    assert prod2.evidence_gap(cut2) == ""


def test_normalize_chapter_badges_sparse_dedup_and_numbered():
    from app.finecut.protocol import Cover, Cut, Scene, Shot, TimedCaption, normalize_chapter_badges

    def make_scene(idx: int, badge: str | None, caption: str, duration: int = 4500, locked: bool = False):
        return Scene(
            voice=None,
            duration=duration,
            panels=[Shot(source=0, start=idx * 4500)],
            captions=[TimedCaption(start_ms=0, end_ms=duration, text=caption)],
            badge=badge,
            evidence=f"s{idx}",
            locked=locked,
        )

    # Noisy 12-scene cut where almost every scene got a badge (including opening hook & caption repeat)
    noisy_badges = [
        "短款怎么穿出好比例？",   # scene 0: opening hook -> cleared
        "上身效果",              # scene 1: keep candidate
        "正面看腰线",            # scene 2: too close to scene 1 -> merged
        "花瓣式拼接",            # scene 3: verbatim repeat of caption -> dropped
        "版型实拍",              # scene 4: keep candidate
        "细节工艺",              # scene 5: too close to scene 4 -> merged
        "金扣与面料",            # scene 6: keep candidate
        "日常搭配",              # scene 7: too close to scene 6 -> merged
        "穿搭建议",              # scene 8: keep candidate
        "穿搭建议",              # scene 9: duplicate title -> dropped
        "多色对比",              # scene 10: keep candidate
        "尺码参考",              # scene 11: too close to scene 10 -> merged
    ]
    captions = [
        "这件上身显比例",
        "看正面显瘦余量",
        "腰线收得很好",
        "下摆做了*花瓣式拼接*",
        "侧面背面都不紧绷",
        "近看针织纹理",
        "扣子是质感金扣",
        "牛仔裤短裙都能搭",
        "通勤聚会很百搭",
        "各种风格都行",
        "四个颜色都显白",
        "167cm 130斤穿2码",
    ]
    cut = Cut(
        angle="荷叶下摆针织衫",
        title="显瘦荷叶摆针织衫实拍",
        music="pulse",
        scenes=[make_scene(i, noisy_badges[i], captions[i]) for i in range(12)],
        cover=Cover(shot=Shot(source=0, start=0), title="显瘦针织衫实拍"),
        changes="首版",
        alternatives=[],
    )
    normalized = normalize_chapter_badges(cut)
    assert normalized.scenes[0].badge is None
    assert normalized.scenes[3].badge is None  # repeated caption dropped
    kept = [(i, s.badge) for i, s in enumerate(normalized.scenes) if s.badge]
    assert 2 <= len(kept) <= 4
    # Strictly non-adjacent and sequentially numbered 01, 02, ...
    for seq, (idx, badge) in enumerate(kept, 1):
        assert badge.startswith(f"{seq:02d} ")
        if seq > 1:
            assert idx - kept[seq - 2][0] >= 2

    # Clean 4-chapter cut preserves all 4 chapters and normalizes existing numbering prefixes
    clean_scenes = [make_scene(i, None, f"口播句{i}") for i in range(11)]
    clean_scenes[1].badge = "1. 上身效果"
    clean_scenes[4].badge = "Part 2 细节工艺"
    clean_scenes[7].badge = "穿搭建议"
    clean_scenes[10].badge = "04 尺码参考"
    clean_cut = Cut(
        angle="四章节",
        title="四章节测试",
        music="pulse",
        scenes=clean_scenes,
        cover=Cover(shot=Shot(source=0, start=0), title="测试封面"),
        changes="首版",
        alternatives=[],
    )
    out = normalize_chapter_badges(clean_cut)
    assert [(i, s.badge) for i, s in enumerate(out.scenes) if s.badge] == [
        (1, "01 上身效果"),
        (4, "02 细节工艺"),
        (7, "03 穿搭建议"),
        (10, "04 尺码参考"),
    ]

    # Locked scenes are never mutated
    locked_scenes = [make_scene(i, None, f"口播{i}", locked=(i == 2)) for i in range(8)]
    locked_scenes[2].badge = "01 锁定章节"
    locked_scenes[5].badge = "穿搭建议"
    locked_cut = Cut(
        angle="锁定测试",
        title="锁定测试",
        music="pulse",
        scenes=locked_scenes,
        cover=Cover(shot=Shot(source=0, start=0), title="锁定封面"),
        changes="局部修改",
        alternatives=[],
    )
    out_locked = normalize_chapter_badges(locked_cut)
    assert out_locked.scenes[2].badge == "01 锁定章节"
    assert out_locked.scenes[5].badge == "02 穿搭建议"


def test_chapter_badge_ass_plan1_and_3s_fadeout():
    from app.finecut.ass_layout import build_scene_ass
    from app.finecut.protocol import Scene, Shot, TimedCaption

    scene = Scene(
        voice=None,
        duration=7500,
        panels=[Shot(source=0, start=0)],
        captions=[TimedCaption(start_ms=0, end_ms=4000, text="平时可以搭*牛仔裤*")],
        badge="03 穿搭建议",
        evidence="test",
    )
    # Full video render: badge ends at 3.00s (not 7.50s) with warm-gold + ivory layers and 03 numeral
    ass_video = build_scene_ass(scene, "Microsoft YaHei", duration_ms=7500, tag_anchors=[])
    assert ass_video is not None
    badge_lines = [ln for ln in ass_video.splitlines() if ln.startswith("Dialogue:") and ",BadgeText," in ln]
    assert len(badge_lines) == 2
    assert any(",0:00:00.00,0:00:03.00," in ln and "}03" in ln for ln in badge_lines)
    assert any(",0:00:00.00,0:00:03.00," in ln and "穿搭建议" in ln for ln in badge_lines)
    # Ivory card fill (&HF9FDFF&) and warm amber-gold block (&H3CB7F6&)
    assert "&HF9FDFF&" in ass_video
    assert "&H3CB7F6&" in ass_video

    # Static preview at 500ms shows badge; static preview at 3500ms has faded out
    ass_early = build_scene_ass(scene, "Microsoft YaHei", duration_ms=7500, tag_anchors=[], preview_at_ms=500)
    assert ass_early is not None and "穿搭建议" in ass_early
    ass_late = build_scene_ass(scene, "Microsoft YaHei", duration_ms=7500, tag_anchors=[], preview_at_ms=3500)
    assert ass_late is not None and "穿搭建议" not in ass_late


def test_voice_continuity_issue_blocks_consecutive_and_excessive_silent_scenes():
    from types import SimpleNamespace
    from app.finecut.protocol import Cover, Cut, Scene, Shot
    from app.finecut.service import Production

    def make_scene(i: int, voiced: bool, dur: int = 3200):
        return Scene(
            voice=Shot(source=0, start=i * dur) if voiced else None,
            duration=dur,
            panels=[Shot(source=0, start=i * dur)],
            caption=f"字幕{i}",
            evidence=f"s{i}",
        )

    def make_cut(flags: list[tuple[bool, int]]):
        return Cut(
            angle="羽绒服实拍",
            title="短款羽绒服实拍",
            music="pulse",
            scenes=[make_scene(i, v, d) for i, (v, d) in enumerate(flags)],
            cover=Cover(shot=Shot(source=0, start=0), title="羽绒服实拍"),
            changes="首版",
            alternatives=[],
        )

    prod = Production.__new__(Production)
    prod.req = SimpleNamespace(instructions="")

    # 1. Four consecutive silent scenes (like real S5659 bug) -> blocked with clear range message
    cut_consec = make_cut([(True, 4500), (False, 3200), (False, 3500), (False, 3000), (False, 3100), (True, 4000)])
    msg = prod.voice_continuity_issue(cut_consec)
    assert "连续 4 个分镜缺少主播原声" in msg

    # 2. Scattered 3 silent scenes in a 10-scene cut -> blocked
    cut_scattered = make_cut([
        (True, 4000), (False, 2200), (True, 4000), (True, 4000), (False, 2200),
        (True, 4000), (True, 4000), (False, 2200), (True, 4000), (True, 4000),
    ])
    msg2 = prod.voice_continuity_issue(cut_scattered)
    assert "3 个分镜" in msg2 and "缺少主播原声" in msg2

    # 3. Normal talking-head cut with at most 1 short silent transition (<= 2.5s) -> passes cleanly
    cut_ok = make_cut([
        (True, 4500), (True, 4000), (False, 2200), (True, 4500), (True, 4000), (True, 3500),
    ])
    assert prod.voice_continuity_issue(cut_ok) == ""

    # 4. Explicit user instruction "不要口播，纯配乐" bypasses the guard
    prod.req = SimpleNamespace(instructions="不要口播，纯配乐展示")
    assert prod.voice_continuity_issue(cut_consec) == ""


def test_normalize_caption_positions_locks_lower_and_douyin_safe_zone():
    from app.finecut.ass_layout import (
        DOUYIN_SAFE_BOTTOM,
        DOUYIN_SAFE_LEFT,
        DOUYIN_SAFE_RIGHT,
        DOUYIN_SAFE_TOP,
        build_scene_ass,
    )
    from app.finecut.media import Renderer
    from app.finecut.protocol import Cover, Cut, Scene, Shot, TimedCaption, normalize_caption_positions

    def make_cut():
        return Cut(
            angle="牛仔裙版型",
            title="牛仔裙版型实拍",
            music="pulse",
            scenes=[
                Scene(
                    voice=None,
                    duration=3000,
                    panels=[Shot(source=0, start=0)],
                    captions=[TimedCaption(start_ms=0, end_ms=3000, text="这是牛仔的*洗水工艺*")],
                    badge="01 版型实拍",
                    line="upper",
                    evidence="上身版型",
                ),
                Scene(
                    voice=None,
                    duration=3000,
                    panels=[Shot(source=0, start=3000)],
                    captions=[TimedCaption(start_ms=0, end_ms=3000, text="高腰收腹显比例")],
                    line="middle",
                    locked=True,
                    evidence="锁定镜",
                ),
            ],
            cover=Cover(shot=Shot(source=0, start=0), title="牛仔裙实拍"),
            changes="首版",
            alternatives=[],
        )

    # Default instructions: unlocked scenes are normalized to 'lower'; locked scenes stay untouched
    out = normalize_caption_positions(make_cut(), "")
    assert out.scenes[0].line == "lower"
    assert out.scenes[1].line == "middle"

    # Explicit user request to place captions at the top preserves 'upper'
    out_explicit = normalize_caption_positions(make_cut(), "把字幕移到上方")
    assert out_explicit.scenes[0].line == "upper"

    # ASS lower caption renders inside Douyin e-commerce safe zone (360, 932), editorial_card at (360, 918)
    ass_normal = build_scene_ass(out.scenes[0], "Microsoft YaHei", duration_ms=3000, tag_anchors=[], preview_at_ms=0)
    assert ass_normal is not None
    assert rf"\an2\pos(360,{DOUYIN_SAFE_BOTTOM})" in ass_normal
    # Top-left badge clears left 20:9 centerCrop and top Douyin chrome
    assert rf"\an7\pos({DOUYIN_SAFE_LEFT + 4},{DOUYIN_SAFE_TOP + 4})" in ass_normal

    editorial = out.scenes[0].model_copy(update={"layout": "editorial_card", "editorial_title": "版型对比"})
    ass_editorial = build_scene_ass(editorial, "Microsoft YaHei", duration_ms=3000, tag_anchors=[], preview_at_ms=0)
    assert ass_editorial is not None
    assert r"\an2\pos(360,918)" in ass_editorial

    # Verify split_2 / split_3 / editorial_card / pip stay inside horizontal [DOUYIN_SAFE_LEFT, DOUYIN_SAFE_RIGHT]
    renderer = Renderer.__new__(Renderer)
    renderer.assets = {}
    renderer._dim_cache = {}
    renderer._source_dims = lambda _shot: (720, 1280)
    renderer.source = lambda shot: ["-ss", "0", "-i", f"src_{shot.source}.mp4"]
    renderer.window = lambda shot: (shot.start, shot.start + 3000)

    split2 = Scene(
        voice=None,
        duration=2000,
        layout="split_2",
        panels=[Shot(source=0, start=0, tag="正面上身"), Shot(source=0, start=1000, tag="侧身轮廓")],
        evidence="split2",
    )
    _, _, anchors2 = renderer._compose_scene_graph(split2, n_frames=60)
    assert len(anchors2) == 2
    for kind, lx, ty, bw, bh, _ in anchors2:
        assert kind == "header_bar"
        assert lx >= DOUYIN_SAFE_LEFT and lx + bw <= DOUYIN_SAFE_RIGHT
        assert ty >= DOUYIN_SAFE_TOP + 60

    split3 = Scene(
        voice=None,
        duration=2000,
        layout="split_3",
        panels=[
            Shot(source=0, start=0, tag="白色"),
            Shot(source=0, start=500, tag="黑色"),
            Shot(source=0, start=1000, tag="灰色"),
        ],
        evidence="split3",
    )
    _, _, anchors3 = renderer._compose_scene_graph(split3, n_frames=60)
    assert len(anchors3) == 3
    for kind, lx, ty, bw, bh, _ in anchors3:
        assert kind == "header_bar"
        assert lx >= DOUYIN_SAFE_LEFT and lx + bw <= DOUYIN_SAFE_RIGHT
        assert ty >= DOUYIN_SAFE_TOP + 60


def test_ai_cover_backdrop_sharp_frame_cache_and_fallback(tmp_path, monkeypatch):
    import shutil
    from app.ai import providers
    from app.core.config import Settings
    from app.core.domain import Asset, Transcript
    from app.finecut.agent import build_ai_cover_backdrop_prompt
    from app.finecut.media import Renderer
    from app.finecut.service import Production
    from app.media.processing import run_process
    from app.worker import Context, Worker

    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")

    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = Worker(settings)
    store = worker.store
    clip = tmp_path / "live.mp4"
    run_process([
        settings.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30:duration=2.0",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2.0",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip),
    ])
    asset = Asset(
        id="a_cov", name="live.mp4", path=str(clip), sha256="covsha",
        duration_us=2_000_000, width=720, height=1280, has_audio=True,
    )
    store.put("asset", asset.model_dump())

    cfg = providers.CloudConfig(
        base_url="https://llm.test/v1",
        planner_model="qwen-vl-max",
        image_base_url="https://img.test/v1",
        image_model="gpt-image-1",
    )
    req = Request(product="蔷薇粉灯芯绒休闲裤", sources=[Source(id="a_cov", start=0, end=2000)], authorized=True)
    store.enqueue("finecut", dict(request=req.model_dump(), config=cfg.model_dump()))
    ctx = Context(store, store.claim(worker.owner), worker.owner)
    prod = Production(ctx, settings)
    prod.renderer = Renderer(settings, {0: asset}, ctx.checkpoint, prod.root / "cache")
    prod.renderer.limits = {0: req.sources[0]}

    # Create a real JPEG sample returned by the mocked image_generation provider
    sample_backdrop = tmp_path / "ai_bg.jpg"
    run_process([
        settings.ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "color=c=0xEDE6DC:s=768x1024:d=0.1",
        "-frames:v", "1", "-q:v", "2", str(sample_backdrop),
    ])
    sample_bytes = sample_backdrop.read_bytes()

    calls = []
    def fake_net(kind, args, **kwargs):
        assert kind == "image_generation"
        calls.append(args)
        return sample_bytes, "image/jpeg"

    monkeypatch.setattr("app.finecut.service._read_secret", lambda name: "img-key" if name == "image_generation_api_key" else "key")
    monkeypatch.setattr(providers, "interruptible_network_call", fake_net)

    cut = Cut(
        angle="版型实拍", title="灯芯绒裤", music="pulse",
        scenes=[Scene(voice=None, duration=1500, panels=[Shot(source=0, start=0)], caption="显瘦", line="lower", evidence="实拍")],
        cover=Cover(shot=Shot(source=0, start=600), title="蔷薇粉灯芯绒裤", headline="蔷薇粉灯芯绒裤", subheadline="宽松裤腿真显瘦"),
        changes="首版", alternatives=[],
    )
    # 1. First call invokes image_generation with Plan-A prompt (no text + preserve garment) and composites 1080x1440 JPG
    backdrop = prod._prepare_ai_cover_backdrop(0, cut)
    assert backdrop is not None and backdrop.is_file()
    assert len(calls) == 1
    assert "严禁生成任何文字" in calls[0][3] and "顶部 28%" in calls[0][3] and "蔷薇粉灯芯绒休闲裤" in calls[0][3]
    out_cover = tmp_path / "final_cover.jpg"
    prod.renderer.cover(cut.cover, out_cover, backdrop=backdrop)
    dims = run_process([
        settings.ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(out_cover),
    ]).strip()
    assert dims == "1080x1440"

    # 2. Changing only cover title reuses cached AI backdrop (0 extra cloud calls)
    cut_text_edit = cut.model_copy(deep=True)
    cut_text_edit.cover.headline = "秋冬显瘦灯芯绒"
    backdrop_cached = prod._prepare_ai_cover_backdrop(0, cut_text_edit)
    assert backdrop_cached == backdrop and len(calls) == 1
    assert any(u.get("stage") == "cover_image" and u.get("cached") is True for u in prod.state["usage"])

    # 3. Disabling ai_cover_enabled skips image_generation completely
    store.cache("finecut-settings", {"ai_cover_enabled": False})
    assert prod._prepare_ai_cover_backdrop(0, cut) is None and len(calls) == 1

    # 4. Provider failure falls back cleanly to None (local frame) instead of aborting job
    store.cache("finecut-settings", {"ai_cover_enabled": True, "ai_cover_prompt": "极简奶油棚拍背景"})
    def fail_net(*args, **kwargs):
        raise providers.ProviderError("生图超时")
    monkeypatch.setattr(providers, "interruptible_network_call", fail_net)
    assert prod._prepare_ai_cover_backdrop(0, cut) is None
    assert any("已自动回退本地实拍封面" in ev["label"] for ev in prod.state["events"])
    assert "极简奶油棚拍背景" in build_ai_cover_backdrop_prompt("灯芯绒裤", "", "极简奶油棚拍背景")


def test_cover_fast_path_and_zero_llm_redraw(tmp_path, monkeypatch):
    """Cover-only revisions use lightweight CoverPatch (~3 steps) and cover_redraw runs 0-LLM (2-3 steps)."""
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.core.config import Settings
    from app.media.processing import import_asset, run_process
    from app.worker import Worker
    from test_finecut import fake_network, isolate, seed

    s = Settings.from_env()
    if not shutil.which(s.ffmpeg) or not shutil.which(s.ffprobe):
        pytest.skip("requires FFmpeg and FFprobe")

    settings = Settings(tmp_path, s.ffmpeg, s.ffprobe)
    worker = seed(settings)
    store = worker.store
    store.put("config", {"id": "cloud", "config": dict(
        base_url="https://test.invalid", planner_model="fixture",
        asr_base_url="https://test.invalid", asr_model="fixture",
        image_base_url="https://img.invalid/v1", image_model="gpt-image-1",
        oss_bucket="test", oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
    )})
    isolate(monkeypatch)

    gen_colors = ["pink", "lavender", "skyblue"]
    def make_jpg(color: str) -> bytes:
        p = tmp_path / f"ai-{color}.jpg"
        run_process([
            settings.ffmpeg, "-v", "error", "-y", "-f", "lavfi",
            "-i", f"color=c={color}:s=900x1200:d=1", "-frames:v", "1", str(p),
        ])
        return p.read_bytes()

    llm_calls: list[dict] = []
    image_calls: list[tuple] = []

    def intercept(kind, args, **kwargs):
        if kind == "image_generation":
            idx = len(image_calls)
            image_calls.append(args)
            return make_jpg(gen_colors[min(idx, len(gen_colors) - 1)]), "image/jpeg"
        if kind == "planner":
            llm_calls.append(args[2])
        return fake_network(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    asset = store.list("asset")[0]
    base_req = dict(product="灯芯绒裤", sources=[dict(id=asset["id"], confirmed=True, end=4500)], count=1, authorized=True)

    # 1. Initial V1 creation
    r1 = client.post("/api/v1/finecut", json=base_req)
    assert r1.status_code == 202, r1.text
    assert worker.run_once()
    session_id = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][0]
    assert len(image_calls) == 1

    # 2. target="cover" uses lightweight CoverPatch (no full scenes, no redundant analyze/mix logs)
    llm_calls.clear()
    r2 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v1["id"], "target": "cover", "instructions": "重新生成封面",
    })
    assert r2.status_code == 202, r2.text
    assert worker.run_once()
    j2 = store.job(r2.json()["id"])
    assert j2["state"] == "succeeded", j2["error"]
    assert len(llm_calls) == 1
    sys_prompt = llm_calls[0]["messages"][0]["content"]
    assert "独立封面设计师" in sys_prompt
    assert "CoverPatch" in sys_prompt
    assert llm_calls[0].get("max_tokens") == 2000
    events2 = [ev["label"] for ev in store.cached("finecut-progress:" + j2["id"])["events"]]
    assert any("规划封面" in e for e in events2)
    assert not any(e.startswith(("核验素材", "分析素材", "初筛素材")) for e in events2)
    assert not any("剪辑与混音" in e for e in events2)
    # Same frame -> reused cached AI backdrop (still 1 image_generation call total)
    assert len(image_calls) == 1
    v2 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v2["video_hash"] == v1["video_hash"] and v2["cover_hash"] != v1["cover_hash"]

    # 3. target="cover_redraw" runs 0 LLM calls, forces fresh AI image generation, skips planning & analyze
    llm_calls.clear()
    r3 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v2["id"], "target": "cover_redraw", "instructions": "重绘底图",
    })
    assert r3.status_code == 202, r3.text
    assert worker.run_once()
    j3 = store.job(r3.json()["id"])
    assert j3["state"] == "succeeded", j3["error"]
    assert len(llm_calls) == 0, "cover_redraw must make 0 LLM calls"
    assert len(image_calls) == 2, "cover_redraw must bypass AI cover cache and invoke image_generation"
    events3 = [ev["label"] for ev in store.cached("finecut-progress:" + j3["id"])["events"]]
    assert not any(e.startswith(("核验素材", "分析素材", "初筛素材", "规划作品", "规划封面")) for e in events3)
    assert any("AI 净化重绘封面背景" in e for e in events3)
    v3 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v3["video_hash"] == v2["video_hash"] and v3["cover_hash"] != v2["cover_hash"]

    # 4. cover_redraw rejects cleanly (422) when AI cover is disabled
    store.cache("finecut-settings", {"ai_cover_enabled": False})
    r4 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v3["id"], "target": "cover_redraw", "instructions": "重绘底图",
    })
    assert r4.status_code == 422


def test_cover_fast_path_zero_llm_redraw_and_meta_cache_unit(tmp_path, monkeypatch):
    """FFmpeg-free unit test covering CoverPatch fast-path, 0-LLM cover_redraw, and base-revision cache/log skipping."""
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.core.config import Settings
    from app.core.domain import Asset, Transcript
    from app.finecut import media as fc_media
    from app.finecut import service as fc_service
    from app.finecut import vision as fc_vision
    from app.finecut.media import digest
    from app.worker import Worker
    from test_finecut import fake_network

    settings = Settings(tmp_path, "ffmpeg", "ffprobe")
    worker = Worker(settings)
    store = worker.store

    # 1. Seed a dummy source video file and Asset without invoking ffmpeg/ffprobe
    video_src = tmp_path / "sample_source.mp4"
    video_src.write_bytes(b"FAKE-MP4-SOURCE-BYTES-V1")
    asset = Asset(
        id="ast_unit_cover_1",
        name="sample_source.mp4",
        path=str(video_src),
        sha256=digest(video_src),
        duration_us=5_000_000,
        width=720,
        height=1280,
        has_audio=True,
    )
    store.put("asset", asset.model_dump())
    store.put("config", {"id": "cloud", "config": dict(
        base_url="https://test.invalid", planner_model="fixture",
        asr_base_url="https://test.invalid", asr_model="fixture",
        image_base_url="https://img.invalid/v1", image_model="gpt-image-1",
        oss_bucket="test", oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
    )})

    # 2. Verify _cached_file_digest & _cached_stream_bounds cache hits & invalidation
    probe_calls = 0
    def fake_probe_bounds(path, _settings):
        nonlocal probe_calls
        probe_calls += 1
        return {"video_start_us": 0, "video_end_us": 5_000_000, "audio_start_us": 0}

    monkeypatch.setattr(fc_service, "probe_stream_bounds", fake_probe_bounds)
    fc_service._VERIFIED_FILE_DIGESTS.clear()
    fc_service._STREAM_BOUNDS_CACHE.clear()
    assert fc_service._cached_stream_bounds(video_src, settings)["video_end_us"] == 5_000_000
    assert fc_service._cached_stream_bounds(video_src, settings)["video_end_us"] == 5_000_000
    assert probe_calls == 1
    assert fc_service._cached_file_digest(video_src) == asset.sha256
    assert fc_service._cached_file_digest(video_src) == asset.sha256

    # 3. Mock Renderer methods so full Worker + API pipeline runs without ffmpeg binary
    PNG_HDR = b"\x89PNG\r\n\x1a\n"
    JPG_HDR = b"\xff\xd8\xff\xe0"

    def fake_frame(self, shot):
        p = self.root / f"frame_{shot.source}_{shot.start}.jpg"
        p.write_bytes(JPG_HDR + f"frame-{shot.source}-{shot.start}".encode())
        return p

    def fake_pick_sharp(self, shot, **kwargs):
        return shot

    def fake_extract_clean(self, shot):
        p = self.root / f"clean_{shot.source}_{shot.start}.png"
        p.write_bytes(PNG_HDR + f"clean-{shot.source}-{shot.start}".encode())
        return p

    def fake_cover(self, cover, output, backdrop=None):
        bd_sig = digest(backdrop) if backdrop and Path(backdrop).is_file() else "local"
        Path(output).write_bytes(
            JPG_HDR + f"cover|{cover.title}|{cover.headline}|{cover.shot.start}|{bd_sig}".encode()
        )
        return Path(output)

    def fake_render(self, cut, track, out_dir, cover_backdrop=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        v = out_dir / "video.mp4"
        c = out_dir / "cover.jpg"
        v.write_bytes(b"RENDERED-VIDEO-BYTES-" + cut.angle.encode())
        self.cover(cut.cover, c, backdrop=cover_backdrop)
        self.voice_audible = True
        self.warnings = []
        return v, c

    monkeypatch.setattr(fc_media.Renderer, "frame", fake_frame)
    monkeypatch.setattr(fc_media.Renderer, "pick_sharp_cover_shot", fake_pick_sharp)
    monkeypatch.setattr(fc_media.Renderer, "extract_clean_cover_frame", fake_extract_clean)
    monkeypatch.setattr(fc_media.Renderer, "cover", fake_cover)
    monkeypatch.setattr(fc_media.Renderer, "render", fake_render)
    monkeypatch.setattr(fc_media.Renderer, "adapt", lambda self, cut: None)
    monkeypatch.setattr(fc_media.Renderer, "audible_mix", lambda self, video: True)
    monkeypatch.setattr(
        fc_vision, "scan_video_features",
        lambda *a, **k: {"visual_peaks": [], "silent_actions": [], "quality_summary": {}},
    )

    secrets_map = {
        "llm_api_key": "test-llm",
        "asr_api_key": "test-asr",
        "image_generation_api_key": "test-img",
    }
    transcribe_calls = 0

    def fake_transcribe(asset_obj, *a, **k):
        nonlocal transcribe_calls
        transcribe_calls += 1
        return [
            Transcript(source_asset_id=asset_obj.id, start_us=0, end_us=1_500_000, text="实拍", timing="sentence"),
            Transcript(source_asset_id=asset_obj.id, start_us=2_000_000, end_us=3_500_000, text="实拍", timing="sentence"),
        ]

    monkeypatch.setattr(providers, "transcribe", fake_transcribe)
    monkeypatch.setattr(providers, "read_secret", lambda name: secrets_map.get(name, ""))
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")

    llm_calls: list[dict] = []
    image_calls: list[tuple] = []
    img_counter = 0

    def intercept(kind, args, **kwargs):
        nonlocal img_counter
        if kind == "image_generation":
            img_counter += 1
            image_calls.append(args)
            return PNG_HDR + f"ai-backdrop-gen-{img_counter}".encode(), "image/png"
        if kind == "planner":
            llm_calls.append(args[2])
        return fake_network(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)

    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    base_req = dict(product="灯芯绒裤", sources=[dict(id=asset.id, confirmed=True, end=4500)], count=1, authorized=True)

    # Step A: Initial V1 creation (logs normal analyze/mix steps, generates 1 AI backdrop)
    r1 = client.post("/api/v1/finecut", json=base_req)
    assert r1.status_code == 202, r1.text
    assert worker.run_once()
    j1 = store.job(r1.json()["id"])
    assert j1["state"] == "succeeded", j1["error"]
    session_id = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][0]
    events1 = [ev["label"] for ev in store.cached("finecut-progress:" + j1["id"])["events"]]
    assert any(e.startswith("核验素材") for e in events1)
    assert any("剪辑与混音" in e for e in events1)
    assert len(image_calls) == 1
    assert probe_calls == 1, "V1 should reuse cached stream bounds without re-probing"

    # Step B: target="cover" -> CoverPatch fast-path (1 compact LLM call, no analyze/mix logs, reuses AI backdrop cache)
    llm_calls.clear()
    r2 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v1["id"], "target": "cover", "instructions": "重新生成封面",
    })
    assert r2.status_code == 202, r2.text
    assert worker.run_once()
    j2 = store.job(r2.json()["id"])
    assert j2["state"] == "succeeded", j2["error"]
    assert len(llm_calls) == 1
    req2_payload = llm_calls[0]
    assert "独立封面设计师" in req2_payload["messages"][0]["content"]
    assert "CoverPatch" in req2_payload["messages"][0]["content"]
    assert req2_payload.get("max_tokens") == 2000
    tool_names = [t["function"]["name"] for t in (req2_payload.get("tools") or [])]
    assert set(tool_names) == {"browse_contact_sheet", "inspect_action_strip"}
    events2 = [ev["label"] for ev in store.cached("finecut-progress:" + j2["id"])["events"]]
    assert any("规划封面" in e for e in events2)
    assert not any(e.startswith(("核验素材", "分析素材", "初筛素材")) for e in events2)
    assert not any("剪辑与混音" in e for e in events2)
    assert len(image_calls) == 1, "Same cover frame should reuse cached AI backdrop"
    v2 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v2["video_hash"] == v1["video_hash"]
    assert v2["cover_hash"] != v1["cover_hash"]

    # Step C: target="cover_redraw" -> 0 LLM calls, 0 ASR calls, works even without llm_api_key/asr_api_key, forces fresh AI image gen
    llm_calls.clear()
    asr_before_redraw = transcribe_calls
    secrets_map["llm_api_key"] = ""
    secrets_map["asr_api_key"] = ""
    r3 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v2["id"], "target": "cover_redraw", "instructions": "重绘底图",
    })
    assert r3.status_code == 202, r3.text
    assert worker.run_once()
    j3 = store.job(r3.json()["id"])
    assert j3["state"] == "succeeded", j3["error"]
    assert len(llm_calls) == 0, "cover_redraw must make 0 LLM calls"
    assert transcribe_calls == asr_before_redraw, "cover_redraw must not invoke transcribe"
    assert len(image_calls) == 2, "cover_redraw must bypass AI cover cache and regenerate backdrop"
    events3 = [ev["label"] for ev in store.cached("finecut-progress:" + j3["id"])["events"]]
    assert any("AI 净化重绘封面背景" in e for e in events3)
    assert not any(e.startswith(("核验素材", "分析素材", "初筛素材", "规划作品", "规划封面")) for e in events3)
    assert not any("剪辑与混音" in e for e in events3)
    v3 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v3["video_hash"] == v2["video_hash"]
    assert v3["cover_hash"] != v2["cover_hash"]
    assert probe_calls == 1, "Base revisions must keep hitting stream bounds cache"

    # Step D: non-cover base revision (target="subtitle") suppresses redundant analyze event logs
    secrets_map["llm_api_key"] = "test-llm"
    secrets_map["asr_api_key"] = "test-asr"
    r4 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v3["id"], "target": "subtitle", "instructions": "改一下字幕位置",
    })
    assert r4.status_code == 202, r4.text
    assert worker.run_once()
    j4 = store.job(r4.json()["id"])
    assert j4["state"] == "succeeded", j4["error"]
    events4 = [ev["label"] for ev in store.cached("finecut-progress:" + j4["id"])["events"]]
    assert not any(e.startswith(("核验素材", "分析素材", "素材 1", "初筛素材")) for e in events4)
    assert any("规划作品" in e for e in events4)

    # Step E: cover_redraw returns 422 when AI cover is disabled
    store.cache("finecut-settings", {"ai_cover_enabled": False})
    r5 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v3["id"], "target": "cover_redraw", "instructions": "重绘底图",
    })
    assert r5.status_code == 422


def test_agent_orchestrator_tools_and_skills_architecture_unit(tmp_path, monkeypatch):
    """FFmpeg-free end-to-end test of Skills CRUD/injection + Orchestrator Agent compound tool calls."""
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.core.config import Settings
    from app.core.domain import Asset, Transcript
    from app.finecut import media as fc_media
    from app.finecut import service as fc_service
    from app.finecut import vision as fc_vision
    from app.finecut.media import digest
    from app.worker import Worker
    from test_finecut import fake_network

    settings = Settings(tmp_path, "ffmpeg", "ffprobe")
    worker = Worker(settings)
    store = worker.store

    video_src = tmp_path / "agent_arch_sample.mp4"
    video_src.write_bytes(b"FAKE-MP4-AGENT-TOOLS-SKILLS")
    asset = Asset(
        id="ast_agent_arch_1",
        name="agent_arch_sample.mp4",
        path=str(video_src),
        sha256=digest(video_src),
        duration_us=5_000_000,
        width=720,
        height=1280,
        has_audio=True,
    )
    store.put("asset", asset.model_dump())
    store.put("config", {"id": "cloud", "config": dict(
        base_url="https://test.invalid", planner_model="fixture",
        asr_base_url="https://test.invalid", asr_model="fixture",
        image_base_url="https://img.invalid/v1", image_model="gpt-image-1",
        oss_bucket="test", oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
    )})

    monkeypatch.setattr(
        fc_service, "probe_stream_bounds",
        lambda path, _s: {"video_start_us": 0, "video_end_us": 5_000_000, "audio_start_us": 0},
    )
    fc_service._VERIFIED_FILE_DIGESTS.clear()
    fc_service._STREAM_BOUNDS_CACHE.clear()

    PNG_HDR = b"\x89PNG\r\n\x1a\n"
    JPG_HDR = b"\xff\xd8\xff\xe0"
    render_calls = 0

    def fake_frame(self, shot):
        p = self.root / f"frame_{shot.source}_{shot.start}.jpg"
        p.write_bytes(JPG_HDR + f"frame-{shot.source}-{shot.start}".encode())
        return p

    def fake_extract_clean(self, shot):
        p = self.root / f"clean_{shot.source}_{shot.start}.png"
        p.write_bytes(PNG_HDR + f"clean-{shot.source}-{shot.start}".encode())
        return p

    def fake_cover(self, cover, output, backdrop=None):
        bd_sig = digest(backdrop) if backdrop and Path(backdrop).is_file() else "local"
        Path(output).write_bytes(
            JPG_HDR + f"cover|{cover.title}|{cover.headline}|{cover.shot.start}|{bd_sig}".encode()
        )
        return Path(output)

    def fake_render(self, cut, track, out_dir, cover_backdrop=None):
        nonlocal render_calls
        render_calls += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        v = out_dir / "video.mp4"
        c = out_dir / "cover.jpg"
        v.write_bytes(
            b"VIDEO-" + cut.music.encode() + b"-" + cut.scenes[0].all_caption_text().encode()
        )
        self.cover(cut.cover, c, backdrop=cover_backdrop)
        self.voice_audible = True
        self.warnings = []
        return v, c

    monkeypatch.setattr(fc_media.Renderer, "frame", fake_frame)
    monkeypatch.setattr(fc_media.Renderer, "pick_sharp_cover_shot", lambda self, shot, **k: shot)
    monkeypatch.setattr(fc_media.Renderer, "extract_clean_cover_frame", fake_extract_clean)
    monkeypatch.setattr(fc_media.Renderer, "cover", fake_cover)
    monkeypatch.setattr(fc_media.Renderer, "render", fake_render)
    monkeypatch.setattr(fc_media.Renderer, "adapt", lambda self, cut: None)
    monkeypatch.setattr(fc_media.Renderer, "audible_mix", lambda self, video: True)
    monkeypatch.setattr(
        fc_vision, "scan_video_features",
        lambda *a, **k: {"visual_peaks": [], "silent_actions": [], "quality_summary": {}},
    )
    monkeypatch.setattr(
        providers, "transcribe",
        lambda asset_obj, *a, **k: [
            Transcript(source_asset_id=asset_obj.id, start_us=0, end_us=1_500_000, text="实拍", timing="sentence"),
            Transcript(source_asset_id=asset_obj.id, start_us=2_000_000, end_us=3_500_000, text="实拍", timing="sentence"),
        ],
    )
    monkeypatch.setattr(providers, "read_secret", lambda name: "test-secret")
    monkeypatch.setattr(providers, "upload_audio", lambda *a, **k: "https://test.invalid")

    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})

    # 1. Skills & Tools API CRUD + built-in override + reset
    tools_resp = client.get("/api/v1/finecut/tools")
    assert tools_resp.status_code == 200
    tool_names = {t["name"] for t in tools_resp.json()["tools"]}
    assert {"update_cover", "redraw_cover_backdrop", "update_publish_copy", "edit_scene_subtitles", "change_music", "recompose_full_cut", "load_skill"} <= tool_names

    skills_resp = client.get("/api/v1/finecut/skills")
    assert skills_resp.status_code == 200
    skills_payload = skills_resp.json()
    builtin_ids = {s["id"] for s in skills_payload["skills"]}
    assert {
        "product-seeding-flow",
        "apparel-live-selling",
        "fast-hook-short",
        "cover-editorial-studio",
        "copy-douyin-natural",
    } <= builtin_ids
    assert skills_payload["active_default_ids"] == [
        "product-seeding-flow",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]

    put_skill = client.put("/api/v1/finecut/skills/my-custom-cover", json={
        "name": "暖灰棚拍封面",
        "category": "cover",
        "description": "自定义暖灰极简封面风格",
        "body": "主标题限 8 字内，风格克制高级。",
        "ai_cover_prompt": "暖灰色高级极简水泥棚拍墙面，人物居中偏左，严禁文字。",
    })
    assert put_skill.status_code == 200, put_skill.text
    assert put_skill.json()["is_builtin"] is False

    # Persist custom cover skill as default, and verify partial default_skills update preserves music_dir
    seed_music = client.put("/api/v1/finecut/settings", json={"music_dir": str(tmp_path)})
    assert seed_music.status_code == 200
    assert seed_music.json()["music_dir"] == str(tmp_path)

    put_settings = client.put("/api/v1/finecut/settings", json={
        "default_skills": ["apparel-live-selling", "my-custom-cover", "copy-douyin-natural"],
    })
    assert put_settings.status_code == 200
    assert "my-custom-cover" in put_settings.json()["default_skills"]
    assert put_settings.json()["music_dir"] == str(tmp_path)

    clear_music = client.put("/api/v1/finecut/settings", json={"music_dir": ""})
    assert clear_music.status_code == 200
    assert clear_music.json()["music_dir"] == ""

    # 2. Seed V1 and verify custom cover skill's ai_cover_prompt & body were injected
    image_prompts: list[str] = []
    llm_system_prompts: list[str] = []
    agent_script_mode = {"mode": "none"}

    def intercept(kind, args, **kwargs):
        if kind == "image_generation":
            image_prompts.append(args[3])
            return PNG_HDR + f"ai-img-{len(image_prompts)}".encode(), "image/png"
        if kind == "planner":
            payload = args[2]
            msgs = payload["messages"]
            sys_txt = msgs[0]["content"]
            llm_system_prompts.append(sys_txt)
            if "智能精剪总控 Agent" in sys_txt:
                has_tool_reply = any(m.get("role") == "tool" for m in msgs)
                mode = agent_script_mode["mode"]
                if not has_tool_reply:
                    if mode == "copy_only":
                        resp = {"choices": [{"message": {
                            "content": "",
                            "tool_calls": [{
                                "id": "tc_copy_1",
                                "type": "function",
                                "function": {
                                    "name": "update_publish_copy",
                                    "arguments": json.dumps({
                                        "publish_title": "这条灯芯绒裤上身真显瘦",
                                        "publish_body": "宽松直筒修饰腿型，秋冬配毛衣和短羽绒都很利落。",
                                        "hashtags": ["#灯芯绒裤", "#秋冬穿搭", "#显瘦裤子"],
                                    }, ensure_ascii=False),
                                },
                            }],
                        }}]}
                    elif mode == "compound_cover_redraw_and_copy":
                        resp = {"choices": [{"message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_skill_1",
                                    "type": "function",
                                    "function": {
                                        "name": "load_skill",
                                        "arguments": json.dumps({"skill_id": "cover-bold-hook"}),
                                    },
                                },
                                {
                                    "id": "tc_redraw_1",
                                    "type": "function",
                                    "function": {
                                        "name": "redraw_cover_backdrop",
                                        "arguments": json.dumps({
                                            "start": 900,
                                            "style_hint": "冷调极简美术馆白墙背景",
                                        }, ensure_ascii=False),
                                    },
                                },
                                {
                                    "id": "tc_cover_1",
                                    "type": "function",
                                    "function": {
                                        "name": "update_cover",
                                        "arguments": json.dumps({
                                            "headline": "梨形显瘦灯芯绒",
                                            "subheadline": "实拍垂坠宽松不挑腿",
                                        }, ensure_ascii=False),
                                    },
                                },
                            ],
                        }}]}
                    elif mode == "subtitle_and_music":
                        resp = {"choices": [{"message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_sub_1",
                                    "type": "function",
                                    "function": {
                                        "name": "edit_scene_subtitles",
                                        "arguments": json.dumps({
                                            "edits": [{"scene_index": 1, "caption": "实拍显瘦版型"}],
                                        }, ensure_ascii=False),
                                    },
                                },
                                {
                                    "id": "tc_music_1",
                                    "type": "function",
                                    "function": {
                                        "name": "change_music",
                                        "arguments": json.dumps({"music": "breeze"}),
                                    },
                                },
                            ],
                        }}]}
                    else:
                        raise AssertionError(f"Unexpected mode: {mode}")
                else:
                    resp = {"choices": [{"message": {"content": json.dumps({
                        "changes": f"已完成 {mode} 修改",
                        "alternatives": [],
                        "question": "",
                    }, ensure_ascii=False)}}]}
                store = kwargs["store"]
                assert store.complete_cloud_operation(
                    kwargs["operation_id"], kwargs["cache_key"], {"status": "succeeded", "response": resp}
                )
                return resp
        return fake_network(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    base_req = dict(product="灯芯绒裤", sources=[dict(id=asset.id, confirmed=True, end=4500)], count=1, authorized=True)

    r1 = client.post("/api/v1/finecut", json=base_req)
    assert r1.status_code == 202, r1.text
    assert worker.run_once()
    j1 = store.job(r1.json()["id"])
    assert j1["state"] == "succeeded", j1["error"]
    assert any("暖灰色高级极简水泥棚拍墙面" in p for p in image_prompts), "Active cover skill ai_cover_prompt must be applied"
    assert any("主标题限 8 字内" in s for s in llm_system_prompts), "Active cover skill body must be injected into CREATE"
    session_id = r1.json()["payload"]["request"]["session"]
    v1 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][0]
    assert render_calls == 1 and len(image_prompts) == 1

    # 3. Agent target: copy-only edit -> 0 video re-render, 0 cover re-render, 0 AI image gen!
    agent_script_mode["mode"] = "copy_only"
    r2 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v1["id"], "target": "agent", "music": "keep", "instructions": "把发布标题改口语一点",
    })
    assert r2.status_code == 202, r2.text
    assert worker.run_once()
    j2 = store.job(r2.json()["id"])
    assert j2["state"] == "succeeded", j2["error"]
    v2 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v2["cut"]["publish_title"] == "这条灯芯绒裤上身真显瘦"
    assert v2["video_hash"] == v1["video_hash"], "Copy-only edit must reuse base video.mp4"
    assert v2["cover_hash"] == v1["cover_hash"], "Copy-only edit must reuse base cover.jpg"
    assert render_calls == 1 and len(image_prompts) == 1

    # 4. Agent target: compound load_skill + redraw_cover_backdrop (with style_hint) + update_cover -> 0 video re-render!
    agent_script_mode["mode"] = "compound_cover_redraw_and_copy"
    r3 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v2["id"], "target": "agent", "music": "keep", "instructions": "换个封面并重绘成冷调美术馆白墙",
    })
    assert r3.status_code == 202, r3.text
    assert worker.run_once()
    j3 = store.job(r3.json()["id"])
    assert j3["state"] == "succeeded", j3["error"]
    v3 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v3["video_hash"] == v2["video_hash"], "Cover+redraw agent edit must reuse base video.mp4"
    assert v3["cover_hash"] != v2["cover_hash"]
    assert v3["cut"]["cover"]["headline"] == "梨形显瘦灯芯绒"
    assert v3["cut"]["cover"]["shot"]["start"] == 900
    assert len(image_prompts) == 2 and "冷调极简美术馆白墙背景" in image_prompts[-1]
    assert render_calls == 1

    # 5. Agent target: compound edit_scene_subtitles + change_music -> re-renders video, keeps new music (not overwritten by music='keep')!
    agent_script_mode["mode"] = "subtitle_and_music"
    r4 = client.post("/api/v1/finecut", json={
        **base_req, "session": session_id, "base": v3["id"], "target": "agent", "music": "keep", "instructions": "第1镜字幕改短，顺便换成舒缓配乐",
    })
    assert r4.status_code == 202, r4.text
    assert worker.run_once()
    j4 = store.job(r4.json()["id"])
    assert j4["state"] == "succeeded", j4["error"]
    v4 = client.get(f"/api/v1/finecut/{session_id}").json()["versions"][-1]
    assert v4["cut"]["music"] == "breeze", "change_music must not be overwritten by request.music='keep'"
    assert v4["cut"]["scenes"][0]["caption"] == "实拍显瘦版型"
    assert render_calls == 2

    # 6. Delete custom skill cleanly
    del_resp = client.delete("/api/v1/finecut/skills/my-custom-cover")
    assert del_resp.status_code == 200 and del_resp.json()["deleted"] is True


def test_finecut_skill_upsert_preserves_file_default_distinct_from_user_default(tmp_path):
    """Editing a built-in default skill without explicit default_skills must preserve its file default,
    and file default must stay distinct from user-selected default_skills."""
    from fastapi.testclient import TestClient
    from app.api import create_app
    from app.core.config import Settings

    settings = Settings(tmp_path, "ffmpeg", "ffprobe")
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})

    # 1. Initially default_skills is empty; built-in defaults drive active_default_ids
    init_settings = client.get("/api/v1/finecut/settings")
    assert init_settings.status_code == 200
    assert init_settings.json()["default_skills"] == []

    init_skills = client.get("/api/v1/finecut/skills")
    assert init_skills.status_code == 200
    assert init_skills.json()["active_default_ids"] == [
        "product-seeding-flow",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]
    by_id = {s["id"]: s for s in init_skills.json()["skills"]}
    assert by_id["product-seeding-flow"]["default"] is True
    assert by_id["apparel-live-selling"]["default"] is False

    # 2. Override built-in product-seeding-flow omitting `default` -> must keep file default=True & active_default_ids
    override_resp = client.put("/api/v1/finecut/skills/product-seeding-flow", json={
        "name": "商品种草 · 自定义版",
        "category": "editing",
        "description": "修改后的种草流程",
        "body": "- 吸睛开头\n- 商品种草（已编辑）",
        "tags": ["种草", "自定义"],
    })
    assert override_resp.status_code == 200, override_resp.text
    ov = override_resp.json()
    assert ov["is_builtin"] is True
    assert ov["is_override"] is True
    assert ov["default"] is True

    after_override = client.get("/api/v1/finecut/skills").json()
    assert after_override["active_default_ids"] == [
        "product-seeding-flow",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]

    # 3. User selects apparel-live-selling as default_skills -> file defaults remain distinct from user default
    set_user_default = client.put("/api/v1/finecut/settings", json={
        "default_skills": ["apparel-live-selling", "cover-editorial-studio", "copy-douyin-natural"],
    })
    assert set_user_default.status_code == 200
    assert client.get("/api/v1/finecut/skills").json()["active_default_ids"] == [
        "apparel-live-selling",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]

    # Editing user-selected apparel-live-selling (omitting default) keeps its file default=False
    edit_apparel = client.put("/api/v1/finecut/skills/apparel-live-selling", json={
        "name": "服装直播带货 · 微调",
        "category": "editing",
        "description": "微调后的服装带货",
        "body": "- 开场钩子\n- 显瘦版型",
    })
    assert edit_apparel.status_code == 200
    assert edit_apparel.json()["default"] is False

    # Editing product-seeding-flow while apparel-live-selling is user default keeps product-seeding-flow file default=True
    edit_seeding_again = client.put("/api/v1/finecut/skills/product-seeding-flow", json={
        "name": "商品种草 · 再次微调",
        "category": "editing",
        "description": "再次微调",
        "body": "- 吸睛开头\n- 再次微调",
    })
    assert edit_seeding_again.status_code == 200
    assert edit_seeding_again.json()["default"] is True

    # Clearing user-selected default_skills falls back to file default product-seeding-flow (not apparel-live-selling)
    clear_user_default = client.put("/api/v1/finecut/settings", json={"default_skills": []})
    assert clear_user_default.status_code == 200
    assert client.get("/api/v1/finecut/skills").json()["active_default_ids"] == [
        "product-seeding-flow",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]

    # 4. Explicit default=False overrides file default (and active_default_ids does NOT fabricate apparel-live-selling);
    #    creating a new custom skill omitting default sets default=False; DELETE resets built-in override.
    explicit_false = client.put("/api/v1/finecut/skills/product-seeding-flow", json={
        "name": "商品种草 · 取消文件默认",
        "category": "editing",
        "description": "显式关闭文件默认",
        "body": "- 显式关闭文件默认",
        "default": False,
    })
    assert explicit_false.status_code == 200
    assert explicit_false.json()["default"] is False
    assert client.get("/api/v1/finecut/skills").json()["active_default_ids"] == [
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]

    new_custom = client.put("/api/v1/finecut/skills/my-brand-new-flow", json={
        "name": "自定义新流程",
        "category": "editing",
        "description": "新建无默认标记",
        "body": "- 自定义流程正文",
    })
    assert new_custom.status_code == 200
    assert new_custom.json()["is_builtin"] is False
    assert new_custom.json()["default"] is False

    reset_resp = client.delete("/api/v1/finecut/skills/product-seeding-flow")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["reset_to_builtin"] is True
    assert client.get("/api/v1/finecut/skills").json()["active_default_ids"] == [
        "product-seeding-flow",
        "cover-editorial-studio",
        "copy-douyin-natural",
    ]


def test_messages_and_tool_loop_enforce_json_contract_and_log_raw_preview(tmp_path, monkeypatch, caplog):
    import copy
    import logging
    from pydantic import BaseModel
    from app.core.storage import Store
    from app.finecut.agent import _extract_schema_json, messages

    class _MiniPlan(BaseModel):
        ok: bool
        note: str

    # 1. System prompt separates output contract cleanly and preserves role prefix
    built = messages(CREATE, _MiniPlan, {"hello": "world"}, [])
    sys_prompt = built[0]["content"]
    assert sys_prompt.startswith(CREATE)
    assert "\n\n【输出协议硬约束】\n" in sys_prompt
    assert "tool_calls" in sys_prompt
    assert "必须以 { 开头、以 } 结尾" in sys_prompt
    assert "尾逗号" in sys_prompt

    # 2. Direct schema extraction tolerates trailing commas and unescaped quotes inside strings
    parsed_escaped = _extract_schema_json(r'{"ok": true, "note": "保留\"原话\", } 和 , ]",}', _MiniPlan)
    assert parsed_escaped == _MiniPlan(ok=True, note='保留"原话", } 和 , ]')
    parsed_unescaped = _extract_schema_json('{"ok": true, "note": "保留"原话"字样，含, } 和 , ]",}', _MiniPlan)
    assert parsed_unescaped == _MiniPlan(ok=True, note='保留"原话"字样，含, } 和 , ]')

    # 3. Tool loop: post-tool-image prompt suppresses prose, and invalid raw response logs preview
    store = Store(tmp_path / "test.sqlite3")
    cfg = providers.CloudConfig(
        base_url="https://creator.example.com/v1",
        planner_model="gpt-5.6-sol",
        asr_base_url="https://dashscope.aliyuncs.com",
        asr_model="qwen-audio",
        oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        oss_bucket="bucket",
    )
    monkeypatch.setattr(providers, "read_secret", lambda name: "sk-test")
    job = store.enqueue("finecut", {"asset_id": "a1", "product_name": "外套", "config": cfg.model_dump(), "request": {}})
    job = store.claim("w1")
    assert job is not None
    ctx = type("Ctx", (), {
        "job": job,
        "store": store,
        "owner": "w1",
        "lost": False,
        "checkpoint": lambda self: None,
        "hash_checkpoint": lambda self, force=False: None,
    })()

    tiny_jpg = tmp_path / "frame.jpg"
    tiny_jpg.write_bytes(b"\xff\xd8\xff\xd9")

    seen_payloads: list[dict] = []
    scripted = [
        # Round 1: invoke visual tool returning an image
        {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "tc_1",
                        "type": "function",
                        "function": {
                            "name": "browse_contact_sheet",
                            "arguments": json.dumps({"source": 0, "start_ms": 0, "end_ms": 2000}),
                        },
                    }],
                },
            }],
        },
        # Round 2: model mistakenly outputs prose without JSON -> triggers correction 1/2 + warning log
        {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "我看到了第 1 镜和第 2 镜的画面，接下来准备开始整理方案。"},
            }],
        },
        # Correction 1/2: model outputs JSON with trailing comma -> succeeds on 1st correction
        {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": '{"ok": true, "note": "已按协议输出, }",}'},
            }],
        },
    ]

    def fake_net(kind, args, *, store, operation_id, cache_key, **kwargs):
        seen_payloads.append(copy.deepcopy(args[2]))
        resp = scripted.pop(0)
        store.complete_cloud_operation(operation_id, cache_key, {"status": "response_received", "response": resp})
        return resp

    monkeypatch.setattr(providers, "interruptible_network_call", fake_net)

    corrections: list[tuple[int, int, str]] = []
    agent = Agent(ctx, cfg, lambda event: None)
    with caplog.at_level(logging.WARNING, logger="app.finecut.agent"):
        result = agent.ask_with_tools(
            CREATE,
            _MiniPlan,
            {"k": "v"},
            [],
            tools_handler=lambda name, args: {
                "ok": True,
                "summary": "生成网格",
                "result": {"grid": "4x4"},
                "images": [("网格", tiny_jpg)],
            },
            max_rounds=3,
            max_corrections=2,
            on_correction=lambda used, total, fb: corrections.append((used, total, fb)),
        )

    assert result == _MiniPlan(ok=True, note="已按协议输出, }")
    assert len(seen_payloads) == 3
    assert len(corrections) == 1 and corrections[0][0] == 1

    # Verify post-tool-image user prompt in round 2 explicitly directs tool_calls OR raw JSON
    round2_user_msg = seen_payloads[1]["messages"][-1]
    assert round2_user_msg["role"] == "user"
    img_prompt_text = round2_user_msg["content"][0]["text"]
    assert "继续分析" not in img_prompt_text
    assert "tool_calls" in img_prompt_text
    assert "直接以 { 开头输出符合 Schema 的最终裸 JSON 对象" in img_prompt_text

    # Verify warning log includes raw_preview of the prose response
    warn_msgs = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
    assert any("raw_preview='我看到了第 1 镜和第 2 镜的画面" in msg and "finish_reason=stop" in msg for msg in warn_msgs)


def test_edit_scene_visuals_tool_and_recompose_retry_guard(tmp_path):
    from app.finecut import tools as fc_tools
    from app.finecut.agent import AGENT_ORCHESTRATOR, ProtocolDiagnosticError
    from app.finecut.protocol import SubShot

    # 1. Catalog and orchestrator prompt expose edit_scene_visuals
    catalog = {t["name"]: t for t in fc_tools.list_tool_catalog()}
    assert "edit_scene_visuals" in catalog
    assert catalog["edit_scene_visuals"]["kind"] == "action"
    assert catalog["edit_scene_visuals"]["label"] == "替换分镜画面"
    assert "edit_scene_visuals" in AGENT_ORCHESTRATOR

    # 2. Build a 2-scene cut (scene 1: pip, scene 2: single) with a lightweight Production stub
    cut = Cut(
        angle="显瘦卫衣",
        title="收腰卫衣实拍",
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=10000),
                duration=4000,
                layout="pip",
                panels=[
                    Shot(source=0, start=10000, focus_x=50, focus_y=50, zoom=1.05),
                    Shot(source=0, start=50000, focus_x=55, focus_y=45, zoom=1.25),
                ],
                caption="双向拉链可调节",
                badge="版型实拍",
                line="lower",
                evidence="句0实拍",
            ),
            Scene(
                voice=Shot(source=0, start=15000),
                duration=5000,
                layout="single",
                panels=[Shot(source=0, start=15000, focus_x=50, focus_y=50, zoom=1.05)],
                caption="衣长遮肚子和胯",
                line="lower",
                evidence="句1实拍",
            ),
        ],
        cover=Cover(shot=Shot(source=0, start=10000), title="收腰卫衣", line="lower"),
        changes="首版",
        alternatives=[],
    )

    recompose_calls = 0

    class _StubProd:
        def __init__(self):
            self.root = tmp_path
            self.settings = type("S", (), {"data_dir": tmp_path})()
            self.allowed = {0: Source(id="a1", start=0, end=200000, confirmed=True)}
            self.active_skills = []
            self.lines = {}

        def _require_allowed_range(self, source: int, start_ms: int, end_ms: int):
            scope = self.allowed.get(source)
            if not scope or not (scope.start <= start_ms < end_ms <= scope.end):
                raise ValueError(f"越界 {start_ms}..{end_ms}")
            return scope

        def recompose_cut_on_demand(self, instruction: str):
            nonlocal recompose_calls
            recompose_calls += 1
            raise ProtocolDiagnosticError("Proposal JSON 0 candidates", {"summary": "protocol error"})

    prod = _StubProd()
    draft = fc_tools.DraftSession(cut=cut.model_copy(deep=True))
    registry = fc_tools.build_production_registry(prod, draft)

    # 3. Surgical PiP panel_updates: replace ONLY panel_index=1 start & zoom; panel 0, voice, caption, scene 2 stay intact
    res = registry.dispatch("edit_scene_visuals", {
        "edits": [{
            "scene_index": 1,
            "panel_updates": [{"panel_index": 1, "start": 120000, "zoom": 1.35}],
        }],
    })
    assert res["ok"] is True
    assert res["result"]["edited_scenes"] == [1]
    assert draft.scenes_changed is True
    assert draft.cover_changed is False and draft.music_changed is False and draft.copy_changed is False
    assert draft.cut.scenes[0].panels[0].start == 10000
    assert draft.cut.scenes[0].panels[1].start == 120000
    assert draft.cut.scenes[0].panels[1].zoom == 1.35
    assert draft.cut.scenes[0].panels[1].focus_x == 55.0
    assert draft.cut.scenes[0].caption == "双向拉链可调节"
    assert draft.cut.scenes[1].panels[0].start == 15000

    # 4. Out-of-bounds start + duration rejected cleanly and recorded in failed_actions
    with pytest.raises(ValueError, match="越界或剩余时长不足"):
        registry.dispatch("edit_scene_visuals", {
            "edits": [{
                "scene_index": 1,
                "panel_updates": [{"panel_index": 1, "start": 198000}],
            }],
        })
    assert any("edit_scene_visuals" in msg for msg in draft.failed_actions)
    # Scene 1 panel 1 remains unchanged at 120000 after failed edit
    assert draft.cut.scenes[0].panels[1].start == 120000

    # 5. Sub-shot update on single scene 2 succeeds; invalid offset rejected
    res2 = registry.dispatch("edit_scene_visuals", {
        "edits": [{
            "scene_index": 2,
            "sub_shots": [{"offset_ms": 2000, "shot": {"source": 0, "start": 80000, "zoom": 1.3}}],
        }],
    })
    assert res2["ok"] is True
    assert len(draft.cut.scenes[1].sub_shots) == 1
    assert isinstance(draft.cut.scenes[1].sub_shots[0], SubShot)
    with pytest.raises(ValueError, match="超出分镜时长"):
        registry.dispatch("edit_scene_visuals", {
            "edits": [{
                "scene_index": 2,
                "sub_shots": [{"offset_ms": 6000, "shot": {"source": 0, "start": 80000}}],
            }],
        })

    # 6. recompose_full_cut retry guard stops after 1 failed attempt and captures error details
    draft2 = fc_tools.DraftSession(cut=cut.model_copy(deep=True))
    reg2 = fc_tools.build_production_registry(prod, draft2)
    with pytest.raises(ProtocolDiagnosticError):
        reg2.dispatch("recompose_full_cut", {"instruction": "整片重剪"})
    assert recompose_calls == 1
    assert draft2.last_error_details == {"summary": "protocol error"}
    with pytest.raises(ValueError, match="已停止重复重试"):
        reg2.dispatch("recompose_full_cut", {"instruction": "再次整片重剪"})
    assert recompose_calls == 1


def test_agent_version_summary_includes_panels_and_failed_action_fails_job(tmp_path, monkeypatch):
    from app.core.storage import Store
    from app.finecut import tools as fc_tools
    from app.finecut.agent import ProtocolDiagnosticError
    from app.finecut.protocol import SubShot

    store = Store(tmp_path / "test.sqlite3")
    cfg = providers.CloudConfig(
        base_url="https://creator.example.com/v1",
        planner_model="gpt-5.6-sol",
        asr_base_url="https://dashscope.aliyuncs.com",
        asr_model="qwen-audio",
        oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        oss_bucket="bucket",
    )
    cut = Cut(
        angle="显瘦卫衣",
        title="收腰卫衣",
        music="pulse",
        scenes=[
            Scene(
                voice=Shot(source=0, start=10000),
                duration=4000,
                layout="pip",
                panels=[
                    Shot(source=0, start=10000, focus_x=50, focus_y=50, zoom=1.05),
                    Shot(source=0, start=50000, focus_x=60, focus_y=40, zoom=1.2, tag="细节"),
                ],
                caption="双向拉链",
                line="lower",
                evidence="实拍",
            ),
            Scene(
                voice=Shot(source=0, start=15000),
                duration=4000,
                layout="single",
                panels=[Shot(source=0, start=15000)],
                sub_shots=[SubShot(offset_ms=1500, shot=Shot(source=0, start=70000, zoom=1.3))],
                caption="遮胯版型",
                line="lower",
                evidence="实拍",
            ),
        ],
        cover=Cover(shot=Shot(source=0, start=10000), title="收腰卫衣", line="lower"),
        changes="首版",
        alternatives=[],
    )
    prev_req = Request(
        product="收腰卫衣",
        sources=[Source(id="a1", start=0, end=120000, confirmed=True)],
        authorized=True,
    )
    prev_job = store.enqueue("finecut", {"request": prev_req.model_dump(), "config": cfg.model_dump()})
    prev_claimed = store.claim("w1")
    store.finish(prev_claimed["id"], "w1", "succeeded", result={"versions": ["v_base"]})
    store.put("finecut", {"id": "v_base", "work": "w1", "session": "s1", "base": "", "job": prev_job["id"], "cut": cut.model_dump()})
    req = Request(
        product="收腰卫衣",
        sources=[Source(id="a1", start=0, end=120000, confirmed=True)],
        target="agent",
        base="v_base",
        instructions="把分镜1的画中画换一下",
        authorized=True,
    )
    job = store.enqueue("finecut", {"request": req.model_dump(), "config": cfg.model_dump()})
    job = store.claim("w1")
    ctx = type("Ctx", (), {
        "job": job,
        "store": store,
        "owner": "w1",
        "lost": False,
        "checkpoint": lambda self: None,
        "hash_checkpoint": lambda self, force=False: None,
    })()
    settings = Settings(tmp_path, "ffmpeg", "ffprobe")
    prod = Production(ctx, settings)
    prod.original = cut
    prod.base = {"id": "v_base", "work": "w1", "cut": cut.model_dump()}
    prod.allowed = {0: req.sources[0]}

    # 1. Version summary exposes panels + sub_shots for surgical scene editing
    summary = prod._build_agent_version_summary()
    assert len(summary["scenes"][0]["panels"]) == 2
    assert summary["scenes"][0]["panels"][1] == {
        "panel_index": 1,
        "source": 0,
        "start": 50000,
        "focus_x": 60.0,
        "focus_y": 40.0,
        "zoom": 1.2,
        "push_in": 0.0,
        "tag": "细节",
    }
    assert summary["scenes"][1]["sub_shots"] == [{
        "offset_ms": 1500,
        "source": 0,
        "start": 70000,
        "focus_x": 50.0,
        "focus_y": 50.0,
        "zoom": 1.3,
    }]

    # 2. When agent makes no mutations because an action tool failed, Production.run() raises ProtocolDiagnosticError
    # instead of returning succeeded with a misleading "question"
    failed_draft = fc_tools.DraftSession(
        cut=cut.model_copy(deep=True),
        failed_actions=["recompose_full_cut: 云端连接失败"],
        last_error_details={"summary": "云端连接失败"},
    )
    failed_draft.cut.changes = "未完成修改：重剪服务返回云端连接失败，当前版本未改动。"
    monkeypatch.setattr(prod, "analyze", lambda: True)
    monkeypatch.setattr(prod, "propose_agent", lambda: (failed_draft, "请稍后重试", None))
    with pytest.raises(ProtocolDiagnosticError) as exc_info:
        prod.run()
    assert "未完成修改" in str(exc_info.value)
    assert exc_info.value.details == {"summary": "云端连接失败"}
    assert "question" not in prod.state or not prod.state["question"]








