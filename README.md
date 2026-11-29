# SwitchHub — 跨 Harness 子代理派发中控（Computer Use + CLI + Magpie）· QBOT 操控 · Steam/Epic 喜加一

本项目为 **SwitchHub 2.1**：

1. **三模跨 Harness 子代理派发（内置风控防护）**：
   - **🖥️ Windows 原生 Computer Use（`gui:<app>`，无 CLI 桌面端首选，零反代风控）**：直接操控已安装的官方桌面端（`gui:workbuddy`、`gui:workbuddy-ai`、`gui:qoder`、`gui:qoder-cn`、`gui:trae`、`gui:trae-cn`、`gui:trae-solo-cn`、`gui:codearts`、`gui:codebuddy-cn`、`gui:deepseek-harness`、`gui:minimax-code`、`gui:kimi`、`gui:zcode`、`gui:cherry-studio`），使用 `mss` + `win32gui` + 视觉模型驱动真实官方客户端，不窃取/反代 Token，既防风控又保留各平台原生 Harness 能力。
   - **💻 原生 CLI Harness（`cli:<name>`）**：直接调用本机 `cli:agy`、`cli:codex`、`cli:claude`、`cli:gemini`、`cli:opencode` 等原生 CLI。
   - **🌐 Magpie API 路由 + `RiskGuard` 防护**：对接 `openrouter`、`deepseek`、`nvidia`、`auto/*` 等，内置单平台并发锁、步骤拟人抖动与 `401/403/429` 自动熔断器。
2. **多种交互入口**：
   - **HTTP 守护进程 + Web 控制台**：`http://127.0.0.1:18765/`
   - **PyQt6 桌面端**：运行 `python gui.py`（或打包后的 `gui.exe`，内置托盘与守护进程）
   - **Stdio MCP Server**：`python switchctl.py mcp`
   - **QBOT（AstrBot + NapCat）远程操控**：插件位于 `qbot_plugin/astrbot_plugin_switch_hub`
3. **Steam & Epic 免费游戏检测与领取**：检测 Epic 官方限免与 Steam 100% Off 喜加一，使用持久化 Edge 浏览器配置（`data/browser_profile`）领取（遇登录或人机验证自动暂停并弹出可见窗口，绝不绕过验证码）。

---

## 📋 环境前置要求

- **操作系统**：Windows 10 / 11（Computer Use 与桌面端 GUI 控制依赖 `pywin32` / `win32gui`）
- **Python**：3.10 及以上（推荐 **Python 3.12**）
- **Magpie 网关**（用于 `auto/*`、API 模型路由与 Computer Use 视觉模型调用）：需预先安装并启动 `magpie-cli` 网关服务（默认监听 `http://127.0.0.1:3425`，配置位于 `~/.config/magpie/`）
- **可选浏览器自动化**：若使用 Steam / Epic 自动点击领取流程，需安装 `playwright` 及 Edge 支持（未安装时会自动回退为打开持久化 Edge 窗口手动确认）

---

## 📦 安装步骤

### 1. 克隆仓库并安装依赖

```powershell
git clone https://github.com/whitegivecraig/switch-hub.git
cd switch-hub

# 建议使用虚拟环境（可选）
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 安装核心依赖
pip install -r requirements.txt
```

如需启用 Steam / Epic Playwright 自动点击领取流程（可选）：

```powershell
pip install playwright>=1.45.0
```

### 2. 配置环境变量（`.env`）

复制模板并设置鉴权密钥（**必填**，SwitchHub 默认 Fail-Closed，未配置 `SWITCH_HUB_TOKEN` 时所有 HTTP API 返回 `401`）：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`（`config.py` 启动时会自动读取 `.env`，已存在的系统环境变量优先级更高）：

```ini
SWITCH_HUB_HOST=127.0.0.1
SWITCH_HUB_PORT=18765
# 建议使用强随机字符串，例如在 PowerShell 执行:
# python -c "import secrets; print(secrets.token_urlsafe(24))"
SWITCH_HUB_TOKEN=your_strong_random_token_here

# 若需从局域网或 Windows Sandbox NAT 访问，填写额外允许的 Host/Origin（逗号分隔）
SWITCH_ALLOWED_HOSTS=
# 宿主机到沙盒的 workdir 路径自动映射（分号分隔，如 d:\switch=C:\switch;D:\=C:\host_d）
SWITCH_WORKDIR_MAP=

# Computer Use 默认视觉模型与截图策略
SWITCH_CU_VISION_MODEL=
SWITCH_CU_MAX_SCREENSHOTS=50
SWITCH_SAVE_CU_SCREENSHOTS=0

# 子代理默认超时、步数与并发上限
SWITCH_SUBAGENT_TIMEOUT=600
SWITCH_SUBAGENT_MAX_STEPS=16
SWITCH_MAX_CONCURRENCY=4

