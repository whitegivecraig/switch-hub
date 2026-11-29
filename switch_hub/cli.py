# -*- coding: utf-8 -*-
"""Unified CLI for SwitchHub (switchctl)."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .computer_use import detect_desktop_harnesses, run_computer_use_harness
from .config import HUB_HOST, HUB_PORT
from .daemon import run_server
from .game_freestuff import check_all_free_games, claim_free_games, format_games_report
from .harness_adapters import detect_cli_harnesses, run_cli_harness, run_magpie_subagent
from .magpie_client import MagpieClient
from .mcp_server import serve_stdio


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        prog="switchctl",
        description="SwitchHub: Cross-Harness Subagent Dispatcher + QBOT Hub + Steam/Epic Free Game Claimer",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_srv = sub.add_parser("serve", help="Start SwitchHub HTTP Control Daemon")
    p_srv.add_argument("--host", default=HUB_HOST)
    p_srv.add_argument("--port", type=int, default=HUB_PORT)

    sub.add_parser("mcp", help="Run stdio MCP server (for Antigravity / Magpie / Claude / Codex)")
    sub.add_parser("harnesses", help="List Magpie platforms & installed CLI harnesses")

    p_q = sub.add_parser("quotas", help="Show Magpie subscription quotas")
    p_q.add_argument("--live", action="store_true", help="Fetch fresh balances via magpie-cli")

    p_run = sub.add_parser("run", help="Dispatch a subagent task immediately")
    p_run.add_argument("target", help="Platform/model (e.g. workbuddy, trae-cn, qwenwork, auto/deepseek-flash, cli:agy)")
    p_run.add_argument("prompt", help="Task prompt")
    p_run.add_argument("--workdir", default=os.getcwd())
    p_run.add_argument("--mode", choices=["agent", "chat"], default="agent")
    p_run.add_argument("--write", action="store_true", help="Allow file write/edit tools")
    p_run.add_argument("--exec", action="store_true", help="Allow shell command tool")

    sub.add_parser("games", help="Check current & upcoming Steam & Epic free games")

    p_cl = sub.add_parser("claim", help="Claim Steam & Epic free games via persistent Edge session")
    p_cl.add_argument("--store", choices=["all", "steam", "epic"], default="all")
    p_cl.add_argument("--no-browser", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "serve":
        run_server(host=args.host, port=args.port)
        return 0

    if args.cmd == "mcp":
        serve_stdio()
        return 0

    if args.cmd == "harnesses":
        mg = MagpieClient()
        print("Magpie Health:", json.dumps(mg.health(), ensure_ascii=False))
        print("\n=== GUI Desktop Harnesses (Computer Use - Zero Proxy Risk) ===")
        for g in detect_desktop_harnesses():
            mark = "RUN" if g["running"] else ("OK " if g["available"] else "---")
            print(f"  [{mark}] {g['target']:<22} {g['description']}")
        print("\n=== Native CLI Harnesses ===")
        for c in detect_cli_harnesses():
            mark = "OK " if c["available"] else "---"
            print(f"  [{mark}] cli:{c['name']:<18} {c['description']}")
        print("\n=== Magpie API Platforms ===")
        for p in mg.list_platforms():
            q = f" | {p['quota_summary']}" if p.get("quota_summary") else ""
            print(f"  - {p['platform']:<16} ({p['model_count']} models){q}")
        return 0

    if args.cmd == "quotas":
        mg = MagpieClient()
        accs = mg.fetch_live_accounts() if args.live else mg.read_cached_quotas()
        print(json.dumps(accs, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "run":
        if args.target.startswith("gui:"):
            raw = args.target[4:]
            app_name, vmodel = (raw.split(":", 1) if ":" in raw else (raw, None))
            res = run_computer_use_harness(app_name=app_name, prompt=args.prompt, workdir=args.workdir, vision_model=vmodel)
        elif args.target.startswith("cli:"):
            raw = args.target[4:]
            harness, model = (raw.split(":", 1) if ":" in raw else (raw, None))
            res = run_cli_harness(harness=harness, prompt=args.prompt, model=model, workdir=args.workdir)
        else:
            res = run_magpie_subagent(
                prompt=args.prompt,
                platform_or_model=args.target,
                workdir=args.workdir,
                mode=args.mode,
                allow_write=args.write,
                allow_exec=args.exec,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "games":
        info = check_all_free_games()
        print(format_games_report(info))
        return 0

    if args.cmd == "claim":
        res = claim_free_games(store=args.store, open_browser=not args.no_browser)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
