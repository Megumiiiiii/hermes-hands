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
import re
import socket
import sys
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, List

import websockets

from hands_helpers import has_uiautomation, make_exec_namespace, screen_size


def _append_audit(audit_path: str, entry: Dict[str, Any]) -> None:
    if not audit_path:
        return
    try:
        parent = os.path.dirname(os.path.abspath(audit_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(audit_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


# --- secrets & audit redaction (Echo/Freefall secrets.py idea, kept in-process) ---
_SECRET_PLACEHOLDER = re.compile(r"\{\{\s*secret:([A-Za-z0-9_\-]+)\s*\}\}")
_REDACT_RULES = (
    (re.compile(r"(?i)\b(password|passwd|passcode|pass|token|secret|api[_-]?key|apikey|otp|pin|cookie)\b\s*([=:])\s*(\"[^\"]*\"|'[^']*'|[^\s,;]+)"),
     r"\1\2 [REDACTED]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"), "[REDACTED]"),
)


def _redact(text: str) -> str:
    out = str(text or "")
    for rx, rep in _REDACT_RULES:
        out = rx.sub(rep, out)
    return out


def _resolve_secrets(code: str) -> str:
    """Replace {{secret:NAME}} with the resolved value right before execution.

    Values come from node env vars HERMES_HANDS_SECRET_<NAME> (upper-case, '-' -> '_').
    The placeholder stays in the audit log; the value never reaches it.
    """
    def sub(m):
        name = m.group(1)
        var = "HERMES_HANDS_SECRET_" + name.upper().replace("-", "_")
        val = os.environ.get(var)
        if val is None:
            raise KeyError("missing secret %r: set %s in the node environment" % (name, var))
        return val
    return _SECRET_PLACEHOLDER.sub(sub, code)


def run_script(code: str, allow_shell: bool, read_only: bool = False) -> Dict[str, Any]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    screenshots: List[str] = []
    ns = make_exec_namespace(screenshot_sink=screenshots, allow_shell=allow_shell, read_only=read_only)

    ok = True
    error_msg = ""
    try:
        exec_code = _resolve_secrets(code)
    except Exception as exc:
        return {"ok": False, "stdout": "", "stderr": "", "error": str(exc), "screenshots": screenshots}
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            exec(compile(exec_code, "<hands_exec>", "exec"), ns, ns)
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


async def node_loop(
    url: str,
    token: str,
    device_name: str,
    allow_shell: bool,
    read_only: bool = False,
    audit_log: str = "",
) -> None:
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
                    "read_only": read_only,
                }))
                welcome = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if welcome.get("type") != "welcome":
                    raise RuntimeError(f"Unexpected handshake response: {welcome}")

                backoff = 2
                print(
                    f"[hermes-hands] Connected! ({w}x{h}, uiautomation={has_uiautomation()}, "
                    f"read_only={read_only}, audit={bool(audit_log)}) — Press Ctrl+C to stop."
                )

                async for raw in ws:
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "exec":
                        req_id = msg.get("id", "")
                        code = msg.get("code", "")
                        req_shell = bool(msg.get("allow_shell", True)) and allow_shell and not read_only
                        print(f"[hermes-hands] Executing script ({len(code)} chars, id={req_id[:8]})...")
                        t0 = time.perf_counter()
                        result = await asyncio.to_thread(run_script, code, req_shell, read_only)
                        duration_ms = int((time.perf_counter() - t0) * 1000)
                        _append_audit(audit_log, {
                            "ts": datetime.now(timezone.utc).isoformat(),
                            "id": req_id,
                            "ok": result["ok"],
                            "duration_ms": duration_ms,
                            "read_only": read_only,
                            "allow_shell": req_shell,
                            "code_len": len(code),
                            "code_preview": _redact(code[:400]),
                            "screenshots": len(result["screenshots"]),
                            "error_preview": _redact(result["error"][:300]) if result["error"] else "",
                        })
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
    default_audit = os.path.join(os.path.expanduser("~"), ".hermes-hands", "audit.jsonl")
    parser.add_argument("--no-shell", action="store_true", help="Disable shell() helper on this PC for extra safety")
    parser.add_argument("--read-only", action="store_true", help="Allow only read/inspection helpers (block mouse, keyboard, shell, file writes, CDP mutations)")
    parser.add_argument("--audit-log", default=default_audit, help="Path to JSONL audit log (pass empty string to disable)")
    args = parser.parse_args()

    if not args.url:
        print("Error: --url (or HERMES_HANDS_URL) is required, e.g. --url ws://YOUR_VPS:18765", file=sys.stderr)
        sys.exit(2)

    try:
        asyncio.run(node_loop(
            args.url,
            args.token,
            args.name,
            allow_shell=not args.no_shell,
            read_only=args.read_only,
            audit_log=args.audit_log,
        ))
    except KeyboardInterrupt:
        print("\n[hermes-hands] Bye!")


if __name__ == "__main__":
    main()
