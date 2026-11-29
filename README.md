# SwitchHub — 跨 Harness 子代理派发中控（Computer Use + CLI + Magpie）· QBOT 操控 · Steam/Epic 喜加一

本项目已升级为 **SwitchHub 2.1**（每日签到已迁移至 Magpie 统一管理，SwitchHub 专注跨平台子代理编排、QBOT 远程控制与游戏喜加一）：

1. **三模跨 Harness 子代理派发（内置风控防护）**：
   - **🖥️ Windows 原生 Computer Use（`gui:<app>`，无 CLI 桌面端首选，零反代风控）**：直接操控已安装的官方桌面端（`gui:workbuddy`、`gui:workbuddy-ai`、`gui:qoder`、`gui:qoder-cn`、`gui:trae`、`gui:trae-cn`、`gui:trae-solo-cn`、`gui:codearts`、`gui:codebuddy-cn`、`gui:deepseek-harness`、`gui:minimax-code`、`gui:kimi`、`gui:zcode`、`gui:cherry-studio`），使用 `mss` + `win32gui` + 视觉模型驱动真实官方客户端，不窃取/反代 Token，既防风控又保留各平台原生 Harness 能力。
   - **💻 原生 CLI Harness（`cli:<name>`）**：直接调用本机 `cli:agy`、`cli:codex`、`cli:claude`、`cli:gemini`、`cli:opencode` 等原生 CLI。
   - **🌐 Magpie API 路由 + `RiskGuard` 防护**：对接 `openrouter`、`deepseek`、`nvidia`、`auto/*` 等，内置单平台并发锁、步骤拟人抖动与 `401/403/429` 自动熔断器。
2. **多种交互入口**：
   - **HTTP 守护进程 + Web 控制台**：`http://127.0.0.1:18765/`
   - **PyQt6 桌面端**：运行 `python gui.py`（或打包后的 `gui.exe`，内置托盘与守护进程）
   - **Stdio MCP Server**：`python switchctl.py mcp`
   - **QBOT（AstrBot + NapCat）远程操控**：插件源码位于 `qbot_plugin/astrbot_plugin_switch_hub`，可复制到 `<AstrBot>/data/plugins/astrbot_plugin_switch_hub`。
3. **Steam & Epic 免费游戏检测与领取**：检测 Epic 官方限免与 Steam 100% Off 喜加一，使用持久化 Edge 浏览器配置（`data/browser_profile`）领取（遇登录或人机验证自动暂停并弹出可见窗口，绝不绕过验证码）。

---

## 📦 安装依赖

```powershell
pip install -r requirements.txt
```

---

## 🚀 常用命令

### 启动守护服务 / 桌面端
```powershell
# 启动 HTTP 控制守护服务与 Web UI (http://127.0.0.1:18765)
python switchctl.py serve

# 或启动 PyQt6 桌面端（内置守护服务与系统托盘）
python gui.py
```
也可直接双击 `start_hub.bat`。

### 命令行快捷测试
```powershell
# 查看所有桌面端 (gui:*)、CLI (cli:*) 与 Magpie 平台
python switchctl.py harnesses

# 查看 Magpie 订阅额度（加 --live 实时刷新）
python switchctl.py quotas

# 通过 Computer Use 派发到官方桌面端（零反代风控）
python switchctl.py run gui:workbuddy "分析当前目录并给出架构摘要" --workdir .

# 查询与领取 Steam & Epic 免费游戏
python switchctl.py games
python switchctl.py claim --store all
```

### QBOT（QQ 机器人）指令
- `/hub help` — 帮助菜单
- `/hub status` — 查看中控、Magpie 网关/额度与风控熔断状态
- `/hub agents` — 列出所有 `gui:*`、`cli:*` 与 Magpie 平台
- `/hub run gui:workbuddy 分析项目结构` — 通过 Computer Use 派发桌面端任务并自动回报
- `/hub tasks` / `/hub task <ID>` / `/hub cancel <ID>` — 任务查询与取消
- `/hub games` / `/hub claim [all|steam|epic]` — 查询与领取 Steam & Epic 免费游戏

---

## 🔌 HTTP API 概览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/` | Web 控制台页面 |
| `GET` | `/health` | 中控、Magpie 网关、运行任务数与风控状态 |
| `GET` | `/api/harnesses` | 列出 `gui:*`、`cli:*` 与 Magpie 平台 |
| `GET` | `/api/quotas?live=0\|1` | 读取缓存或实时刷新平台额度 |
| `POST` | `/api/tasks` | 提交单个子代理任务（支持 `wait: true`） |
| `POST` | `/api/tasks/batch` | 批量并行提交子代理任务 |
| `GET` | `/api/tasks?limit=20&status=...` | 查询任务列表 |
| `GET` | `/api/tasks/{task_id}` | 查询单个任务详情 |
| `POST` | `/api/tasks/{task_id}/cancel` | 取消任务 |
| `GET` | `/api/games` | 检测 Steam & Epic 限免游戏 |
| `POST` | `/api/games/claim` | 触发免费游戏领取流程 |

---

## ⚙️ 环境变量

- `SWITCH_HUB_HOST`：监听地址，默认 `127.0.0.1`
- `SWITCH_HUB_PORT`：监听端口，默认 `18765`
- `SWITCH_HUB_TOKEN`：HTTP Bearer 鉴权密钥（**必填**，未配置时 API 默认 Fail-Closed 返回 401；支持 `.env` 自动加载，`start_hub.bat` 未设置时会自动生成临时密钥）
- `SWITCH_ALLOWED_HOSTS`：额外允许访问的 Host / Origin 白名单（逗号分隔，如 Windows Sandbox NAT IP）
- `SWITCH_CU_VISION_MODEL`：Computer Use 默认视觉模型
- `SWITCH_SAVE_CU_SCREENSHOTS`：是否将 Computer Use 截图落盘（`1`/`true` 开启，默认关闭以保护隐私）
- `SWITCH_SUBAGENT_TIMEOUT` / `SWITCH_SUBAGENT_MAX_STEPS` / `SWITCH_MAX_CONCURRENCY`：默认超时（600s）、最大步数（16）与并发数（4）
- `MAGPIE_CLI` / `MAGPIE_CONFIG_DIR` / `MAGPIE_GATEWAY_URL`：Magpie CLI 与网关路径覆盖

---

## 🧪 运行测试

```powershell
pytest -q tests
```
