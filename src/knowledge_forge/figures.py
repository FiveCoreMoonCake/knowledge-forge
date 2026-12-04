"""Deterministic figure spec validation, SVG sanitization, and rendering (spec 5.5)."""

from __future__ import annotations

import ast
import io
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.core.ids import asset_id as compute_asset_id
from knowledge_forge.workspace import Workspace

# Configure matplotlib CJK font fallback once
for _font_name in ("Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC", "DejaVu Sans"):
    plt.rcParams.setdefault("font.sans-serif", [])
if "Microsoft YaHei" not in plt.rcParams["font.sans-serif"]:
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans", *plt.rcParams["font.sans-serif"]]
plt.rcParams["axes.unicode_minus"] = False

VALID_SPEC_KINDS = {"table", "chart", "diagram", "formula", "plot", "svg", "image_model"}

_SAFE_MATH_FUNCS: dict[str, Any] = {
    "sin": np.sin,
    "cos": np.cos,
    "tan": np.tan,
    "exp": np.exp,
    "log": np.log,
    "log10": np.log10,
    "sqrt": np.sqrt,
    "abs": np.abs,
    "pi": math.pi,
    "e": math.e,
}


def _eval_safe_math_expr(expr: str, x: np.ndarray) -> np.ndarray:
    """Evaluate a pure mathematical expression over ``x`` using a strict AST whitelist."""
    expr_clean = expr.replace("np.", "").replace("^", "**")
    try:
        tree = ast.parse(expr_clean, mode="eval")
    except SyntaxError as e:
        raise KBError("INVALID_INPUT", f"函数表达式语法错误: {e}")

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id == "x":
                return x
            if node.id in _SAFE_MATH_FUNCS:
                return _SAFE_MATH_FUNCS[node.id]
            raise KBError("INVALID_INPUT", f"不允许的标识符: {node.id!r}")
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            val = _eval(node.operand)
            return +val if isinstance(node.op, ast.UAdd) else -val
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
            left, right = _eval(node.left), _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.Pow):
                return left ** right
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_MATH_FUNCS:
            fn = _SAFE_MATH_FUNCS[node.func.id]
            if not callable(fn) or len(node.args) != 1 or node.keywords:
                raise KBError("INVALID_INPUT", f"函数调用参数不合法: {node.func.id}")
            return fn(_eval(node.args[0]))
        raise KBError("INVALID_INPUT", f"不允许的表达式节点: {type(node).__name__}")

    res = _eval(tree)
    arr = np.broadcast_to(np.asarray(res, dtype=np.float64), x.shape).copy()
    if not np.isfinite(arr).any():
        raise KBError("INVALID_INPUT", "函数表达式在定义域内无有限实数值")
    return arr


def sanitize_svg(svg_source: str) -> tuple[ET.Element, list[str]]:
    """Sanitize SVG XML: strip scripts, foreignObject, event handlers, and external URLs (spec 5.5)."""
    if "<!ENTITY" in svg_source.upper() or "<!DOCTYPE" in svg_source.upper():
        raise KBError("INVALID_INPUT", "SVG 禁止包含 DOCTYPE 或外部实体声明")
    try:
        root = ET.fromstring(svg_source)
    except ET.ParseError as e:
        raise KBError("INVALID_INPUT", f"无效的 SVG XML: {e}")

    if not root.tag.lower().endswith("svg"):
        raise KBError("INVALID_INPUT", "根节点必须为 <svg>")

    warnings: list[str] = []
    forbidden_tags = {"script", "foreignobject", "iframe", "object", "embed", "link", "style"}

    def _clean(elem: ET.Element) -> None:
        for child in list(elem):
            local = child.tag.rsplit("}", 1)[-1].lower()
            if local in forbidden_tags:
                elem.remove(child)
                warnings.append(f"已剥离不安全标签 <{local}>")
                continue
            for attr_k in list(child.attrib.keys()):
                ak_low = attr_k.rsplit("}", 1)[-1].lower()
                av = str(child.attrib[attr_k]).strip()
                if ak_low.startswith("on"):
                    del child.attrib[attr_k]
                    warnings.append(f"已剥离事件属性 {ak_low}")
                elif ak_low in ("href", "src") or attr_k.endswith("href"):
                    if av.lower().startswith(("http://", "https://", "javascript:", "data:", "//")):
                        del child.attrib[attr_k]
                        warnings.append(f"已阻断外部或脚本引用 {attr_k}={av[:30]}")
            _clean(child)

    for attr_k in list(root.attrib.keys()):
        ak_low = attr_k.rsplit("}", 1)[-1].lower()
        if ak_low.startswith("on"):
            del root.attrib[attr_k]
            warnings.append(f"已剥离根事件属性 {ak_low}")
    _clean(root)
    return root, warnings


