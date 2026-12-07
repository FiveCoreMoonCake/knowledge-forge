"""Local mock OpenAI-compatible HTTP server for deterministic slot & fault-injection testing (spec 9.1, 9.2)."""

from __future__ import annotations

import base64
import http.server
import io
import json
import re
import socketserver
import threading
import time
from typing import Any

from PIL import Image, ImageDraw


import struct
import wave


def _make_mock_wav_bytes() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        samples = b"".join(struct.pack("<h", int(4000 * ((i % 40) / 40.0 - 0.5))) for i in range(400))
        wf.writeframes(samples)
    return buf.getvalue()


def _make_mock_png_b64() -> str:
    im = Image.new("RGB", (180, 120), (235, 245, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([15, 15, 165, 105], outline=(40, 90, 200), width=3)
    d.text((30, 50), "Redrawn Concept", fill=(10, 20, 40))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class MockOpenAIServer:
    """Deterministic local OpenAI-compatible server with programmable fault injection."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.rate_limit_count: int = 0  # Next N requests return HTTP 429
        self.timeout_sleep_s: float = 0.0  # Sleep before responding to trigger client timeout
        self.malformed_json_count: int = 0  # Next N chat completions return non-JSON garbage
        self.bad_quote_once: bool = False  # Return a non-substring quote once to test Linter repair retry
        self.expected_bearer: str | None = None
        self._httpd: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url: str = ""
        self._lock = threading.Lock()

    def __enter__(self) -> "MockOpenAIServer":
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw_bytes = self.rfile.read(length)
                raw = raw_bytes.decode("utf-8", errors="replace")
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "ssml+xml" in ctype or raw.lstrip().startswith("<speak"):
                    body: dict[str, Any] = {"ssml": raw}
                else:
                    body = json.loads(raw) if raw else {}
                auth = self.headers.get("Authorization") or ""
                azure_key = self.headers.get("Ocp-Apim-Subscription-Key") or ""

                with parent._lock:
                    parent.requests.append(
                        {"path": self.path, "auth": auth, "azure_key": azure_key, "content_type": ctype, "body": body}
                    )
                    if self.path.endswith("/cognitiveservices/v1"):
                        if parent.expected_bearer and azure_key != parent.expected_bearer:
                            self.send_response(401)
                            self.end_headers()
                            self.wfile.write(b'{"error":{"message":"invalid azure subscription key"}}')
                            return
                    elif parent.expected_bearer and auth != f"Bearer {parent.expected_bearer}":
                        self.send_response(401)
                        self.end_headers()
                        self.wfile.write(b'{"error":{"message":"invalid api key"}}')
                        return
                    if parent.rate_limit_count > 0:
                        parent.rate_limit_count -= 1
                        self.send_response(429)
                        self.send_header("Retry-After", "0.05")
                        self.end_headers()
                        self.wfile.write(b'{"error":{"message":"rate limit exceeded"}}')
                        return
                    sleep_s = parent.timeout_sleep_s

                if sleep_s > 0:
                    time.sleep(sleep_s)

                if self.path.endswith(("/audio/speech", "/cognitiveservices/v1")):
                    audio_b = _make_mock_wav_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(audio_b)))
                    self.end_headers()
                    self.wfile.write(audio_b)
                    return

                if self.path.endswith("/chat/completions"):
                    with parent._lock:
                        if parent.malformed_json_count > 0:
                            parent.malformed_json_count -= 1
                            content = "NOT VALID JSON {{{ broken output"
                        else:
                            content = parent._build_chat_reply(body)
                    resp_obj = {
                        "id": "chatcmpl-mock",
                        "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 200, "completion_tokens": 100, "total_tokens": 300},
                    }
                elif self.path.endswith("/embeddings"):
                    inputs = body.get("input") or []
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    data = []
                    for i, txt in enumerate(inputs):
                        # Deterministic hash-seeded pseudo-semantic 64-d vector
                        vec = [0.0] * 64
                        for ch in str(txt):
                            vec[ord(ch) % 64] += 1.0
                        if all(v == 0.0 for v in vec):
                            vec[0] = 1.0
                        data.append({"object": "embedding", "index": i, "embedding": vec})
                    resp_obj = {
                        "object": "list",
                        "data": data,
                        "usage": {"prompt_tokens": 50 * max(1, len(inputs)), "total_tokens": 50 * max(1, len(inputs))},
                    }
                elif self.path.endswith("/images/generations"):
                    resp_obj = {
                        "created": 1700000000,
                        "data": [{"b64_json": _make_mock_png_b64()}],
                        "usage": {"prompt_tokens": 80, "completion_tokens": 20},
                    }
                else:
                    self.send_response(404)
                    self.end_headers()
                    return

                payload_b = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload_b)))
                self.end_headers()
                self.wfile.write(payload_b)

        class ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._httpd = ReusableThreadingTCPServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def _build_chat_reply(self, body: dict[str, Any]) -> str:
        msgs = body.get("messages") or []
        # Vision request check
        first_user = next((m for m in msgs if m.get("role") == "user"), {})
        ucontent = first_user.get("content")
        if isinstance(ucontent, list):
            return "折线图展示了拥塞窗口 cwnd 在慢启动阶段指数上升并在阈值处转为线性增长。"

        sys_txt = str((msgs[0].get("content") if msgs else "") or "")
        if "style_observations" in sys_txt:
            return json.dumps(
                {"style_observations": {"question_tone": "严谨案例情境式设问", "writing_voice": "学术简明"}},
                ensure_ascii=False,
            )

        # Parse batch chunks from user JSON message and build grounded atoms with exact verbatim quotes
        try:
            u_obj = json.loads(str(ucontent or "{}"))
        except Exception:
            u_obj = {}
        doc_id = u_obj.get("doc_id") or "d_00000000"
        chunks = u_obj.get("chunks") or []
        atoms = []
        for idx, ch in enumerate(chunks[:2]):
            cid = ch["chunk_id"]
            txt = ch["text"]
            quote = txt[:40]
            if self.bad_quote_once:
                self.bad_quote_once = False
                quote = "这段话不在原文切片里_触发自动重试修复"
            hp_title = " / ".join(ch.get("heading_path") or []) or f"要点_{idx}"
            atoms.append(
                {
                    "type": "concept_rule" if idx == 0 else "contrast_conflict",
                    "title": hp_title,
                    "content": txt[:90],
                    "bloom_level": "understand",
                    "source_refs": [
                        {
                            "doc_id": doc_id,
                            "chunk_ids": [cid],
                            "quotes": [{"chunk_id": cid, "text": quote}],
                        }
                    ],
                }
            )
        return json.dumps({"atoms": atoms}, ensure_ascii=False)

    def __exit__(self, *exc) -> None:
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
