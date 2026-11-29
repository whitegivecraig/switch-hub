---
name: switch-hub
description: Dispatch subagents across external AI harness platforms via Windows Computer Use (`gui:workbuddy`, `gui:qoder-cn`, `gui:trae-cn`, etc. — zero reverse-proxy ban risk), native CLIs (`cli:agy`), or Magpie API (`openrouter`, `deepseek`, `auto/*`), and detect/claim Steam & Epic free games.
---

# SwitchHub — Cross-Harness Subagent & Free Games Orchestrator

Use SwitchHub when you want to delegate subagent work to **other AI harness platforms** safely, run parallel multi-platform subagents, or check/claim Steam & Epic free games. (Note: daily check-ins are handled by Magpie directly.)

## Dispatch Strategy (Anti-Risk-Control & Cross-Harness Rules)

**CRITICAL — Dispatch Efficiency, Cost & Cross-Harness Rules**:
- **No Self-Loop / Same-Ecosystem Dispatch**: When running inside **Antigravity (AGY)**, **NEVER** dispatch tasks via `switch-hub` to `auto/gemini-*`, `agy-cli/*`, `gemini/*`, or your own current model. Use AGY's native `invoke_subagent` or `/swarm` for same-ecosystem subagents.
- **Prioritize External Harnesses Over APIs**: Always prefer **external GUI harnesses (`gui:*`)** and **external CLIs (`cli:codex`, `cli:claude`, `cli:opencode`)** first—they use native app capabilities with no NIM rate limits. Use **free API models (`nvidia/*`)** only as secondary overflow/supplement (and keep NIM concurrency low due to strict rate limits). Do **NOT** dispatch to paid APIs like `deepseek/*` or paid `openrouter/*` models unless the user explicitly asks for them.
- **Use `wait: true` (Zero Polling Cost)**: Always pass `wait: true` (with `timeout: 300`–`600`) on `dispatch_subagent` / `dispatch_parallel` so the tool blocks until completion and wakes you once with the final result—avoid `wait: false` + periodic 45s/60s polling loops that burn main-agent tokens.
- **Parallelize Independent Work (`dispatch_parallel`)**: When a job spans multiple files or modules, split it into parallel tasks across distinct harnesses/free models (e.g. one `gui:*` desktop app + `cli:*` + `nvidia/*` free models; note multiple `gui:*` share `_GUI_LOCK` and run sequentially).
- **Explicit Task Prompts**: Always specify exact target files/scope, concrete requirements, expected output format/done criteria, and `workdir`.

1. **GUI-Only Desktop Harnesses (`gui:<app>`, Recommended for External Subscription Apps)**:
   - Drives the **real official desktop app** via native Windows Computer Use (`mss` + `win32gui` + Vision controller).
   - Zero reverse-proxy token risk and unlocks each external app's native harness!
   - Examples: `gui:workbuddy`, `gui:workbuddy-ai`, `gui:qoder`, `gui:qoder-cn`, `gui:trae`, `gui:trae-cn`, `gui:trae-solo-cn`, `gui:codearts`, `gui:codebuddy-cn`, `gui:minimax-code`, `gui:kimi`, `gui:zcode`.
2. **External CLI Harnesses (`cli:<name>`)**:
   - `cli:codex`, `cli:claude`, `cli:opencode` (use `cli:agy` only from non-AGY callers).
3. **External Official API Platforms (`nvidia/*`, `deepseek/*`, `openrouter/*`)**:
   - Protected by `RiskGuard` (per-platform concurrency limits, step jitter, and 401/403/429 circuit breaker). Prefer `nvidia/*` (free), `deepseek/*`, or `openrouter/*` for high-concurrency `dispatch_parallel`. Avoid `auto/auto` when it could route back to `agy-cli`.

## Available MCP Tools (`switch-hub`)

- `list_harnesses` — List installed GUI desktop harnesses, native CLIs, Magpie platforms, and risk guard status.
- `get_quotas` — Check remaining credits across Magpie accounts.
- `dispatch_subagent` — Dispatch a task to `gui:<app>`, `cli:<name>`, or Magpie `<platform/model>`.
- `dispatch_parallel` — Fan out multiple tasks in parallel across different platforms.
- `get_task_status` / `list_tasks` / `cancel_task` — Manage async tasks (shared live with QBOT).
- `check_free_games` / `claim_free_games` — Detect Steam (100% off) & Epic free games and claim via persistent Edge profile (never bypasses CAPTCHAs; pauses cleanly if login/CAPTCHA appears).
