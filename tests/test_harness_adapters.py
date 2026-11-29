# -*- coding: utf-8 -*-
import sys
import threading
from pathlib import Path

import pytest

from switch_hub import harness_adapters as ha


def test_safe_path_blocks_traversal(tmp_path: Path):
    inside = ha._safe_path(tmp_path, "sub/file.txt")
    assert inside == (tmp_path / "sub" / "file.txt").resolve()

    with pytest.raises(ValueError, match="路径越界"):
        ha._safe_path(tmp_path, "../outside.txt")


def test_execute_tool_sandbox_permissions(tmp_path: Path):
    (tmp_path / "hello.txt").write_text("line1\nhello world\nline3\n", encoding="utf-8")

    listing = ha._execute_tool("list_dir", {"path": "."}, tmp_path, allow_write=False, allow_exec=False)
    assert "hello.txt" in listing

    content = ha._execute_tool("read_file", {"path": "hello.txt"}, tmp_path, allow_write=False, allow_exec=False)
    assert "2: hello world" in content

    hits = ha._execute_tool("grep_search", {"pattern": "hello"}, tmp_path, allow_write=False, allow_exec=False)
    assert "hello.txt:2: hello world" in hits

    denied_write = ha._execute_tool(
        "write_file",
        {"path": "new.txt", "content": "abc"},
        tmp_path,
        allow_write=False,
        allow_exec=False,
    )
    assert "disabled" in denied_write
    assert not (tmp_path / "new.txt").exists()

    denied_exec = ha._execute_tool(
        "run_command",
        {"command": "echo hi"},
        tmp_path,
        allow_write=False,
        allow_exec=False,
    )
    assert "disabled" in denied_exec


def test_execute_tool_write_and_edit(tmp_path: Path):
    w_res = ha._execute_tool(
        "write_file",
        {"path": "a/b.txt", "content": "alpha beta"},
        tmp_path,
        allow_write=True,
        allow_exec=False,
    )
    assert w_res.startswith("OK:")

    e_res = ha._execute_tool(
        "edit_file",
        {"path": "a/b.txt", "target": "beta", "replacement": "gamma"},
        tmp_path,
        allow_write=True,
        allow_exec=False,
    )
    assert e_res.startswith("OK:")
    assert (tmp_path / "a" / "b.txt").read_text(encoding="utf-8") == "alpha gamma"

    # Ambiguous multi-match should be rejected cleanly
    ha._execute_tool(
        "write_file",
        {"path": "a/dup.txt", "content": "foo\nbar\nfoo\n"},
        tmp_path,
        allow_write=True,
        allow_exec=False,
    )
    dup_res = ha._execute_tool(
        "edit_file",
        {"path": "a/dup.txt", "target": "foo", "replacement": "baz"},
        tmp_path,
        allow_write=True,
        allow_exec=False,
    )
    assert dup_res.startswith("Error:")
    assert "2 times" in dup_res
    assert (tmp_path / "a" / "dup.txt").read_text(encoding="utf-8") == "foo\nbar\nfoo\n"


def test_run_cli_harness_large_output_and_cancel(monkeypatch, tmp_path: Path):
    # Register a temporary python-based CLI harness to verify large pipe output does not deadlock
    monkeypatch.setitem(
        ha.CLI_HARNESS_SPECS,
        "pytest_echo",
        {
            "bins": [sys.executable],
            "desc": "Test Python Echo",
            "build_cmd": lambda bin_path, prompt, model: [
                bin_path,
                "-c",
                "print('X' * 120000)",
            ],
        },
    )
    res = ha.run_cli_harness("pytest_echo", prompt="ignored", workdir=str(tmp_path), timeout=10)
    assert res["ok"] is True
    assert len(res["output"]) >= 120000

    # Verify cancellation terminates a sleeping subprocess promptly
    monkeypatch.setitem(
        ha.CLI_HARNESS_SPECS,
        "pytest_sleep",
        {
            "bins": [sys.executable],
            "desc": "Test Python Sleep",
            "build_cmd": lambda bin_path, prompt, model: [
                bin_path,
                "-c",
                "import time; time.sleep(30)",
            ],
        },
    )
    ev = threading.Event()
    timer = threading.Timer(0.3, ev.set)
    timer.start()
    try:
        res_cancel = ha.run_cli_harness(
            "pytest_sleep",
            prompt="ignored",
            workdir=str(tmp_path),
            timeout=10,
            cancel_event=ev,
        )
    finally:
        timer.cancel()
    assert res_cancel["ok"] is False
    assert res_cancel.get("cancelled") is True
