"""Exam artifact compilers: .xlsx (Exameow v1.7.8 compatible, spec 5.6), .csv, .md (and .docx hook)."""

from __future__ import annotations

import csv
import io
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from PIL import Image

from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.linter.atoms_linter import validate_source_refs
from knowledge_forge.workspace import Workspace

HEADERS_15 = [
    "题干",
    "题型",
    "选项A",
    "选项B",
    "选项C",
    "选项D",
    "选项E",
    "选项F",
    "选项G",
    "选项H",
    "正确答案",
    "解析",
    "学科",
    "章节",
    "难度",
]
HEADERS_MEDIA_9 = [
    "题干图",
    "选项A图",
    "选项B图",
    "选项C图",
    "选项D图",
    "选项E图",
    "选项F图",
    "选项G图",
    "选项H图",
]
TYPE_LABELS = {
    "single_choice": "单选题",
    "multiple_choice": "多选题",
    "true_false": "判断题",
    "fill_blank": "填空题",
    "short_answer": "简答题",
}
DIFF_LABELS = {
    "easy": "简单",
    "medium": "中等",
    "hard": "困难",
}

EMU_PER_PX = 9525
DISPLAY_MAX_PX = 160
IMAGE_GAP_PX = 8
MAX_IMAGE_PX = 1600
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _root_chapter_map(tree: dict | None) -> dict[str, str]:
    """Map every node_id in the tree to its level-1 root TopicNode title (spec 5.6 col N)."""
    mapping: dict[str, str] = {}
    if not tree:
        return mapping

    def walk(nodes: list[dict], root_title: str) -> None:
        for n in nodes:
            rtitle = root_title or n.get("title", "")
            mapping[n["node_id"]] = rtitle
            walk(n.get("children") or [], rtitle)

    for root in tree.get("root_nodes") or []:
        rt = root.get("title", "")
        mapping[root["node_id"]] = rt
        walk(root.get("children") or [], rt)
    return mapping


def _export_answer(item: dict[str, Any]) -> str:
    itype = item["type"]
    ans = str(item.get("answer") or "")
    if itype == "true_false":
        return "√" if ans == "True" else "×"
    if itype in ("single_choice", "multiple_choice"):
        return "".join(sorted(set(ch for ch in ans.upper() if "A" <= ch <= "H")))
    return ans


def _prepare_image_bytes(path: Path) -> tuple[bytes, str, int, int]:
    """Ensure PNG or JPEG, <= 1600px on long side, <= 8 MiB (spec 5.6)."""
    with Image.open(path) as im:
        fmt = (im.format or "PNG").upper()
        w, h = im.size
        if max(w, h) > MAX_IMAGE_PX:
            scale = MAX_IMAGE_PX / float(max(w, h))
            w = max(1, round(w * scale))
            h = max(1, round(h * scale))
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if fmt in ("JPEG", "JPG"):
            rgb = im.convert("RGB")
            rgb.save(buf, format="JPEG", quality=88)
            ext = "jpeg"
        else:
            im.save(buf, format="PNG")
            ext = "png"
            if buf.tell() > MAX_IMAGE_BYTES:
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="JPEG", quality=82)
                ext = "jpeg"
        data = buf.getvalue()
        return data, ext, w, h


