# -*- coding: utf-8 -*-
"""Windows Native Computer Use Engine for dispatching tasks to GUI-only Desktop AI Harnesses.

Uses native Windows APIs (win32gui, win32api, win32con, win32clipboard, mss, Pillow)
plus a Vision-capable model via Magpie to drive the REAL official desktop apps
(WorkBuddy, Qoder, Qoder CN, Trae, Trae CN, CodeArts, MiniMax Code, Kimi, ZCode, etc.)
— eliminating reverse-proxy token risk and unlocking each app's native harness.
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import mss
import win32api
import win32clipboard
import win32con
import win32gui
import win32process
try:
    import win32ui
except ImportError:
    win32ui = None  # type: ignore[assignment]
from PIL import Image

from .config import DATA_DIR, ensure_data_dirs
from .magpie_client import MagpieClient

CU_SCREENSHOTS_DIR = DATA_DIR / "cu_screenshots"
HARNESS_CONFIG_FILE = DATA_DIR / "harness_config.json"
DEFAULT_CU_VISION_MODEL = os.environ.get(
    "SWITCH_CU_VISION_MODEL", "nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b"
)

# Only one Computer Use agent may control mouse/keyboard at a time
_GUI_LOCK = threading.Lock()
_DPI_INIT_DONE = False
MAX_SCREENSHOT_FILES = int(os.environ.get("SWITCH_CU_MAX_SCREENSHOTS", "50"))
SAVE_CU_SCREENSHOTS = os.environ.get("SWITCH_SAVE_CU_SCREENSHOTS", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def _ensure_dpi_aware() -> None:
    """Declare Per-Monitor DPI awareness once so Win32 window rects match physical cursor coordinates."""
    global _DPI_INIT_DONE
    if _DPI_INIT_DONE:
        return
    _DPI_INIT_DONE = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _prune_old_screenshots(directory: Path = CU_SCREENSHOTS_DIR, max_files: int = MAX_SCREENSHOT_FILES) -> None:
    """Keep only the newest `max_files` screenshots to prevent unbounded disk growth."""
    if max_files <= 0 or not directory.exists():
        return
    try:
        files = [p for p in directory.glob("*.jpg") if p.is_file()]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[max_files:]:
            try:
                stale.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass

LOCALAPPDATA = Path(os.environ.get("LOCALAPPDATA", ""))
PROGRAMS_DIR = LOCALAPPDATA / "Programs"

# Registry of known desktop AI harness apps on Windows
DESKTOP_APP_SPECS: dict[str, dict[str, Any]] = {
    "workbuddy": {
        "exe": PROGRAMS_DIR / "WorkBuddy" / "WorkBuddy.exe",
        "title_hints": ["workbuddy"],
        "proc_hints": ["workbuddy.exe"],
        "desc": "WorkBuddy 国内版桌面端",
    },
    "workbuddy-ai": {
        "exe": PROGRAMS_DIR / "WorkBuddyAI" / "WorkBuddyAI.exe",
        "title_hints": ["workbuddy"],
        "proc_hints": ["workbuddyai.exe", "workbuddy.exe"],
        "desc": "WorkBuddy AI 国际版桌面端",
    },
    "qoder": {
        "exe": PROGRAMS_DIR / "Qoder" / "Qoder.exe",
        "title_hints": ["qoder"],
        "proc_hints": ["qoder.exe"],
        "desc": "Qoder 国际版桌面端",
    },
    "qoder-cn": {
        "exe": PROGRAMS_DIR / "Qoder CN" / "Qoder CN.exe",
        "title_hints": ["qoder"],
        "proc_hints": ["qoder cn.exe"],
        "desc": "Qoder CN 国内版桌面端",
    },
    "trae": {
        "exe": PROGRAMS_DIR / "Trae" / "Trae.exe",
        "title_hints": ["trae"],
        "proc_hints": ["trae.exe"],
        "desc": "Trae 国际版桌面端",
    },
    "trae-cn": {
        "exe": PROGRAMS_DIR / "Trae CN" / "Trae CN.exe",
        "title_hints": ["trae"],
        "proc_hints": ["trae cn.exe", "trae.exe"],
        "desc": "Trae CN 国内版桌面端",
    },
    "trae-solo-cn": {
        "exe": PROGRAMS_DIR / "TRAE SOLO CN" / "TRAE SOLO CN.exe",
        "title_hints": ["trae", "solo"],
        "proc_hints": ["trae solo cn.exe"],
        "desc": "TRAE SOLO CN 桌面端",
    },
    "codearts": {
        "exe": PROGRAMS_DIR / "CodeArts" / "CodeArts.exe",
        "title_hints": ["codearts"],
        "proc_hints": ["codearts.exe"],
        "desc": "华为 CodeArts 桌面端",
    },
    "codebuddy-cn": {
        "exe": PROGRAMS_DIR / "CodeBuddy CN" / "CodeBuddy CN.exe",
        "title_hints": ["codebuddy"],
        "proc_hints": ["codebuddy cn.exe"],
        "desc": "CodeBuddy CN 桌面端",
    },
    "deepseek-harness": {
        "exe": PROGRAMS_DIR / "DeepSeek Harness" / "DeepSeek Harness.exe",
        "title_hints": ["deepseek"],
        "proc_hints": ["deepseek harness.exe"],
        "desc": "DeepSeek Harness 桌面端",
    },
    "minimax-code": {
        "exe": PROGRAMS_DIR / "MiniMax Code" / "MiniMax Code.exe",
        "title_hints": ["minimax"],
        "proc_hints": ["minimax code.exe"],
        "desc": "MiniMax Code 桌面端",
    },
    "kimi": {
        "exe": PROGRAMS_DIR / "Kimi" / "Kimi.exe",
        "title_hints": ["kimi"],
        "proc_hints": ["kimi.exe"],
        "desc": "Kimi 桌面端",
    },
    "zcode": {
        "exe": PROGRAMS_DIR / "ZCode" / "ZCode.exe",
        "title_hints": ["zcode"],
        "proc_hints": ["zcode.exe"],
        "desc": "ZCode 桌面端",
    },
    "cherry-studio": {
        "exe": PROGRAMS_DIR / "Cherry Studio" / "Cherry Studio.exe",
        "title_hints": ["cherry studio"],
        "proc_hints": ["cherry studio.exe"],
        "desc": "Cherry Studio 桌面端",
    },
}


def _find_exe_in_folder(expected: Path) -> Path | None:
    if expected.exists():
        return expected
    parent = expected.parent
    if parent.exists():
        exes = [p for p in parent.glob("*.exe") if "unins" not in p.name.lower() and "update" not in p.name.lower()]
        if exes:
            return exes[0]
    return None


def _load_disabled_harnesses() -> set[str]:
    if not HARNESS_CONFIG_FILE.exists():
        return set()
    try:
        data = json.loads(HARNESS_CONFIG_FILE.read_text(encoding="utf-8"))
        items = data.get("disabled_harnesses") or []
        return {str(x).strip().lower() for x in items if str(x).strip()}
    except Exception:
        return set()


def is_harness_enabled(app_name: str) -> bool:
    return app_name.lower().strip() not in _load_disabled_harnesses()


def set_harness_enabled(app_name: str, enabled: bool) -> None:
    ensure_data_dirs()
    key = app_name.lower().strip()
    disabled = _load_disabled_harnesses()
    if enabled:
        disabled.discard(key)
    else:
        disabled.add(key)
    HARNESS_CONFIG_FILE.write_text(
        json.dumps({"disabled_harnesses": sorted(disabled)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def detect_desktop_harnesses() -> list[dict[str, Any]]:
    """Detect installed GUI desktop AI harness applications."""
    disabled = _load_disabled_harnesses()
    results = []
    for name, spec in DESKTOP_APP_SPECS.items():
        exe = _find_exe_in_folder(spec["exe"])
        hwnd = _find_app_window(spec["title_hints"], spec["proc_hints"]) if exe else None
        results.append({
            "name": name,
            "target": f"gui:{name}",
            "available": exe is not None,
            "running": hwnd is not None,
            "enabled": name.lower() not in disabled,
            "exe": str(exe) if exe else None,
            "description": spec["desc"],
        })
    return results


def launch_desktop_harness(app_name: str, workdir: str | None = None) -> dict[str, Any]:
    """Launch (or bring to front) a single desktop harness app for manual login/setup."""
    key = app_name.lower().strip()
    spec = DESKTOP_APP_SPECS.get(key)
    if not spec:
        raise ValueError(f"Unsupported desktop harness '{app_name}'")
    exe = _find_exe_in_folder(spec["exe"])
    if not exe:
        raise FileNotFoundError(f"Desktop harness '{app_name}' 未安装（预期路径: {spec['exe']}）。")
    hwnd = _find_app_window(spec["title_hints"], spec["proc_hints"])
    if hwnd:
        _focus_window(hwnd, sleep_sec=0.2)
        return {"ok": True, "name": key, "status": "focused", "exe": str(exe)}
    subprocess.Popen([str(exe)], cwd=str(workdir or exe.parent))
    return {"ok": True, "name": key, "status": "launched", "exe": str(exe)}


def _get_proc_name_by_hwnd(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        hproc = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            exe_path = win32process.GetModuleFileNameEx(hproc, 0)
            return os.path.basename(exe_path).lower()
        finally:
            win32api.CloseHandle(hproc)
    except Exception:
        return ""


IGNORED_PROCS = {
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "conhost.exe",
    "python.exe",
    "pythonw.exe",
    "explorer.exe",
    "code.exe",
    "antigravity.exe",
    "msedge.exe",
    "chrome.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
}


def _find_app_window(title_hints: list[str], proc_hints: list[str]) -> int | None:
    matches: list[tuple[int, int, int]] = []

    def _cb(hwnd: int, _extra: Any) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        area = max(0, right - left) * max(0, bottom - top)
        if area < 40000:
            return True
        p_name = _get_proc_name_by_hwnd(hwnd)
        if p_name in IGNORED_PROCS:
            return True
        if any(ph in p_name for ph in proc_hints):
            matches.append((2, area, hwnd))
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    if not matches:
        return None
    matches.sort(reverse=True)
    return matches[0][2]


def _focus_window(hwnd: int, sleep_sec: float = 0.45) -> tuple[int, int, int, int]:
    """Reliably restore and bring target window to foreground on Windows."""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    else:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)

    fg_hwnd = win32gui.GetForegroundWindow()
    cur_tid = win32api.GetCurrentThreadId()
    fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
    tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            win32process.AttachThreadInput(cur_tid, fg_tid, True)
            attached_fg = True
        if tgt_tid and tgt_tid != cur_tid:
            win32process.AttachThreadInput(cur_tid, tgt_tid, True)
            attached_tgt = True
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # Fallback: brief TOPMOST toggle forces window above console/other windows
        try:
            flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
            win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    finally:
        if attached_fg:
            try:
                win32process.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                pass
        if attached_tgt:
            try:
                win32process.AttachThreadInput(cur_tid, tgt_tid, False)
            except Exception:
                pass

    if sleep_sec > 0:
        time.sleep(sleep_sec)
    return win32gui.GetWindowRect(hwnd)


def _ensure_window_unminimized(hwnd: int) -> tuple[int, int, int, int]:
    """Ensure window is not minimized so PrintWindow can capture it without focusing."""
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        time.sleep(0.25)
    return win32gui.GetWindowRect(hwnd)


def _resize_and_encode_jpeg(img: Image.Image, max_width: int = 1024) -> tuple[bytes, Image.Image]:
    if img.width > max_width:
        ratio = max_width / img.width
        img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    return buf.getvalue(), img


def _capture_window_printwindow(hwnd: int, rect: tuple[int, int, int, int], max_width: int = 1024) -> tuple[bytes, Image.Image] | None:
    """Capture an unfocused/occluded window via PrintWindow(PW_RENDERFULLCONTENT)."""
    if win32ui is None:
        return None
    left, top, right, bottom = rect
    width = max(100, right - left)
    height = max(100, bottom - top)
    hwnd_dc = None
    mfc_dc = None
    save_dc = None
    save_bitmap = None
    try:
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        save_bitmap = win32ui.CreateBitmap()
        save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(save_bitmap)
        ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)  # PW_RENDERFULLCONTENT = 2
        if not ok:
            return None
        bmpinfo = save_bitmap.GetInfo()
        bmpstr = save_bitmap.GetBitmapBits(True)
        img = Image.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        )
        if img.getbbox() is None:
            return None
        return _resize_and_encode_jpeg(img, max_width=max_width)
    except Exception:
        return None
    finally:
        if save_bitmap is not None:
            try:
                win32gui.DeleteObject(save_bitmap.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if mfc_dc is not None:
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
        if hwnd_dc is not None:
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass


def _unfocus_and_restore(hwnd: int, prev_hwnd: int | None) -> None:
    """Restore previous foreground window and ensure target harness loses foreground focus."""
    if prev_hwnd and prev_hwnd != hwnd and win32gui.IsWindow(prev_hwnd):
        _focus_window(prev_hwnd, sleep_sec=0.05)
        if win32gui.GetForegroundWindow() != prev_hwnd:
            try:
                ctypes.windll.user32.SwitchToThisWindow(prev_hwnd, True)
                time.sleep(0.05)
            except Exception:
                pass
    if win32gui.GetForegroundWindow() == hwnd:
        try:
            flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
            win32gui.SetWindowPos(hwnd, win32con.HWND_BOTTOM, 0, 0, 0, 0, flags)
        except Exception:
            pass


def _capture_window_jpeg(
    hwnd: int,
    rect: tuple[int, int, int, int],
    max_width: int = 1024,
    fallback_prev_hwnd: int | None = None,
) -> tuple[bytes, Image.Image]:
    """Capture window without stealing focus via PrintWindow; fall back to mss if needed."""
    captured = _capture_window_printwindow(hwnd, rect, max_width=max_width)
    if captured is not None:
        return captured

    prev_hwnd = win32gui.GetForegroundWindow()
    if not prev_hwnd or prev_hwnd == hwnd:
        prev_hwnd = fallback_prev_hwnd or 0
    rect = _focus_window(hwnd, sleep_sec=0.25)
    try:
        left, top, right, bottom = rect
        width = max(100, right - left)
        height = max(100, bottom - top)
        with mss.mss() as sct:
            shot = sct.grab({"left": left, "top": top, "width": width, "height": height})
            img = Image.frombytes("RGB", shot.size, shot.rgb)
        return _resize_and_encode_jpeg(img, max_width=max_width)
    finally:
        _unfocus_and_restore(hwnd, prev_hwnd)


def _verify_foreground_target(hwnd: int) -> None:
    """Verify foreground window (or its owning PID) matches target hwnd before sending GUI input."""
    fg_hwnd = win32gui.GetForegroundWindow()
    if not fg_hwnd:
        raise RuntimeError(f"No foreground window active before GUI input (expected hwnd={hwnd})")
    if fg_hwnd == hwnd:
        return
    try:
        _, fg_pid = win32process.GetWindowThreadProcessId(fg_hwnd)
        _, tgt_pid = win32process.GetWindowThreadProcessId(hwnd)
    except Exception as exc:
        raise RuntimeError(f"Failed to verify foreground window PID (expected hwnd={hwnd}, actual={fg_hwnd})") from exc
    if not fg_pid or fg_pid != tgt_pid:
        raise RuntimeError(
            f"Foreground window mismatch before GUI input: expected pid={tgt_pid} (hwnd={hwnd}), "
            f"got pid={fg_pid} (hwnd={fg_hwnd})"
        )


def _with_temp_focus(
    hwnd: int,
    action_fn: Callable[[tuple[int, int, int, int]], None],
    fallback_prev_hwnd: int | None = None,
) -> None:
    """Temporarily focus target window for input, then immediately restore previous foreground window."""
    prev_hwnd = win32gui.GetForegroundWindow()
    if not prev_hwnd or prev_hwnd == hwnd:
        prev_hwnd = fallback_prev_hwnd or 0
    rect = _focus_window(hwnd, sleep_sec=0.2)
    try:
        _verify_foreground_target(hwnd)
        action_fn(rect)
        time.sleep(0.18)
    finally:
        _unfocus_and_restore(hwnd, prev_hwnd)


def _open_clipboard_with_retry(retries: int = 6, delay: float = 0.05) -> None:
    last_err: Exception | None = None
    for _ in range(max(1, retries)):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception as exc:
            last_err = exc
            time.sleep(delay)
    if last_err:
        raise last_err


def _get_clipboard_text() -> str | None:
    """Snapshot current Unicode clipboard text if available, else None."""
    try:
        _open_clipboard_with_retry()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                data = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                return str(data) if data is not None else None
            return None
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return None


def _set_clipboard_text(text: str) -> None:
    _open_clipboard_with_retry()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
    finally:
        win32clipboard.CloseClipboard()


VK_MAP: dict[str, int] = {
    "ctrl": win32con.VK_CONTROL,
    "control": win32con.VK_CONTROL,
    "shift": win32con.VK_SHIFT,
    "alt": win32con.VK_MENU,
    "enter": win32con.VK_RETURN,
    "return": win32con.VK_RETURN,
    "esc": win32con.VK_ESCAPE,
    "escape": win32con.VK_ESCAPE,
    "tab": win32con.VK_TAB,
    "backspace": win32con.VK_BACK,
    "space": win32con.VK_SPACE,
    "up": win32con.VK_UP,
    "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT,
    "right": win32con.VK_RIGHT,
}


def _press_hotkey(keys: list[str]) -> None:
    vks: list[int] = []
    for k in keys:
        kl = k.lower().strip()
        if kl in VK_MAP:
            vks.append(VK_MAP[kl])
        elif len(kl) == 1:
            vks.append(ord(kl.upper()))
    for vk in vks:
        win32api.keybd_event(vk, 0, 0, 0)
        time.sleep(0.04)
    for vk in reversed(vks):
        win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)


def _click_norm(rect: tuple[int, int, int, int], nx: float, ny: float, double: bool = False) -> None:
    left, top, right, bottom = rect
    x = int(left + (right - left) * max(0.0, min(1000.0, nx)) / 1000.0)
    y = int(top + (bottom - top) * max(0.0, min(1000.0, ny)) / 1000.0)
    win32api.SetCursorPos((x, y))
    time.sleep(0.08)
    clicks = 2 if double else 1
    for _ in range(clicks):
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
        time.sleep(0.04)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
        time.sleep(0.06)


def _scroll_norm(rect: tuple[int, int, int, int], nx: float, ny: float, delta: int) -> None:
    left, top, right, bottom = rect
    x = int(left + (right - left) * max(0.0, min(1000.0, nx)) / 1000.0)
    y = int(top + (bottom - top) * max(0.0, min(1000.0, ny)) / 1000.0)
    win32api.SetCursorPos((x, y))
    time.sleep(0.05)
    win32api.mouse_event(win32con.MOUSEEVENTF_WHEEL, x, y, int(delta), 0)


CU_SYSTEM_PROMPT = """You are a precise Windows GUI Computer Use controller operating an official desktop AI IDE/Harness application.
You receive a screenshot of ONLY the target application window. All coordinates (x, y) MUST be normalized integers from 0 to 1000 relative to the screenshot (0,0 = top-left, 1000,1000 = bottom-right).

