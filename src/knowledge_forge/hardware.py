"""Hardware tier detection & default 4-slot configuration (spec 4.1, 4.2, 4.4)."""

from __future__ import annotations

import ctypes
import fnmatch
import json
import os
import platform
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.workspace import now_iso

SLOT_DEFINITIONS: list[dict[str, str]] = [
    {
        "slot_id": "orchestrator",
        "ui_title": "1. 总控与质检大脑",
        "description": "理解意图、审校中心知识树、设计全局大纲、溯源终审。",
        "default_fallback": "host_agent",
    },
    {
        "slot_id": "batch_extractor",
        "ui_title": "2. 分段快筛工人（高频跑量槽）",
        "description": "并发扫描长文档切片，抽取 5 类知识原子卡片。",
        "default_fallback": "host_delegated",
    },
    {
        "slot_id": "vision_reader",
        "ui_title": "3. 疑难图表视觉官（按需唤醒槽）",
        "description": "仅当图片缺失正文图注、或遇手写/极复杂数据图时调用。",
        "default_fallback": "local_ocr_and_caption",
    },
    {
        "slot_id": "embedding",
        "ui_title": "4. 语义关联与去重引擎（高级折叠槽）",
        "description": "跨章概念关联发现、跨书共现匹配、生成题目语义去重。",
        "default_fallback": "local_onnx",
    },
]

VALID_SLOT_IDS = {s["slot_id"] for s in SLOT_DEFINITIONS} | {"image_generator", "tts_synthesizer"}


def user_home_dir() -> Path:
    override = os.environ.get("KB_USER_HOME")
    if override:
        return Path(override).resolve()
    return Path.home() / ".knowledge-forge"


def model_cache_dir() -> Path:
    override = os.environ.get("KB_MODEL_CACHE_DIR")
    if override:
        return Path(override).resolve()
    return user_home_dir() / "models"


def load_recommendations() -> dict[str, Any]:
    """Load model_recommendations.json from user cache (if updated), repo root, or package data."""
    user_rec = user_home_dir() / "model_recommendations.json"
    if user_rec.exists():
        try:
            return json.loads(user_rec.read_text(encoding="utf-8"))
        except Exception:
            pass
    repo_rec = Path(__file__).resolve().parents[2] / "model_recommendations.json"
    if repo_rec.exists():
        return json.loads(repo_rec.read_text(encoding="utf-8"))
    pkg_rec = Path(__file__).resolve().parent / "data" / "model_recommendations.json"
    if pkg_rec.exists():
        return json.loads(pkg_rec.read_text(encoding="utf-8"))
    return {"schema_version": SCHEMA_VERSION, "builtin": {"lite_cpu": {}, "pro_local": {}}, "optional": []}


def _total_ram_gb() -> float:
    try:
        import psutil

        return round(psutil.virtual_memory().total / (1024**3), 2)
    except Exception:
        if os.name == "nt":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))  # type: ignore[attr-defined]
            return round(stat.ullTotalPhys / (1024**3), 2)
        return 16.0


def _detect_gpu() -> dict[str, Any]:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == "darwin" and ("arm" in machine or "aarch64" in machine):
        return {"vendor": "apple", "name": "Apple Silicon", "vram_gb": _total_ram_gb(), "backend": "coreml"}
    # Probe nvidia-smi quickly
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            first = proc.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",")]
            if len(parts) >= 2:
                vram_mb = float(parts[1])
                return {
                    "vendor": "nvidia",
                    "name": parts[0],
                    "vram_gb": round(vram_mb / 1024.0, 2),
                    "backend": "cuda_or_dml",
                }
    except Exception:
        pass
    return {"vendor": "none", "name": None, "vram_gb": 0.0, "backend": "cpu"}


def _probe_ollama(patterns: list[str]) -> dict[str, Any]:
    if os.environ.get("KB_DISABLE_OLLAMA_PROBE") == "1":
        return {"running": False, "matched_model": None, "models": []}
    url = os.environ.get("KB_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=0.35) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        models = [str(m.get("name") or "") for m in payload.get("models") or [] if m.get("name")]
        matched = None
        for m in models:
            ml = m.lower()
            if any(fnmatch.fnmatch(ml, pat.lower()) for pat in patterns):
                matched = m
                break
        return {"running": True, "matched_model": matched, "models": models}
    except Exception:
        return {"running": False, "matched_model": None, "models": []}


def detect_hardware_profile() -> dict[str, Any]:
    override_tier = os.environ.get("KB_FORCE_HARDWARE_TIER")
    ram_gb = _total_ram_gb()
    machine = platform.machine().lower()
    simd = "neon" if ("arm" in machine or "aarch64" in machine) else ("avx2" if "64" in machine else "basic")
    gpu = _detect_gpu()
    recs = load_recommendations()
    ollama = _probe_ollama(recs.get("ollama_auto_mount_patterns") or [])

    if override_tier in ("lite_cpu", "pro_local"):
        tier = override_tier
    elif (gpu["vendor"] == "apple" and ram_gb >= 16.0) or (gpu.get("vram_gb", 0.0) >= 6.0):
        tier = "pro_local"
    else:
        tier = "lite_cpu"

    onnx_providers: list[str] = ["CPUExecutionProvider"]
    try:
        import onnxruntime as ort

        onnx_providers = list(ort.get_available_providers())
    except Exception:
        pass

    warnings: list[str] = []
    if ram_gb < 16.0:
        warnings.append(f"当前内存 {ram_gb}GB 低于最低保障配置 16GB，部分内置模型可能运行较慢或受限。")

    return {
        "schema_version": SCHEMA_VERSION,
        "tier": tier,
        "os": platform.system(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "simd": simd,
        "ram_gb": ram_gb,
        "below_minimum_ram": ram_gb < 16.0,
        "gpu": gpu,
        "onnx_providers": onnx_providers,
        "ollama": ollama,
        "warnings": warnings,
        "detected_at": now_iso(),
    }


def default_model_slots(hw_profile: dict[str, Any]) -> dict[str, Any]:
    ollama = hw_profile.get("ollama") or {}
    matched_ollama = ollama.get("matched_model") if hw_profile.get("tier") == "pro_local" else None
    slots: list[dict[str, Any]] = []
    for sdef in SLOT_DEFINITIONS:
        sid = sdef["slot_id"]
        if sid == "batch_extractor" and matched_ollama:
            slots.append(
                {
                    "slot_id": sid,
                    "mode": "local_ollama",
                    "fallback_mode": "local_ollama",
                    "base_url": os.environ.get("KB_OLLAMA_URL", "http://127.0.0.1:11434"),
                    "model": matched_ollama,
                    "concurrency": 4,
                }
            )
        else:
            fb = "local_ollama" if (sid == "batch_extractor" and ollama.get("running") and ollama.get("models")) else sdef["default_fallback"]
            slots.append(
                {
                    "slot_id": sid,
                    "mode": "fallback",
                    "fallback_mode": fb,
                    "concurrency": 8,
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "slots": slots,
        "updated_at": now_iso(),
    }
