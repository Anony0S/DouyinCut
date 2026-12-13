"""Fill a missing timeline thumbnail after Jianying initializes its project."""
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from queue import Empty, SimpleQueue

from .service import draft_root

logger = logging.getLogger(__name__)


def _read_marker(draft: Path) -> dict:
    marker = json.loads((draft / "douyincut_draft.json").read_text(encoding="utf-8"))
    if not isinstance(marker, dict):
        raise ValueError("Invalid draft marker")
    return marker


def sync_pending_cover(draft: Path) -> bool:
    return _sync_cover(draft, _read_marker(draft))


def _sync_cover(draft: Path, marker: dict) -> bool:
    marker_path = draft / "douyincut_draft.json"
    timeline_id = marker.get("timeline_cover_pending")
    if marker.get("state") != "complete" or not isinstance(timeline_id, str) or not re.fullmatch(r"[A-Fa-f0-9]{32}", timeline_id):
        return False
    project = json.loads((draft / "Timelines" / "project.json").read_text(encoding="utf-8"))
    if not isinstance(project, dict) or project.get("main_timeline_id") != timeline_id:
        return False
    timeline = draft / "Timelines" / timeline_id
    if not (timeline / "draft_content.json").is_file():
        return False
    target = timeline / "draft_cover.jpg"
    source = draft / "Resources" / "DouyinCut_cover.jpg"
    if not target.exists():
        # Publish a complete copy without ever replacing a native/user cover.
        fd, temp_name = tempfile.mkstemp(prefix=".douyincut-cover-", suffix=".tmp", dir=draft)
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                shutil.copyfileobj(input_file, output)
            try:
                os.link(temp_name, target)
            except FileExistsError:
                pass
        finally:
            Path(temp_name).unlink(missing_ok=True)
    marker.pop("timeline_cover_pending")
    fd, temp_name = tempfile.mkstemp(prefix=".douyincut-marker-", suffix=".tmp", dir=draft)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(marker, output, ensure_ascii=False, indent=2)
        os.replace(temp_name, marker_path)
    finally:
        Path(temp_name).unlink(missing_ok=True)
    return True


class CoverTracker:
    """One consumer on the cover thread. The local job slot only posts paths."""

    def __init__(self):
        self.created: SimpleQueue[Path] = SimpleQueue()
        self.root: Path | None = None
        self.mtime_ns = None
        self.rescan_at = 0.0
        self.known: set[Path] = set()
        self.pending: set[Path] = set()

    def sync_pending_covers(self, store) -> None:
        try:
            root = draft_root(store)
            mtime_ns = root.stat().st_mtime_ns
        except (RuntimeError, OSError):
            self.root = None
            return

        now = time.monotonic()
        # Directory timestamps are hints. Reconcile missed additions and in-place
        # marker changes periodically, including after an unavailable root returns.
        full = root != self.root or now >= self.rescan_at
        if full or mtime_ns != self.mtime_ns:
            current = set(root.glob("DC_*"))
            if full:
                self.pending = current.copy()
                self.rescan_at = now + 60
            else:
                self.pending.intersection_update(current)
                self.pending.update(current - self.known)
            self.known = current
            self.root, self.mtime_ns = root, mtime_ns

        while True:
            try:
                draft = self.created.get_nowait()
            except Empty:
                break
            if draft.parent == root:
                self.pending.add(draft)

        for draft in self.pending.copy():
            try:
                marker = _read_marker(draft)
                if marker.get("state") == "complete" and (
                        "timeline_cover_pending" not in marker or _sync_cover(draft, marker)):
                    self.pending.discard(draft)
            except (FileNotFoundError, json.JSONDecodeError):
                # Draft or timeline creation can span multiple polls.
                if not draft.is_dir():
                    self.pending.discard(draft)
            except (OSError, ValueError, TypeError):
                logger.warning("Failed to synchronize Jianying cover for %s", draft, exc_info=True)
