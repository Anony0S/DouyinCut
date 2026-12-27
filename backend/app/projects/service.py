import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from pydantic import Field

from ..core.domain import Model
from ..ai.roughcut import DEFAULT_INSTRUCTIONS
from .editing_prompts import default_editing_prompt, default_editing_prompt_in_conn


class ProjectDraft(Model):
    product_name: str = Field(default="", max_length=200)
    prompt_id: str | None = Field(default=None, max_length=100)
    prompt_name: str = Field(default="", max_length=80)
    instructions: str = Field(default=DEFAULT_INSTRUCTIONS, max_length=4000)
    supplement: str = Field(default="", max_length=1000)
    target_duration_us: int = Field(default=60_000_000, ge=15_000_000, le=120_000_000)
    duration_tolerance_us: int = Field(default=15_000_000, ge=0, le=30_000_000)


class WorkspaceLayout(Model):
    # Left pane width of the roughcut workbench in pixels; None means the default width.
    left_width: float | None = Field(default=None, ge=230, le=10000)
    # Left pane width of the finecut workbench in pixels; None means the default width.
    finecut_left_width: float | None = Field(default=None, ge=280, le=10000)
    # Centered content column width of the finecut single-card workbench in pixels; None means the default width.
    finecut_single_width: float | None = Field(default=None, ge=480, le=10000)
    # Whether the right-hand task dock on the Projects view is pinned open.
    projects_tasks_pinned: bool = False


def workspace_layout(store):
    try:
        return WorkspaceLayout.model_validate(store.get("config", "workspace_layout")["config"])
    except KeyError:
        return WorkspaceLayout()


def save_workspace_layout(store, layout):
    merged = {**workspace_layout(store).model_dump(), **layout.model_dump(exclude_unset=True)}
    validated = WorkspaceLayout.model_validate(merged)
    data = {"id": "workspace_layout", "config": validated.model_dump()}
    # Saved after every drag or pin toggle: keep one row instead of a revision per adjustment.
    with store.connection() as conn:
        conn.execute("INSERT OR REPLACE INTO objects VALUES ('config', ?, 1, ?, ?)",
                     (data["id"], json.dumps(data, ensure_ascii=False), time.time()))
    return validated


def new_project_draft(store, *, conn=None, **fields):
    if "instructions" in fields and "prompt_id" not in fields:
        defaults = {"prompt_id": None, "prompt_name": "", "instructions": DEFAULT_INSTRUCTIONS}
    else:
        default_prompt = default_editing_prompt_in_conn(conn) if conn is not None else default_editing_prompt(store)
        defaults = {
            "prompt_id": default_prompt["id"] if default_prompt else None,
            "prompt_name": default_prompt["name"] if default_prompt else "",
            "instructions": default_prompt["prompt"] if default_prompt else DEFAULT_INSTRUCTIONS,
        }
    return ProjectDraft(**{**defaults, **fields})


# Each source video is one project. Read current revisions, never all revision bodies in Python.
LATEST = """
WITH latest AS (
 SELECT o.* FROM objects o JOIN
 (SELECT kind,id,MAX(revision) revision FROM objects GROUP BY kind,id) r
 USING(kind,id,revision)
), source_plans AS (
 SELECT *,json_extract(body,'$.clips[0].source_asset_id') asset_id FROM latest WHERE kind='plan'
), related_jobs AS (
 SELECT j.*,COALESCE(json_extract(j.payload,'$.asset_id'),p.asset_id) asset_id FROM jobs j
 LEFT JOIN source_plans p ON p.id=json_extract(j.payload,'$.plan_id')
 WHERE j.kind IN ('analyze','preview','export','jianying','cover')
)
"""


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _summarize_primary_job(job: dict) -> dict:
    return {
        "id": job["id"],
        "kind": job["kind"],
        "state": job["state"],
        "progress": job["progress"],
        "error": job["error"],
        "attempts": job.get("attempts", 0),
        "has_error_detail": job.get("has_error_detail", False),
        "created": job["created"],
        "updated": job["updated"],
    }


def _pending_import_summary(job: dict, monitor_names: dict[str, str]) -> dict:
    payload = job.get("payload") or {}
    raw_name = str(payload.get("name") or "").strip()
    if not raw_name and payload.get("path"):
        raw_name = Path(str(payload["path"])).name
    product_name = str(payload.get("product_name") or "").strip()
    monitor_id = payload.get("live_monitor_id")
    return {
        **_summarize_primary_job(job),
        "product_name": product_name,
        "filename": raw_name,
        "source_monitor_id": monitor_id if isinstance(monitor_id, str) else None,
        "source_monitor_name": monitor_names.get(monitor_id) if isinstance(monitor_id, str) else None,
        "auto_roughcut": bool(payload.get("auto_roughcut")),
    }


