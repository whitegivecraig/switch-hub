# -*- coding: utf-8 -*-
"""Cross-Harness Subagent Runners:
1. MagpieAgentRunner: Autonomous tool-calling subagent backed by any Magpie platform/model.
2. CliHarnessRunner: Direct invocation of native CLI harnesses (agy, codex, claude, gemini, etc.).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import DEFAULT_MAX_STEPS, DEFAULT_TIMEOUT_SEC
from .magpie_client import MagpieClient
from .risk_guard import RISK_GUARD

_LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))

# Known CLI harness definitions: name -> (binary candidates, args builder)
CLI_HARNESS_SPECS: dict[str, dict[str, Any]] = {
    "agy": {
        "bins": ["agy", str(_LOCAL_APP_DATA / "agy" / "bin" / "agy.exe")],
        "desc": "Antigravity CLI (agy -p)",
        "build_cmd": lambda bin_path, prompt, model: (
            [bin_path, "-p", prompt] + (["-m", model] if model else [])
        ),
    },
    "codex": {
        "bins": ["codex"],
        "desc": "OpenAI Codex CLI (codex exec)",
        "build_cmd": lambda bin_path, prompt, model: (
            [bin_path, "exec"] + (["-m", model] if model else []) + [prompt]
        ),
    },
    "claude": {
        "bins": ["claude"],
        "desc": "Claude Code CLI (claude -p)",
        "build_cmd": lambda bin_path, prompt, model: (
            [bin_path, "-p", prompt] + (["--model", model] if model else [])
        ),
    },
    "gemini": {
        "bins": ["gemini"],
        "desc": "Gemini CLI (gemini -p)",
        "build_cmd": lambda bin_path, prompt, model: (
            [bin_path, "-p", prompt] + (["-m", model] if model else [])
        ),
    },
    "opencode": {
        "bins": ["opencode"],
        "desc": "OpenCode CLI (opencode run)",
        "build_cmd": lambda bin_path, prompt, model: (
            [bin_path, "run"] + (["-m", model] if model else []) + [prompt]
        ),
    },
}


def detect_cli_harnesses() -> list[dict[str, Any]]:
    found = []
    for name, spec in CLI_HARNESS_SPECS.items():
        resolved = None
        for b in spec["bins"]:
            if os.path.isabs(b):
                if os.path.exists(b):
                    resolved = b
                    break
            else:
                w = shutil.which(b)
                if w:
                    resolved = w
                    break
        found.append({
            "name": name,
            "available": resolved is not None,
            "binary": resolved,
            "description": spec["desc"],
        })
    return found


def _safe_path(workdir: Path, rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    if not p.is_absolute():
        p = workdir / p
    resolved = p.resolve()
    root = workdir.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError(f"路径越界：'{rel_or_abs}' 不在工作目录 '{root}' 内")
    return resolved


def _build_tool_schemas(allow_write: bool, allow_exec: bool) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "List files and subdirectories in a directory relative to workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Directory path (default '.')"}
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a text file in the workspace (optionally specify start_line and end_line).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "grep_search",
                "description": "Search for a regex or text pattern across files in the workspace.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string"},
                        "path": {"type": "string", "description": "Subdirectory or file (default '.')"},
                    },
                    "required": ["pattern"],
                },
            },
        },
    ]
    if allow_write:
        tools.extend([
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Create or overwrite a file in the workspace.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "content": {"type": "string"},
                        },
                        "required": ["path", "content"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "edit_file",
                    "description": "Replace an exact target snippet in a file with replacement text.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "target": {"type": "string"},
                            "replacement": {"type": "string"},
                        },
                        "required": ["path", "target", "replacement"],
                    },
                },
            },
        ])
    if allow_exec:
        tools.append({
            "type": "function",
            "function": {
                "name": "run_command",
                "description": "Run a shell command in the workspace and return stdout/stderr.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string"},
                        "timeout": {"type": "integer", "description": "Seconds (default 30, max 120)"},
                    },
                    "required": ["command"],
                },
            },
        })
    return tools


def _execute_tool(
    name: str,
    args: dict[str, Any],
    workdir: Path,
    allow_write: bool,
    allow_exec: bool,
) -> str:
    try:
        if name == "list_dir":
            target = _safe_path(workdir, args.get("path") or ".")
            if not target.exists():
                return f"Error: directory not found: {target}"
            entries = []
            for item in sorted(target.iterdir())[:200]:
                tag = "[DIR]" if item.is_dir() else f"[{item.stat().st_size}B]"
                entries.append(f"{tag} {item.name}")
            return "\n".join(entries) or "(empty directory)"

        if name == "read_file":
            target = _safe_path(workdir, args["path"])
            if not target.exists():
                return f"Error: file not found: {target}"
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or min(len(lines), start + 299)))
            numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
            header = f"File: {target} (lines {start}-{end} of {len(lines)})\n"
            return (header + "\n".join(numbered))[:24000]

        if name == "grep_search":
            target = _safe_path(workdir, args.get("path") or ".")
            pattern = re.compile(args["pattern"], re.IGNORECASE)
            hits: list[str] = []
            files = [target] if target.is_file() else target.rglob("*")
            for f in files:
                if not f.is_file():
                    continue
                if any(skip in f.parts for skip in (".git", "node_modules", "__pycache__", ".venv")):
                    continue
                if f.stat().st_size > 512_000:
                    continue
                try:
                    for idx, line in enumerate(
                        f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1
                    ):
                        if pattern.search(line):
                            rel = f.relative_to(workdir.resolve())
                            hits.append(f"{rel}:{idx}: {line.strip()[:200]}")
                            if len(hits) >= 80:
                                return "\n".join(hits) + "\n... (truncated at 80 hits)"
                except Exception:
                    continue
            return "\n".join(hits) or "No matches found."

        if name == "write_file":
            if not allow_write:
                return "Error: write_file is disabled for this read-only subagent."
            target = _safe_path(workdir, args["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(args["content"], encoding="utf-8")
            return f"OK: wrote {len(args['content'])} chars to {target.relative_to(workdir.resolve())}"

        if name == "edit_file":
            if not allow_write:
                return "Error: edit_file is disabled for this read-only subagent."
            target = _safe_path(workdir, args["path"])
            if not target.exists():
                return f"Error: file not found: {target}"
            text = target.read_text(encoding="utf-8")
            old = args["target"]
            occurrences = text.count(old)
            if occurrences == 0:
                return "Error: target snippet not found in file."
            if occurrences > 1:
                return (
                    f"Error: target snippet matched {occurrences} times; "
                    "provide more surrounding context for an exact unique match."
                )
            new_text = text.replace(old, args["replacement"], 1)
            target.write_text(new_text, encoding="utf-8")
            return f"OK: updated {target.relative_to(workdir.resolve())}"

        if name == "run_command":
            if not allow_exec:
                return "Error: run_command is disabled for this subagent."
            cmd = str(args["command"])
            timeout = min(120, max(5, int(args.get("timeout") or 30)))
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                cwd=str(workdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
            )
            out = (proc.stdout or "")[-12000:]
            err = (proc.stderr or "")[-4000:]
            return f"exit_code={proc.returncode}\nSTDOUT:\n{out}\nSTDERR:\n{err}".strip()

        return f"Error: unknown tool '{name}'"
    except Exception as exc:
        return f"Error executing {name}: {exc}"


def run_magpie_subagent(
    prompt: str,
    platform_or_model: str = "auto/auto",
    workdir: str | None = None,
    mode: str = "agent",
    allow_write: bool = False,
    allow_exec: bool = False,
    system_prompt: str | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute a subagent task on any platform/model routed via Magpie Gateway."""
    client = MagpieClient()
    resolved_model = client.resolve_model(platform_or_model)
    platform_key = RISK_GUARD.platform_of(resolved_model)
    sem = RISK_GUARD.acquire(platform_key, timeout=min(float(timeout), 120.0), cancel_event=cancel_event)
    try:
        return _run_magpie_subagent_locked(
            client=client,
            resolved_model=resolved_model,
            platform_key=platform_key,
            prompt=prompt,
            workdir=workdir,
            mode=mode,
            allow_write=allow_write,
            allow_exec=allow_exec,
            system_prompt=system_prompt,
            max_steps=max_steps,
            timeout=timeout,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )
    except Exception as exc:
        RISK_GUARD.record_error(platform_key, str(exc))
        raise
    finally:
        sem.release()


