# -*- coding: utf-8 -*-
"""Zero-dependency stdio MCP Server (JSON-RPC 2.0) for SwitchHub.

Compatible with Antigravity, Codex, Claude Code, Qoder, Trae, WorkBuddy,
and Magpie's unified MCP Library router.
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

import httpx

from .computer_use import detect_desktop_harnesses
from .config import HUB_BASE_URL, HUB_TOKEN
from .game_freestuff import check_all_free_games, claim_free_games, format_games_report
from .harness_adapters import detect_cli_harnesses
from .magpie_client import MagpieClient
from .risk_guard import RISK_GUARD
from .task_manager import TaskManager

SERVER_INFO = {"name": "switch-hub", "version": "2.0.0"}
PROTOCOL_VERSION = "2024-11-05"

_magpie = MagpieClient()
_local_tasks = TaskManager()


def _daemon_request(method: str, path: str, json_body: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any] | None:
    """Forward request to running SwitchHub HTTP daemon.

    Returns None ONLY when the daemon is unreachable (so caller can fall back locally).
    If the daemon is reachable but errors or times out, returns an error dict instead of None
    to prevent duplicate task submission.
    """
    headers = {}
    if HUB_TOKEN:
        headers["Authorization"] = f"Bearer {HUB_TOKEN}"
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            r = client.request(method, f"{HUB_BASE_URL}{path}", json=json_body, headers=headers)
            try:
                data = r.json()
            except Exception:
                data = {"ok": False, "error": f"Daemon HTTP {r.status_code}: {r.text[:300]}"}
            if r.status_code >= 500 and isinstance(data, dict) and data.get("ok") is not False:
                return {"ok": False, "error": f"Daemon HTTP {r.status_code}", "detail": data}
            return data
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return None
    except Exception as exc:
        return {"ok": False, "error": f"Daemon request error: {exc}"}


def _wait_daemon_task(task_id: str, timeout: float) -> dict[str, Any]:
    """Poll daemon for task completion without re-submitting."""
    deadline = time.time() + max(1.0, timeout)
    last_res: dict[str, Any] | None = None
    while time.time() < deadline:
        res = _daemon_request("GET", f"/api/tasks/{task_id}", timeout=10.0)
        if res and res.get("ok") and isinstance(res.get("task"), dict):
            last_res = res
            if res["task"].get("status") in ("completed", "failed", "cancelled", "interrupted"):
                return res
        time.sleep(1.0)
    if last_res is not None:
        return last_res
    return {"ok": False, "error": f"Timed out waiting for daemon task '{task_id}'"}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_harnesses",
        "description": "List all available external AI harness targets: GUI desktop apps via Computer Use (`gui:workbuddy`, `gui:qoder-cn`, `gui:trae-cn`, etc. — lowest ban risk!), native CLI harnesses (`cli:agy`, etc.), and Magpie API platforms (`openrouter`, `deepseek`, `auto/*`, etc.).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_quotas",
        "description": "Get subscription credit/quota balances for all accounts managed by Magpie.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "live": {
                    "type": "boolean",
                    "description": "If true, runs `magpie accounts --json` for fresh balances (slower, ~5-10s). Default false reads cached quotas.",
                }
            },
        },
    },
    {
        "name": "dispatch_subagent",
        "description": "Dispatch a subagent task to ANOTHER external harness platform. PRIORITY ORDER: (1) External GUI desktop harnesses (`gui:workbuddy`, `gui:qoder-cn`, `gui:trae-cn`, `gui:codearts`, `gui:kimi`, `gui:minimax-code`, etc. — drives real desktop apps with zero reverse-proxy risk) or external CLIs (`cli:codex`, `cli:claude`); (2) Free API (`nvidia/*`) ONLY as fallback/overflow (subject to NIM rate limits). Avoid paid APIs like `deepseek/*` unless requested. IMPORTANT: If running inside Antigravity (AGY), NEVER dispatch to `auto/gemini-*`, `agy-cli/*`, `gemini/*`, or your own model. Prefer `wait: true` (timeout 300-600) for ZERO polling cost, and always provide an explicit, self-contained prompt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Explicit, self-contained task instructions (exact files/scope, concrete requirements, expected output or done criteria)."},
                "target": {
                    "type": "string",
                    "description": "Priority 1: External GUI desktop harness ('gui:workbuddy', 'gui:qoder-cn', 'gui:trae-cn', 'gui:codearts', etc.) or external CLI ('cli:codex', 'cli:claude'). Priority 2 (fallback only, rate-limited): free API ('nvidia/*'). AGY sessions must NOT target 'auto/gemini-*' or 'agy-cli/*'.",
                    "default": "gui:workbuddy",
                },
                "workdir": {"type": "string", "description": "Workspace directory for the subagent to inspect/edit."},
                "mode": {
                    "type": "string",
                    "enum": ["agent", "chat"],
                    "description": "'agent' enables file/search/command tools; 'chat' is single-turn fast completion.",
                    "default": "agent",
                },
                "allow_write": {"type": "boolean", "description": "Allow write_file and edit_file tools.", "default": False},
                "allow_exec": {"type": "boolean", "description": "Allow run_command shell tool.", "default": False},
                "wait": {
                    "type": "boolean",
                    "description": "Wait for completion and return output directly (STRONGLY RECOMMENDED: true, avoids expensive polling loops). Set false only if you truly need non-blocking execution.",
                    "default": True,
                },
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 300).", "default": 300},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "dispatch_parallel",
        "description": "Fan out multiple independent subagent tasks across OTHER external harnesses (`gui:*` desktop apps, `cli:*` external CLIs) and optionally 1-2 `nvidia/*` free models as overflow (note NIM has strict rate limits, so prefer `gui:*`/`cli:*` harnesses first; multiple `gui:*` safely serialize on `_GUI_LOCK`). Uses `wait: true` by default for zero polling cost. IMPORTANT: AGY sessions must NEVER target `auto/gemini-*`, `agy-cli/*`, or their own model, and avoid paid APIs unless requested.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "List of task objects, each with an explicit self-contained prompt, external harness target (prefer `gui:*` / `cli:*` first; `nvidia/*` only as limited overflow; not auto/gemini-* from AGY), and optional workdir/mode/allow_write/allow_exec.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "prompt": {"type": "string"},
                            "target": {"type": "string"},
                            "workdir": {"type": "string"},
                            "mode": {"type": "string", "enum": ["agent", "chat"]},
                            "allow_write": {"type": "boolean"},
                            "allow_exec": {"type": "boolean"},
                        },
                        "required": ["prompt"],
                    },
                },
                "workdir": {"type": "string", "description": "Default workdir shared by tasks that omit workdir."},
                "wait": {"type": "boolean", "default": True},
            },
            "required": ["tasks"],
        },
    },
    {
        "name": "get_task_status",
        "description": "Get the live status, progress, and result of a dispatched subagent task by task_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "list_tasks",
        "description": "List recent subagent tasks across MCP, QBOT, and CLI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 15},
                "status": {"type": "string", "description": "Optional filter: queued, running, completed, failed, cancelled"},
            },
        },
    },
    {
        "name": "cancel_task",
        "description": "Cancel a running or queued subagent task.",
        "inputSchema": {
            "type": "object",
            "properties": {"task_id": {"type": "string"}},
            "required": ["task_id"],
        },
    },
    {
        "name": "check_free_games",
        "description": "Check current and upcoming free-to-keep games on Steam (100% off) and Epic Games Store.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "claim_free_games",
        "description": "Claim currently free games on Steam and/or Epic using a persistent Edge browser profile. Pauses cleanly and notifies the user if login or CAPTCHA verification is required (never bypasses CAPTCHAs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "store": {"type": "string", "enum": ["all", "steam", "epic"], "default": "all"},
                "open_browser": {"type": "boolean", "default": True},
            },
        },
    },
]


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "list_harnesses":
        res = _daemon_request("GET", "/api/harnesses", timeout=15.0)
        if res is not None:
            return res
        return {
            "ok": True,
            "magpie_gateway": _magpie.base_url,
            "gui_harnesses": detect_desktop_harnesses(),
            "cli_harnesses": detect_cli_harnesses(),
            "magpie_platforms": _magpie.list_platforms(),
            "magpie_detected_agents": _magpie.list_detected_harnesses(),
            "risk_guard": RISK_GUARD.status(),
        }

    if name == "get_quotas":
        live = bool(args.get("live", False))
        res = _daemon_request("GET", f"/api/quotas?live={'1' if live else '0'}", timeout=25.0)
        if res is not None:
            return res
        accs = _magpie.fetch_live_accounts() if live else _magpie.read_cached_quotas()
        return {"ok": True, "live": live, "accounts": accs}

    if name == "dispatch_subagent":
        target = str(args.get("target") or "gui:workbuddy")
        backend = "gui" if target.startswith("gui:") else "cli" if target.startswith("cli:") else "magpie"
        want_wait = bool(args.get("wait", True))
        req_timeout = int(args.get("timeout") or 300)
        payload = {
            "prompt": args["prompt"],
            "target": target,
            "backend": backend,
            "workdir": args.get("workdir") or os.getcwd(),
            "mode": args.get("mode") or "agent",
            "allow_write": bool(args.get("allow_write", False)),
            "allow_exec": bool(args.get("allow_exec", False)),
            "wait": False,
            "timeout": req_timeout,
            "source": "mcp",
        }
        res = _daemon_request("POST", "/api/tasks", json_body=payload, timeout=15.0)
        if res is not None:
            if not res.get("ok") or not want_wait:
                return res
            tid = (res.get("task") or {}).get("id")
            if tid:
                wait_budget = max(req_timeout, 360) + 30 if backend == "gui" else req_timeout + 30
                return _wait_daemon_task(tid, timeout=float(wait_budget))
            return res
        rec = _local_tasks.submit(
            prompt=payload["prompt"],
            target=payload["target"],
            backend=payload["backend"],
            workdir=payload["workdir"],
            mode=payload["mode"],
            allow_write=payload["allow_write"],
            allow_exec=payload["allow_exec"],
            timeout=req_timeout,
            source="mcp-local",
        )
        if want_wait:
            wait_budget = max(req_timeout, 360) + 15 if backend == "gui" else req_timeout + 15
            return {"ok": True, "task": _local_tasks.wait_for(rec["id"], timeout=float(wait_budget))}
        return {"ok": True, "task": rec}

    if name == "dispatch_parallel":
        want_wait = bool(args.get("wait", True))
        raw_tasks = args.get("tasks") or []
        wait_budget = max(
            [int(t.get("timeout") or 360) for t in raw_tasks if isinstance(t, dict)] + [360]
        ) + 30.0
        payload = {
            "tasks": raw_tasks,
            "workdir": args.get("workdir") or os.getcwd(),
            "wait": False,
            "source": "mcp-batch",
        }
        res = _daemon_request("POST", "/api/tasks/batch", json_body=payload, timeout=15.0)
        if res is not None:
            if not res.get("ok") or not want_wait:
                return res
            items = res.get("tasks") or []
            final_tasks = []
            for item in items:
                tid = item.get("id") if isinstance(item, dict) else None
                if tid:
                    final_tasks.append(_wait_daemon_task(tid, timeout=wait_budget).get("task") or item)
                else:
                    final_tasks.append(item)
            return {"ok": True, "tasks": final_tasks}
        submitted = []
        for item in payload["tasks"]:
            t = str(item.get("target") or "gui:workbuddy")
            submitted.append(
                _local_tasks.submit(
                    prompt=str(item.get("prompt") or ""),
                    target=t,
                    backend="gui" if t.startswith("gui:") else "cli" if t.startswith("cli:") else "magpie",
                    workdir=item.get("workdir") or payload["workdir"],
                    mode=str(item.get("mode") or "agent"),
                    allow_write=bool(item.get("allow_write", False)),
                    allow_exec=bool(item.get("allow_exec", False)),
                    source="mcp-local-batch",
                )
            )
        if want_wait:
            return {"ok": True, "tasks": [_local_tasks.wait_for(r["id"], timeout=wait_budget) for r in submitted]}
        return {"ok": True, "tasks": submitted}

    if name == "get_task_status":
        tid = args["task_id"]
        res = _daemon_request("GET", f"/api/tasks/{tid}", timeout=10.0)
        if res is not None:
            return res
        return {"ok": True, "task": _local_tasks.get(tid)}

    if name == "list_tasks":
        limit = int(args.get("limit") or 15)
        status = args.get("status") or ""
        q = f"?limit={limit}" + (f"&status={status}" if status else "")
        res = _daemon_request("GET", f"/api/tasks{q}", timeout=10.0)
        if res is not None:
            return res
        return {"ok": True, "tasks": _local_tasks.list_tasks(limit=limit, status=status or None)}

    if name == "cancel_task":
        tid = args["task_id"]
        res = _daemon_request("POST", f"/api/tasks/{tid}/cancel", timeout=10.0)
        if res is not None:
            return res
        return {"ok": _local_tasks.cancel(tid), "task_id": tid}

    if name == "check_free_games":
        res = _daemon_request("GET", "/api/games", timeout=30.0)
        if res is not None:
            return res
        info = check_all_free_games()
        return {"ok": True, "report": format_games_report(info), "data": info}

    if name == "claim_free_games":
        payload = {
            "store": args.get("store") or "all",
            "open_browser": bool(args.get("open_browser", True)),
        }
        res = _daemon_request("POST", "/api/games/claim", json_body=payload, timeout=180.0)
        if res is not None:
            return res
        return claim_free_games(store=payload["store"], open_browser=payload["open_browser"])

    raise ValueError(f"Unknown tool: {name}")


def _send(msg: dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def serve_stdio() -> None:
    """Main JSON-RPC 2.0 stdio loop."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        # Notifications have no id
        if req_id is None:
            continue

        try:
            if method == "initialize":
                _send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": SERVER_INFO,
                    },
                })
            elif method == "ping":
                _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            elif method == "tools/list":
                _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
            elif method == "tools/call":
                tname = params.get("name")
                targs = params.get("arguments") or {}
                result = _handle_tool_call(tname, targs)
                _send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
                        ],
                        "isError": not bool(result.get("ok", True)),
                    },
                })
            else:
                _send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })
        except Exception as exc:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            })


if __name__ == "__main__":
    serve_stdio()
