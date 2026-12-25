"""Declarative Skills loader & registry for Finecut Agent.

Built-in skills live as Markdown files with simple YAML-like frontmatter under
`backend/app/finecut/skills/*.md`. User-created skills (or overrides of built-in
skills) live under `<data_dir>/finecut/skills/*.md` using the exact same format.

Hard safety/protocol invariants (JSON schemas, verified speech indices, time bounds,
price/claim checks) stay in Python code; Skills control creative workflows, editing
pacing, cover aesthetics, AI cover backdrop styles, and copywriting preferences.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

SKILL_CATEGORIES = ("editing", "cover", "copy")
SKILL_CATEGORY_LABELS = {
    "editing": "剪辑流程",
    "cover": "封面美学",
    "copy": "发布文案",
}
_SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "skills"


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    category: str
    description: str
    body: str
    default: bool = False
    ai_cover_prompt: str = ""
    is_builtin: bool = True
    is_override: bool = False
    source_path: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "category_label": SKILL_CATEGORY_LABELS.get(self.category, self.category),
            "description": self.description,
            "body": self.body,
            "default": self.default,
            "ai_cover_prompt": self.ai_cover_prompt,
            "is_builtin": self.is_builtin,
            "is_override": self.is_override,
            "tags": list(self.tags),
        }

    def summary_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "description": self.description,
        }


def validate_skill_id(skill_id: str) -> str:
    cleaned = (skill_id or "").strip().lower()
    if not _SKILL_ID_RE.match(cleaned):
        raise ValueError("Skill ID 须为 2–64 位小写字母、数字、下划线或短横线，且以字母或数字开头")
    return cleaned


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    text = raw.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text.strip()
    lines = text.splitlines()
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, text.strip()

    meta: dict[str, str] = {}
    i = 1
    while i < end_idx:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in line:
            i += 1
            continue
        key, _, val = line.partition(":")
        key = key.strip().lower()
        val = val.strip()
        if val in ("|", "|-", ">", ">-"):
            block_lines: list[str] = []
            i += 1
            while i < end_idx and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block_lines.append(lines[i][2:] if lines[i].startswith("  ") else lines[i].lstrip("\t"))
                i += 1
            meta[key] = "\n".join(block_lines).strip()
            continue
        if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
            val = val[1:-1]
        meta[key] = val
        i += 1

    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _serialize_skill_markdown(
    *,
    skill_id: str,
    name: str,
    category: str,
    description: str,
    body: str,
    default: bool = False,
    ai_cover_prompt: str = "",
    tags: list[str] | tuple[str, ...] = (),
) -> str:
    def _quote(v: str) -> str:
        safe = (v or "").replace("\r", " ").replace("\n", " ").replace('"', '\\"').strip()
        return f'"{safe}"'

    lines = [
        "---",
        f"id: {skill_id}",
        f"name: {_quote(name)}",
        f"category: {category}",
        f"description: {_quote(description)}",
        f"default: {'true' if default else 'false'}",
    ]
    clean_tags = [re.sub(r"[\r\n,]+", "", str(t)).strip() for t in (tags or ()) if str(t).strip()]
    if clean_tags:
        lines.append(f"tags: {', '.join(clean_tags[:8])}")
    clean_prompt = (ai_cover_prompt or "").strip()
    if clean_prompt:
        lines.append("ai_cover_prompt: |")
        for pline in clean_prompt.splitlines():
            lines.append(f"  {pline}")
    lines.append("---")
    lines.append("")
    lines.append((body or "").strip())
    lines.append("")
    return "\n".join(lines)


def _load_skill_file(path: Path, *, is_builtin: bool, is_override: bool = False) -> Skill | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _parse_frontmatter(raw)
    raw_id = (meta.get("id") or path.stem).strip().lower()
    if not _SKILL_ID_RE.match(raw_id):
        return None
    category = (meta.get("category") or "editing").strip().lower()
    if category not in SKILL_CATEGORIES:
        category = "editing"
    name = (meta.get("name") or raw_id).strip()[:80]
    description = (meta.get("description") or name).strip()[:240]
    default = meta.get("default", "").strip().lower() in ("true", "1", "yes")
    ai_cover_prompt = (meta.get("ai_cover_prompt") or "").strip()[:3000]
    raw_tags = meta.get("tags", "")
    tags = tuple(t.strip() for t in raw_tags.split(",") if t.strip())[:8]
    return Skill(
        id=raw_id,
        name=name,
        category=category,
        description=description,
        body=body[:8000],
        default=default,
        ai_cover_prompt=ai_cover_prompt,
        is_builtin=is_builtin,
        is_override=is_override,
        source_path=str(path),
        tags=tags,
    )


def user_skills_dir(data_dir: Path | None) -> Path | None:
    if data_dir is None:
        return None
    return Path(data_dir) / "finecut" / "skills"


def list_skills(data_dir: Path | None = None) -> list[Skill]:
    """Return merged built-in and user skills (user files override same-id built-ins)."""
    builtins: dict[str, Skill] = {}
    if BUILTIN_SKILLS_DIR.is_dir():
        for path in sorted(BUILTIN_SKILLS_DIR.glob("*.md")):
            skill = _load_skill_file(path, is_builtin=True)
            if skill:
                builtins[skill.id] = skill

    merged = dict(builtins)
    udir = user_skills_dir(data_dir)
    if udir and udir.is_dir():
        for path in sorted(udir.glob("*.md")):
            is_override = path.stem.lower() in builtins
            skill = _load_skill_file(path, is_builtin=is_override, is_override=is_override)
            if skill:
                if skill.id in builtins:
                    skill = Skill(
                        id=skill.id,
                        name=skill.name,
                        category=skill.category,
                        description=skill.description,
                        body=skill.body,
                        default=skill.default,
                        ai_cover_prompt=skill.ai_cover_prompt,
                        is_builtin=True,
                        is_override=True,
                        source_path=skill.source_path,
                        tags=skill.tags,
                    )
                merged[skill.id] = skill

    cat_order = {cat: idx for idx, cat in enumerate(SKILL_CATEGORIES)}
    return sorted(
        merged.values(),
        key=lambda s: (cat_order.get(s.category, 99), not s.default, not s.is_builtin, s.id),
    )


def get_skill(skill_id: str, data_dir: Path | None = None) -> Skill | None:
    clean = (skill_id or "").strip().lower()
    for skill in list_skills(data_dir):
        if skill.id == clean:
            return skill
    return None


def save_user_skill(
    data_dir: Path,
    *,
    skill_id: str,
    name: str,
    category: str,
    description: str,
    body: str,
    default: bool | None = None,
    ai_cover_prompt: str = "",
    tags: list[str] | tuple[str, ...] = (),
) -> Skill:
    clean_id = validate_skill_id(skill_id)
    clean_cat = (category or "editing").strip().lower()
    if clean_cat not in SKILL_CATEGORIES:
        raise ValueError(f"不支持的 Skill 分类：{category}（允许：{', '.join(SKILL_CATEGORIES)}）")
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 80:
        raise ValueError("Skill 名称不能为空且不超过 80 字")
    clean_desc = (description or clean_name).strip()[:240]
    clean_body = (body or "").strip()
    if not clean_body or len(clean_body) > 8000:
        raise ValueError("Skill 指导内容不能为空且不超过 8000 字")

    if default is None:
        existing = get_skill(clean_id, data_dir)
        effective_default = existing.default if existing is not None else False
    else:
        effective_default = bool(default)

    udir = user_skills_dir(data_dir)
    assert udir is not None
    udir.mkdir(parents=True, exist_ok=True)
    target = udir / f"{clean_id}.md"
    content = _serialize_skill_markdown(
        skill_id=clean_id,
        name=clean_name,
        category=clean_cat,
        description=clean_desc,
        body=clean_body,
        default=effective_default,
        ai_cover_prompt=(ai_cover_prompt or "").strip()[:3000],
        tags=tags,
    )
    target.write_text(content, encoding="utf-8")
    loaded = get_skill(clean_id, data_dir)
    assert loaded is not None
    return loaded


def delete_user_skill(data_dir: Path, skill_id: str) -> dict:
    """Delete a user skill or reset a built-in skill override back to built-in default."""
    clean_id = validate_skill_id(skill_id)
    udir = user_skills_dir(data_dir)
    assert udir is not None
    target = udir / f"{clean_id}.md"
    builtin_exists = (BUILTIN_SKILLS_DIR / f"{clean_id}.md").is_file()
    if not target.is_file():
        if builtin_exists:
            raise ValueError("内置 Skill 不可删除（如需恢复默认请先自定义覆盖）")
        raise KeyError(f"Skill 不存在：{clean_id}")
    target.unlink()
    return {
        "id": clean_id,
        "deleted": not builtin_exists,
        "reset_to_builtin": builtin_exists,
    }


def resolve_active_skills(
    data_dir: Path | None,
    requested_ids: list[str] | tuple[str, ...] | None = None,
    default_ids: list[str] | tuple[str, ...] | None = None,
) -> list[Skill]:
    """Resolve active skills: request selection > settings defaults > built-in defaults."""
    catalog = list_skills(data_dir)
    by_id = {s.id: s for s in catalog}

    chosen_ids = [s.strip().lower() for s in (requested_ids or ()) if str(s).strip()]
    if not chosen_ids:
        chosen_ids = [s.strip().lower() for s in (default_ids or ()) if str(s).strip()]

    active: list[Skill] = []
    seen_ids: set[str] = set()
    for sid in chosen_ids:
        skill = by_id.get(sid)
        if skill and skill.id not in seen_ids:
            active.append(skill)
            seen_ids.add(skill.id)

    # Fill any missing category with its built-in default skill so editing/cover/copy always have guidance.
    covered_cats = {s.category for s in active}
    for skill in catalog:
        if skill.default and skill.category not in covered_cats and skill.id not in seen_ids:
            active.append(skill)
            covered_cats.add(skill.category)
            seen_ids.add(skill.id)
    return active


def render_skills_prompt(skills: list[Skill], *, categories: tuple[str, ...] | None = None) -> str:
    """Render selected skills as a structured prompt section."""
    selected = [s for s in skills if categories is None or s.category in categories]
    if not selected:
        return ""
    blocks = ["\n【当前启用的剪辑与美学 Skills（请在遵守底层协议与事实红线的前提下优先遵循）】"]
    for skill in selected:
        cat_label = SKILL_CATEGORY_LABELS.get(skill.category, skill.category)
        blocks.append(f"\n### Skill：{skill.name}（{cat_label} · {skill.id}）\n{skill.body}")
    return "\n".join(blocks)


def resolve_cover_backdrop_prompt_from_skills(skills: list[Skill]) -> str:
    """Return the first active cover skill's custom AI backdrop prompt, if any."""
    for skill in skills:
        if skill.category == "cover" and skill.ai_cover_prompt.strip():
            return skill.ai_cover_prompt.strip()
    return ""