def project_list(store, page=1, page_size=24, search="", status="all", sort="created"):
    search_text = search.strip()
    order_col = "updated_at" if sort == "updated" else "created_at"
    with store.connection() as conn:
        conn.execute("BEGIN")
        has_monitors = _table_exists(conn, "live_monitors")
        monitor_join = (
            "LEFT JOIN live_monitors lm ON lm.id=json_extract(a.body,'$.source_monitor_id')"
            if has_monitors else ""
        )
        monitor_name_col = "lm.name AS source_monitor_name," if has_monitors else "NULL AS source_monitor_name,"
        # Keep connection-local tables in this read transaction. Rank narrow
        # rows, then fetch the selected plan bodies and primary jobs for one page.
        conn.execute("""
            CREATE TEMP TABLE list_plans AS
            SELECT p.id,p.revision,p.created,json_extract(p.body,'$.clips[0].source_asset_id') asset_id
            FROM objects p JOIN (
                SELECT id,MAX(revision) revision FROM objects WHERE kind='plan' GROUP BY id
            ) r USING(id,revision) WHERE p.kind='plan'
        """)
        conn.execute("CREATE UNIQUE INDEX temp.list_plan_id ON list_plans(id)")
        conn.execute("""
            CREATE TEMP TABLE list_jobs AS
            SELECT j.id,j.kind,j.state,j.created,j.updated,
                   COALESCE(json_extract(j.payload,'$.asset_id'),p.asset_id) asset_id
            FROM jobs j LEFT JOIN list_plans p ON p.id=json_extract(j.payload,'$.plan_id')
            WHERE j.kind IN ('analyze','preview','export','jianying','cover')
        """)
        conn.execute("CREATE INDEX temp.list_job_asset ON list_jobs(asset_id,created DESC,id DESC)")
        conn.execute(f"""
            CREATE TEMP TABLE searched AS
            WITH latest AS (
                SELECT kind,id,MAX(revision) revision FROM objects
                WHERE kind IN ('asset','project','export') GROUP BY kind,id
            ), plans AS (
                SELECT *,COUNT(*) OVER (PARTITION BY asset_id) plan_count,
                       ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY created DESC,id DESC) rn
                FROM list_plans
            ), exports AS (
                SELECT DISTINCT CAST(json_extract(body,'$.plan_id') AS TEXT) plan_id,
                                json_extract(body,'$.revision') revision
                FROM latest JOIN objects USING(kind,id,revision) WHERE kind='export'
            ), ranked AS (
                SELECT *,ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY
                    CASE WHEN state IN ('queued','running','pause_requested','cancel_requested') THEN 0
                         WHEN state='paused' THEN 1 ELSE 2 END,updated DESC,id DESC) rn
                FROM list_jobs
            ), tasks AS (
                SELECT asset_id,COUNT(*) task_count,MAX(updated) updated,
                       MAX(CASE WHEN rn=1 THEN state END) state,
                       MAX(CASE WHEN rn=1 THEN id END) primary_id,
                       MAX(kind='jianying' AND state='succeeded') has_draft
                FROM ranked GROUP BY asset_id
            ), analyses AS (
                SELECT asset_id,id,ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY created DESC,id DESC) rn
                FROM list_jobs WHERE kind='analyze'
            ), covers AS (
                SELECT asset_id,id,ROW_NUMBER() OVER (PARTITION BY asset_id ORDER BY created DESC,id DESC) rn
                FROM list_jobs WHERE kind='cover' AND state='succeeded'
            ), imports AS (
                SELECT CAST(json_extract(result,'$.asset_id') AS TEXT) asset_id,COUNT(*) n
                FROM jobs WHERE kind='import' GROUP BY asset_id
            ), summaries AS (
                SELECT a.id,json_extract(a.body,'$.name') name,
                       json_extract(a.body,'$.duration_us') duration_us,
                       json_extract(a.body,'$.width') width,json_extract(a.body,'$.height') height,
                       json_extract(a.body,'$.source_monitor_id') source_monitor_id,
                       {monitor_name_col}
                       COALESCE(json_extract(d.body,'$.draft.product_name'),
                                json_extract(analysis.payload,'$.product_name'),'') product_name,
                       a.created created_at,
                       MAX(a.created,COALESCE(d.created,0),COALESCE(p.created,0),COALESCE(t.updated,0)) updated_at,
                       p.id plan_id,p.revision plan_revision,p.plan_count,c.id latest_cover_id,
                       t.has_draft has_jianying_draft,COALESCE(t.task_count,0)+COALESCE(i.n,0) task_count,
                       t.primary_id,
                       CASE WHEN t.state IN ('queued','running','pause_requested','cancel_requested') THEN 'processing'
                            WHEN t.state IN ('paused','failed','cancelled') THEN t.state
                            WHEN e.plan_id IS NOT NULL THEN 'completed' ELSE 'pending' END status
                FROM latest r JOIN objects a USING(kind,id,revision)
                LEFT JOIN latest dr ON dr.kind='project' AND dr.id=a.id
                LEFT JOIN objects d ON d.kind='project' AND d.id=a.id AND d.revision=dr.revision
                LEFT JOIN plans p ON p.asset_id=a.id AND p.rn=1
                LEFT JOIN exports e ON e.plan_id=p.id AND e.revision=p.revision
                LEFT JOIN tasks t ON t.asset_id=a.id
                LEFT JOIN analyses x ON x.asset_id=a.id AND x.rn=1
                LEFT JOIN jobs analysis ON analysis.id=x.id
                LEFT JOIN covers c ON c.asset_id=a.id AND c.rn=1
                LEFT JOIN imports i ON i.asset_id=a.id
                {monitor_join}
                WHERE r.kind='asset'
                  AND NOT (
                      COALESCE(json_extract(a.body,'$.purpose'),'project')='finecut'
                      AND p.id IS NULL
                      AND t.primary_id IS NULL
                      AND d.id IS NULL
                  )
            )
            SELECT * FROM summaries WHERE :q='' OR instr(lower(name),lower(:q))>0
                OR instr(lower(product_name),lower(:q))>0 OR instr(lower(COALESCE(source_monitor_name,'')),lower(:q))>0
        """, {"q": search_text})
        count_rows = conn.execute("SELECT status, COUNT(*) count FROM searched GROUP BY status")
        status_counts = {
            "all": 0,
            "processing": 0,
            "attention": 0,
            "paused": 0,
            "failed": 0,
            "pending": 0,
            "completed": 0,
            "cancelled": 0,
        }
        for crow in count_rows:
            st = crow["status"]
            cnt = int(crow["count"])
            status_counts["all"] += cnt
            if st in status_counts:
                status_counts[st] = cnt
        status_counts["attention"] = status_counts["failed"] + status_counts["paused"]

        total = status_counts[status]
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        rows = conn.execute(f"""
            WITH page AS MATERIALIZED (
                SELECT * FROM searched
                WHERE :status='all' OR (:status='attention' AND status IN ('failed','paused')) OR status=:status
                ORDER BY {order_col} DESC,id DESC LIMIT :size OFFSET :offset
            )
            SELECT page.*,p.body plan_body,json_extract(c.result,'$.path') latest_cover_path
            FROM page LEFT JOIN objects p ON p.kind='plan' AND p.id=page.plan_id AND p.revision=page.plan_revision
            LEFT JOIN jobs c ON c.id=page.latest_cover_id
            ORDER BY page.{order_col} DESC,page.id DESC
        """, {"status": status, "size": page_size, "offset": (page - 1) * page_size}).fetchall()
        primary_ids = [r["primary_id"] for r in rows if r["status"] in ("processing", "paused", "failed")]
        primary_jobs = {}
        if primary_ids:
            for job in conn.execute(f"SELECT * FROM jobs WHERE id IN ({_ids_sql(primary_ids)})", primary_ids):
                primary_jobs[job["id"]] = _summarize_primary_job(store.decode_job(job))

        import_rows = conn.execute(
            "SELECT * FROM jobs WHERE kind='import' "
            "AND state IN ('queued','running','pause_requested','paused','cancel_requested','failed') "
            "AND (result IS NULL OR json_extract(result,'$.asset_id') IS NULL) "
            "AND COALESCE(json_extract(payload,'$.purpose'),'project')<>'finecut' "
            "AND COALESCE(json_extract(payload,'$.auto_finecut'),0)=0 "
            "ORDER BY created DESC, id DESC LIMIT 20"
        ).fetchall()
        monitor_names: dict[str, str] = {}
        if has_monitors and import_rows:
            for mrow in conn.execute("SELECT id, name FROM live_monitors").fetchall():
                monitor_names[mrow["id"]] = mrow["name"]
        pending_imports = []
        q_lower = search_text.lower()
        for irow in import_rows:
            summary = _pending_import_summary(store.decode_job(irow), monitor_names)
            if q_lower:
                haystack = f"{summary['product_name']} {summary['filename']} {summary['source_monitor_name'] or ''}".lower()
                if q_lower not in haystack:
                    continue
            pending_imports.append(summary)

    items = []
    for row in rows:
        item = dict(row)
        raw = item.pop("plan_body")
        cover_path = item.pop("latest_cover_path", None)
        if item.get("latest_cover_id") and isinstance(cover_path, str) and cover_path:
            p = Path(cover_path)
            if p.is_absolute() and not p.is_file():
                item["latest_cover_id"] = None
        plan_obj = json.loads(raw) if raw else None
        item["output_duration_us"] = (
            sum(c["source_end_us"] - c["source_start_us"] for c in plan_obj["clips"])
            if plan_obj else None
        )
        item["latest_plan_prompt_name"] = str(plan_obj.get("prompt_name") or "").strip() if plan_obj else ""
        item["has_jianying_draft"] = bool(item["has_jianying_draft"])
        item["plan_count"] = int(item["plan_count"] or 0)
        item["task_count"] = int(item["task_count"] or 0)
        item["primary_job"] = primary_jobs.get(item.pop("primary_id"))
        item.pop("plan_revision")
        items.append(item)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "status_counts": status_counts,
        "pending_imports": pending_imports,
    }


