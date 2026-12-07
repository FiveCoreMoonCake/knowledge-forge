"""Builtin ONNX model downloader, checksum verifier, resume/mirror/offline handler & optional installer (spec 2.3, 10.2)."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from knowledge_forge.core import jsonio
from knowledge_forge.hardware import detect_hardware_profile, load_recommendations, model_cache_dir, user_home_dir
from knowledge_forge.models_runtime import instantiate_model_for_capability, run_builtin_self_test


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def _apply_mirror(url: str, mirror: str | None) -> str:
    m = (mirror or os.environ.get("KB_MODEL_MIRROR") or "").strip().rstrip("/")
    if not m:
        return url
    if url.startswith("https://huggingface.co/"):
        return m + "/" + url[len("https://huggingface.co/") :]
    return url


def _candidate_urls(file_spec: dict[str, Any], mirror: str | None) -> list[str]:
    urls: list[str] = []
    primary = file_spec.get("url")
    if primary:
        mirrored = _apply_mirror(primary, mirror)
        urls.append(mirrored)
        if mirrored != primary:
            urls.append(primary)
    for mu in file_spec.get("mirror_urls") or []:
        if mu not in urls:
            urls.append(mu)
    return urls


def _download_with_resume(url: str, dest: Path, expected_sha256: str, timeout: float = 60.0) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    existing_bytes = part.stat().st_size if part.exists() else 0

    headers = {"User-Agent": "knowledge-forge/0.1"}
    if existing_bytes > 0:
        headers["Range"] = f"bytes={existing_bytes}-"

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        code = getattr(resp, "status", 200)
        clen = int(resp.headers.get("Content-Length") or 0)
        if existing_bytes > 0 and code == 206:
            mode = "ab"
            expected_total = existing_bytes + clen if clen > 0 else 0
        else:
            mode = "wb"
            expected_total = clen
        with open(part, mode) as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)

    actual_size = part.stat().st_size if part.exists() else 0
    if expected_total > 0 and actual_size < expected_total:
        # Keep .part file on disk so subsequent retry / mirror resumes via HTTP Range!
        raise ConnectionError(f"下载中途断开 ({actual_size}/{expected_total} bytes)")

    actual_sha = _sha256_file(part)
    if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
        part.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 校验和不匹配 (期望 {expected_sha256[:12]}…, 实得 {actual_sha[:12]}…)")
    os.replace(part, dest)


def _import_from_offline_bundle(models_from: Path, model_id: str, file_spec: dict[str, Any], dest: Path) -> None:
    fname = file_spec["filename"]
    expected_sha = file_spec.get("sha256") or ""
    dest.parent.mkdir(parents=True, exist_ok=True)

    if models_from.is_dir():
        candidates = [models_from / model_id / fname, models_from / Path(fname).name]
        src = next((p for p in candidates if p.exists()), None)
        if src is None:
            raise FileNotFoundError(f"离线包中未找到 {model_id}/{fname}")
        shutil.copy2(src, dest)
    elif models_from.is_file() and zipfile.is_zipfile(models_from):
        with zipfile.ZipFile(models_from, "r") as zf:
            names = set(zf.namelist())
            key = next((k for k in (f"{model_id}/{fname}", fname, Path(fname).name) if k in names), None)
            if key is None:
                raise FileNotFoundError(f"离线压缩包中未找到 {model_id}/{fname}")
            dest.write_bytes(zf.read(key))
    else:
        raise FileNotFoundError(f"无效的离线模型路径: {models_from}")

    if expected_sha:
        actual = _sha256_file(dest)
        if actual.lower() != expected_sha.lower():
            dest.unlink(missing_ok=True)
            raise ValueError(f"离线包文件 SHA-256 校验失败: {fname}")


def ensure_single_candidate(
    cap: str,
    cand: dict[str, Any],
    *,
    cache_root: Path,
    tier: str,
    mirror: str | None = None,
    models_from: Path | None = None,
    skip_download: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Ensure one candidate's files exist, pass SHA-256, and pass immediate ONNX self-test."""
    mid = cand["id"]
    mdir = cache_root / mid
    files = cand.get("files") or []
    total_bytes = sum(int(f.get("size_bytes") or 0) for f in files)

    for fspec in files:
        dest = mdir / fspec["filename"]
        exp_sha = fspec.get("sha256") or ""
        if dest.exists():
            if not exp_sha or _sha256_file(dest).lower() == exp_sha.lower():
                continue
            dest.unlink(missing_ok=True)

        if skip_download and models_from is None:
            return False, {
                "status": "not_downloaded",
                "id": mid,
                "degraded": True,
                "size_mb": round(total_bytes / 1048576.0, 2),
                "detail": "尚未下载（运行 kb doctor 自动获取）",
            }

        if models_from is not None:
            try:
                _import_from_offline_bundle(models_from, mid, fspec, dest)
                continue
            except Exception as e:
                return False, {
                    "status": "offline_import_failed",
                    "id": mid,
                    "degraded": True,
                    "reason": str(e),
                    "detail": f"离线包导入失败: {e}",
                }

        urls = _candidate_urls(fspec, mirror)
        last_err: Exception | None = None
        for u in urls:
            try:
                _download_with_resume(u, dest, exp_sha)
                last_err = None
                break
            except Exception as e:
                last_err = e
        if last_err is not None:
            err_msg = str(last_err)
            code = "checksum_mismatch" if "SHA-256" in err_msg else "download_failed"
            return False, {
                "status": code,
                "id": mid,
                "degraded": True,
                "reason": err_msg,
                "detail": f"下载或校验失败: {err_msg}",
            }

    # Immediate self-test right after download/verify (Spec 10.2 #5)
    try:
        runner = instantiate_model_for_capability(cap, cand, mdir, tier=tier)
        run_builtin_self_test(cap, runner)
    except Exception as e:
        return False, {
            "status": "self_test_failed",
            "id": mid,
            "degraded": True,
            "reason": str(e),
            "detail": f"自检推理失败: {e}",
        }

    actual_bytes = sum((mdir / f["filename"]).stat().st_size for f in files if (mdir / f["filename"]).exists())
    return True, {
        "status": "ready",
        "id": mid,
        "degraded": False,
        "size_mb": round(actual_bytes / 1048576.0, 2),
        "license": cand.get("license", ""),
        "detail": f"{mid} 已就绪并通过自检",
    }


