---
name: hermes-hands
description: Control the user's remote Windows/desktop PC from a VPS Hermes Agent using hands_exec and hands_devices.
---

# hermes-hands

Use `hands_devices` to check which PCs are currently connected, and `hands_exec` to run a short Python script on the user's desktop with pre-imported helpers.

## Pre-imported helpers inside `hands_exec(code=...)`

### Screen & Window Inspection
- `screen_size()` -> `(width, height)` in pixels
- `windows()` -> list of visible top-level windows `[{"hwnd", "title", "pid", "rect": [l, t, r, b]}]`
- `active_window()` -> `{"hwnd", "title", "pid", "rect"}`
- `focus_window(title_substring)` -> brings matching window to foreground, returns `bool`
- `screen(max_items=80)` -> reads visible UI elements of the foreground window via Windows UIAutomation (falls back to `windows()` if `uiautomation` is not installed). Each item has `{"name", "type", "rect": [l, t, r, b], "center": [x, y]}`.
- `screenshot(region=None, max_width=1280)` -> captures the screen (or `[l, t, r, b]` region), encodes JPEG, and returns it attached to the tool result so you can visually inspect it.

### Mouse & Keyboard
- `click(x, y, button="left")` -> left/right/middle click at `(x, y)`
- `double_click(x, y)` -> double left-click at `(x, y)`
- `right_click(x, y)` -> right-click at `(x, y)`
- `move(x, y)` -> move cursor to `(x, y)`
- `drag(x1, y1, x2, y2, duration=0.25)` -> drag from `(x1, y1)` to `(x2, y2)`
- `scroll(clicks, x=None, y=None)` -> positive = scroll up, negative = scroll down
- `type_text(text)` -> types Unicode text (fast via clipboard paste or SendInput)
- `press(key)` -> press a single key (`"enter"`, `"tab"`, `"esc"`, `"backspace"`, `"space"`, `"up"`, `"down"`, `"left"`, `"right"`, `"f1"`..`"f12"`, `"win"`, `"a"`..`"z"`, `"0"`..`"9"`)
- `hotkey(*keys)` -> e.g. `hotkey("ctrl", "c")`, `hotkey("alt", "tab")`, `hotkey("win", "d")`

### Apps, Clipboard & Shell
- `open_app(target)` -> opens an executable, URL, or file via Windows ShellExecute (`open_app("notepad")`, `open_app("https://example.com")`)
- `clipboard_get()` / `clipboard_set(text)` -> read/write Windows clipboard
- `shell(cmd, timeout=30)` -> runs a PowerShell command on the PC and returns `{"code", "stdout", "stderr"}`
- `wait(seconds)` -> sleep helper

## Best Practices
1. Start by checking `windows()` or `screenshot()` before clicking blindly.
2. Prefer `focus_window(...)` + `hotkey(...)` or `screen()` element centers over guessing coordinates.
3. Combine multiple quick steps into one `hands_exec` script and `print(...)` what you need back.
4. Never type passwords, 2FA codes, seed phrases, or perform destructive/financial actions without explicit user confirmation.