ACTIVE_PROJECT_TASK_STATES = ("queued", "running", "pause_requested", "paused", "cancel_requested")


def project_workflow_statuses(conn, asset_ids):
    """Summarize roughcut and draft delivery for a batch of source videos."""
    if not asset_ids:
        return {}
    active_states = ",".join(f"'{state}'" for state in ACTIVE_PROJECT_TASK_STATES)
    rows = conn.execute(f"""
        WITH assets AS (
            SELECT a.id,
                   COALESCE(json_extract(a.body,'$.purpose'),'project') AS purpose,
                   EXISTS (SELECT 1 FROM objects WHERE kind='project' AND id=a.id) AS has_draft,
                   EXISTS (
                       SELECT 1 FROM jobs j
                       WHERE j.kind IN ('analyze','preview','export','jianying','cover')
                         AND json_extract(j.payload,'$.asset_id')=a.id
                   ) AS has_roughcut_task
            FROM objects a
            JOIN (
                SELECT id, MAX(revision) AS revision
                FROM objects
                WHERE kind='asset' AND id IN (SELECT value FROM json_each(?))
                GROUP BY id
            ) latest ON latest.id=a.id AND latest.revision=a.revision
            WHERE a.kind='asset'
        ), ranked_plans AS (
            SELECT p.id, a.id AS asset_id,
                   ROW_NUMBER() OVER (PARTITION BY a.id ORDER BY p.created DESC,p.id DESC) AS rank
            FROM objects p JOIN assets a ON a.id=json_extract(p.body,'$.clips[0].source_asset_id')
            WHERE p.kind='plan' AND p.revision=1
        ), current_plans AS (
            SELECT p.id,p.asset_id,
                   (SELECT MAX(revision) FROM objects WHERE kind='plan' AND id=p.id) AS revision
            FROM ranked_plans p WHERE p.rank=1
        )
        SELECT a.id, a.purpose, a.has_draft, a.has_roughcut_task, p.id AS plan_id,
               (SELECT j.state FROM jobs j
                WHERE j.kind='analyze' AND json_extract(j.payload,'$.asset_id')=a.id
                ORDER BY (j.state IN ({active_states})) DESC,j.created DESC,j.id DESC LIMIT 1) AS analysis_state,
               (SELECT j.state FROM jobs j
                WHERE j.kind='jianying' AND json_extract(j.payload,'$.plan_id')=p.id
                  AND json_extract(j.payload,'$.revision')=p.revision
                  AND j.state!='cancelled'
                ORDER BY (j.state IN ({active_states})) DESC,(j.state='succeeded') DESC,
                         j.created DESC,j.id DESC LIMIT 1) AS draft_state
        FROM assets a LEFT JOIN current_plans p ON p.asset_id=a.id
    """, (json.dumps(sorted(asset_ids)),)).fetchall()
    statuses = {}
    for row in rows:
        analysis_state = row["analysis_state"]
        draft_state = row["draft_state"]
        if analysis_state in ACTIVE_PROJECT_TASK_STATES or analysis_state == "failed":
            status = f"roughcut_{analysis_state}"
        elif row["plan_id"]:
            status = f"draft_{draft_state}" if draft_state else "roughcut_completed"
        elif analysis_state == "cancelled":
            status = "roughcut_cancelled"
        elif row["purpose"] == "finecut" and not row["has_draft"] and not row["has_roughcut_task"]:
            status = "finecut_only"
        else:
            status = "roughcut_pending"
        statuses[row["id"]] = status
    return statuses