def resolve_items_for_figure_policy(
    ws: Workspace,
    items: list[dict[str, Any]],
    policy: str,
    redraw_fallback: str = "omit",
    asset_overrides: dict[str, str] | None = None,
) -> tuple[list[tuple[dict[str, Any], str, list[Path]]], dict[str, Any]]:
    """Resolve per-item stem & image paths under ``original`` / ``omit`` / ``redraw`` (spec 5.5).

    Returns ``(resolved_rows, figure_report)``, where each entry of ``resolved_rows`` is
    ``(item, effective_stem, image_paths)``.
    """
    all_assets = ws.all_assets()
    # Map original asset_id -> approved redrawn asset record (latest approved)
    approved_redrawn: dict[str, dict[str, Any]] = {}
    for a in all_assets.values():
        if a.get("origin") == "redrawn" and a.get("derived_from"):
            rd = a.get("redraw") or {}
            if rd.get("review") == "approved" and not a.get("excluded_by_user"):
                approved_redrawn[a["derived_from"]] = a

    embedded_original = 0
    redrawn_count = 0
    replaced_by_text = 0
    items_dropped: list[str] = []
    resolved: list[tuple[dict[str, Any], str, list[Path]]] = []

    for it in items:
        is_exam = "stem" in it
        base_text = str(it.get("stem") or it.get("title") or it.get("narration") or it.get("text") or "")
        aids = [a for a in (it.get("asset_ids") or []) if a]
        if not aids:
            resolved.append((it, base_text, []))
            continue

        # Determine effective policy per item/asset
        eff_policy = policy
        if asset_overrides:
            # If all assets on item share an override, apply it
            ovs = {asset_overrides.get(a, policy) for a in aids}
            if len(ovs) == 1:
                eff_policy = next(iter(ovs))

        def _handle_omit_for_item() -> None:
            nonlocal replaced_by_text
            if is_exam:
                alt = str(it.get("stem_without_assets") or "").strip()
                if alt:
                    replaced_by_text += 1
                    resolved.append((it, alt, []))
                else:
                    items_dropped.append(it["item_id"])
            else:
                # Narrative / Courseware items: pure figure slide without bullets cannot stand without its figure
                if it.get("layout") == "figure" and not (it.get("bullets") or []):
                    items_dropped.append(it["item_id"])
                elif it.get("page_type") == "figure_spotlight" and not (it.get("bullets") or []):
                    items_dropped.append(it["item_id"])
                else:
                    replaced_by_text += 1
                    resolved.append((it, base_text, []))

        if eff_policy == "omit":
            _handle_omit_for_item()
            continue

        if eff_policy == "original":
            paths: list[Path] = []
            for aid in aids:
                meta = all_assets.get(aid)
                if not meta or meta.get("excluded_by_user"):
                    raise KBError("LINT_REJECTED", f"条目 {it['item_id']} 引用的资产 {aid} 不存在或已被排除")
                p = ws.root / meta["file_rel_path"]
                if not p.exists():
                    raise KBError("NOT_FOUND", f"资产文件不存在: {meta['file_rel_path']}")
                paths.append(p)
                embedded_original += 1
            resolved.append((it, base_text, paths))
            continue

        if eff_policy == "redraw":
            paths = []
            need_fallback = False
            item_orig = 0
            item_redrawn = 0
            for aid in aids:
                ov = (asset_overrides or {}).get(aid)
                if ov == "original":
                    meta = all_assets.get(aid)
                    if meta and (ws.root / meta["file_rel_path"]).exists():
                        paths.append(ws.root / meta["file_rel_path"])
                        item_orig += 1
                        continue
                rd_meta = approved_redrawn.get(aid)
                if rd_meta is not None:
                    p = ws.root / rd_meta["file_rel_path"]
                    if p.exists():
                        paths.append(p)
                        item_redrawn += 1
                        continue
                need_fallback = True
                break

            if not need_fallback:
                embedded_original += item_orig
                redrawn_count += item_redrawn
                resolved.append((it, base_text, paths))
            elif redraw_fallback == "original":
                paths = []
                for aid in aids:
                    rd_meta = approved_redrawn.get(aid)
                    if rd_meta and (ws.root / rd_meta["file_rel_path"]).exists():
                        paths.append(ws.root / rd_meta["file_rel_path"])
                        redrawn_count += 1
                    else:
                        meta = all_assets.get(aid)
                        if not meta or not (ws.root / meta["file_rel_path"]).exists():
                            raise KBError("NOT_FOUND", f"原图资产不存在: {aid}")
                        paths.append(ws.root / meta["file_rel_path"])
                        embedded_original += 1
                resolved.append((it, base_text, paths))
            else:
                _handle_omit_for_item()
            continue

        raise KBError("INVALID_INPUT", f"未知的 figure_policy: {eff_policy!r}")

    report = {
        "policy": policy,
        "embedded_original": embedded_original,
        "redrawn": redrawn_count,
        "replaced_by_text": replaced_by_text,
        "items_dropped": items_dropped,
    }
    return resolved, report


