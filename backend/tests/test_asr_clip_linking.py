from __future__ import annotations

from pathlib import Path

import pytest

from app.core.domain import Asset, Candidate, Canvas, Clip, Plan, Product, Transcript, new_id
from app.core.storage import Store
from app.media.editing import remap_subtitles, validate_plan
from app.projects.plan_editing import MANUAL_ASR_TAG, prepare_plan_for_save


def _seed_project(tmp_path: Path):
    store = Store(tmp_path / "app.db")
    asset = Asset(
        id="asset_main",
        path="main.mp4",
        name="针织开衫.mp4",
        sha256="a" * 64,
        duration_us=30_000_000,
        width=1080,
        height=1920,
        has_audio=True,
    )
    other_asset = Asset(
        id="asset_other",
        path="other.mp4",
        name="其他视频.mp4",
        sha256="b" * 64,
        duration_us=25_000_000,
        width=1080,
        height=1920,
        has_audio=True,
    )
    product = Product(id="product_main", name="奶黄千层开衫", confirmed=True)
    other_product = Product(id="product_other", name="其他款式", confirmed=True)
    unconfirmed_product = Product(id="product_unconfirmed", name="未确认款式", confirmed=False)

    transcripts = [
        Transcript(source_asset_id=asset.id, start_us=0, end_us=4_000_000, text="今天给大家看这件开衫。"),
        Transcript(source_asset_id=asset.id, start_us=4_000_000, end_us=9_000_000, text="上身非常显瘦不臃肿。"),
        Transcript(source_asset_id=asset.id, start_us=9_000_000, end_us=14_000_000, text="面料软糯亲肤不扎人。"),
        Transcript(source_asset_id=asset.id, start_us=14_000_000, end_us=20_000_000, text="袖口收边很利落。"),
        Transcript(source_asset_id=asset.id, start_us=20_000_000, end_us=26_000_000, text="单穿叠穿都很百搭。"),
    ]

    cand_a = Candidate(
        id="cand_a",
        product_id=product.id,
        source_asset_id=asset.id,
        start_us=4_000_000,
        end_us=9_000_000,
        tags=["fit"],
        reason="卖点清晰",
        evidence="上身非常显瘦不臃肿。",
        quality=0.9,
    )
    cand_b = Candidate(
        id="cand_b",
        product_id=product.id,
        source_asset_id=asset.id,
        start_us=14_000_000,
        end_us=20_000_000,
        tags=["detail"],
        reason="细节展示",
        evidence="袖口收边很利落。",
        quality=0.85,
    )
    cand_other_product = Candidate(
        id="cand_other_product",
        product_id=other_product.id,
        source_asset_id=asset.id,
        start_us=0,
        end_us=4_000_000,
        tags=["fit"],
        evidence="其他商品片段",
        quality=0.7,
    )
    cand_other_asset = Candidate(
        id="cand_other_asset",
        product_id=product.id,
        source_asset_id=other_asset.id,
        start_us=0,
        end_us=4_000_000,
        tags=["fit"],
        evidence="其他视频片段",
        quality=0.7,
    )

    store.put("asset", asset.model_dump())
    store.put("asset", other_asset.model_dump())
    store.put("product", product.model_dump())
    store.put("product", other_product.model_dump())
    store.put("product", unconfirmed_product.model_dump())
    for cand in (cand_a, cand_b, cand_other_product, cand_other_asset):
        store.put("candidate", cand.model_dump())
    for sentence in transcripts:
        store.put("transcript", {"id": new_id("transcript"), "segment": sentence.model_dump()})

    previous = Plan(
        id="plan_1",
        product_id=product.id,
        revision=1,
        canvas=Canvas(width=1080, height=1920, fps=30),
        clips=[
            Clip(
                source_asset_id=asset.id,
                source_start_us=cand_a.start_us,
                source_end_us=cand_a.end_us,
                timeline_start_us=0,
                candidate_id=cand_a.id,
            ),
            Clip(
                source_asset_id=asset.id,
                source_start_us=cand_b.start_us,
                source_end_us=cand_b.end_us,
                timeline_start_us=5_000_000,
                candidate_id=cand_b.id,
            ),
        ],
    )
    store.put("plan", previous.model_dump())
    return store, asset, other_asset, product, other_product, unconfirmed_product, transcripts, cand_a, cand_b, previous


