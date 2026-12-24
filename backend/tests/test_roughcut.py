import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.core.config import Settings
from app.core.domain import Asset, Transcript
from app.ai.providers import ASR_CHUNK_US, CloudConfig, ProviderError, audio_segments, transcribe
from app.ai.roughcut import (DEFAULT_INSTRUCTIONS, RoughcutRequest, TimeSelection,
                          candidates_from_intervals, select_intervals, validate_transcripts,
                          validate_selection_duration)
from app.core.storage import Store
from app.worker import Cancelled, Worker


def indexed_clips(*ranges):
    return json.dumps({'clips': [{'start_index': start, 'end_index': end} for start, end in ranges]},
                      separators=(',', ':'))


class RoughcutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = Settings(self.root / 'data')
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.asset = Asset(id='one-garment', path=str(self.root / 'source.mp4'), name='奶黄千层.mp4',
                           sha256='mock-hash', duration_us=250_000_000, width=160, height=120, has_audio=True)
        self.config = CloudConfig(base_url='https://text.example/v1', planner_model='test-text-model',
                                  asr_base_url='https://speech.example', asr_model='qwen-audio-3.1-asr-flash',
                                  oss_endpoint='https://oss-cn-beijing.aliyuncs.com', oss_bucket='test-bucket')
        self.sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 10_000_000,
                                     end_us=i * 10_000_000 + 5_000_000, text=text)
                          for i, text in enumerate(['上身很显瘦。', '今天只要九十九。', '面料柔软透气。'])]
        self.selection = TimeSelection.model_validate({'clips': [
            {'start_ms': 20000, 'end_ms': 25000},
            {'start_ms': 0, 'end_ms': 5000}]})

    def test_real_two_minute_chunks_map_every_sentence_and_tail_and_reuse_cache(self):
        self.assertEqual(ASR_CHUNK_US, 120_000_000)
        response = {'output': {'sentences': [
            {'begin_time': 600, 'end_time': 1500, 'text': '第一句'},
            {'begin_time': 2000, 'end_time': 3800, 'text': '第二句'}]}}
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.extract_audio') as extract, \
                patch('app.ai.providers.upload_audio', return_value='https://oss.example/audio'), \
                patch('app.ai.providers.cloud_json', return_value=response) as network:
            rows = transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None)
            self.assertEqual([(c.kwargs['start_us'], c.kwargs['end_us']) for c in extract.call_args_list],
                             [(0, 120_000_000), (120_000_000, 240_000_000), (240_000_000, 250_000_000)])
            self.assertEqual([(t.start_us, t.end_us) for t in rows],
                             [(600_000, 1_500_000), (2_000_000, 3_800_000),
                              (120_600_000, 121_500_000), (122_000_000, 123_800_000),
                              (240_600_000, 241_500_000), (242_000_000, 243_800_000)])
            for call in network.call_args_list:
                self.assertEqual(call.kwargs, {'sse': False, 'operation': 'asr', 'timeout_seconds': 300})
            self.assertEqual(validate_transcripts(rows, self.asset), rows)
            self.assertEqual(transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None), rows)
            self.assertEqual(network.call_count, 3)

    def test_planner_receives_all_text_and_product_and_defaults_without_images(self):
        request = RoughcutRequest(product_name='奶黄千层', instructions='')
        response = {'choices': [{'message': {'content': indexed_clips((2, 2), (0, 0))}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            self.assertEqual(select_intervals(self.sentences, request, self.config, self.asset.duration_us), self.selection)
        payload = network.call_args.args[2]
        self.assertEqual([m['role'] for m in payload['messages']], ['system', 'user'])
        self.assertIsInstance(payload['messages'][0]['content'], str)
        self.assertIsInstance(payload['messages'][1]['content'], str)
        prompt = json.loads(payload['messages'][1]['content'])
        self.assertNotIn('product_info', prompt)
        self.assertEqual(prompt['duration_tolerance_ms'], 15000)
        self.assertEqual(prompt['instructions'], DEFAULT_INSTRUCTIONS)
        self.assertEqual(prompt['transcript'], [[0, 0, 5000, 5000, '上身很显瘦。'],
                                               [1, 10000, 15000, 5000, '今天只要九十九。'],
                                               [2, 20000, 25000, 5000, '面料柔软透气。']])
        self.assertEqual(prompt['source_duration_ms'], 250000)
        self.assertNotIn('image_url', json.dumps(payload))
        self.assertEqual(network.call_args.kwargs, {'timeout_seconds': 300, 'operation': 'planner'})

    def test_planner_appends_video_supplement_and_build_plan_preserves_prompt_name(self):
        from app.media.editing import build_plan
        request = RoughcutRequest(
            product_name='奶黄千层',
            prompt_id='p1',
            prompt_name='强卖点模板',
            instructions='# 模板规则\n- 保留上身',
            supplement='  跳过尺码口播  ',
            target_duration_us=75_000_000,
        )
        response = {'choices': [{'message': {'content': indexed_clips((2, 2), (0, 0))}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            select_intervals(self.sentences, request, self.config, self.asset.duration_us)
        prompt = json.loads(network.call_args.args[2]['messages'][1]['content'])
        self.assertEqual(prompt['target_duration_ms'], 75000)
        self.assertEqual(prompt['instructions'], '# 模板规则\n- 保留上身\n\n## 本视频补充要求\n跳过尺码口播')
        from app.core.domain import Product
        from app.ai.roughcut import candidates_from_intervals, combine_instructions
        product = Product(name='奶黄千层', confirmed=True)
        candidates = candidates_from_intervals(self.selection, self.sentences, product.id)
        plan = build_plan(
            product, candidates, {self.asset.id: self.asset}, self.sentences,
            request.target_duration_us, combine_instructions(request.instructions, request.supplement),
            ordered_ids=[c.id for c in candidates], tolerance_us=request.duration_tolerance_us,
            prompt_name=request.prompt_name,
        )
        self.assertEqual(plan.prompt_name, '强卖点模板')
        self.assertIn('## 本视频补充要求', plan.instructions)

    def test_short_filler_filter_keeps_short_meaningful_text_and_exact_thresholds(self):
        rows = [
            (5000, 5400, '嗯，啊。'),
            (5500, 5900, '不透。'),
            (6000, 6400, '嗯嗯嗯嗯嗯。'),
            (6500, 7500, '嗯。'),
        ]
        sentences = [self.sentences[0], *[
            Transcript(source_asset_id=self.asset.id, start_us=start * 1000, end_us=end * 1000, text=text)
            for start, end, text in rows
        ], self.sentences[-1]]
        unfiltered_content = ''
        unfiltered_system = ''
        for options, retained in ((None, rows), ({}, rows[1:]),
                                  ({'max_chars': 2, 'max_duration_ms': 1100}, rows[:3])):
            request = RoughcutRequest(product_name='测试', short_filler_filter=options)
            last_index = len(retained) + 1
            response = {'choices': [{'message': {'content': indexed_clips((last_index, last_index), (0, 0))}}]}
            with self.subTest(options=options), \
                    patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                    patch('app.ai.roughcut.cloud_json', return_value=response) as network:
                self.assertEqual(select_intervals(sentences, request, self.config, self.asset.duration_us), self.selection)
            messages = network.call_args.args[2]['messages']
            system_content, user_content = messages[0]['content'], messages[1]['content']
            prompt = json.loads(user_content)
            self.assertEqual(prompt['transcript'][1:-1],
                             [[index, start, end, end - start, text] for index, (start, end, text) in enumerate(retained, 1)])
            if options is None:
                unfiltered_content = user_content
                unfiltered_system = system_content
            else:
                self.assertLess(len(user_content), len(unfiltered_content))
                self.assertEqual(system_content, unfiltered_system)

    def test_short_filler_filter_sends_original_when_every_row_would_be_removed(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=0, end_us=500_000, text='嗯。')]
        response = {'choices': [{'message': {'content': indexed_clips((0, 0))}}]}
        request = RoughcutRequest(product_name='测试', short_filler_filter={})
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            select_intervals(sentences, request, self.config, self.asset.duration_us)
        content = network.call_args.args[2]['messages'][1]['content']
        self.assertEqual(json.loads(content)['transcript'], [[0, 0, 500, 500, '嗯。']])

    def test_text_only_asr_keeps_response_for_hover_and_retry_never_repays(self):
        response = {'output': {'text': '只有整段文本'}, 'request_id': 'text-only-request'}
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.extract_audio'), \
                patch('app.ai.providers.upload_audio', return_value='https://oss.example/audio'), \
                patch('app.ai.providers.cloud_json', return_value=response) as network:
            for _ in range(2):
                with self.assertRaisesRegex(ProviderError, '缺少句级时间戳') as raised:
                    transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                               require_sentence_timing=True)
                self.assertEqual(json.loads(raised.exception.details['response_body']), response)
            network.assert_called_once()

    def test_selection_omits_price_and_reorders_exact_source_sentences(self):
        clips = candidates_from_intervals(self.selection, self.sentences, 'product')
        self.assertEqual([(c.start_us, c.end_us) for c in clips], [(20_000_000, 25_000_000), (0, 5_000_000)])
        self.assertEqual([c.evidence for c in clips], ['面料柔软透气。', '上身很显瘦。'])


    def test_coarse_wrong_source_overlapping_or_out_of_bounds_asr_cannot_cut(self):
        for rows in ([], [self.sentences[0].model_copy(update={'timing': 'audio_chunk'})],
                     [self.sentences[0].model_copy(update={'source_asset_id': 'wrong'})],
                     [self.sentences[0].model_copy(update={'end_us': self.asset.duration_us + 1})],
                     [self.sentences[0], self.sentences[1].model_copy(update={'start_us': 1})]):
            with self.subTest(rows=rows), self.assertRaises(ProviderError):
                validate_transcripts(rows, self.asset)

    def test_bad_planner_result_retains_full_cloud_response(self):
        response = {'request_id': 'test-request', 'choices': [{'message': {'content': '{"clips":[]}'}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response):
            with self.assertRaises(ProviderError) as raised:
                select_intervals(self.sentences, RoughcutRequest(product_name='test'), self.config, self.asset.duration_us)
        self.assertEqual(json.loads(raised.exception.details['response_body']), response)

    def test_planner_accepts_single_json_block_after_analysis(self):
        expected = self.selection.model_dump()
        reply = json.loads(indexed_clips((2, 2), (0, 0)))
        reply['clips'][0]['reason'] = '冗余说明'
        content = f'我先通读转写。\n```json\n{json.dumps(reply)}\n```\n以上是选片结果。'
        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            result = select_intervals(self.sentences, RoughcutRequest(product_name='test'),
                                      self.config, self.asset.duration_us)
        self.assertEqual(result.model_dump(), expected)
        self.assertIn('不要输出时间戳、分析、理由', network.call_args.args[2]['messages'][0]['content'])
        self.assertIn('不要把核对过程写入回复正文', network.call_args.args[2]['messages'][0]['content'])
        network.assert_called_once()

    def test_planner_accepts_unique_bare_json_after_analysis_prose(self):
        expected = self.selection.model_dump()
        bare_json = indexed_clips((2, 2), (0, 0))
        for content in (
            f'Let me calculate carefully.\nSum: 5000+5000 = 10000ms\n\n{bare_json}',
            f'参考上限 {{"max_total_duration_ms": 75000}}，核对后结果如下：\n{bare_json}',
            f'草稿 {{目标}} 完成：\n{bare_json}\n以上。',
        ):
            response = {'choices': [{'finish_reason': 'stop', 'message': {'content': content}}]}
            with self.subTest(content=content), patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                    patch('app.ai.roughcut.cloud_json', return_value=response) as network:
                result = select_intervals(self.sentences, RoughcutRequest(product_name='test'),
                                          self.config, self.asset.duration_us)
                self.assertEqual(result.model_dump(), expected)
                network.assert_called_once()

    def test_extract_top_level_json_objects_strips_trailing_commas_and_preserves_strings(self):
        from app.ai.roughcut import _extract_top_level_json_objects

        trailing_only = '{"clips": [{"start_index": 2, "end_index": 2,}, {"start_index": 0, "end_index": 0,},],}'
        objs = _extract_top_level_json_objects(trailing_only)
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0][1], {'clips': [{'start_index': 2, 'end_index': 2}, {'start_index': 0, 'end_index': 0}]})

        escaped_quotes_with_string_commas = r'{"caption": "主播说\"真显瘦\", } 和 , ] 都保留", "items": [1, 2,],}'
        objs_escaped = _extract_top_level_json_objects(escaped_quotes_with_string_commas)
        self.assertEqual(len(objs_escaped), 1)
        self.assertEqual(objs_escaped[0][1], {'caption': '主播说"真显瘦", } 和 , ] 都保留', 'items': [1, 2]})

        combined = '{"caption": "主播说"真显瘦"版型，保留, } 和 , ]", "items": [1, 2,],}'
        objs2 = _extract_top_level_json_objects(combined)
        self.assertEqual(len(objs2), 1)
        self.assertEqual(objs2[0][1], {'caption': '主播说"真显瘦"版型，保留, } 和 , ]', 'items': [1, 2]})

        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': trailing_only}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response):
            result = select_intervals(self.sentences, RoughcutRequest(product_name='test'),
                                      self.config, self.asset.duration_us)
        self.assertEqual(result.model_dump(), self.selection.model_dump())

    def test_planner_rejects_ambiguous_json_blocks_and_string_indexes(self):
        block = f'```json\n{indexed_clips((0, 0))}\n```'
        bare = indexed_clips((0, 0))
        for content, error in ((f'{block}\n或\n{block}', '找不到唯一'),
                               (f'{bare}\n或\n{indexed_clips((2, 2))}', '找不到唯一'),
                               ('纯分析文字，没有任何选片对象。', '找不到唯一'),
                               (indexed_clips(('0', 0)), 'clips.0.start_index'),
                               (self.selection.model_dump_json(), 'clips.0.start_index')):
            response = {'choices': [{'message': {'content': content}}]}
            with self.subTest(content=content), patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                    patch('app.ai.roughcut.cloud_json', return_value=response) as network:
                with self.assertRaisesRegex(ProviderError, error) as raised:
                    select_intervals(self.sentences, RoughcutRequest(product_name='test'),
                                     self.config, self.asset.duration_us)
                self.assertEqual(json.loads(raised.exception.details['response_body']), response)
                network.assert_called_once()

    def duration_fixture(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 9_620_000,
                                end_us=(i + 1) * 9_620_000, text=f'完整卖点{i}。') for i in range(10)]
        selection = TimeSelection.model_validate({'clips': [
            {'start_ms': t.start_us // 1000, 'end_ms': t.end_us // 1000}
            for t in sentences]})
        return sentences, selection

    def test_planner_corrects_96_second_selection_using_latest_duration_feedback(self):
        sentences, oversized = self.duration_fixture()
        corrected = oversized.model_copy(update={'clips': oversized.clips[:6]})
        replies = [indexed_clips(*((index, index) for index in range(count))) for count in (10, 8, 6)]
        responses = [{'choices': [{'message': {'content': reply}}]} for reply in replies]
        request = RoughcutRequest(product_name='测试', target_duration_us=60_000_000, duration_tolerance_us=0)
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=responses) as network:
            result = select_intervals(sentences, request, self.config, self.asset.duration_us)
        self.assertEqual(result, corrected)
        self.assertEqual(network.call_count, 3)
        first = network.call_args_list[0].args[2]['messages']
        self.assertEqual(len(first), 2)
        self.assertEqual([m['role'] for m in first], ['system', 'user'])
        prompt = json.loads(first[1]['content'])
        self.assertEqual(prompt['max_total_duration_ms'], 60000)
        for call, previous, total, count in zip(network.call_args_list[1:], replies, (96200, 76960), (10, 8)):
            messages = call.args[2]['messages']
            self.assertEqual(messages[:2], first)
            self.assertEqual(messages[-2], {'role': 'assistant', 'content': previous})
            lines = messages[-1]['content'].splitlines()
            feedback = json.loads(lines[1])
            self.assertIn('不要输出时间戳、分析、理由', lines[-1])
            self.assertEqual(feedback['actual_total_duration_ms'], total)
            self.assertEqual(feedback['max_total_duration_ms'], 60000)
            self.assertEqual(feedback['minimum_reduction_ms'], total - 60000)
            self.assertEqual(len(feedback['clip_durations']), count)
            self.assertEqual(feedback['clip_durations'][0], {
                'position': 1, 'start_index': 0, 'end_index': 0, 'duration_ms': 9620, 'exceeds_max_clip': False})
            self.assertIn('完整', messages[-1]['content'])
        # Model-chosen complete intervals are preserved, never trimmed locally.
        self.assertEqual(result.clips, oversized.clips[:6])

    def test_planner_stops_after_two_corrections_and_retains_last_response(self):
        sentences, _ = self.duration_fixture()
        oversized = indexed_clips(*((index, index) for index in range(len(sentences))))
        invalid_boundary = indexed_clips((0, 10))
        responses = [{'request_id': f'attempt-{i}', 'choices': [
            {'message': {'content': content}}]} for i, content in enumerate(
                (oversized, invalid_boundary, oversized))]
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=responses) as network:
            with self.assertRaisesRegex(ProviderError, '自动纠正 2 次') as raised:
                select_intervals(sentences, RoughcutRequest(product_name='测试', duration_tolerance_us=30_000_000),
                                 self.config, self.asset.duration_us)
        self.assertEqual(network.call_count, 3)
        self.assertIn('第 1 段索引 0–10 无效', network.call_args.args[2]['messages'][-1]['content'])
        self.assertIn('96.2 秒', str(raised.exception))
        self.assertEqual(json.loads(raised.exception.details['response_body']), responses[-1])

    def test_planner_splits_10_8_seconds_at_shared_sentence_boundary_without_cloud_retry(self):
        boundaries = [(166240000, 170680000), (170680000, 174200000), (174200000, 177040000)]
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=start, end_us=end, text=f'卖点{i}。')
                     for i, (start, end) in enumerate(boundaries)]
        response = {'choices': [{'message': {'content': indexed_clips((0, 2))}}]}
        self.store.put('asset', self.asset.model_dump())
        job = self.store.enqueue('analyze', {'asset_id': self.asset.id, 'product_name': '测试',
                                           'config': self.config.model_dump()})
        with patch('app.ai.providers.transcribe', return_value=sentences), \
                patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            Worker(self.settings).run_once()
        result = self.store.job(job['id'])
        self.assertEqual(result['state'], 'succeeded', result.get('error'))
        network.assert_called_once()
        self.assertEqual([(c['start_ms'], c['end_ms']) for c in result['result']['selected_intervals']],
                         [(166240, 174200), (174200, 177040)])
        plan = self.store.get('plan', result['result']['plan_id'])
        self.assertEqual(sum(c['source_end_us'] - c['source_start_us'] for c in plan['clips']), 10_800_000)
        self.assertEqual([s['text'] for s in plan['subtitles']], [t.text for t in sentences])
        self.assertEqual(result['result']['selected_intervals'], [
            {'start_ms': 166240, 'end_ms': 174200}, {'start_ms': 174200, 'end_ms': 177040}])

    def test_worker_preserves_model_opening_and_narrative_order_after_local_split(self):
        boundaries = [(0, 5_000_000), (166_240_000, 170_680_000),
                      (170_680_000, 174_200_000), (174_200_000, 177_040_000)]
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=start, end_us=end, text=f'完整口播{i}。')
                     for i, (start, end) in enumerate(boundaries)]
        response = {'choices': [{'message': {'content': indexed_clips((1, 3), (0, 0))}}]}
        self.store.put('asset', self.asset.model_dump())
        job = self.store.enqueue('analyze', {'asset_id': self.asset.id, 'product_name': '测试',
                                           'config': self.config.model_dump()})
        with patch('app.ai.providers.transcribe', return_value=sentences), \
                patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            Worker(self.settings).run_once()
        result = self.store.job(job['id'])
        self.assertEqual(result['state'], 'succeeded', result.get('error'))
        network.assert_called_once()
        self.assertEqual([(c['start_ms'], c['end_ms']) for c in result['result']['selected_intervals']],
                         [(166240, 174200), (174200, 177040), (0, 5000)])
        plan = self.store.get('plan', result['result']['plan_id'])
        self.assertEqual([c['source_start_us'] for c in plan['clips']], [166_240_000, 174_200_000, 0])
        self.assertEqual([c['timeline_start_us'] for c in plan['clips']], [0, 7_960_000, 10_800_000])
        self.assertEqual([s['text'] for s in plan['subtitles']],
                         [t.text for t in sentences[1:]] + [sentences[0].text])

    def test_planner_splits_single_long_clip_without_changing_sentence_boundaries(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 5_000_000,
                                end_us=(i + 1) * 5_000_000, text=f'卖点{i}。') for i in range(3)]
        oversized = indexed_clips((0, 2))
        corrected = TimeSelection.model_validate({'clips': [
            {'start_ms': 0, 'end_ms': 10000},
            {'start_ms': 10000, 'end_ms': 15000}]})
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value={
                    'choices': [{'message': {'content': oversized}}]}) as network:
            self.assertEqual(select_intervals(sentences, RoughcutRequest(product_name='测试'),
                                              self.config, self.asset.duration_us), corrected)
        network.assert_called_once()

    def test_planner_cannot_locally_split_indivisible_sentence_or_remove_gap(self):
        for boundaries in ([(0, 10800000)], [(0, 6000000), (6800000, 10800000)]):
            sentences = [Transcript(source_asset_id=self.asset.id, start_us=start, end_us=end, text=f'卖点{i}。')
                         for i, (start, end) in enumerate(boundaries)]
            response = {'choices': [{'message': {'content': indexed_clips((0, len(sentences) - 1))}}]}
            with self.subTest(boundaries=boundaries), \
                    patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                    patch('app.ai.roughcut.cloud_json', return_value=response) as network:
                with self.assertRaisesRegex(ProviderError, '自动纠正 2 次'):
                    select_intervals(sentences, RoughcutRequest(product_name='测试'),
                                     self.config, self.asset.duration_us)
                self.assertEqual(network.call_count, 3)
        feedback = json.loads(network.call_args.args[2]['messages'][-1]['content'].splitlines()[1])
        self.assertEqual(feedback['longest_clip_duration_ms'], 10800)
        self.assertEqual(feedback['max_clip_duration_ms'], 10000)
        self.assertEqual(feedback['clip_durations'], [{
            'position': 1, 'start_index': 0, 'end_index': 1, 'duration_ms': 10800, 'exceeds_max_clip': True,
            'sentences': [[0, 0, 6000, 6000], [1, 6800, 10800, 4000]],
        }])

    def test_local_split_does_not_bypass_total_duration_limit(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 5_000_000,
                                end_us=(i + 1) * 5_000_000, text=f'卖点{i}。') for i in range(18)]
        oversized = indexed_clips(*((index, index + 2) for index in range(0, 18, 3)))
        corrected = TimeSelection.model_validate({'clips': [
            {'start_ms': i * 5000, 'end_ms': (i + 1) * 5000} for i in range(12)]})
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': oversized}}]},
                    {'choices': [{'message': {'content': indexed_clips(*((i, i) for i in range(12)))}}]}]) as network:
            self.assertEqual(select_intervals(sentences, RoughcutRequest(product_name='测试'),
                                              self.config, self.asset.duration_us), corrected)
        self.assertEqual(network.call_count, 2)
        feedback = json.loads(network.call_args.args[2]['messages'][-1]['content'].splitlines()[1])
        self.assertEqual(feedback['actual_total_duration_ms'], 90000)
        self.assertEqual(feedback['minimum_reduction_ms'], 15000)
        self.assertEqual(len(feedback['clip_durations']), 6)
        self.assertEqual(feedback['clip_durations'][0], {
            'position': 1, 'start_index': 0, 'end_index': 2, 'duration_ms': 15000, 'exceeds_max_clip': False,
            'sentences': [[0, 0, 5000, 5000], [1, 5000, 10000, 5000], [2, 10000, 15000, 5000]],
        })

    def test_planner_corrects_out_of_range_index_using_original_transcript(self):
        boundaries = [(363920, 368000), (371520, 373800), (391200, 394280), (394280, 398040)]
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=start * 1000, end_us=end * 1000,
                                text=f'完整卖点{i}。') for i, (start, end) in enumerate(boundaries)]
        valid_second = {'start_ms': 391200, 'end_ms': 398040}
        invalid = indexed_clips((0, 4), (2, 3))
        corrected = {'clips': [{'start_ms': 363920, 'end_ms': 368000}, valid_second]}
        responses = [{'choices': [{'message': {'content': result}}]} for result in (invalid, indexed_clips((0, 0), (2, 3)))]
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=responses) as network:
            result = select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, 1_200_000_000)
        self.assertEqual(result.model_dump(), corrected)
        self.assertEqual(network.call_count, 2)
        messages = network.call_args.args[2]['messages']
        self.assertEqual(messages[:2], network.call_args_list[0].args[2]['messages'])
        self.assertEqual(messages[-2]['content'], invalid)
        self.assertIn('第 1 段索引 0–4 无效', messages[-1]['content'])

    def test_planner_corrects_overlapping_clips_and_stops_after_budget(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 5_000_000,
                                end_us=(i + 1) * 5_000_000, text=f'卖点{i}。') for i in range(3)]
        overlapping = indexed_clips((2, 2), (0, 2))
        fixed = indexed_clips((2, 2), (0, 1))
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': overlapping}}]},
                    {'choices': [{'message': {'content': fixed}}]}]) as network:
            result = select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, self.asset.duration_us)
        self.assertEqual(network.call_count, 2)
        self.assertEqual(result.model_dump(), {'clips': [
            {'start_ms': 10000, 'end_ms': 15000}, {'start_ms': 0, 'end_ms': 10000}]})
        correction_msg = network.call_args.args[2]['messages'][-1]['content']
        self.assertIn('第 2 段（索引 0–2）与第 1 段（索引 2–2）重叠或重复', correction_msg)
        self.assertIn('被提前到开头的句子', correction_msg)

        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value={
                    'choices': [{'message': {'content': indexed_clips((0, 2), (0, 2))}}]}) as network:
            with self.assertRaisesRegex(ProviderError, '重叠或重复.*自动纠正 2 次'):
                select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, self.asset.duration_us)
        self.assertEqual(network.call_count, 3)

    def test_planner_reports_all_overlaps_with_sentence_context_and_duration_in_one_correction(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 3_000_000,
                                end_us=(i + 1) * 3_000_000, text=f'卖点句{i}。') for i in range(45)]
        # Reproduces partial adjacent overlap (40-42 vs 39-41), hook overlap (10-10 vs 9-11), and total > 20s.
        problematic = indexed_clips((10, 10), (9, 11), (20, 22), (40, 42), (39, 41))
        fixed = indexed_clips((10, 10), (20, 21), (39, 41))
        request = RoughcutRequest(product_name='测试', target_duration_us=15_000_000, duration_tolerance_us=5_000_000)
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': problematic}}]},
                    {'choices': [{'message': {'content': fixed}}]}]) as network:
            result = select_intervals(sentences, request, self.config, 200_000_000)
        self.assertEqual(network.call_count, 2)
        self.assertEqual(result.model_dump(), {'clips': [
            {'start_ms': 30000, 'end_ms': 33000},
            {'start_ms': 60000, 'end_ms': 66000},
            {'start_ms': 117000, 'end_ms': 126000},
        ]})
        lines = network.call_args.args[2]['messages'][-1]['content'].splitlines()
        self.assertIn('第 2 段（索引 9–11）与第 1 段（索引 10–10）重叠或重复', lines[0])
        self.assertIn('第 5 段（索引 39–41）与第 4 段（索引 40–42）重叠或重复', lines[0])
        self.assertIn('超过目标 15 秒', lines[0])
        self.assertIn('不要输出时间戳、分析、理由', lines[-1])
        feedback = json.loads(lines[1])
        self.assertEqual(feedback['valid_index_range'], [0, 44])
        self.assertEqual(feedback['overlap_conflicts'], [
            {
                'position': 2, 'start_index': 9, 'end_index': 11,
                'conflicts_with_position': 1, 'conflicts_with_start_index': 10, 'conflicts_with_end_index': 10,
                'overlap_start_index': 10, 'overlap_end_index': 10,
            },
            {
                'position': 5, 'start_index': 39, 'end_index': 41,
                'conflicts_with_position': 4, 'conflicts_with_start_index': 40, 'conflicts_with_end_index': 42,
                'overlap_start_index': 40, 'overlap_end_index': 41,
            },
        ])
        self.assertEqual([row[0] for row in feedback['conflict_sentences']], [9, 10, 11, 39, 40, 41, 42])
        self.assertEqual(feedback['conflict_sentences'][-1][4], '卖点句42。')
        self.assertEqual(feedback['actual_total_duration_ms'], 39000)
        self.assertEqual(feedback['max_total_duration_ms'], 20000)
        self.assertEqual(feedback['minimum_reduction_ms'], 19000)
        self.assertEqual(len(feedback['clip_durations']), 5)
        self.assertEqual(feedback['clip_durations'][3]['position'], 4)
        self.assertEqual(feedback['clip_durations'][4]['position'], 5)

    def test_planner_reports_multiple_index_and_overlap_errors_together(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 3_000_000,
                                end_us=(i + 1) * 3_000_000, text=f'卖点{i}。') for i in range(6)]
        bad = indexed_clips((3, 1), (0, 8), (2, 4), (3, 5))
        fixed = indexed_clips((0, 1), (3, 5))
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': bad}}]},
                    {'choices': [{'message': {'content': fixed}}]}]) as network:
            result = select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, self.asset.duration_us)
        self.assertEqual(network.call_count, 2)
        self.assertEqual(result.model_dump(), {'clips': [
            {'start_ms': 0, 'end_ms': 6000}, {'start_ms': 9000, 'end_ms': 18000}]})
        lines = network.call_args.args[2]['messages'][-1]['content'].splitlines()
        self.assertIn('第 1 段索引 3–1 无效', lines[0])
        self.assertIn('第 2 段索引 0–8 无效', lines[0])
        self.assertIn('第 4 段（索引 3–5）与第 3 段（索引 2–4）重叠或重复', lines[0])
        feedback = json.loads(lines[1])
        self.assertEqual(len(feedback['invalid_clips']), 2)
        self.assertIn('首尾倒序', feedback['invalid_clips'][0]['reason'])
        self.assertIn('有效范围', feedback['invalid_clips'][1]['reason'])
        self.assertEqual(len(feedback['overlap_conflicts']), 1)
        self.assertEqual(feedback['clip_durations'][0]['valid_index'], False)
        self.assertEqual(feedback['clip_durations'][2]['duration_ms'], 9000)

    def test_planner_caps_conflict_sentences_when_overlap_spans_many_rows(self):
        sentences = [Transcript(source_asset_id=self.asset.id, start_us=i * 1_000_000,
                                end_us=(i + 1) * 1_000_000, text=f'长句{i}。') for i in range(60)]
        huge_overlap = indexed_clips((0, 40), (10, 50))
        fixed = indexed_clips((0, 4), (10, 14))
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': huge_overlap}}]},
                    {'choices': [{'message': {'content': fixed}}]}]) as network:
            select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, 120_000_000)
        feedback = json.loads(network.call_args.args[2]['messages'][-1]['content'].splitlines()[1])
        self.assertTrue(feedback['conflict_sentences_truncated'])
        self.assertLessEqual(len(feedback['conflict_sentences']), 30)
        indices = [row[0] for row in feedback['conflict_sentences']]
        for boundary in (0, 10, 40, 50):
            self.assertIn(boundary, indices)

    def test_planner_does_not_retry_invalid_json_or_empty_clips_after_correction(self):
        sentences, _ = self.duration_fixture()
        oversized = indexed_clips(*((index, index) for index in range(len(sentences))))
        invalid_contents = ['not json', '{"clips":[]}']
        for content in invalid_contents:
            responses = [{'choices': [{'message': {'content': value}}]}
                         for value in (oversized, content)]
            with self.subTest(content=content), \
                    patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                    patch('app.ai.roughcut.cloud_json', side_effect=responses) as network:
                with self.assertRaises(ProviderError) as raised:
                    select_intervals(sentences, RoughcutRequest(product_name='测试'),
                                     self.config, self.asset.duration_us)
                self.assertEqual(network.call_count, 2)
                self.assertEqual(json.loads(raised.exception.details['response_body']), responses[-1])

    def test_planner_does_not_retry_network_failure_during_correction(self):
        sentences, _ = self.duration_fixture()
        oversized = indexed_clips(*((index, index) for index in range(len(sentences))))
        failure = ProviderError('network failed', {'stage': 'transport'})
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', side_effect=[
                    {'choices': [{'message': {'content': oversized}}]}, failure]) as network:
            with self.assertRaises(ProviderError) as raised:
                select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config, self.asset.duration_us)
        self.assertIs(raised.exception, failure)
        self.assertEqual(network.call_count, 2)

    def test_worker_correction_uses_interruptible_calls_and_only_publishes_valid_decision(self):
        sentences, oversized = self.duration_fixture()
        corrected = oversized.model_copy(update={'clips': oversized.clips[:6]})
        self.store.put('asset', self.asset.model_dump())
        job = self.store.enqueue('analyze', {'asset_id': self.asset.id, 'product_name': '测试',
                                           'config': self.config.model_dump(), 'duration_tolerance_us': 30_000_000})
        operation_ids = []

        def respond(kind, args, *, store, operation_id, checkpoint, kwargs):
            self.assertEqual(kind, 'planner')
            checkpoint()
            if operation_ids:
                feedback = json.loads(args[2]['messages'][-1]['content'].splitlines()[1])
                self.assertEqual(feedback['max_total_duration_ms'], 90000)
                self.assertEqual(feedback['minimum_reduction_ms'], 6200)
            self.assertEqual(self.store.list('plan'), [])
            self.assertIsNone(self.store.cached(f"roughcut-timestamps-v1:{job['id']}"))
            self.assertTrue(store.complete_cloud_operation(operation_id))
            count = len(oversized.clips) if not operation_ids else len(corrected.clips)
            operation_ids.append(operation_id)
            return {'choices': [{'message': {'content': indexed_clips(*((index, index) for index in range(count)))}}]}

        with patch('app.ai.providers.transcribe', return_value=sentences) as asr, \
                patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.interruptible_network_call', side_effect=respond) as network, \
                patch('app.ai.roughcut.cloud_json') as direct:
            Worker(self.settings, interruptible_cloud=True).run_once()
        asr.assert_called_once()
        direct.assert_not_called()
        self.assertEqual(network.call_count, 2)
        self.assertEqual(len(set(operation_ids)), 2)
        self.assertEqual(self.store.job(job['id'])['state'], 'succeeded')
        self.assertEqual(self.store.cached(f"roughcut-timestamps-v1:{job['id']}"), corrected.model_dump())
        self.assertEqual(len(self.store.list('plan')), 1)

    def test_planner_cancellation_prevents_next_correction_request(self):
        sentences, _ = self.duration_fixture()
        oversized = indexed_clips(*((index, index) for index in range(len(sentences))))
        checkpoint = Mock(side_effect=[None, Cancelled()])
        store = Mock()
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.interruptible_network_call', return_value={
                    'choices': [{'message': {'content': oversized}}]}) as network:
            with self.assertRaises(Cancelled):
                select_intervals(sentences, RoughcutRequest(product_name='测试'), self.config,
                                 self.asset.duration_us, operation=(store, 'job', checkpoint))
        network.assert_called_once()
        store.begin_cloud_operation.assert_called_once()

    def test_worker_publishes_single_product_plan_and_automatic_preview_without_vision(self):
        self.store.put('asset', self.asset.model_dump())
        job = self.store.enqueue('analyze', {'asset_id': self.asset.id, 'config': self.config.model_dump(),
                                            'product_name': '奶黄千层', 'short_filler_filter': {}})
        filler = Transcript(source_asset_id=self.asset.id, start_us=5_000_000, end_us=5_400_000, text='嗯。')
        sentences = [self.sentences[0], filler, *self.sentences[1:]]
        response = {'choices': [{'message': {'content': indexed_clips((2, 2), (0, 0))}}]}
        worker = Worker(self.settings)
        with patch('app.ai.providers.transcribe', return_value=sentences), \
                patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network, \
                patch('app.media.processing.extract_frame') as vision:
            worker.run_once()
            vision.assert_not_called()
        result = self.store.job(job['id'])
        self.assertEqual(result['state'], 'succeeded', result.get('error'))
        prompt = json.loads(network.call_args.args[2]['messages'][1]['content'])
        self.assertEqual([row[4] for row in prompt['transcript']], [sentence.text for sentence in self.sentences])
        self.assertEqual(result['result']['mode'], 'asr_text_roughcut')
        self.assertEqual(result['result']['timestamp_unit'], 'milliseconds')
        self.assertEqual(result['result']['selected_intervals'], self.selection.model_dump()['clips'])
        snapshot = self.store.cached(f"roughcut-transcript:{job['id']}")
        self.assertTrue(snapshot['ready'])
        self.assertEqual(snapshot['sentences'], [t.model_dump() for t in sentences])
        self.assertEqual(len(self.store.list('product')), 1)
        plan = self.store.get('plan', result['result']['plan_id'])
        self.assertEqual([c['source_start_us'] for c in plan['clips']], [20_000_000, 0])
        self.assertEqual([s['text'] for s in plan['subtitles']], ['面料柔软透气。', '上身很显瘦。'])
        previews = [j for j in self.store.jobs() if j['kind'] == 'preview']
        self.assertEqual(len(previews), 1)
        self.assertEqual(previews[0]['payload']['plan_id'], plan['id'])
        self.assertTrue(any('素材不足' in w for w in plan['warnings']))

    def test_worker_checks_cached_selection_against_task_tolerance(self):
        self.store.put('asset', self.asset.model_dump())
        sentences=[Transcript(source_asset_id=self.asset.id,start_us=i*10_000_000,
            end_us=i*10_000_000+5_000_000,text='面料柔软。') for i in range(4)]
        decision=TimeSelection.model_validate({'clips':[{'start_ms':i*10000,'end_ms':i*10000+5000} for i in range(4)]})
        for tolerance, expected in ((4_000_000,'failed'),(5_000_000,'succeeded')):
            job=self.store.enqueue('analyze',{'asset_id':self.asset.id,'product_name':'测试',
                'config':self.config.model_dump(),'target_duration_us':15_000_000,'duration_tolerance_us':tolerance})
            self.store.cache(f"roughcut-timestamps-v1:{job['id']}",decision.model_dump())
            with patch('app.ai.providers.transcribe',return_value=sentences), \
                    patch('app.ai.roughcut.select_intervals') as planner:
                Worker(self.settings).run_once()
            result=self.store.job(job['id'])
            self.assertEqual(result['state'],expected,result.get('error'))
            planner.assert_not_called()
            if expected=='failed':
                self.assertIn('4 秒偏差',result['error'])
                self.assertEqual(self.store.list('plan'),[])
            else:
                plan=self.store.get('plan',result['result']['plan_id'])
                self.assertFalse(any('片段较长' in warning for warning in plan['warnings']))

    def test_planner_retry_reuses_real_asr_cache_and_does_not_publish_partial_plan(self):
        self.store.put('asset', self.asset.model_dump())
        response = {'output': {'sentences': [{'begin_time': 0, 'end_time': 5000, 'text': '上身很显瘦。'}]}}
        job = self.store.enqueue('analyze', {'asset_id': self.asset.id, 'product_name': '奶黄千层',
                                            'config': self.config.model_dump()})
        worker = Worker(self.settings)
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.extract_audio'), \
                patch('app.ai.providers.upload_audio', return_value='https://oss.example/audio'), \
                patch('app.ai.providers.cloud_json', return_value=response) as network, \
                patch('app.ai.roughcut.select_intervals', side_effect=[ProviderError('planner failed'), TimeSelection.model_validate({'clips': [{'start_ms': 0, 'end_ms': 5000}]})]):
            worker.run_once()
            self.assertEqual(self.store.job(job['id'])['state'], 'failed')
            self.assertEqual(self.store.list('plan'), [])
            self.store.control(job['id'], 'retry')
            worker.run_once()
            self.assertEqual(self.store.job(job['id'])['state'], 'succeeded')
            self.assertEqual(network.call_count, 3)
        self.assertEqual(len(self.store.list('product')), 1)
        self.assertEqual(len(self.store.list('plan')), 1)


    def test_paragraph_words_split_to_real_short_sentences_without_fabricated_times(self):
        sentence = {'begin_time': 0, 'end_time': 120000, 'text': '上身显瘦。今天九十九。面料柔软。', 'words': [
            {'begin_time': 600, 'end_time': 4000, 'text': '上身显瘦', 'punctuation': '。'},
            {'begin_time': 10000, 'end_time': 14000, 'text': '今天九十九', 'punctuation': '。'},
            {'begin_time': 40000, 'end_time': 45000, 'text': '面料柔软', 'punctuation': '。'}]}
        rows = audio_segments({'output': {'sentence': sentence}}, self.asset.id, 120000000, 240000000)
        self.assertEqual([(t.start_us, t.end_us, t.text) for t in rows],
                         [(120600000, 124000000, '上身显瘦。'), (130000000, 134000000, '今天九十九。'),
                          (160000000, 165000000, '面料柔软。')])
        self.assertEqual(validate_transcripts(rows, self.asset), rows)
        selection = TimeSelection.model_validate({'clips': [
            {'start_ms': 120600, 'end_ms': 124000},
            {'start_ms': 160000, 'end_ms': 165000}]})
        self.assertEqual([c.evidence for c in candidates_from_intervals(selection, rows, 'product')],
                         ['上身显瘦。', '面料柔软。'])

    def test_word_timestamps_split_long_asr_paragraphs_at_commas_and_eight_second_limit(self):
        words = []
        text = ''
        for index, character in enumerate('一二三四五六七八九十一二三四'):
            punctuation = '，' if index == 3 else ''
            words.append({'begin_time': index * 1000, 'end_time': (index + 1) * 1000,
                          'text': character, 'punctuation': punctuation})
            text += character + punctuation
        words[-1]['punctuation'] = '。'
        text += '。'
        rows = audio_segments({'sentence': {'begin_time': 0, 'end_time': 30000,
                                             'text': text, 'words': words}}, self.asset.id, 0, 30000000)
        self.assertEqual([row.text for row in rows], ['一二三四，', '五六七八九十一二', '三四。'])
        self.assertEqual([(row.start_us, row.end_us) for row in rows],
                         [(0, 4000000), (4000000, 12000000), (12000000, 14000000)])

    def test_invalid_or_incomplete_word_timing_is_not_used_to_guess_cuts(self):
        for words in ([{'begin_time': 0, 'end_time': 4000, 'text': '上身'}],
                      [{'begin_time': '0', 'end_time': 4000, 'text': '上身显瘦。'}],
                      [{'begin_time': 4000, 'end_time': 3960, 'text': '上身显瘦。'}],
                      [{'begin_time': -100, 'end_time': -10, 'text': '上身显瘦。'}],
                      [{'begin_time': 120010, 'end_time': 120100, 'text': '上身显瘦。'}]):
            with self.subTest(words=words), self.assertRaises(ProviderError):
                audio_segments({'sentence': {'text': '上身显瘦。', 'begin_time': 0,
                                             'end_time': 120000, 'words': words}}, self.asset.id, 0, 120000000)

    def test_tail_words_within_tolerance_clamp_and_merge_without_exceeding_chunk_end(self):
        sentence = {
            'begin_time': 0,
            'end_time': 120134,
            'text': '就是经典百搭百。',
            'words': [
                {'begin_time': 119200, 'end_time': 119400, 'text': '就是', 'punctuation': '', 'fixed': True},
                {'begin_time': 119400, 'end_time': 119760, 'text': '经典', 'punctuation': '', 'fixed': True},
                {'begin_time': 119760, 'end_time': 120040, 'text': '百搭', 'punctuation': '', 'fixed': True},
                {'begin_time': 120040, 'end_time': 120134, 'text': '百', 'punctuation': '。', 'fixed': True},
            ],
        }
        rows = audio_segments({'output': {'sentence': sentence}}, self.asset.id, 0, 120_000_000)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].text, '就是经典百搭百。')
        self.assertEqual((rows[0].start_us, rows[0].end_us), (119_200_000, 120_000_000))

        # Overflow past 250 ms is also clamped cleanly to chunk_end_ms.
        too_far = {
            'begin_time': 0,
            'end_time': 120600,
            'text': '经典百搭。',
            'words': [
                {'begin_time': 119400, 'end_time': 119760, 'text': '经典'},
                {'begin_time': 119760, 'end_time': 120600, 'text': '百搭', 'punctuation': '。'},
            ],
        }
        far_rows = audio_segments({'output': {'sentence': too_far}}, self.asset.id, 0, 120_000_000)
        self.assertEqual([(r.start_us, r.end_us, r.text) for r in far_rows],
                         [(119_400_000, 120_000_000, '经典百搭。')])

        # Overlapping tail words are merged/clamped cleanly without exceeding chunk end.
        overlapping = {
            'begin_time': 0,
            'end_time': 120150,
            'text': '百搭百。',
            'words': [
                {'begin_time': 119760, 'end_time': 120120, 'text': '百搭'},
                {'begin_time': 120080, 'end_time': 120150, 'text': '百', 'punctuation': '。'},
            ],
        }
        overlap_rows = audio_segments({'output': {'sentence': overlapping}}, self.asset.id, 0, 120_000_000)
        self.assertEqual([(r.start_us, r.end_us, r.text) for r in overlap_rows],
                         [(119_760_000, 120_000_000, '百搭百。')])

    def test_word_timestamp_inversion_and_jump_anchors_are_normalized_monotonically(self):
        # 1. Single-word 40 ms inversion (real qwen-audio-3.1-asr-flash jitter).
        inverted = {
            'begin_time': 28040,
            'end_time': 32000,
            'text': '然后4层工艺，既让衣服更挺阔。',
            'words': [
                {'begin_time': 29720, 'end_time': 30000, 'text': '然后', 'punctuation': ''},
                {'begin_time': 30000, 'end_time': 30200, 'text': '4', 'punctuation': ''},
                {'begin_time': 30200, 'end_time': 30400, 'text': '层', 'punctuation': ''},
                {'begin_time': 30400, 'end_time': 30760, 'text': '工', 'punctuation': ''},
                {'begin_time': 30760, 'end_time': 30720, 'text': '艺', 'punctuation': '，'},
                {'begin_time': 30720, 'end_time': 30880, 'text': '既', 'punctuation': ''},
                {'begin_time': 30880, 'end_time': 31040, 'text': '让', 'punctuation': ''},
                {'begin_time': 31040, 'end_time': 31360, 'text': '衣服', 'punctuation': ''},
                {'begin_time': 31360, 'end_time': 31600, 'text': '更', 'punctuation': ''},
                {'begin_time': 31600, 'end_time': 31760, 'text': '挺', 'punctuation': ''},
                {'begin_time': 31760, 'end_time': 32000, 'text': '阔', 'punctuation': '。'},
            ],
        }
        rows = audio_segments({'output': {'sentence': inverted}}, self.asset.id, 0, 120_000_000)
        self.assertEqual(''.join(r.text for r in rows), '然后4层工艺，既让衣服更挺阔。')
        self.assertEqual(rows[0].start_us, 29_720_000)
        self.assertEqual(rows[-1].end_us, 32_000_000)
        self.assertEqual(validate_transcripts(rows, self.asset), rows)

        # 2. Forward jump-anchor on repeated phrase (words jump ahead 16s then return).
        forward_jump = {
            'begin_time': 40920,
            'end_time': 44440,
            'text': '好。只有50件，二姐身上都有的，只有50件，要不要炸？',
            'words': [
                {'begin_time': 40920, 'end_time': 41120, 'text': '好', 'punctuation': '。'},
                {'begin_time': 41120, 'end_time': 41260, 'text': '只', 'punctuation': ''},
                {'begin_time': 43020, 'end_time': 43200, 'text': '有', 'punctuation': ''},
                {'begin_time': 43200, 'end_time': 43480, 'text': '50', 'punctuation': ''},
                {'begin_time': 43480, 'end_time': 58160, 'text': '件', 'punctuation': '，'},
                {'begin_time': 41800, 'end_time': 41880, 'text': '二', 'punctuation': ''},
                {'begin_time': 41880, 'end_time': 42000, 'text': '姐', 'punctuation': ''},
                {'begin_time': 42000, 'end_time': 42100, 'text': '身', 'punctuation': ''},
                {'begin_time': 42100, 'end_time': 42200, 'text': '上', 'punctuation': ''},
                {'begin_time': 42200, 'end_time': 42280, 'text': '都', 'punctuation': ''},
                {'begin_time': 42280, 'end_time': 42840, 'text': '有的', 'punctuation': '，'},
                {'begin_time': 42840, 'end_time': 43020, 'text': '只', 'punctuation': ''},
                {'begin_time': 43020, 'end_time': 43200, 'text': '有', 'punctuation': ''},
                {'begin_time': 43200, 'end_time': 43480, 'text': '50', 'punctuation': ''},
                {'begin_time': 43480, 'end_time': 43680, 'text': '件', 'punctuation': '，'},
                {'begin_time': 43680, 'end_time': 44000, 'text': '要不要', 'punctuation': ''},
                {'begin_time': 44000, 'end_time': 44440, 'text': '炸', 'punctuation': '？'},
            ],
        }
        jump_rows = audio_segments({'output': {'sentence': forward_jump}}, self.asset.id, 0, 120_000_000)
        self.assertEqual(''.join(r.text for r in jump_rows), forward_jump['text'])
        self.assertEqual(jump_rows[0].start_us, 40_920_000)
        self.assertEqual(jump_rows[-1].end_us, 44_440_000)
        self.assertEqual(validate_transcripts(jump_rows, self.asset), jump_rows)

        # 3. Backward jump-anchor (a single word jumps backward to an earlier timestamp).
        backward_jump = {
            'begin_time': 20000,
            'end_time': 21000,
            'text': '面料非常舒服。',
            'words': [
                {'begin_time': 20000, 'end_time': 20200, 'text': '面料', 'punctuation': ''},
                {'begin_time': 5000, 'end_time': 5200, 'text': '非常', 'punctuation': ''},
                {'begin_time': 20600, 'end_time': 21000, 'text': '舒服', 'punctuation': '。'},
            ],
        }
        back_rows = audio_segments({'output': {'sentence': backward_jump}}, self.asset.id, 0, 120_000_000)
        self.assertEqual([(r.start_us, r.end_us, r.text) for r in back_rows],
                         [(20_000_000, 21_000_000, '面料非常舒服。')])
        self.assertEqual(validate_transcripts(back_rows, self.asset), back_rows)

        # 4. Cross-sentence overlap within one chunk is resolved monotonically.
        overlapping_sentences = [
            {'begin_time': 1000, 'end_time': 2100, 'text': '第一句。', 'sentence_end': True},
            {'begin_time': 2000, 'end_time': 3500, 'text': '第二句。', 'sentence_end': True},
        ]
        sent_rows = audio_segments({'output': {'sentences': overlapping_sentences}}, self.asset.id, 0, 10_000_000)
        self.assertEqual([(r.start_us, r.end_us, r.text) for r in sent_rows],
                         [(1_000_000, 2_100_000, '第一句。'), (2_100_000, 3_500_000, '第二句。')])
        self.assertEqual(validate_transcripts(sent_rows, self.asset), sent_rows)

    def test_cached_paragraph_response_stops_instead_of_exporting_entire_chunk(self):
        import hashlib
        endpoint_hash = hashlib.sha256(self.config.asr_url.encode()).hexdigest()
        key = f'qwen-audio-v1:{self.asset.sha256}:{endpoint_hash}:{self.config.asr_model}:0:120000000'
        self.store.cache(key, {'status': 'succeeded', 'response': {'sentence':
            {'begin_time': 0, 'end_time': 120000, 'text': '面料柔软。今天九十九。' * 20}}})
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.cloud_json') as network:
            with self.assertRaisesRegex(ProviderError, '长段口播'):
                transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                           require_sentence_timing=True)
            network.assert_not_called()

    def test_saved_native_words_can_be_reparsed_without_another_request(self):
        import hashlib
        endpoint_hash = hashlib.sha256(self.config.asr_url.encode()).hexdigest()
        asset = self.asset.model_copy(update={'duration_us': 120000000})
        key = f'qwen-audio-v1:{asset.sha256}:{endpoint_hash}:{self.config.asr_model}:0:120000000'
        sentence = {'text': '上身显瘦。面料柔软。', 'begin_time': 0, 'end_time': 120000,
                    'words': [{'begin_time': 1000, 'end_time': 3000, 'text': '上身显瘦。'},
                              {'begin_time': 10000, 'end_time': 14000, 'text': '面料柔软。'}]}
        self.store.cache(key, {'status': 'succeeded', 'response': {'sentence': sentence}, 'segments': [
            {'start_us': 0, 'end_us': 120000000, 'text': sentence['text'], 'timing': 'sentence'}]})
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.cloud_json') as network:
            rows = transcribe(asset, self.config, self.settings, self.store, self.root, lambda: None,
                              require_sentence_timing=True)
        self.assertEqual([(r.start_us, r.end_us) for r in rows], [(1000000, 3000000), (10000000, 14000000)])
        network.assert_not_called()

    def test_explicit_refresh_is_cached_per_task_and_does_not_bypass_uncertain_requests(self):
        response = {'sentence': {'text': '上身显瘦。', 'begin_time': 600, 'end_time': 4000}}
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.extract_audio'), \
                patch('app.ai.providers.upload_audio', return_value='https://oss.example/audio'), \
                patch('app.ai.providers.cloud_json', return_value=response) as network:
            rows = transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                              require_sentence_timing=True, refresh_scope='one-task')
            self.assertEqual(transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                                        require_sentence_timing=True, refresh_scope='one-task'), rows)
            self.assertEqual(network.call_count, 3)
            self.assertEqual(transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None), rows)
            self.assertEqual(network.call_count, 3)
            network.side_effect = ProviderError('timeout')
            with self.assertRaises(ProviderError):
                transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                           refresh_scope='uncertain-task')
            for scope in (None, 'uncertain-task', 'new-refresh-task'):
                with self.assertRaises(ProviderError):
                    transcribe(self.asset, self.config, self.settings, self.store, self.root, lambda: None,
                               refresh_scope=scope)
            self.assertEqual(network.call_count, 4)

    def test_whole_two_minute_decision_cannot_pass_for_sixty_second_roughcut(self):
        selection = TimeSelection.model_validate({'clips': [{'start_ms': 840080, 'end_ms': 960000}]})
        with self.assertRaisesRegex(ValueError, '119.9 秒'):
            validate_selection_duration(selection, 60000000)

    def test_duration_tolerance_controls_actual_selection_limit(self):
        selection = TimeSelection.model_validate({'clips': [
            {'start_ms': index * 10000, 'end_ms': (index + 1) * 10000}
            for index in range(8)]})
        with self.assertRaisesRegex(ValueError, '15 秒偏差'):
            validate_selection_duration(selection, 60_000_000, 15_000_000)
        validate_selection_duration(selection, 60_000_000, 20_000_000)
        with self.assertRaisesRegex(ValueError, '0 秒偏差'):
            validate_selection_duration(selection, 60_000_000, 0)
        # Insufficient material may be shorter; tolerance never invents source content.
        validate_selection_duration(self.selection, 60_000_000, 0)

    def test_custom_tolerance_is_in_planner_prompt(self):
        response = {'choices': [{'message': {'content': indexed_clips((2, 2), (0, 0))}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            select_intervals(self.sentences, RoughcutRequest(product_name='测试', duration_tolerance_us=7_000_000),
                             self.config, self.asset.duration_us)
        prompt = json.loads(network.call_args.args[2]['messages'][1]['content'])
        self.assertEqual(prompt['duration_tolerance_ms'], 7000)

    def test_single_long_clip_is_rejected_even_when_total_duration_is_valid(self):
        selection = TimeSelection.model_validate({'clips': [{'start_ms': 0, 'end_ms': 11000}]})
        with self.assertRaisesRegex(ValueError, '单个连续片段最长 10 秒'):
            validate_selection_duration(selection, 60000000)

    def test_planner_prompt_limits_clip_length_and_excludes_other_products(self):
        response = {'choices': [{'message': {'content': indexed_clips((2, 2), (0, 0))}}]}
        with patch('app.ai.roughcut.model_api_key', return_value='mock-key'), \
                patch('app.ai.roughcut.cloud_json', return_value=response) as network:
            select_intervals(self.sentences, RoughcutRequest(product_name='奶黄千层'), self.config,
                             self.asset.duration_us)
        messages = network.call_args.args[2]['messages']
        system_prompt = messages[0]['content']
        self.assertEqual(messages[0]['role'], 'system')
        self.assertEqual(messages[1]['role'], 'user')
        self.assertIn('每个连续选片区间最多 10 秒', system_prompt)
        self.assertIn('其他商品 / 款式', system_prompt)
        self.assertIn('半句合并', system_prompt)
        self.assertIn('规避长停顿', system_prompt)
        self.assertIn('防重排重叠', system_prompt)
        self.assertIn('纯听觉可理解', system_prompt)
        self.assertNotIn('音频分段仅用于上传识别', system_prompt)
        self.assertNotIn('约一分钟成片', system_prompt)

    def test_invalid_repeated_overlapping_or_unknown_timestamps_are_rejected(self):
        for clips in ([{'start_ms': 1, 'end_ms': 5000}],
                      [{'start_ms': 0, 'end_ms': 5000}, {'start_ms': 0, 'end_ms': 5000}],
                      [{'start_ms': 0, 'end_ms': 15000}, {'start_ms': 10000, 'end_ms': 25000}]):
            with self.subTest(clips=clips), self.assertRaises(ValueError):
                candidates_from_intervals(TimeSelection.model_validate({'clips': clips}), self.sentences, 'product')


class RoughcutApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Settings(Path(self.temp.name) / 'data')
        self.app = create_app(self.settings, token='test-token')
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers = {'X-Session-Token': 'test-token'}

    def test_saved_speech_model_is_used_by_new_analysis_and_failed_job_retry(self):
        store = self.app.state.store
        asset = Asset(id='video', path='source.mp4', sha256='hash', name='video', duration_us=10_000_000,
                      width=160, height=120, has_audio=True)
        store.put('asset', asset.model_dump())
        previous = CloudConfig(asr_model='other-speech-model', oss_endpoint='https://oss-cn-beijing.aliyuncs.com',
                               oss_bucket='test-bucket')
        store.put('config', {'id': 'cloud', 'config': previous.model_dump()})
        with patch('app.api.model_api_key', return_value='mock-key'), patch('app.api.asr_api_key', return_value='mock-asr-key'):
            options = {'max_chars': 4, 'max_duration_ms': 700}
            submitted = self.client.post('/api/v1/assets/video/analyze', headers=self.headers,
                                         json={'product_name': '奶黄千层', 'short_filler_filter': options})
            self.assertEqual(submitted.status_code, 202, submitted.text)
            task = submitted.json()
            self.assertEqual(task['payload']['short_filler_filter'], options)
        worker = Worker(self.settings)
        with patch('app.ai.providers.transcribe', side_effect=ProviderError('模型调用失败')):
            worker.run_once()
        current = previous.model_copy(update={'asr_model': 'qwen-audio-3.1-asr-flash'})
        saved = self.client.patch('/api/v1/settings/cloud', headers=self.headers, json=current.model_dump())
        self.assertEqual(saved.status_code, 200, saved.text)
        retried = self.client.post(f"/api/v1/jobs/{task['id']}/retry", headers=self.headers)
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()['payload']['config']['asr_model'], current.asr_model)
        self.assertEqual(retried.json()['payload']['short_filler_filter'], options)
        self.assertIsNone(retried.json()['error'])
        selection = TimeSelection.model_validate({'clips': [{'start_ms': 600, 'end_ms': 4000}]})
        response = {'sentence': {'text': '面料柔软。', 'begin_time': 600, 'end_time': 4000}}
        with patch('app.ai.providers.asr_api_key', return_value='mock-key'), \
                patch('app.ai.providers.extract_audio'), \
                patch('app.ai.providers.upload_audio', return_value='https://oss.example/audio'), \
                patch('app.ai.providers.cloud_json', return_value=response) as network, \
                patch('app.ai.roughcut.select_intervals', return_value=selection):
            worker.run_once()
        network.assert_called_once()
        self.assertEqual(network.call_args.args[2]['model'], 'qwen-audio-3.1-asr-flash')
        self.assertEqual(store.job(task['id'])['state'], 'succeeded')
        with patch('app.api.model_api_key', return_value='mock-key'), patch('app.api.asr_api_key', return_value='mock-asr-key'):
            fresh = self.client.post('/api/v1/assets/video/analyze', headers=self.headers,
                                     json={'product_name': '奶黄千层'})
        self.assertEqual(fresh.status_code, 202, fresh.text)
        self.assertEqual(fresh.json()['payload']['config']['asr_model'], current.asr_model)

    def test_file_copy_is_local_authenticated_and_uses_safe_name(self):
        url = '/api/v1/assets/upload'
        self.assertEqual(self.client.post(url, params={'filename': 'video.mp4'}, content=b'video').status_code, 401)
        result = self.client.post(url, headers=self.headers, params={'filename': '../../奶黄千层.MP4'},
                                  content=b'mock-video-binary')
        self.assertEqual(result.status_code, 202, result.text)
        job = result.json()
        path = Path(job['payload']['path'])
        self.assertTrue(path.is_relative_to(self.settings.data_dir / 'recordings' / 'imports'))
        self.assertEqual(path.read_bytes(), b'mock-video-binary')
        self.assertEqual(job['payload']['display_name'], '奶黄千层.MP4')
        for filename, body in [('bad.exe', b'bad'), ('empty.mp4', b'')]:
            failure = self.client.post(url, headers=self.headers, params={'filename': filename}, content=body)
            self.assertEqual(failure.status_code, 422, failure.text)
        self.assertEqual(list(path.parent.iterdir()), [path])

    def test_full_transcript_snapshot_is_authenticated_even_after_planner_failure(self):
        store = self.app.state.store
        job = store.enqueue('analyze', {'asset_id': 'video', 'product_name': '奶黄千层'})
        saved = {'job_id': job['id'], 'source_asset_id': 'video', 'ready': True, 'sentences': [
            {'source_asset_id': 'video', 'start_us': 1000000, 'end_us': 4000000, 'text': '上身显瘦。', 'timing': 'sentence'}]}
        store.cache(f"roughcut-transcript:{job['id']}", saved)
        url = f"/api/v1/jobs/{job['id']}/transcript"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=self.headers).json(), saved)
        self.assertEqual(self.client.get(url, headers=self.headers).headers['Cache-Control'], 'no-store')

    def test_product_audio_config_preflight_and_active_analysis_guard(self):
        asset = Asset(id='video', path='source.mp4', sha256='hash', name='video', duration_us=10_000_000,
                      width=160, height=120, has_audio=True)
        store = self.app.state.store
        store.put('asset', asset.model_dump())
        store.put('config', {'id': 'cloud', 'config': CloudConfig(oss_endpoint='https://oss-cn-beijing.aliyuncs.com',
                                                               oss_bucket='test-bucket').model_dump()})
        url = '/api/v1/assets/video/analyze'
        self.assertEqual(self.client.post(url, headers=self.headers, json={}).status_code, 422)
        with patch('app.api.model_api_key', return_value='mock-key'), patch('app.api.asr_api_key', return_value='mock-asr-key'):
            self.assertEqual(self.client.post(url, headers=self.headers, json={'product_name': '  '}).status_code, 422)
            result = self.client.post(url, headers=self.headers, json={'product_name': ' 奶黄千层 ', 'instructions': ''})
            self.assertEqual(result.status_code, 202, result.text)
            self.assertEqual(result.json()['payload']['product_name'], '奶黄千层')
            self.assertEqual(result.json()['payload']['instructions'], DEFAULT_INSTRUCTIONS)
            self.assertEqual(self.client.post(url, headers=self.headers, json={'product_name': 'new'}).status_code, 409)
            store.put('asset', asset.model_copy(update={'id': 'silent', 'has_audio': False}).model_dump())
            self.assertEqual(self.client.post('/api/v1/assets/silent/analyze', headers=self.headers,
                                              json={'product_name': 'new'}).status_code, 422)
