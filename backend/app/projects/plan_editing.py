from __future__ import annotations

import json

from ..core.domain import Asset, Candidate, Clip, Plan, Product, Transcript
from ..core.storage import Store

MANUAL_ASR_TAG = "manual_asr"
_MAX_TAGS = 30
_MAX_EVIDENCE_CHARS = 4000


def _load_transcripts_by_asset(store: Store, asset_ids: set[str]) -> dict[str, list[Transcript]]:
    if not asset_ids:
        return {}
    ordered_ids = sorted(asset_ids)
    placeholders = ",".join("?" for _ in ordered_ids)
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT body FROM objects WHERE kind='transcript' AND ("
            f"json_extract(body,'$.segment.source_asset_id') IN ({placeholders}) "
            f"OR json_extract(body,'$.source_asset_id') IN ({placeholders})"
            ")",
            (*ordered_ids, *ordered_ids),
        ).fetchall()
    grouped: dict[str, list[Transcript]] = {asset_id: [] for asset_id in ordered_ids}
    for row in rows:
        raw = json.loads(row[0])
        segment = raw["segment"] if isinstance(raw, dict) and "segment" in raw else raw
        transcript = Transcript.model_validate(segment)
        if transcript.source_asset_id in grouped:
            grouped[transcript.source_asset_id].append(transcript)
    for sentences in grouped.values():
        sentences.sort(key=lambda item: (item.start_us, item.end_us))
    return grouped


def _evidence_for_span(transcripts: list[Transcript], start_us: int, end_us: int) -> str:
    matched = [
        sentence.text
        for sentence in transcripts
        if sentence.start_us < end_us and sentence.end_us > start_us
    ]
    return "\n".join(matched)[:_MAX_EVIDENCE_CHARS]


def _merged_manual_tags(existing: list[str] | None = None) -> list[str]:
    merged: list[str] = []
    for tag in [*(existing or []), MANUAL_ASR_TAG]:
        if tag and tag not in merged:
            merged.append(tag)
    return merged[:_MAX_TAGS]


def prepare_plan_for_save(store: Store, previous: Plan, body: Plan) -> Plan:
    """Validate manual/expanded clips against the current project and materialize new Candidates.

    - New clips inserted from full ASR (empty or unknown candidate_id) receive a new Candidate.
    - Clips expanded beyond their original Candidate boundaries receive a new Candidate so older
      plan revisions keep referencing the original Candidate intact.
    - Clips staying within their original Candidate boundaries keep their original candidate_id.
    """
    previous_plan = previous if isinstance(previous, Plan) else Plan.model_validate(previous)
    if not body.clips:
        raise ValueError("方案至少需要保留 1 个片段")
    if body.product_id != previous_plan.product_id:
        raise ValueError("方案商品归属不一致，不允许跨商品修改")

    try:
        product = Product.model_validate(store.get("product", body.product_id))
    except KeyError:
        raise ValueError("方案引用的商品不存在") from None
    if not product.confirmed:
        raise ValueError("方案必须引用已确认商品")

    allowed_asset_ids = {clip.source_asset_id for clip in previous_plan.clips}
    if not allowed_asset_ids:
        raise ValueError("原方案缺少有效源素材引用")

    assets: dict[str, Asset] = {}
    for asset_id in allowed_asset_ids:
        try:
            assets[asset_id] = Asset.model_validate(store.get("asset", asset_id))
        except KeyError:
            raise ValueError("方案引用的源素材不存在") from None

    transcripts_by_asset = _load_transcripts_by_asset(store, allowed_asset_ids)

    candidate_cache: dict[str, Candidate | None] = {}

    def load_candidate(candidate_id: str) -> Candidate | None:
        if candidate_id in candidate_cache:
            return candidate_cache[candidate_id]
        try:
            candidate = Candidate.model_validate(store.get("candidate", candidate_id))
        except KeyError:
            candidate = None
        candidate_cache[candidate_id] = candidate
        return candidate

    new_candidates: list[Candidate] = []
    updated_clips: list[Clip] = []

    for clip in body.clips:
        if clip.source_asset_id not in allowed_asset_ids:
            raise ValueError("方案包含非当前项目的源素材片段")
        asset = assets[clip.source_asset_id]
        if not (0 <= clip.source_start_us < clip.source_end_us <= asset.duration_us):
            raise ValueError("切点区间无效或超出源素材时长")

        candidate_id = clip.candidate_id.strip()
        existing = load_candidate(candidate_id) if candidate_id else None

        if existing is None:
            evidence = _evidence_for_span(
                transcripts_by_asset.get(clip.source_asset_id, []),
                clip.source_start_us,
                clip.source_end_us,
            )
            created = Candidate(
                product_id=body.product_id,
                source_asset_id=clip.source_asset_id,
                start_us=clip.source_start_us,
                end_us=clip.source_end_us,
                tags=[MANUAL_ASR_TAG],
                reason="手动从全量 ASR 插入",
                evidence=evidence,
                quality=1.0,
            )
            new_candidates.append(created)
            updated_clips.append(clip.model_copy(update={"candidate_id": created.id}))
            continue

        if existing.product_id != body.product_id:
            raise ValueError("方案包含未归属或其他款式片段")
        if existing.source_asset_id != clip.source_asset_id:
            raise ValueError("切片来源与候选片段不一致")

        if clip.source_start_us < existing.start_us or clip.source_end_us > existing.end_us:
            evidence = _evidence_for_span(
                transcripts_by_asset.get(clip.source_asset_id, []),
                clip.source_start_us,
                clip.source_end_us,
            ) or existing.evidence
            expanded = Candidate(
                product_id=body.product_id,
                source_asset_id=clip.source_asset_id,
                start_us=clip.source_start_us,
                end_us=clip.source_end_us,
                tags=_merged_manual_tags(existing.tags),
                reason=existing.reason or "手动扩展 ASR 片段",
                evidence=evidence,
                quality=existing.quality,
            )
            new_candidates.append(expanded)
            updated_clips.append(clip.model_copy(update={"candidate_id": expanded.id}))
        else:
            updated_clips.append(clip.model_copy(update={"candidate_id": existing.id}))

    for candidate in new_candidates:
        store.put("candidate", candidate.model_dump())

    cursor = 0
    normalized_clips: list[Clip] = []
    for clip in updated_clips:
        normalized_clips.append(clip.model_copy(update={"timeline_start_us": cursor}))
        cursor += clip.source_end_us - clip.source_start_us

    valid_subtitles = [subtitle for subtitle in body.subtitles if subtitle.end_us <= cursor]
    return Plan.model_validate(
        {
            **body.model_dump(),
            "clips": [clip.model_dump() for clip in normalized_clips],
            "subtitles": [subtitle.model_dump() for subtitle in valid_subtitles],
        }
    )