def _render_sanitized_svg_to_png(root: ET.Element) -> bytes:
    w = int(float(re.sub(r"[^\d.]", "", root.attrib.get("width", "480")) or 480))
    h = int(float(re.sub(r"[^\d.]", "", root.attrib.get("height", "320")) or 320))
    w, h = max(120, min(1200, w)), max(80, min(900, h))
    im = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(im)

    for elem in root.iter():
        local = elem.tag.rsplit("}", 1)[-1].lower()
        stroke = elem.attrib.get("stroke", "#1e293b")
        if stroke == "none":
            stroke = None
        fill = elem.attrib.get("fill", "none")
        if fill in ("none", "transparent"):
            fill = None
        sw = max(1, int(float(elem.attrib.get("stroke-width", "2") or 2)))

        if local == "rect":
            x = float(elem.attrib.get("x", 0))
            y = float(elem.attrib.get("y", 0))
            rw = float(elem.attrib.get("width", 60))
            rh = float(elem.attrib.get("height", 40))
            draw.rectangle([x, y, x + rw, y + rh], fill=fill or "#eef2ff", outline=stroke or "#334155", width=sw)
        elif local == "circle":
            cx = float(elem.attrib.get("cx", w / 2))
            cy = float(elem.attrib.get("cy", h / 2))
            r = float(elem.attrib.get("r", 25))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill or "#eef2ff", outline=stroke or "#334155", width=sw)
        elif local == "line":
            x1 = float(elem.attrib.get("x1", 0))
            y1 = float(elem.attrib.get("y1", 0))
            x2 = float(elem.attrib.get("x2", 50))
            y2 = float(elem.attrib.get("y2", 50))
            draw.line([x1, y1, x2, y2], fill=stroke or "#334155", width=sw)
        elif local in ("polygon", "polyline"):
            pts_raw = re.findall(r"-?\d+(?:\.\d+)?", elem.attrib.get("points", ""))
            pts = [(float(pts_raw[i]), float(pts_raw[i + 1])) for i in range(0, len(pts_raw) - 1, 2)]
            if len(pts) >= 2:
                if local == "polygon":
                    draw.polygon(pts, fill=fill, outline=stroke or "#334155")
                else:
                    draw.line(pts, fill=stroke or "#334155", width=sw)
        elif local == "text":
            tx = float(elem.attrib.get("x", 10))
            ty = float(elem.attrib.get("y", 20))
            txt = "".join(elem.itertext()).strip()
            if txt:
                draw.text((tx, max(0.0, ty - 12)), txt, fill="#0f172a")

    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _fig_to_png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def render_spec_to_png(kind: str, spec: dict[str, Any]) -> tuple[bytes, list[str], str | None]:
    """Render structured figure spec into PNG bytes, returning (png_bytes, warnings, sanitized_svg_or_None)."""
    warnings: list[str] = []
    for u in spec.get("uncertain_values") or []:
        warnings.append(f"原图数值待人工核对: {u}")

    if kind == "table":
        headers = spec.get("headers") or []
        rows = spec.get("rows") or []
        if not isinstance(headers, list) or not headers or not isinstance(rows, list) or not rows:
            raise KBError("INVALID_INPUT", "table 规格必须包含非空 headers 与 rows")
        fig_h = max(1.8, 0.45 * (len(rows) + 1.5))
        fig, ax = plt.subplots(figsize=(max(4.5, 1.4 * len(headers)), fig_h))
        ax.axis("off")
        if spec.get("title"):
            ax.set_title(str(spec["title"]), fontsize=11, pad=10, fontweight="bold")
        tbl = ax.table(
            cellText=[[str(c) for c in r] for r in rows],
            colLabels=[str(h) for h in headers],
            loc="center",
            cellLoc="center",
        )
        tbl.auto_set_font_size(False)
        tbl.set_fontsize(9.5)
        tbl.scale(1.0, 1.45)
        for (r_i, _c_i), cell in tbl.get_celld().items():
            if r_i == 0:
                cell.set_facecolor("#e0e7ff")
                cell.set_text_props(weight="bold", color="#1e1b4b")
            else:
                cell.set_facecolor("#ffffff" if r_i % 2 == 1 else "#f8fafc")
            cell.set_edgecolor("#cbd5e1")
        return _fig_to_png(fig), warnings, None

    if kind == "chart":
        ctype = str(spec.get("chart_type") or "bar").lower()
        series = spec.get("series") or []
        x_vals = spec.get("x") or []
        if ctype not in ("bar", "line", "pie", "scatter") or not series:
            raise KBError("INVALID_INPUT", "chart 规格需要有效 chart_type (bar|line|pie|scatter) 与非空 series")
        fig, ax = plt.subplots(figsize=(6.0, 3.8))
        palette = ["#4f46e5", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444"]
        if ctype == "pie":
            vals = [float(v) for v in (series[0].get("values") or [])]
            labels = [str(lbl) for lbl in x_vals] if x_vals else [f"项{i+1}" for i in range(len(vals))]
            ax.pie(vals, labels=labels, autopct="%1.1f%%", colors=palette[: len(vals)])
        elif ctype == "bar":
            n_s = len(series)
            idx = np.arange(max(len(x_vals), len(series[0].get("values") or [])))
            width = 0.75 / max(1, n_s)
            for s_i, s_obj in enumerate(series):
                vals = [float(v) for v in (s_obj.get("values") or [])]
                ax.bar(idx + (s_i - (n_s - 1) / 2) * width, vals, width=width, label=s_obj.get("name", f"S{s_i+1}"), color=palette[s_i % len(palette)])
            if x_vals:
                ax.set_xticks(idx)
                ax.set_xticklabels([str(x) for x in x_vals])
            if n_s > 1:
                ax.legend()
        elif ctype == "line":
            for s_i, s_obj in enumerate(series):
                vals = [float(v) for v in (s_obj.get("values") or [])]
                xv = x_vals if len(x_vals) == len(vals) else list(range(len(vals)))
                ax.plot(xv, vals, marker="o", linewidth=2.0, label=s_obj.get("name", f"S{s_i+1}"), color=palette[s_i % len(palette)])
            if len(series) > 1 or series[0].get("name"):
                ax.legend()
        elif ctype == "scatter":
            for s_i, s_obj in enumerate(series):
                vals = [float(v) for v in (s_obj.get("values") or [])]
                xv = [float(x) for x in x_vals] if len(x_vals) == len(vals) else list(range(len(vals)))
                ax.scatter(xv, vals, label=s_obj.get("name", f"S{s_i+1}"), color=palette[s_i % len(palette)], s=45)
        if spec.get("title"):
            ax.set_title(str(spec["title"]), fontsize=11, fontweight="bold")
        if spec.get("x_label"):
            ax.set_xlabel(str(spec["x_label"]))
        if spec.get("y_label"):
            ax.set_ylabel(str(spec["y_label"]))
        ax.grid(True, linestyle="--", alpha=0.35)
        return _fig_to_png(fig), warnings, None

    if kind == "diagram":
        nodes = spec.get("nodes") or []
        edges = spec.get("edges") or []
        mermaid_src = str(spec.get("mermaid") or "").strip()
        if not nodes and mermaid_src:
            # Parse simple Mermaid edges A[Label] --> B[Label]
            seen_n: dict[str, str] = {}
            parsed_e: list[dict[str, str]] = []
            for ln in mermaid_src.splitlines():
                m = re.search(r"([A-Za-z0-9_]+)(?:\[\"([^\"]+)\"\]|\[([^\]]+)\])?\s*--+>(?:\|([^|]+)\|)?\s*([A-Za-z0-9_]+)(?:\[\"([^\"]+)\"\]|\[([^\]]+)\])?", ln)
                if m:
                    u, ul1, ul2, elbl, v, vl1, vl2 = m.groups()
                    seen_n.setdefault(u, ul1 or ul2 or u)
                    seen_n.setdefault(v, vl1 or vl2 or v)
                    if ul1 or ul2:
                        seen_n[u] = ul1 or ul2
                    if vl1 or vl2:
                        seen_n[v] = vl1 or vl2
                    parsed_e.append({"from": u, "to": v, "label": elbl or ""})
            nodes = [{"id": k, "label": lbl} for k, lbl in seen_n.items()]
            edges = parsed_e
        if not nodes:
            raise KBError("INVALID_INPUT", "diagram 规格需要 nodes 数组或可解析的 mermaid 定义")

        fig, ax = plt.subplots(figsize=(max(5.5, 1.5 * len(nodes)), 2.8))
        ax.axis("off")
        pos: dict[str, tuple[float, float]] = {}
        for idx, n in enumerate(nodes):
            pos[str(n["id"])] = (idx * 2.2, 0.0)
        ax.set_xlim(-1.0, max(2.0, (len(nodes) - 1) * 2.2 + 1.0))
        ax.set_ylim(-1.0, 1.0)

        for n in nodes:
            nid = str(n["id"])
            x, y = pos[nid]
            box = mpatches.FancyBboxPatch(
                (x - 0.75, y - 0.32),
                1.5,
                0.64,
                boxstyle="round,pad=0.08",
                facecolor="#eef2ff",
                edgecolor="#4338ca",
                linewidth=1.6,
            )
            ax.add_patch(box)
            ax.text(x, y, str(n.get("label") or nid), ha="center", va="center", fontsize=9.5, color="#1e1b4b")

        for e in edges:
            u, v = str(e.get("from")), str(e.get("to"))
            if u in pos and v in pos and u != v:
                x1, y1 = pos[u]
                x2, y2 = pos[v]
                dx = 0.78 if x2 > x1 else -0.78
                ax.annotate(
                    "",
                    xy=(x2 - dx, y2),
                    xytext=(x1 + dx, y1),
                    arrowprops={"arrowstyle": "->", "color": "#334155", "lw": 1.6},
                )
                if e.get("label"):
                    ax.text((x1 + x2) / 2, (y1 + y2) / 2 + 0.18, str(e["label"]), ha="center", fontsize=8.5, color="#475569")
        if spec.get("title"):
            ax.set_title(str(spec["title"]), fontsize=11, fontweight="bold")
        return _fig_to_png(fig), warnings, None

    if kind == "formula":
        latex = str(spec.get("latex") or "").strip().strip("$")
        if not latex:
            raise KBError("INVALID_INPUT", "formula 规格需要非空 latex 字段")
        fig = plt.figure(figsize=(4.8, 1.4))
        fig.patch.set_facecolor("white")
        plt.text(0.5, 0.5, f"${latex}$", fontsize=18, ha="center", va="center", color="#0f172a")
        plt.axis("off")
        return _fig_to_png(fig), warnings, None

    if kind == "plot":
        expr = str(spec.get("expression") or "").strip()
        dom = spec.get("domain") or [-5.0, 5.0]
        if not expr or not isinstance(dom, list) or len(dom) != 2 or float(dom[0]) >= float(dom[1]):
            raise KBError("INVALID_INPUT", "plot 规格需要有效 expression 与递增 domain: [xmin, xmax]")
        xs = np.linspace(float(dom[0]), float(dom[1]), 300)
        ys = _eval_safe_math_expr(expr, xs)
        fig, ax = plt.subplots(figsize=(5.6, 3.6))
        ax.plot(xs, ys, color="#4f46e5", linewidth=2.0)
        ax.axhline(0, color="#94a3b8", linewidth=0.8)
        ax.axvline(0, color="#94a3b8", linewidth=0.8)
        ax.grid(True, linestyle="--", alpha=0.35)
        if spec.get("title"):
            ax.set_title(str(spec["title"]), fontsize=11, fontweight="bold")
        return _fig_to_png(fig), warnings, None

    if kind == "svg":
        svg_raw = str(spec.get("svg") or "").strip()
        if not svg_raw:
            raise KBError("INVALID_INPUT", "svg 规格需要非空 svg 字符串")
        clean_root, svg_warns = sanitize_svg(svg_raw)
        warnings.extend(svg_warns)
        sanitized_str = ET.tostring(clean_root, encoding="unicode")
        png_b = _render_sanitized_svg_to_png(clean_root)
        return png_b, warnings, sanitized_str

    raise KBError("INVALID_INPUT", f"不支持的图形规格类型: {kind!r}")


def render_and_save_figure_spec(
    ws: Workspace,
    params: dict[str, Any],
    *,
    slot_router=None,
) -> dict[str, Any]:
    """Validate spec -> render PNG -> persist derived redrawn AssetRecord with review='pending' (spec 5.5)."""
    orig_aid = str(params.get("asset_id") or "").strip()
    kind = str(params.get("kind") or "").strip()
    spec = params.get("spec")
    if not orig_aid or kind not in VALID_SPEC_KINDS or not isinstance(spec, dict):
        raise KBError("INVALID_INPUT", "asset_id、有效 kind 与对象类型 spec 为必填项")

    doc_id = orig_aid.split("#", 1)[0]
    adir = ws.doc_dir(doc_id) / "assets"
    ameta_path = adir / "assets_meta.json"
    ameta_doc = jsonio.read_json(ameta_path)
    if not ameta_doc:
        raise KBError("NOT_FOUND", f"未找到文档 {doc_id} 的资产目录")
    orig_rec = next((a for a in (ameta_doc.get("assets") or []) if a["asset_id"] == orig_aid), None)
    if orig_rec is None:
        raise KBError("NOT_FOUND", f"原图资产 {orig_aid!r} 不存在")

    warnings: list[str] = []
    if kind == "image_model":
        # Phase 4 optional extension: must NOT be used for exact numeric charts/axes (spec 5.5)
        if spec.get("contains_exact_numbers"):
            raise KBError("INVALID_INPUT", "image_model 方法严禁用于含精确数值、坐标或需逐字准确标注的图表（请改用 code 方法）")
        if slot_router is None:
            from knowledge_forge.slots import SlotRouter

            slot_router = SlotRouter(ws)
        prompt = str(spec.get("prompt") or orig_rec.get("caption_text") or "概念教学示意图").strip()
        png_bytes = slot_router.generate_redrawn_image(prompt)
        method = "image_model"
        spec_rel_path = None
    else:
        png_bytes, render_warns, sanitized_svg = render_spec_to_png(kind, spec)
        warnings.extend(render_warns)
        if sanitized_svg is not None:
            spec = {**spec, "svg": sanitized_svg}
        method = "code"

    redrawn_id = compute_asset_id(doc_id, png_bytes)
    short_hex = redrawn_id.split("#", 1)[1]
    fname = f"{short_hex}.png"
    preview_rel = f".kb/sources/{doc_id}/assets/{fname}"
    (adir / "figure_specs").mkdir(parents=True, exist_ok=True)
    jsonio.atomic_write_bytes(adir / fname, png_bytes)

    if method == "code":
        spec_rel = f".kb/sources/{doc_id}/assets/figure_specs/{short_hex}.json"
        jsonio.write_json(
            adir / "figure_specs" / f"{short_hex}.json",
            {"schema_version": SCHEMA_VERSION, "derived_from": orig_aid, "kind": kind, "spec": spec},
        )
        spec_rel_path = spec_rel

    new_rec: dict[str, Any] = {
        "asset_id": redrawn_id,
        "doc_id": doc_id,
        "kind": orig_rec.get("kind", "figure"),
        "file_rel_path": preview_rel,
        "caption_text": orig_rec.get("caption_text", ""),
        "context_excerpt": orig_rec.get("context_excerpt", ""),
        "usable_for": list(orig_rec.get("usable_for") or ["exam_stem", "slide_visual", "lesson_handout"]),
        "origin": "redrawn",
        "derived_from": orig_aid,
        "redraw": {
            "method": method,
            **({"spec_rel_path": spec_rel_path} if spec_rel_path else {}),
            "review": "pending",  # Spec 5.5: ALWAYS pending until user approves side-by-side in View 1!
        },
    }
    if orig_rec.get("page_no") is not None:
        new_rec["page_no"] = orig_rec["page_no"]

    with ws.lock:
        cur_doc = jsonio.read_json(ameta_path) or {"schema_version": SCHEMA_VERSION, "assets": []}
        assets_list = [a for a in (cur_doc.get("assets") or []) if a["asset_id"] != redrawn_id]
        assets_list.append(new_rec)
        cur_doc["assets"] = assets_list
        jsonio.write_json(ameta_path, cur_doc)

    return {
        "redrawn_asset_id": redrawn_id,
        "preview_rel_path": preview_rel,
        "review": "pending",
        "warnings": warnings,
    }