def compute_planned_download_bytes(tier: str, recs: dict[str, Any] | None = None) -> tuple[int, int]:
    cache_root = model_cache_dir()
    cache_root.mkdir(parents=True, exist_ok=True)
    recs = recs if recs is not None else load_recommendations()
    tier_cfg = (recs.get("builtin") or {}).get(tier) or {}
    planned_bytes = 0
    for cap in ("ocr", "formula", "embedding"):
        c0 = tier_cfg.get(cap)
        if isinstance(c0, dict) and c0.get("id"):
            for f in c0.get("files") or []:
                if not (cache_root / c0["id"] / f["filename"]).exists():
                    planned_bytes += int(f.get("size_bytes") or 0)
    free_bytes = shutil.disk_usage(cache_root).free
    return planned_bytes, free_bytes


def doctor_ensure_models(
    *,
    tier: str,
    mirror: str | None = None,
    models_from: Path | None = None,
    skip_download: bool = False,
    update_recommendations: bool = False,
    recommendations_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cache_root = model_cache_dir()
    cache_root.mkdir(parents=True, exist_ok=True)

    if update_recommendations:
        try:
            url = (
                mirror.rstrip("/") + "/model_recommendations.json"
                if mirror
                else "https://raw.githubusercontent.com/FiveCoreMoonCake/knowledge-forge/main/model_recommendations.json"
            )
            with urllib.request.urlopen(url, timeout=10.0) as resp:
                raw = resp.read().decode("utf-8")
            jsonio.atomic_write_text(user_home_dir() / "model_recommendations.json", raw)
        except Exception:
            pass

    recs = recommendations_override if recommendations_override is not None else load_recommendations()
    tier_cfg = (recs.get("builtin") or {}).get(tier) or {}

    # Compute total planned download size & check free disk space upfront (Spec 1.2 #3)
    planned_bytes = 0
    for cap in ("ocr", "formula", "embedding"):
        c0 = tier_cfg.get(cap)
        if isinstance(c0, dict):
            for f in c0.get("files") or []:
                if not (cache_root / c0["id"] / f["filename"]).exists():
                    planned_bytes += int(f.get("size_bytes") or 0)
    free_bytes = shutil.disk_usage(cache_root).free

    state_file = cache_root / "installed_state.json"
    installed_state = jsonio.read_json(state_file, {}) or {}
    results: dict[str, Any] = {}

    for cap in ("ocr", "formula", "embedding"):
        primary = tier_cfg.get(cap)
        if not isinstance(primary, dict) or not primary.get("id"):
            results[cap] = {
                "status": "not_configured",
                "degraded": True,
                "detail": "推荐表中未配置该能力，处于纯文本/BM25 降级模式",
            }
            continue

        if not skip_download and planned_bytes > 0 and free_bytes < planned_bytes * 2:
            results[cap] = {
                "status": "insufficient_disk",
                "degraded": True,
                "detail": f"可用磁盘空间不足（需 {planned_bytes / 1048576:.1f} MB）",
            }
            continue

        chain = [primary, *(primary.get("fallback_candidates") or [])]
        last_failure: dict[str, Any] | None = None
        succeeded = False
        for idx, cand in enumerate(chain):
            ok, info = ensure_single_candidate(
                cap,
                cand,
                cache_root=cache_root,
                tier=tier,
                mirror=mirror,
                models_from=models_from,
                skip_download=skip_download,
            )
            if ok:
                if idx > 0 and last_failure is not None:
                    info["fell_back_from"] = last_failure.get("id")
                    info["fallback_reason"] = last_failure.get("status")
                results[cap] = info
                installed_state[cap] = {"id": cand["id"], "tier": tier}
                succeeded = True
                break
            last_failure = info

        if not succeeded:
            assert last_failure is not None
            results[cap] = last_failure

    jsonio.write_json(state_file, installed_state)
    return results


def install_optional_model(name: str, hw_override: dict[str, Any] | None = None) -> int:
    """Spec 2.1 & 10.2: isolated uv venv install for optional heavy enhancements; refuse if hardware insufficient."""
    recs = load_recommendations()
    opt_list = recs.get("optional") or []
    target = next((x for x in opt_list if x.get("name") == name), None)
    if target is None:
        print(f"未找到可选增强模型 {name!r}。运行 kb models list 查看可装项。", file=sys.stderr)
        return 1

    hw = hw_override or detect_hardware_profile()
    min_ram = float(target.get("min_ram_gb") or 0.0)
    min_vram = float(target.get("min_vram_gb") or 0.0)
    cur_ram = float(hw.get("ram_gb") or 0.0)
    cur_vram = float((hw.get("gpu") or {}).get("vram_gb") or 0.0)

    if cur_ram < min_ram or cur_vram < min_vram:
        print(
            f"拒绝安装可选增强 {name!r}：当前硬件配置不达标 "
            f"(当前 RAM={cur_ram}GB / VRAM={cur_vram}GB；要求最低 RAM>={min_ram}GB / VRAM>={min_vram}GB)。",
            file=sys.stderr,
        )
        return 2

    env_dir = user_home_dir() / "optional_envs" / name
    env_dir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["uv", "venv", str(env_dir), "--python", sys.executable], check=True)
    pkgs = target.get("pip_packages") or []
    if pkgs:
        subprocess.run(["uv", "pip", "install", "--python", str(env_dir), *pkgs], check=True)
    jsonio.write_json(env_dir / "installed_optional.json", {"name": name, "ready": True})
    print(f"已在独立隔离环境中安装可选增强模型 {name!r}: {env_dir}")
    return 0
