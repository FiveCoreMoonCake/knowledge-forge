"""Daemon discovery, auto-spawn client, and MCP stdio shim (spec 2.1, 5.0)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from knowledge_forge.core import jsonio
from knowledge_forge.workspace import find_project_root


def resolve_target_root(explicit_root: str | None = None) -> Path:
    if explicit_root:
        return Path(explicit_root).resolve()
    env_root = os.environ.get("KB_PROJECT_ROOT")
    if env_root:
        return Path(env_root).resolve()
    cwd = Path.cwd().resolve()
    found = find_project_root(cwd)
    return found if found is not None else cwd


def _probe_daemon(info: dict[str, Any]) -> bool:
    port = info.get("port")
    token = info.get("token")
    if not port or not token:
        return False
    url = f"http://127.0.0.1:{port}/api/health"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Host": f"127.0.0.1:{port}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
    except Exception:
        return False


def ensure_daemon(project_root: Path) -> dict[str, Any]:
    """Read .kb/runtime/daemon.json; if missing or dead, spawn daemon in background and wait."""
    project_root = Path(project_root).resolve()
    dpath = project_root / ".kb" / "runtime" / "daemon.json"
    info = jsonio.read_json(dpath)
    if isinstance(info, dict) and _probe_daemon(info):
        return info

    # Spawn detached daemon subprocess
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    cmd = [sys.executable, "-m", "knowledge_forge", "daemon", "--project-root", str(project_root)]
    subprocess.Popen(
        cmd,
        cwd=str(project_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        start_new_session=(os.name != "nt"),
    )

    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        time.sleep(0.12)
        info = jsonio.read_json(dpath)
        if isinstance(info, dict) and _probe_daemon(info):
            return info
    raise RuntimeError(f"无法在 {project_root} 启动或连接 kb 守护进程")


def daemon_call(project_root: Path, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    info = ensure_daemon(project_root)
    port = info["port"]
    token = info["token"]
    payload = json.dumps({"tool": tool_name, "params": params}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/call",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "Host": f"127.0.0.1:{port}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"ok": False, "error": {"code": "INTERNAL", "message": f"HTTP {e.code}: {raw}"}}


def daemon_mcp_forward(project_root: Path, msg: dict[str, Any]) -> dict[str, Any] | None:
    info = ensure_daemon(project_root)
    port = info["port"]
    token = info["token"]
    payload = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "Host": f"127.0.0.1:{port}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60.0) as resp:
        if resp.status == 202:
            return None
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw.strip() else None


def run_mcp_stdio(project_root: Path) -> int:
    """Line-delimited JSON-RPC 2.0 MCP stdio shim forwarding to project daemon."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = daemon_mcp_forward(project_root, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
