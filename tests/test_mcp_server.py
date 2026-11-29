# -*- coding: utf-8 -*-
import io
import json
from pathlib import Path

import httpx
import pytest

from switch_hub import mcp_server as ms, task_manager as tm


def test_daemon_request_connect_error_returns_none_but_timeout_returns_error(monkeypatch):
    class ConnectFailClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, *a, **kw):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(ms.httpx, "Client", ConnectFailClient)
    assert ms._daemon_request("GET", "/health") is None

    class TimeoutClient(ConnectFailClient):
        def request(self, *a, **kw):
            raise httpx.ReadTimeout("slow daemon")

    monkeypatch.setattr(ms.httpx, "Client", TimeoutClient)
    err = ms._daemon_request("POST", "/api/tasks", json_body={"prompt": "x"})
    assert isinstance(err, dict)
    assert err["ok"] is False
    assert "slow daemon" in err["error"]


def test_mcp_handle_tool_call_local_fallback_and_daemon_proxy(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    local_mgr = tm.TaskManager(max_workers=2)
    monkeypatch.setattr(ms, "_local_tasks", local_mgr)
    monkeypatch.setattr(
        tm,
        "run_magpie_subagent",
        lambda **kwargs: {"ok": True, "output": f"local:{kwargs['prompt']}"},
    )

    # Daemon offline -> falls back locally
    monkeypatch.setattr(ms, "_daemon_request", lambda *a, **kw: None)
    res = ms._handle_tool_call(
        "dispatch_subagent",
        {"prompt": "hi mcp", "target": "openrouter", "wait": True},
    )
    assert res["ok"] is True
    assert res["task"]["status"] == "completed"
    assert res["task"]["result"]["output"] == "local:hi mcp"

    listed = ms._handle_tool_call("list_tasks", {"limit": 5})
    assert listed["ok"] is True
    assert len(listed["tasks"]) >= 1

    # Daemon online -> proxies & waits via _wait_daemon_task
    monkeypatch.setattr(
        ms,
        "_daemon_request",
        lambda method, path, **kw: {"ok": True, "task": {"id": "d123", "status": "queued"}},
    )
    monkeypatch.setattr(
        ms,
        "_wait_daemon_task",
        lambda tid, timeout: {"ok": True, "task": {"id": tid, "status": "completed", "result": {"output": "daemon ok"}}},
    )
    res2 = ms._handle_tool_call(
        "dispatch_subagent",
        {"prompt": "hi daemon", "target": "gui:workbuddy", "wait": True},
    )
    assert res2["ok"] is True
    assert res2["task"]["id"] == "d123"
    assert res2["task"]["result"]["output"] == "daemon ok"

    with pytest.raises(ValueError):
        ms._handle_tool_call("nonexistent_tool", {})


def test_mcp_serve_stdio_jsonrpc_protocol(monkeypatch):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 4, "method": "unknown/method"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},  # no id -> no reply
    ]
    fake_in = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    fake_out = io.StringIO()
    monkeypatch.setattr(ms.sys, "stdin", fake_in)
    monkeypatch.setattr(ms.sys, "stdout", fake_out)

    ms.serve_stdio()

    lines = [json.loads(line) for line in fake_out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 4
    assert lines[0]["result"]["serverInfo"]["name"] == "switch-hub"
    assert lines[1]["result"] == {}
    assert len(lines[2]["result"]["tools"]) == len(ms.TOOLS)
    assert lines[3]["error"]["code"] == -32601
