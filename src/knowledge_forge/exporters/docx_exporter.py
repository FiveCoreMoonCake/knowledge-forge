"""Illustrated .docx compiler for ExamDraft with figure policy & provenance appendix (spec 5.4, 5.5)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import docx
from docx.shared import Inches

from knowledge_forge.core import jsonio
from knowledge_forge.exporters.exam_exporter import DIFF_LABELS, TYPE_LABELS, _export_answer, _provenance_tuple
from knowledge_forge.workspace import Workspace


def write_exam_docx(
    ws: Workspace,
    out_path: Path,
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    *,
    project_title: str,
    artifact_id: str,
    figure_report: dict[str, Any],
) -> None:
    doc = docx.Document()
    doc.add_heading(f"{project_title} — 考卷与解析（{artifact_id}）", level=0)

    if figure_report.get("embedded_original", 0) > 0 or figure_report.get("policy") == "original":
        notice = doc.add_paragraph("声明：仅供个人学习 / 内部教学使用。")
        notice.runs[0].bold = True

    for idx, (it, eff_stem, img_paths) in enumerate(resolved_rows, start=1):
        tlabel = TYPE_LABELS.get(it["type"], it["type"])
        dlabel = DIFF_LABELS.get(it.get("difficulty", "medium"), "中等")
        p_stem = doc.add_paragraph()
        r_head = p_stem.add_run(f"{idx}. 【{tlabel} · {dlabel}】 ")
        r_head.bold = True
        p_stem.add_run(eff_stem)

        for img_p in img_paths:
            if img_p.exists():
                doc.add_picture(str(img_p), width=Inches(3.6))

        for opt in it.get("options") or []:
            doc.add_paragraph(f"{opt['key']}. {opt['text']}")

    doc.add_page_break()
    doc.add_heading("参考答案与解析", level=1)
    for idx, (it, _eff_stem, _imgs) in enumerate(resolved_rows, start=1):
        ans_p = doc.add_paragraph()
        ans_p.add_run(f"{idx}. 答案：{_export_answer(it)}").bold = True
        if it.get("explanation"):
            ans_p.add_run(f"\n解析：{it['explanation']}")

    doc.add_heading("溯源附录", level=1)
    tbl = doc.add_table(rows=1, cols=5)
    hdr_cells = tbl.rows[0].cells
    for col_i, htxt in enumerate(["题号", "item_id", "来源文档", "页码", "逐字引文"]):
        hdr_cells[col_i].text = htxt
    for idx, (it, _, _) in enumerate(resolved_rows, start=1):
        docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
        row_cells = tbl.add_row().cells
        row_cells[0].text = str(idx)
        row_cells[1].text = it["item_id"]
        row_cells[2].text = docs_s
        row_cells[3].text = pages_s
        row_cells[4].text = quotes_s

    mem = io.BytesIO()
    doc.save(mem)
    jsonio.atomic_write_bytes(out_path, mem.getvalue())