Your goal:
1. If the app is still loading (skeleton screen / splash), return `wait`.
2. Locate the AI chat/agent input box in the desktop app (open a new chat or chat panel if needed).
3. Click the input box if not already focused, paste the user's task prompt (`paste_text` with `submit: true`), and submit it.
4. Wait while the desktop app's AI agent works (use `wait` with 8-15 seconds if you see a spinner, "Stop", "思考中", "处理中", or streaming output).
5. Once the desktop app finishes responding (Stop button gone / final answer visible), if the answer looks cut off at the bottom you may `scroll` down once to read the rest; then extract a clear, complete summary and return `done`.
6. If you see a login screen, CAPTCHA, or destructive confirmation dialog requiring the human user, immediately return `need_human`.

Respond ONLY with a single JSON object (no markdown fences):
- {"action": "click", "x": 500, "y": 880, "double": false, "reason": "..."}
- {"action": "paste_text", "text": "...", "submit": true, "reason": "..."}
- {"action": "hotkey", "keys": ["ctrl", "l"], "reason": "..."}
- {"action": "scroll", "x": 500, "y": 500, "delta": -400, "reason": "..."}
- {"action": "wait", "seconds": 10, "reason": "..."}
- {"action": "done", "summary": "Full summary of what the desktop harness answered or did"}
- {"action": "need_human", "reason": "Why human attention is needed"}"""


def _extract_json(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if not s:
        raise ValueError("Vision model returned empty response")
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    idx = 0
    while idx < len(s):
        pos = s.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = decoder.raw_decode(s, pos)
            if isinstance(obj, dict):
                candidates.append(obj)
            idx = max(pos + 1, end)
        except json.JSONDecodeError:
            idx = pos + 1
    if not candidates:
        raise ValueError(f"Vision model did not return valid JSON object: {s[:300]}")
    for obj in reversed(candidates):
        if "action" in obj:
            return obj
    return candidates[-1]


def run_computer_use_harness(
    app_name: str,
    prompt: str,
    workdir: str | None = None,
    vision_model: str | None = None,
    max_steps: int = 30,
    timeout: int = 360,
    task_id: str | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_screenshot: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Dispatch a task to a desktop AI harness via Vision-guided Windows Computer Use."""
    ensure_data_dirs()
    if SAVE_CU_SCREENSHOTS:
        CU_SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        _prune_old_screenshots(CU_SCREENSHOTS_DIR)
    _ensure_dpi_aware()

    key = app_name.lower().strip()
    spec = DESKTOP_APP_SPECS.get(key)
    if not spec:
        raise ValueError(f"Unsupported desktop harness '{app_name}'. Supported: {', '.join(DESKTOP_APP_SPECS)}")
    if not is_harness_enabled(key):
        raise RuntimeError(f"桌面端 Harness 'gui:{key}' 当前已在 GUI 中禁用，请先在 SwitchHub GUI 中激活后再派发。")

    exe = _find_exe_in_folder(spec["exe"])
    if not exe:
        raise FileNotFoundError(f"Desktop harness '{app_name}' 未安装（预期路径: {spec['exe']}）。")

    client = MagpieClient()
    vmodel = client.resolve_model(vision_model or DEFAULT_CU_VISION_MODEL)
    started = time.time()
    history_notes: list[str] = []
    screenshot_path = (CU_SCREENSHOTS_DIR / f"{task_id or int(started)}_{key}.jpg") if SAVE_CU_SCREENSHOTS else None

    with _GUI_LOCK:
        initial_prev_hwnd = win32gui.GetForegroundWindow()
        hwnd = _find_app_window(spec["title_hints"], spec["proc_hints"])
        if not hwnd:
            if on_progress:
                on_progress(f"Launching desktop app {app_name}...")
            subprocess.Popen([str(exe)], cwd=str(workdir or exe.parent))
            for _ in range(25):
                time.sleep(1.0)
                hwnd = _find_app_window(spec["title_hints"], spec["proc_hints"])
                if hwnd:
                    _unfocus_and_restore(hwnd, initial_prev_hwnd)
                    break
        if not hwnd:
            return {
                "ok": False,
                "backend": f"gui:{key}",
                "output": f"已启动 {exe.name}，但在 25 秒内未检测到主窗口。",
                "elapsed_sec": round(time.time() - started, 2),
            }

        full_prompt = prompt if not workdir else f"[工作目录: {workdir}]\n{prompt}"
        consecutive_waits = 0
        consecutive_parse_errors = 0
        prompt_submitted_step: int | None = None
        last_click_xy: tuple[float, float] | None = None
        same_click_streak = 0

        for step in range(1, max_steps + 1):
            if cancel_event and cancel_event.is_set():
                return {
                    "ok": False,
                    "cancelled": True,
                    "backend": f"gui:{key}",
                    "output": "Computer Use task cancelled.",
                    "elapsed_sec": round(time.time() - started, 2),
                }
            if time.time() - started > timeout:
                res: dict[str, Any] = {
                    "ok": False,
                    "backend": f"gui:{key}",
                    "output": f"Computer Use timed out after {timeout}s.",
                    "elapsed_sec": round(time.time() - started, 2),
                }
                if screenshot_path is not None:
                    res["screenshot"] = str(screenshot_path)
                return res

            if not win32gui.IsWindow(hwnd):
                refound = None
                for _ in range(10):
                    refound = _find_app_window(spec["title_hints"], spec["proc_hints"])
                    if refound:
                        break
                    time.sleep(0.8)
                if not refound:
                    return {
                        "ok": False,
                        "backend": f"gui:{key}",
                        "output": f"目标窗口句柄失效且未能重新定位 {key} 主窗口。",
                        "steps_used": step - 1,
                        "actions": history_notes,
                        "elapsed_sec": round(time.time() - started, 2),
                    }
                hwnd = refound

            rect = _ensure_window_unminimized(hwnd)
            jpg_bytes, img = _capture_window_jpeg(hwnd, rect, fallback_prev_hwnd=initial_prev_hwnd)
            if screenshot_path is not None:
                img.save(screenshot_path, format="JPEG", quality=85)
                if on_screenshot:
                    on_screenshot(screenshot_path.name)
            b64 = base64.b64encode(jpg_bytes).decode("ascii")

            if on_progress:
                on_progress(f"GUI Step {step}/{max_steps}: analyzing {key} window with {vmodel}...")

            submit_status = (
                f"ALREADY SUBMITTED at Step {prompt_submitted_step}. Do NOT click the input box or paste_text again unless the prompt clearly failed to appear; return 'wait' if generating or 'done' if finished."
                if prompt_submitted_step is not None
                else "NOT YET SUBMITTED."
            )
            user_text = (
                f"Target Desktop App: {spec['desc']} ({key})\n"
                f"Prompt Status: {submit_status}\n"
                f"Task to submit to this app:\n{full_prompt}\n\n"
                f"Previous actions ({len(history_notes)}):\n"
                + ("\n".join(history_notes[-6:]) if history_notes else "(none yet)")
                + "\n\nDecide the single next GUI action as JSON."
            )

            resp = client.chat_completion(
                model=vmodel,
                messages=[
                    {"role": "system", "content": CU_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_text},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                        ],
                    },
                ],
                temperature=0.1,
                timeout=120.0,
                reasoning_effort="low",
                max_tokens=1024,
            )
            raw_content = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            try:
                act = _extract_json(raw_content)
                consecutive_parse_errors = 0
            except (ValueError, json.JSONDecodeError) as parse_exc:
                consecutive_parse_errors += 1
                history_notes.append(f"Step {step}: parse_error ({str(parse_exc)[:120]})")
                if on_progress:
                    on_progress(f"GUI Step {step}: JSON parse error ({consecutive_parse_errors}/2), retrying...")
                if consecutive_parse_errors >= 2:
                    res = {
                        "ok": False,
                        "backend": f"gui:{key}",
                        "vision_model": vmodel,
                        "output": f"视觉模型连续输出无效 JSON：{parse_exc}",
                        "steps_used": step,
                        "actions": history_notes,
                        "elapsed_sec": round(time.time() - started, 2),
                    }
                    if screenshot_path is not None:
                        res["screenshot"] = str(screenshot_path)
                    return res
                time.sleep(1.0)
                continue
            atype = str(act.get("action") or "").lower()
            reason = str(act.get("reason") or "")
            history_notes.append(f"Step {step}: {atype} ({reason})")

            if on_progress:
                on_progress(f"GUI Step {step}: {atype} — {reason[:80]}")

            if atype == "done":
                res = {
                    "ok": True,
                    "backend": f"gui:{key}",
                    "vision_model": vmodel,
                    "output": str(act.get("summary") or "Completed in desktop app."),
                    "steps_used": step,
                    "actions": history_notes,
                    "elapsed_sec": round(time.time() - started, 2),
                }
                if screenshot_path is not None:
                    res["screenshot"] = str(screenshot_path)
                return res

            if atype == "need_human":
                res = {
                    "ok": False,
                    "needs_human": True,
                    "backend": f"gui:{key}",
                    "vision_model": vmodel,
                    "output": f"需要人工介入：{reason}",
                    "steps_used": step,
                    "actions": history_notes,
                    "elapsed_sec": round(time.time() - started, 2),
                }
                if screenshot_path is not None:
                    res["screenshot"] = str(screenshot_path)
                return res

            try:
                if atype == "click":
                    consecutive_waits = 0
                    nx = float(act.get("x", 500))
                    ny = float(act.get("y", 500))
                    dbl = bool(act.get("double", False))
                    if last_click_xy and abs(nx - last_click_xy[0]) <= 20 and abs(ny - last_click_xy[1]) <= 20:
                        same_click_streak += 1
                    else:
                        same_click_streak = 1
                        last_click_xy = (nx, ny)
                    if same_click_streak >= 3:
                        history_notes.append(
                            f"System Warning: repeated click near ({int(nx)}, {int(ny)}) {same_click_streak} times. Stop clicking the same spot; either paste_text, wait, scroll, or return done/need_human."
                        )
                    _with_temp_focus(hwnd, lambda r: _click_norm(r, nx, ny, dbl), fallback_prev_hwnd=initial_prev_hwnd)
                    time.sleep(0.8)
                elif atype == "paste_text":
                    consecutive_waits = 0
                    same_click_streak = 0
                    text_to_paste = str(act.get("text") or full_prompt)
                    do_submit = bool(act.get("submit", True))

                    def _do_paste(_r: tuple[int, int, int, int]) -> None:
                        prev_clip = _get_clipboard_text()
                        try:
                            _set_clipboard_text(text_to_paste)
                            time.sleep(0.15)
                            _press_hotkey(["ctrl", "v"])
                            time.sleep(0.35)
                            if do_submit:
                                _press_hotkey(["enter"])
                        finally:
                            if prev_clip is not None:
                                try:
                                    time.sleep(0.1)
                                    _set_clipboard_text(prev_clip)
                                except Exception:
                                    pass

                    _with_temp_focus(hwnd, _do_paste, fallback_prev_hwnd=initial_prev_hwnd)
                    prompt_submitted_step = step
                    time.sleep(4.0)
                elif atype == "hotkey":
                    consecutive_waits = 0
                    same_click_streak = 0
                    keys = act.get("keys") or []
                    if isinstance(keys, list) and keys:
                        str_keys = [str(k) for k in keys]
                        _with_temp_focus(hwnd, lambda _r: _press_hotkey(str_keys), fallback_prev_hwnd=initial_prev_hwnd)
                    time.sleep(0.8)
                elif atype == "scroll":
                    consecutive_waits = 0
                    same_click_streak = 0
                    nx = float(act.get("x", 500))
                    ny = float(act.get("y", 500))
                    delta = int(act.get("delta", -360))
                    _with_temp_focus(hwnd, lambda r: _scroll_norm(r, nx, ny, delta), fallback_prev_hwnd=initial_prev_hwnd)
                    time.sleep(0.8)
                elif atype == "wait":
                    consecutive_waits += 1
                    same_click_streak = 0
                    base_secs = float(act.get("seconds", 8))
                    adaptive = min(20.0, max(base_secs, 5.0 + consecutive_waits * 3.0))
                    time.sleep(adaptive)
                else:
                    time.sleep(1.5)
            except RuntimeError as fg_exc:
                res = {
                    "ok": False,
                    "needs_human": True,
                    "backend": f"gui:{key}",
                    "vision_model": vmodel,
                    "output": f"前台窗口校验失败，已中止输入以防误触：{fg_exc}",
                    "steps_used": step,
                    "actions": history_notes,
                    "elapsed_sec": round(time.time() - started, 2),
                }
                if screenshot_path is not None:
                    res["screenshot"] = str(screenshot_path)
                return res

        res = {
            "ok": False,
            "backend": f"gui:{key}",
            "vision_model": vmodel,
            "output": "已达到最大 GUI 步数，任务可能仍在桌面端继续执行，请查看最后截图或桌面应用窗口。",
            "steps_used": max_steps,
            "actions": history_notes,
            "elapsed_sec": round(time.time() - started, 2),
        }
        if screenshot_path is not None:
            res["screenshot"] = str(screenshot_path)
        return res