def _validate_with_store(store: Store, plan: Plan):
    product = Product.model_validate(store.get("product", plan.product_id))
    assets = {clip.source_asset_id: Asset.model_validate(store.get("asset", clip.source_asset_id)) for clip in plan.clips}
    candidates = {clip.candidate_id: Candidate.model_validate(store.get("candidate", clip.candidate_id)) for clip in plan.clips}
    validate_plan(plan, product, candidates, assets)
    return candidates


def test_insert_new_asr_sentence_creates_candidate_and_validates(tmp_path: Path):
    store, asset, _, product, _, _, transcripts, cand_a, cand_b, previous = _seed_project(tmp_path)

    body = previous.model_copy(
        update={
            "clips": [
                previous.clips[0],
                previous.clips[1],
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=20_000_000,
                    source_end_us=26_000_000,
                    timeline_start_us=11_000_000,
                    candidate_id="",
                    audio_gain_db=0,
                ),
            ]
        }
    )

    prepared = prepare_plan_for_save(store, previous, body)
    candidates = _validate_with_store(store, prepared)

    assert prepared.clips[0].candidate_id == cand_a.id
    assert prepared.clips[1].candidate_id == cand_b.id
    new_cand_id = prepared.clips[2].candidate_id
    assert new_cand_id
    assert new_cand_id not in {cand_a.id, cand_b.id}

    created = candidates[new_cand_id]
    assert created.product_id == product.id
    assert created.source_asset_id == asset.id
    assert created.start_us == 20_000_000
    assert created.end_us == 26_000_000
    assert created.tags == [MANUAL_ASR_TAG]
    assert created.quality == 1.0
    assert created.evidence == "单穿叠穿都很百搭。"

    subtitles = remap_subtitles(prepared.clips, transcripts)
    assert [s.text for s in subtitles] == [
        "上身非常显瘦不臃肿。",
        "袖口收边很利落。",
        "单穿叠穿都很百搭。",
    ]
    assert subtitles[-1].start_us == 11_000_000
    assert subtitles[-1].end_us == 17_000_000


def test_expand_existing_clip_creates_new_candidate_and_preserves_original(tmp_path: Path):
    store, asset, _, product, _, _, transcripts, cand_a, cand_b, previous = _seed_project(tmp_path)

    # Expand clip 0 forward (to 0) and backward (to 14s), while leaving clip 1 unchanged.
    body = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=14_000_000,
                    timeline_start_us=0,
                    candidate_id=cand_a.id,
                ),
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=cand_b.start_us,
                    source_end_us=cand_b.end_us,
                    timeline_start_us=14_000_000,
                    candidate_id=cand_b.id,
                ),
            ]
        }
    )

    prepared = prepare_plan_for_save(store, previous, body)
    candidates = _validate_with_store(store, prepared)

    expanded_id = prepared.clips[0].candidate_id
    assert expanded_id != cand_a.id
    assert prepared.clips[1].candidate_id == cand_b.id
    assert prepared.clips[1].timeline_start_us == 14_000_000

    # Original candidate must remain completely untouched for older plan revisions.
    original_cand = Candidate.model_validate(store.get("candidate", cand_a.id))
    assert original_cand.start_us == 4_000_000
    assert original_cand.end_us == 9_000_000
    assert original_cand.evidence == "上身非常显瘦不臃肿。"
    assert original_cand.tags == ["fit"]

    # New candidate covers the expanded span and inherits tags + manual_asr.
    expanded_cand = candidates[expanded_id]
    assert expanded_cand.product_id == product.id
    assert expanded_cand.source_asset_id == asset.id
    assert expanded_cand.start_us == 0
    assert expanded_cand.end_us == 14_000_000
    assert expanded_cand.tags == ["fit", MANUAL_ASR_TAG]
    assert expanded_cand.evidence == "今天给大家看这件开衫。\n上身非常显瘦不臃肿。\n面料软糯亲肤不扎人。"

    subtitles = remap_subtitles(prepared.clips, transcripts)
    assert [s.text for s in subtitles] == [
        "今天给大家看这件开衫。",
        "上身非常显瘦不臃肿。",
        "面料软糯亲肤不扎人。",
        "袖口收边很利落。",
    ]
    assert subtitles[0].start_us == 0
    assert subtitles[2].end_us == 14_000_000
    assert subtitles[3].start_us == 14_000_000
    assert subtitles[3].end_us == 20_000_000