def _run_magpie_subagent_locked(
    client: MagpieClient,
    resolved_model: str,
    platform_key: str,
    prompt: str,
    workdir: str | None = None,
    mode: str = "agent",
    allow_write: bool = False,
    allow_exec: bool = False,
    system_prompt: str | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    wd = Path(workdir or os.getcwd()).resolve()
    if not wd.exists():
        wd.mkdir(parents=True, exist_ok=True)

    sys_msg = system_prompt or (
        "You are an autonomous subagent dispatched via SwitchHub (Cross-Harness Orchestrator). "
        f"Working directory: {wd}. "
        "Be thorough, concise, and accurate. Use available tools when needed to inspect or modify files, "
        "and return a clear final summary of your findings or changes."
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": prompt},
    ]

    tools = _build_tool_schemas(allow_write=allow_write, allow_exec=allow_exec) if mode == "agent" else None
    steps_log: list[dict[str, Any]] = []
    started = time.time()
    total_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    for step in range(1, max_steps + 1):
        if cancel_event and cancel_event.is_set():
            return {
                "ok": False,
                "cancelled": True,
                "model": resolved_model,
                "output": "Task cancelled by user.",
                "steps": steps_log,
                "usage": total_usage,
            }
        if time.time() - started > timeout:
            return {
                "ok": False,
                "model": resolved_model,
                "output": f"Task timed out after {timeout}s.",
                "steps": steps_log,
                "usage": total_usage,
            }

        if on_progress:
            on_progress(f"Step {step}/{max_steps} calling {resolved_model}...")

        if step > 1:
            RISK_GUARD.throttle_step(platform_key)

        resp = client.chat_completion(
            model=resolved_model,
            messages=messages,
            tools=tools,
            timeout=min(240.0, max(30.0, timeout - (time.time() - started))),
        )
        usage = resp.get("usage") or {}
        for k in total_usage:
            total_usage[k] += int(usage.get(k) or 0)

        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []

        if not tool_calls:
            return {
                "ok": True,
                "backend": "magpie",
                "model": resolved_model,
                "output": content,
                "steps_used": step,
                "steps": steps_log,
                "usage": total_usage,
                "elapsed_sec": round(time.time() - started, 2),
            }

        messages.append({
            "role": "assistant",
            "content": content,
            "tool_calls": tool_calls,
        })

        for tc in tool_calls:
            fn = tc.get("function") or {}
            tname = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except Exception:
                parsed_args = {}

            if on_progress:
                on_progress(f"Step {step}: tool {tname}({json.dumps(parsed_args, ensure_ascii=False)[:120]})")

            result = _execute_tool(
                tname,
                parsed_args,
                workdir=wd,
                allow_write=allow_write,
                allow_exec=allow_exec,
            )
            steps_log.append({
                "step": step,
                "tool": tname,
                "args": parsed_args,
                "result_preview": result[:400],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id") or f"call_{step}_{tname}",
                "content": result,
            })

    # Reached max_steps: ask for final synthesis without tools
    if cancel_event and cancel_event.is_set():
        return {
            "ok": False,
            "cancelled": True,
            "model": resolved_model,
            "output": "Task cancelled by user.",
            "steps": steps_log,
            "usage": total_usage,
        }
    messages.append({
        "role": "user",
        "content": "Maximum tool steps reached. Provide your final summary now without calling more tools.",
    })
    resp = client.chat_completion(model=resolved_model, messages=messages, tools=None, timeout=60.0)
    usage = resp.get("usage") or {}
    for k in total_usage:
        total_usage[k] += int(usage.get(k) or 0)
    final_msg = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return {
        "ok": True,
        "backend": "magpie",
        "model": resolved_model,
        "output": final_msg,
        "steps_used": max_steps,
        "steps": steps_log,
        "usage": total_usage,
        "elapsed_sec": round(time.time() - started, 2),
    }


def run_cli_harness(
    harness: str,
    prompt: str,
    model: str | None = None,
    workdir: str | None = None,
    timeout: int = DEFAULT_TIMEOUT_SEC,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Execute a task directly via an installed native CLI harness."""
    key = harness.lower().strip()
    spec = CLI_HARNESS_SPECS.get(key)
    if not spec:
        raise ValueError(f"Unsupported CLI harness '{harness}'. Supported: {', '.join(CLI_HARNESS_SPECS)}")

    bin_path = None
    for b in spec["bins"]:
        if os.path.isabs(b) and os.path.exists(b):
            bin_path = b
            break
        w = shutil.which(b)
        if w:
            bin_path = w
            break
    if not bin_path:
        raise FileNotFoundError(
            f"CLI harness '{harness}' 未安装或不在 PATH 中。建议使用 backend='magpie' 通过 Magpie 网关派发。"
        )

    wd = Path(workdir or os.getcwd()).resolve()
    cmd = spec["build_cmd"](bin_path, prompt, model)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    started = time.time()
    if on_progress:
        on_progress(f"Launching CLI harness {harness} in {wd}...")

    proc = subprocess.Popen(
        cmd,
        cwd=str(wd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []

    def _drain(pipe: Any, sink: list[str]) -> None:
        if pipe is None:
            return
        try:
            sink.append(pipe.read())
        except Exception:
            pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            proc.terminate()
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            return {
                "ok": False,
                "cancelled": True,
                "backend": f"cli:{harness}",
                "output": "CLI harness task cancelled.",
                "elapsed_sec": round(time.time() - started, 2),
            }
        if time.time() - started > timeout:
            proc.kill()
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            return {
                "ok": False,
                "backend": f"cli:{harness}",
                "output": f"CLI harness '{harness}' timed out after {timeout}s.",
                "elapsed_sec": round(time.time() - started, 2),
            }
        time.sleep(0.25)

    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)
    stdout = "".join(stdout_chunks)
    stderr = "".join(stderr_chunks)
    return {
        "ok": proc.returncode == 0,
        "backend": f"cli:{harness}",
        "model": model or "(default)",
        "exit_code": proc.returncode,
        "output": (stdout or "").strip() or (stderr or "").strip(),
        "stderr": (stderr or "").strip()[:2000],
        "elapsed_sec": round(time.time() - started, 2),
    }
