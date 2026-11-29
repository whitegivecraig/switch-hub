# -*- coding: utf-8 -*-
from pathlib import Path

from starlette.testclient import TestClient

from switch_hub import daemon, task_manager as tm


def test_daemon_tasks_validation_batch_and_auth(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    local_mgr = tm.TaskManager(max_workers=2)
    monkeypatch.setattr(daemon, "_tasks", local_mgr)
    monkeypatch.setattr(
        tm,
        "run_computer_use_harness",
        lambda **kwargs: {"ok": True, "backend": f"gui:{kwargs['app_name']}", "output": "gui ok"},
    )
    monkeypatch.setattr(
        tm,
        "run_magpie_subagent",
        lambda **kwargs: {"ok": True, "backend": "magpie", "output": "magpie ok"},
    )

    client = TestClient(daemon.app, base_url="http://127.0.0.1")

    # Evil origin spoofing prefix -> 403
    r_evil = client.get("/health", headers={"Origin": "http://127.0.0.1.evil.example"})
    assert r_evil.status_code == 403

    # Fail-closed when HUB_TOKEN is empty
    monkeypatch.setattr(daemon, "HUB_TOKEN", "")
    assert client.get("/api/tasks").status_code == 401
    assert client.get("/api/screenshots/nonexistent.jpg").status_code == 401

    # Configure HUB_TOKEN and verify auth enforcement
    monkeypatch.setattr(daemon, "HUB_TOKEN", "secret-token")
    assert client.get("/api/tasks").status_code == 401
    auth_headers = {"Authorization": "Bearer secret-token"}

    # Invalid JSON -> 400
    r_bad = client.post(
        "/api/tasks",
        content="not-json",
        headers={"Content-Type": "application/json", **auth_headers},
    )
    assert r_bad.status_code == 400

    # Missing prompt -> 400
    r_empty = client.post("/api/tasks", json={"target": "openrouter", "prompt": "   "}, headers=auth_headers)
    assert r_empty.status_code == 400

    # Invalid limit -> 400
    r_limit = client.get("/api/tasks?limit=abc", headers=auth_headers)
    assert r_limit.status_code == 400

    # Non-positive max_steps / timeout -> 400
    r_neg = client.post(
        "/api/tasks",
        json={"target": "openrouter", "prompt": "hi", "max_steps": 0, "timeout": -5},
        headers=auth_headers,
    )
    assert r_neg.status_code == 400

    # Batch task infers backend from target prefix (gui:workbuddy -> gui)
    r_batch = client.post(
        "/api/tasks/batch",
        json={
            "wait": True,
            "tasks": [
                {"target": "gui:workbuddy", "prompt": "inspect ui"},
                {"target": "openrouter", "prompt": "summarize"},
            ],
        },
        headers=auth_headers,
    )
    assert r_batch.status_code == 200
    data = r_batch.json()
    assert data["ok"] is True
    assert len(data["tasks"]) == 2
    assert data["tasks"][0]["backend"] == "gui"
    assert data["tasks"][0]["status"] == "completed"
    assert data["tasks"][1]["backend"] == "magpie"
    assert data["tasks"][1]["status"] == "completed"

    # Extra allowed host (e.g. Windows Sandbox NAT IP)
    monkeypatch.setattr(daemon, "_ALLOWED_HOSTS", daemon._ALLOWED_HOSTS | {"172.25.10.2"})
    assert client.get("/health", headers={"Host": "172.25.10.2:18765", **auth_headers}).status_code == 200
    assert client.get("/health", headers={"Host": "172.25.10.99:18765", **auth_headers}).status_code == 403

    # Web UI escapes task target/id/status in HTML template to prevent stored XSS
    r_ui = client.get("/")
    assert r_ui.status_code == 200
    assert "<code>${t.target}</code>" not in r_ui.text
    assert "<code>${escapeHtml(t.target || '')}</code>" in r_ui.text


def test_magpie_list_platforms_quota_and_resolve_model(monkeypatch):
    from switch_hub.magpie_client import MagpieClient

    mc = MagpieClient()
    monkeypatch.setattr(
        mc,
        "list_models",
        lambda prefix=None: [
            m
            for m in [
                {"id": "workbuddy/claude-sonnet", "supported_parameters": ["tools"]},
                {"id": "workbuddy/gpt-4o", "supported_parameters": []},
                {"id": "trae-cn/deepseek-v3", "supported_parameters": ["tools"]},
            ]
            if not prefix or m["id"].startswith(prefix + "/")
        ],
    )
    monkeypatch.setattr(
        mc,
        "read_cached_quotas",
        lambda: [
            {"agent": "workbuddy", "windows": [{"name": "5h", "remaining": 80, "display": "80%"}]},
            {"agent": "trae-cn", "windows": [{"name": "5h", "remaining": 0, "display": "0%"}]},
        ],
    )

    plats = {p["platform"]: p for p in mc.list_platforms()}
    assert plats["workbuddy"]["has_quota"] is True
    assert plats["workbuddy"]["models"] == ["workbuddy/claude-sonnet", "workbuddy/gpt-4o"]
    assert plats["trae-cn"]["has_quota"] is False
    assert plats["trae-cn"]["models"] == ["trae-cn/deepseek-v3"]

    assert mc.resolve_model("workbuddy", require_quota=True) == "workbuddy/claude-sonnet"
    try:
        mc.resolve_model("trae-cn", require_quota=True)
        assert False, "Expected ValueError for exhausted quota"
    except ValueError as exc:
        assert "无可用额度" in str(exc)