def test_unchanged_or_trimmed_clips_reuse_existing_candidates(tmp_path: Path):
    store, asset, _, _, _, _, _, cand_a, cand_b, previous = _seed_project(tmp_path)
    before_count = len(store.list("candidate", limit=100))

    # Trim clip 0 inside cand_a bounds and keep clip 1 identical.
    body = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=4_500_000,
                    source_end_us=8_500_000,
                    timeline_start_us=0,
                    candidate_id=cand_a.id,
                ),
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=cand_b.start_us,
                    source_end_us=cand_b.end_us,
                    timeline_start_us=4_000_000,
                    candidate_id=cand_b.id,
                ),
            ]
        }
    )

    prepared = prepare_plan_for_save(store, previous, body)
    _validate_with_store(store, prepared)

    after_count = len(store.list("candidate", limit=100))
    assert after_count == before_count
    assert [clip.candidate_id for clip in prepared.clips] == [cand_a.id, cand_b.id]


def test_rejects_cross_product_cross_asset_out_of_bounds_and_empty_clips(tmp_path: Path):
    store, asset, other_asset, _, other_product, unconfirmed_product, _, cand_a, _, previous = _seed_project(tmp_path)
    before_count = len(store.list("candidate", limit=100))

    # 1. Empty clips list
    empty_plan = previous.model_copy(update={"clips": []})
    with pytest.raises(ValueError, match="至少"):
        prepare_plan_for_save(store, previous, empty_plan)

    # 2. Plan switches product_id
    other_product_plan = previous.model_copy(update={"product_id": other_product.id})
    with pytest.raises(ValueError, match="商品"):
        prepare_plan_for_save(store, previous, other_product_plan)

    # 3. Clip references a candidate belonging to another product
    cross_product_cand_plan = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=0,
                    candidate_id="cand_other_product",
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="款式|商品"):
        prepare_plan_for_save(store, previous, cross_product_cand_plan)

    # 4. Clip injects a different source asset not in previous plan
    cross_asset_plan = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=other_asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=0,
                    candidate_id="",
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="源素材"):
        prepare_plan_for_save(store, previous, cross_asset_plan)

    # 5. Clip uses candidate whose source_asset_id differs from clip's source_asset_id
    mismatched_cand_asset_plan = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=0,
                    candidate_id="cand_other_asset",
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="不一致"):
        prepare_plan_for_save(store, previous, mismatched_cand_asset_plan)

    # 6. Clip exceeds asset duration
    exceed_duration_plan = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=cand_a.start_us,
                    source_end_us=asset.duration_us + 1_000_000,
                    timeline_start_us=0,
                    candidate_id=cand_a.id,
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="超出源素材时长"):
        prepare_plan_for_save(store, previous, exceed_duration_plan)

    # 7. Unconfirmed product
    unconfirmed_prev = previous.model_copy(update={"product_id": unconfirmed_product.id})
    with pytest.raises(ValueError, match="已确认商品"):
        prepare_plan_for_save(store, unconfirmed_prev, unconfirmed_prev)

    # Atomicity check: failed validations must not leak orphan candidates into store.
    assert len(store.list("candidate", limit=100)) == before_count


