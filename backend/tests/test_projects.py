import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.projects.service import (ProjectDraft, delete_plan, delete_project, job_summary,
                          project_detail, project_list, save_draft)
from app.core.storage import Store


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(Settings(Path(self.temp.name)), token='test')
        self.store = self.app.state.store
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {'X-Session-Token': 'test'}

    def asset(self, identifier):
        self.store.put('asset', {'id': identifier, 'name': f'{identifier}.mp4', 'path': 'local.mp4',
                                'duration_us': 180000000, 'width': 1080, 'height': 1920, 'has_audio': True, 'sha256': identifier})

    def test_server_pagination_search_sort_and_empty_page(self):
        for index in range(55):
            self.asset(f'video-{index:02d}')
        first = project_list(self.store)
        second = project_list(self.store, page=2)
        third = project_list(self.store, page=3)
        self.assertEqual((first['total'], first['pages']), (55, 3))
        self.assertEqual([len(p['items']) for p in (first, second, third)], [24, 24, 7])
        self.assertEqual(len({r['id'] for p in (first, second, third) for r in p['items']}), 55)
        save_draft(self.store, 'video-00', ProjectDraft(product_name='奶黄千层'))
        self.assertEqual(project_list(self.store)['items'][0]['id'], 'video-54')
        self.assertEqual(project_list(self.store, sort='updated')['items'][0]['id'], 'video-00')
        found = project_list(self.store, search='奶黄')
        self.assertEqual([r['id'] for r in found['items']], ['video-00'])
        self.assertEqual(project_list(self.store, search='VIDEO-01')['total'], 1)
        self.assertEqual(project_list(self.store, search="%' OR 1=1 --")['total'], 0)
        beyond = project_list(self.store, page=999)
        self.assertEqual(beyond['page'], 3)
        empty = project_list(self.store, page=99, search='不存在')
        self.assertEqual((empty['page'], empty['pages'], empty['total']), (1, 1, 0))

    def test_list_ranks_active_before_paused_and_uses_one_snapshot(self):
        self.asset('a')
        self.asset('b')
        self.store.put('plan', {'id': 'p', 'clips': [
            {'source_asset_id': 'a', 'source_start_us': 0, 'source_end_us': 42}]})
        active = self.store.enqueue('preview', {'plan_id': 'p'})
        paused = self.store.enqueue('cover', {'asset_id': 'b', 'plan_id': 'p'})
        self.store.control(paused['id'], 'pause')
        with self.store.connection() as conn:
            conn.execute("""INSERT INTO jobs(id,kind,payload,state,created,updated,result)
                VALUES ('import','import','{}','succeeded',1,1,'{"asset_id":"a"}'),
                       ('paused','export','{"plan_id":"p"}','paused',2,2,NULL),
                       ('failed','export','{"plan_id":"p"}','failed',3,3,NULL)""")

        def change_after_snapshot(conn, name):
            conn.execute("SELECT COUNT(*) FROM jobs").fetchone()
            self.store.control(active['id'], 'cancel')
            return False

        with patch('app.projects.service._table_exists', side_effect=change_after_snapshot):
            page = project_list(self.store, status='processing')
        self.assertEqual(page['total'], 1)
        self.assertEqual(page['status_counts']['attention'], 1)
        row, = page['items']
        self.assertEqual((row['id'], row['task_count'], row['primary_job']['id']), ('a', 4, active['id']))
        after = project_list(self.store, status='attention')
        self.assertEqual(after['total'], 2)
        self.assertEqual({r['id']: r['primary_job']['id'] for r in after['items']},
                         {'a': 'paused', 'b': paused['id']})

    def test_status_tracks_analysis_preview_failures_and_current_plan_revision(self):
        self.asset('a')
        task = self.store.enqueue('analyze', {'asset_id': 'a', 'product_name': '针织开衫'})
        self.assertEqual(project_list(self.store)['items'][0]['status'], 'processing')
        self.store.control(task['id'], 'pause')
        self.assertEqual(project_list(self.store, status='paused')['total'], 1)
        self.store.control(task['id'], 'resume')
        self.store.claim('worker')
        self.store.finish(task['id'], 'worker', 'failed', error='失败')
        self.assertEqual(project_list(self.store, status='failed')['total'], 1)
        self.assertEqual(project_list(self.store, search='针织')['total'], 1)
        self.store.control(task['id'], 'retry')
        self.store.claim('worker')
        self.store.finish(task['id'], 'worker', 'succeeded', result={'plan_id': 'p'})
        self.store.put('plan', {'id': 'p', 'revision': 1, 'clips': [
            {'source_asset_id': 'a', 'source_start_us': 1000000, 'source_end_us': 9000000}]})
        preview = self.store.enqueue('preview', {'plan_id': 'p', 'revision': 1})
        self.store.claim('worker')
        self.store.finish(preview['id'], 'worker', 'failed', error='预览失败')
        self.assertEqual(project_list(self.store)['items'][0]['status'], 'failed')
        self.store.control(preview['id'], 'retry')
        self.store.claim('worker')
        self.store.put('export', {'id': 'e', 'plan_id': 'p', 'revision': 1, 'format': 'preview', 'path': 'preview'})
        self.store.finish(preview['id'], 'worker', 'succeeded')
        row = project_list(self.store)['items'][0]
        self.assertEqual((row['status'], row['output_duration_us']), ('completed', 8000000))
        self.store.next_revision('plan', 'p', self.store.get('plan', 'p'))
        self.assertEqual(project_list(self.store)['items'][0]['status'], 'pending')

    def test_project_detail_isolated_restores_draft_and_all_plans_beyond_library_limit(self):
        self.asset('a'); self.asset('b')
        for index in range(115):
            self.store.put('plan', {'id': f'p{index}', 'revision': 1, 'clips': [{'source_asset_id': 'a'}]})
        self.store.put('plan', {'id': 'other', 'revision': 1, 'clips': [{'source_asset_id': 'b'}]})
        self.store.put('candidate', {'id': 'ca', 'source_asset_id': 'a'})
        self.store.put('candidate', {'id': 'cb', 'source_asset_id': 'b'})
        self.store.put('export', {'id': 'ea', 'plan_id': 'p0', 'revision': 1})
        self.store.put('export', {'id': 'eb', 'plan_id': 'other', 'revision': 1})
        self.store.enqueue('analyze', {'asset_id': 'a', 'product_name': '已提交资料'})
        self.store.enqueue('analyze', {'asset_id': 'b', 'product_name': '另一个商品'})
        saved = ProjectDraft(product_name='新资料', duration_tolerance_us=8_000_000, instructions='突出面料', target_duration_us=90000000)
        save_draft(self.store, 'a', saved)
        detail = project_detail(self.store, 'a')
        self.assertEqual(detail['draft'], saved.model_dump())
        self.assertEqual(len(detail['plans']), 115)
        self.assertEqual([r['id'] for r in detail['candidates']], ['ca'])
        self.assertEqual([r['id'] for r in detail['artifacts']], ['ea'])
        self.assertTrue(all(j['payload']['asset_id'] == 'a' for j in detail['jobs']))
        self.assertNotIn('asset_id', detail['jobs'][0])
        self.assertEqual(project_detail(self.store, 'b')['draft']['product_name'], '另一个商品')
        with self.assertRaises(KeyError):
            save_draft(self.store, 'missing', saved)

    def test_workspace_lists_plans_by_first_creation_but_returns_latest_revision(self):
        self.asset('a')
        clips = [{'source_asset_id': 'a'}]
        with patch('app.core.storage.time.time', side_effect=[100, 200, 300]):
            self.store.put('plan', {'id': 'older', 'revision': 1, 'clips': clips})
            self.store.put('plan', {'id': 'newer', 'revision': 1, 'clips': clips})
            self.store.next_revision('plan', 'older', {'id': 'older', 'clips': clips})

        response = self.client.get('/api/v1/projects/a', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(p['id'], p['revision']) for p in response.json()['plans']],
                         [('newer', 1), ('older', 2)])

    def test_workspace_layout_is_saved_with_the_work_directory_and_survives_a_new_app(self):
        url = '/api/v1/settings/workspace-layout'
        self.assertEqual(self.client.put(url, json={'left_width': 420}).status_code, 401)
        self.assertEqual(
            self.client.get(url, headers=self.headers).json(),
            {'left_width': None, 'projects_tasks_pinned': False},
        )
        for width in (420, 512.5):
            saved = self.client.put(url, headers=self.headers, json={'left_width': width})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json(), {'left_width': width, 'projects_tasks_pinned': False})
        pinned = self.client.put(url, headers=self.headers, json={'projects_tasks_pinned': True})
        self.assertEqual(pinned.status_code, 200, pinned.text)
        self.assertEqual(pinned.json(), {'left_width': 512.5, 'projects_tasks_pinned': True})
        with self.store.connection() as conn:
            rows = conn.execute("SELECT COUNT(*) FROM objects WHERE kind='config' AND id='workspace_layout'").fetchone()[0]
        self.assertEqual(rows, 1, 'repeated adjustments replace the saved layout instead of adding revisions')
        for invalid in (100, 20000, 'wide'):
            self.assertEqual(self.client.put(url, headers=self.headers, json={'left_width': invalid}).status_code, 422)
        # The packaged workbench gets a new loopback port on every launch; layout must not depend on it.
        with TestClient(create_app(Settings(Path(self.temp.name), port=18999), token='test')) as restarted:
            self.assertEqual(
                restarted.get(url, headers=self.headers).json(),
                {'left_width': 512.5, 'projects_tasks_pinned': True},
            )
        cleared = self.client.put(url, headers=self.headers, json={'left_width': None})
        self.assertEqual(cleared.json(), {'left_width': None, 'projects_tasks_pinned': True})

    def test_project_list_card_summary_attention_filter_and_pending_imports(self):
        self.asset('a')
        self.asset('b')
        self.asset('c')
        save_draft(self.store, 'a', ProjectDraft(product_name='奶黄千层开衫'))
        save_draft(self.store, 'b', ProjectDraft(product_name='赫本小黑裙'))
        save_draft(self.store, 'c', ProjectDraft(product_name='冰丝针织衫'))

        # Asset a: succeeded plan + cover + jianying draft + export
        self.store.put('plan', {
            'id': 'plan-a', 'revision': 1, 'prompt_name': '通用商品口播',
            'clips': [{'source_asset_id': 'a', 'source_start_us': 0, 'source_end_us': 60_000_000}],
        })
        self.store.put('export', {'id': 'exp-a', 'plan_id': 'plan-a', 'revision': 1, 'format': 'preview', 'path': 'p'})
        cover_job = self.store.enqueue('cover', {'asset_id': 'a', 'plan_id': 'plan-a', 'revision': 1})
        self.store.claim('w')
        self.store.finish(cover_job['id'], 'w', 'succeeded', result={'path': 'c.jpg'})
        jy_job = self.store.enqueue('jianying', {'plan_id': 'plan-a', 'revision': 1})
        self.store.claim('w')
        self.store.finish(jy_job['id'], 'w', 'succeeded', result={'draft_dir': 'd'})

        # Asset b: failed analyze job
        fail_job = self.store.enqueue('analyze', {'asset_id': 'b', 'product_name': '赫本小黑裙'})
        self.store.claim('w')
        self.store.finish(fail_job['id'], 'w', 'failed', error='云端超时')

        # Asset c: paused analyze job
        pause_job = self.store.enqueue('analyze', {'asset_id': 'c', 'product_name': '冰丝针织衫'})
        self.store.control(pause_job['id'], 'pause')

        # Pre-project pending import job
        imp_job = self.store.enqueue('import', {'name': '新录制片段.mp4', 'product_name': '醋酸阔腿裤', 'auto_roughcut': True})

        res = self.client.get('/api/v1/projects', headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data['page_size'], 24)
        self.assertEqual(data['status_counts']['all'], 3)
        self.assertEqual(data['status_counts']['completed'], 1)
        self.assertEqual(data['status_counts']['failed'], 1)
        self.assertEqual(data['status_counts']['paused'], 1)
        self.assertEqual(data['status_counts']['attention'], 2)
        self.assertEqual([item['id'] for item in data['pending_imports']], [imp_job['id']])
        self.assertTrue(data['pending_imports'][0]['auto_roughcut'])

        by_id = {item['id']: item for item in data['items']}
        self.assertEqual(by_id['a']['latest_cover_id'], cover_job['id'])
        self.assertTrue(by_id['a']['has_jianying_draft'])
        self.assertEqual(by_id['a']['latest_plan_prompt_name'], '通用商品口播')
        self.assertIsNone(by_id['a']['primary_job'])
        self.assertEqual(by_id['b']['primary_job']['id'], fail_job['id'])
        self.assertEqual(by_id['c']['primary_job']['id'], pause_job['id'])

        attention = self.client.get('/api/v1/projects?status=attention', headers=self.headers).json()
        self.assertEqual({item['id'] for item in attention['items']}, {'b', 'c'})

        # Deleting a project also cleans up its cached thumbnail file.
        thumb = Path(self.temp.name) / 'previews' / 'thumbnails' / 'a.jpg'
        thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb.write_bytes(b'\xff\xd8fake')
        delete_project(self.store, 'a', Path(self.temp.name))
        self.assertFalse(thumb.exists())

    def test_editing_prompt_library_defaults_survive_failure_and_new_app(self):
        from app.ai.roughcut import DEFAULT_INSTRUCTIONS
        from app.projects.service import new_project_draft
        url = '/api/v1/settings/editing-prompts'
        self.assertEqual(self.client.post(url, json={'name': '新要求', 'prompt': '正文'}).status_code, 401)
        initial = self.client.get(url, headers=self.headers).json()
        self.assertEqual(len(initial), 1)
        self.assertEqual(initial[0]['prompt'], DEFAULT_INSTRUCTIONS)
        self.assertTrue(initial[0]['is_default'])
        self.assertNotIn('60 秒', initial[0]['prompt'])
        self.asset('existing')
        self.asset('new')
        save_draft(self.store, 'existing', ProjectDraft(
            product_name='已编辑', prompt_id=None, prompt_name='', instructions='此项目专用', supplement='跳过尺码'))
        created = self.client.post(url, headers=self.headers, json={
            'name': '  强卖点服饰  ', 'prompt': '  # 规则\n\n- 保留细节，去掉价格  ', 'is_default': False})
        self.assertEqual(created.status_code, 201, created.text)
        custom = created.json()
        self.assertEqual(custom['name'], '强卖点服饰')
        self.assertEqual(custom['prompt'], '# 规则\n\n- 保留细节，去掉价格')
        self.assertFalse(custom['is_default'])
        switched = self.client.post(f"{url}/{custom['id']}/default", headers=self.headers)
        self.assertEqual(switched.status_code, 200, switched.text)
        self.assertTrue(next(item for item in switched.json() if item['id'] == custom['id'])['is_default'])
        self.assertFalse(next(item for item in switched.json() if item['id'] == initial[0]['id'])['is_default'])
        job = self.store.enqueue('analyze', {'asset_id': 'existing'})
        self.store.claim('test-worker')
        self.store.finish(job['id'], 'test-worker', 'failed', error='模型调用失败')
        new_draft = project_detail(self.store, 'new')['draft']
        self.assertEqual(new_draft['prompt_id'], custom['id'])
        self.assertEqual(new_draft['prompt_name'], '强卖点服饰')
        self.assertEqual(new_draft['instructions'], '# 规则\n\n- 保留细节，去掉价格')
        existing_draft = project_detail(self.store, 'existing')['draft']
        self.assertIsNone(existing_draft['prompt_id'])
        self.assertEqual(existing_draft['instructions'], '此项目专用')
        self.assertEqual(existing_draft['supplement'], '跳过尺码')
        live_draft = new_project_draft(self.store, product_name='直播导入')
        self.assertEqual(live_draft.prompt_id, custom['id'])
        self.assertEqual(live_draft.prompt_name, '强卖点服饰')
        self.assertEqual(live_draft.instructions, '# 规则\n\n- 保留细节，去掉价格')
        app = create_app(Settings(Path(self.temp.name)), token='test')
        with TestClient(app) as client:
            persisted = client.get(url, headers=self.headers).json()
            self.assertEqual(len(persisted), 2)
            self.assertTrue(next(item for item in persisted if item['id'] == custom['id'])['is_default'])
        self.assertEqual(self.client.post(url, headers=self.headers, json={'name': '过长', 'prompt': 'x' * 4001}).status_code, 422)
        updated = self.client.put(f"{url}/{custom['id']}", headers=self.headers, json={
            'name': '强卖点升级版', 'prompt': '# 升级规则'})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()['name'], '强卖点升级版')
        self.assertTrue(updated.json()['is_default'])
        deleted = self.client.delete(f"{url}/{custom['id']}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200)
        remaining = self.client.get(url, headers=self.headers).json()
        self.assertEqual(len(remaining), 1)
        self.assertTrue(remaining[0]['is_default'])
        self.assertEqual(self.client.delete(f"{url}/{remaining[0]['id']}", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(url, headers=self.headers).json(), [])
        self.assertEqual(self.client.delete(f"{url}/{custom['id']}", headers=self.headers).status_code, 404)

    def test_tolerance_draft_persists_and_invalid_fields_are_rejected(self):
        self.asset('a')
        draft=ProjectDraft(product_name='测试',duration_tolerance_us=30_000_000).model_dump()
        url='/api/v1/projects/a'
        self.assertEqual(self.client.patch(url,headers=self.headers,json=draft).status_code,200)
        self.assertEqual(self.client.get(url,headers=self.headers).json()['draft']['duration_tolerance_us'],30_000_000)
        for value in (-1,30_000_001,'15000000',False,1.5):
            self.assertEqual(self.client.patch(url,headers=self.headers,json={**draft,'duration_tolerance_us':value}).status_code,422)
        self.assertEqual(self.client.patch(url,headers=self.headers,json={**draft,'target_duration_us':120_000_000}).status_code,200)
        self.assertEqual(self.client.patch(url,headers=self.headers,json={**draft,'target_duration_us':120_000_001}).status_code,422)
        self.assertEqual(self.client.patch(url,headers=self.headers,json={**draft,'product_info':'removed'}).status_code,422)

    def test_auth_validation_and_saved_draft_survive_restart(self):
        self.asset('a')
        self.assertEqual(self.client.get('/api/v1/projects').status_code, 401)
        self.assertEqual(self.client.get('/api/v1/projects/a').status_code, 401)
        self.assertEqual(self.client.patch('/api/v1/projects/a', json={}).status_code, 401)
        for query in ('page=0', 'page_size=101', 'status=bad', 'sort=bad'):
            self.assertEqual(self.client.get('/api/v1/projects?' + query, headers=self.headers).status_code, 422)
        saved = self.client.patch('/api/v1/projects/a', headers=self.headers,
                                  json={'product_name': '测试商品', 'instructions': '去掉价格'})
        self.assertEqual(saved.status_code, 200, saved.text)
        restarted = Store(self.store.path)
        self.assertEqual(project_detail(restarted, 'a')['draft']['product_name'], '测试商品')
        detail = self.client.get('/api/v1/projects/a', headers=self.headers)
        self.assertEqual(detail.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.client.get('/api/v1/projects/missing', headers=self.headers).status_code, 404)
        self.assertEqual(self.client.patch('/api/v1/projects/a', headers=self.headers,
                                          json={'asr_model': 'unexpected'}).status_code, 422)

    def test_project_active_jobs_not_hidden_by_many_newer_jobs(self):
        self.asset('a')
        active = self.store.enqueue('analyze', {'asset_id': 'a', 'product_name': '商品'})
        for index in range(105):
            self.store.enqueue('import', {'path': f'{index}.mp4'})
        detail = project_detail(self.store, 'a')
        self.assertEqual(detail['jobs'][0]['id'], active['id'])
        self.assertEqual(job_summary(self.store)['active'], 106)
        summary = self.client.get('/api/v1/jobs-summary', headers=self.headers)
        self.assertEqual(summary.json()['active'], 106)
        self.assertNotIn('payload', summary.text)

    def test_delete_project_removes_only_managed_local_data_and_preserves_shared_oss_cache(self):
        imports = Path(self.temp.name) / 'recordings' / 'imports'
        imports.mkdir(parents=True)
        imported = imports / 'copy.mp4'
        imported.write_bytes(b'app copy')
        original = Path(self.temp.name) / 'original.mp4'
        original.write_bytes(b'user video')
        self.store.put('asset', {'id':'a','name':'a.mp4','path':str(imported),'sha256':'shared-hash',
                                 'duration_us':10,'width':2,'height':2,'has_audio':True})
        self.store.put('asset', {'id':'b','name':'b.mp4','path':str(original),'sha256':'shared-hash',
                                 'duration_us':10,'width':2,'height':2,'has_audio':True})
        self.store.put('project', {'id':'a','draft':{'product_name':'商品'}})
        self.store.put('plan', {'id':'p','revision':1,'product_id':'product','clips':[
            {'source_asset_id':'a','candidate_id':'c','source_start_us':0,'source_end_us':5}]})
        self.store.put('product', {'id':'product','name':'商品'})
        self.store.put('candidate', {'id':'c','source_asset_id':'a','product_id':'product'})
        self.store.put('transcript', {'id':'t','segment':{'source_asset_id':'a','text':'口播'}})
        output = Path(self.temp.name) / 'exports' / 'out'
        output.mkdir(parents=True)
        self.store.put('export', {'id':'e','plan_id':'p','path':str(output)})
        self.store.enqueue('import', {'path':str(imported)})
        import_job = self.store.claim('worker')
        self.store.finish(import_job['id'], 'worker', 'succeeded', result={'asset_id':'a'})
        self.store.cache('qwen-audio-v1:shared-hash:provider:model:0:10', {'response':'cached'})
        result = delete_project(self.store, 'a', Path(self.temp.name))
        self.assertEqual(result['deleted_plans'], 1)
        self.assertFalse(imported.exists())
        self.assertFalse(output.exists())
        self.assertTrue(original.exists(), 'A source outside the managed imports directory is user-owned')
        self.assertEqual(self.store.get('asset','b')['id'], 'b')
        self.assertEqual(self.store.cached('qwen-audio-v1:shared-hash:provider:model:0:10'), {'response':'cached'})
        self.assertEqual(self.store.jobs(), [])
        for kind, identifier in [('asset','a'),('plan','p'),('product','product'),('candidate','c')]:
            with self.assertRaises(KeyError): self.store.get(kind, identifier)
        self.assertEqual(self.store.list('transcript'), [])

    def test_delete_plan_keeps_source_transcript_and_other_plans(self):
        self.asset('a')
        for plan_id, product_id, candidate_id in [('p1','prod1','c1'),('p2','prod2','c2')]:
            self.store.put('plan', {'id':plan_id,'revision':1,'product_id':product_id,'clips':[
                {'source_asset_id':'a','candidate_id':candidate_id,'source_start_us':0,'source_end_us':5}]})
            self.store.put('product', {'id':product_id,'name':plan_id})
            self.store.put('candidate', {'id':candidate_id,'source_asset_id':'a','product_id':product_id})
        self.store.put('transcript', {'id':'t','segment':{'source_asset_id':'a','text':'口播'}})
        output = Path(self.temp.name) / 'previews' / 'preview'
        output.mkdir(parents=True)
        self.store.put('export', {'id':'e1','plan_id':'p1','path':str(output)})
        delete_plan(self.store, 'p1', Path(self.temp.name))
        with self.assertRaises(KeyError): self.store.get('plan','p1')
        self.assertEqual(self.store.get('plan','p2')['id'],'p2')
        self.assertEqual(self.store.get('product','prod2')['id'],'prod2')
        with self.assertRaises(KeyError): self.store.get('product','prod1')
        self.assertEqual(len(self.store.list('transcript')),1)
        self.assertFalse(output.exists())

    def test_delete_plan_rejects_active_jianying_draft_generation(self):
        self.asset('a')
        self.store.put('plan', {'id':'p','revision':1,'product_id':'product','clips':[
            {'source_asset_id':'a','candidate_id':'c','source_start_us':0,'source_end_us':5}]})
        self.store.put('product', {'id':'product','name':'p'})
        self.store.put('candidate', {'id':'c','source_asset_id':'a','product_id':'product'})
        self.store.enqueue('jianying', {'plan_id':'p','revision':1})
        with self.assertRaisesRegex(ValueError, '正在处理'):
            delete_plan(self.store, 'p', Path(self.temp.name))
        self.assertEqual(self.store.get('plan','p')['id'], 'p')

    def test_delete_project_rejects_active_jobs_without_deleting_asset(self):
        self.asset('a')
        self.store.enqueue('analyze', {'asset_id':'a'})
        response = self.client.delete('/api/v1/projects/a', headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.store.get('asset','a')['id'],'a')
        self.assertEqual(self.client.delete('/api/v1/projects/missing', headers=self.headers).status_code, 404)


if __name__ == '__main__':
    unittest.main()