# 若 magpie-cli 不在默认 PATH 或 ../magpie/ 下，可显式指定路径
MAGPIE_CLI=
MAGPIE_CONFIG_DIR=
MAGPIE_GATEWAY_URL=
```

---

## 🚀 部署与运行方式

### 方式 A：HTTP 守护进程 + Web 控制台

```powershell
# 前台启动守护进程 (http://127.0.0.1:18765)
python switchctl.py serve
```

或直接双击 [`start_hub.bat`](start_hub.bat)：
- 若环境与 `.env` 中均未设置 `SWITCH_HUB_TOKEN`，`start_hub.bat` 会自动生成临时随机 Token 并打印到控制台，打开 Web 控制台时在鉴权弹窗中输入该 Token 即可使用。

### 方式 B：PyQt6 桌面端（推荐日常使用）

```powershell
python gui.py
```

- 内置 HTTP 控制守护进程与系统托盘图标；若端口 `18765` 已有外部服务在运行，会自动以观察/控制模式连接现有实例。
- 如需打包为单文件可执行程序 `gui.exe`，可使用 PyInstaller：
  ```powershell
  pip install pyinstaller
  pyinstaller --noconsole --onefile --icon data/switchhub.ico --add-data "switch_hub/web_ui.html;switch_hub" gui.py
  ```

### 方式 C：作为 Stdio MCP Server 接入 AI 客户端

适用于 Antigravity、Claude Code、Codex、Cursor 等支持 MCP 的客户端。在客户端的 MCP 配置中添加（确保 `SWITCH_HUB_TOKEN` 与运行中的守护进程一致）：

```json
{
  "mcpServers": {
    "switch-hub": {
      "command": "python",
      "args": ["D:/switch/switchctl.py", "mcp"],
      "env": {
        "SWITCH_HUB_TOKEN": "your_strong_random_token_here"
      }
    }
  }
}
```

- 当守护进程已启动时，MCP 工具会代理请求到 `http://127.0.0.1:18765`（与 Web UI、QBOT 共享任务队列）；若守护进程未启动，会自动回退到本地 `TaskManager` 执行。

### 方式 D：部署 QBOT（AstrBot）远程控制插件

1. 将插件目录复制到 AstrBot 插件目录：
   ```powershell
   Copy-Item -Recurse .\qbot_plugin\astrbot_plugin_switch_hub "<AstrBot目录>\data\plugins\astrbot_plugin_switch_hub"
   ```
2. 在 AstrBot 后台启用 `astrbot_plugin_switch_hub` 并配置以下参数：
   - `hub_url`：默认 `http://127.0.0.1:18765`
   - `hub_token`：**必须**与 SwitchHub 的 `SWITCH_HUB_TOKEN` 一致
   - `admin_qqs`：允许执行 `/hub` 指令的管理员 QQ 号（逗号分隔，强烈建议填写）
   - `default_workdir`：默认子代理工作目录
   - `allow_write_from_qq`：是否允许 QQ 派发的子代理写入文件（默认 `false`）
3. 重载 AstrBot 插件后即可在 QQ 中使用 `/hub help` 测试。

### 方式 E：Windows Sandbox 隔离部署（可选）

如需在 Windows Sandbox 中隔离运行桌面端 Computer Use：
- 复制 [`sandbox/switch_sandbox.wsb.example`](sandbox/switch_sandbox.wsb.example) 为 `sandbox/switch_sandbox.wsb`，将 `<YourUser>` 等路径替换为本机实际路径即可双击启动。
- 启动后 [`sandbox/sandbox_boot.cmd`](sandbox/sandbox_boot.cmd) 会自动映射宿主机应用目录、生成随机 `SWITCH_HUB_TOKEN`、将沙盒 NAT IP 写入 `SWITCH_ALLOWED_HOSTS`、放行 `18765` 端口并启动 SwitchHub GUI（支持按需激活与单独唤起桌面端登录）。
- 宿主机可通过沙盒内生成的 `data/sandbox_info.json` 获取沙盒 IP 与临时 Token 进行远程调用；若挂载了额外工作目录（如 `D:\` -> `C:\host_d`），`SWITCH_WORKDIR_MAP` 会自动将宿主机路径转为沙盒路径。

---

## 💻 常用命令行测试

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

### QBOT（QQ 机器人）指令速查
- `/hub help` — 帮助菜单
- `/hub status` — 查看中控、Magpie 网关/额度与风控熔断状态
- `/hub agents` — 列出所有 `gui:*`、`cli:*` 与 Magpie 平台
- `/hub run gui:workbuddy 分析项目结构` — 通过 Computer Use 派发桌面端任务并自动回报
- `/hub tasks` / `/hub task <ID>` / `/hub cancel <ID>` — 任务查询与取消
- `/hub games` / `/hub claim [all|steam|epic]` — 查询与领取 Steam & Epic 免费游戏

---

## 🔌 HTTP API 概览

所有 API（除 `GET /` 页面外）均需携带 `Authorization: Bearer <SWITCH_HUB_TOKEN>`（或 `X-Hub-Token`）请求头：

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
| `GET` | `/api/screenshots/{filename}` | 获取 Computer Use 截图（需开启 `SWITCH_SAVE_CU_SCREENSHOTS=1`） |
| `GET` | `/api/games` | 检测 Steam & Epic 限免游戏 |
| `POST` | `/api/games/claim` | 触发免费游戏领取流程 |

---

## 🧪 运行测试

```powershell
pytest -v
```

---

## ❓ 常见问题排查

- **Web 控制台 / API 全部返回 `401 Unauthorized`**：请确认 `.env` 或系统环境变量中已配置 `SWITCH_HUB_TOKEN`（直接双击 `start_hub.bat` 会自动生成并打印临时 Token），并在浏览器弹窗中输入一致的密钥。
- **从局域网或沙盒访问返回 `403 Forbidden host`**：服务默认仅允许 `127.0.0.1` / `localhost` / `::1`，请将来源 IP 或域名添加到 `SWITCH_ALLOWED_HOSTS`。
- **Computer Use 提示找不到桌面端应用**：可在 `gui:<app>` 目标中确认应用是否安装于 `%LOCALAPPDATA%\Programs\` 下对应目录，或先运行 `python switchctl.py harnesses` 检查可用性。
