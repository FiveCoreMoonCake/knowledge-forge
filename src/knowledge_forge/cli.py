"""CLI entrypoint for `kb` and `knowledge-forge` (spec 2.1, 2.3, 4.2, 9.2)."""

from __future__ import annotations

import argparse
import getpass
import json
import shutil
import sqlite3
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from knowledge_forge import __version__
from knowledge_forge.client import daemon_call, ensure_daemon, resolve_target_root, run_mcp_stdio
from knowledge_forge.core import jsonio
from knowledge_forge.daemon import restrict_file_to_current_user, run_daemon_blocking
from knowledge_forge.hardware import detect_hardware_profile, load_recommendations, model_cache_dir, user_home_dir


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass


def _cmd_call(args: argparse.Namespace) -> int:
    root = resolve_target_root(args.project_root)
    raw_json = args.json_str
    if raw_json == "-":
        raw_json = sys.stdin.read()
    try:
        params = json.loads(raw_json) if raw_json else {}
        if not isinstance(params, dict):
            raise ValueError("JSON root must be an object")
    except Exception as e:
        out = {"ok": False, "error": {"code": "INVALID_INPUT", "message": f"Invalid --json: {e}"}}
        print(jsonio.dumps(out))
        return 1
    env = daemon_call(root, args.tool, params)
    print(jsonio.dumps(env))
    return 0 if env.get("ok") else 1


def _cmd_daemon(args: argparse.Namespace) -> int:
    root = resolve_target_root(args.project_root)
    return run_daemon_blocking(root, idle_timeout_s=float(args.idle_timeout))