def finecut_clip_statuses(conn, asset_ids):
    """Summarize the latest finecut session status for a batch of imported assets."""
    if not asset_ids:
        return {}
    from ..finecut.service import can_handoff

    active_states = ",".join(f"'{state}'" for state in ACTIVE_PROJECT_TASK_STATES)
    rows = conn.execute(f"""
        WITH assets AS (
            SELECT value AS id FROM json_each(?)
        ), ranked AS (
            SELECT j.id AS job_id,
                   j.state,
                   j.error,
                   j.result,
                   json_extract(j.payload,'$.asset_id') AS asset_id,
                   json_extract(j.payload,'$.request.session') AS session_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY json_extract(j.payload,'$.asset_id')
                       ORDER BY (j.state IN ({active_states})) DESC, j.created DESC, j.id DESC
                   ) AS rn
            FROM jobs j
            JOIN assets a ON a.id = json_extract(j.payload,'$.asset_id')
            WHERE j.kind = 'finecut'
        )
        SELECT asset_id, job_id, session_id, state, error, result FROM ranked WHERE rn = 1
    """, (json.dumps(sorted(asset_ids)),)).fetchall()
    if not rows:
        return {}
    session_ids = [r["session_id"] for r in rows if r["session_id"]]
    ver_rows = conn.execute(
        "SELECT body FROM objects WHERE kind='finecut' AND json_extract(body,'$.session') IN "
        "(SELECT value FROM json_each(?)) ORDER BY created DESC",
        (json.dumps(session_ids),),
    ).fetchall() if session_ids else []
    version_counts: dict[str, int] = {}
    approved_counts: dict[str, int] = {}
    pending_jobs: set[str] = set()
    for vr in ver_rows:
        item = json.loads(vr["body"])
        sid = item.get("session")
        if not sid:
            continue
        version_counts[sid] = version_counts.get(sid, 0) + 1
        if can_handoff(item):
            approved_counts[sid] = approved_counts.get(sid, 0) + 1
        elif item.get("job"):
            pending_jobs.add(item["job"])

    progress_keys = [f"finecut-progress:{r['job_id']}" for r in rows]
    progress_map: dict[str, dict] = {}
    if progress_keys:
        for prow in conn.execute(
            "SELECT key, body FROM cache WHERE key IN (SELECT value FROM json_each(?))",
            (json.dumps(progress_keys),),
        ).fetchall():
            try:
                progress_map[prow["key"]] = json.loads(prow["body"])
            except (TypeError, ValueError):
                pass

    result = {}
    for row in rows:
        sid = row["session_id"] or ""
        jid = row["job_id"]
        history = progress_map.get(f"finecut-progress:{jid}") or {}
        res_question = ""
        if row["result"]:
            try:
                parsed_res = json.loads(row["result"])
                if isinstance(parsed_res, dict) and parsed_res.get("question"):
                    res_question = str(parsed_res["question"])
            except (TypeError, ValueError):
                pass
        result[row["asset_id"]] = {
            "session_id": sid,
            "job_id": jid,
            "state": row["state"],
            "has_question": bool(history.get("question") or res_question) or jid in pending_jobs,
            "approved_count": approved_counts.get(sid, 0),
            "version_count": version_counts.get(sid, 0),
            "error": row["error"] or "",
        }
    return result


