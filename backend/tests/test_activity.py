import json

from app.activity import activity_resources, activity_snapshot
from app.core.storage import Store
from app.live_monitoring.service import LiveStore


def test_titlebar_snapshot(tmp_path):
    store = Store(tmp_path / 'activity.db')
    live = LiveStore(store)
    assert activity_snapshot(store)['jobs'] == []
    room = live.create_monitor('https://live.douyin.com/12345678', '夏装')
    sid = live.start_session(room['id'], tmp_path / 'video')
    with store.connection() as conn:
        conn.execute("INSERT INTO live_session_current_product VALUES(?, 'p', '衬衫', 1, 1)", (sid,))
        conn.execute("INSERT INTO objects VALUES('plan','p',1,?,1)",
                     (json.dumps({'clips': [{'source_asset_id': 'a'}]}),))
        conn.execute("INSERT INTO objects VALUES('asset','a',1,?,1)",
                     (json.dumps({'name': 'sample.mp4'}),))
    store.enqueue('import', {'path': r'C:\private\test.mp4'})
    job = store.enqueue('export', {'plan_id': 'p', 'config': 'private'})
    store.claim('worker', kinds=('export',))
    store.progress(job['id'], 'worker', 0.7)
    current = activity_snapshot(store)
    assert current['recordings'][0]['session_id'] == sid
    assert current['recordings'][0]['product_name'] == '衬衫'
    assert current['active'] == 2
    assert current['jobs'][0]['asset_id'] == 'a'
    assert current['jobs'][0]['title'] == 'sample.mp4'
    assert current['jobs'][0]['progress'] == 0.7
    assert current['jobs'][1]['title'] == 'test.mp4'
    assert 'private' not in json.dumps(current)
    store.finish(job['id'], 'worker', 'failed', error='private')
    live.stop_session(room['id'], sid)
    for _ in range(10):
        store.enqueue('analyze', {'asset_id': 'a'})
    final = activity_snapshot(store)
    assert final['recordings'] == []
    assert final['active'] == 11 and len(final['jobs']) == 8
    assert final['recent'][0]['state'] == 'failed'
    assert 'private' not in json.dumps(final)


def test_paused_tasks_are_separate_and_bounded(tmp_path):
    store = Store(tmp_path / 'activity.db')
    LiveStore(store)
    for timestamp in range(4):
        job = store.enqueue('import', {'path': r'C:\private\test.mp4'})
        with store.connection() as conn:
            conn.execute("UPDATE jobs SET state='paused',updated=? WHERE id=?", (timestamp, job['id']))
    snapshot = activity_snapshot(store)
    assert snapshot['active'] == 0
    assert [j['updated'] for j in snapshot['paused']] == [3, 2, 1]
    assert 'private' not in json.dumps(snapshot)


def test_resource_sample(tmp_path):
    sample = activity_resources(tmp_path)
    assert 0 <= sample['cpu_percent'] <= 100
    assert 0 <= sample['memory_percent'] <= 100
    assert sample['free_bytes'] >= 0
    assert activity_resources(tmp_path / 'unavailable')['free_bytes'] is None
