"""Local single-writer HTTP + MCP Streamable HTTP daemon (spec 1.2 #9, 2.1, 7)."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from knowledge_forge import __version__
from knowledge_forge.catalog import TOOLS_CATALOG
from knowledge_forge.core import jsonio
from knowledge_forge.engine import KBEngine
from knowledge_forge.workspace import Workspace, now_iso


def restrict_file_to_current_user(path: Path) -> None:
    try:
        if os.name == "nt":
            username = os.environ.get("USERNAME") or ""
            if username:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{username}:(R,W)"],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
        else:
            os.chmod(path, 0o600)
    except Exception:
        pass


class DaemonState:
    def __init__(self, ws: Workspace, token: str, port: int, idle_timeout_s: float = 1800.0):
        self.ws = ws
        self.token = token
        self.port = port
        self.idle_timeout_s = idle_timeout_s
        self.last_activity = time.monotonic()
        self.one_time_tokens: dict[str, float] = {}  # ott -> expiry_monotonic
        self.browser_cookies: dict[str, float] = {}  # cookie_val -> expiry_monotonic
        self.ws_clients: set[Any] = set()

        # Enable studio if built static index exists
        static_dir = Path(__file__).resolve().parent / "studio_static"
        studio_enabled = (static_dir / "index.html").exists()

        self.engine = KBEngine(
            ws,
            studio_enabled=studio_enabled,
            studio_url_provider=self.issue_studio_url,
            ws_notifier=self.notify_ws_sync,
        )
        # Wire Phase 1 / Phase 2 runtime components if available
        self._try_attach_models_and_slots()

    def _try_attach_models_and_slots(self) -> None:
        try:
            from knowledge_forge.models_runtime import attach_builtin_models

            attach_builtin_models(self.engine)
        except ImportError:
            pass
        try:
            from knowledge_forge.slots import SlotRouter

            self.engine.slot_router = SlotRouter(self.ws)
        except ImportError:
            pass

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def issue_studio_url(self, query: str | None = None) -> str:
        if query is None:
            # Spec 5.1: kb_status studio_url must NEVER contain any secret or session/one-time token
            return f"http://127.0.0.1:{self.port}/studio/"
        ott = secrets.token_urlsafe(24)
        self.one_time_tokens[ott] = time.monotonic() + 600.0
        return f"http://127.0.0.1:{self.port}/studio/exchange?ott={ott}&{query}"

    def check_token_or_cookie(self, request: Request) -> bool:
        auth = request.headers.get("authorization") or ""
        cand = ""
        if auth.lower().startswith("bearer "):
            cand = auth[7:].strip()
        elif request.headers.get("x-kb-token"):
            cand = request.headers.get("x-kb-token", "").strip()
        if cand and hmac.compare_digest(cand.encode("utf-8"), self.token.encode("utf-8")):
            return True
        cval = request.cookies.get("kb_session")
        if cval:
            now_m = time.monotonic()
            for k, exp in list(self.browser_cookies.items()):
                if exp < now_m:
                    self.browser_cookies.pop(k, None)
                    continue
                if hmac.compare_digest(cval.encode("utf-8"), k.encode("utf-8")):
                    return True
        return False

    def notify_ws_sync(self, payload: dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        try:
            loop = asyncio.get_running_loop()
            for ws_conn in list(self.ws_clients):
                loop.create_task(ws_conn.send_json(payload))
        except RuntimeError:
            pass


class SecurityBoundaryMiddleware:
    """Pure ASGI middleware enforcing Spec 7: Host & Origin verification + mandatory session token."""

    def __init__(self, app, state: DaemonState):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        port = self.state.port
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
        allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host_hdr = headers.get("host", "").strip().lower()
        if host_hdr not in allowed_hosts:
            if scope["type"] == "http":
                resp = JSONResponse({"ok": False, "error": {"code": "PATH_NOT_ALLOWED", "message": "Invalid Host header"}}, status_code=403)
                await resp(scope, receive, send)
            else:
                await send({"type": "websocket.close", "code": 1008})
            return

        origin_hdr = headers.get("origin", "").strip().lower()
        if origin_hdr:
            allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
            if origin_hdr not in allowed_origins:
                if scope["type"] == "http":
                    resp = JSONResponse({"ok": False, "error": {"code": "PATH_NOT_ALLOWED", "message": "Forbidden Origin"}}, status_code=403)
                    await resp(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return

        self.state.touch()
        path = scope.get("path", "")
        if scope["type"] == "http" and path == "/studio/exchange":
            await self.app(scope, receive, send)
            return

        req = Request(scope)
        if not self.state.check_token_or_cookie(req):
            if scope["type"] == "http":
                resp = JSONResponse(
                    {"ok": False, "error": {"code": "PATH_NOT_ALLOWED", "message": "Unauthorized: missing or invalid session token"}},
                    status_code=401,
                )
                await resp(scope, receive, send)
            else:
                await send({"type": "websocket.close", "code": 1008})
            return

        await self.app(scope, receive, send)


def create_app(state: DaemonState) -> Starlette:
    async def health(_req: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "pid": os.getpid(),
                "version": __version__,
                "project_root": str(state.ws.root),
                "initialized": state.ws.initialized,
            }
        )

    async def call_tool(req: Request) -> JSONResponse:
        try:
            body = await req.json()
        except Exception:
            return JSONResponse({"ok": False, "error": {"code": "INVALID_INPUT", "message": "Invalid JSON body"}}, status_code=400)
        tool = str(body.get("tool") or "").strip()
        params = body.get("params") or {}
        loop = asyncio.get_running_loop()
        env = await loop.run_in_executor(None, state.engine.dispatch, tool, params)
        return JSONResponse(env)

    async def mcp_endpoint(req: Request) -> Response:
        """MCP Streamable HTTP JSON-RPC 2.0 endpoint."""
        try:
            msg = await req.json()
        except Exception:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}, status_code=400)

        loop = asyncio.get_running_loop()
        resp = await loop.run_in_executor(None, handle_mcp_jsonrpc, state.engine, msg)
        if resp is None:
            return Response(status_code=202)
        return JSONResponse(resp)

    async def studio_exchange(req: Request) -> Response:
        ott = req.query_params.get("ott") or ""
        now_m = time.monotonic()
        exp = state.one_time_tokens.pop(ott, None)
        if exp is None or exp < now_m:
            return JSONResponse({"ok": False, "error": {"code": "PATH_NOT_ALLOWED", "message": "Invalid or expired one-time token"}}, status_code=401)
        cookie_val = secrets.token_urlsafe(32)
        state.browser_cookies[cookie_val] = now_m + 12 * 3600.0
        # Preserve non-ott query params for hash/query navigation
        kept = [(k, v) for k, v in req.query_params.multi_items() if k != "ott"]
        qs = "&".join(f"{k}={v}" for k, v in kept)
        target = "/studio/" + (f"?{qs}" if qs else "")
        resp = RedirectResponse(url=target, status_code=302)
        resp.set_cookie(
            "kb_session",
            cookie_val,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp

    async def record_feedback(req: Request) -> JSONResponse:
        body = await req.json()
        note = str(body.get("note") or "").strip()
        if not note:
            return JSONResponse({"ok": False, "error": {"code": "INVALID_INPUT", "message": "note required"}}, status_code=400)
        with state.ws.lock:
            proj = state.ws.load_project() if state.ws.initialized else {"stage": "UNINITIALIZED"}
            arts = state.engine._list_artifacts_summary() if state.ws.initialized else []
            rec = {
                "timestamp": now_iso(),
                "note": note,
                "project_stage": proj.get("stage", "UNINITIALIZED"),
                "artifact_ids": [a["artifact_id"] for a in arts],
                "kb_version": __version__,
            }
            jsonio.append_jsonl(state.ws.kb / "feedback" / "notes.jsonl", rec, kind="feedback")
        return JSONResponse({"ok": True, "data": rec})

    routes: list[Any] = [
        Route("/api/health", health, methods=["GET"]),
        Route("/api/call", call_tool, methods=["POST"]),
        Route("/api/feedback", record_feedback, methods=["POST"]),
        Route("/mcp", mcp_endpoint, methods=["POST"]),
        Route("/studio/exchange", studio_exchange, methods=["GET"]),
    ]

    # Attach Companion Web Studio routes if Phase 2 studio module exists
    try:
        from knowledge_forge.studio_api import build_studio_routes

        routes.extend(build_studio_routes(state))
    except ImportError:
        pass

    app = Starlette(routes=routes)
    app.add_middleware(SecurityBoundaryMiddleware, state=state)
    return app


def handle_mcp_jsonrpc(engine: KBEngine, msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications have no id
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "knowledge-forge", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_CATALOG}}
    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") or {}
        env = engine.dispatch(tname, targs)
        txt = jsonio.dumps(env)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": txt}],
                "isError": not bool(env.get("ok")),
            },
        }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_daemon_blocking(project_root: Path, idle_timeout_s: float = 1800.0) -> int:
    ws = Workspace(project_root)
    if ws.initialized:
        ws.check_schema()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)

    state = DaemonState(ws, token=token, port=port, idle_timeout_s=idle_timeout_s)
    app = create_app(state)

    runtime_dir = ws.kb / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    # Ensure .kb/.gitignore excludes runtime/ even if daemon started prior to kb_init
    gi = ws.kb / ".gitignore"
    if not gi.exists():
        jsonio.atomic_write_text(gi, "runtime/\n")

    daemon_json_path = runtime_dir / "daemon.json"
    daemon_info = {
        "schema_version": "2.2",
        "pid": os.getpid(),
        "port": port,
        "token": token,
        "started_at": now_iso(),
    }
    jsonio.write_json(daemon_json_path, daemon_info)
    restrict_file_to_current_user(daemon_json_path)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
    server = uvicorn.Server(config)

    async def _serve_with_idle_watcher() -> None:
        async def _watcher() -> None:
            while not server.should_exit:
                await asyncio.sleep(2.0)
                idle = time.monotonic() - state.last_activity
                if idle >= state.idle_timeout_s and not state.engine.jobs.has_active_jobs():
                    server.should_exit = True
                    break

        watcher_task = asyncio.create_task(_watcher())
        try:
            await server.serve(sockets=[sock])
        finally:
            watcher_task.cancel()
            state.engine.jobs.shutdown()
            try:
                cur = jsonio.read_json(daemon_json_path)
                if isinstance(cur, dict) and cur.get("pid") == os.getpid():
                    daemon_json_path.unlink(missing_ok=True)
            except Exception:
                pass

    asyncio.run(_serve_with_idle_watcher())
    return 0