def save_draft_in_conn(conn, asset_id, draft):
    data = {"id": asset_id, "draft": draft.model_dump()}
    revision = conn.execute(
        "SELECT COALESCE(MAX(revision),0)+1 FROM objects WHERE kind='project' AND id=?",
        (asset_id,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO objects VALUES ('project',?,?,?,?)",
        (asset_id, revision, json.dumps(data, ensure_ascii=False), time.time()),
    )
    return draft.model_dump()


def save_draft(store, asset_id, draft):
    store.get("asset", asset_id)
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return save_draft_in_conn(conn, asset_id, draft)


def project_detail(store, asset_id):
    with store.connection() as conn:
        conn.execute("BEGIN")
        asset = conn.execute("SELECT body FROM objects WHERE kind='asset' AND id=? ORDER BY revision DESC LIMIT 1",
                             (asset_id,)).fetchone()
        if asset is None:
            raise KeyError(asset_id)
        plans = [json.loads(r[0]) for r in conn.execute(LATEST + """
                 SELECT p.body FROM source_plans p WHERE p.asset_id=?
                 ORDER BY (SELECT first.created FROM objects first
                           WHERE first.kind='plan' AND first.id=p.id ORDER BY first.revision LIMIT 1) DESC,
                          p.id DESC
                 """, (asset_id,))]
        candidates = [json.loads(r[0]) for r in conn.execute(LATEST +
                      "SELECT body FROM latest WHERE kind='candidate' AND json_extract(body,'$.source_asset_id')=?",
                      (asset_id,))]
        exports = [json.loads(r[0]) for r in conn.execute(LATEST +
                   "SELECT e.body FROM latest e JOIN source_plans p ON p.id=json_extract(e.body,'$.plan_id') "
                   "WHERE e.kind='export' AND p.asset_id=? ORDER BY e.created DESC,e.id DESC", (asset_id,))]
        jobs = [store.decode_job(r) for r in conn.execute(LATEST +
                "SELECT * FROM related_jobs WHERE asset_id=? ORDER BY "
                "CASE WHEN state IN ('queued','running','pause_requested','paused','cancel_requested') THEN 0 ELSE 1 END,"
                "created DESC,id DESC LIMIT 50", (asset_id,))]
        # Keep jobs' public contract; the CTE asset_id is only used to filter on the server.
        for job in jobs:
            job.pop("asset_id", None)
        latest_analysis = conn.execute("SELECT * FROM jobs WHERE kind='analyze' AND json_extract(payload,'$.asset_id')=? "
                                       "ORDER BY created DESC,id DESC LIMIT 1", (asset_id,)).fetchone()
        latest_analysis = store.decode_job(latest_analysis) if latest_analysis else None
        row = conn.execute("SELECT body FROM objects WHERE kind='project' AND id=? ORDER BY revision DESC LIMIT 1",
                           (asset_id,)).fetchone()
        draft = (json.loads(row[0])["draft"] if row else
                 {field: latest_analysis["payload"][field] for field in ProjectDraft.model_fields
                  if latest_analysis and field in latest_analysis["payload"]})
    return {"asset": json.loads(asset[0]), "draft": new_project_draft(store, **{field: draft[field] for field in ProjectDraft.model_fields if field in draft}).model_dump(),
            "plans": plans, "candidates": candidates, "artifacts": exports, "jobs": jobs,
            "latest_analysis": latest_analysis}


def _delete_paths(paths, roots):
    allowed = [Path(root).resolve() for root in roots]
    failed = []
    for raw_path in paths:
        path = Path(raw_path).resolve()
        if any(path != root and root in path.parents for root in allowed):
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                failed.append(str(path))
    return failed


def _ids_sql(values):
    return ",".join("?" for _ in values)


def delete_plan(store, plan_id, data_dir):
    paths = []
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        revisions = conn.execute("SELECT body FROM objects WHERE kind='plan' AND id=? ORDER BY revision", (plan_id,)).fetchall()
        if not revisions:
            raise KeyError(plan_id)
        plan_bodies = [json.loads(row[0]) for row in revisions]
        asset_id = plan_bodies[-1]["clips"][0]["source_asset_id"]
        active = conn.execute("SELECT 1 FROM jobs WHERE kind IN ('preview','export','jianying','cover') "
                              "AND json_extract(payload,'$.plan_id')=? "
                              "AND state IN ('queued','running','pause_requested','paused','cancel_requested') LIMIT 1",
                              (plan_id,)).fetchone()
        if active:
            raise ValueError("该方案有正在处理的预览或导出任务，请完成或取消任务后再删除")
        exports = conn.execute("SELECT body FROM objects WHERE kind='export' "
                               "AND json_extract(body,'$.plan_id')=?", (plan_id,)).fetchall()
        paths.extend(json.loads(row[0])["path"] for row in exports)
        jobs = conn.execute("SELECT id,result FROM jobs WHERE kind IN ('preview','export','jianying','cover') "
                            "AND json_extract(payload,'$.plan_id')=?", (plan_id,)).fetchall()
        job_ids = [row[0] for row in jobs]
        for job in jobs:
            if job[1]:
                result = json.loads(job[1])
                if result.get("path"):
                    paths.append(result["path"])
        candidate_ids = {clip["candidate_id"] for body in plan_bodies for clip in body["clips"]}
        product_ids = {body["product_id"] for body in plan_bodies}
        shared_candidates = set()
        for other in conn.execute("SELECT body FROM objects WHERE kind='plan' AND id<>?", (plan_id,)):
            if any(clip["candidate_id"] in candidate_ids for clip in json.loads(other[0])["clips"]):
                shared_candidates.update(clip["candidate_id"] for clip in json.loads(other[0])["clips"]
                                         if clip["candidate_id"] in candidate_ids)
        candidate_ids -= shared_candidates
        for product_id in list(product_ids):
            if conn.execute("SELECT 1 FROM objects WHERE kind='plan' AND id<>? "
                            "AND json_extract(body,'$.product_id')=? LIMIT 1", (plan_id, product_id)).fetchone():
                product_ids.remove(product_id)
        conn.execute("DELETE FROM objects WHERE kind='plan' AND id=?", (plan_id,))
        conn.execute("DELETE FROM objects WHERE kind='export' AND json_extract(body,'$.plan_id')=?", (plan_id,))
        if candidate_ids:
            conn.execute(f"DELETE FROM objects WHERE kind='candidate' AND id IN ({_ids_sql(candidate_ids)})",
                         tuple(candidate_ids))
        if product_ids:
            conn.execute(f"DELETE FROM objects WHERE kind='product' AND id IN ({_ids_sql(product_ids)})",
                         tuple(product_ids))
        if job_ids:
            conn.execute(f"DELETE FROM attempts WHERE job_id IN ({_ids_sql(job_ids)})", tuple(job_ids))
            conn.execute(f"DELETE FROM jobs WHERE id IN ({_ids_sql(job_ids)})", tuple(job_ids))
            for job_id in job_ids:
                conn.execute("DELETE FROM cache WHERE key IN (?,?,?)",
                             (f"job-result:{job_id}", f"roughcut-timestamps-v1:{job_id}",
                              f"roughcut-transcript:{job_id}"))
        cleanup_pending = _delete_paths(paths, [Path(data_dir) / "previews", Path(data_dir) / "exports",
                                                Path(data_dir) / "covers"])
    return {"deleted_plan_id": plan_id, "source_asset_id": asset_id,
            "cleanup_pending": cleanup_pending}


def delete_project(store, asset_id, data_dir):
    data_dir = Path(data_dir).resolve()
    paths = []
    with store.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        asset_row = conn.execute("SELECT body FROM objects WHERE kind='asset' AND id=? "
                                 "ORDER BY revision DESC LIMIT 1", (asset_id,)).fetchone()
        if asset_row is None:
            raise KeyError(asset_id)
        if conn.execute("""SELECT 1 FROM jobs j, json_each(j.payload,'$.request.sources') s
                            WHERE j.kind='finecut' AND json_extract(s.value,'$.id')=?
                            AND j.state IN ('queued','running','pause_requested','paused','cancel_requested')
                            LIMIT 1""", (asset_id,)).fetchone():
            raise ValueError("精剪任务仍在使用该视频，请完成或取消任务后再删除")
        asset = json.loads(asset_row[0])
        plan_rows = conn.execute(LATEST + "SELECT id,body FROM source_plans WHERE asset_id=?", (asset_id,)).fetchall()
        plan_ids = [row[0] for row in plan_rows]
        clauses = ["(kind='analyze' AND json_extract(payload,'$.asset_id')=?)",
                   "(kind='import' AND json_extract(result,'$.asset_id')=?)"]
        args = [asset_id, asset_id]
        if plan_ids:
            clauses.append(f"(kind IN ('preview','export','jianying','cover') AND json_extract(payload,'$.plan_id') IN ({_ids_sql(plan_ids)}))")
            args.extend(plan_ids)
        related = " OR ".join(clauses)
        active = conn.execute("SELECT 1 FROM jobs WHERE (" + related + ") AND state IN "
                              "('queued','running','pause_requested','paused','cancel_requested') LIMIT 1", args).fetchone()
        if active:
            raise ValueError("该项目仍有正在处理的任务，请完成或取消任务后再删除")
        job_rows = conn.execute("SELECT id,payload FROM jobs WHERE " + related, args).fetchall()
        job_ids = [row[0] for row in job_rows]
        paths.append(asset["path"])
        paths.append(str(data_dir / "previews" / "assets" / f"{asset_id}.mp4"))
        paths.append(str(data_dir / "previews" / "clip-cache" / asset_id))
        paths.append(str(data_dir / "previews" / "thumbnails" / f"{asset_id}.jpg"))
        paths.extend(str(data_dir / "analysis" / job_id) for job_id in job_ids
                     if conn.execute("SELECT 1 FROM jobs WHERE id=? AND kind='analyze'", (job_id,)).fetchone())
        export_rows = conn.execute("SELECT body FROM objects WHERE kind='export' "
                                   "AND json_extract(body,'$.plan_id') IN (" + _ids_sql(plan_ids) + ")",
                                   plan_ids).fetchall() if plan_ids else []
        paths.extend(json.loads(row[0])["path"] for row in export_rows)
        if job_ids:
            for job_id in job_ids:
                conn.execute("DELETE FROM attempts WHERE job_id=?", (job_id,))
                conn.execute("DELETE FROM cache WHERE key IN (?,?,?)",
                              (f"job-result:{job_id}", f"roughcut-timestamps-v1:{job_id}",
                              f"roughcut-transcript:{job_id}"))
            conn.execute(f"DELETE FROM jobs WHERE id IN ({_ids_sql(job_ids)})", job_ids)
        conn.execute("DELETE FROM objects WHERE kind IN ('asset','project','transcript') AND "
                     "(id=? OR json_extract(body,'$.source_asset_id')=? OR "
                     "json_extract(body,'$.segment.source_asset_id')=?)", (asset_id, asset_id, asset_id))
        if plan_ids:
            placeholders = _ids_sql(plan_ids)
            product_ids = [row[0] for row in conn.execute(
                "SELECT DISTINCT json_extract(body,'$.product_id') FROM objects WHERE kind='plan' "
                f"AND id IN ({placeholders})", plan_ids)]
            product_ids = [product_id for product_id in product_ids if not conn.execute(
                "SELECT 1 FROM objects WHERE kind='plan' AND id NOT IN (" + placeholders + ") "
                "AND json_extract(body,'$.product_id')=? LIMIT 1", (*plan_ids, product_id)).fetchone()]
            conn.execute(f"DELETE FROM objects WHERE kind IN ('plan','export') AND "
                         f"(id IN ({placeholders}) OR json_extract(body,'$.plan_id') IN ({placeholders}))",
                         (*plan_ids, *plan_ids))
            if product_ids:
                conn.execute(f"DELETE FROM objects WHERE kind='product' AND id IN ({_ids_sql(product_ids)})",
                             product_ids)
        candidate_rows = conn.execute("SELECT id FROM objects WHERE kind='candidate' AND "
                                      "json_extract(body,'$.source_asset_id')=? GROUP BY id", (asset_id,)).fetchall()
        candidate_ids = [row[0] for row in candidate_rows]
        if candidate_ids and plan_ids:
            placeholders = _ids_sql(plan_ids)
            candidate_ids = [candidate_id for candidate_id in candidate_ids if not conn.execute(
                "SELECT 1 FROM objects WHERE kind='plan' AND id NOT IN (" + placeholders + ") "
                "AND EXISTS (SELECT 1 FROM json_each(objects.body,'$.clips') c "
                "WHERE json_extract(c.value,'$.candidate_id')=?) LIMIT 1", (*plan_ids, candidate_id)).fetchone()]
        if candidate_ids:
            conn.execute(f"DELETE FROM objects WHERE kind='candidate' AND id IN ({_ids_sql(candidate_ids)})",
                         candidate_ids)
        duplicate = conn.execute("SELECT 1 FROM objects WHERE kind='asset' AND id<>? "
                                 "AND json_extract(body,'$.sha256')=? LIMIT 1",
                                 (asset_id, asset["sha256"])).fetchone()
        if not duplicate:
            conn.execute("DELETE FROM cache WHERE key LIKE ?", (f"qwen-audio-v1:{asset['sha256']}:%",))
    paths.append(data_dir / "covers" / asset_id)
    cleanup_pending = _delete_paths(paths, [data_dir / "recordings" / "imports", data_dir / "analysis",
                                            data_dir / "previews", data_dir / "exports", data_dir / "covers"])
    return {"deleted_asset_id": asset_id, "deleted_plans": len(plan_ids),
            "oss_audio_retained": True, "cleanup_pending": cleanup_pending}


def job_summary(store):
    with store.connection() as conn:
        return _job_summary(conn)


def _job_summary(conn):
    row = conn.execute(
        "SELECT COUNT(*) total, COALESCE(MAX(updated),0) updated_at,"
        " COALESCE(SUM(state IN ('queued','running','pause_requested','cancel_requested')),0) active,"
        " COALESCE(SUM(state IN ('failed','paused')),0) attention,"
        " COALESCE(SUM(kind='live_product_clips' AND state IN ('queued','running','pause_requested','cancel_requested')),0) live_clips_active,"
        " COALESCE(SUM(kind='live_product_clips' AND state IN ('failed','paused')),0) live_clips_attention"
        " FROM jobs"
    ).fetchone()
    return dict(row)


def list_jobs_enriched(
    store,
    limit: int = 100,
    offset: int = 0,
    before_created: float | None = None,
    before_id: str | None = None,
    scope: str = "all",
    asset_id: str | None = None,
):
    clauses: list[str] = []
    params: list = []
    if before_created is not None:
        clauses.append("(j.created, j.id) < (?, ?)")
        params.extend([before_created, before_id])
    if scope == "active":
        clauses.append("j.state IN ('queued','running','pause_requested','cancel_requested')")
    elif scope == "attention":
        clauses.append("j.state IN ('failed','paused')")
    elif scope == "live_clips":
        clauses.append("j.kind='live_product_clips'")
    if asset_id:
        clauses.append("COALESCE(json_extract(j.payload,'$.asset_id'), json_extract(j.result,'$.asset_id'), p.asset_id) = ?")
        params.append(asset_id)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = LATEST + f"""
    SELECT j.*,
           COALESCE(json_extract(j.payload,'$.asset_id'), json_extract(j.result,'$.asset_id'), p.asset_id) AS resolved_asset_id
    FROM jobs j
    LEFT JOIN source_plans p ON p.id = json_extract(j.payload,'$.plan_id')
    {where}
    ORDER BY j.created DESC, j.id DESC
    LIMIT ? OFFSET ?
    """
    with store.connection() as conn:
        rows = conn.execute(sql, (*params, limit, offset)).fetchall()
        decoded_list = []
        resolved_asset_ids: set[str] = set()
        for row in rows:
            resolved_aid = row["resolved_asset_id"]
            job = store.decode_job(row)
            job.pop("resolved_asset_id", None)
            job["asset_id"] = resolved_aid if isinstance(resolved_aid, str) and resolved_aid else None
            if job["asset_id"]:
                resolved_asset_ids.add(job["asset_id"])
            decoded_list.append(job)

        asset_titles: dict[str, str] = {}
        if resolved_asset_ids:
            placeholders = _ids_sql(resolved_asset_ids)
            for trow in conn.execute(
                LATEST + f"""
                SELECT a.id,
                       COALESCE(
                           NULLIF(trim(COALESCE(json_extract(d.body,'$.draft.product_name'),'')),''),
                           NULLIF(trim(COALESCE((
                               SELECT json_extract(payload,'$.product_name') FROM related_jobs
                               WHERE asset_id=a.id AND kind='analyze' ORDER BY created DESC, id DESC LIMIT 1
                           ),'')),''),
                           json_extract(a.body,'$.name')
                       ) AS title
                FROM latest a
                LEFT JOIN latest d ON d.kind='project' AND d.id=a.id
                WHERE a.kind='asset' AND a.id IN ({placeholders})
                """,
                tuple(resolved_asset_ids),
            ).fetchall():
                asset_titles[trow["id"]] = str(trow["title"] or "")

        clip_titles: dict[str, str] = {}
        period_titles: dict[str, str] = {}
        live_jobs = [j for j in decoded_list if j["kind"] == "live_product_clips"]
        if live_jobs:
            if _table_exists(conn, "live_product_clips"):
                clip_ids = [
                    cid for j in live_jobs
                    for cid in (j["payload"].get("product_clip_id"), j["payload"].get("cross_merge_clip_id"))
                    if isinstance(cid, str) and cid
                ]
                if clip_ids:
                    for crow in conn.execute(
                        f"SELECT id, product_name FROM live_product_clips WHERE id IN ({_ids_sql(clip_ids)})",
                        tuple(clip_ids),
                    ).fetchall():
                        clip_titles[crow["id"]] = str(crow["product_name"] or "")
            if _table_exists(conn, "live_product_periods"):
                period_ids = [
                    pid for j in live_jobs
                    for pid in ([j["payload"].get("period_id")] + list(j["payload"].get("period_ids") or []))
                    if isinstance(pid, str) and pid
                ]
                if period_ids:
                    for prow in conn.execute(
                        f"SELECT id, product_name FROM live_product_periods WHERE id IN ({_ids_sql(period_ids)})",
                        tuple(period_ids),
                    ).fetchall():
                        period_titles[prow["id"]] = str(prow["product_name"] or "")

    for job in decoded_list:
        payload = job.get("payload") or {}
        title = ""
        if job["asset_id"] and job["asset_id"] in asset_titles:
            title = asset_titles[job["asset_id"]]
        if not title and payload.get("product_name"):
            title = str(payload["product_name"]).strip()
        if not title and job["kind"] == "import":
            title = str(payload.get("name") or "").strip() or (
                Path(str(payload["path"])).name if payload.get("path") else ""
            )
        if not title and job["kind"] == "live_product_clips":
            for cid in (payload.get("product_clip_id"), payload.get("cross_merge_clip_id")):
                if isinstance(cid, str) and clip_titles.get(cid):
                    title = clip_titles[cid]
                    break
            if not title:
                for pid in [payload.get("period_id"), *(payload.get("period_ids") or [])]:
                    if isinstance(pid, str) and period_titles.get(pid):
                        title = period_titles[pid]
                        break
        job["display_title"] = title
    return decoded_list


@dataclass
class JobEventSnapshot:
    revision: int
    summary: dict
    running: dict[str, tuple[str, float]]

    def changes_since(self, previous):
        # A status transition can leave every aggregate (even MAX(updated))
        # unchanged. Always invalidate on revision change, including on reconnect.
        if previous is None or self.revision != previous.revision or self.summary["total"] != previous.summary["total"]:
            return self.summary
        changed = [{"id": key, "kind": value[0]} for key, value in self.running.items()
                   if previous.running.get(key) != value]
        return {**self.summary, "progress_jobs": changed} if changed else None


def job_event_snapshot(store, previous: JobEventSnapshot | None):
    with store.connection() as conn:
        conn.execute("BEGIN")
        revision = conn.execute("SELECT revision FROM job_status_revision WHERE singleton=1").fetchone()[0]
        running = {row["id"]: (row["kind"], row["progress"]) for row in conn.execute(
            "SELECT id,kind,progress FROM jobs WHERE state IN ('running','pause_requested','cancel_requested')"
        )}
        # Inserts and state changes advance the revision. Deletions only affect
        # the total. Lease renewals need neither a history aggregate nor an event.
        if (previous is not None and revision == previous.revision
                and conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == previous.summary["total"]):
            summary = previous.summary
            if running != previous.running:
                updated = conn.execute("SELECT COALESCE(MAX(updated),0) FROM jobs").fetchone()[0]
                summary = {**summary, "updated_at": updated}
        else:
            summary = _job_summary(conn)
    return JobEventSnapshot(revision, summary, running)
