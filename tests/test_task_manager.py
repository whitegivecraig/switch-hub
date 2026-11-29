# -*- coding: utf-8 -*-
import threading
import time
from pathlib import Path

from switch_hub import task_manager as tm


def test_task_manager_submit_wait_and_list(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(
        tm,
        "run_magpie_subagent",
        lambda **kwargs: {"ok": True, "output": f"done:{kwargs['prompt']}"},
    )

    mgr = tm.TaskManager(max_workers=2)
    rec = mgr.submit(prompt="hello", target="openrouter", backend="magpie", vision_model="v1")
    assert rec["vision_model"] == "v1"

    final = mgr.wait_for(rec["id"], timeout=5.0)
    assert final is not None
    assert final["status"] == "completed"
    assert final["result"]["output"] == "done:hello"

    listed = mgr.list_tasks(limit=10, status="completed")
    assert any(t["id"] == rec["id"] for t in listed)


def test_task_manager_cancel_while_queued(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    gate = threading.Event()

    def slow_runner(**kwargs):
        gate.wait(timeout=5.0)
        return {"ok": True, "output": "slow done"}

    monkeypatch.setattr(tm, "run_magpie_subagent", slow_runner)

    mgr = tm.TaskManager(max_workers=1)
    t1 = mgr.submit(prompt="first", target="openrouter", backend="magpie")
    t2 = mgr.submit(prompt="second", target="openrouter", backend="magpie")

    # Cancel t2 before t1 finishes while t2 is still queued
    assert mgr.cancel(t2["id"]) is True
    gate.set()

    f1 = mgr.wait_for(t1["id"], timeout=5.0)
    f2 = mgr.wait_for(t2["id"], timeout=5.0)
    assert f1 is not None and f1["status"] == "completed"
    assert f2 is not None and f2["status"] == "cancelled"
    assert f2["progress"] == "Cancelled before start"
    assert (tmp_path / "tasks.json").exists()


def test_task_manager_wait_for_unblocks_on_early_cancel(monkeypatch, tmp_path: Path):
    """Regression test: concurrent wait_for() must wake up immediately when a queued task is cancelled."""
    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    gate = threading.Event()
    started = threading.Event()

    def slow_runner(**kwargs):
        started.set()
        gate.wait(timeout=5.0)
        return {"ok": True, "output": "t1 ok"}

    monkeypatch.setattr(tm, "run_magpie_subagent", slow_runner)

    mgr = tm.TaskManager(max_workers=1)
    t1 = mgr.submit(prompt="first", target="openrouter", backend="magpie")
    assert started.wait(timeout=2.0)
    t2 = mgr.submit(prompt="second", target="openrouter", backend="magpie")

    wait_result: dict[str, object] = {}
    wait_started = threading.Event()

    def waiter():
        wait_started.set()
        t0 = time.monotonic()
        wait_result["task"] = mgr.wait_for(t2["id"], timeout=5.0)
        wait_result["elapsed"] = time.monotonic() - t0

    th = threading.Thread(target=waiter)
    th.start()
    assert wait_started.wait(timeout=2.0)
    time.sleep(0.05)

    assert mgr.cancel(t2["id"]) is True
    gate.set()
    th.join(timeout=3.0)

    assert not th.is_alive(), "wait_for() hung instead of waking up on early-cancelled task"
    assert wait_result["elapsed"] < 1.5
    assert wait_result["task"]["status"] == "cancelled"


def test_translate_workdir_and_submit_mapping(monkeypatch, tmp_path: Path):
    from switch_hub.config import translate_workdir

    monkeypatch.setenv("SWITCH_WORKDIR_MAP", r"d:\switch=C:\switch;D:\=C:\host_d")
    assert translate_workdir(r"D:\switch\tests") == r"C:\switch\tests"
    assert translate_workdir(r"D:\projects\my-app") == r"C:\host_d\projects\my-app"
    assert translate_workdir(r"C:\already\in\sandbox") == r"C:\already\in\sandbox"
    assert translate_workdir(None) is None

    monkeypatch.setattr(tm, "TASKS_FILE", tmp_path / "tasks.json")
    seen_workdirs: list[str | None] = []
    monkeypatch.setattr(
        tm,
        "run_magpie_subagent",
        lambda **kwargs: (seen_workdirs.append(kwargs.get("workdir")), {"ok": True, "output": "ok"})[1],
    )
    mgr = tm.TaskManager(max_workers=1)
    rec = mgr.submit(prompt="check", target="openrouter", backend="magpie", workdir=r"D:\projects\demo")
    assert rec["workdir"] == r"C:\host_d\projects\demo"
    final = mgr.wait_for(rec["id"], timeout=5.0)
    assert final is not None and final["status"] == "completed"
    assert seen_workdirs == [r"C:\host_d\projects\demo"]
