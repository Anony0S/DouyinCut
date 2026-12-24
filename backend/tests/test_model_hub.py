from __future__ import annotations

from fastapi.testclient import TestClient

from app.ai import model_hub, providers
from app.api import create_app
from app.core.config import Settings
from app.core.storage import Store


def _make_client(tmp_path, monkeypatch):
    keyring_mem: dict[str, str] = {}

    def fake_read(name, service=None):
        return keyring_mem.get(name)

    def fake_write(name, value, service=None):
        if value:
            keyring_mem[name] = value
        else:
            keyring_mem.pop(name, None)

    for target in (
        "app.core.credentials.read_secret",
        "app.ai.providers.read_secret",
        "app.ai.model_hub.read_secret",
        "app.api.read_secret",
        "app.finecut.routes.read_secret",
        "app.finecut.service._read_secret",
    ):
        monkeypatch.setattr(target, fake_read)
    for target in (
        "app.core.credentials.write_secret",
        "app.ai.model_hub.write_secret",
        "app.api.write_secret",
    ):
        monkeypatch.setattr(target, fake_write)

    settings = Settings(data_dir=tmp_path)
    settings.prepare()
    app = create_app(settings, token="local")
    client = TestClient(app, headers={"X-Session-Token": "local"})
    store = Store(settings.database)
    return client, store, keyring_mem


def test_provider_crud_assignments_and_reveal(tmp_path, monkeypatch):
    client, store, keyring_mem = _make_client(tmp_path, monkeypatch)

    r0 = client.get("/api/v1/settings/models")
    assert r0.status_code == 200
    assert r0.json()["providers"] == []
    assert any(p["id"] == "dashscope" for p in r0.json()["presets"])

    # Create DashScope provider (single API key for both text/vision + native ASR)
    r1 = client.post(
        "/api/v1/settings/models/providers",
        json={
            "id": "dashscope",
            "name": "阿里云百炼",
            "preset": "dashscope",
            "protocol": "dashscope",
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "asr_base_url": "https://dashscope.aliyuncs.com",
            "api_key": "sk-dashscope-secret-9876",
            "models": [
                {"id": "qwen3.5-flash", "display_name": "Qwen 3.5 Flash", "capabilities": ["text", "vision"]},
                {"id": "qwen3-asr-flash", "display_name": "Qwen3 ASR", "capabilities": ["asr"]},
            ],
        },
    )
    assert r1.status_code == 201, r1.text
    body1 = r1.json()
    assert len(body1["providers"]) == 1
    p = body1["providers"][0]
    assert p["has_api_key"] is True
    assert "*****" in p["api_key_preview"]
    assert keyring_mem["provider_api_key:dashscope"] == "sk-dashscope-secret-9876"
    # SQLite must never contain raw secret
    assert "sk-dashscope-secret-9876" not in str(store.get("config", "model_hub"))

    # Reveal works for provider secret slot and rejects arbitrary slot
    rev = client.post("/api/v1/settings/secrets/provider_api_key:dashscope/reveal")
    assert rev.status_code == 200
    assert rev.json()["value"] == "sk-dashscope-secret-9876"
    bad_rev = client.post("/api/v1/settings/secrets/not_a_real_slot/reveal")
    assert bad_rev.status_code == 422

    # Add a local loopback reverse proxy provider (HTTP allowed ONLY on loopback)
    r_local = client.post(
        "/api/v1/settings/models/providers",
        json={
            "id": "local-proxy",
            "name": "本机反代",
            "preset": "local_proxy",
            "protocol": "openai_compatible",
            "base_url": "http://127.0.0.1:8045/v1",
            "models": [
                {"id": "gemini-2.5-pro", "capabilities": ["text", "vision"]},
                {"id": "gpt-image-1", "capabilities": ["image_edit"]},
            ],
        },
    )
    assert r_local.status_code == 201, r_local.text

    # Remote plain HTTP must be rejected
    r_bad_http = client.post(
        "/api/v1/settings/models/providers",
        json={
            "name": "不安全远程",
            "base_url": "http://api.example.com/v1",
        },
    )
    assert r_bad_http.status_code == 422

    # Assign different models to roughcut, finecut, asr, cover_image
    r_assign = client.put(
        "/api/v1/settings/models/assignments",
        json={
            "assignments": {
                "roughcut": {"provider_id": "dashscope", "model_id": "qwen3.5-flash"},
                "finecut": {"provider_id": "local-proxy", "model_id": "gemini-2.5-pro"},
                "asr": {"provider_id": "dashscope", "model_id": "qwen3-asr-flash"},
                "cover_image": {"provider_id": "local-proxy", "model_id": "gpt-image-1"},
                "publish_copy": None,
            },
            "runtime": {
                "chat_timeout_seconds": 180,
                "image_timeout_seconds": 120,
                "asr_timeout_seconds": 240,
                "asr_concurrency": 4,
            },
        },
    )
    assert r_assign.status_code == 200, r_assign.text

    # Verify per-role resolution
    rc_cfg = model_hub.resolve_cloud_config(store, text_role="roughcut")
    assert rc_cfg.base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert rc_cfg.planner_model == "qwen3.5-flash"
    assert rc_cfg.llm_api_key_slot == "provider_api_key:dashscope"
    assert rc_cfg.asr_base_url == "https://dashscope.aliyuncs.com"
    assert rc_cfg.asr_model == "qwen3-asr-flash"
    assert rc_cfg.asr_api_key_slot == "provider_api_key:dashscope"
    assert rc_cfg.image_base_url == "http://127.0.0.1:8045/v1"
    assert rc_cfg.image_model == "gpt-image-1"
    assert rc_cfg.image_api_key_slot == "provider_api_key:local-proxy"
    assert rc_cfg.asr_concurrency == 4
    assert providers.model_api_key(rc_cfg) == "sk-dashscope-secret-9876"
    assert providers.asr_api_key(rc_cfg) == "sk-dashscope-secret-9876"
    # Loopback provider allows empty API key
    assert providers.image_api_key(rc_cfg) == ""

    fc_cfg = model_hub.resolve_cloud_config(store, text_role="finecut")
    assert fc_cfg.base_url == "http://127.0.0.1:8045/v1"
    assert fc_cfg.planner_model == "gemini-2.5-pro"
    assert fc_cfg.llm_api_key_slot == "provider_api_key:local-proxy"

    # publish_copy unassigned falls back to roughcut
    pub_cfg = model_hub.resolve_cloud_config(store, text_role="publish_copy")
    assert pub_cfg.planner_model == "qwen3.5-flash"

    # Deleting provider clears its assignments and removes its keyring entry
    r_del = client.delete("/api/v1/settings/models/providers/local-proxy")
    assert r_del.status_code == 200
    assert r_del.json()["assignments"]["finecut"] is None
    assert r_del.json()["assignments"]["cover_image"] is None


