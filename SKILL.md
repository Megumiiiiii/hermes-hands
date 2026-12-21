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
- `screenshot_fast(region=None, max_width=1280, quality=72)` -> low-latency 720p JPEG capture (uses `mss` when available, falls back to Pillow).
- `screenshot_burst(count=3, interval=0.2, region=None, max_width=960, quality=70)` -> captures `count` (1–6) sequential frames spaced by `interval` seconds to observe motion, animations, or game state changes.

### Mouse, Keyboard & Action Chunking
- `click(x, y, button="left")` -> left/right/middle click at `(x, y)`
- `double_click(x, y)` -> double left-click at `(x, y)`
- `right_click(x, y)` -> right-click at `(x, y)`
- `move(x, y)` -> move cursor to `(x, y)`
- `move_rel(dx, dy, steps=1, duration=0.0)` -> relative mouse movement via Win32 `SendInput` (works in 3D games / locked-cursor apps)
- `drag(x1, y1, x2, y2, duration=0.25)` -> drag from `(x1, y1)` to `(x2, y2)`
- `scroll(clicks, x=None, y=None)` -> positive = scroll up, negative = scroll down
- `type_text(text)` -> types Unicode text (fast via clipboard paste or SendInput)
- `press(key)` -> press a single key (`"enter"`, `"tab"`, `"esc"`, `"backspace"`, `"space"`, `"up"`, `"down"`, `"left"`, `"right"`, `"f1"`..`"f12"`, `"win"`, `"a"`..`"z"`, `"0"`..`"9"`)
- `key_down(key)` / `key_up(key)` -> press or release a key with hardware scan code
- `hold_key(key, ms=300)` -> hold a key for `ms` milliseconds and release safely
- `hotkey(*keys)` -> e.g. `hotkey("ctrl", "c")`, `hotkey("alt", "tab")`, `hotkey("win", "d")`
- `run_chunk(actions, keep_held=False)` -> Lumine 2–style local timeline executor. Runs a list of action dicts in one round-trip with tight local timing (zero network lag between steps) and auto-releases held keys on exit:
  - `{"type": "key_hold", "key": "w", "ms": 800}`
  - `{"type": "key_tap", "key": "e", "ms": 50}`
  - `{"type": "key_down", "key": "shift"}` / `{"type": "key_up", "key": "shift"}`
  - `{"type": "mouse_move", "x": 0.5, "y": 0.5}` (accepts normalized `0.0..1.0` or pixel coords)
  - `{"type": "mouse_move_rel", "dx": 120, "dy": -20, "steps": 4, "ms": 80}`
  - `{"type": "mouse_click", "button": "left", "x": 0.5, "y": 0.5}` (`x`/`y` optional)
  - `{"type": "scroll", "clicks": -3}`
  - `{"type": "type_text", "text": "hello"}`
  - `{"type": "wait", "ms": 200}`

### Apps, Clipboard & Shell
- `open_app(target)` -> opens an executable, URL, or file via Windows ShellExecute (`open_app("notepad")`, `open_app("https://example.com")`)
- `clipboard_get()` / `clipboard_set(text)` -> read/write Windows clipboard
- `shell(cmd, timeout=30)` -> runs a PowerShell command on the PC and returns `{"code", "stdout", "stderr"}`
- `wait(seconds)` -> sleep helper

### Background Processes
`shell()` blocks and is capped at 30 s, so use these for renders, encodes, installers or anything longer:
- `bg_start(cmd, name=None, cwd=None)` -> runs detached, returns `{"id", "pid", "log", "running"}`. stdout+stderr go to one log file; the exit code is written to a sidecar file so it survives the process.
- `bg_status(id, tail_lines=40)` -> `{"running", "exit_code", "elapsed_s", "tail"}`
- `bg_wait(id, timeout=60)` -> blocks until the job exits (`timed_out: True` if it outlives the timeout)
- `bg_log(id, lines=200)` -> larger tail of the log
- `bg_kill(id)` -> kills the whole process tree (`taskkill /T /F`)
- `bg_list()` -> all known jobs with status

The registry is stored on disk, so a job started in one `hands_exec` call can be polled in the next one, or after the node restarts.

### UI Automation (element-based targeting)
Prefer these over blind coordinates whenever a window exposes accessible controls. Games and canvas UIs expose nothing, so keep `click(x, y)` for those.
- `find_elements(name=None, subname=None, control_type=None, window=None, depth=10, limit=20, timeout=2)` -> `[{"name", "type", "automation_id", "class", "enabled", "offscreen", "rect", "center"}]`. `name` is exact (case-insensitive), `subname` is a substring, `control_type` accepts `"Button"`, `"Edit"`, `"Pane"`, ...
- `click_element(name=..., subname=..., control_type=..., window=..., depth=10, timeout=3)` -> clicks through the element's own `Click()`, falling back to its centre coordinate
- `set_element_value(value, name=..., ...)` -> sets a text/combo value through the UI Automation `ValuePattern`
- `wait_element(name=..., timeout=15)` -> polls until the element appears

### Perception — Set-of-Marks (`see`)

