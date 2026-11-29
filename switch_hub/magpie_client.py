# -*- coding: utf-8 -*-
"""Magpie integration: gateway discovery, models, accounts/quotas, and smart routing."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import httpx

from .config import MAGPIE_CLI, MAGPIE_CONFIG_DIR, get_magpie_gateway_info

# Common alias mapping so callers can pass friendly platform names
PLATFORM_ALIASES: dict[str, str] = {
    "workbuddy": "workbuddy",
    "wb": "workbuddy",
    "workbuddy-ai": "workbuddy-ai",
    "wb-ai": "workbuddy-ai",
    "qoder": "qoder",
    "qoder-cn": "qoder-cn",
    "trae": "trae-cn",
    "trae-cn": "trae-cn",
    "trae-global": "trae-global",
    "qwenwork": "qwenwork",
    "qwen": "qwenwork",
    "raccoon": "raccoon",
    "xiaohuanxiong": "raccoon",
    "codearts": "codearts",
    "kimi": "kimi-work",
    "kimi-work": "kimi-work",
    "minimax": "minimax-code",
    "minimax-code": "minimax-code",
    "deepseek": "deepseek",
    "openrouter": "openrouter",
    "nvidia": "nvidia",
    "agy": "agy-cli",
    "agy-cli": "agy-cli",
    "antigravity": "agy-cli",
    "gemini": "gemini",
    "zcode": "zcode",
    "cline": "cline",
    "auto": "auto",
}


class MagpieClient:
    """Client for interacting with local Magpie gateway & config."""

    def __init__(self) -> None:
        self._info = get_magpie_gateway_info()

    @property
    def base_url(self) -> str:
        self._info = get_magpie_gateway_info()
        return self._info["base_url"]

    def health(self) -> dict[str, Any]:
        info = get_magpie_gateway_info()
        url = f"{info['base_url']}/v1/models"
        try:
            with httpx.Client(timeout=5.0, trust_env=False) as client:
                r = client.get(url)
                if r.status_code == 200:
                    data = r.json()
                    models = data.get("data") or []
                    return {
                        "ok": True,
                        "base_url": info["base_url"],
                        "version": info.get("version"),
                        "pid": info.get("pid"),
                        "model_count": len(models),
                    }
                return {"ok": False, "base_url": info["base_url"], "status_code": r.status_code}
        except Exception as exc:
            return {"ok": False, "base_url": info["base_url"], "error": str(exc)}

    def list_models(self, prefix: str | None = None) -> list[dict[str, Any]]:
        url = f"{self.base_url}/v1/models"
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            r = client.get(url)
            r.raise_for_status()
            items = r.json().get("data") or []
        if prefix:
            norm = PLATFORM_ALIASES.get(prefix.lower(), prefix.lower())
            items = [
                m for m in items
                if str(m.get("id", "")).lower().startswith(norm + "/")
                or str(m.get("owned_by", "")).lower() == norm
            ]
        return items

    @staticmethod
    def has_available_quota(acc: dict[str, Any] | None) -> bool | None:
        """Return True if quota is available, False if exhausted/errored, or None if unknown."""
        if not acc:
            return None
        if acc.get("error"):
            return False
        wins = acc.get("windows") or []
        if wins:
            rems = [w.get("remaining") for w in wins if w.get("remaining") is not None]
            if rems:
                return all(float(r) > 0 for r in rems)
        bal = acc.get("balance")
        if bal is not None:
            s = str(bal).strip()
            if s in ("0", "0.0", "0.00", "$0", "$0.00", "¥0", "¥0.00"):
                return False
            return True
        return None

    def list_platforms(self) -> list[dict[str, Any]]:
        """Group live gateway models by platform/provider prefix with quota availability."""
        models = self.list_models()
        grouped: dict[str, list[str]] = {}
        for m in models:
            mid = str(m.get("id") or "")
            if "/" in mid:
                plat = mid.split("/", 1)[0]
            else:
                plat = str(m.get("owned_by") or "other")
            grouped.setdefault(plat, []).append(mid)
        quotas = {q["agent"]: q for q in self.read_cached_quotas() if q.get("agent")}
        result = []
        for plat, mlist in sorted(grouped.items()):
            q = quotas.get(plat)
            has_q = self.has_available_quota(q)
            result.append({
                "platform": plat,
                "model_count": len(mlist),
                "models": mlist,
                "sample_models": mlist[:5],
                "has_quota": has_q,
                "quota_summary": self._format_quota_brief(q) if q else None,
            })
        return result

    def resolve_model(self, platform_or_model: str, require_quota: bool = False) -> str:
        """Resolve a platform name (e.g. 'workbuddy', 'trae-cn', 'auto') or exact model ID."""
        raw = (platform_or_model or "auto/auto").strip()
        if "/" in raw:
            # Verify if exact model exists, otherwise try prefix match
            models = self.list_models()
            ids = [str(m.get("id", "")) for m in models]
            if raw in ids:
                return raw
            lower = raw.lower()
            for mid in ids:
                if mid.lower() == lower:
                    return mid
            # Maybe alias prefix like trae/xxx -> trae-cn/xxx
            p, rest = raw.split("/", 1)
            mapped = PLATFORM_ALIASES.get(p.lower(), p.lower())
            candidate = f"{mapped}/{rest}"
            for mid in ids:
                if mid.lower() == candidate.lower():
                    return mid
            return raw

        plat = PLATFORM_ALIASES.get(raw.lower(), raw.lower())
        if plat == "auto":
            return "auto/auto"
        if require_quota:
            quotas = {q["agent"]: q for q in self.read_cached_quotas() if q.get("agent")}
            if plat in quotas and self.has_available_quota(quotas[plat]) is False:
                raise ValueError(
                    f"平台 '{platform_or_model}' 当前无可用额度或账号异常（{self._format_quota_brief(quotas[plat])}）。"
                )
        matches = self.list_models(prefix=plat)
        if not matches:
            raise ValueError(
                f"Magpie 网关未找到平台 '{platform_or_model}' 的可用模型，请先运行 list_harnesses 查看。"
            )
        # Prefer models that support tools
        for m in matches:
            params = m.get("supported_parameters") or []
            if "tools" in params:
                return str(m["id"])
        return str(matches[0]["id"])

    def read_cached_quotas(self) -> list[dict[str, Any]]:
        """Read ~/.config/magpie/quotas.json for fast, non-blocking quota overview."""
        qfile = MAGPIE_CONFIG_DIR / "quotas.json"
        if not qfile.exists():
            return []
        try:
            raw = json.loads(qfile.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return raw
            if isinstance(raw, dict):
                # Magpie stores either a list or keyed dict depending on version
                items = []
                for k, v in raw.items():
                    if isinstance(v, dict):
                        entry = dict(v)
                        entry.setdefault("agent", k.split(":", 1)[0] if ":" in k else k)
                        items.append(entry)
                return items
        except Exception:
            pass
        return []

    def fetch_live_accounts(self, timeout: int = 20) -> list[dict[str, Any]]:
        """Run `magpie-cli.exe accounts --json` to get fresh subscription quotas."""
        if not MAGPIE_CLI.exists():
            return self.read_cached_quotas()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        try:
            proc = subprocess.run(
                [str(MAGPIE_CLI), "accounts", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
            )
            text = proc.stdout or ""
            start = text.find("[")
            end = text.rfind("]")
            if start != -1 and end != -1 and end > start:
                return json.loads(text[start : end + 1])
        except Exception:
            pass
        return self.read_cached_quotas()

    def list_detected_harnesses(self) -> list[dict[str, str]]:
        """Run `magpie-cli.exe ls` to list installed harnesses detected by Magpie."""
        if not MAGPIE_CLI.exists():
            return []
        try:
            proc = subprocess.run(
                [str(MAGPIE_CLI), "ls"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            harnesses = []
            for line in (proc.stdout or "").splitlines():
                s = line.strip()
                if not s:
                    continue
                parts = [p.strip() for p in s.split("  ") if p.strip()]
                if parts:
                    harnesses.append({
                        "name": parts[0],
                        "detail": " | ".join(parts[1:]) if len(parts) > 1 else "",
                    })
            return harnesses
        except Exception:
            return []

    @staticmethod
    def _format_quota_brief(acc: dict[str, Any]) -> str:
        if not acc:
            return ""
        if acc.get("error"):
            return f"error: {str(acc['error'])[:80]}"
        if acc.get("balance"):
            return str(acc["balance"])
        wins = acc.get("windows") or []
        parts = []
        for w in wins[:2]:
            name = w.get("name", "")
            disp = w.get("display")
            rem = w.get("remaining")
            if disp:
                parts.append(f"{name}: {disp}")
            elif rem is not None:
                parts.append(f"{name}: 剩余 {rem:.1f}%")
        return "; ".join(parts)

    def chat_completion(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
        timeout: float = 120.0,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if max_tokens:
            payload["max_tokens"] = max_tokens

        url = f"{self.base_url}/v1/chat/completions"
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            r = client.post(
                url,
                headers={"Content-Type": "application/json", "Authorization": "Bearer magpie"},
                json=payload,
            )
            if r.status_code >= 400:
                raise RuntimeError(f"Magpie API error {r.status_code}: {r.text[:500]}")
            return r.json()
