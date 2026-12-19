# hermes-hands 🖐️

Give your VPS [Hermes Agent](https://github.com/NousResearch/hermes-agent) hands on your Windows/desktop PC — inspired by `phone-harness`, built for remote VPS → laptop workflows.

Your laptop connects **outbound** over an authenticated WebSocket to your VPS Hermes gateway, so you never have to open ports on your home router or laptop.

## Features
- **`hands_exec(code=...)`** — single-tool Python automation with pre-imported desktop helpers:
  - `screenshot()`, `screenshot_fast()`, `screenshot_burst(count, interval)` (720p JPEG attached automatically to Hermes!)
  - `screen()` (Windows UIAutomation accessibility tree)
  - `windows()`, `active_window()`, `focus_window(title)`
  - `click(x, y)`, `double_click(x, y)`, `right_click(x, y)`, `move(x, y)`, `move_rel(dx, dy)`, `drag(...)`, `scroll(...)`
  - `type_text(text)` (Unicode-safe Win32 `SendInput`), `press(key)`, `key_down(key)`, `key_up(key)`, `hold_key(key, ms)`, `hotkey(*keys)`
  - `run_chunk(actions)` (Lumine 2–style local action-chunking / timeline execution with zero per-step network lag)
  - `read_file()`, `write_file()`, `list_dir()` (direct file ops without spawning PowerShell)
  - `cdp_tabs()`, `cdp_navigate()`, `cdp_click()`, `cdp_text()`, `cdp_eval()` (Chromium DevTools Protocol browser control)
  - `open_app(target)`, `clipboard_get()`, `clipboard_set(text)`, `shell(cmd)`, `wait(sec)`
- **`hands_devices`** — lists all online PCs connected to your Hermes VPS.
- **Built-in Approval Safety** — `pre_tool_call` hook asks for confirmation before every `hands_exec` (works in Icyteru, HermesMate, Telegram, and CLI!).
- **Auto-reconnect + Instant Kill-Switch** — `Ctrl+C` on the laptop disconnects immediately; `--no-shell` disables `shell()`, `--read-only` allows inspection only, and every call is logged locally to `~/.hermes-hands/audit.jsonl`.

---

## 1. Install on your VPS (Hermes Agent)

```bash
hermes plugins install Megumiiiiii/hermes-hands
```

Set a strong shared secret token in `~/.hermes/.env`:

```env
HERMES_HANDS_TOKEN=your-super-secret-token-here
# Optional (defaults: 0.0.0.0:18765)
HERMES_HANDS_HOST=0.0.0.0
HERMES_HANDS_PORT=18765
```

Restart the Hermes gateway:

```bash
hermes gateway restart --detach
```

> **Tip (TLS/WSS):** For public internet connections, set `HERMES_HANDS_HOST=127.0.0.1` and reverse-proxy `wss://hands.yourdomain.com` → `127.0.0.1:18765` via Caddy/Nginx (or connect over Tailscale!).

---

## 2. Run the Node Client on your Windows Laptop

```powershell
git clone https://github.com/Megumiiiiii/hermes-hands.git
cd hermes-hands\client
pip install -r requirements.txt

python hands_node.py --url wss://hands.yourdomain.com --token your-super-secret-token-here --name my-laptop
```

Once connected, ask Hermes (via Icyteru, HermesMate, Telegram, or CLI):
- *"Check `hands_devices` and take a screenshot of my laptop."*
- *"Focus Foobar2000 and skip to the next track."*
- *"Open Notepad and draft my meeting notes."*

---

## License
MIT
