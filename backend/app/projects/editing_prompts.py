import json
import time

from pydantic import Field, field_validator

from ..ai.roughcut import DEFAULT_INSTRUCTIONS
from ..core.domain import Model, new_id
from ..core.storage import Store


_CONFIG_ID = "editing_prompts"
_DEFAULT_PROMPT = {
    "id": "default",
    "name": "通用商品口播",
    "prompt": DEFAULT_INSTRUCTIONS,
    "is_default": True,
}


class EditingPromptDraft(Model):
    name: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    is_default: bool | None = None

    @field_validator("name", "prompt", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value


def _normalize_defaults(prompts: list[dict]) -> list[dict]:
    if not prompts:
        return []
    default_index = next((i for i, item in enumerate(prompts) if item.get("is_default")), 0)
    return [{**item, "is_default": i == default_index} for i, item in enumerate(prompts)]


def _read_prompts(conn) -> list[dict]:
    row = conn.execute("SELECT body FROM objects WHERE kind='config' AND id=? AND revision=1",
                       (_CONFIG_ID,)).fetchone()
    if not row:
        return [_DEFAULT_PROMPT.copy()]
    return _normalize_defaults(json.loads(row["body"])["prompts"])


def _write_prompts(conn, prompts: list[dict]) -> list[dict]:
    normalized = _normalize_defaults(prompts)
    conn.execute("INSERT OR REPLACE INTO objects VALUES ('config', ?, 1, ?, ?)",
                 (_CONFIG_ID, json.dumps({"id": _CONFIG_ID, "prompts": normalized}, ensure_ascii=False), time.time()))
    return normalized


def list_editing_prompts(store: Store) -> list[dict]:
    with store.connection() as conn:
        return _read_prompts(conn)


def default_editing_prompt_in_conn(conn) -> dict | None:
    prompts = _read_prompts(conn)
    return next((item for item in prompts if item.get("is_default")), prompts[0] if prompts else None)


def default_editing_prompt(store: Store) -> dict | None:
    with store.connection() as conn:
        return default_editing_prompt_in_conn(conn)


def change_editing_prompt(store: Store, prompt_id: str | None, draft: EditingPromptDraft | None):
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prompts = _read_prompts(conn)
        if prompt_id is None and draft is not None:
            make_default = bool(draft.is_default) or not prompts
            if make_default:
                prompts = [{**item, "is_default": False} for item in prompts]
            created = {
                "id": new_id("editprompt"),
                "name": draft.name,
                "prompt": draft.prompt,
                "is_default": make_default,
            }
            prompts.append(created)
            saved = _write_prompts(conn, prompts)
            return next(item for item in saved if item["id"] == created["id"])
        index = next((i for i, item in enumerate(prompts) if item["id"] == prompt_id), None)
        if index is None:
            raise KeyError("剪辑要求模板已删除，请重新加载")
        if draft is None:
            prompts.pop(index)
            _write_prompts(conn, prompts)
            return {"deleted": True}
        make_default = prompts[index]["is_default"] if draft.is_default is None else bool(draft.is_default)
        if make_default:
            prompts = [{**item, "is_default": False} for item in prompts]
        prompts[index] = {
            "id": prompt_id,
            "name": draft.name,
            "prompt": draft.prompt,
            "is_default": make_default,
        }
        saved = _write_prompts(conn, prompts)
        return next(item for item in saved if item["id"] == prompt_id)


def set_default_editing_prompt(store: Store, prompt_id: str) -> list[dict]:
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prompts = _read_prompts(conn)
        if not any(item["id"] == prompt_id for item in prompts):
            raise KeyError("剪辑要求模板已删除，请重新加载")
        updated = [{**item, "is_default": item["id"] == prompt_id} for item in prompts]
        return _write_prompts(conn, updated)
