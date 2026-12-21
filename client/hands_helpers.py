"""Native Windows desktop automation helpers for hermes-hands.

Uses Win32 ctypes (zero compiled dependencies for mouse/keyboard/windows),
Pillow for screenshots, and optional `uiautomation` for reading the Windows UI tree.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import uuid
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        # Per-monitor DPI aware v2 so coordinates match real pixels 1:1
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_RIGHTDOWN = 0x0008
    MOUSEEVENTF_RIGHTUP = 0x0010
    MOUSEEVENTF_MIDDLEDOWN = 0x0020
    MOUSEEVENTF_MIDDLEUP = 0x0040
    MOUSEEVENTF_WHEEL = 0x0800

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]

VK_MAP: Dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23,
    "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2, "mediaplaypause": 0xB3,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)


def has_uiautomation() -> bool:
    try:
        import uiautomation  # noqa: F401
        return True
    except Exception:
        return False


def screen_size() -> Tuple[int, int]:
    if IS_WINDOWS:
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    from PIL import ImageGrab
    img = ImageGrab.grab()
    return img.size


def wait(seconds: float) -> None:
    time.sleep(max(0.0, float(seconds)))


def windows() -> List[Dict[str, Any]]:
    if not IS_WINDOWS:
        return []
    result: List[Dict[str, Any]] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def enum_cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        rect = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if rect.right - rect.left <= 0 or rect.bottom - rect.top <= 0:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        result.append({
            "hwnd": int(hwnd),
            "title": title,
            "pid": int(pid.value),
            "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
        })
        return True

    user32.EnumWindows(enum_cb, 0)
    return result


def active_window() -> Dict[str, Any]:
    if not IS_WINDOWS:
        return {}
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {}
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, length + 1)
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {
        "hwnd": int(hwnd),
        "title": buf.value.strip(),
        "pid": int(pid.value),
        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
    }


def focus_window(title_substring: str) -> bool:
    if not IS_WINDOWS or not title_substring:
        return False
    needle = title_substring.lower()
    for w in windows():
        if needle in w["title"].lower():
            hwnd = wt.HWND(w["hwnd"])
            # SW_RESTORE = 9 if minimized
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.1)
            return True
    return False


def screen(max_items: int = 80) -> List[Dict[str, Any]]:
    """Read visible UI elements of the foreground window via UIAutomation."""
    if not IS_WINDOWS:
        return []
    try:
        import uiautomation as auto

        root = auto.GetForegroundControl()
        if not root:
            return windows()[:max_items]

        items: List[Dict[str, Any]] = []
        queue = [(root, 0)]
        while queue and len(items) < max_items:
            ctrl, depth = queue.pop(0)
            if depth > 7:
                continue
            try:
                name = (ctrl.Name or "").strip()
                ctype = ctrl.ControlTypeName or ""
                r = ctrl.BoundingRectangle
                w = r.right - r.left
                h = r.bottom - r.top
                if name and w > 2 and h > 2:
                    items.append({
                        "name": name[:120],
                        "type": ctype.replace("Control", ""),
                        "rect": [int(r.left), int(r.top), int(r.right), int(r.bottom)],
                        "center": [int((r.left + r.right) // 2), int((r.top + r.bottom) // 2)],
                    })
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue
        return items
    except Exception:
        return windows()[:max_items]


def move(x: int, y: int) -> None:
    if IS_WINDOWS:
        user32.SetCursorPos(int(x), int(y))


def move_rel(dx: int, dy: int, steps: int = 1, duration: float = 0.0) -> None:
    """Relative mouse movement via Win32 SendInput (works in 3D games / locked-cursor apps)."""
    if not IS_WINDOWS:
        return
    steps = max(1, int(steps))
    total_dx = int(dx)
    total_dy = int(dy)
    acc_x = 0.0
    acc_y = 0.0
    sent_x = 0
    sent_y = 0
    step_delay = max(0.0, float(duration)) / steps if duration > 0 else 0.0

    for i in range(1, steps + 1):
        target_x = round(total_dx * (i / steps))
        target_y = round(total_dy * (i / steps))
        step_dx = int(target_x - sent_x)
        step_dy = int(target_y - sent_y)
        sent_x += step_dx
        sent_y += step_dy
        if step_dx != 0 or step_dy != 0:
            inp = INPUT(
                type=INPUT_MOUSE,
                mi=MOUSEINPUT(dx=step_dx, dy=step_dy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0),
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if step_delay > 0 and i < steps:
            time.sleep(step_delay)


def click(x: int, y: int, button: str = "left") -> None:
    if not IS_WINDOWS:
        return
    move(x, y)
    time.sleep(0.02)
    b = (button or "left").lower()
    if b == "right":
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif b == "middle":
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    user32.mouse_event(down, 0, 0, 0, 0)
    time.sleep(0.02)
    user32.mouse_event(up, 0, 0, 0, 0)


def double_click(x: int, y: int) -> None:
    click(x, y, "left")
    time.sleep(0.06)
    click(x, y, "left")


def right_click(x: int, y: int) -> None:
    click(x, y, "right")


def drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.25) -> None:
    if not IS_WINDOWS:
        return
    move(x1, y1)
    time.sleep(0.03)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    steps = max(4, int(duration * 40))
    for i in range(1, steps + 1):
        t = i / steps
        move(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
        time.sleep(duration / steps)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def scroll(clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
    if not IS_WINDOWS:
        return
    if x is not None and y is not None:
        move(x, y)
        time.sleep(0.02)
    user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(clicks) * 120, 0)


def _resolve_vk(key: str) -> int:
    k = key.strip().lower()
    vk = VK_MAP.get(k)
    if vk is None:
        raise ValueError(f"Unknown key: {key}")
    return vk


def _send_vk(vk: int, key_up: bool = False) -> None:
    scan = user32.MapVirtualKeyW(vk, 0)
    inp = INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP if key_up else 0, time=0, dwExtraInfo=0),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def key_down(key: str) -> None:
    if not IS_WINDOWS:
        return
    _send_vk(_resolve_vk(key), False)


def key_up(key: str) -> None:
    if not IS_WINDOWS:
        return
    _send_vk(_resolve_vk(key), True)


def hold_key(key: str, ms: int = 300) -> None:
    if not IS_WINDOWS:
        return
    vk = _resolve_vk(key)
    _send_vk(vk, False)
    try:
        time.sleep(max(0, int(ms)) / 1000.0)
    finally:
        _send_vk(vk, True)


def press(key: str) -> None:
    if not IS_WINDOWS:
        return
    vk = _resolve_vk(key)
    _send_vk(vk, False)
    time.sleep(0.02)
    _send_vk(vk, True)


def hotkey(*keys: str) -> None:
    if not IS_WINDOWS or not keys:
        return
    vks = []
    for k in keys:
        vk = VK_MAP.get(k.strip().lower())
        if vk is None:
            raise ValueError(f"Unknown key in hotkey: {k}")
        vks.append(vk)
    for vk in vks:
        _send_vk(vk, False)
        time.sleep(0.015)
    for vk in reversed(vks):
        _send_vk(vk, True)
        time.sleep(0.015)


def type_text(text: str) -> None:
    """Type arbitrary Unicode text via Win32 SendInput KEYEVENTF_UNICODE."""
    if not IS_WINDOWS or not text:
        return
    for ch in text:
        if ch == "\n":
            press("enter")
            continue
        code = ord(ch)
        down = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0))
        up = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0))
        arr = (INPUT * 2)(down, up)
        user32.SendInput(2, arr, ctypes.sizeof(INPUT))
        time.sleep(0.005)


def open_app(target: str) -> None:
    if IS_WINDOWS:
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen([target])


def clipboard_get() -> str:
    if not IS_WINDOWS:
        return ""
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", "Get-Clipboard"],
        capture_output=True, text=True, timeout=5,
    )
    return res.stdout.rstrip("\r\n")


def clipboard_set(text: str) -> None:
    if not IS_WINDOWS:
        return
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
        input=text, text=True, timeout=5,
    )


def _resolve_xy(x: float, y: float) -> Tuple[int, int]:
    fx, fy = float(x), float(y)
    if 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0:
        w, h = screen_size()
        return int(fx * max(1, w - 1)), int(fy * max(1, h - 1))
    return int(fx), int(fy)


def run_chunk(actions: List[Dict[str, Any]], keep_held: bool = False) -> int:
    """Execute a Lumine 2-style action chunk locally with tight timing and safe key release."""
    held_vks: List[int] = []
    executed = 0
    try:
        for act in actions:
            kind = str(act.get("type", "")).lower()
            if kind == "wait":
                time.sleep(max(0, int(act.get("ms", 100))) / 1000.0)
            elif kind == "key_tap":
                vk = _resolve_vk(str(act.get("key", "")))
                if IS_WINDOWS:
                    _send_vk(vk, False)
                    time.sleep(max(10, int(act.get("ms", 50))) / 1000.0)
                    _send_vk(vk, True)
            elif kind == "key_hold":
                hold_key(str(act.get("key", "")), ms=max(20, int(act.get("ms", 300))))
            elif kind == "key_down":
                vk = _resolve_vk(str(act.get("key", "")))
                if IS_WINDOWS:
                    _send_vk(vk, False)
                    if vk not in held_vks:
                        held_vks.append(vk)
            elif kind == "key_up":
                vk = _resolve_vk(str(act.get("key", "")))
                if IS_WINDOWS:
                    _send_vk(vk, True)
                if vk in held_vks:
                    held_vks.remove(vk)
            elif kind == "mouse_move":
                px, py = _resolve_xy(act.get("x", 0.5), act.get("y", 0.5))
                move(px, py)
            elif kind == "mouse_move_rel":
                move_rel(
                    int(act.get("dx", 0)),
                    int(act.get("dy", 0)),
                    steps=int(act.get("steps", 1)),
                    duration=max(0, int(act.get("ms", 0))) / 1000.0,
                )
            elif kind == "mouse_click":
                btn = str(act.get("button", "left")).lower()
                if "x" in act and "y" in act:
                    px, py = _resolve_xy(act["x"], act["y"])
                    click(px, py, button=btn)
                elif IS_WINDOWS:
                    if btn == "right":
                        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
                    elif btn == "middle":
                        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
                    else:
                        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
                    user32.mouse_event(down, 0, 0, 0, 0)
                    time.sleep(0.02)
                    user32.mouse_event(up, 0, 0, 0, 0)
            elif kind == "scroll":
                px = py = None
                if "x" in act and "y" in act:
                    px, py = _resolve_xy(act["x"], act["y"])
                scroll(int(act.get("clicks", 0)), x=px, y=py)
            elif kind == "type_text":
                type_text(str(act.get("text", "")))
            executed += 1
    finally:
        if not keep_held and IS_WINDOWS:
            for vk in reversed(held_vks):
                try:
                    _send_vk(vk, True)
                except Exception:
                    pass
    return executed


# ---------------------------------------------------------------------------
# Background processes
#
# shell() is blocking and capped at 30 s, so long jobs (renders, encodes,
# installers) used to need Start-Process + a hand-written log file + manual
# polling. These helpers keep the job registry on disk so it survives across
# hands_exec calls (and even a node restart).
# ---------------------------------------------------------------------------

_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _bg_dir() -> str:
    d = os.path.join(tempfile.gettempdir(), "hermes-hands-bg")
    os.makedirs(d, exist_ok=True)
    return d


def _bg_index_path() -> str:
    return os.path.join(_bg_dir(), "index.json")


def _bg_load() -> Dict[str, Dict[str, Any]]:
    try:
        with open(_bg_index_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _bg_save(data: Dict[str, Dict[str, Any]]) -> None:
    try:
        path = _bg_index_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            kernel32.OpenProcess.restype = wt.HANDLE
            kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
            kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
            kernel32.CloseHandle.argtypes = [wt.HANDLE]
            handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                code = wt.DWORD(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == _STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _bg_tail(path: str, lines: int = 40, max_bytes: int = 20000) -> str:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(-max_bytes, os.SEEK_END)
            raw = fh.read()
        text = raw.decode("utf-8", "replace")
        parts = text.splitlines()
        return "\n".join(parts[-max(1, int(lines)):])
    except Exception:
        return ""


def bg_start(cmd: str, name: Optional[str] = None, cwd: Optional[str] = None) -> Dict[str, Any]:
    """Run a command detached and return a handle for bg_status/bg_wait/bg_kill.

    Output (stdout+stderr) is appended to a log file; the exit code is written
    to a sidecar file so it can be read even after the process is gone.
    """
    job_id = (name or ("bg-" + uuid.uuid4().hex[:8])).strip()
    log_path = os.path.join(_bg_dir(), job_id + ".log")
    exit_path = os.path.join(_bg_dir(), job_id + ".exit")
    for p in (log_path, exit_path):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass

    out = open(log_path, "ab")
    try:
        if IS_WINDOWS:
            q_exit = exit_path.replace("'", "''")
            wrapped = (
                "$ErrorActionPreference='Continue'; & { " + cmd + " }; "
                "$ec=$LASTEXITCODE; if($null -eq $ec){$ec=0}; "
                "Set-Content -LiteralPath '" + q_exit + "' -Value $ec"
            )
            argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", wrapped]
            flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
            proc = subprocess.Popen(
                argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=flags, close_fds=True,
            )
        else:
            q_exit = exit_path.replace("'", "'\\''")
            wrapped = cmd + "; echo $? > '" + q_exit + "'"
            proc = subprocess.Popen(
                ["sh", "-c", wrapped], cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True,
            )
    finally:
        out.close()

    data = _bg_load()
    data[job_id] = {
        "id": job_id,
        "pid": int(proc.pid),
        "cmd": cmd,
        "cwd": cwd or os.getcwd(),
        "log": log_path,
        "exit_file": exit_path,
        "started": time.time(),
    }
    _bg_save(data)
    return {"id": job_id, "pid": int(proc.pid), "log": log_path, "running": True}


def bg_status(job_id: str, tail_lines: int = 40) -> Dict[str, Any]:
    data = _bg_load()
    job = data.get(job_id)
    if not job:
        return {"ok": False, "error": f"unknown job '{job_id}'", "known": sorted(data.keys())}
    pid = int(job.get("pid") or 0)
    running = _pid_alive(pid)
    exit_code: Optional[int] = None
    if not running:
        try:
            with open(job["exit_file"], "r", encoding="utf-8", errors="replace") as fh:
                raw = fh.read().strip()
            exit_code = int(raw.splitlines()[-1]) if raw else None
        except Exception:
            exit_code = None
    return {
        "ok": True,
        "id": job_id,
        "pid": pid,
        "running": running,
        "exit_code": exit_code,
        "elapsed_s": round(time.time() - float(job.get("started") or time.time()), 1),
        "log": job.get("log"),
        "tail": _bg_tail(job.get("log") or "", tail_lines),
    }


def bg_wait(job_id: str, timeout: float = 60.0, poll: float = 0.25) -> Dict[str, Any]:
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        st = bg_status(job_id, tail_lines=20)
        if not st.get("ok") or not st.get("running"):
            return st
        if time.time() >= deadline:
            st["timed_out"] = True
            return st
        time.sleep(max(0.05, float(poll)))


def bg_log(job_id: str, lines: int = 200) -> Dict[str, Any]:
    data = _bg_load()
    job = data.get(job_id)
    if not job:
        return {"ok": False, "error": f"unknown job '{job_id}'"}
    return {"ok": True, "id": job_id, "log": job.get("log"), "tail": _bg_tail(job.get("log") or "", lines, 200000)}


def bg_kill(job_id: str) -> Dict[str, Any]:
    data = _bg_load()
    job = data.get(job_id)
    if not job:
        return {"ok": False, "error": f"unknown job '{job_id}'"}
    pid = int(job.get("pid") or 0)
    killed = False
    if pid and _pid_alive(pid):
        try:
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                               capture_output=True, text=True, timeout=20)
            else:
                os.kill(pid, 15)
            killed = True
        except Exception as exc:
            return {"ok": False, "id": job_id, "pid": pid, "error": str(exc)}
    return {"ok": True, "id": job_id, "pid": pid, "killed": killed,
            "running": _pid_alive(pid)}


def bg_list() -> List[Dict[str, Any]]:
    data = _bg_load()
    rows = []
    for job_id in sorted(data.keys()):
        st = bg_status(job_id, tail_lines=0)
        rows.append({k: st.get(k) for k in ("id", "pid", "running", "exit_code", "elapsed_s")})
    return rows


# ---------------------------------------------------------------------------
# UI Automation (element search instead of blind coordinates)
# ---------------------------------------------------------------------------

def _uia():
    try:
        import uiautomation as auto  # type: ignore
        return auto
    except Exception:
        return None


def _uia_init() -> None:
    """Initialise COM for the calling thread.

    hands_exec runs code on a worker thread, not the process main thread, so
    UI Automation raises 'CoInitialize has not been called' unless COM is set
    up first. S_FALSE / RPC_E_CHANGED_MODE are fine and ignored.
    """
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    except Exception:
        pass


def _ctrl_kind(auto: Any, control_type: Optional[str]) -> Any:
    if not control_type:
        return None
    name = str(control_type).strip()
    if not name.lower().endswith("control"):
        name += "Control"
    return getattr(auto, name, None)


def _rect_of(ctrl: Any) -> Dict[str, Any]:
    try:
        r = ctrl.BoundingRectangle
        left, top, right, bottom = int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        return {}
    return {
        "left": left, "top": top, "right": right, "bottom": bottom,
        "center": [(left + right) // 2, (top + bottom) // 2],
    }


def _find_controls(
    name: Optional[str] = None,
    subname: Optional[str] = None,
    control_type: Optional[str] = None,
    window: Optional[str] = None,
    depth: int = 10,
    limit: int = 20,
    timeout: float = 2.0,
) -> List[Any]:
    """Traverse the UI tree and return matching control objects.

    Uses GetChildren() BFS instead of Control(foundIndex=...): the latter
    returns nothing for generic searches on this uiautomation build, while
    child traversal works reliably.
    """
    auto = _uia()
    if auto is None:
        raise RuntimeError("uiautomation is not installed on this PC (pip install uiautomation)")
    _uia_init()

    wanted_type = None
    if control_type:
        t = str(control_type).strip().lower()
        wanted_type = t if t.endswith("control") else t + "control"

    root = None
    if window:
        wc = auto.WindowControl(searchDepth=2, SubName=window)
        if wc.Exists(maxSearchSeconds=max(0.5, float(timeout))):
            root = wc
    if root is None:
        root = auto.GetRootControl()

    want_name = (name or "").strip().lower() or None
    want_sub = (subname or "").strip().lower() or None
    deadline = time.time() + max(0.3, float(timeout))
    results: List[Any] = []
    cap = max(1, int(limit))

    def matches(ctrl: Any) -> bool:
        try:
            cname = ctrl.Name or ""
        except Exception:
            cname = ""
        if want_name is not None and cname.strip().lower() != want_name:
            return False
        if want_sub is not None and want_sub not in cname.lower():
            return False
        if wanted_type is not None:
            try:
                ctype = (ctrl.ControlTypeName or "").lower()
            except Exception:
                ctype = ""
            if ctype != wanted_type:
                return False
        return True

    def walk(ctrl: Any, remaining: int) -> None:
        if len(results) >= cap or remaining <= 0:
            return
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for child in children:
            if matches(child):
                results.append(child)
                if len(results) >= cap:
                    return
            walk(child, remaining - 1)

    while True:
        results.clear()
        walk(root, max(1, int(depth)))
        if results or time.time() >= deadline:
            break
        time.sleep(0.15)
    return results


def _describe(ctrl: Any) -> Dict[str, Any]:
    try:
        info: Dict[str, Any] = {
            "name": ctrl.Name,
            "type": ctrl.ControlTypeName,
            "automation_id": ctrl.AutomationId,
            "class": ctrl.ClassName,
            "enabled": bool(ctrl.IsEnabled),
            "offscreen": bool(ctrl.IsOffscreen),
        }
    except Exception:
        info = {}
    info.update(_rect_of(ctrl))
    return info


def find_elements(
    name: Optional[str] = None,
    subname: Optional[str] = None,
    control_type: Optional[str] = None,
    window: Optional[str] = None,
    depth: int = 10,
    limit: int = 20,
    timeout: float = 2.0,
) -> List[Dict[str, Any]]:
    """Find UI elements by exact name, name substring, and/or control type."""
    return [
        _describe(c)
        for c in _find_controls(
            name=name, subname=subname, control_type=control_type, window=window,
            depth=depth, limit=limit, timeout=timeout,
        )
    ]


def click_element(
    name: Optional[str] = None,
    subname: Optional[str] = None,
    control_type: Optional[str] = None,
    window: Optional[str] = None,
    depth: int = 10,
    timeout: float = 3.0,
) -> Dict[str, Any]:
    """Click an element by its UI Automation identity instead of a coordinate."""
    hits = _find_controls(name=name, subname=subname, control_type=control_type,
                          window=window, depth=depth, limit=1, timeout=timeout)
    if not hits:
        return {"ok": False, "error": "element not found",
                "query": {"name": name, "subname": subname, "type": control_type, "window": window}}
    target = hits[0]
    info = _describe(target)
    try:
        target.Click()
        return {"ok": True, "method": "uia", "clicked": info}
    except Exception:
        pass
    center = info.get("center")
    if not center:
        return {"ok": False, "error": "element has no bounding rectangle", "element": info}
    if window:
        focus_window(window)
        time.sleep(0.15)
    click(int(center[0]), int(center[1]))
    return {"ok": True, "method": "coordinate", "clicked": info}


def set_element_value(
    value: str,
    name: Optional[str] = None,
    subname: Optional[str] = None,
    control_type: Optional[str] = None,
    window: Optional[str] = None,
    depth: int = 10,
    timeout: float = 3.0,
) -> Dict[str, Any]:
    """Set an element's value through the UI Automation ValuePattern."""
    hits = _find_controls(name=name, subname=subname, control_type=control_type,
                          window=window, depth=depth, limit=1, timeout=timeout)
    if not hits:
        return {"ok": False, "error": "element not found"}
    target = hits[0]
    try:
        target.GetValuePattern().SetValue(str(value))
        return {"ok": True, "method": "value_pattern", "element": _describe(target), "value": value}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "element": _describe(target)}


