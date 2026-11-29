# -*- coding: utf-8 -*-
"""SwitchHub Local HTTP Control Daemon (Starlette + Uvicorn).

Shared control plane for QBOT (AstrBot), MCP Server, and CLI.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Route

from .computer_use import CU_SCREENSHOTS_DIR, detect_desktop_harnesses
from .config import HUB_HOST, HUB_PORT, HUB_TOKEN, MAGPIE_CLI, SWITCH_DIR, WORKSPACE_ROOT
from .game_freestuff import check_all_free_games, claim_free_games, format_games_report
from .harness_adapters import detect_cli_harnesses
from .magpie_client import MagpieClient
from .risk_guard import RISK_GUARD
from .task_manager import TaskManager

WEB_UI_FILE = Path(__file__).resolve().parent / "web_ui.html"

_magpie = MagpieClient()
_tasks = TaskManager()


_EXTRA_ALLOWED_HOSTS = {
    h.strip().lower()
    for h in os.environ.get("SWITCH_ALLOWED_HOSTS", "").split(",")
    if h.strip()
}
_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"} | _EXTRA_ALLOWED_HOSTS


def _check_origin_and_host(request: Request) -> JSONResponse | None:
    """Block DNS-rebinding and cross-origin browser requests from non-loopback hosts."""
    host = (request.headers.get("host") or "").strip().lower()
    if host:
        host_no_port = host.rsplit(":", 1)[0] if (":" in host and not host.endswith("]")) else host
        if host_no_port not in _ALLOWED_HOSTS:
            return JSONResponse({"ok": False, "error": "Forbidden host"}, status_code=403)
    origin = (request.headers.get("origin") or "").strip()
    if origin:
        parsed = urlparse(origin)
        origin_host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or origin_host not in _ALLOWED_HOSTS:
            return JSONResponse({"ok": False, "error": "Forbidden origin"}, status_code=403)
    return None


def _check_auth(request: Request) -> JSONResponse | None:
    if err := _check_origin_and_host(request):
        return err
    if not HUB_TOKEN:
        return JSONResponse(
            {"ok": False, "error": "Unauthorized: SWITCH_HUB_TOKEN is not configured"},
            status_code=401,
        )
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-hub-token", "").strip()
    if token != HUB_TOKEN:
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
    return None


async def health(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    mg = await asyncio.to_thread(_magpie.health)
    running = len(_tasks.list_tasks(limit=50, status="running"))
    return JSONResponse({
        "ok": True,
        "service": "SwitchHub",
        "magpie": mg,
        "running_tasks": running,
        "risk_guard": RISK_GUARD.status(),
    })


async def list_harnesses(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    platforms = await asyncio.to_thread(_magpie.list_platforms)
    cli_list = await asyncio.to_thread(detect_cli_harnesses)
    gui_list = await asyncio.to_thread(detect_desktop_harnesses)
    detected = await asyncio.to_thread(_magpie.list_detected_harnesses)
    return JSONResponse({
        "ok": True,
        "magpie_gateway": _magpie.base_url,
        "gui_harnesses": gui_list,
        "cli_harnesses": cli_list,
        "magpie_platforms": platforms,
        "magpie_detected_agents": detected,
        "risk_guard": RISK_GUARD.status(),
    })


async def get_quotas(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    live = request.query_params.get("live", "0") in ("1", "true", "yes")
    if live:
        accounts = await asyncio.to_thread(_magpie.fetch_live_accounts)
    else:
        accounts = await asyncio.to_thread(_magpie.read_cached_quotas)
    return JSONResponse({"ok": True, "live": live, "accounts": accounts})


async def create_task(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON body must be an object"}, status_code=400)

    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"ok": False, "error": "prompt is required"}, status_code=400)

    target = str(body.get("target") or "auto/auto")
    backend = str(body.get("backend") or ("gui" if target.startswith("gui:") else "cli" if target.startswith("cli:") else "magpie"))
    try:
        raw_steps = body.get("max_steps")
        raw_timeout = body.get("timeout")
        default_steps = 30 if backend == "gui" else 16
        default_timeout = 360 if backend == "gui" else 300
        max_steps = default_steps if raw_steps is None else int(raw_steps)
        req_timeout = default_timeout if raw_timeout is None else int(raw_timeout)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "max_steps and timeout must be integers"}, status_code=400)
    if max_steps < 1 or req_timeout < 1:
        return JSONResponse({"ok": False, "error": "max_steps and timeout must be >= 1"}, status_code=400)

    wait = bool(body.get("wait") or request.query_params.get("wait") in ("1", "true"))
    rec = _tasks.submit(
        prompt=prompt,
        target=target,
        backend=backend,
        workdir=body.get("workdir"),
        mode=str(body.get("mode") or "agent"),
        allow_write=bool(body.get("allow_write", False)),
        allow_exec=bool(body.get("allow_exec", False)),
        system_prompt=body.get("system_prompt"),
        max_steps=max_steps,
        timeout=req_timeout,
        source=str(body.get("source") or "http"),
        vision_model=body.get("vision_model") or None,
    )
    if wait:
        wait_timeout = float(max(req_timeout, 360) + 15) if backend == "gui" else float(req_timeout)
        final = await asyncio.to_thread(_tasks.wait_for, rec["id"], wait_timeout)
        return JSONResponse({"ok": True, "task": final})
    return JSONResponse({"ok": True, "task": rec})


async def create_batch_tasks(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON body must be an object"}, status_code=400)

    items = body.get("tasks") or []
    if not isinstance(items, list) or not items:
        return JSONResponse({"ok": False, "error": "tasks list is required"}, status_code=400)

    try:
        raw_batch_timeout = body.get("timeout")
        batch_timeout = 300.0 if raw_batch_timeout is None else float(raw_batch_timeout)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "timeout must be a number"}, status_code=400)
    if batch_timeout < 1:
        return JSONResponse({"ok": False, "error": "timeout must be >= 1"}, status_code=400)

    parsed_items: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict) or not str(item.get("prompt") or "").strip():
            return JSONResponse({"ok": False, "error": f"tasks[{idx}].prompt is required"}, status_code=400)
        try:
            raw_item_steps = item.get("max_steps")
            raw_item_timeout = item.get("timeout")
            item_steps = 16 if raw_item_steps is None else int(raw_item_steps)
            item_timeout = int(batch_timeout) if raw_item_timeout is None else int(raw_item_timeout)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": f"tasks[{idx}] max_steps and timeout must be integers"}, status_code=400)
        if item_steps < 1 or item_timeout < 1:
            return JSONResponse({"ok": False, "error": f"tasks[{idx}] max_steps and timeout must be >= 1"}, status_code=400)
        parsed_items.append({**item, "_max_steps": item_steps, "_timeout": item_timeout})

    wait = bool(body.get("wait", True))
    submitted = []
    max_wait_timeout = batch_timeout
    for item in parsed_items:
        target = str(item.get("target") or "auto/auto")
        backend = str(item.get("backend") or ("gui" if target.startswith("gui:") else "cli" if target.startswith("cli:") else "magpie"))
        item_timeout = item["_timeout"]
        effective_wait = float(max(item_timeout, 360) + 15) if backend == "gui" else float(item_timeout)
        max_wait_timeout = max(max_wait_timeout, effective_wait)
        rec = _tasks.submit(
            prompt=str(item.get("prompt") or "").strip(),
            target=target,
            backend=backend,
            workdir=item.get("workdir") or body.get("workdir"),
            mode=str(item.get("mode") or "agent"),
            allow_write=bool(item.get("allow_write", False)),
            allow_exec=bool(item.get("allow_exec", False)),
            system_prompt=item.get("system_prompt"),
            max_steps=item["_max_steps"],
            timeout=item_timeout,
            source=str(body.get("source") or "http-batch"),
            vision_model=item.get("vision_model") or None,
        )
        submitted.append(rec)

    if wait:
        results = await asyncio.gather(
            *[asyncio.to_thread(_tasks.wait_for, r["id"], max_wait_timeout) for r in submitted]
        )
        return JSONResponse({"ok": True, "tasks": results})
    return JSONResponse({"ok": True, "tasks": submitted})


async def list_tasks(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    try:
        limit = max(1, min(200, int(request.query_params.get("limit", "20"))))
    except ValueError:
        return JSONResponse({"ok": False, "error": "limit must be an integer"}, status_code=400)
    status = request.query_params.get("status") or None
    return JSONResponse({"ok": True, "tasks": _tasks.list_tasks(limit=limit, status=status)})


async def get_task(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    tid = request.path_params["task_id"]
    rec = _tasks.get(tid)
    if not rec:
        return JSONResponse({"ok": False, "error": f"Task '{tid}' not found"}, status_code=404)
    return JSONResponse({"ok": True, "task": rec})


async def cancel_task(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    tid = request.path_params["task_id"]
    ok = _tasks.cancel(tid)
    return JSONResponse({"ok": ok, "task_id": tid})


async def get_games(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    info = await asyncio.to_thread(check_all_free_games)
    return JSONResponse({
        "ok": True,
        "report": format_games_report(info),
        "data": info,
    })


async def post_claim_games(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    store = str(body.get("store") or "all").lower()
    open_browser = bool(body.get("open_browser", True))
    res = await asyncio.to_thread(claim_free_games, store=store, open_browser=open_browser)
    return JSONResponse(res)


def _pick_folder_native(initial_dir: str | None = None) -> str:
    """Open modern Windows Explorer folder picker dialog and return selected path."""
    init = (initial_dir or str(SWITCH_DIR)).replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "[System.Windows.Forms.Application]::EnableVisualStyles(); "
        "$f = New-Object System.Windows.Forms.Form; "
        "$f.TopMost = $true; $f.StartPosition = 'CenterScreen'; "
        "$f.Width = 1; $f.Height = 1; $f.ShowInTaskbar = $false; "
        "$f.WindowState = 'Minimized'; $f.Show(); $f.Activate(); "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        "$d.Title = '选择子代理工作目录（进入目标文件夹后点打开）'; "
        "$d.ValidateNames = $false; $d.CheckFileExists = $false; $d.CheckPathExists = $true; "
        "$d.FileName = '选择此文件夹'; "
        f"if (Test-Path '{init}') {{ $d.InitialDirectory = '{init}' }}; "
        "if ($d.ShowDialog($f) -eq [System.Windows.Forms.DialogResult]::OK) { "
        "  Write-Output ([System.IO.Path]::GetDirectoryName($d.FileName)) "
        "}; "
        "$f.Dispose()"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    return (proc.stdout or "").strip()


async def pick_folder(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    try:
        body = await request.json()
    except Exception:
        body = {}
    selected = await asyncio.to_thread(_pick_folder_native, body.get("initial_dir"))
    return JSONResponse({"ok": True, "path": selected})


async def list_workdirs(request: Request) -> JSONResponse:
    if err := _check_auth(request):
        return err
    dirs: list[str] = []
    # Include SwitchHub dir first, then sibling Magpie / QBOT dirs if present
    preferred = [SWITCH_DIR, WORKSPACE_ROOT / "qbot", MAGPIE_CLI.parent]
    for base in preferred:
        if base.is_dir() and str(base) not in dirs:
            dirs.append(str(base))
    if WORKSPACE_ROOT.exists():
        skip = {"$RECYCLE.BIN", "System Volume Information", "Recovery", "ProgramData"}
        for item in sorted(WORKSPACE_ROOT.iterdir(), key=lambda p: p.name.lower()):
            if item.is_dir() and item.name not in skip and str(item) not in dirs:
                dirs.append(str(item))
    return JSONResponse({"ok": True, "dirs": dirs[:40]})


async def index_page(request: Request) -> HTMLResponse:
    if WEB_UI_FILE.exists():
        return HTMLResponse(WEB_UI_FILE.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>SwitchHub</h1><p>web_ui.html not found.</p>", status_code=404)


async def get_screenshot(request: Request):
    if err := _check_auth(request):
        return err
    name = Path(request.path_params["filename"]).name
    target = (CU_SCREENSHOTS_DIR / name).resolve()
    if not target.exists() or target.parent != CU_SCREENSHOTS_DIR.resolve():
        return JSONResponse({"ok": False, "error": "Screenshot not found"}, status_code=404)
    return FileResponse(str(target), media_type="image/jpeg")


app = Starlette(
    routes=[
        Route("/", index_page, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/api/screenshots/{filename}", get_screenshot, methods=["GET"]),
        Route("/api/pick-folder", pick_folder, methods=["POST"]),
        Route("/api/workdirs", list_workdirs, methods=["GET"]),
        Route("/api/harnesses", list_harnesses, methods=["GET"]),
        Route("/api/quotas", get_quotas, methods=["GET"]),
        Route("/api/tasks", create_task, methods=["POST"]),
        Route("/api/tasks", list_tasks, methods=["GET"]),
        Route("/api/tasks/batch", create_batch_tasks, methods=["POST"]),
        Route("/api/tasks/{task_id}", get_task, methods=["GET"]),
        Route("/api/tasks/{task_id}/cancel", cancel_task, methods=["POST"]),
        Route("/api/games", get_games, methods=["GET"]),
        Route("/api/games/claim", post_claim_games, methods=["POST"]),
    ]
)


def run_server(host: str = HUB_HOST, port: int = HUB_PORT) -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if not HUB_TOKEN:
        print(
            "[SwitchHub WARNING] SWITCH_HUB_TOKEN is empty; all API endpoints will reject requests with 401 until configured.",
            file=sys.stderr,
        )
    uvicorn.run(app, host=host, port=port, log_level="info", log_config=None)


if __name__ == "__main__":
    run_server()
