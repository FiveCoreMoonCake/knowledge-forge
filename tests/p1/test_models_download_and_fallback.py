"""Phase 1 deterministic checks: model auto-download (checksum mismatch, interrupted resume, self-test fallback, offline import, hardware gate)."""

from __future__ import annotations

import hashlib
import http.server
import socketserver
import threading
import zipfile
from pathlib import Path

import pytest

from knowledge_forge.models_manager import doctor_ensure_models, install_optional_model

pytestmark = pytest.mark.p1


class _FaultInjectingModelServer:
    """Local HTTP file server supporting byte-range resume and mid-stream interruption."""

    def __init__(self, root: Path):
        self.root = root
        self.interrupt_once_paths: set[str] = set()
        self.request_log: list[tuple[str, str]] = []
        self._httpd: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def __enter__(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                rel = self.path.split("?", 1)[0].lstrip("/")
                rng = self.headers.get("Range") or ""
                parent.request_log.append((rel, rng))
                fpath = parent.root / rel
                if not fpath.exists() or not fpath.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                data = fpath.read_bytes()
                if rel in parent.interrupt_once_paths:
                    parent.interrupt_once_paths.remove(rel)
                    half = max(1, len(data) // 2)
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data[:half])
                    self.wfile.flush()
                    return
                if rng.startswith("bytes="):
                    start = int(rng.split("=", 1)[1].split("-", 1)[0])
                    tail = data[start:]
                    self.send_response(206)
                    self.send_header("Content-Length", str(len(tail)))
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                    self.end_headers()
                    self.wfile.write(tail)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class ReusableTCPServer(socketserver.TCPServer):
            allow_reuse_address = True

        self._httpd = ReusableTCPServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()


def _real_tiny_ocr_files() -> tuple[Path, Path, Path]:
    base = Path(".cache/d2_models/snowfluke__ppu-paddle-ocr-models")
    return (
        base / "detection/PP-OCRv6_tiny_det.onnx",
        base / "recognition/PP-OCRv6_tiny_rec.onnx",
        base / "recognition/ppocrv6_tiny_dict.txt",
    )


def test_checksum_mismatch_interrupted_resume_and_selftest_fallback(tmp_path: Path, monkeypatch):
    det_src, rec_src, dict_src = _real_tiny_ocr_files()
    assert det_src.exists(), "Run D2 benchmark cache first so local ONNX fixture weights exist"

    srv_root = tmp_path / "srv"
    (srv_root / "good").mkdir(parents=True)
    (srv_root / "corrupt").mkdir(parents=True)

    det_b = det_src.read_bytes()
    rec_b = rec_src.read_bytes()
    dic_b = dict_src.read_bytes()

    (srv_root / "good" / "det.onnx").write_bytes(det_b)
    (srv_root / "good" / "rec.onnx").write_bytes(rec_b)
    (srv_root / "good" / "dict.txt").write_bytes(dic_b)
    # Invalid ONNX bytes whose SHA-256 matches manifest -> passes download & checksum, FAILS ONNX self-test!
    bad_onnx = b"NOT_AN_ONNX_PROTOBUF_GRAPH" * 50
    (srv_root / "corrupt" / "bad_det.onnx").write_bytes(bad_onnx)

    sha_det = hashlib.sha256(det_b).hexdigest()
    sha_rec = hashlib.sha256(rec_b).hexdigest()
    sha_dic = hashlib.sha256(dic_b).hexdigest()
    sha_bad = hashlib.sha256(bad_onnx).hexdigest()

    cache_dir = tmp_path / "model_cache"
    monkeypatch.setenv("KB_MODEL_CACHE_DIR", str(cache_dir))

    with _FaultInjectingModelServer(srv_root) as srv:
        # Scenario 1: Primary candidate has WRONG checksum -> must reject & fall back to candidate 2;
        # ALSO inject a mid-download interruption on candidate 2's rec.onnx (primary URL drops at 50%,
        # backup mirror URL resumes with HTTP Range bytes=<half>- and completes SHA-256 + ONNX self-test!)
        srv.interrupt_once_paths.add("good/rec.onnx")

        recs_1 = {
            "builtin": {
                "lite_cpu": {
                    "ocr": {
                        "id": "ocr-bad-checksum",
                        "license": "Apache-2.0",
                        "files": [
                            {
                                "role": "det",
                                "filename": "det.onnx",
                                "size_bytes": len(det_b),
                                "sha256": "0" * 64,  # Deliberate checksum mismatch!
                                "url": f"{srv.base_url}/good/det.onnx",
                            }
                        ],
                        "fallback_candidates": [
                            {
                                "id": "ocr-good-fallback",
                                "license": "Apache-2.0",
                                "files": [
                                    {
                                        "role": "det",
                                        "filename": "det.onnx",
                                        "size_bytes": len(det_b),
                                        "sha256": sha_det,
                                        "url": f"{srv.base_url}/good/det.onnx",
                                    },
                                    {
                                        "role": "rec",
                                        "filename": "rec.onnx",
                                        "size_bytes": len(rec_b),
                                        "sha256": sha_rec,
                                        "url": f"{srv.base_url}/good/rec.onnx",
                                        "mirror_urls": [f"{srv.base_url}/good/rec.onnx?retry=1"],
                                    },
                                    {
                                        "role": "dict",
                                        "filename": "dict.txt",
                                        "size_bytes": len(dic_b),
                                        "sha256": sha_dic,
                                        "url": f"{srv.base_url}/good/dict.txt",
                                    },
                                ],
                            }
                        ],
                    },
                    "formula": None,
                    "embedding": None,
                }
            }
        }
        res1 = doctor_ensure_models(tier="lite_cpu", recommendations_override=recs_1)
        assert res1["ocr"]["status"] == "ready"
        assert res1["ocr"]["id"] == "ocr-good-fallback"
        assert res1["ocr"]["fell_back_from"] == "ocr-bad-checksum"
        assert res1["ocr"]["fallback_reason"] == "checksum_mismatch"
        # Verify Range resume was actually exercised after the interrupted transfer!
        assert any(rng.startswith("bytes=") for _p, rng in srv.request_log)

        # Scenario 2: Primary candidate passes SHA-256 but fails ONNX self-test -> falls back cleanly!
        cache_dir2 = tmp_path / "model_cache_2"
        monkeypatch.setenv("KB_MODEL_CACHE_DIR", str(cache_dir2))
        recs_2 = {
            "builtin": {
                "lite_cpu": {
                    "ocr": {
                        "id": "ocr-corrupt-graph",
                        "license": "Apache-2.0",
                        "files": [
                            {"role": "det", "filename": "det.onnx", "size_bytes": len(bad_onnx), "sha256": sha_bad, "url": f"{srv.base_url}/corrupt/bad_det.onnx"},
                            {"role": "rec", "filename": "rec.onnx", "size_bytes": len(rec_b), "sha256": sha_rec, "url": f"{srv.base_url}/good/rec.onnx"},
                            {"role": "dict", "filename": "dict.txt", "size_bytes": len(dic_b), "sha256": sha_dic, "url": f"{srv.base_url}/good/dict.txt"},
                        ],
                        "fallback_candidates": [
                            {
                                "id": "ocr-healthy-backup",
                                "license": "Apache-2.0",
                                "files": [
                                    {"role": "det", "filename": "det.onnx", "size_bytes": len(det_b), "sha256": sha_det, "url": f"{srv.base_url}/good/det.onnx"},
                                    {"role": "rec", "filename": "rec.onnx", "size_bytes": len(rec_b), "sha256": sha_rec, "url": f"{srv.base_url}/good/rec.onnx"},
                                    {"role": "dict", "filename": "dict.txt", "size_bytes": len(dic_b), "sha256": sha_dic, "url": f"{srv.base_url}/good/dict.txt"},
                                ],
                            }
                        ],
                    },
                    "formula": {
                        "id": "formula-broken-no-fallback",
                        "license": "MIT",
                        "files": [
                            {"role": "encoder", "filename": "enc.onnx", "size_bytes": len(bad_onnx), "sha256": sha_bad, "url": f"{srv.base_url}/corrupt/bad_det.onnx"},
                            {"role": "decoder", "filename": "dec.onnx", "size_bytes": len(bad_onnx), "sha256": sha_bad, "url": f"{srv.base_url}/corrupt/bad_det.onnx"},
                            {"role": "tokenizer", "filename": "tok.json", "size_bytes": len(dic_b), "sha256": sha_dic, "url": f"{srv.base_url}/good/dict.txt"},
                            {"role": "config", "filename": "cfg.json", "size_bytes": len(dic_b), "sha256": sha_dic, "url": f"{srv.base_url}/good/dict.txt"},
                        ],
                    },
                    "embedding": None,
                }
            }
        }
        res2 = doctor_ensure_models(tier="lite_cpu", recommendations_override=recs_2)
        assert res2["ocr"]["status"] == "ready"
        assert res2["ocr"]["id"] == "ocr-healthy-backup"
        assert res2["ocr"]["fell_back_from"] == "ocr-corrupt-graph"
        assert res2["ocr"]["fallback_reason"] == "self_test_failed"
        # Formula had no fallback -> cleanly degraded without raising!
        assert res2["formula"]["status"] == "self_test_failed" and res2["formula"]["degraded"] is True

    # Scenario 3: Offline zip bundle import (zero network!)
    bundle_zip = tmp_path / "offline_models.zip"
    with zipfile.ZipFile(bundle_zip, "w") as zf:
        zf.writestr("ocr-offline/det.onnx", det_b)
        zf.writestr("ocr-offline/rec.onnx", rec_b)
        zf.writestr("ocr-offline/dict.txt", dic_b)
    cache_dir3 = tmp_path / "model_cache_3"
    monkeypatch.setenv("KB_MODEL_CACHE_DIR", str(cache_dir3))
    recs_offline = {
        "builtin": {
            "lite_cpu": {
                "ocr": {
                    "id": "ocr-offline",
                    "license": "Apache-2.0",
                    "files": [
                        {"role": "det", "filename": "det.onnx", "size_bytes": len(det_b), "sha256": sha_det, "url": "http://127.0.0.1:1/unreachable"},
                        {"role": "rec", "filename": "rec.onnx", "size_bytes": len(rec_b), "sha256": sha_rec, "url": "http://127.0.0.1:1/unreachable"},
                        {"role": "dict", "filename": "dict.txt", "size_bytes": len(dic_b), "sha256": sha_dic, "url": "http://127.0.0.1:1/unreachable"},
                    ],
                },
                "formula": None,
                "embedding": None,
            }
        }
    }
    res3 = doctor_ensure_models(tier="lite_cpu", models_from=bundle_zip, recommendations_override=recs_offline)
    assert res3["ocr"]["status"] == "ready" and res3["ocr"]["degraded"] is False


def test_optional_model_hardware_gate_refusal():
    # Optional VLM requiring 6GB VRAM must be refused on a CPU-only machine (vram=0)
    code = install_optional_model(
        "docling-layout",
        hw_override={"ram_gb": 16.0, "gpu": {"vendor": "none", "vram_gb": 0.0}},
    )
    assert code != 0
