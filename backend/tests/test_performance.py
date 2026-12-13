import json
import logging
import shutil
import threading
from unittest.mock import patch

import pytest

from app.ai.providers import CloudConfig
from app.core.config import Settings
from app.core.performance import Performance, attempt, current_performance
from app.core.storage import Store
from app.media.processing import import_asset, run_process
from app.worker import Cancelled, Paused, Worker


def test_overlapping_calls_count_busy_time_once():
    metrics = Performance()
    with patch("app.core.performance.perf_counter", side_effect=[1, 2, 3, 4, 6, 7]):
        with metrics.measure("render"):
            with metrics.measure("render"):
                pass
        with pytest.raises(Cancelled), metrics.measure("render"):
            raise Cancelled()
    stage = metrics.stages["render"]
    assert (stage.calls, stage.peak, stage.incomplete) == (3, 2, 1)
    assert (stage.busy, stage.work) == (4, 5)


@pytest.mark.parametrize("error,state", [(Cancelled(), "cancelled"), (ValueError("private"), "failed")])
def test_interruption_logs_only_counters(tmp_path, caplog, error, state):
    settings = Settings(tmp_path)
    settings.prepare()
    worker = Worker(settings)
    worker.store.enqueue("preview", {})

    def interrupt(*args):
        with current_performance().measure("render"):
            raise error

    with patch.object(worker, "execute", interrupt), caplog.at_level(logging.INFO, "douyincut.performance"):
        worker.run_once()
    message, = [r.message for r in caplog.records if r.name == "douyincut.performance"]
    assert f"state={state}" in message and '"incomplete": 1' in message
    assert "private" not in message
    assert attempt.get() is None


@pytest.mark.parametrize("error,state", [
    (None, "succeeded"), (ValueError(), "failed"), (Paused(), "paused"), (Cancelled(), "cancelled"),
])
def test_heartbeat_after_commit_preserves_final_state(tmp_path, caplog, error, state):
    settings = Settings(tmp_path)
    settings.prepare()
    worker = Worker(settings)
    job = worker.store.enqueue("preview", {})
    committed = threading.Event()
    finish = worker.store.finish
    heartbeat = worker.store.heartbeat
    renewals = []
    timer = None

    def make_thread(**kwargs):
        nonlocal timer
        timer = threading.Thread(**kwargs)
        return timer

    def late_heartbeat(*args):
        assert committed.wait(5)
        renewals.append(heartbeat(*args))
        return renewals[-1]

    def commit_then_wait(*args, **kwargs):
        result = finish(*args, **kwargs)
        committed.set()
        timer.join(timeout=5)
        return result

    # Force one real renewal after SQLite clears owner, before finish returns.
    with (
        patch("app.worker.threading") as threads,
        patch.object(worker.store, "heartbeat", late_heartbeat),
        patch.object(worker.store, "finish", commit_then_wait),
        patch.object(worker, "execute", side_effect=error, return_value={}),
        caplog.at_level(logging.INFO, "douyincut.performance"),
    ):
        threads.Event.return_value.wait.side_effect = [False, True]
        threads.Thread.side_effect = make_thread
        worker.run_once()
    assert renewals == [False]
    assert worker.store.job(job["id"])["state"] == state
    message, = [r.message for r in caplog.records if r.name == "douyincut.performance"]
    assert f"state={state} " in message


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg")
def test_local_pipeline_metrics(tmp_path, caplog):
    settings = Settings(tmp_path / "work")
    settings.prepare()
    source = tmp_path / "synthetic.mp4"
    run_process([settings.ffmpeg, "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=6",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
                 "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(source)])
    asset = import_asset(source, settings)
    store = Store(settings.database)
    store.put("asset", asset.model_dump())
    config = CloudConfig(base_url="https://text.example/v1", planner_model="test",
                         asr_base_url="https://speech.example", asr_model="qwen-audio-3.1-asr-flash",
                         oss_endpoint="https://oss.example", oss_bucket="test")
    payload = dict(asset_id=asset.id, config=config.model_dump(), product_name="sample")
    reply = {"output": {"sentences": [
        {"begin_time": start, "end_time": start + 1500, "text": "私密转写样本。"} for start in (500, 3000)
    ]}}
    selection = {"clips": [{"start_index": i, "end_index": i} for i in (1, 0)]}
    worker = Worker(settings)
    caplog.set_level(logging.INFO, "douyincut.performance")
    with (
        patch("app.ai.providers.asr_api_key", return_value="private-key"),
        patch("app.ai.providers.upload_audio", return_value="https://signed.example/audio") as upload,
        patch("app.ai.providers.cloud_json", return_value=reply),
        patch("app.ai.roughcut.model_api_key", return_value="private-key"),
        patch("app.ai.roughcut.cloud_json", return_value={"choices": [{"message": {"content": json.dumps(selection)}}]}),
    ):
        for _ in range(2):
            job = store.enqueue("analyze", payload)
            worker.run_once()
            result = store.job(job["id"])
            assert result["state"] == "succeeded", result.get("error")
            worker.run_once()
        upload.assert_called_once()
    cold, preview, warm, replay = [r.message for r in caplog.records if r.name == "douyincut.performance"]
    assert all(stage in cold for stage in ("extract", "upload", "asr_wait", "decision_wait"))
    assert '"render": {"calls": 2' in preview and "concat" in preview
    assert '"asr": {"hits": 1' in warm and "asr_wait" not in warm
    assert '"clip": {"hits": 2' in replay and "render" not in replay and "concat" in replay
    for line in (cold, preview, warm, replay):
        assert "state=succeeded" in line
        assert not any(secret in line for secret in ("私密转写", "private-key", "signed.example"))
