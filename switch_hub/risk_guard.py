# -*- coding: utf-8 -*-
"""Per-platform rate guard, concurrency limiter, and circuit breaker for SwitchHub."""

from __future__ import annotations

import random
import re
import threading
import time
from typing import Any

# Official API key / local CLI platforms that safely support parallel concurrency
LOW_RISK_PLATFORMS = {"openrouter", "deepseek", "nvidia", "auto", "cli"}

# High-risk international subscription reverse-proxy platforms (advise GUI/Computer Use instead)
HIGH_RISK_PLATFORMS = {"qoder", "trae-global", "workbuddy-ai", "gemini", "agy-cli", "cline"}


class RiskGuard:
    """Protects subscription accounts from burst traffic, concurrent hits, and 401/403/429 storms."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.Semaphore] = {}
        self._last_call: dict[str, float] = {}
        self._tripped_until: dict[str, tuple[float, str]] = {}

    @staticmethod
    def platform_of(target: str) -> str:
        t = (target or "auto").strip().lower()
        if t.startswith("gui:"):
            return "gui"
        if t.startswith("cli:"):
            return "cli"
        return t.split("/", 1)[0]

    @staticmethod
    def risk_level(platform: str) -> str:
        p = platform.lower()
        if p in ("gui", "cli") or p in LOW_RISK_PLATFORMS:
            return "low"
        if p in HIGH_RISK_PLATFORMS:
            return "high"
        return "medium"

    def _get_sem(self, platform: str) -> threading.Semaphore:
        with self._lock:
            if platform not in self._semaphores:
                limit = 3 if platform in LOW_RISK_PLATFORMS else 1
                self._semaphores[platform] = threading.Semaphore(limit)
            return self._semaphores[platform]

    def check_circuit(self, platform: str) -> str | None:
        """Return reason if platform is currently tripped in cooldown, else None."""
        with self._lock:
            info = self._tripped_until.get(platform)
            if not info:
                return None
            until, reason = info
            if time.time() < until:
                rem = int(until - time.time())
                return f"平台 '{platform}' 已触发风控熔断（剩余 {rem}s）：{reason}。建议改用 `gui:{platform}` (Computer Use) 或等待冷却。"
            self._tripped_until.pop(platform, None)
            return None

    def trip(self, platform: str, reason: str, cooldown_sec: int = 900) -> None:
        with self._lock:
            self._tripped_until[platform] = (time.time() + cooldown_sec, reason[:200])

    def record_error(self, platform: str, error_text: str) -> None:
        """Inspect error text; trip circuit breaker on HTTP 401/403/429 or explicit risk-control messages."""
        low = (error_text or "").lower()
        status_match = re.search(
            r"(?:http(?:\s+api)?(?:\s+error)?|status(?:\s+code)?|error|code)[:\s]+(401|403|429)\b"
            r"|\b(401|403|429)\s+(?:unauthorized|forbidden|too many requests|rate limit)",
            low,
        )
        explicit_phrases = (
            "rate limit",
            "too many requests",
            "exceed quota",
            "sign-in has expired",
            "captcha",
            "risk control",
            "account restricted",
        )
        if status_match or any(p in low for p in explicit_phrases):
            code = status_match.group(1) or status_match.group(2) if status_match else ""
            cooldown = 1800 if (code in ("401", "403") or "expired" in low) else 300
            self.trip(platform, error_text[:160], cooldown_sec=cooldown)

    def acquire(
        self,
        platform: str,
        timeout: float = 120.0,
        cancel_event: threading.Event | None = None,
    ) -> threading.Semaphore:
        err = self.check_circuit(platform)
        if err:
            raise RuntimeError(err)
        sem = self._get_sem(platform)
        deadline = time.time() + max(0.5, float(timeout))
        while True:
            if cancel_event and cancel_event.is_set():
                raise RuntimeError(f"任务已取消（等待平台 '{platform}' 并发槽位）")
            if sem.acquire(timeout=0.5):
                return sem
            if time.time() >= deadline:
                raise TimeoutError(f"等待平台 '{platform}' 并发槽位超时（>{int(timeout)}s）")

    def throttle_step(self, platform: str) -> None:
        """Apply human-like jitter between multi-step tool calls on subscription platforms."""
        level = self.risk_level(platform)
        if level == "low":
            return
        min_gap = 2.5 if level == "high" else 1.5
        jitter = random.uniform(0.4, 1.4)
        with self._lock:
            last = self._last_call.get(platform, 0.0)
            wait = (last + min_gap + jitter) - time.time()
            self._last_call[platform] = max(time.time(), last + min_gap + jitter)
        if wait > 0:
            time.sleep(wait)

    def status(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            tripped = {
                p: {"remaining_sec": max(0, int(until - now)), "reason": reason}
                for p, (until, reason) in self._tripped_until.items()
                if until > now
            }
        return {"tripped_platforms": tripped}


RISK_GUARD = RiskGuard()
