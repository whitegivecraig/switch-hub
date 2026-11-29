# -*- coding: utf-8 -*-
import pytest

from switch_hub.risk_guard import RiskGuard


def test_platform_of_and_risk_level():
    assert RiskGuard.platform_of("gui:workbuddy") == "gui"
    assert RiskGuard.platform_of("cli:agy") == "cli"
    assert RiskGuard.platform_of("OpenRouter/gpt-4o") == "openrouter"
    assert RiskGuard.platform_of("") == "auto"

    assert RiskGuard.risk_level("gui") == "low"
    assert RiskGuard.risk_level("cli") == "low"
    assert RiskGuard.risk_level("openrouter") == "low"
    assert RiskGuard.risk_level("qoder") == "high"
    assert RiskGuard.risk_level("workbuddy") == "medium"


def test_circuit_breaker_and_acquire():
    rg = RiskGuard()
    assert rg.check_circuit("qoder") is None

    rg.record_error("qoder", "HTTP 403 Forbidden: sign-in has expired")
    msg = rg.check_circuit("qoder")
    assert msg is not None
    assert "gui:qoder" in msg

    status = rg.status()
    assert "qoder" in status["tripped_platforms"]
    assert status["tripped_platforms"]["qoder"]["remaining_sec"] > 0

    with pytest.raises(RuntimeError, match="风控熔断"):
        rg.acquire("qoder")


def test_acquire_and_release_low_risk():
    rg = RiskGuard()
    sem = rg.acquire("openrouter")
    sem.release()


def test_circuit_breaker_ignores_non_http_numbers():
    rg = RiskGuard()
    rg.record_error("nvidia", "Request timed out after 429ms on port 4019")
    assert rg.check_circuit("nvidia") is None

    rg.record_error("nvidia", "Magpie API error 429: too many requests")
    assert rg.check_circuit("nvidia") is not None
