"""Small, read-only snapshot for the desktop title bar."""
import shutil
import time
from pathlib import Path, PureWindowsPath

import psutil

from .core.storage import Store


def activity_resources(data_dir: Path) -> dict:
    """Sample on a worker thread, independently of the progress snapshot."""
    try:
        free = shutil.disk_usage(data_dir).free
    except OSError:
        free = None
    try:
        memory = psutil.virtual_memory().percent
        # Requests can land on different threads. Use an explicit interval
        # instead of psutil's per-thread previous measurement.
        cpu = psutil.cpu_percent(interval=0.2)
    except (OSError, psutil.Error):
        cpu = memory = None
    return {"cpu_percent": cpu, "memory_percent": memory, "free_bytes": free}


def _tasks(conn, selection: str) -> list[dict]:
    # Restrict JSON lookups to the visible rows. Never return payloads, result
    # paths, model configuration or diagnostic text in the title bar response.
    rows = conn.execute(f"""
        WITH tasks AS (
            SELECT id,kind,state,progress,updated,
                COALESCE(json_extract(payload,'$.asset_id'),json_extract(result,'$.asset_id'),
                    (SELECT json_extract(body,'$.clips[0].source_asset_id') FROM objects
                     WHERE kind='plan' AND id=json_extract(j.payload,'$.plan_id')
                     ORDER BY revision DESC LIMIT 1)) AS asset_id,
                CASE WHEN kind='finecut' THEN json_extract(payload,'$.request.session') END AS session_id,
                COALESCE(json_extract(payload,'$.product_name'),json_extract(payload,'$.name'),
                    CASE WHEN kind='import' THEN json_extract(payload,'$.path') END) AS label
            FROM jobs j {selection}
        )
        SELECT id,kind,state,progress,updated,asset_id,session_id,COALESCE(
            CASE WHEN kind='finecut' THEN NULLIF(label,'') END,
            (SELECT NULLIF(json_extract(body,'$.product_name'),'') FROM objects
             WHERE kind='project' AND id=t.asset_id ORDER BY revision DESC LIMIT 1),
            (SELECT json_extract(body,'$.name') FROM objects
             WHERE kind='asset' AND id=t.asset_id ORDER BY revision DESC LIMIT 1),
            label,'') AS title
        FROM tasks t
    """)
    return [{**row, "title": PureWindowsPath(str(row["title"])).name} for row in rows]


def activity_snapshot(store: Store) -> dict:
    active = "WHERE state IN ('running','queued','pause_requested','cancel_requested')"
    with store.connection() as conn:
        observed = time.time()
        conn.execute("BEGIN")
        total = conn.execute(f"SELECT COUNT(*) FROM jobs {active}").fetchone()[0]
        jobs = _tasks(conn, f"{active} ORDER BY state='queued',created,id LIMIT 8")
        paused = _tasks(conn, "WHERE state='paused' ORDER BY updated DESC,id DESC LIMIT 3")
        recent = _tasks(conn, "WHERE state IN ('succeeded','failed') ORDER BY updated DESC,id DESC LIMIT 6")
        recordings = [dict(row) for row in conn.execute("""
            SELECT m.id, m.name, s.id AS session_id, s.started, p.product_name
            FROM live_monitors m JOIN live_sessions s ON s.id=m.current_session_id
            LEFT JOIN live_session_current_product p ON p.session_id=s.id
            WHERE s.status='recording'
            ORDER BY s.started,m.id
        """)]
    return {"time": observed, "active": total, "jobs": jobs, "paused": paused,
            "recent": recent, "recordings": recordings}
