# -*- coding: utf-8 -*-
"""SwitchHub Desktop GUI (PyQt6) with embedded HTTP Control Daemon."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import uvicorn
from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .computer_use import detect_desktop_harnesses, launch_desktop_harness, set_harness_enabled
from .config import DATA_DIR, HUB_BASE_URL, HUB_HOST, HUB_PORT, HUB_TOKEN, SWITCH_DIR, ensure_data_dirs
from .daemon import _magpie, _tasks, app as daemon_app
from .game_freestuff import check_all_free_games, claim_free_games, format_games_report
from .harness_adapters import detect_cli_harnesses
from .risk_guard import RISK_GUARD


DARK_QSS = """
QMainWindow, QDialog {
    background-color: #11161f;
    color: #e6edf3;
}
QWidget {
    color: #e6edf3;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}
QTabWidget::pane {
    border: 1px solid #263042;
    border-radius: 8px;
    background-color: #161d29;
    top: -1px;
}
QTabBar::tab {
    background-color: #161d29;
    color: #9aa7b8;
    padding: 9px 18px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    border: 1px solid #263042;
    border-bottom: none;
}
QTabBar::tab:selected {
    background-color: #1e293b;
    color: #38bdf8;
    font-weight: bold;
}
QFrame#card {
    background-color: #1b2434;
    border: 1px solid #2a364b;
    border-radius: 8px;
    padding: 10px;
}
QPushButton {
    background-color: #2563eb;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #3b82f6;
}
QPushButton:disabled {
    background-color: #334155;
    color: #94a3b8;
}
QPushButton#secondary {
    background-color: #263246;
    color: #e2e8f0;
    border: 1px solid #384963;
}
QPushButton#secondary:hover {
    background-color: #33435d;
}
QPushButton#danger {
    background-color: #dc2626;
}
QPushButton#danger:hover {
    background-color: #ef4444;
}
QPushButton#success {
    background-color: #059669;
}
QPushButton#success:hover {
    background-color: #10b981;
}
QLineEdit, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: #0f1520;
    color: #e6edf3;
    border: 1px solid #2e3b52;
    border-radius: 6px;
    padding: 6px 8px;
}
QComboBox::drop-down {
    border: none;
}
QTableWidget {
    background-color: #0f1520;
    alternate-background-color: #141c2b;
    gridline-color: #233044;
    border: 1px solid #2e3b52;
    border-radius: 6px;
    selection-background-color: #1d4ed8;
}
QHeaderView::section {
    background-color: #1b2434;
    color: #94a3b8;
    padding: 6px;
    border: none;
    border-bottom: 1px solid #2e3b52;
    font-weight: 600;
}
"""


def _ensure_safe_stdio() -> None:
    """Prevent crashes in PyInstaller --windowed mode where sys.stdout/stderr may be None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _is_port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def create_app_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#0ea5e9"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(4, 4, 56, 56, 14, 14)
    painter.setBrush(QColor("#0f172a"))
    painter.drawRoundedRect(10, 10, 44, 44, 10, 10)
    painter.setPen(QColor("#38bdf8"))
    font = QFont("Segoe UI", 20, QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "SH")
    painter.end()
    return QIcon(pixmap)


class SignalBridge(QObject):
    log_signal = pyqtSignal(str)
    daemon_state_signal = pyqtSignal(str, str)  # state, detail
    worker_done_signal = pyqtSignal(str, object)  # tag, payload


class QtLogHandler(logging.Handler):
    def __init__(self, bridge: SignalBridge) -> None:
        super().__init__()
        self._bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self._bridge.log_signal.emit(msg)
        except Exception:
            pass


