# -*- coding: utf-8 -*-
"""Central configuration and dynamic path discovery for SwitchHub."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

if getattr(sys, "frozen", False):
    SWITCH_DIR = Path(sys.executable).resolve().parent
else:
    SWITCH_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = SWITCH_DIR.parent


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding existing os.environ."""
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)
    except Exception:
        pass


_load_dotenv(SWITCH_DIR / ".env")

DATA_DIR = SWITCH_DIR / "data"
TASKS_FILE = DATA_DIR / "tasks.json"
GAMES_STATE_FILE = DATA_DIR / "games_state.json"
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"


def _discover_magpie_cli() -> Path:
    env_val = os.environ.get("MAGPIE_CLI", "").strip()
    if env_val:
        return Path(env_val)
    for name in ("magpie-cli", "magpie-cli.exe", "magpie"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return WORKSPACE_ROOT / "magpie" / "magpie-cli.exe"


MAGPIE_CLI = _discover_magpie_cli()
MAGPIE_CONFIG_DIR = Path(
    os.environ.get("MAGPIE_CONFIG_DIR", str(Path.home() / ".config" / "magpie"))
)

HUB_HOST = os.environ.get("SWITCH_HUB_HOST", "127.0.0.1")
HUB_PORT = int(os.environ.get("SWITCH_HUB_PORT", "18765"))
HUB_BASE_URL = f"http://{HUB_HOST}:{HUB_PORT}"
HUB_TOKEN = os.environ.get("SWITCH_HUB_TOKEN", "").strip()

QBOT_PLUGIN_SRC = SWITCH_DIR / "qbot_plugin" / "astrbot_plugin_switch_hub"
ASTRBOT_PLUGINS_DIR = Path(
    os.environ.get(
        "ASTRBOT_PLUGINS_DIR",
        str(WORKSPACE_ROOT / "qbot" / "local-bot" / "AstrBot" / "data" / "plugins"),
    )
)

DEFAULT_TIMEOUT_SEC = int(os.environ.get("SWITCH_SUBAGENT_TIMEOUT", "600"))
DEFAULT_MAX_STEPS = int(os.environ.get("SWITCH_SUBAGENT_MAX_STEPS", "16"))
DEFAULT_MAX_CONCURRENCY = int(os.environ.get("SWITCH_MAX_CONCURRENCY", "4"))


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)


def get_magpie_gateway_info() -> dict[str, Any]:
    """Read live Magpie gateway address from ~/.config/magpie/gateway.json."""
    gw_file = MAGPIE_CONFIG_DIR / "gateway.json"
    if gw_file.exists():
        try:
            data = json.loads(gw_file.read_text(encoding="utf-8"))
            addr = str(data.get("addr") or "127.0.0.1:3425").strip()
            if not addr.startswith("http://") and not addr.startswith("https://"):
                base_url = f"http://{addr}"
            else:
                base_url = addr
            data["base_url"] = base_url.rstrip("/")
            return data
        except Exception:
            pass
    fallback = os.environ.get("MAGPIE_GATEWAY_URL", "http://127.0.0.1:3425").rstrip("/")
    return {"addr": fallback.replace("http://", ""), "base_url": fallback, "fallback": True}


def get_proxy_url() -> str | None:
    """Return configured HTTP proxy if set or default local Clash/mihomo proxy if listening."""
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    return None


def translate_workdir(workdir: str | None) -> str | None:
    """Map host workdir paths to sandbox paths via SWITCH_WORKDIR_MAP (e.g. 'd:\\switch=C:\\switch;D:\\=C:\\host_d')."""
    if not workdir or not str(workdir).strip():
        return workdir
    raw_map = os.environ.get("SWITCH_WORKDIR_MAP", "").strip()
    if not raw_map:
        return workdir

    norm_in = os.path.normpath(str(workdir).strip())
    norm_in_low = norm_in.lower()

    mappings: list[tuple[str, str]] = []
    for pair in raw_map.split(";"):
        pair = pair.strip()
        if "=" not in pair:
            continue
        src, dst = pair.split("=", 1)
        src_norm = os.path.normpath(src.strip())
        dst_norm = os.path.normpath(dst.strip())
        if src_norm and dst_norm:
            mappings.append((src_norm, dst_norm))

    # Match longest source prefix first so specific subpaths override drive roots
    mappings.sort(key=lambda item: len(item[0]), reverse=True)
    for src_norm, dst_norm in mappings:
        src_low = src_norm.lower()
        if norm_in_low == src_low:
            return dst_norm
        prefix = src_low if src_low.endswith(("\\", "/")) else src_low + os.sep
        if norm_in_low.startswith(prefix):
            rel = norm_in[len(prefix):].lstrip("\\/")
            return os.path.join(dst_norm, rel) if rel else dst_norm
    return workdir
