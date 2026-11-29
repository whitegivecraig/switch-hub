# -*- coding: utf-8 -*-
"""Asynchronous task queue and state store for cross-harness subagent dispatch."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .computer_use import run_computer_use_harness
from .config import DEFAULT_MAX_CONCURRENCY, DEFAULT_MAX_STEPS, DEFAULT_TIMEOUT_SEC, TASKS_FILE, ensure_data_dirs, translate_workdir
from .harness_adapters import run_cli_harness, run_magpie_subagent


class TaskManager:
    def __init__(self, max_workers: int = DEFAULT_MAX_CONCURRENCY) -> None:
        ensure_data_dirs()
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="subagent")
        self._tasks: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._done_events: dict[str, threading.Event] = {}
        self._last_save_ts: float = 0.0
        self._load()

    def _load(self) -> None:
        if TASKS_FILE.exists():
            try:
                data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    # Mark any stale running/queued tasks from previous crashes as interrupted
                    for tid, t in data.items():
                        if t.get("status") in ("queued", "running"):
                            t["status"] = "interrupted"
                            t["error"] = "Hub daemon restarted while task was in progress."
                    self._tasks = data
            except Exception:
                self._tasks = {}

    def _save(self, force: bool = True) -> None:
        now = time.time()
        if not force and (now - self._last_save_ts) < 0.8:
            return
        try:
            # Keep last 200 tasks to prevent unbounded growth
            if len(self._tasks) > 200:
                sorted_ids = sorted(
                    self._tasks.keys(),
                    key=lambda k: self._tasks[k].get("created_at", 0),
                    reverse=True,
                )[:200]
                self._tasks = {k: self._tasks[k] for k in sorted_ids}
            payload = json.dumps(self._tasks, ensure_ascii=False, indent=2)
            tmp_path = TASKS_FILE.with_suffix(".json.tmp")
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, TASKS_FILE)
            self._last_save_ts = now
        except Exception:
            pass

    def submit(
        self,
        prompt: str,
        target: str = "auto/auto",
        backend: str = "magpie",
        workdir: str | None = None,
        mode: str = "agent",
        allow_write: bool = False,
        allow_exec: bool = False,
        system_prompt: str | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        timeout: int = DEFAULT_TIMEOUT_SEC,
        source: str = "api",
        vision_model: str | None = None,
    ) -> dict[str, Any]:
        task_id = uuid.uuid4().hex[:10]
        now = time.time()
        workdir = translate_workdir(workdir)
        record: dict[str, Any] = {
            "id": task_id,
            "status": "queued",
            "backend": backend,
            "target": target,
            "mode": mode,
            "workdir": workdir or "",
            "allow_write": allow_write,
            "allow_exec": allow_exec,
            "prompt": prompt,
            "source": source,
            "vision_model": vision_model or "",
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "progress": "Queued",
            "result": None,
            "error": None,
        }
        cancel_ev = threading.Event()
        done_ev = threading.Event()
        with self._lock:
            self._tasks[task_id] = record
            self._cancel_events[task_id] = cancel_ev
            self._done_events[task_id] = done_ev
            self._save(force=True)

        self._executor.submit(
            self._run_task,
            task_id,
            prompt,
            target,
            backend,
            workdir,
            mode,
            allow_write,
            allow_exec,
            system_prompt,
            max_steps,
            timeout,
            cancel_ev,
            vision_model,
        )
        return dict(record)

    def _update(self, task_id: str, force_save: bool = True, **fields: Any) -> None:
        with self._lock:
            if task_id in self._tasks:
                self._tasks[task_id].update(fields)
                self._save(force=force_save)

    def _run_task(
        self,
        task_id: str,
        prompt: str,
        target: str,
        backend: str,
        workdir: str | None,
        mode: str,
        allow_write: bool,
        allow_exec: bool,
        system_prompt: str | None,
        max_steps: int,
        timeout: int,
        cancel_ev: threading.Event,
        vision_model: str | None = None,
    ) -> None:
        try:
            if cancel_ev.is_set():
                self._update(
                    task_id,
                    status="cancelled",
                    finished_at=time.time(),
                    progress="Cancelled before start",
                    result={"ok": False, "cancelled": True, "output": "Task cancelled before start."},
                )
                return

            self._update(task_id, status="running", started_at=time.time(), progress="Starting...")

            def on_progress(msg: str) -> None:
                self._update(task_id, force_save=False, progress=msg)

            def on_screenshot(filename: str) -> None:
                self._update(task_id, screenshot_file=filename)

            if backend == "gui" or target.startswith("gui:"):
                raw = target[4:] if target.startswith("gui:") else target
                if ":" in raw:
                    app_name, vmodel = raw.split(":", 1)
                else:
                    app_name, vmodel = raw, vision_model
                res = run_computer_use_harness(
                    app_name=app_name,
                    prompt=prompt,
                    workdir=workdir,
                    vision_model=vmodel,
                    max_steps=max(1, max_steps),
                    timeout=max(1, timeout),
                    task_id=task_id,
                    cancel_event=cancel_ev,
                    on_progress=on_progress,
                    on_screenshot=on_screenshot,
                )
            elif backend == "cli" or target.startswith("cli:"):
                raw = target[4:] if target.startswith("cli:") else target
                if ":" in raw:
                    harness_name, model_name = raw.split(":", 1)
                else:
                    harness_name, model_name = raw, None
                res = run_cli_harness(
                    harness=harness_name,
                    prompt=prompt,
                    model=model_name,
                    workdir=workdir,
                    timeout=timeout,
                    cancel_event=cancel_ev,
                    on_progress=on_progress,
                )
            else:
                res = run_magpie_subagent(
                    prompt=prompt,
                    platform_or_model=target,
                    workdir=workdir,
                    mode=mode,
                    allow_write=allow_write,
                    allow_exec=allow_exec,
                    system_prompt=system_prompt,
                    max_steps=max_steps,
                    timeout=timeout,
                    cancel_event=cancel_ev,
                    on_progress=on_progress,
                )

            if res.get("cancelled"):
                self._update(
                    task_id,
                    status="cancelled",
                    finished_at=time.time(),
                    progress="Cancelled",
                    result=res,
                )
            elif res.get("ok"):
                self._update(
                    task_id,
                    status="completed",
                    finished_at=time.time(),
                    progress="Completed",
                    result=res,
                )
            else:
                self._update(
                    task_id,
                    status="failed",
                    finished_at=time.time(),
                    progress="Failed",
                    result=res,
                    error=res.get("output") or "Unknown error",
                )
        except Exception as exc:
            self._update(
                task_id,
                status="failed",
                finished_at=time.time(),
                progress="Error",
                error=str(exc),
            )
        finally:
            with self._lock:
                self._cancel_events.pop(task_id, None)
                done_ev = self._done_events.pop(task_id, None)
            if done_ev:
                done_ev.set()

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            t = self._tasks.get(task_id)
            return dict(t) if t else None

    def list_tasks(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(t) for t in self._tasks.values()]
        if status:
            items = [t for t in items if t.get("status") == status]
        items.sort(key=lambda t: t.get("created_at", 0), reverse=True)
        return items[:limit]

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(task_id)
            if ev:
                ev.set()
                return True
        return False

    def wait_for(self, task_id: str, timeout: float = 300.0) -> dict[str, Any] | None:
        with self._lock:
            t = self._tasks.get(task_id)
            if not t or t.get("status") in ("completed", "failed", "cancelled", "interrupted"):
                return dict(t) if t else None
            done_ev = self._done_events.get(task_id)
        if done_ev:
            done_ev.wait(timeout=max(0.1, float(timeout)))
        return self.get(task_id)
