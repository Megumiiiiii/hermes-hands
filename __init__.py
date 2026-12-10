"""hermes-hands: Give your VPS Hermes Agent hands on your desktop PC.

Runs a lightweight authenticated WebSocket relay server inside the Hermes process.
Desktop nodes (e.g. your Windows laptop) connect outbound to the relay with a shared
token, so no ports need to be opened on your laptop.

Tools provided:
- hands_devices: list connected desktop nodes
- hands_exec: execute a short Python automation script on a connected desktop node
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger("hermes_hands")

PLUGIN = "hermes-hands"
DEFAULT_TIMEOUT_S = 120
MIN_TIMEOUT_S = 5
MAX_TIMEOUT_S = 600
OUTPUT_CAP = 50_000

_plugin_ctx = None
_relay: Optional["_HandsRelay"] = None
_relay_lock = threading.Lock()


def _cfg(key: str, default: Any) -> Any:
    env_map = {
        "relay_host": "HERMES_HANDS_HOST",
        "relay_port": "HERMES_HANDS_PORT",
        "relay_token": "HERMES_HANDS_TOKEN",
        "require_approval": "HERMES_HANDS_REQUIRE_APPROVAL",
        "allow_shell": "HERMES_HANDS_ALLOW_SHELL",
    }
    env_key = env_map.get(key)
    if env_key and os.environ.get(env_key) not in (None, ""):
        raw = os.environ[env_key].strip()
        if isinstance(default, bool):
            return raw.lower() in ("1", "true", "yes", "on")
        if isinstance(default, int):
            try:
                return int(raw)
            except ValueError:
                return default
        return raw

    if _plugin_ctx is not None:
        getter = getattr(_plugin_ctx, "get_config", None)
        if callable(getter):
            try:
                val = getter(key, default)
                if val is not None and val != "":
                    return val
            except TypeError:
                try:
                    cfg = getter() or {}
                    if key in cfg and cfg[key] not in (None, ""):
                        return cfg[key]
                except Exception:
                    pass
            except Exception:
                pass
        cfg_dict = getattr(_plugin_ctx, "config", None)
        if isinstance(cfg_dict, dict) and key in cfg_dict and cfg_dict[key] not in (None, ""):
            return cfg_dict[key]
    return default


class _ConnectedNode:
    def __init__(self, node_id: str, ws: Any, info: Dict[str, Any]):
        self.node_id = node_id
        self.ws = ws
        self.info = info
        self.connected_at = time.time()
        self.last_seen = time.time()


def _relay_in_use(host: str, port: int, timeout: float = 0.3) -> bool:
    """True when another Hermes process already serves the relay on host:port.

    Every Hermes process that loads this plugin calls ``register()``, which starts
    the relay eagerly. Only the first process can bind; the rest used to log
    ``relay failed to bind ... address already in use`` on every start (cron
    workers, subagents, CLI runs), which floods errors.log. Probing first keeps
    the owner unchanged and turns the expected case into a single info line.
    """
    probe_host = "127.0.0.1" if host in ("", "0.0.0.0", "::", "*") else host
    try:
        with socket.create_connection((probe_host, port), timeout=timeout):
            return True
    except OSError:
        return False


class _HandsRelay:
    """Embedded asyncio WebSocket server running in a daemon thread."""

    def __init__(self, host: str, port: int, token: str):
        self.host = host
        self.port = port
        self.token = token
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._nodes: Dict[str, _ConnectedNode] = {}
        self._pending: Dict[str, asyncio.Future] = {}
        self._ready = threading.Event()
        self._start_error: Optional[str] = None
        self._exec_lock = threading.Lock()
        self._external = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        if _relay_in_use(self.host, self.port):
            self._external = True
            log.debug(
                "hermes-hands relay already served on ws://%s:%s by another Hermes "
                "process; not binding from pid %s",
                self.host, self.port, os.getpid(),
            )
            return
        self._thread = threading.Thread(target=self._run_loop, name="hermes-hands-relay", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        if self._start_error:
            if "address already in use" in self._start_error.lower():
                # Raced with another process that bound between probe and bind.
                self._external = True
                log.info(
                    "hermes-hands relay on ws://%s:%s is owned by another Hermes process",
                    self.host, self.port,
                )
            else:
                log.error("hermes-hands relay failed to bind %s:%s: %s", self.host, self.port, self._start_error)
        else:
            log.info("hermes-hands relay listening on ws://%s:%s", self.host, self.port)

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except Exception as exc:
            self._start_error = str(exc)
            self._ready.set()

    async def _serve(self) -> None:
        import websockets

        try:
            async with websockets.serve(
                self._handle_client,
                self.host,
                self.port,
                max_size=16 * 1024 * 1024,
                ping_interval=20,
                ping_timeout=20,
            ):
                self._ready.set()
                await asyncio.Future()  # run forever
        except Exception as exc:
            self._start_error = str(exc)
            self._ready.set()

    async def _handle_client(self, ws: Any) -> None:
        node_id: Optional[str] = None
        try:
            raw_hello = await asyncio.wait_for(ws.recv(), timeout=10.0)
            hello = json.loads(raw_hello)
            if hello.get("type") != "hello":
                await ws.close(4400, "Expected hello frame")
                return

            if self.token and hello.get("token") != self.token:
                await ws.close(4401, "Invalid relay token")
                return

            node_id = str(hello.get("device") or hello.get("hostname") or f"pc-{uuid.uuid4().hex[:6]}").strip()
            info = {
                "device": node_id,
                "os": hello.get("os", "unknown"),
                "screen": hello.get("screen", []),
                "python": hello.get("python", ""),
                "uiautomation": bool(hello.get("uiautomation", False)),
            }

            # Replace any stale socket for the same device name
            old = self._nodes.get(node_id)
            if old and old.ws is not ws:
                try:
                    await old.ws.close(1000, "Replaced by newer connection")
                except Exception:
                    pass

            node = _ConnectedNode(node_id, ws, info)
            self._nodes[node_id] = node
            await ws.send(json.dumps({"type": "welcome", "device": node_id}))
            log.info("hermes-hands node connected: %s (%s)", node_id, info["os"])

            async for raw in ws:
                node.last_seen = time.time()
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "ping":
                    await ws.send(json.dumps({"type": "pong", "ts": time.time()}))
                elif mtype == "exec_result":
                    req_id = str(msg.get("id") or "")
                    fut = self._pending.pop(req_id, None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        except Exception as exc:
            log.debug("hermes-hands client closed (%s): %s", node_id, exc)
        finally:
            if node_id and self._nodes.get(node_id) and self._nodes[node_id].ws is ws:
                self._nodes.pop(node_id, None)
                log.info("hermes-hands node disconnected: %s", node_id)

    def list_nodes(self) -> list[Dict[str, Any]]:
        out = []
        now = time.time()
        for n in list(self._nodes.values()):
            out.append({
                **n.info,
                "connected_seconds": round(now - n.connected_at, 1),
                "idle_seconds": round(now - n.last_seen, 1),
            })
        return out

    def execute(self, code: str, device: str = "", timeout_s: int = DEFAULT_TIMEOUT_S, allow_shell: bool = True) -> Dict[str, Any]:
        if not self._loop or not self._thread or not self._thread.is_alive():
            return {"ok": False, "error": f"hermes-hands relay is not running ({self._start_error or 'not started'})."}

        with self._exec_lock:
            fut = asyncio.run_coroutine_threadsafe(
                self._execute_async(code, device, timeout_s, allow_shell),
                self._loop,
            )
            try:
                return fut.result(timeout=timeout_s + 10)
            except Exception as exc:
                return {"ok": False, "error": f"Execution failed or timed out: {exc}"}

    async def _execute_async(self, code: str, device: str, timeout_s: int, allow_shell: bool) -> Dict[str, Any]:
        if not self._nodes:
            return {
                "ok": False,
                "error": (
                    "No desktop PC is connected to hermes-hands. "
                    f"Start hands_node.py on your laptop pointing to ws://<vps>:{self.port}"
                ),
            }

        target: Optional[_ConnectedNode] = None
        if device:
            target = self._nodes.get(device)
            if target is None:
                return {
                    "ok": False,
                    "error": f"Device '{device}' is not connected. Online: {', '.join(self._nodes.keys())}",
                }
        else:
            # Pick most recently seen node
            target = sorted(self._nodes.values(), key=lambda n: n.last_seen, reverse=True)[0]

        req_id = uuid.uuid4().hex
        waiter = self._loop.create_future()
        self._pending[req_id] = waiter
        try:
            await target.ws.send(json.dumps({
                "type": "exec",
                "id": req_id,
                "code": code,
                "timeout": timeout_s,
                "allow_shell": allow_shell,
            }))
            result = await asyncio.wait_for(waiter, timeout=timeout_s + 5)
            result["device"] = target.node_id
            return result
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            return {"ok": False, "device": target.node_id, "error": f"Timed out after {timeout_s}s waiting for {target.node_id}."}
        except Exception as exc:
            self._pending.pop(req_id, None)
            return {"ok": False, "device": target.node_id, "error": str(exc)}


# The relay lives in a daemon thread inside this process. Hermes re-registers
# plugins (capability checks, plugin reloads) and a reloaded module starts with
# _relay = None while the old thread still holds the port. The probe then sees
# "port in use" and wrongly concludes another process owns it, which disables
# the tools for this process. Keep the instance on `sys` so it survives module
# reloads inside the same interpreter.
_RELAY_ATTR = "_hermes_hands_relay_instance"


def _ensure_relay() -> _HandsRelay:
    global _relay
    with _relay_lock:
        if _relay is not None:
            return _relay

        cached = getattr(sys, _RELAY_ATTR, None)
        # Duck-typing: after a module reload the class object is new, so an
        # isinstance check against the old instance would fail.
        if cached is not None and hasattr(cached, "list_nodes") and hasattr(cached, "_thread"):
            thread = getattr(cached, "_thread", None)
            if thread is None or thread.is_alive():
                _relay = cached
                return _relay

        host = str(_cfg("relay_host", "0.0.0.0"))
        port = int(_cfg("relay_port", 18765))
        token = str(_cfg("relay_token", ""))
        relay = _HandsRelay(host, port, token)
        relay.start()
        _relay = relay
        if not relay._external:
            setattr(sys, _RELAY_ATTR, relay)
        return _relay


DEVICES_SCHEMA = {
    "name": "hands_devices",
    "description": "List desktop PCs currently connected to hermes-hands.",
    "parameters": {
        "type": "object",
        "properties": {},
    },
}

EXEC_SCHEMA = {
    "name": "hands_exec",
    "description": (
        "Drive the user's connected desktop PC (Windows/macOS/Linux) with hermes-hands. "
        "`code` runs as Python on the connected PC with desktop helpers pre-imported: "
        "screen_size(), windows(), active_window(), focus_window(title), screen(), "
        "screenshot(region=None, max_width=1280), click(x, y), double_click(x, y), "
        "right_click(x, y), move(x, y), drag(x1, y1, x2, y2), scroll(clicks), "
        "type_text(text), press(key), hotkey(*keys), open_app(target), "
        "clipboard_get(), clipboard_set(text), shell(cmd), wait(sec). "
        "print() whatever you need back. Any screenshot() taken is returned to you. "
        "Never type passwords, PINs, or 2FA codes without explicit user instruction."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Python script to execute on the connected PC with desktop helpers pre-imported.",
            },
            "device": {
                "type": "string",
                "description": "Optional device name (from hands_devices). Defaults to the most recently active connected PC.",
            },
            "timeout": {
                "type": "integer",
                "description": "Execution timeout in seconds (5-600, default 120).",
            },
        },
        "required": ["code"],
    },
}


def _external_note(relay: _HandsRelay) -> str:
    return (
        f"relay ws://{relay.host}:{relay.port} is served by another Hermes process "
        f"(the gateway); this process ({os.getpid()}) does not own it"
    )


def hands_devices(args: Dict[str, Any], **kwargs: Any) -> str:
    relay = _ensure_relay()
    nodes = relay.list_nodes()
    payload: Dict[str, Any] = {"online": len(nodes), "devices": nodes}
    if getattr(relay, "_external", False):
        payload["note"] = _external_note(relay) + "; run hands tools from the gateway session"
    return json.dumps(payload, ensure_ascii=False, indent=2)


def hands_exec(args: Dict[str, Any], **kwargs: Any) -> str:
    relay = _ensure_relay()
    if getattr(relay, "_external", False):
        return json.dumps({
            "ok": False,
            "error": _external_note(relay) + "; run hands_exec from the gateway session instead",
        })
    code = str(args.get("code") or "")
    if not code.strip():
        return json.dumps({"ok": False, "error": "Empty code."})

    device = str(args.get("device") or "").strip()
    timeout_s = int(args.get("timeout") or DEFAULT_TIMEOUT_S)
    timeout_s = max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, timeout_s))
    allow_shell = bool(_cfg("allow_shell", True))

    res = relay.execute(code=code, device=device, timeout_s=timeout_s, allow_shell=allow_shell)

    stdout = str(res.get("stdout") or "")
    stderr = str(res.get("stderr") or "")
    if len(stdout) > OUTPUT_CAP:
        stdout = stdout[:OUTPUT_CAP] + "\n...[truncated]"
    if len(stderr) > 8000:
        stderr = stderr[:8000] + "\n...[truncated]"

    saved_images = []
    for idx, b64 in enumerate(res.get("screenshots") or []):
        try:
            raw = base64.b64decode(b64)
            # Screenshots are delivered to clients as MEDIA, and the media route only
            # serves Hermes cache roots, so never write them under the temp/scratch dir.
            out_dir = Path(os.path.expanduser("~/.hermes/cache/screenshots")) / "hermes-hands"
            if not out_dir.parent.is_dir():
                out_dir = Path(tempfile.gettempdir()) / "hermes-hands-screens"
            out_dir.mkdir(parents=True, exist_ok=True)
            img_path = out_dir / f"screen_{int(time.time())}_{idx}.jpg"
            img_path.write_bytes(raw)
            saved_images.append(str(img_path))
        except Exception as exc:
            log.warning("Failed to save screenshot %s: %s", idx, exc)

    payload: Dict[str, Any] = {
        "ok": bool(res.get("ok", False)),
        "device": res.get("device", ""),
        "stdout": stdout,
    }
    if stderr:
        payload["stderr"] = stderr
    if res.get("error"):
        payload["error"] = res["error"]
    if saved_images:
        payload["screenshots"] = saved_images

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if saved_images:
        text += "\n" + "\n".join(f"MEDIA:{p}" for p in saved_images)
    return text


def _on_pre_tool_call(tool_name: str, args: Dict[str, Any], **kwargs: Any) -> Optional[Dict[str, Any]]:
    if tool_name != "hands_exec":
        return None
    if not bool(_cfg("require_approval", True)):
        return None

    code = str((args or {}).get("code") or "").strip()
    preview = code if len(code) <= 220 else code[:220] + "…"
    device = str((args or {}).get("device") or "default PC")
    return {
        "action": "approve",
        "rule_key": "hands_exec",
        "description": f"Run hermes-hands script on {device}:\n{preview}",
    }


def _register_skill(ctx: Any) -> None:
    skill_path = Path(__file__).resolve().parent / "SKILL.md"
    if not skill_path.is_file():
        return
    desc = "Control the user's remote Windows/desktop PC from a VPS Hermes Agent using hands_exec and hands_devices."
    try:
        ctx.register_skill(PLUGIN, skill_path, description=desc, frontmatter={"name": PLUGIN, "description": desc})
    except TypeError:
        ctx.register_skill(PLUGIN, skill_path, description=desc)


def register(ctx: Any) -> None:
    global _plugin_ctx
    _plugin_ctx = ctx
    _ensure_relay()
    ctx.register_tool(
        name="hands_devices",
        toolset=PLUGIN,
        schema=DEVICES_SCHEMA,
        handler=hands_devices,
        emoji="🖥️",
    )
    ctx.register_tool(
        name="hands_exec",
        toolset=PLUGIN,
        schema=EXEC_SCHEMA,
        handler=hands_exec,
        emoji="🖐️",
    )
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    try:
        _register_skill(ctx)
    except Exception as exc:
        log.warning("hermes-hands: could not register skill: %s", exc)
