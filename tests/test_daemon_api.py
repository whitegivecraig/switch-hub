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

    # Invalid JSON -> 400
    r_bad = client.post("/api/tasks", content="not-json", headers={"Content-Type": "application/json"})
    assert r_bad.status_code == 400

    # Missing prompt -> 400
    r_empty = client.post("/api/tasks", json={"target": "openrouter", "prompt": "   "})
    assert r_empty.status_code == 400

    # Invalid limit -> 400
    r_limit = client.get("/api/tasks?limit=abc")
    assert r_limit.status_code == 400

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
    )
    assert r_batch.status_code == 200
    data = r_batch.json()
    assert data["ok"] is True
    assert len(data["tasks"]) == 2
    assert data["tasks"][0]["backend"] == "gui"
    assert data["tasks"][0]["status"] == "completed"
    assert data["tasks"][1]["backend"] == "magpie"
    assert data["tasks"][1]["status"] == "completed"

    # Auth enforcement when HUB_TOKEN is configured
    monkeypatch.setattr(daemon, "HUB_TOKEN", "secret-token")
    r_unauth = client.get("/api/tasks")
    assert r_unauth.status_code == 401
    r_auth = client.get("/api/tasks", headers={"Authorization": "Bearer secret-token"})
    assert r_auth.status_code == 200