def verify_items_provenance_fresh(ws: Workspace, items: list[dict[str, Any]]) -> None:
    """Hard check before export: zero missing or retired chunk_ids allowed (spec 9.2)."""
    all_findings: list[dict[str, Any]] = []
    for it in items:
        # Structural narrative/courseware slides, CTAs, and quiz checkpoints may legitimately omit own source_refs
        is_structural = bool(
            it.get("layout") in {"cover", "agenda", "section", "closing"}
            or it.get("page_type") in {"cover", "agenda", "section", "closing", "quiz_checkpoint"}
            or it.get("role") == "cta"
        )
        if is_structural and not it.get("source_refs"):
            continue
        fs = validate_source_refs(ws, it.get("source_refs"), require_quotes=True, item_id=it["item_id"])
        all_findings.extend(fs)
    if all_findings:
        raise KBError(
            "LINT_REJECTED",
            "导出前溯源复检失败：存在缺失或已退役的原文切片引用",
            data={"findings": all_findings},
        )


def _col_letter(idx: int) -> str:
    n = idx
    chars: list[str] = []
    while True:
        chars.append(chr(65 + (n % 26)))
        if n < 26:
            break
        n = n // 26 - 1
    return "".join(reversed(chars))


def _xml_attr(s: str) -> str:
    return _xml_escape(s, {'"': "&quot;", "'": "&apos;"})


def _provenance_tuple(ws: Workspace, item: dict[str, Any]) -> tuple[str, str, str]:
    docs: list[str] = []
    pages: list[str] = []
    quotes: list[str] = []
    for ref in item.get("source_refs") or []:
        dtitle = ref.get("doc_title") or ws.doc_title(ref.get("doc_id", ""))
        if dtitle and dtitle not in docs:
            docs.append(dtitle)
        for cid in ref.get("chunk_ids") or []:
            ch = ws.get_chunk(cid)
            if ch and ch.get("page_range"):
                pr = ch["page_range"]
                pstr = f"p.{pr[0]}" if pr[0] == pr[1] else f"p.{pr[0]}-{pr[1]}"
                if pstr not in pages:
                    pages.append(pstr)
        for q in ref.get("quotes") or []:
            qt = str(q.get("text") or "").strip()
            if qt:
                quotes.append(qt)
    return "；".join(docs), "、".join(pages) or "-", " | ".join(quotes)


