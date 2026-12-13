import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.integrations.jianying import cover_sync
from app.integrations.jianying.cover_sync import CoverTracker, sync_pending_cover


class CoverSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.draft = self.root / "DC_test"
        self.draft.mkdir()
        self.timeline_id = "A" * 32
        self.marker = self.draft / "douyincut_draft.json"
        self.marker.write_text(json.dumps({"state": "complete", "timeline_cover_pending": self.timeline_id}))
        (self.draft / "Resources").mkdir()
        (self.draft / "Resources" / "DouyinCut_cover.jpg").write_bytes(b"generated cover")

    def initialize_timeline(self, timeline_id=None):
        timeline_id = timeline_id or self.timeline_id
        timeline = self.draft / "Timelines" / timeline_id
        timeline.mkdir(parents=True)
        (timeline.parent / "project.json").write_text(json.dumps({"main_timeline_id": timeline_id}))
        return timeline

    def test_tracker_retries_pending_and_skips_finished_until_reconciliation(self):
        tracker = CoverTracker()
        done = self.root / "DC_done"
        done.mkdir()
        (done / self.marker.name).write_text('{"state":"complete"}')
        with (patch.object(cover_sync, "draft_root", return_value=self.root),
              patch.object(cover_sync.time, "monotonic", return_value=1) as clock,
              patch.object(cover_sync, "_read_marker", wraps=cover_sync._read_marker) as read):
            tracker.sync_pending_covers(None)
            self.assertEqual(read.call_count, 2)
            read.reset_mock()
            timeline = self.initialize_timeline()
            (timeline / "draft_content.json").write_text("{}")
            with patch.object(cover_sync.os, "link", side_effect=PermissionError), self.assertLogs(cover_sync.logger):
                tracker.sync_pending_covers(None)
            tracker.sync_pending_covers(None)
            self.assertEqual((timeline / "draft_cover.jpg").read_bytes(), b"generated cover")
            self.assertEqual([call.args[0] for call in read.call_args_list], [self.draft, self.draft])
            read.reset_mock()
            with patch.object(Path, "glob", side_effect=AssertionError):
                tracker.sync_pending_covers(None)
                read.assert_not_called()
                tracker.created.put(done)
                tracker.sync_pending_covers(None)
                read.assert_called_once_with(done)
            clock.return_value = 62
            tracker.sync_pending_covers(None)
            self.assertEqual(read.call_count, 3)

    def test_tracker_discovers_external_draft_and_resets_on_root_change(self):
        tracker = CoverTracker()
        other = self.root / "other"
        other.mkdir()
        with patch.object(cover_sync, "draft_root", return_value=other) as root:
            tracker.sync_pending_covers(None)
            added = other / "DC_external"
            added.mkdir()
            marker = added / self.marker.name
            marker.write_text("{")
            tracker.mtime_ns = -1
            tracker.sync_pending_covers(None)
            self.assertEqual(tracker.pending, {added})
            marker.write_text('{"state":"building"}')
            tracker.sync_pending_covers(None)
            self.assertEqual(tracker.pending, {added})
            root.return_value = self.root
            tracker.sync_pending_covers(None)
            self.assertEqual(tracker.pending, {self.draft})

    def test_waits_until_complete_timeline_exists_and_only_publishes_once(self):
        timeline = self.initialize_timeline()
        self.assertFalse(sync_pending_cover(self.draft))
        self.assertFalse((timeline / "draft_cover.jpg").exists())
        (timeline / "draft_content.json").write_text("{}")
        self.assertTrue(sync_pending_cover(self.draft))
        cover = timeline / "draft_cover.jpg"
        self.assertEqual(cover.read_bytes(), b"generated cover")
        cover.write_bytes(b"user cover")
        self.assertFalse(sync_pending_cover(self.draft))
        self.assertEqual(cover.read_bytes(), b"user cover")

    def test_existing_user_cover_is_never_replaced(self):
        timeline = self.initialize_timeline()
        (timeline / "draft_content.json").write_text("{}")
        cover = timeline / "draft_cover.jpg"
        cover.write_bytes(b"user cover")
        self.assertTrue(sync_pending_cover(self.draft))
        self.assertEqual(cover.read_bytes(), b"user cover")
        self.assertNotIn("timeline_cover_pending", json.loads(self.marker.read_text(encoding="utf-8")))

    def test_unexpected_timeline_id_is_ignored(self):
        timeline = self.initialize_timeline("B" * 32)
        (timeline / "draft_content.json").write_text("{}")
        self.assertFalse(sync_pending_cover(self.draft))
        self.assertFalse((timeline / "draft_cover.jpg").exists())
