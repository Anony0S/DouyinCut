"""Local-only product boundary hints. Absence of a cue never proves identity."""
import json
import re


# Only ignore an explicit negative observation, never a whole evidence paragraph.
_NO_SWITCH = re.compile(
    r"(?:^|[，。；、：,;:\n])\s*(?:全程|全片|前后|画面中?|视频中?|各帧)?\s*(?:均|都)?"
    r"(?:未见|未发现|未观察到|没有发现|没有出现|没有|无)\s*(?:明显的?)?"
    r"(?:换款|错款)(?:或错款)?(?:的?迹象|情况|现象)?(?=\s*(?:[，。；、,;.\n]|$))"
)


def inspection_conflict(evidence: str) -> bool:
    remaining = _NO_SWITCH.sub(" ", evidence)
    return bool(re.search(r"换款|错款|不同款|款式存疑|无法确认同款", remaining))


def boundary(lines):
    lines = sorted(set(tuple(row) for row in lines))
    for i, (start, _, text) in enumerate(lines):
        nearby = "".join(t for a, _, t in lines[i:i+6] if a < start + 10000)
        if re.search(r"下一款|换款|换下一件|换一款|过一个新款|接下来这款", text):
            return start
        # Closing announcements alone are common well before the end of a pitch.
        if (re.search("过掉|过款", text) and len(re.findall("过掉|过款", nearby)) >= 2
                and re.search("其他的?链接|下一个链接|换一件", nearby)):
            return start
        if re.search("有.{0,5}款|有没有|想看", text) and re.search("给你找|找一找|找一下", nearby):
            return start
    return None


def inspect_range(store, asset, source):
    lines = []
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT json_extract(body,'$.segment') FROM objects WHERE kind='transcript' "
            "AND json_extract(body,'$.segment.source_asset_id')=?", (asset.id,))
        segments = [json.loads(row[0]) for row in rows]
        for row in conn.execute(
                "SELECT body FROM cache WHERE key LIKE ? AND json_extract(body,'$.status')='succeeded'",
                (f"qwen-audio-v1:{asset.sha256}:%",)):
            segments.extend(json.loads(row[0]).get("segments", []))
    for item in segments:
        if item.get("timing") != "sentence":
            continue
        start, end = item["start_us"] // 1000, item["end_us"] // 1000
        if start < source.end and end > source.start:
            lines.append((start, end, item["text"]))
    return dict(boundary=boundary(lines), has_speech=bool(lines))


def require_confirmed(store, assets, sources):
    # Finecut v2 removes the mandatory pre-cut checkbox gate; only block when
    # existing transcripts explicitly hit a product-switch cue, with a suggested trim point.
    for i, source in enumerate(sources):
        end = inspect_range(store, assets[i], source)["boundary"]
        if end is not None:
            raise ValueError(
                f"素材 {i+1} 在 {end/1000:.3f} 秒附近疑似换款，建议将结束时间裁至 {end/1000:.1f} 秒以内"
            )
