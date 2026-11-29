# -*- coding: utf-8 -*-
import os
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from switch_hub import computer_use as cu


def test_extract_json_handles_prose_fences_and_multiple_objects():
    # Plain JSON
    assert cu._extract_json('{"action": "wait", "seconds": 5}')["action"] == "wait"

    # Markdown code fence + prose containing curly braces
    noisy = (
        "Thinking: target {window} has {status: busy}.\n"
        "```json\n"
        '{"action": "click", "x": 420, "y": 880, "reason": "focus input"}\n'
        "```\n"
        "Extra note {not json}"
    )
    parsed = cu._extract_json(noisy)
    assert parsed["action"] == "click"
    assert parsed["x"] == 420

    # Prefers object containing "action" over trailing non-action JSON object
    multi = '{"action": "done", "summary": "all good"} {"meta": 1}'
    assert cu._extract_json(multi)["action"] == "done"

    with pytest.raises(ValueError):
        cu._extract_json("")
    with pytest.raises(ValueError):
        cu._extract_json("no json here at all")


def test_prune_old_screenshots_keeps_newest(tmp_path: Path):
    for i in range(6):
        p = tmp_path / f"shot_{i}.jpg"
        p.write_bytes(b"jpg")
        os.utime(p, (1000 + i * 10, 1000 + i * 10))

    cu._prune_old_screenshots(tmp_path, max_files=3)
    remaining = sorted(p.name for p in tmp_path.glob("*.jpg"))
    assert remaining == ["shot_3.jpg", "shot_4.jpg", "shot_5.jpg"]


def test_clipboard_retry_and_snapshot_restore(monkeypatch):
    state = {"text": "user-original-clip", "fail_opens": 2}

    def fake_open():
        if state["fail_opens"] > 0:
            state["fail_opens"] -= 1
            raise RuntimeError("clipboard busy")

    monkeypatch.setattr(cu.win32clipboard, "OpenClipboard", fake_open)
    monkeypatch.setattr(cu.win32clipboard, "CloseClipboard", lambda: None)
    monkeypatch.setattr(cu.win32clipboard, "EmptyClipboard", lambda: state.__setitem__("text", ""))
    monkeypatch.setattr(cu.win32clipboard, "IsClipboardFormatAvailable", lambda fmt: state["text"] is not None)
    monkeypatch.setattr(cu.win32clipboard, "GetClipboardData", lambda fmt: state["text"])
    monkeypatch.setattr(cu.win32clipboard, "SetClipboardData", lambda fmt, val: state.__setitem__("text", val))
    monkeypatch.setattr(cu.time, "sleep", lambda _s: None)

    assert cu._get_clipboard_text() == "user-original-clip"
    cu._set_clipboard_text("temp-prompt")
    assert state["text"] == "temp-prompt"


def _patch_cu_env(monkeypatch, tmp_path: Path, responses: list[str]):
    fake_exe = tmp_path / "WorkBuddy.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(cu, "CU_SCREENSHOTS_DIR", tmp_path / "shots")
    monkeypatch.setattr(cu, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(cu, "_ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(cu, "_find_exe_in_folder", lambda _p: fake_exe)
    monkeypatch.setattr(cu, "_find_app_window", lambda _t, _p: 12345)
    monkeypatch.setattr(cu, "_ensure_window_unminimized", lambda _h: (0, 0, 800, 600))
    monkeypatch.setattr(cu.win32gui, "IsWindow", lambda _h: True)
    monkeypatch.setattr(cu.win32gui, "GetForegroundWindow", lambda: 99999)
    monkeypatch.setattr(cu.time, "sleep", lambda _s: None)

    dummy_img = Image.new("RGB", (64, 64), color=(10, 20, 30))
    monkeypatch.setattr(
        cu,
        "_capture_window_jpeg",
        lambda *a, **kw: (b"\xff\xd8\xff\xd9", dummy_img),
    )

    resp_iter = iter(responses)

    class FakeMagpie:
        def resolve_model(self, m):
            return m

        def chat_completion(self, **kwargs):
            return {"choices": [{"message": {"content": next(resp_iter)}}]}

    monkeypatch.setattr(cu, "MagpieClient", FakeMagpie)


def test_computer_use_recovers_from_single_json_parse_error(monkeypatch, tmp_path: Path):
    _patch_cu_env(
        monkeypatch,
        tmp_path,
        [
            "not valid json at all",
            '{"action": "done", "summary": "recovered on step 2"}',
        ],
    )
    res = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=5)
    assert res["ok"] is True
    assert res["output"] == "recovered on step 2"
    assert res["steps_used"] == 2


def test_computer_use_fails_cleanly_after_consecutive_parse_errors(monkeypatch, tmp_path: Path):
    _patch_cu_env(monkeypatch, tmp_path, ["bad 1", "bad 2"])
    res = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=5)
    assert res["ok"] is False
    assert "无效 JSON" in res["output"]
    assert res["steps_used"] == 2


