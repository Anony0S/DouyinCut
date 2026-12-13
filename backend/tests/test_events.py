import http.client
import json
import importlib.util
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ['uvicorn', 'fastapi'])


class EventSnapshotTests(unittest.TestCase):
    def test_lease_progress_status_and_delete_have_distinct_notifications(self):
        from app.core.storage import Store
        from app.projects.service import job_event_snapshot
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / 'events.db')
            job = store.enqueue('analyze', {'asset_id': 'a', 'product_name': 'private'})
            store.claim('w')
            initial = job_event_snapshot(store, None)
            self.assertEqual(initial.changes_since(None), initial.summary)
            with patch('app.projects.service._job_summary', side_effect=AssertionError('history rescan')):
                self.assertTrue(store.heartbeat(job['id'], 'w'))
                heartbeat = job_event_snapshot(store, initial)
                self.assertIsNone(heartbeat.changes_since(initial))
                store.progress(job['id'], 'w', 0.7)
                progress = job_event_snapshot(store, heartbeat)
                self.assertEqual(progress.revision, initial.revision)
                self.assertEqual(progress.changes_since(heartbeat), {
                    **progress.summary, 'progress_jobs': [{'id': job['id'], 'kind': 'analyze'}],
                })
                store.progress(job['id'], 'w', 0.7)
                self.assertIsNone(job_event_snapshot(store, progress).changes_since(progress))
            # Even with identical counts and timestamps a transition must reach the UI.
            with store.connection() as conn:
                conn.execute("UPDATE jobs SET state='cancel_requested'")
                conn.execute("UPDATE jobs SET updated=?", (progress.summary['updated_at'],))
            requested = job_event_snapshot(store, progress)
            self.assertEqual(requested.summary, progress.summary)
            self.assertNotEqual(requested.revision, progress.revision)
            self.assertEqual(requested.changes_since(progress), requested.summary)
            store.finish(job['id'], 'w', 'succeeded')
            final = job_event_snapshot(store, requested)
            self.assertEqual(final.changes_since(requested)['active'], 0)
            with store.connection() as conn:
                conn.execute('DELETE FROM jobs')
            deleted = job_event_snapshot(store, final)
            self.assertEqual(deleted.revision, final.revision)
            self.assertEqual(deleted.changes_since(final)['total'], 0)


@unittest.skipUnless(AVAILABLE, 'FastAPI/uvicorn dependencies unavailable')
class EventAuthTests(unittest.TestCase):
    def test_live_stream_accepts_header_even_without_cookie_or_with_stale_cookie(self):
        import uvicorn
        from app.api import create_app
        from app.core.config import Settings
        with tempfile.TemporaryDirectory() as folder:
            sock = socket.socket()
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            app = create_app(Settings(Path(folder), port=port), token='mock-event-session')
            server = uvicorn.Server(uvicorn.Config(app, log_level='critical', timeout_graceful_shutdown=1))
            thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 5
            try:
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(server.started, 'Test server did not start')
                for cookie in (None, f'douyincut_session_{port}=stale-session'):
                    headers = {'X-Session-Token': 'mock-event-session', 'Accept': 'text/event-stream'}
                    if cookie:
                        headers['Cookie'] = cookie
                    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    try:
                        connection.request('GET', '/api/v1/events', headers=headers)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertIn('text/event-stream', response.getheader('Content-Type'))
                        self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                        self.assertEqual(response.readline(), b'event: jobs\n')
                        self.assertEqual(json.loads(response.readline().removeprefix(b'data: ')),
                                         {'total': 0, 'updated_at': 0, 'active': 0,
                                          'attention': 0, 'live_clips_active': 0, 'live_clips_attention': 0})
                        response.close()
                    finally:
                        connection.close()
                for headers in ({}, {'X-Session-Token': 'mock-event-session', 'Origin': 'https://untrusted.example'}):
                    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    try:
                        connection.request('GET', '/api/v1/events', headers=headers)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 401)
                        response.read()
                    finally:
                        connection.close()
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                sock.close()
                self.assertFalse(thread.is_alive(), 'Test server did not stop')
