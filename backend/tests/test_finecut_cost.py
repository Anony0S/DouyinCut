"""Same transport and media for both trees. No network or real credentials."""
import json
import time

from fastapi.testclient import TestClient

from app.ai import providers
from app.api import create_app
from app.core.config import Settings
from app.finecut.protocol import Source
from app.media.processing import import_asset, run_process
from test_finecut import fake_network, isolate, seed


def test_offline_cost(tmp_path, monkeypatch):
    worker = seed(Settings(tmp_path))
    store = worker.store
    clip = tmp_path / "fixture.mp4"
    run_process(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=180x320:rate=30",
                 "-f", "lavfi", "-i", "sine=frequency=440", "-t", "60",
                 "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(clip)])
    asset = import_asset(clip, worker.settings)
    store.put("asset", asset.model_dump())
    isolate(monkeypatch)
    calls = []

    def intercept(kind, args, **kwargs):
        calls.append(args[2])
        return fake_network(kind, args, **kwargs)

    monkeypatch.setattr(providers, "interruptible_network_call", intercept)
    client = TestClient(create_app(worker.settings, token="local"), headers={"X-Session-Token": "local"})
    source = dict(id=asset.id, start=0, end=60000)
    if "confirmed" in Source.model_fields:
        source.update(confirmed=True)
    request = dict(product="外套", sources=[source], authorized=True)
    root = "/api/v1/finecut"
    cache = tmp_path/"finecut"/"cache"
    for mode in ("first", "repeat", "subtitle", "cover"):
        calls.clear()
        before = len(list(cache.glob("*.jpg")))
        start = time.perf_counter()
        payload = dict(request)
        if mode in ("subtitle", "cover"):
            payload.update(base=base, session=session, target=mode, instructions=mode)
        posted = client.post(root, json=payload)
        assert posted.status_code == 202, posted.text
        job = posted.json()
        assert worker.run_once()
        elapsed = time.perf_counter() - start
        assert store.job(job["id"])["state"] == "succeeded", store.job(job["id"])["error"]
        if mode == "first":
            session = job["payload"]["request"]["session"]
            base = client.get(root+"/"+session).json()["versions"][0]["id"]
        usage = store.cached("finecut-progress:"+job["id"])["usage"]
        text = [m["content"] for body in calls for m in body.get("messages", []) if m["role"] == "system"]
        text.extend(p["text"] for body in calls for m in body.get("messages", [])
                    if m["role"] == "user" for p in m["content"] if p["type"] == "text")
        print(mode, dict(ms=round(elapsed*1000), hits=sum(x["cached"] for x in usage),
                         jpg=len(list(cache.glob("*.jpg")))-before, calls=len(calls),
                         sent_images=sum(u.get("images", 0) for u in usage),
                         bytes=sum(len(json.dumps(body).encode()) for body in calls),
                         text_estimate=sum(len(t.encode()) for t in text)//3))
        if mode == "repeat":
            assert not calls
        if mode == "subtitle" and "confirmed" in Source.model_fields:
            assert sum(u.get("images", 0) for u in usage if u["stage"] == "Proposal") == 0