def test_computer_use_paste_restores_clipboard_and_handles_need_human(monkeypatch, tmp_path: Path):
    _patch_cu_env(
        monkeypatch,
        tmp_path,
        [
            '{"action": "paste_text", "text": "hello harness", "submit": true, "reason": "send prompt"}',
            '{"action": "need_human", "reason": "login required"}',
        ],
    )
    clipboard_history: list[str] = []
    monkeypatch.setattr(cu, "_get_clipboard_text", lambda: "original-user-text")
    monkeypatch.setattr(cu, "_set_clipboard_text", lambda txt: clipboard_history.append(txt))
    monkeypatch.setattr(cu, "_press_hotkey", lambda keys: None)
    monkeypatch.setattr(cu, "_with_temp_focus", lambda hwnd, fn, **kw: fn((0, 0, 800, 600)))

    res = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=5)
    assert res["ok"] is False
    assert res["needs_human"] is True
    assert clipboard_history == ["hello harness", "original-user-text"]


def test_computer_use_respects_cancel_event(monkeypatch, tmp_path: Path):
    _patch_cu_env(monkeypatch, tmp_path, [])
    ev = threading.Event()
    ev.set()
    res = cu.run_computer_use_harness("workbuddy", "test", cancel_event=ev)
    assert res["ok"] is False
    assert res["cancelled"] is True


def test_computer_use_screenshots_not_persisted_by_default(monkeypatch, tmp_path: Path):
    _patch_cu_env(monkeypatch, tmp_path, ['{"action": "done", "summary": "ok"}'])
    monkeypatch.setattr(cu, "SAVE_CU_SCREENSHOTS", False)
    res = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=3)
    assert res["ok"] is True
    assert "screenshot" not in res
    assert not (tmp_path / "shots").exists()

    monkeypatch.setattr(cu, "SAVE_CU_SCREENSHOTS", True)
    _patch_cu_env(monkeypatch, tmp_path, ['{"action": "done", "summary": "ok"}'])
    res_saved = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=3, task_id="t123")
    assert res_saved["ok"] is True
    assert Path(res_saved["screenshot"]).exists()


def test_with_temp_focus_aborts_on_foreground_pid_mismatch(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(cu, "_focus_window", lambda hwnd, sleep_sec=0.2: (0, 0, 800, 600))
    monkeypatch.setattr(cu, "_unfocus_and_restore", lambda hwnd, prev: None)
    monkeypatch.setattr(cu.win32gui, "GetForegroundWindow", lambda: 77777)
    monkeypatch.setattr(
        cu.win32process,
        "GetWindowThreadProcessId",
        lambda h: (1, 1001 if h == 12345 else 9999),
    )

    called = {"count": 0}
    with pytest.raises(RuntimeError, match="Foreground window mismatch"):
        cu._with_temp_focus(12345, lambda _r: called.__setitem__("count", called["count"] + 1))
    assert called["count"] == 0

    # Same PID (even if different child/sibling hwnd) is allowed
    monkeypatch.setattr(
        cu.win32process,
        "GetWindowThreadProcessId",
        lambda h: (1, 1001),
    )
    cu._with_temp_focus(12345, lambda _r: called.__setitem__("count", called["count"] + 1))
    assert called["count"] == 1


def test_computer_use_aborts_click_on_foreground_mismatch(monkeypatch, tmp_path: Path):
    _patch_cu_env(
        monkeypatch,
        tmp_path,
        ['{"action": "click", "x": 500, "y": 500, "reason": "click input"}'],
    )
    monkeypatch.setattr(cu, "_focus_window", lambda hwnd, sleep_sec=0.2: (0, 0, 800, 600))
    monkeypatch.setattr(cu, "_unfocus_and_restore", lambda hwnd, prev: None)
    monkeypatch.setattr(
        cu.win32process,
        "GetWindowThreadProcessId",
        lambda h: (1, 1001 if h == 12345 else 9999),
    )
    res = cu.run_computer_use_harness("workbuddy", "test prompt", max_steps=3)
    assert res["ok"] is False
    assert res["needs_human"] is True
    assert "前台窗口校验失败" in res["output"]


def test_harness_enable_disable_and_single_launch(monkeypatch, tmp_path: Path):
    import pytest

    monkeypatch.setattr(cu, "HARNESS_CONFIG_FILE", tmp_path / "harness_config.json")
    fake_exe = tmp_path / "WorkBuddy.exe"
    fake_exe.write_text("exe", encoding="utf-8")
    monkeypatch.setitem(
        cu.DESKTOP_APP_SPECS,
        "workbuddy",
        {
            "exe": fake_exe,
            "title_hints": ["workbuddy"],
            "proc_hints": ["workbuddy.exe"],
            "desc": "WorkBuddy",
        },
    )
    monkeypatch.setattr(cu, "_find_app_window", lambda *a, **k: None)

    assert cu.is_harness_enabled("workbuddy") is True
    cu.set_harness_enabled("workbuddy", False)
    assert cu.is_harness_enabled("workbuddy") is False

    detected = {d["name"]: d for d in cu.detect_desktop_harnesses()}
    assert detected["workbuddy"]["enabled"] is False

    with pytest.raises(RuntimeError, match="禁用"):
        cu.run_computer_use_harness("workbuddy", "hello")

    cu.set_harness_enabled("workbuddy", True)
    assert cu.is_harness_enabled("workbuddy") is True

    launched = []
    monkeypatch.setattr(cu.subprocess, "Popen", lambda cmd, cwd=None: launched.append((cmd, cwd)))
    out = cu.launch_desktop_harness("workbuddy")
    assert out["ok"] is True
    assert out["status"] == "launched"
    assert len(launched) == 1
    assert launched[0][0] == [str(fake_exe)]