class EmbeddedDaemonController:
    """Runs SwitchHub's Starlette/Uvicorn HTTP daemon inside a background thread."""

    def __init__(self, bridge: SignalBridge, host: str = HUB_HOST, port: int = HUB_PORT) -> None:
        self._bridge = bridge
        self.host = host
        self.port = port
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._external = False
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        if self._external:
            return _is_port_open(self.host, self.port)
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_external(self) -> bool:
        return self._external

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if _is_port_open(self.host, self.port):
                self._external = True
                self._bridge.log_signal.emit(
                    f"[Daemon] 检测到已有守护服务在运行: http://{self.host}:{self.port}"
                )
                self._bridge.daemon_state_signal.emit("external", f"外部服务运行中 ({self.host}:{self.port})")
                return

            self._external = False
            config = uvicorn.Config(
                daemon_app,
                host=self.host,
                port=self.port,
                log_config=None,
                access_log=True,
            )
            self._server = uvicorn.Server(config)
            self._thread = threading.Thread(target=self._run, name="SwitchHubDaemon", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        self._bridge.log_signal.emit(f"[Daemon] 正在启动本地守护服务 http://{self.host}:{self.port} ...")
        self._bridge.daemon_state_signal.emit("running", f"运行中 (http://{self.host}:{self.port})")
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            assert self._server is not None
            loop.run_until_complete(self._server.serve())
        except Exception as exc:
            self._bridge.log_signal.emit(f"[Daemon] 启动或运行异常: {exc}")
            self._bridge.daemon_state_signal.emit("error", f"异常: {exc}")
            return
        finally:
            self._bridge.log_signal.emit("[Daemon] 守护服务已停止。")
            self._bridge.daemon_state_signal.emit("stopped", "已停止")

    def stop(self) -> None:
        with self._lock:
            if self._external:
                self._bridge.log_signal.emit("[Daemon] 当前连接的是外部守护服务，无法从此处强制关闭。")
                return
            if self._server is not None:
                self._server.should_exit = True
                self._bridge.log_signal.emit("[Daemon] 正在停止守护服务...")


class TaskDetailDialog(QDialog):
    def __init__(self, task: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"任务详情 - {task.get('id', '')}")
        self.resize(760, 520)
        layout = QVBoxLayout(self)
        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        viewer.setFont(QFont("Consolas", 10))
        viewer.setPlainText(json.dumps(task, ensure_ascii=False, indent=2))
        layout.addWidget(viewer)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)


class SwitchHubMainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        ensure_data_dirs()

        self.setWindowTitle("SwitchHub 2.1 — 跨 Harness 子代理中控")
        self.resize(1040, 700)
        self._icon = create_app_icon()
        self.setWindowIcon(self._icon)

        self._bridge = SignalBridge()
        self._bridge.log_signal.connect(self._append_log)
        self._bridge.daemon_state_signal.connect(self._on_daemon_state)
        self._bridge.worker_done_signal.connect(self._on_worker_done)

        self._setup_logging()
        self._daemon = EmbeddedDaemonController(self._bridge, HUB_HOST, HUB_PORT)
        self._tasks_cache: list[dict[str, Any]] = []
        self._tray_notified = False
        self._force_quit = False

        self._build_ui()
        self._setup_tray()

        # Auto-start daemon on launch for true one-click startup
        self._daemon.start()
        self._refresh_overview()
        self._refresh_harnesses()
        self._refresh_tasks_table()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(3000)
        self._poll_timer.timeout.connect(self._refresh_tasks_table)
        self._poll_timer.start()

    def _setup_logging(self) -> None:
        handler = QtLogHandler(self._bridge)
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
        for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "switch_hub"):
            lg = logging.getLogger(logger_name)
            lg.setLevel(logging.INFO)
            lg.addHandler(handler)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header bar
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("SwitchHub 2.1 控制台")
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #38bdf8;")
        subtitle = QLabel(f"守护地址: {HUB_BASE_URL}  |  数据目录: {DATA_DIR}")
        subtitle.setStyleSheet("color: #94a3b8; font-size: 12px;")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)

        self.daemon_badge = QLabel("● 启动中...")
        self.daemon_badge.setStyleSheet(
            "background-color: #1e293b; color: #facc15; padding: 6px 12px; border-radius: 14px; font-weight: bold;"
        )
        header.addWidget(self.daemon_badge)
        root.addLayout(header)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_overview_tab(), "总览与服务")
        self.tabs.addTab(self._build_harnesses_manage_tab(), "桌面 Harness 激活")
        self.tabs.addTab(self._build_dispatch_tab(), "子代理派发")
        self.tabs.addTab(self._build_games_tab(), "免费游戏喜加一")
        self.tabs.addTab(self._build_quotas_tab(), "额度与详情")
        root.addWidget(self.tabs, 1)

    def _make_card(self, title: str, initial: str = "—") -> tuple[QFrame, QLabel]:
        frame = QFrame()
        frame.setObjectName("card")
        lay = QVBoxLayout(frame)
        lay.setSpacing(4)
        lbl_t = QLabel(title)
        lbl_t.setStyleSheet("color: #94a3b8; font-size: 12px;")
        lbl_v = QLabel(initial)
        lbl_v.setStyleSheet("color: #f8fafc; font-size: 15px; font-weight: bold;")
        lbl_v.setWordWrap(True)
        lay.addWidget(lbl_t)
        lay.addWidget(lbl_v)
        return frame, lbl_v

    def _build_overview_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        cards = QGridLayout()
        cards.setSpacing(10)
        c1, self.card_daemon = self._make_card("HTTP 守护服务", "启动中...")
        c2, self.card_magpie = self._make_card("Magpie 网关", "检测中...")
        c3, self.card_tasks = self._make_card("运行中子代理", "0")
        c4, self.card_risk = self._make_card("RiskGuard 风控", "正常")
        cards.addWidget(c1, 0, 0)
        cards.addWidget(c2, 0, 1)
        cards.addWidget(c3, 0, 2)
        cards.addWidget(c4, 0, 3)
        layout.addLayout(cards)

        btn_row = QHBoxLayout()
        self.btn_start = QPushButton("启动守护服务")
        self.btn_start.setObjectName("success")
        self.btn_start.clicked.connect(self._daemon.start)

        self.btn_stop = QPushButton("停止守护服务")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.clicked.connect(self._daemon.stop)

        btn_refresh = QPushButton("刷新状态")
        btn_refresh.setObjectName("secondary")
        btn_refresh.clicked.connect(self._refresh_overview)

        btn_open_dir = QPushButton("打开项目目录")
        btn_open_dir.setObjectName("secondary")
        btn_open_dir.clicked.connect(lambda: os.startfile(str(SWITCH_DIR)))

        btn_copy_token = QPushButton("复制 API Token")
        btn_copy_token.setObjectName("secondary")
        btn_copy_token.clicked.connect(self._copy_hub_token)

        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.setObjectName("secondary")
        btn_clear_log.clicked.connect(lambda: self.log_view.clear())

        btn_row.addWidget(self.btn_start)
        btn_row.addWidget(self.btn_stop)
        btn_row.addWidget(btn_refresh)
        btn_row.addWidget(btn_open_dir)
        btn_row.addWidget(btn_copy_token)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_clear_log)
        layout.addLayout(btn_row)

        log_label = QLabel("实时运行日志")
        log_label.setStyleSheet("color: #94a3b8; font-weight: bold;")
        layout.addWidget(log_label)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Consolas", 10))
        self.log_view.setMaximumBlockCount(1000)
        layout.addWidget(self.log_view, 1)
        return tab

    def _build_harnesses_manage_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        tip = QLabel(
            "说明：可按需勾选“激活”以允许调度对应桌面端 Harness，并单独点击“启动 / 登录”唤起指定客户端完成登录，避免一次性全部打开。"
        )
        tip.setStyleSheet("color: #94a3b8; font-size: 12px;")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        btn_row = QHBoxLayout()
        btn_scan = QPushButton("刷新桌面端状态")
        btn_scan.clicked.connect(self._refresh_harnesses)

        btn_enable_all = QPushButton("全部激活")
        btn_enable_all.setObjectName("secondary")
        btn_enable_all.clicked.connect(lambda: self._set_all_harnesses_enabled(True))

        btn_disable_all = QPushButton("全部禁用")
        btn_disable_all.setObjectName("secondary")
        btn_disable_all.clicked.connect(lambda: self._set_all_harnesses_enabled(False))

        btn_row.addWidget(btn_scan)
        btn_row.addWidget(btn_enable_all)
        btn_row.addWidget(btn_disable_all)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.harness_table = QTableWidget(0, 6)
        self.harness_table.setHorizontalHeaderLabels(["激活", "目标", "应用说明", "安装状态", "运行状态", "操作"])
        self.harness_table.setAlternatingRowColors(True)
        self.harness_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.harness_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.harness_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.harness_table.setColumnWidth(0, 65)
        self.harness_table.setColumnWidth(1, 165)
        self.harness_table.setColumnWidth(3, 100)
        self.harness_table.setColumnWidth(4, 100)
        self.harness_table.setColumnWidth(5, 130)
        layout.addWidget(self.harness_table, 1)
        return tab

    def _build_dispatch_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        splitter = QSplitter(Qt.Orientation.Vertical)

        # Top form
        form_widget = QWidget()
        form = QVBoxLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("目标 Harness:"))
        self.target_combo = QComboBox()
        self.target_combo.setEditable(True)
        self.target_combo.setMinimumWidth(260)
        self.target_combo.addItems(["auto/auto", "gui:workbuddy", "gui:qoder-cn", "gui:trae-cn", "cli:agy"])
        row1.addWidget(self.target_combo, 1)

        btn_reload_targets = QPushButton("刷新列表")
        btn_reload_targets.setObjectName("secondary")
        btn_reload_targets.clicked.connect(self._refresh_harnesses)
        row1.addWidget(btn_reload_targets)

        row1.addWidget(QLabel("模式:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["agent", "chat"])
        row1.addWidget(self.mode_combo)

        self.chk_write = QCheckBox("允许写文件")
        self.chk_exec = QCheckBox("允许执行命令")
        row1.addWidget(self.chk_write)
        row1.addWidget(self.chk_exec)
        form.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("工作目录:"))
        self.workdir_input = QLineEdit(str(SWITCH_DIR))
        row2.addWidget(self.workdir_input, 1)
        btn_browse = QPushButton("浏览...")
        btn_browse.setObjectName("secondary")
        btn_browse.clicked.connect(self._pick_workdir)
        row2.addWidget(btn_browse)
        form.addLayout(row2)

        self.prompt_input = QTextEdit()
        self.prompt_input.setPlaceholderText("输入要派发给子代理的任务指令，例如：分析当前项目结构并给出优化建议...")
        self.prompt_input.setMaximumHeight(95)
        form.addWidget(self.prompt_input)

        row3 = QHBoxLayout()
        self.btn_dispatch = QPushButton("派发任务")
        self.btn_dispatch.clicked.connect(self._dispatch_task)
        row3.addWidget(self.btn_dispatch)

        btn_cancel = QPushButton("取消选中任务")
        btn_cancel.setObjectName("danger")
        btn_cancel.clicked.connect(self._cancel_selected_task)
        row3.addWidget(btn_cancel)

        btn_view = QPushButton("查看选中详情")
        btn_view.setObjectName("secondary")
        btn_view.clicked.connect(self._view_selected_task)
        row3.addWidget(btn_view)

        row3.addStretch(1)
        hint = QLabel("提示：双击表格行可查看完整 JSON 输出")
        hint.setStyleSheet("color: #64748b; font-size: 12px;")
        row3.addWidget(hint)
        form.addLayout(row3)

        splitter.addWidget(form_widget)

        # Bottom table
        self.tasks_table = QTableWidget(0, 6)
        self.tasks_table.setHorizontalHeaderLabels(["任务 ID", "状态", "目标", "后端", "来源", "摘要 / 输出"])
        self.tasks_table.setAlternatingRowColors(True)
        self.tasks_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tasks_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tasks_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tasks_table.setColumnWidth(0, 95)
        self.tasks_table.setColumnWidth(1, 90)
        self.tasks_table.setColumnWidth(2, 160)
        self.tasks_table.setColumnWidth(3, 80)
        self.tasks_table.setColumnWidth(4, 75)
        self.tasks_table.doubleClicked.connect(self._view_selected_task)
        splitter.addWidget(self.tasks_table)

        splitter.setSizes([210, 350])
        layout.addWidget(splitter, 1)
        return tab

    def _build_games_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        btn_row = QHBoxLayout()
        self.btn_check_games = QPushButton("检测免费游戏")
        self.btn_check_games.clicked.connect(self._check_games)

        self.btn_claim_all = QPushButton("一键领取全部")
        self.btn_claim_all.setObjectName("success")
        self.btn_claim_all.clicked.connect(lambda: self._claim_games("all"))

        self.btn_claim_steam = QPushButton("仅领 Steam")
        self.btn_claim_steam.setObjectName("secondary")
        self.btn_claim_steam.clicked.connect(lambda: self._claim_games("steam"))

        self.btn_claim_epic = QPushButton("仅领 Epic")
        self.btn_claim_epic.setObjectName("secondary")
        self.btn_claim_epic.clicked.connect(lambda: self._claim_games("epic"))

        btn_row.addWidget(self.btn_check_games)
        btn_row.addWidget(self.btn_claim_all)
        btn_row.addWidget(self.btn_claim_steam)
        btn_row.addWidget(self.btn_claim_epic)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        tip = QLabel("说明：使用持久化 Edge 配置领取；如遇登录或人机验证，会自动暂停并弹出可见窗口，绝不绕过验证码。")
        tip.setStyleSheet("color: #94a3b8; font-size: 12px;")
        layout.addWidget(tip)

        self.games_output = QPlainTextEdit()
        self.games_output.setReadOnly(True)
        self.games_output.setFont(QFont("Consolas", 10))
        self.games_output.setPlaceholderText("点击上方“检测免费游戏”查看当前与即将推出的 Steam / Epic 限免列表...")
        layout.addWidget(self.games_output, 1)
        return tab

    def _build_quotas_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        btn_row = QHBoxLayout()
        btn_cached = QPushButton("读取缓存额度")
        btn_cached.clicked.connect(lambda: self._load_quotas(live=False))

        btn_live = QPushButton("实时刷新额度 (Live)")
        btn_live.setObjectName("success")
        btn_live.clicked.connect(lambda: self._load_quotas(live=True))

        btn_harnesses = QPushButton("查看全部 Harness 详情")
        btn_harnesses.setObjectName("secondary")
        btn_harnesses.clicked.connect(self._show_harnesses_detail)

        btn_row.addWidget(btn_cached)
        btn_row.addWidget(btn_live)
        btn_row.addWidget(btn_harnesses)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.quotas_output = QPlainTextEdit()
        self.quotas_output.setReadOnly(True)
        self.quotas_output.setFont(QFont("Consolas", 10))
        self.quotas_output.setPlaceholderText("点击上方按钮查询 Magpie 账号额度或已检测的桌面/CLI Harness 列表...")
        layout.addWidget(self.quotas_output, 1)
        return tab

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self._icon, self)
        self.tray.setToolTip("SwitchHub 2.1")
        menu = QMenu()

        act_show = QAction("显示主界面", self)
        act_show.triggered.connect(self._show_window)
        menu.addAction(act_show)

        act_start = QAction("启动守护服务", self)
        act_start.triggered.connect(self._daemon.start)
        menu.addAction(act_start)

        act_stop = QAction("停止守护服务", self)
        act_stop.triggered.connect(self._daemon.stop)
        menu.addAction(act_stop)

        menu.addSeparator()
        act_quit = QAction("退出 SwitchHub", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_window()

    def _show_window(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _quit_app(self) -> None:
        self._force_quit = True
        self._daemon.stop()
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._force_quit or not QSystemTrayIcon.isSystemTrayAvailable():
            self._daemon.stop()
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._tray_notified:
            self._tray_notified = True
            self.tray.showMessage(
                "SwitchHub 仍在后台运行",
                f"守护服务 ({HUB_HOST}:{HUB_PORT}) 已最小化到系统托盘，右键托盘图标可完全退出。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def _run_bg(self, tag: str, fn: Callable[[], Any]) -> None:
        def _target() -> None:
            try:
                res = fn()
                self._bridge.worker_done_signal.emit(tag, {"ok": True, "data": res})
            except Exception as exc:
                self._bridge.worker_done_signal.emit(tag, {"ok": False, "error": str(exc)})

        threading.Thread(target=_target, daemon=True).start()

    def _append_log(self, text: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = text if text[:2].isdigit() and ":" in text[:8] else f"{ts} {text}"
        self.log_view.appendPlainText(line)

    def _on_daemon_state(self, state: str, detail: str) -> None:
        self.card_daemon.setText(detail)
        if state in ("running", "external"):
            self.daemon_badge.setText(f"● {detail}")
            self.daemon_badge.setStyleSheet(
                "background-color: #064e3b; color: #34d399; padding: 6px 12px; border-radius: 14px; font-weight: bold;"
            )
            self.btn_start.setEnabled(False)
            self.btn_stop.setEnabled(state == "running")
        elif state == "error":
            self.daemon_badge.setText(f"● {detail}")
            self.daemon_badge.setStyleSheet(
                "background-color: #7f1d1d; color: #fca5a5; padding: 6px 12px; border-radius: 14px; font-weight: bold;"
            )
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)
        else:
            self.daemon_badge.setText("● 已停止")
            self.daemon_badge.setStyleSheet(
                "background-color: #334155; color: #cbd5e1; padding: 6px 12px; border-radius: 14px; font-weight: bold;"
            )
            self.btn_start.setEnabled(True)
            self.btn_stop.setEnabled(False)

    def _refresh_overview(self) -> None:
        def _job() -> dict[str, Any]:
            mg = _magpie.health()
            running = len(_tasks.list_tasks(limit=50, status="running"))
            rg = RISK_GUARD.status()
            return {"magpie": mg, "running": running, "risk_guard": rg}

        self._run_bg("overview", _job)

    def _refresh_harnesses(self) -> None:
        def _job() -> dict[str, Any]:
            gui_list = detect_desktop_harnesses()
            cli_list = detect_cli_harnesses()
            platforms = _magpie.list_platforms()
            return {"gui": gui_list, "cli": cli_list, "platforms": platforms}

        self._run_bg("harnesses", _job)

    def _show_harnesses_detail(self) -> None:
        self.quotas_output.setPlainText("正在扫描已安装的 GUI / CLI / Magpie 平台...")
        self._run_bg(
            "harnesses_detail",
            lambda: {
                "magpie_gateway": _magpie.base_url,
                "gui_harnesses": detect_desktop_harnesses(),
                "cli_harnesses": detect_cli_harnesses(),
                "magpie_platforms": _magpie.list_platforms(),
                "risk_guard": RISK_GUARD.status(),
            },
        )

    def _load_quotas(self, live: bool) -> None:
        self.quotas_output.setPlainText("正在查询额度..." if not live else "正在通过 magpie-cli 实时刷新额度...")
        self._run_bg(
            "quotas",
            lambda: _magpie.fetch_live_accounts() if live else _magpie.read_cached_quotas(),
        )

    def _copy_hub_token(self) -> None:
        if not HUB_TOKEN:
            QMessageBox.information(self, "提示", "当前未设置 SWITCH_HUB_TOKEN（HTTP API 将返回 401）。")
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(HUB_TOKEN)
        self._append_log("[GUI] 已复制 SWITCH_HUB_TOKEN 到剪贴板。")

    def _toggle_harness_enabled(self, app_name: str, state: int) -> None:
        enabled = state == Qt.CheckState.Checked.value
        set_harness_enabled(app_name, enabled)
        self._append_log(f"[GUI] 桌面端 gui:{app_name} 已{'激活' if enabled else '禁用'}")
        self._refresh_harnesses()

    def _set_all_harnesses_enabled(self, enabled: bool) -> None:
        for row in range(self.harness_table.rowCount()):
            item = self.harness_table.item(row, 1)
            if item:
                name = item.text().removeprefix("gui:")
                set_harness_enabled(name, enabled)
        self._append_log(f"[GUI] 已{'全部激活' if enabled else '全部禁用'}桌面端 Harness")
        self._refresh_harnesses()

    def _launch_single_harness(self, app_name: str) -> None:
        self._append_log(f"[GUI] 正在单独启动桌面端 gui:{app_name} 以便登录...")
        self._run_bg(f"launch:{app_name}", lambda: launch_desktop_harness(app_name))

    def _populate_harness_table(self, gui_list: list[dict[str, Any]]) -> None:
        self.harness_table.setRowCount(len(gui_list))
        for row, g in enumerate(gui_list):
            name = str(g.get("name", ""))
            available = bool(g.get("available"))
            running = bool(g.get("running"))
            enabled = bool(g.get("enabled", True))

            chk_wrap = QWidget()
            chk_lay = QHBoxLayout(chk_wrap)
            chk_lay.setContentsMargins(0, 0, 0, 0)
            chk_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk = QCheckBox()
            chk.setChecked(enabled)
            chk.stateChanged.connect(lambda st, n=name: self._toggle_harness_enabled(n, st))
            chk_lay.addWidget(chk)
            self.harness_table.setCellWidget(row, 0, chk_wrap)

            self.harness_table.setItem(row, 1, QTableWidgetItem(str(g.get("target", f"gui:{name}"))))
            self.harness_table.setItem(row, 2, QTableWidgetItem(str(g.get("description", ""))))

            inst_item = QTableWidgetItem("已安装" if available else "未安装")
            inst_item.setForeground(QColor("#34d399" if available else "#64748b"))
            self.harness_table.setItem(row, 3, inst_item)

            run_item = QTableWidgetItem("运行中" if running else "未启动")
            run_item.setForeground(QColor("#38bdf8" if running else "#94a3b8"))
            self.harness_table.setItem(row, 4, run_item)

            btn_wrap = QWidget()
            btn_lay = QHBoxLayout(btn_wrap)
            btn_lay.setContentsMargins(6, 2, 6, 2)
            btn = QPushButton("唤起/聚焦" if running else "启动 / 登录")
            btn.setObjectName("secondary" if running else "success")
            btn.setEnabled(available)
            btn.clicked.connect(lambda _chk=False, n=name: self._launch_single_harness(n))
            btn_lay.addWidget(btn)
            self.harness_table.setCellWidget(row, 5, btn_wrap)

    def _pick_workdir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择工作目录", self.workdir_input.text() or str(SWITCH_DIR))
        if folder:
            self.workdir_input.setText(folder)

    def _dispatch_task(self) -> None:
        prompt = self.prompt_input.toPlainText().strip()
        if not prompt:
            QMessageBox.warning(self, "提示", "请输入任务指令 (prompt)。")
            return
        target = self.target_combo.currentText().strip() or "auto/auto"
        backend = "gui" if target.startswith("gui:") else "cli" if target.startswith("cli:") else "magpie"
        workdir = self.workdir_input.text().strip() or str(SWITCH_DIR)
        rec = _tasks.submit(
            prompt=prompt,
            target=target,
            backend=backend,
            workdir=workdir,
            mode=self.mode_combo.currentText(),
            allow_write=self.chk_write.isChecked(),
            allow_exec=self.chk_exec.isChecked(),
            source="gui",
        )
        self._append_log(f"[GUI] 已派发任务 {rec['id']} -> {target} ({backend})")
        self.prompt_input.clear()
        self._refresh_tasks_table()

    def _refresh_tasks_table(self) -> None:
        tasks = _tasks.list_tasks(limit=30)
        self._tasks_cache = tasks
        running_cnt = sum(1 for t in tasks if t.get("status") == "running")
        self.card_tasks.setText(str(running_cnt))

        self.tasks_table.setRowCount(len(tasks))
        for row, t in enumerate(tasks):
            tid = str(t.get("id", ""))
            status = str(t.get("status", ""))
            target = str(t.get("target", ""))
            backend = str(t.get("backend", ""))
            source = str(t.get("source", ""))
            res = t.get("result") or {}
            summary = (
                str(res.get("output") or res.get("summary") or res.get("error") or t.get("error") or t.get("prompt") or "")
                .replace("\n", " ")
                .strip()
            )
            if len(summary) > 120:
                summary = summary[:120] + "..."

            vals = [tid, status, target, backend, source, summary]
            for col, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if col == 1:
                    if status == "running":
                        item.setForeground(QColor("#38bdf8"))
                    elif status == "completed":
                        item.setForeground(QColor("#34d399"))
                    elif status in ("failed", "cancelled"):
                        item.setForeground(QColor("#f87171"))
                self.tasks_table.setItem(row, col, item)

    def _selected_task(self) -> dict[str, Any] | None:
        row = self.tasks_table.currentRow()
        if 0 <= row < len(self._tasks_cache):
            return self._tasks_cache[row]
        return None

    def _view_selected_task(self) -> None:
        task = self._selected_task()
        if not task:
            return
        dlg = TaskDetailDialog(task, self)
        dlg.exec()

    def _cancel_selected_task(self) -> None:
        task = self._selected_task()
        if not task:
            QMessageBox.information(self, "提示", "请先在表格中选中一个任务。")
            return
        tid = str(task.get("id", ""))
        ok = _tasks.cancel(tid)
        self._append_log(f"[GUI] 取消任务 {tid}: {'成功' if ok else '未在运行'}")
        self._refresh_tasks_table()

    def _check_games(self) -> None:
        self.games_output.setPlainText("正在获取 Steam & Epic 限免游戏列表，请稍候...")
        self.btn_check_games.setEnabled(False)
        self._run_bg("check_games", lambda: format_games_report(check_all_free_games()))

    def _claim_games(self, store: str) -> None:
        self.games_output.setPlainText(f"正在通过持久化 Edge 配置领取 ({store})，如遇登录/验证码请在弹出窗口中手动完成...")
        self._run_bg("claim_games", lambda: claim_free_games(store=store, open_browser=True))

    def _on_worker_done(self, tag: str, payload: dict[str, Any]) -> None:
        if not payload.get("ok"):
            err = payload.get("error", "未知错误")
            self._append_log(f"[Error:{tag}] {err}")
            if tag == "check_games":
                self.btn_check_games.setEnabled(True)
                self.games_output.setPlainText(f"检测失败: {err}")
            elif tag == "claim_games":
                self.games_output.setPlainText(f"领取失败: {err}")
            elif tag in ("quotas", "harnesses_detail"):
                self.quotas_output.setPlainText(f"查询失败: {err}")
            return

        data = payload.get("data")
        if tag == "overview":
            mg = data.get("magpie") or {}
            mg_ok = mg.get("ok") or mg.get("status") == "ok"
            self.card_magpie.setText(f"{'在线' if mg_ok else '离线'} ({_magpie.base_url})")
            self.card_tasks.setText(str(data.get("running", 0)))
            rg = data.get("risk_guard") or {}
            tripped_map = rg.get("tripped_platforms") if isinstance(rg, dict) else {}
            tripped = list(tripped_map.keys()) if isinstance(tripped_map, dict) else []
            self.card_risk.setText("正常" if not tripped else f"熔断: {', '.join(tripped)}")

        elif tag.startswith("launch:"):
            app_name = tag.split(":", 1)[1]
            st = (data or {}).get("status", "launched")
            self._append_log(f"[GUI] gui:{app_name} -> {st}")
            self._refresh_harnesses()

        elif tag == "harnesses":
            gui_list = data.get("gui") or []
            self._populate_harness_table(gui_list)
            current = self.target_combo.currentText()
            items: list[str] = []
            for g in gui_list:
                if g.get("available") and g.get("enabled", True):
                    items.append(str(g.get("target")))
            for c in data.get("cli") or []:
                if c.get("available"):
                    items.append(f"cli:{c.get('name')}")
            for p in data.get("platforms") or []:
                items.append(str(p.get("platform")))
            if "auto/auto" not in items:
                items.append("auto/auto")
            self.target_combo.blockSignals(True)
            self.target_combo.clear()
            self.target_combo.addItems(items)
            if current:
                self.target_combo.setCurrentText(current)
            self.target_combo.blockSignals(False)

        elif tag == "check_games":
            self.btn_check_games.setEnabled(True)
            self.games_output.setPlainText(str(data))

        elif tag == "claim_games":
            self.games_output.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))

        elif tag in ("quotas", "harnesses_detail"):
            self.quotas_output.setPlainText(json.dumps(data, ensure_ascii=False, indent=2))


def main() -> int:
    _ensure_safe_stdio()
    app = QApplication(sys.argv)
    app.setApplicationName("SwitchHub")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(DARK_QSS)

    win = SwitchHubMainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