def test_unknown_candidate_id_and_atomic_validation_and_delete_plan_cleanup(tmp_path: Path):
    from app.projects.service import delete_plan

    store, asset, other_asset, _, _, _, _, cand_a, cand_b, previous = _seed_project(tmp_path)
    before_count = len(store.list("candidate", limit=100))

    # Mix a valid new manual clip followed by an invalid cross-asset clip: must not leak any candidate.
    mixed_invalid = previous.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=0,
                    candidate_id="manual_temp_1",
                ),
                Clip(
                    source_asset_id=other_asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=4_000_000,
                    candidate_id="",
                ),
            ]
        }
    )
    with pytest.raises(ValueError, match="源素材"):
        prepare_plan_for_save(store, previous, mixed_invalid)
    assert len(store.list("candidate", limit=100)) == before_count

    # Unknown non-empty candidate_id is treated as a newly inserted manual clip.
    body = previous.model_copy(
        update={
            "clips": [
                previous.clips[0],
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=4_000_000,
                    timeline_start_us=5_000_000,
                    candidate_id="manual_temp_1",
                ),
            ]
        }
    )
    prepared = prepare_plan_for_save(store, previous, body)
    _validate_with_store(store, prepared)
    manual_id = prepared.clips[1].candidate_id
    assert manual_id != "manual_temp_1"
    store.next_revision("plan", previous.id, prepared.model_dump(), expected_revision=previous.revision)

    # Deleting the plan cleans up the original and manually created candidates exclusive to this plan.
    delete_plan(store, previous.id, tmp_path)
    for removed_id in (cand_a.id, cand_b.id, manual_id):
        with pytest.raises(KeyError):
            store.get("candidate", removed_id)


def test_patch_plan_api_supports_expand_and_insert_from_asr(tmp_path: Path):
    from fastapi.testclient import TestClient

    from app.api import create_app
    from app.core.config import Settings

    settings = Settings(tmp_path / "api_data")
    app = create_app(settings, token="test-token")
    store = app.state.store

    asset = Asset(
        id="asset_api_1",
        path=str(tmp_path / "clip.mp4"),
        sha256="c" * 64,
        name="clip.mp4",
        duration_us=30_000_000,
        width=1080,
        height=1920,
        has_audio=True,
    )
    store.put("asset", asset.model_dump())
    product = Product(id="prod_api_1", name="针织衫", confirmed=True)
    store.put("product", product.model_dump())
    sentences = [
        Transcript(source_asset_id=asset.id, start_us=0, end_us=4_000_000, text="第一句开场。"),
        Transcript(source_asset_id=asset.id, start_us=4_000_000, end_us=9_000_000, text="第二句版型显瘦。"),
        Transcript(source_asset_id=asset.id, start_us=9_000_000, end_us=14_000_000, text="第三句面料柔软。"),
    ]
    for idx, seg in enumerate(sentences):
        store.put("transcript", {"id": f"tr_api_{idx}", "segment": seg.model_dump()})
    cand = Candidate(
        id="cand_api_1",
        product_id=product.id,
        source_asset_id=asset.id,
        start_us=4_000_000,
        end_us=9_000_000,
        tags=["fit"],
        quality=0.9,
        evidence="第二句版型显瘦。",
    )
    store.put("candidate", cand.model_dump())
    plan = Plan(
        id="plan_api_1",
        revision=1,
        product_id=product.id,
        canvas=Canvas(width=1080, height=1920, fps=30),
        clips=[
            Clip(
                source_asset_id=asset.id,
                source_start_us=4_000_000,
                source_end_us=9_000_000,
                timeline_start_us=0,
                candidate_id=cand.id,
            )
        ],
    )
    store.put("plan", plan.model_dump(), revision=1)

    updated = plan.model_copy(
        update={
            "clips": [
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=0,
                    source_end_us=9_000_000,
                    timeline_start_us=0,
                    candidate_id=cand.id,
                ),
                Clip(
                    source_asset_id=asset.id,
                    source_start_us=9_000_000,
                    source_end_us=14_000_000,
                    timeline_start_us=9_000_000,
                    candidate_id="",
                ),
            ]
        }
    )
    with TestClient(app) as client:
        res = client.patch(
            f"/api/v1/plans/{plan.id}",
            json=updated.model_dump(),
            headers={"X-Session-Token": "test-token"},
        )
        assert res.status_code == 200, res.text
        saved = res.json()
        assert saved["revision"] == 2
        assert len(saved["clips"]) == 2
        assert saved["clips"][0]["candidate_id"] != cand.id
        assert saved["clips"][1]["candidate_id"]
        assert [s["text"] for s in saved["subtitles"]] == [
            "第一句开场。",
            "第二句版型显瘦。",
            "第三句面料柔软。",
        ]

