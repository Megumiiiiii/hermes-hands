"""Native Windows desktop automation helpers for hermes-hands.

Uses Win32 ctypes (zero compiled dependencies for mouse/keyboard/windows),
Pillow for screenshots, and optional `uiautomation` for reading the Windows UI tree.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import os
import subprocess
import sys
import time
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


def make_exec_namespace(screenshot_sink: List[str], allow_shell: bool = True) -> Dict[str, Any]:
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

    def shell(cmd: str, timeout: int = 30) -> Dict[str, Any]:
        if not allow_shell:
            raise PermissionError("shell() is disabled by hermes-hands policy.")
        exe = ["powershell", "-NoProfile", "-Command", cmd] if IS_WINDOWS else ["sh", "-c", cmd]
        proc = subprocess.run(exe, capture_output=True, text=True, timeout=timeout)
        return {"code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    return {
        "screen_size": screen_size,
        "windows": windows,
        "active_window": active_window,
        "focus_window": focus_window,
        "screen": screen,
        "screenshot": screenshot,
        "screenshot_fast": screenshot_fast,
        "screenshot_burst": screenshot_burst,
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
        "wait": wait,
        "time": time,
    }
