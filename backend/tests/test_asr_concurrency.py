import hashlib
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.ai.providers import (
    ASR_CHUNK_CONCURRENCY,
    CloudConfig,
    ExitInterrupted,
    ProviderError,
    ProviderHTTPError,
    transcribe,
)
from app.core.config import Settings
from app.core.domain import Asset
from app.core.storage import Store
from app.worker import Cancelled, Paused


def sentence_reply(text: str, begin_ms: int = 500, end_ms: int = 2500) -> dict:
    return {
        "output": {
            "sentences": [
                {"begin_time": begin_ms, "end_time": end_ms, "text": text, "sentence_end": True}
            ]
        }
    }


def chunk_index_from_payload(payload: dict) -> int:
    url = payload["input"]["messages"][0]["content"][0]["input_audio"]["data"]
    # URL format from mock upload_audio: https://oss.example/chunk-<start>-<end>
    start = int(url.rsplit("/", 1)[-1].split("-")[1])
    return start // 10_000_000


class AsrConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.settings = Settings(self.folder)
        self.settings.prepare()
        self.store = Store(self.settings.database)
        self.asset = Asset(
            id="asset-concurrent",
            sha256="digest-concurrent",
            path="source.mp4",
            name="source",
            duration_us=40_000_000,
            width=320,
            height=240,
            has_audio=True,
        )
        self.config = CloudConfig(
            base_url="https://text.example/v1",
            planner_model="test-text-model",
            asr_model="qwen-audio-3.1-asr-flash",
            asr_base_url="https://speech.example",
            asr_timeout_seconds=120,
        )
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch("app.ai.providers.ASR_CHUNK_US", 10_000_000))
        self.stack.enter_context(
            patch(
                "app.ai.providers.read_secret",
                side_effect=lambda name: {"llm_api_key": "mock-text-key", "asr_api_key": "mock-asr-key"}.get(name),
            )
        )
        self.wav_paths: list[Path] = []
        self.wav_lock = threading.Lock()

        def fake_extract(_asset, audio: Path, _settings, checkpoint, *, start_us: int, end_us: int, **_kwargs):
            checkpoint()
            with self.wav_lock:
                self.wav_paths.append(audio)

        def fake_upload(_audio: Path, _config, object_id: str, **_kwargs):
            # object_id is "<sha>-qwen-audio-v1-<start>-<end>"
            parts = object_id.rsplit("-", 2)
            return f"https://oss.example/chunk-{parts[1]}-{parts[2]}"

        self.extract = self.stack.enter_context(
            patch("app.ai.providers.extract_audio", side_effect=fake_extract)
        )
        self.upload = self.stack.enter_context(
            patch("app.ai.providers.upload_audio", side_effect=fake_upload)
        )

    def cache_key(self, start: int, end: int, *, refresh_scope: str | None = None) -> str:
        endpoint_hash = hashlib.sha256(self.config.asr_url.encode()).hexdigest()
        key = f"qwen-audio-v1:{self.asset.sha256}:{endpoint_hash}:{self.config.asr_model}:{start}:{end}"
        return f"{key}:refresh:{refresh_scope}" if refresh_scope else key

    def seed_cached_chunk(self, chunk_idx: int, text: str) -> None:
        start = chunk_idx * 10_000_000
        end = min(start + 10_000_000, self.asset.duration_us)
        self.store.cache(
            self.cache_key(start, end),
            {"status": "succeeded", "response": sentence_reply(text)},
        )

    def test_multi_chunk_overlaps_at_max_concurrency_two_with_unique_wav_paths(self):
        self.assertEqual(ASR_CHUNK_CONCURRENCY, 2)
        self.asset = self.asset.model_copy(update={"duration_us": 50_000_000})

        lock = threading.Lock()
        active = 0
        peak = 0
        overlap_barrier = threading.Barrier(2, timeout=5)

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            nonlocal active, peak
            idx = chunk_index_from_payload(payload)
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if idx in (1, 2):
                    overlap_barrier.wait()
                return sentence_reply(f"第{idx}段")
            finally:
                with lock:
                    active -= 1

        progress_values: list[float] = []
        with patch("app.ai.providers.cloud_json", side_effect=fake_asr) as network:
            rows = transcribe(
                self.asset,
                self.config,
                self.settings,
                self.store,
                self.folder,
                lambda: None,
                progress=progress_values.append,
                require_sentence_timing=True,
                max_concurrency=2,
            )

        self.assertEqual(peak, 2)
        self.assertEqual(network.call_count, 5)
        self.assertEqual(len(self.wav_paths), 5)
        self.assertEqual(len(set(self.wav_paths)), 5)
        self.assertEqual([r.text for r in rows], ["第0段", "第1段", "第2段", "第3段", "第4段"])
        self.assertEqual([r.start_us for r in rows], [500_000 + i * 10_000_000 for i in range(5)])
        self.assertEqual(progress_values, [0.2, 0.4, 0.6, 0.8, 1.0])

    def test_single_chunk_and_clamped_concurrency_skip_thread_pool(self):
        with patch("app.ai.providers.cloud_json", return_value=sentence_reply("串行结果")), \
                patch("app.ai.providers.ThreadPoolExecutor", side_effect=AssertionError("unexpected pool")):
            single = self.asset.model_copy(update={"duration_us": 10_000_000})
            rows = transcribe(single, self.config, self.settings, self.store, self.folder, lambda: None)
            self.assertEqual([r.text for r in rows], ["串行结果"])

            for limit in (1, 0, -2):
                with self.subTest(max_concurrency=limit):
                    multi = self.asset.model_copy(update={"id": f"asset-{limit}", "sha256": f"sha-{limit}"})
                    rows = transcribe(
                        multi,
                        self.config,
                        self.settings,
                        self.store,
                        self.folder,
                        lambda: None,
                        max_concurrency=limit,
                    )
                    self.assertEqual(len(rows), 4)

    def test_out_of_order_completion_preserves_source_order_and_monotonic_progress(self):
        chunk1_entered = threading.Event()
        chunk3_finished = threading.Event()

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            idx = chunk_index_from_payload(payload)
            if idx == 1:
                chunk1_entered.set()
                self.assertTrue(chunk3_finished.wait(5), "chunk 3 should complete before chunk 1 returns")
                return sentence_reply("第一段最慢")
            if idx == 2:
                self.assertTrue(chunk1_entered.wait(5), "chunk 1 should already be in flight")
                return sentence_reply("第二段先回")
            if idx == 3:
                try:
                    return sentence_reply("第三段也先回")
                finally:
                    chunk3_finished.set()
            return sentence_reply("第零段预检")

        progress_values: list[float] = []
        with patch("app.ai.providers.cloud_json", side_effect=fake_asr):
            rows = transcribe(
                self.asset,
                self.config,
                self.settings,
                self.store,
                self.folder,
                lambda: None,
                progress=progress_values.append,
                require_sentence_timing=True,
                max_concurrency=2,
            )

        self.assertEqual([r.text for r in rows], ["第零段预检", "第一段最慢", "第二段先回", "第三段也先回"])
        self.assertEqual([r.start_us for r in rows], [500_000, 10_500_000, 20_500_000, 30_500_000])
        self.assertEqual(progress_values, [0.25, 0.5, 0.75, 1.0])
        self.assertEqual(progress_values, sorted(progress_values))

    def test_mixed_cached_and_uncached_chunks_only_call_asr_for_uncached_concurrently(self):
        self.seed_cached_chunk(0, "缓存第0段")
        self.seed_cached_chunk(2, "缓存第2段")

        lock = threading.Lock()
        called_indices: list[int] = []
        active = 0
        peak = 0
        barrier = threading.Barrier(2, timeout=5)

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            nonlocal active, peak
            idx = chunk_index_from_payload(payload)
            with lock:
                called_indices.append(idx)
                active += 1
                peak = max(peak, active)
            try:
                barrier.wait()
                return sentence_reply(f"新识别第{idx}段")
            finally:
                with lock:
                    active -= 1

        progress_values: list[float] = []
        with patch("app.ai.providers.cloud_json", side_effect=fake_asr) as network:
            rows = transcribe(
                self.asset,
                self.config,
                self.settings,
                self.store,
                self.folder,
                lambda: None,
                progress=progress_values.append,
                require_sentence_timing=True,
                max_concurrency=2,
            )

        self.assertEqual(peak, 2)
        self.assertEqual(network.call_count, 2)
        self.assertEqual(self.extract.call_count, 2)
        self.assertEqual(self.upload.call_count, 2)
        self.assertEqual(sorted(called_indices), [1, 3])
        self.assertEqual([r.text for r in rows], ["缓存第0段", "新识别第1段", "缓存第2段", "新识别第3段"])
        self.assertEqual(progress_values, [0.25, 0.5, 0.75, 1.0])

    def test_provider_error_blocks_unstarted_chunks_and_drains_in_flight_cleanly(self):
        self.asset = self.asset.model_copy(update={"duration_us": 50_000_000})
        self.seed_cached_chunk(0, "缓存第0段")

        barrier = threading.Barrier(2, timeout=5)
        chunk1_failed = threading.Event()
        chunk2_finished = threading.Event()
        called_indices: list[int] = []
        lock = threading.Lock()

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            idx = chunk_index_from_payload(payload)
            with lock:
                called_indices.append(idx)
            if idx == 1:
                barrier.wait()
                chunk1_failed.set()
                raise ProviderError("chunk 1 boom")
            if idx == 2:
                barrier.wait()
                self.assertTrue(chunk1_failed.wait(5))
                chunk2_finished.set()
                return sentence_reply("第2段已在途完成")
            raise AssertionError(f"unstarted chunk {idx} should not call ASR")

        with patch("app.ai.providers.cloud_json", side_effect=fake_asr):
            with self.assertRaisesRegex(ProviderError, "chunk 1 boom"):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    lambda: None,
                    max_concurrency=2,
                )

        self.assertTrue(chunk2_finished.is_set(), "in-flight worker must exit before transcribe returns")
        self.assertEqual(sorted(called_indices), [1, 2])
        self.assertEqual(self.store.cached(self.cache_key(10_000_000, 20_000_000))["status"], "submitting")
        self.assertEqual(self.store.cached(self.cache_key(20_000_000, 30_000_000))["status"], "succeeded")
        self.assertIsNone(self.store.cached(self.cache_key(30_000_000, 40_000_000)))
        self.assertIsNone(self.store.cached(self.cache_key(40_000_000, 50_000_000)))

    def test_checkpoint_pause_blocks_unstarted_chunks(self):
        self.asset = self.asset.model_copy(update={"duration_us": 50_000_000})
        self.seed_cached_chunk(0, "缓存第0段")

        pause_flag = threading.Event()
        barrier = threading.Barrier(2, timeout=5)
        called_indices: list[int] = []
        lock = threading.Lock()

        def checkpoint():
            if pause_flag.is_set():
                raise Paused()

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            idx = chunk_index_from_payload(payload)
            with lock:
                called_indices.append(idx)
            if idx in (1, 2):
                barrier.wait()
                pause_flag.set()
                return sentence_reply(f"第{idx}段")
            raise AssertionError(f"unstarted chunk {idx} should not run after pause")

        with patch("app.ai.providers.cloud_json", side_effect=fake_asr):
            with self.assertRaises(Paused):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    checkpoint,
                    max_concurrency=2,
                )

        self.assertEqual(sorted(called_indices), [1, 2])
        self.assertIsNone(self.store.cached(self.cache_key(30_000_000, 40_000_000)))
        self.assertIsNone(self.store.cached(self.cache_key(40_000_000, 50_000_000)))

    def test_control_interrupt_takes_precedence_over_provider_error(self):
        for control_exc in (Paused(), Cancelled(), ExitInterrupted("exiting")):
            with self.subTest(control=type(control_exc).__name__):
                asset = self.asset.model_copy(
                    update={"id": f"asset-{type(control_exc).__name__}", "sha256": f"sha-{type(control_exc).__name__}"}
                )
                endpoint_hash = hashlib.sha256(self.config.asr_url.encode()).hexdigest()
                key0 = f"qwen-audio-v1:{asset.sha256}:{endpoint_hash}:{self.config.asr_model}:0:10000000"
                self.store.cache(key0, {"status": "succeeded", "response": sentence_reply("缓存第0段")})

                barrier = threading.Barrier(2, timeout=5)
                called_indices: list[int] = []
                lock = threading.Lock()

                def fake_asr(_method, _url, payload, _key, **_kwargs):
                    idx = chunk_index_from_payload(payload)
                    with lock:
                        called_indices.append(idx)
                    if idx == 1:
                        barrier.wait()
                        raise ProviderError("chunk 1 provider error")
                    if idx == 2:
                        barrier.wait()
                        raise control_exc
                    raise AssertionError(f"unstarted chunk {idx} should not run")

                with patch("app.ai.providers.cloud_json", side_effect=fake_asr):
                    with self.assertRaises(type(control_exc)):
                        transcribe(
                            asset,
                            self.config,
                            self.settings,
                            self.store,
                            self.folder,
                            lambda: None,
                            max_concurrency=2,
                        )
                self.assertEqual(sorted(called_indices), [1, 2])

    def test_submitting_guard_enforced_in_concurrent_mode(self):
        # 1) Pre-existing submitting mark on a later chunk blocks all new ASR requests.
        self.store.cache(self.cache_key(20_000_000, 30_000_000), {"status": "submitting"})
        with patch("app.ai.providers.cloud_json") as network:
            with self.assertRaisesRegex(ProviderError, "请求结果不确定"):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    lambda: None,
                    max_concurrency=2,
                )
            with self.assertRaisesRegex(ProviderError, "不能通过重新识别绕过防重复计费保护"):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    lambda: None,
                    refresh_scope="refresh-attempt",
                    max_concurrency=2,
                )
            network.assert_not_called()
        self.extract.assert_not_called()
        self.upload.assert_not_called()

        # 2) Concurrent uncertain 500 leaves submitting mark while explicit 401 releases its mark;
        #    retry is still blocked by the submitting chunk without issuing any new cloud call.
        self.store.cache(self.cache_key(20_000_000, 30_000_000), {"status": "rejected"})
        self.seed_cached_chunk(0, "缓存第0段")
        barrier = threading.Barrier(2, timeout=5)

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            idx = chunk_index_from_payload(payload)
            if idx == 1:
                barrier.wait()
                raise ProviderHTTPError(500)
            if idx == 2:
                barrier.wait()
                raise ProviderHTTPError(401)
            raise AssertionError(f"unexpected chunk {idx}")

        with patch("app.ai.providers.cloud_json", side_effect=fake_asr) as network:
            with self.assertRaises(ProviderError):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    lambda: None,
                    max_concurrency=2,
                )
            self.assertEqual(network.call_count, 2)
            self.assertEqual(self.store.cached(self.cache_key(10_000_000, 20_000_000))["status"], "submitting")
            self.assertEqual(self.store.cached(self.cache_key(20_000_000, 30_000_000))["status"], "rejected")

            with self.assertRaisesRegex(ProviderError, "请求结果不确定"):
                transcribe(
                    self.asset,
                    self.config,
                    self.settings,
                    self.store,
                    self.folder,
                    lambda: None,
                    max_concurrency=2,
                )
            self.assertEqual(network.call_count, 2)

    def test_cloud_config_asr_concurrency_validation_and_default_usage(self):
        self.assertEqual(CloudConfig().asr_concurrency, ASR_CHUNK_CONCURRENCY)
        self.assertEqual(CloudConfig(asr_concurrency=16).asr_concurrency, 16)
        with self.assertRaises(ValueError):
            CloudConfig(asr_concurrency=0)
        with self.assertRaises(ValueError):
            CloudConfig(asr_concurrency=17)

        config = self.config.model_copy(update={"asr_concurrency": 3})
        self.seed_cached_chunk(0, "缓存第0段")

        lock = threading.Lock()
        active = 0
        peak = 0
        barrier = threading.Barrier(3, timeout=5)

        def fake_asr(_method, _url, payload, _key, **_kwargs):
            nonlocal active, peak
            idx = chunk_index_from_payload(payload)
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                barrier.wait()
                return sentence_reply(f"第{idx}段")
            finally:
                with lock:
                    active -= 1

        with patch("app.ai.providers.cloud_json", side_effect=fake_asr):
            rows = transcribe(
                self.asset,
                config,
                self.settings,
                self.store,
                self.folder,
                lambda: None,
                require_sentence_timing=True,
            )

        self.assertEqual(peak, 3)
        self.assertEqual([r.text for r in rows], ["缓存第0段", "第1段", "第2段", "第3段"])

    def test_extract_and_upload_run_in_parallel_up_to_high_concurrency(self):
        self.asset = self.asset.model_copy(update={"duration_us": 70_000_000})
        self.seed_cached_chunk(0, "缓存第0段")

        extract_lock = threading.Lock()
        extract_active = 0
        extract_peak = 0
        extract_barrier = threading.Barrier(4, timeout=5)

        upload_lock = threading.Lock()
        upload_active = 0
        upload_peak = 0
        upload_barrier = threading.Barrier(6, timeout=5)

        asr_lock = threading.Lock()
        asr_active = 0
        asr_peak = 0
        asr_barrier = threading.Barrier(6, timeout=5)

        def parallel_extract(_asset, audio: Path, _settings, checkpoint, *, start_us: int, end_us: int, **_kwargs):
            nonlocal extract_active, extract_peak
            checkpoint()
            idx = start_us // 10_000_000
            with extract_lock:
                extract_active += 1
                extract_peak = max(extract_peak, extract_active)
            try:
                if idx in (1, 2, 3, 4):
                    extract_barrier.wait()
            finally:
                with extract_lock:
                    extract_active -= 1

        def parallel_upload(_audio: Path, _config, object_id: str, **_kwargs):
            nonlocal upload_active, upload_peak
            parts = object_id.rsplit("-", 2)
            with upload_lock:
                upload_active += 1
                upload_peak = max(upload_peak, upload_active)
            try:
                upload_barrier.wait()
                return f"https://oss.example/chunk-{parts[1]}-{parts[2]}"
            finally:
                with upload_lock:
                    upload_active -= 1

        def parallel_asr(_method, _url, payload, _key, **_kwargs):
            nonlocal asr_active, asr_peak
            idx = chunk_index_from_payload(payload)
            with asr_lock:
                asr_active += 1
                asr_peak = max(asr_peak, asr_active)
            try:
                asr_barrier.wait()
                return sentence_reply(f"并发第{idx}段")
            finally:
                with asr_lock:
                    asr_active -= 1

        config = self.config.model_copy(update={"asr_concurrency": 6})
        with (
            patch("app.ai.providers.extract_audio", side_effect=parallel_extract),
            patch("app.ai.providers.upload_audio", side_effect=parallel_upload),
            patch("app.ai.providers.cloud_json", side_effect=parallel_asr),
        ):
            rows = transcribe(
                self.asset,
                config,
                self.settings,
                self.store,
                self.folder,
                lambda: None,
                require_sentence_timing=True,
            )

        self.assertEqual(extract_peak, 4)
        self.assertEqual(upload_peak, 6)
        self.assertEqual(asr_peak, 6)
        self.assertEqual([r.text for r in rows], ["缓存第0段", *[f"并发第{i}段" for i in range(1, 7)]])


if __name__ == "__main__":
    unittest.main()
