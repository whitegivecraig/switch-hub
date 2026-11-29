# -*- coding: utf-8 -*-
import asyncio
import importlib.util
import sys
import types
from pathlib import Path


def _load_qbot_plugin_module(monkeypatch):
    """Import qbot_plugin main.py with lightweight stubs for astrbot & aiohttp."""
    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")
    event_mod = types.ModuleType("astrbot.api.event")
    star_mod = types.ModuleType("astrbot.api.star")

    class _Filter:
        @staticmethod
        def command(_name):
            def _dec(fn):
                return fn
            return _dec

    class _Star:
        def __init__(self, context=None, config=None):
            self.context = context

    class _Logger:
        def exception(self, *a, **kw):
            pass

    api_mod.AstrBotConfig = dict
    api_mod.logger = _Logger()
    event_mod.AstrMessageEvent = object
    event_mod.filter = _Filter
    star_mod.Context = object
    star_mod.Star = _Star

    monkeypatch.setitem(sys.modules, "astrbot", astrbot_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api", api_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api.event", event_mod)
    monkeypatch.setitem(sys.modules, "astrbot.api.star", star_mod)

    if "aiohttp" not in sys.modules:
        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.ClientConnectorError = ConnectionError
        aiohttp_mod.ClientTimeout = lambda total=30: total
        monkeypatch.setitem(sys.modules, "aiohttp", aiohttp_mod)

    plugin_path = Path(__file__).resolve().parent.parent / "qbot_plugin" / "astrbot_plugin_switch_hub" / "main.py"
    spec = importlib.util.spec_from_file_location("test_qbot_switch_hub_main", plugin_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class _FakeEvent:
    def __init__(self, message_str: str, sender_id: str = "10001"):
        self.message_str = message_str
        self._sender_id = sender_id

    def get_sender_id(self) -> str:
        return self._sender_id

    def plain_result(self, text: str) -> str:
        return text


def _collect(async_gen):
    async def _run():
        out = []
        async for item in async_gen:
            out.append(item)
        return out

    return asyncio.run(_run())


def test_qbot_plugin_whitelist_and_help(monkeypatch):
    mod = _load_qbot_plugin_module(monkeypatch)
    plugin = mod.SwitchHubPlugin(context=None, config={"admin_qqs": "10001，20002"})

    assert plugin._is_allowed(_FakeEvent("/hub status", "10001")) is True
    assert plugin._is_allowed(_FakeEvent("/hub status", "20002")) is True
    assert plugin._is_allowed(_FakeEvent("/hub status", "99999")) is False

    # Help is always accessible
    res_help = _collect(plugin.hub_cmd(_FakeEvent("/hub help", "99999")))
    assert any("SwitchHub" in msg for msg in res_help)

    # Unauthorized user blocked on status
    res_denied = _collect(plugin.hub_cmd(_FakeEvent("/hub status", "99999")))
    assert any("白名单" in msg for msg in res_denied)


def test_qbot_plugin_status_and_tasks(monkeypatch):
    mod = _load_qbot_plugin_module(monkeypatch)
    plugin = mod.SwitchHubPlugin(context=None, config={"admin_qqs": "10001"})

    async def fake_req(method, path, payload=None, timeout=30.0):
        if path == "/health":
            return {"ok": True, "magpie": {"ok": True, "base_url": "http://127.0.0.1:3425", "model_count": 42}, "running_tasks": 1}
        if path.startswith("/api/quotas"):
            return {"ok": True, "accounts": [{"agent": "deepseek", "user": "me", "balance": "¥12.5"}]}
        if path.startswith("/api/tasks?"):
            return {"ok": True, "tasks": [{"id": "abc123", "status": "completed", "target": "gui:workbuddy", "prompt": "inspect"}]}
        return {"ok": True}

    monkeypatch.setattr(plugin, "_req", fake_req)

    out_status = _collect(plugin.hub_cmd(_FakeEvent("/hub status", "10001")))
    assert any("在线" in msg and "42" in msg and "¥12.5" in msg for msg in out_status)

    out_tasks = _collect(plugin.hub_cmd(_FakeEvent("/hub tasks", "10001")))
    assert any("abc123" in msg and "gui:workbuddy" in msg for msg in out_tasks)