def write_exam_xlsx(
    ws: Workspace,
    out_path: Path,
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    *,
    project_title: str,
    chapter_map: dict[str, str],
    figure_report: dict[str, Any],
) -> None:
    """Write standard OOXML .xlsx with Sheet1 + 溯源, all string cells, and P-column oneCellAnchor."""
    has_any_image = any(bool(imgs) for _, _, imgs in resolved_rows)
    headers = HEADERS_15 + (HEADERS_MEDIA_9 if has_any_image else [])
    col_count = len(headers)

    sst: list[str] = []
    sst_idx: dict[str, int] = {}

    def s_id(val: str) -> int:
        s = str(val)
        existing = sst_idx.get(s)
        if existing is not None:
            return existing
        idx = len(sst)
        sst.append(s)
        sst_idx[s] = idx
        return idx

    def build_sheet_xml(rows_data: list[tuple[list[tuple[int, str]], int]], max_cols: int, with_drawing: bool) -> str:
        cols_xml = (
            '<cols><col min="16" max="24" width="28" customWidth="1"/></cols>'
            if with_drawing
            else ""
        )
        row_xml_parts: list[str] = []
        for r_idx_1, (cells, height_pt) in enumerate(rows_data, start=1):
            c_xml = "".join(
                f'<c r="{_col_letter(c_idx)}{r_idx_1}" t="s"><v>{s_id(val)}</v></c>'
                for c_idx, val in cells
            )
            ht_attr = f' ht="{height_pt}" customHeight="1"' if height_pt > 0 else ""
            row_xml_parts.append(f'<row r="{r_idx_1}" spans="1:{max_cols}"{ht_attr}>{c_xml}</row>')
        dim_end = f"{_col_letter(max(0, max_cols - 1))}{max(1, len(rows_data))}"
        drawing_tag = '<drawing r:id="rId1"/>' if with_drawing else ""
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<dimension ref="A1:{dim_end}"/>'
            f"{cols_xml}"
            f"<sheetData>{''.join(row_xml_parts)}</sheetData>"
            f"{drawing_tag}"
            "</worksheet>"
        )

    sheet1_rows: list[tuple[list[tuple[int, str]], int]] = [
        ([(i, h) for i, h in enumerate(headers)], 0)
    ]
    prov_rows: list[tuple[list[tuple[int, str]], int]] = [
        ([(0, "题号"), (1, "item_id"), (2, "来源文档"), (3, "页码"), (4, "逐字引文")], 0)
    ]

    media_parts: list[tuple[str, bytes]] = []
    media_cache: dict[str, tuple[str, int, int]] = {}  # path -> (relId, cx, cy)
    anchors_xml: list[str] = []

    for q_idx, (it, eff_stem, img_paths) in enumerate(resolved_rows, start=1):
        sheet_row_zero = q_idx  # header is 0, first question is 1
        opts = it.get("options") or []
        cells: list[tuple[int, str]] = [
            (0, eff_stem),
            (1, TYPE_LABELS.get(it["type"], "简答题")),
        ]
        for oi in range(8):
            otext = opts[oi]["text"] if oi < len(opts) else ""
            cells.append((2 + oi, otext))
        nids = it.get("node_ids") or []
        chap = chapter_map.get(nids[0], "") if nids else ""
        cells.extend(
            [
                (10, _export_answer(it)),
                (11, str(it.get("explanation") or "")),
                (12, project_title),
                (13, chap),
                (14, DIFF_LABELS.get(it.get("difficulty", "medium"), "中等")),
            ]
        )
        if has_any_image:
            # Ensure columns P..X exist as empty string cells so row width is uniform
            for mc in range(15, 24):
                cells.append((mc, ""))

        row_height_pt = 0
        offset_y = 0
        for img_path in img_paths:
            key = str(img_path.resolve())
            if key in media_cache:
                rel_id, cx, cy = media_cache[key]
            else:
                img_bytes, ext, w, h = _prepare_image_bytes(img_path)
                scale = min(1.0, DISPLAY_MAX_PX / float(max(w, h, 1)))
                cx = max(1, round(w * scale)) * EMU_PER_PX
                cy = max(1, round(h * scale)) * EMU_PER_PX
                m_idx = len(media_parts) + 1
                media_parts.append((f"xl/media/image{m_idx}.{ext}", img_bytes))
                rel_id = f"rId{m_idx}"
                media_cache[key] = (rel_id, cx, cy)
            pic_id = len(anchors_xml) + 2
            anchors_xml.append(
                f'<xdr:oneCellAnchor editAs="oneCell">'
                f"<xdr:from><xdr:col>15</xdr:col><xdr:colOff>0</xdr:colOff>"
                f"<xdr:row>{sheet_row_zero}</xdr:row><xdr:rowOff>{offset_y}</xdr:rowOff></xdr:from>"
                f'<xdr:ext cx="{cx}" cy="{cy}"/>'
                f"<xdr:pic>"
                f'<xdr:nvPicPr><xdr:cNvPr id="{pic_id}" name="Picture {pic_id}"/><xdr:cNvPicPr/></xdr:nvPicPr>'
                f'<xdr:blipFill><a:blip r:embed="{rel_id}"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
                f'<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
                f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr>'
                f"</xdr:pic>"
                f"<xdr:clientData/>"
                f"</xdr:oneCellAnchor>"
            )
            offset_y += cy + IMAGE_GAP_PX * EMU_PER_PX
            row_height_pt = max(row_height_pt, min(409, int((offset_y / EMU_PER_PX) * 0.75) + 4))

        sheet1_rows.append((cells, row_height_pt))
        docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
        prov_rows.append(
            (
                [
                    (0, str(q_idx)),
                    (1, it["item_id"]),
                    (2, docs_s),
                    (3, pages_s),
                    (4, quotes_s),
                ],
                0,
            )
        )

    # Footer declaration at the end of 溯源 sheet (spec 5.5 & 5.6)
    policy_str = figure_report.get("policy", "original")
    if figure_report.get("embedded_original", 0) > 0 or policy_str == "original":
        prov_rows.append(([(0, "声明"), (1, "仅供个人学习 / 内部教学使用"), (2, f"图表策略: {policy_str}")], 0))
    else:
        prov_rows.append(([(0, "图表策略"), (1, policy_str)], 0))

    with_drawing = len(anchors_xml) > 0
    sheet1_xml = build_sheet_xml(sheet1_rows, col_count, with_drawing=with_drawing)
    sheet2_xml = build_sheet_xml(prov_rows, 5, with_drawing=False)

    sst_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(sst)}" uniqueCount="{len(sst)}">'
        + "".join(f'<si><t xml:space="preserve">{_xml_escape(s)}</t></si>' for s in sst)
        + "</sst>"
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="1"><xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>'
        "</styleSheet>"
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="Sheet1" sheetId="1" r:id="rId1"/>'
        '<sheet name="溯源" sheetId="2" r:id="rId2"/>'
        "</sheets>"
        "</workbook>"
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )

    drawing_override = (
        '<Override PartName="/xl/drawings/drawing1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
        if with_drawing
        else ""
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f"{drawing_override}"
        "</Types>"
    )

    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet2.xml", sheet2_xml.encode("utf-8"))
        zf.writestr("xl/sharedStrings.xml", sst_xml.encode("utf-8"))
        zf.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        if with_drawing:
            sheet_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/drawing1.xml"/>'
                "</Relationships>"
            )
            drawing_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                + "".join(anchors_xml)
                + "</xdr:wsDr>"
            )
            drawing_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                + "".join(
                    f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                    f'Target="../media/{Path(mname).name}"/>'
                    for idx, (mname, _) in enumerate(media_parts, start=1)
                )
                + "</Relationships>"
            )
            zf.writestr("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels.encode("utf-8"))
            zf.writestr("xl/drawings/drawing1.xml", drawing_xml.encode("utf-8"))
            zf.writestr("xl/drawings/_rels/drawing1.xml.rels", drawing_rels.encode("utf-8"))
            for mname, mbytes in media_parts:
                zf.writestr(mname, mbytes)

    jsonio.atomic_write_bytes(out_path, mem.getvalue())


def write_exam_csv(
    out_path: Path,
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    *,
    project_title: str,
    chapter_map: dict[str, str],
) -> None:
    """Write UTF-8 (no BOM) CSV with columns A~O (spec 5.6)."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    writer.writerow(HEADERS_15)
    for it, eff_stem, _imgs in resolved_rows:
        opts = it.get("options") or []
        nids = it.get("node_ids") or []
        chap = chapter_map.get(nids[0], "") if nids else ""
        row = [
            eff_stem,
            TYPE_LABELS.get(it["type"], "简答题"),
            *[opts[oi]["text"] if oi < len(opts) else "" for oi in range(8)],
            _export_answer(it),
            str(it.get("explanation") or ""),
            project_title,
            chap,
            DIFF_LABELS.get(it.get("difficulty", "medium"), "中等"),
        ]
        writer.writerow(row)
    jsonio.atomic_write_bytes(out_path, buf.getvalue().encode("utf-8"))


def write_exam_markdown(
    ws: Workspace,
    out_path: Path,
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    *,
    project_title: str,
    artifact_id: str,
    figure_report: dict[str, Any],
) -> None:
    lines: list[str] = [f"# {project_title} — 题库（{artifact_id}）", ""]
    if figure_report.get("embedded_original", 0) > 0:
        lines.extend(["> 声明：仅供个人学习 / 内部教学使用。", ""])

    for idx, (it, eff_stem, imgs) in enumerate(resolved_rows, start=1):
        tlabel = TYPE_LABELS.get(it["type"], it["type"])
        dlabel = DIFF_LABELS.get(it.get("difficulty", "medium"), "中等")
        lines.append(f"## {idx}. 【{tlabel} · {dlabel}】")
        lines.append("")
        lines.append(eff_stem)
        lines.append("")
        for p in imgs:
            rel = ws.rel(p)
            lines.append(f"![配图]({rel})")
            lines.append("")
        for opt in it.get("options") or []:
            lines.append(f"- **{opt['key']}**. {opt['text']}")
        if it.get("options"):
            lines.append("")
        lines.append(f"**正确答案**：`{_export_answer(it)}`")
        if it.get("explanation"):
            lines.append(f"**解析**：{it['explanation']}")
        lines.append("")

    lines.extend(["---", "", "## 溯源附录", "", "| 题号 | item_id | 来源文档 | 页码 | 逐字引文 |", "| --- | --- | --- | --- | --- |"])
    for idx, (it, _, _) in enumerate(resolved_rows, start=1):
        docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
        q_cell = quotes_s.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {idx} | `{it['item_id']}` | {docs_s} | {pages_s} | {q_cell} |")
    lines.append("")
    jsonio.atomic_write_text(out_path, "\n".join(lines))
