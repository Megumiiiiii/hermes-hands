#!/usr/bin/env python3
"""hermes-hands desktop node client.

Connects outbound to your VPS Hermes Agent's hermes-hands WebSocket relay and
executes desktop automation scripts sent via `hands_exec`.

Usage:
    python hands_node.py --url ws://YOUR_VPS:18765 --token YOUR_SECRET_TOKEN --name my-laptop
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import platform
import socket
import sys
import traceback
from typing import Any, Dict, List

import websockets

from hands_helpers import has_uiautomation, make_exec_namespace, screen_size


def run_script(code: str, allow_shell: bool) -> Dict[str, Any]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    screenshots: List[str] = []
    ns = make_exec_namespace(screenshot_sink=screenshots, allow_shell=allow_shell)

    ok = True
    error_msg = ""
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            exec(compile(code, "<hands_exec>", "exec"), ns, ns)
    except Exception:
        ok = False
        error_msg = traceback.format_exc()

    return {
        "ok": ok,
        "stdout": stdout_buf.getvalue(),
        "stderr": stderr_buf.getvalue(),
        "error": error_msg,
        "screenshots": screenshots,
    }


async def node_loop(url: str, token: str, device_name: str, allow_shell: bool) -> None:
    backoff = 2
    while True:
        try:
            print(f"[hermes-hands] Connecting to {url} as '{device_name}'...")
            async with websockets.connect(url, max_size=16 * 1024 * 1024, ping_interval=20, ping_timeout=20) as ws:
                w, h = screen_size()
                await ws.send(json.dumps({
                    "type": "hello",
                    "token": token,
                    "device": device_name,
                    "os": f"{platform.system()} {platform.release()}",
                    "screen": [w, h],
                    "python": platform.python_version(),
                    "uiautomation": has_uiautomation(),
                }))
                welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if welcome.get("type") != "welcome":
                    raise RuntimeError(f"Unexpected handshake response: {welcome}")

                backoff = 2
                print(f"[hermes-hands] Connected! ({w}x{h}, uiautomation={has_uiautomation()}) — Press Ctrl+C to stop.")

                async for raw in ws:
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "exec":
                        req_id = msg.get("id", "")
                        code = msg.get("code", "")
                        req_shell = bool(msg.get("allow_shell", True)) and allow_shell
                        print(f"[hermes-hands] Executing script ({len(code)} chars, id={req_id[:8]})...")
                        result = await asyncio.to_thread(run_script, code, req_shell)
                        await ws.send(json.dumps({
                            "type": "exec_result",
                            "id": req_id,
                            **result,
                        }))
        except KeyboardInterrupt:
            print("\n[hermes-hands] Stopped by user.")
            return
        except Exception as exc:
            print(f"[hermes-hands] Disconnected ({exc}). Reconnecting in {backoff}s...")
            await asyncio.sleep(backoff)
            backoff = min(30, backoff * 2)


def main() -> None:
    parser = argparse.ArgumentParser(description="hermes-hands desktop node client")
    parser.add_argument("--url", default=os.environ.get("HERMES_HANDS_URL", ""), help="Relay WebSocket URL (e.g. ws://vps:18765 or wss://hands.example.com)")
    parser.add_argument("--token", default=os.environ.get("HERMES_HANDS_TOKEN", ""), help="Shared relay secret token")
    parser.add_argument("--name", default=os.environ.get("HERMES_HANDS_NAME", socket.gethostname()), help="Device name shown in Hermes")
    parser.add_argument("--no-shell", action="store_true", help="Disable shell() helper on this PC for extra safety")
    args = parser.parse_args()

    if not args.url:
        print("Error: --url (or HERMES_HANDS_URL) is required, e.g. --url ws://YOUR_VPS:18765", file=sys.stderr)
        sys.exit(2)

    try:
        asyncio.run(node_loop(args.url, args.token, args.name, allow_shell=not args.no_shell))
    except KeyboardInterrupt:
        print("\n[hermes-hands] Bye!")


if __name__ == "__main__":
    main()