def _cmd_doctor(args: argparse.Namespace) -> int:
    hw = detect_hardware_profile()
    recs = load_recommendations()
    tier = hw["tier"]
    tier_models = (recs.get("builtin") or {}).get(tier) or {}

    fts5_ok = False
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        conn.close()
        fts5_ok = True
    except Exception:
        pass

    model_results: dict[str, Any] = {}
    try:
        from knowledge_forge.models_manager import compute_planned_download_bytes, doctor_ensure_models

        skip_dl = bool(args.skip_download)
        if not skip_dl and not args.models_from:
            planned_b, free_b = compute_planned_download_bytes(tier)
            if planned_b > 0:
                msg = (
                    f"检测到 {tier} 档位待下载内置模型，总大小 {planned_b / 1048576:.2f} MB，"
                    f"所需磁盘空间约 {(planned_b * 2) / 1048576:.2f} MB（当前可用 {free_b / (1024**3):.2f} GB）。"
                )
                out_stream = sys.stderr if args.json else sys.stdout
                print(msg, file=out_stream)
                if args.yes:
                    skip_dl = False
                elif not args.json and sys.stdin is not None and sys.stdin.isatty():
                    try:
                        ans = input("是否立即下载并校验内置模型？[Y/n]: ").strip().lower()
                        skip_dl = ans not in ("", "y", "yes")
                    except EOFError:
                        skip_dl = True
                else:
                    skip_dl = True

        model_results = doctor_ensure_models(
            tier=tier,
            mirror=args.mirror,
            models_from=Path(args.models_from) if args.models_from else None,
            skip_download=skip_dl,
            update_recommendations=bool(args.update_recommendations),
        )
    except ImportError:
        for cap in ("ocr", "formula", "embedding"):
            spec = tier_models.get(cap)
            model_results[cap] = {
                "status": "not_configured" if not spec else "pending",
                "degraded": True,
                "detail": "当前阶段未配置内置权重，使用纯文本与 FTS5 BM25 模式",
            }

    degraded = [k for k, v in model_results.items() if v.get("degraded")]
    report = {
        "kb_version": __version__,
        "python": sys.version.split()[0],
        "sqlite_fts5": fts5_ok,
        "hardware_profile": hw,
        "model_cache_dir": str(model_cache_dir()),
        "models": model_results,
        "degraded_capabilities": degraded,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    print(f"KnowledgeForge 体检报告 (v{__version__})")
    print("=" * 48)
    print(f"系统平台   : {hw['os']} ({hw['arch']}) · Python {report['python']}")
    print(f"CPU / 内存 : {hw['cpu_count']} 核 ({hw['simd']}) · {hw['ram_gb']} GB RAM")
    gpu = hw.get("gpu") or {}
    print(f"加速设备   : {gpu.get('name') or '无独立显卡'} (VRAM: {gpu.get('vram_gb', 0)} GB)")
    print(f"激活档位   : {tier}")
    print(f"SQLite FTS5: {'正常' if fts5_ok else '不可用'}")
    for w in hw.get("warnings") or []:
        print(f"[提示] {w}")
    print("-" * 48)
    print("内置模型状态:")
    for cap, info in model_results.items():
        st = info.get("status")
        det = info.get("detail") or ""
        size_mb = info.get("size_mb")
        sz_str = f" ({size_mb:.1f} MB)" if isinstance(size_mb, (int, float)) else ""
        print(f"  - {cap:10s}: {st}{sz_str} {det}")
    if degraded:
        print(f"当前降级项 : {', '.join(degraded)}（文本型资料全链路仍 100% 可用）")
    else:
        print("全部内置能力已就绪。")
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    target = Path(args.dir).resolve() if args.dir else Path.cwd().resolve() / "kf_demo_project"
    raw_dir = target / "raw_materials"
    raw_dir.mkdir(parents=True, exist_ok=True)

    pkg_demo = Path(__file__).resolve().parent / "data" / "demo"
    for src in sorted(pkg_demo.glob("*")):
        if src.is_file():
            shutil.copy2(src, raw_dir / src.name)

    readme_p = target / "DEMO_README.md"
    jsonio.atomic_write_text(
        readme_p,
        "# KnowledgeForge 占位示例项目（D7 挂起期间自写占位资料）\n\n"
        "> 说明：本项目为 `kb demo` 生成的**占位示例**，内部 `raw_materials/` 下的讲义与大纲均为开发者自行撰写的原创示例文本，可自由分发。\n\n"
        "下一步：在当前目录对你的 Agent 说：\n"
        "\"请读取 raw_materials 下的资料，帮我建立知识树并先出 10 道复习题。\"\n",
    )
    env = daemon_call(target, "kb_init", {"title": "计算机网络传输基础（占位示例）"})
    print(f"已生成占位示例项目: {target}")
    print(f"包含示例资料: {[p.name for p in sorted(raw_dir.iterdir())]}")
    if env.get("ok"):
        print(f"已初始化工作区 (project_id={env['data']['project_id']}, tier={env['data']['hardware_tier']})")
    return 0


def _cmd_feedback(args: argparse.Namespace) -> int:
    root = resolve_target_root(args.project_root)
    if args.note_or_subcmd == "export":
        kb_dir = root / ".kb"
        if not kb_dir.exists():
            print("当前目录尚未初始化 .kb/ 工作区", file=sys.stderr)
            return 1
        out_path = Path(args.output).resolve() if args.output else root / "kb_feedback_export.zip"
        collected: list[Path] = []
        for pattern in (
            "feedback/notes.jsonl",
            "reviews/*/diff.json",
            "reviews/pinned_requests.jsonl",
            "artifacts/*/lint_report.json",
        ):
            collected.extend(kb_dir.glob(pattern))
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in collected:
                if p.is_file():
                    zf.write(p, arcname=p.relative_to(kb_dir).as_posix())
        print(f"已导出本地反馈包 ({len(collected)} 个文件，未做任何网络上报): {out_path}")
        return 0

    note = (args.note_or_subcmd or "").strip()
    if not note:
        print("用法: kb feedback \"<一句话意见>\" 或 kb feedback export", file=sys.stderr)
        return 1
    info = ensure_daemon(root)
    payload = json.dumps({"note": note}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{info['port']}/api/feedback",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {info['token']}",
            "Host": f"127.0.0.1:{info['port']}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    if res.get("ok"):
        print("已记录反馈至 .kb/feedback/notes.jsonl")
        return 0
    print(json.dumps(res, ensure_ascii=False), file=sys.stderr)
    return 1


def _cmd_mcp(args: argparse.Namespace) -> int:
    root = resolve_target_root(args.project_root)
    if args.mcp_action == "install":
        client = (args.client or "claude").lower()
        snippet = {
            "mcpServers": {
                "knowledge-forge": {
                    "command": "kb",
                    "args": ["mcp", "--project-root", str(root)],
                }
            }
        }
        if args.config_path:
            cfg_p = Path(args.config_path).resolve()
            existing = jsonio.read_json(cfg_p, {}) or {}
            existing.setdefault("mcpServers", {})["knowledge-forge"] = snippet["mcpServers"]["knowledge-forge"]
            jsonio.write_json(cfg_p, existing, add_schema=False)
            print(f"已写入 {client} MCP 配置: {cfg_p}")
        else:
            print(f"# 请将以下片段加入 {client} 的 MCP 配置文件:")
            print(json.dumps(snippet, ensure_ascii=False, indent=2))
        return 0
    return run_mcp_stdio(root)


def _cmd_config(args: argparse.Namespace) -> int:
    if args.config_action == "set-key":
        slot = args.slot
        secret = args.stdin_key if args.stdin_key is not None else getpass.getpass(f"请输入槽位 {slot} 的 API Key: ").strip()
        if not secret:
            print("密钥不能为空", file=sys.stderr)
            return 1
        ref_name = f"kf_{slot}"
        stored_where = "credentials.json"
        try:
            from knowledge_forge.secrets_store import store_secret

            stored_where = store_secret(ref_name, secret)
        except ImportError:
            cred_p = user_home_dir() / "credentials.json"
            creds = jsonio.read_json(cred_p, {}) or {}
            creds[ref_name] = secret
            jsonio.write_json(cred_p, creds, add_schema=False)
            restrict_file_to_current_user(cred_p)
        print(f"已安全保存密钥引用 '{ref_name}' ({stored_where})。可在 kb_configure_slot 中使用 api_key_ref='{ref_name}'。")
        return 0
    print("未知的 config 子命令", file=sys.stderr)
    return 1


def _cmd_models(args: argparse.Namespace) -> int:
    recs = load_recommendations()
    opt_list = recs.get("optional") or []
    if args.models_action == "list":
        if not opt_list:
            print("当前暂无可选增强模型条目。")
            return 0
        print("可安装的可选增强模型:")
        for item in opt_list:
            print(
                f"  - {item['name']}: {item.get('description', '')} "
                f"(最低内存: {item.get('min_ram_gb', 16)}GB, 最低显存: {item.get('min_vram_gb', 0)}GB)"
            )
        return 0
    if args.models_action == "install":
        try:
            from knowledge_forge.models_manager import install_optional_model

            return install_optional_model(args.name)
        except ImportError:
            print("可选增强安装器尚未启用。", file=sys.stderr)
            return 1
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb", description="KnowledgeForge CLI & Daemon")
    parser.add_argument("--version", action="version", version=f"knowledge-forge {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_call = sub.add_parser("call", help="调用工具并返回统一 JSON 信封")
    p_call.add_argument("tool", help="工具名（如 kb_status）")
    p_call.add_argument("--json", dest="json_str", default="{}", help="JSON 入参字符串，传 '-' 从 stdin 读取")
    p_call.add_argument("--project-root", default=None)
    p_call.set_defaults(func=_cmd_call)

    p_daemon = sub.add_parser("daemon", help="启动当前项目的本地单写者守护进程")
    p_daemon.add_argument("--project-root", default=None)
    p_daemon.add_argument("--idle-timeout", type=float, default=1800.0)
    p_daemon.set_defaults(func=_cmd_daemon)

    p_doc = sub.add_parser("doctor", help="硬件分档自检、内置模型下载与校验")
    p_doc.add_argument("--mirror", default=None)
    p_doc.add_argument("--models-from", default=None)
    p_doc.add_argument("--update-recommendations", action="store_true")
    p_doc.add_argument("--skip-download", action="store_true")
    p_doc.add_argument("-y", "--yes", action="store_true", help="非交互模式下自动确认下载内置模型")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    p_demo = sub.add_parser("demo", help="生成自带占位讲义的示例项目")
    p_demo.add_argument("--dir", default=None)
    p_demo.set_defaults(func=_cmd_demo)

    p_fb = sub.add_parser("feedback", help="记录本地使用反馈或导出反馈压缩包（不自动上报）")
    p_fb.add_argument("note_or_subcmd", help="一句话反馈内容，或 'export'")
    p_fb.add_argument("--output", default=None)
    p_fb.add_argument("--project-root", default=None)
    p_fb.set_defaults(func=_cmd_feedback)

    p_mcp = sub.add_parser("mcp", help="MCP stdio 转发垫片或宿主配置写入")
    p_mcp.add_argument("mcp_action", nargs="?", default="serve", choices=["serve", "install"])
    p_mcp.add_argument("--client", default="claude")
    p_mcp.add_argument("--config-path", default=None)
    p_mcp.add_argument("--project-root", default=None)
    p_mcp.set_defaults(func=_cmd_mcp)

    p_cfg = sub.add_parser("config", help="安全管理各槽位密钥")
    p_cfg.add_argument("config_action", choices=["set-key"])
    p_cfg.add_argument(
        "slot",
        choices=["orchestrator", "batch_extractor", "vision_reader", "embedding", "image_generator", "tts_synthesizer"],
    )
    p_cfg.add_argument("--stdin-key", default=None, help=argparse.SUPPRESS)
    p_cfg.set_defaults(func=_cmd_config)

    p_mod = sub.add_parser("models", help="查看或安装隔离环境的可选增强模型")
    p_mod.add_argument("models_action", choices=["list", "install"])
    p_mod.add_argument("name", nargs="?", default="")
    p_mod.set_defaults(func=_cmd_models)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    return int(args.func(args))