def test_legacy_cloud_config_auto_migrates_and_dedupes_dashscope(tmp_path, monkeypatch):
    client, store, keyring_mem = _make_client(tmp_path, monkeypatch)

    # Seed legacy CloudConfig + legacy keyring slots (same DashScope key for text & ASR)
    keyring_mem["llm_api_key"] = "sk-shared-bailian-123456"
    keyring_mem["asr_api_key"] = "sk-shared-bailian-123456"
    keyring_mem["image_generation_api_key"] = "sk-img-only-654321"

    legacy = providers.CloudConfig(
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        planner_model="qwen3.5-flash",
        asr_base_url="https://dashscope.aliyuncs.com",
        asr_model="qwen3-asr-flash",
        image_base_url="https://img.example.com/v1",
        image_model="gpt-image-1",
        oss_endpoint="https://oss-cn-beijing.aliyuncs.com",
        oss_bucket="demo-bucket",
        asr_concurrency=3,
    )
    store.put("config", {"id": "cloud", "config": legacy.model_dump()})

    resp = client.get("/api/v1/settings/models")
    assert resp.status_code == 200
    data = resp.json()
    # Merged DashScope + separate image provider = 2 providers
    assert len(data["providers"]) == 2
    by_id = {p["id"]: p for p in data["providers"]}
    assert "dashscope" in by_id
    assert by_id["dashscope"]["has_api_key"] is True
    assert {m["id"] for m in by_id["dashscope"]["models"]} == {"qwen3.5-flash", "qwen3-asr-flash"}
    assert data["assignments"]["roughcut"] == {"provider_id": "dashscope", "model_id": "qwen3.5-flash"}
    assert data["assignments"]["asr"] == {"provider_id": "dashscope", "model_id": "qwen3-asr-flash"}
    assert data["assignments"]["cover_image"]["model_id"] == "gpt-image-1"
    assert data["runtime"]["asr_concurrency"] == 3

    # Legacy secrets remain intact for safe rollback
    assert keyring_mem["llm_api_key"] == "sk-shared-bailian-123456"
    assert keyring_mem["provider_api_key:dashscope"] == "sk-shared-bailian-123456"

    # OSS preserved after migration
    resolved = model_hub.resolve_cloud_config(store)
    assert resolved.oss_bucket == "demo-bucket"
    assert resolved.oss_endpoint == "https://oss-cn-beijing.aliyuncs.com"


def test_fetch_models_and_capability_inference_and_test_endpoint(tmp_path, monkeypatch):
    client, _store, _keyring = _make_client(tmp_path, monkeypatch)

    calls = []

    def fake_net(kind, args, **kwargs):
        calls.append((kind, args[0], args[1], args[2], args[3]))
        if args[0] == "GET" and args[1].endswith("/models"):
            return {
                "data": [
                    {"id": "qwen3.5-flash", "owned_by": "alibaba"},
                    {"id": "qwen3-asr-flash", "owned_by": "alibaba"},
                    {"id": "gpt-image-1", "owned_by": "openai"},
                    {"id": "deepseek-chat", "owned_by": "deepseek"},
                ]
            }
        return {"choices": [{"message": {"content": "OK"}}]}

    monkeypatch.setattr(model_hub, "interruptible_network_call", fake_net)

    fetched = client.post(
        "/api/v1/settings/models/fetch-models",
        json={"base_url": "https://api.example.com/v1", "api_key": "sk-test-fetch"},
    )
    assert fetched.status_code == 200, fetched.text
    models = {m["id"]: m["capabilities"] for m in fetched.json()["models"]}
    assert models["deepseek-chat"] == ["text"]
    assert "vision" in models["qwen3.5-flash"]
    assert models["qwen3-asr-flash"] == ["asr"]
    assert models["gpt-image-1"] == ["image_edit"]

    # Test text model (chat/completions)
    t_text = client.post(
        "/api/v1/settings/models/test",
        json={
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-test-fetch",
            "model_id": "deepseek-chat",
            "capability": "text",
        },
    )
    assert t_text.status_code == 200
    assert t_text.json()["ok"] is True

    # Test image_edit model (lightweight /models probe without spending image credits)
    t_img = client.post(
        "/api/v1/settings/models/test",
        json={
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-test-fetch",
            "model_id": "gpt-image-1",
            "capability": "image_edit",
        },
    )
    assert t_img.status_code == 200
    assert t_img.json()["ok"] is True
    assert "未产生" in t_img.json()["message"]
