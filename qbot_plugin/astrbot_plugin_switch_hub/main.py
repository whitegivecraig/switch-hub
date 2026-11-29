# -*- coding: utf-8 -*-
"""AstrBot Plugin: SwitchHub Control Plane for QBOT."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star


HELP_TEXT = """🤖 SwitchHub 中控指令列表：
• /hub status — 查看中控、Magpie 网关/额度与风控熔断状态
• /hub agents — 列出桌面端(Computer Use)、CLI 与 Magpie 可派发平台
• /hub run <目标> <任务> — 派发子代理（例：/hub run gui:workbuddy 分析项目结构 或 /hub run openrouter 总结代码）
• /hub tasks — 查看最近子代理任务
• /hub task <任务ID> — 查看指定任务详细结果
• /hub cancel <任务ID> — 取消运行中的任务
• /hub games — 查询 Steam & Epic 当前限免游戏
• /hub claim [all|steam|epic] — 领取 Steam/Epic 免费游戏（遇登录/验证码将在桌面 Edge 暂停等待确认）"""


class SwitchHubPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.config = config or {}

    @property
    def hub_url(self) -> str:
        return str(self.config.get("hub_url", "http://127.0.0.1:18765")).rstrip("/")

    @property
    def default_workdir(self) -> str:
        return str(self.config.get("default_workdir", "") or "").strip()

    def _headers(self) -> dict[str, str]:
        token = str(self.config.get("hub_token", "") or "").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _is_allowed(self, event: AstrMessageEvent) -> bool:
        raw = str(self.config.get("admin_qqs", "") or "").strip()
        if not raw:
            return True
        allowed = {x.strip() for x in raw.replace("，", ",").split(",") if x.strip()}
        return str(event.get_sender_id()) in allowed

    async def _req(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        url = f"{self.hub_url}{path}"
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.request(method, url, json=payload, headers=self._headers()) as resp:
                text = await resp.text()
                try:
                    return json.loads(text)
                except Exception:
                    return {"ok": False, "error": f"HTTP {resp.status}: {text[:300]}"}

    @filter.command("hub")
    async def hub_cmd(self, event: AstrMessageEvent):
        """SwitchHub 统一指令入口：/hub <subcmd> [args...]"""
        msg = (event.message_str or "").strip()
        parts = msg.split(maxsplit=2)
        # parts[0] is 'hub' or '/hub'
        sub = parts[1].lower() if len(parts) >= 2 else "help"
        rest = parts[2].strip() if len(parts) >= 3 else ""

        if sub in ("help", "h", "?"):
            yield event.plain_result(HELP_TEXT)
            return

        if not self._is_allowed(event):
            yield event.plain_result("⛔ 当前 QQ 号不在 SwitchHub 管理员白名单内。")
            return

        try:
            if sub == "status":
                h = await self._req("GET", "/health", timeout=10)
                q = await self._req("GET", "/api/quotas?live=0", timeout=15)
                mg = h.get("magpie") or {}
                lines = [
                    "📊 SwitchHub 运行状态",
                    f"• 中控服务: {'✅ 在线' if h.get('ok') else '❌ 异常'} ({self.hub_url})",
                    f"• Magpie 网关: {'✅ 在线' if mg.get('ok') else '❌ 离线'} ({mg.get('base_url', '-')}, 模型数: {mg.get('model_count', 0)})",
                    f"• 运行中子代理: {h.get('running_tasks', 0)}",
                ]
                accs = q.get("accounts") or []
                if accs:
                    lines.append("\n💳 平台缓存额度概览:")
                    for a in accs[:10]:
                        agent = a.get("agent", "?")
                        user = a.get("user") or a.get("alias") or ""
                        bal = a.get("balance")
                        if bal:
                            lines.append(f"  • {agent} ({user}): {bal}")
                        elif a.get("windows"):
                            w0 = a["windows"][0]
                            disp = w0.get("display") or f"剩余 {w0.get('remaining', 0):.1f}%"
                            lines.append(f"  • {agent} ({user}): {w0.get('name', '')} {disp}")
                yield event.plain_result("\n".join(lines))
                return

            if sub == "agents":
                res = await self._req("GET", "/api/harnesses", timeout=15)
                guis = res.get("gui_harnesses") or []
                clis = res.get("cli_harnesses") or []
                plats = res.get("magpie_platforms") or []
                lines = ["🖥️ 桌面端 Harness (Computer Use · 零反代风控):"]
                for g in guis:
                    if g.get("available"):
                        mark = "🟢运行中" if g.get("running") else "✅已安装"
                        lines.append(f"  • {g['target']} [{mark}] — {g['description']}")
                lines.append("\n💻 本地原生 CLI Harness:")
                for c in clis:
                    mark = "✅" if c.get("available") else "⚪"
                    lines.append(f"  {mark} cli:{c['name']} — {c['description']}")
                lines.append("\n🌐 Magpie API 平台:")
                for p in plats:
                    q_str = f" | {p['quota_summary']}" if p.get("quota_summary") else ""
                    lines.append(f"  • {p['platform']} ({p['model_count']} 模型){q_str}")
                yield event.plain_result("\n".join(lines))
                return

            if sub == "run":
                run_parts = rest.split(maxsplit=1)
                if len(run_parts) < 2:
                    yield event.plain_result(
                        "用法：/hub run <目标> <任务描述>\n"
                        "• 桌面端无风控派发：/hub run gui:workbuddy 帮我总结当前目录代码\n"
                        "• API/CLI 派发：/hub run cli:agy 分析项目结构"
                    )
                    return
                target, prompt = run_parts[0], run_parts[1]
                allow_write = bool(self.config.get("allow_write_from_qq", False))
                backend = "gui" if target.startswith("gui:") else "cli" if target.startswith("cli:") else "magpie"
                res = await self._req(
                    "POST",
                    "/api/tasks",
                    payload={
                        "target": target,
                        "backend": backend,
                        "prompt": prompt,
                        "workdir": self.default_workdir,
                        "mode": "agent",
                        "allow_write": allow_write,
                        "allow_exec": False,
                        "wait": False,
                        "source": f"qbot:{event.get_sender_id()}",
                    },
                    timeout=20,
                )
                if not res.get("ok"):
                    yield event.plain_result(f"❌ 派发失败：{res.get('error')}")
                    return
                task = res.get("task") or {}
                tid = task.get("id", "?")
                yield event.plain_result(f"🚀 已派发子代理任务 `{tid}` -> `{target}`，正在后台执行，完成后自动回报...")

                # Poll asynchronously up to 4 minutes and return result
                for _ in range(80):
                    await asyncio.sleep(3)
                    st = await self._req("GET", f"/api/tasks/{tid}", timeout=10)
                    t = st.get("task") or {}
                    status = t.get("status")
                    if status in ("completed", "failed", "cancelled", "interrupted"):
                        out = ((t.get("result") or {}).get("output") or t.get("error") or "(无输出)").strip()
                        if len(out) > 1600:
                            out = out[:1600] + "\n...(输出过长已截断)"
                        icon = "✅" if status == "completed" else "❌"
                        yield event.plain_result(f"{icon} 任务 `{tid}` ({target}) 已{status}:\n\n{out}")
                        return
                yield event.plain_result(f"⏳ 任务 `{tid}` 仍在运行中，可稍后发送 `/hub task {tid}` 查看结果。")
                return

            if sub == "tasks":
                res = await self._req("GET", "/api/tasks?limit=10", timeout=10)
                tasks = res.get("tasks") or []
                if not tasks:
                    yield event.plain_result("📋 暂无子代理任务记录。")
                    return
                lines = ["📋 最近子代理任务:"]
                for t in tasks:
                    lines.append(
                        f"• `{t['id']}` [{t['status']}] {t['target']} — {str(t.get('prompt', ''))[:36]}"
                    )
                yield event.plain_result("\n".join(lines))
                return

            if sub == "task":
                if not rest:
                    yield event.plain_result("用法：/hub task <任务ID>")
                    return
                res = await self._req("GET", f"/api/tasks/{rest}", timeout=10)
                if not res.get("ok"):
                    yield event.plain_result(f"❌ 查询失败：{res.get('error')}")
                    return
                t = res.get("task") or {}
                out = ((t.get("result") or {}).get("output") or t.get("error") or t.get("progress") or "").strip()
                if len(out) > 1600:
                    out = out[:1600] + "\n...(已截断)"
                yield event.plain_result(
                    f"📌 任务 `{t['id']}`\n状态: {t['status']} | 目标: {t['target']}\n进度: {t.get('progress')}\n\n{out}"
                )
                return

            if sub == "cancel":
                if not rest:
                    yield event.plain_result("用法：/hub cancel <任务ID>")
                    return
                res = await self._req("POST", f"/api/tasks/{rest}/cancel", timeout=10)
                yield event.plain_result(f"{'🛑 已发送取消信号' if res.get('ok') else '⚠️ 无法取消（可能已结束）'}: `{rest}`")
                return

            if sub == "games":
                yield event.plain_result("🔍 正在查询 Steam & Epic 最新限时免费游戏...")
                res = await self._req("GET", "/api/games", timeout=30)
                yield event.plain_result(res.get("report") or f"❌ 查询失败: {res}")
                return

            if sub == "claim":
                store = rest.lower() if rest.lower() in ("all", "steam", "epic") else "all"
                yield event.plain_result(f"🎮 正在启动 {store.upper()} 免费游戏领取流程...")
                res = await self._req(
                    "POST",
                    "/api/games/claim",
                    payload={"store": store, "open_browser": True},
                    timeout=180,
                )
                outcomes = res.get("outcomes") or []
                lines = [f"🎮 {store.upper()} 免费游戏领取反馈 (模式: {res.get('mode', '-')})"]
                if res.get("message"):
                    lines.append(res["message"])
                for o in outcomes:
                    lines.append(
                        f"• [{o.get('store', '').upper()}] {o.get('title')}: {o.get('status')} — {o.get('message', o.get('url', ''))}"
                    )
                yield event.plain_result("\n".join(lines))
                return

            yield event.plain_result(f"❓ 未知子指令 `{sub}`。\n\n{HELP_TEXT}")
        except aiohttp.ClientConnectorError:
            yield event.plain_result(
                f"❌ 无法连接到 SwitchHub 守护服务 ({self.hub_url})。\n请先在电脑上运行 `start_hub.bat` 或 `python switchctl.py serve` 启动中控服务。"
            )
        except Exception as exc:
            logger.exception("SwitchHub plugin error")
            yield event.plain_result(f"❌ SwitchHub 指令执行异常: {exc}")