One call gives screenshot + numbered boxes + element map (closest thing to cua-driver's SOM):

- `see(window=None, max_items=48, depth=8, max_width=1280, quality=80, region=None)` -> captures the screen (or `[l,t,r,b]` region), draws a green box + number on each actionable UI element (UIAutomation), and **attaches the annotated image**. Returns `{"ok", "image": "WxH", "count", "marks": [{"i", "name", "type", "center", "rect"}], "window"}`.
  - `window=None` → the foreground window; or pass a title substring to target a specific window (works even if covered).
  - Read the numbers off the image and act:
- `click_mark(i, button="left")` -> clicks the centre of mark `i` from the last `see()` (blocked in `--read-only` mode).

Workflow: `see()` → read the map/numbered image → `click_mark(7)` (or `click_element` / `set_element_value` when you know the name without looking). If the UI exposes no accessibility tree (games, canvas) → `see()` still gives the picture; fall back to `click(x, y)` from it.

### Visual Settle & Fuzzy Targets (Echo/Freefall ports)

- `wait_stable(timeout=1.2, stable=0.3, first=0.12, sample=0.1, diff=0.015, region=None, window=None)` -> blocks until the screen stops moving. 256×160 gray signature; any block delta > `diff` resets a `stable`-second quiet timer; nothing changed after `first` = settled. Returns `{"settled", "changed", "waited_s"}`. Use after click/navigate instead of fixed sleeps. Pass `window="Notepad"` (title substring) or `region=[l,t,r,b]` to diff only that area — a full-screen signature keeps changing while a video/animation plays (YouTube, avatars) and would never settle.
- `wait_change(timeout=2.0, diff=0.015, sample=0.1, first=0.1, region=None, window=None)` -> baseline then wait until something changes (`{"changed", "waited_s"}`), good for confirming a click actually did something.
- `resolve_target(text, window=None, control_type=None, depth=8, limit=30, threshold=0.5)` -> fuzzy match a loose description (`"tombol simpan"`, `"search field"`) to the best UIAutomation element. Token credit: exact / prefix / SequenceMatcher ≥0.86; generic UI words (button, field, tombol, klik, …) alone never match; interactive types get +0.05. Returns `{"matched", "best": {name, type, center, rect, score}, "candidates": [...], "scanned"}`. Then use `click_element(name=best.name)` or click `best.center`.

### Secrets & audit redaction (node)

- Write `{{secret:NAME}}` in code instead of a literal secret. The node resolves it from env `HERMES_HANDS_SECRET_<NAME>` (upper-case, `-` → `_`) **right before exec**; the placeholder (never the value) is what lands in the audit log. Missing var → error before running.
- `~/.hermes-hands/audit.jsonl` now redacts `password=…`, `token:…`, `bearer …`, `sk-…`, `ghp_…` etc. in `code_preview` and `error_preview`.
- Never print resolved secrets — stdout is not redacted.

### Direct File Ops
- `read_file(path, max_bytes=200000, encoding="utf-8")` -> reads a local text file directly without spawning PowerShell (truncates cleanly with `... [truncated]`)
- `write_file(path, content, append=False, encoding="utf-8")` -> creates parent directories if needed and writes/appends text; returns `{"ok": True, "path", "bytes"}`
- `list_dir(path=".", limit=200)` -> lists entries `[{"name", "is_dir", "size"}]`

### Browser Controller (CDP)
Launch Chrome/Edge with `--remote-debugging-port=9222` to control tabs via DOM/JS instead of guessing coordinates:
- `cdp_tabs(port=9222)` -> `[{"id", "title", "url", "ws_url"}]`
- `cdp_navigate(url, tab=None, port=9222, wait_sec=1.0)` -> navigates matching tab (or first page tab)
- `cdp_click(selector, tab=None, port=9222)` -> scrolls `document.querySelector(selector)` into view and clicks it
- `cdp_text(selector="body", tab=None, port=9222, max_chars=12000)` -> extracts element `innerText`
- `cdp_eval(js, tab=None, port=9222, await_promise=True, timeout=10.0)` -> runs JS via `Runtime.evaluate`

### Guardrails & Audit Log (Client-side)
- Start `hands_node.py` with `--read-only` to allow only inspection helpers (blocks mouse/keyboard/shell/file writes/CDP mutations).
- Every `hands_exec` request is appended locally to `~/.hermes-hands/audit.jsonl` (override with `--audit-log <path>`, or disable with `--audit-log ""`).

## Best Practices
1. Start by checking `windows()` or `screenshot()` before clicking blindly.
2. Prefer `find_elements` / `click_element` / `wait_element` over coordinates; use `focus_window(...)` + `hotkey(...)` or `screen()` element centres for UIs with no accessibility tree.
3. Use `bg_start` + `bg_wait` for anything longer than ~25 s instead of fighting `shell()`'s timeout.
4. Combine multiple quick steps into one `hands_exec` script (or `run_chunk(...)` for tight timing) and `print(...)` what you need back.
5. Never type passwords, 2FA codes, seed phrases, or perform destructive/financial actions without explicit user confirmation.

## SASH Memory Pattern (Long Desktop / Game Sessions)
Borrowing Lumine 2's two-timescale **SASH** (*Sliding-And-Sawtooth Hybrid*) pattern keeps your context window fast and sharp during multi-step tasks:
- **Upper Sash (Episodic Goal):** Keep a concise 1–2 line summary of the current objective and completed milestones in your reasoning (e.g., *"Goal: Craft iron pickaxe — currently at furnace UI"*).
- **Lower Sash (Recent Observations):** Only rely on the latest 1–2 `screenshot_fast()` / `screenshot_burst()` captures for immediate spatial decisions. Once an action chunk finishes, summarize what changed in text and move on instead of re-referencing stale screenshots.