def wait_element(
    name: Optional[str] = None,
    subname: Optional[str] = None,
    control_type: Optional[str] = None,
    window: Optional[str] = None,
    depth: int = 10,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Poll until a matching element appears."""
    deadline = time.time() + max(0.1, float(timeout))
    while True:
        hits = _find_controls(name=name, subname=subname, control_type=control_type,
                              window=window, depth=depth, limit=1, timeout=0.5)
        if hits:
            return {"ok": True, "found": True, "element": _describe(hits[0])}
        if time.time() >= deadline:
            return {"ok": True, "found": False,
                    "query": {"name": name, "subname": subname, "type": control_type, "window": window}}
        time.sleep(0.25)


# ---------------------------------------------------------------------------
# Direct file ops (NOCA-style target filesystem helpers)
# ---------------------------------------------------------------------------

def _expand_path(path: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(str(path))))


def read_file(path: str, max_bytes: int = 200_000, encoding: str = "utf-8") -> str:
    """Read a text file directly without spawning PowerShell."""
    abs_path = _expand_path(path)
    limit = max(1, int(max_bytes))
    with open(abs_path, "rb") as fh:
        raw = fh.read(limit + 1)
    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
    text = raw.decode(encoding, errors="replace")
    if truncated:
        text += "\n... [truncated]"
    return text


def write_file(path: str, content: str, append: bool = False, encoding: str = "utf-8") -> Dict[str, Any]:
    """Write or append a text file directly, creating parent directories if needed."""
    abs_path = _expand_path(path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    data = str(content).encode(encoding)
    mode = "ab" if append else "wb"
    with open(abs_path, mode) as fh:
        fh.write(data)
    return {"ok": True, "path": abs_path, "bytes": len(data)}


def list_dir(path: str = ".", limit: int = 200) -> List[Dict[str, Any]]:
    """List directory entries with name, is_dir, and size."""
    abs_path = _expand_path(path)
    max_items = max(1, int(limit))
    entries: List[Dict[str, Any]] = []
    with os.scandir(abs_path) as it:
        for entry in it:
            if len(entries) >= max_items:
                break
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                size = 0 if is_dir else int(entry.stat(follow_symlinks=False).st_size)
            except Exception:
                is_dir = False
                size = 0
            entries.append({"name": entry.name, "is_dir": is_dir, "size": size})
    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    return entries


# ---------------------------------------------------------------------------
# Browser controller via CDP (Chrome DevTools Protocol)
#
# Launch Chrome/Edge with --remote-debugging-port=9222 to control tabs via
# DOM/JS instead of guessing screenshot coordinates. Zero extra dependencies:
# uses stdlib urllib + websockets (already in requirements.txt).
# ---------------------------------------------------------------------------

def _cdp_http_json(port: int, path: str, timeout: float = 3.0) -> Any:
    url = f"http://127.0.0.1:{int(port)}{path}"
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def cdp_tabs(port: int = 9222) -> List[Dict[str, Any]]:
    """List open page tabs exposed by a Chromium DevTools port."""
    targets = _cdp_http_json(port, "/json/list")
    tabs: List[Dict[str, Any]] = []
    for t in targets:
        if not isinstance(t, dict) or t.get("type") != "page":
            continue
        ws_url = t.get("webSocketDebuggerUrl")
        if not ws_url:
            continue
        tabs.append({
            "id": str(t.get("id", "")),
            "title": str(t.get("title", "")),
            "url": str(t.get("url", "")),
            "ws_url": str(ws_url),
        })
    return tabs


def _cdp_resolve_ws(tab: Optional[str], port: int) -> str:
    tabs = cdp_tabs(port=port)
    if not tabs:
        raise RuntimeError(f"No CDP page tabs found on 127.0.0.1:{port} (start browser with --remote-debugging-port={port}).")
    if not tab:
        return tabs[0]["ws_url"]
    needle = str(tab).lower()
    for t in tabs:
        if t["id"].lower() == needle or needle in t["title"].lower() or needle in t["url"].lower():
            return t["ws_url"]
    raise RuntimeError(f"No CDP tab matching {tab!r} on port {port}.")


def _cdp_call(ws_url: str, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 10.0) -> Dict[str, Any]:
    from websockets.sync.client import connect

    payload = json.dumps({"id": 1, "method": method, "params": params or {}})
    deadline = time.time() + max(1.0, float(timeout))
    with connect(ws_url, open_timeout=timeout, close_timeout=2, max_size=8 * 1024 * 1024) as ws:
        ws.send(payload)
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(f"CDP call '{method}' timed out.")
            raw = ws.recv(timeout=remaining)
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(f"CDP error in '{method}': {msg['error']}")
                return msg.get("result", {})


def cdp_eval(
    js: str,
    tab: Optional[str] = None,
    port: int = 9222,
    await_promise: bool = True,
    timeout: float = 10.0,
) -> Any:
    """Evaluate JavaScript in a Chromium tab via CDP Runtime.evaluate."""
    ws_url = _cdp_resolve_ws(tab, port)
    res = _cdp_call(
        ws_url,
        "Runtime.evaluate",
        {"expression": str(js), "returnByValue": True, "awaitPromise": bool(await_promise)},
        timeout=timeout,
    )
    if "exceptionDetails" in res:
        det = res["exceptionDetails"]
        desc = det.get("exception", {}).get("description") or det.get("text") or str(det)
        raise RuntimeError(f"JS exception: {desc}")
    return res.get("result", {}).get("value")


def cdp_navigate(url: str, tab: Optional[str] = None, port: int = 9222, wait_sec: float = 1.0) -> Dict[str, Any]:
    """Navigate a Chromium tab to a URL via CDP Page.navigate."""
    ws_url = _cdp_resolve_ws(tab, port)
    res = _cdp_call(ws_url, "Page.navigate", {"url": str(url)})
    if wait_sec and wait_sec > 0:
        time.sleep(float(wait_sec))
    return res


def cdp_click(selector: str, tab: Optional[str] = None, port: int = 9222) -> Dict[str, Any]:
    """Scroll an element into view and click it via DOM querySelector."""
    sel_json = json.dumps(str(selector))
    js = (
        f"(() => {{ const el = document.querySelector({sel_json}); "
        "if (!el) return {ok: false, error: 'selector not found'}; "
        "el.scrollIntoView({block: 'center', inline: 'center'}); "
        "el.click(); "
        "return {ok: true, tag: el.tagName, text: (el.innerText || el.value || '').slice(0, 120)}; })()"
    )
    return cdp_eval(js, tab=tab, port=port, await_promise=False)


def cdp_text(selector: str = "body", tab: Optional[str] = None, port: int = 9222, max_chars: int = 12000) -> str:
    """Extract innerText of a DOM element via CDP."""
    sel_json = json.dumps(str(selector))
    limit = max(1, int(max_chars))
    js = (
        f"(() => {{ const el = document.querySelector({sel_json}); "
        f"if (!el) return ''; return (el.innerText || '').slice(0, {limit}); }})()"
    )
    val = cdp_eval(js, tab=tab, port=port, await_promise=False)
    return str(val or "")


_READ_ONLY_BLOCKED = {
    "move", "move_rel", "click", "double_click", "right_click", "drag", "scroll",
    "press", "key_down", "key_up", "hold_key", "hotkey", "type_text", "run_chunk",
    "open_app", "clipboard_set", "shell", "bg_start", "bg_kill",
    "click_element", "click_mark", "set_element_value", "write_file",
    "cdp_navigate", "cdp_click", "cdp_eval",
}


# ---------------------------------------------------------------------------
# Set-of-Marks perception
# ---------------------------------------------------------------------------

_INTERACTIVE_TYPES = (
    "Button", "Edit", "ComboBox", "CheckBox", "RadioButton", "TabItem",
    "ListItem", "MenuItem", "Hyperlink", "Slider", "Spinner", "TreeItem",
    "DataItem", "SplitButton", "Thumb", "HeaderItem", "Document",
)
_LAST_MARKS: Dict[int, Dict[str, Any]] = {}


def _collect_ui(window: Optional[str] = None, depth: int = 8, limit: int = 48,
                timeout: float = 1.5) -> List[Dict[str, Any]]:
    """Collect on-screen actionable UI elements (foreground or a named window)."""
    auto = _uia()
    if auto is None:
        return []
    _uia_init()
    if window:
        wc = auto.WindowControl(searchDepth=2, SubName=window)
        if not wc.Exists(maxSearchSeconds=max(0.3, float(timeout))):
            return []
        root = wc
    else:
        try:
            root = auto.GetForegroundControl()
        except Exception:
            root = None
        if root is None:
            try:
                root = auto.GetRootControl()
            except Exception:
                return []

    found: List[Dict[str, Any]] = []
    budget = max(1, int(limit)) * 4

    def walk(ctrl: Any, remaining: int) -> None:
        if len(found) >= budget or remaining <= 0:
            return
        try:
            kids = ctrl.GetChildren()
        except Exception:
            return
        for ch in kids:
            try:
                name = (ch.Name or "").strip()
                ctype = (ch.ControlTypeName or "").replace("Control", "")
                r = ch.BoundingRectangle
                x0, y0, x1, y1 = int(r.left), int(r.top), int(r.right), int(r.bottom)
                w, h = x1 - x0, y1 - y0
                if (name or ctype in _INTERACTIVE_TYPES) and w >= 6 and h >= 6 and w < 6000 and h < 4000:
                    found.append({
                        "name": name[:120], "type": ctype,
                        "rect": [x0, y0, x1, y1], "center": [(x0 + x1) // 2, (y0 + y1) // 2],
                    })
                    if len(found) >= budget:
                        return
            except Exception:
                pass
            walk(ch, remaining - 1)

    walk(root, max(1, int(depth)))
    sw, sh = screen_size()
    out: List[Dict[str, Any]] = []
    seen = set()
    for it in found:
        x0, y0, x1, y1 = it["rect"]
        if x1 <= 0 or y1 <= 0 or x0 >= sw or y0 >= sh:
            continue
        key = (x0 // 4, y0 // 4, x1 // 4, y1 // 4)
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    out.sort(key=lambda it: (it["rect"][1], it["rect"][0]))
    return out[:max(1, int(limit))]



# ---------------------------------------------------------------------------
# Fuzzy target resolution (Echo/Freefall resolve.py scoring port)
# ---------------------------------------------------------------------------

_GENERIC_UI = {
    "the", "a", "an", "of", "to", "in", "on", "at", "and", "or", "for", "with",
    "button", "btn", "tombol", "field", "kolom", "box", "kotak", "menu", "item",
    "tab", "klik", "click", "press", "pilih", "select", "open", "buka", "window",
    "jendela", "screen", "layar", "icon", "ikon", "link", "tautan",
}
_INTERACTIVE_NAMES_LOWER = {
    "button", "edit", "combobox", "checkbox", "radiobutton", "hyperlink",
    "tabitem", "listitem", "menuitem", "treeitem", "slider", "spinner",
}


def _fz_words(text: Any) -> List[str]:
    try:
        t = str(text or "").lower()
        s = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    except Exception:
        s = str(text or "").lower()
    return [w for w in re.split(r"[^a-z0-9]+", s) if w]


def _fz_credit(w: str, cw: set) -> float:
    if w in cw:
        return 1.0
    for x in cw:
        if len(x) > 2 and (x.startswith(w) or w.startswith(x)):
            return 1.0
    if len(w) >= 4:
        for x in cw:
            if len(x) >= 4 and abs(len(x) - len(w)) <= 2:
                try:
                    if SequenceMatcher(None, w, x).ratio() >= 0.86:
                        return 0.85
                except Exception:
                    pass
    return 0.0


def _score_el(target_words: List[str], el: Dict[str, Any]) -> float:
    cw = set(_fz_words(str(el.get("name") or "") + " " + str(el.get("type") or "")))
    sig = [w for w in target_words if w not in _GENERIC_UI]
    if sig:
        hit = sum(_fz_credit(w, cw) for w in sig)
        if hit <= 0.0:
            return 0.0
        need = 0.75 if len(sig) >= 3 else 0.85
        if (hit / len(sig)) < need:
            return 0.0
    elif len(target_words) >= 2:
        if sum(_fz_credit(w, cw) for w in target_words) < len(target_words) - 0.15:
            return 0.0
    hit = sum(_fz_credit(w, cw) for w in target_words)
    s = hit / max(1, len(target_words))
    if str(el.get("type") or "").lower() in _INTERACTIVE_NAMES_LOWER:
        s = min(1.0, s + 0.05)
    r = el.get("rect") or [0, 0, 0, 0]
    if len(r) != 4 or r[2] - r[0] <= 0 or r[3] - r[1] <= 0:
        return 0.0
    return min(s, 1.0)


def resolve_target(text: str, window: Optional[str] = None, control_type: Optional[str] = None,
                   depth: int = 8, limit: int = 30, threshold: float = 0.5) -> Dict[str, Any]:
    """Resolve a loose description ("tombol simpan", "search field") to the best UI element.

    Port of Echo/Freefall resolve.py AX scoring: token credit over distinguishing
    words; generic UI words alone never match; interactive types get a bonus.
    Returns best + candidates with score, rect and center.
    """
    target_words = _fz_words(text)
    els = _collect_ui(window=window, depth=depth, limit=max(1, int(limit)))
    if control_type:
        ct = str(control_type).strip().lower()
        ct = ct[:-7] if ct.endswith("control") else ct
        typed = [e for e in els if str(e.get("type") or "").lower() == ct]
        if typed:
            els = typed
    scored = []
    for el in els:
        sc = _score_el(target_words, el)
        if sc >= float(threshold):
            scored.append((sc, el))
    scored.sort(key=lambda p: (-p[0], p[1].get("rect", [0, 0])[1], p[1].get("rect", [0, 0])[0]))
    cands = [dict(el, score=round(sc, 3)) for sc, el in scored[:5]]
    return {"ok": True, "matched": bool(cands), "best": cands[0] if cands else None,
            "candidates": cands, "query": text, "scanned": len(els)}


def make_exec_namespace(screenshot_sink: List[str], allow_shell: bool = True, read_only: bool = False) -> Dict[str, Any]:
    def _grab_image(region: Optional[List[int]] = None):
        from PIL import Image, ImageGrab

        bbox = tuple(int(v) for v in region) if region and len(region) == 4 else None
        try:
            import mss

            with mss.mss() as sct:
                if bbox:
                    mon = {"left": bbox[0], "top": bbox[1], "width": max(1, bbox[2] - bbox[0]), "height": max(1, bbox[3] - bbox[1])}
                else:
                    mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(mon)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            img = ImageGrab.grab(bbox=bbox)
            return img.convert("RGB") if img.mode != "RGB" else img

    def screenshot(region: Optional[List[int]] = None, max_width: int = 1280, quality: int = 80) -> str:
        img = _grab_image(region)
        if max_width and img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        screenshot_sink.append(b64)
        return f"screenshot captured ({img.width}x{img.height})"

    def screenshot_fast(region: Optional[List[int]] = None, max_width: int = 1280, quality: int = 72) -> str:
        from PIL import Image

        img = _grab_image(region)
        if max_width and img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        screenshot_sink.append(b64)
        return f"fast screenshot captured ({img.width}x{img.height})"

    def screenshot_burst(
        count: int = 3,
        interval: float = 0.2,
        region: Optional[List[int]] = None,
        max_width: int = 960,
        quality: int = 70,
    ) -> str:
        n = max(1, min(6, int(count)))
        delay = max(0.05, float(interval))
        for i in range(n):
            screenshot_fast(region=region, max_width=max_width, quality=quality)
            if i < n - 1:
                time.sleep(delay)
        return f"burst captured ({n} frames @ {delay:.2f}s)"

    def _settle_sig(region: Optional[List[int]] = None):
        from PIL import Image
        img = _grab_image(region)
        return img.convert("L").resize((256, 160), Image.Resampling.BOX)

    def _win_region(window: Optional[str]) -> Optional[List[int]]:
        if not window:
            return None
        try:
            for w in windows():
                if window.lower() in (w.get("title") or "").lower():
                    r = w.get("rect") or []
                    if len(r) == 4 and r[2] > r[0] and r[3] > r[1]:
                        return [int(r[0]), int(r[1]), int(r[2]), int(r[3])]
        except Exception:
            pass
        return None

    def wait_stable(timeout: float = 1.2, stable: float = 0.3, first: float = 0.12,
                    sample: float = 0.1, diff: float = 0.015,
                    region: Optional[List[int]] = None,
                    window: Optional[str] = None) -> Dict[str, Any]:
        """Block until the screen settles (Echo settle.py port).

        Samples a 256x160 gray signature every `sample` s; any block whose gray
        delta exceeds `diff` (0..1) resets the quiet timer.  Nothing moving after
        `first` s counts as settled; after a change, require `stable` s quiet.
        """
        from PIL import ImageChops
        if region is None and window:
            region = _win_region(window)
        t0 = time.monotonic()
        deadline = t0 + max(0.05, float(timeout))
        quiet_until = t0 + max(0.0, float(first))
        prev = _settle_sig(region)
        changed = False
        while time.monotonic() < deadline:
            time.sleep(max(0.02, min(float(sample), max(0.0, deadline - time.monotonic()))))
            cur = _settle_sig(region)
            if ImageChops.difference(prev, cur).getextrema()[1] > 255 * float(diff):
                changed = True
                quiet_until = time.monotonic() + max(0.05, float(stable))
            prev = cur
            if time.monotonic() >= quiet_until:
                return {"ok": True, "settled": True, "changed": changed,
                        "waited_s": round(time.monotonic() - t0, 2)}
        return {"ok": True, "settled": False, "changed": changed,
                "waited_s": round(time.monotonic() - t0, 2), "timeout": True}

    def wait_change(timeout: float = 2.0, diff: float = 0.015, sample: float = 0.1,
                    first: float = 0.1, region: Optional[List[int]] = None,
                    window: Optional[str] = None) -> Dict[str, Any]:
        """Capture a baseline, then wait until the screen changes (or timeout)."""
        from PIL import ImageChops
        if region is None and window:
            region = _win_region(window)
        t0 = time.monotonic()
        deadline = t0 + max(0.05, float(timeout))
        base = _settle_sig(region)
        if first > 0:
            time.sleep(min(float(first), max(0.0, deadline - time.monotonic())))
        while True:
            cur = _settle_sig(region)
            if ImageChops.difference(base, cur).getextrema()[1] > 255 * float(diff):
                return {"ok": True, "changed": True, "waited_s": round(time.monotonic() - t0, 2)}
            if time.monotonic() >= deadline:
                return {"ok": True, "changed": False, "waited_s": round(time.monotonic() - t0, 2), "timeout": True}
            time.sleep(max(0.02, min(float(sample), max(0.0, deadline - time.monotonic()))))

    def shell(cmd: str, timeout: int = 30) -> Dict[str, Any]:
        if not allow_shell:
            raise PermissionError("shell() is disabled by hermes-hands policy.")
        exe = ["powershell", "-NoProfile", "-Command", cmd] if IS_WINDOWS else ["sh", "-c", cmd]
        proc = subprocess.run(exe, capture_output=True, text=True, timeout=timeout)
        return {"code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    def see(window: Optional[str] = None, max_items: int = 48, depth: int = 8,
            max_width: int = 1280, quality: int = 80,
            region: Optional[List[int]] = None) -> Dict[str, Any]:
        """Screenshot with numbered marks + element map (Set-of-Marks).

        Captures the screen (or region) with each actionable UI element boxed and
        numbered, returns marks [{i, name, type, center, rect}] and attaches the
        annotated image. Click marks later with click_mark(i).
        """
        from PIL import ImageDraw, ImageFont
        items = _collect_ui(window=window, depth=depth, limit=max_items)
        img = _grab_image(region)
        sw, sh = screen_size()
        ox = oy = 0
        rw, rh = sw, sh
        if region and len(region) == 4:
            ox, oy, rx1, ry1 = [int(v) for v in region]
            rw, rh = max(1, rx1 - ox), max(1, ry1 - oy)
        if max_width and img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))))
        scale = img.width / float(max(1, rw))
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arialbd.ttf", 16)
        except Exception:
            font = ImageFont.load_default()

        marks: List[Dict[str, Any]] = []
        n = 0
        for it in items:
            x0, y0, x1, y1 = it["rect"]
            bx0 = int((x0 - ox) * scale); by0 = int((y0 - oy) * scale)
            bx1 = int((x1 - ox) * scale); by1 = int((y1 - oy) * scale)
            if bx1 <= 0 or by1 <= 0 or bx0 >= img.width or by0 >= img.height:
                continue
            if bx1 - bx0 < 4 or by1 - by0 < 4:
                continue
            n += 1
            color = (0, 230, 160)
            draw.rectangle([bx0, by0, bx1, by1], outline=color, width=2)
            label = str(n)
            try:
                tw = int(draw.textlength(label, font=font))
            except Exception:
                tw = 9 * len(label)
            lx = max(0, min(bx0, img.width - tw - 6))
            ly = max(0, by0 - 17)
            draw.rectangle([lx, ly, lx + tw + 6, ly + 17], fill=color)
            draw.text((lx + 2, ly + 1), label, fill=(0, 0, 0), font=font)
            marks.append({"i": n, "name": it["name"], "type": it["type"],
                          "center": it["center"], "rect": it["rect"]})
        _LAST_MARKS.clear()
        _LAST_MARKS.update({m["i"]: m for m in marks})
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        screenshot_sink.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        return {"ok": True, "image": "%dx%d" % (img.width, img.height),
                "count": len(marks), "marks": marks,
                "window": window or "foreground"}

    def click_mark(i: int, button: str = "left") -> Dict[str, Any]:
        """Click the element numbered i by the last see() call."""
        m = _LAST_MARKS.get(int(i))
        if not m:
            return {"ok": False, "error": "no mark %s; run see() first" % i,
                    "count": len(_LAST_MARKS)}
        cx, cy = m["center"]
        click(int(cx), int(cy), button)
        return {"ok": True, "clicked": m}

    ns: Dict[str, Any] = {
        "screen_size": screen_size,
        "windows": windows,
        "active_window": active_window,
        "focus_window": focus_window,
        "screen": screen,
        "screenshot": screenshot,
        "screenshot_fast": screenshot_fast,
        "screenshot_burst": screenshot_burst,
        "wait_stable": wait_stable,
        "wait_change": wait_change,
        "resolve_target": resolve_target,
        "move": move,
        "move_rel": move_rel,
        "click": click,
        "double_click": double_click,
        "right_click": right_click,
        "drag": drag,
        "scroll": scroll,
        "press": press,
        "key_down": key_down,
        "key_up": key_up,
        "hold_key": hold_key,
        "hotkey": hotkey,
        "type_text": type_text,
        "run_chunk": run_chunk,
        "open_app": open_app,
        "clipboard_get": clipboard_get,
        "clipboard_set": clipboard_set,
        "shell": shell,
        "bg_start": bg_start,
        "bg_status": bg_status,
        "bg_wait": bg_wait,
        "bg_log": bg_log,
        "bg_kill": bg_kill,
        "bg_list": bg_list,
        "find_elements": find_elements,
        "click_element": click_element,
        "set_element_value": set_element_value,
        "wait_element": wait_element,
        "see": see,
        "click_mark": click_mark,
        "read_file": read_file,
        "write_file": write_file,
        "list_dir": list_dir,
        "cdp_tabs": cdp_tabs,
        "cdp_navigate": cdp_navigate,
        "cdp_eval": cdp_eval,
        "cdp_click": cdp_click,
        "cdp_text": cdp_text,
        "wait": wait,
        "time": time,
    }
    if read_only:
        def _make_guard(fn_name: str):
            def _blocked(*_args, **_kwargs):
                raise PermissionError(f"{fn_name}() is disabled in --read-only mode.")
            return _blocked

        for _name in _READ_ONLY_BLOCKED:
            if _name in ns:
                ns[_name] = _make_guard(_name)
    return ns
