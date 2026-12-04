"""Phase 1 deterministic checks: incremental ingestion & chunk retirement, PPTX/XLSX/EPUB/Image/Scanned PDF,
caption-first figure grounding, cross-chunk table headers, and ONNX vector hybrid search + reindex."""

from __future__ import annotations

import io
import os
import time
import zipfile
from pathlib import Path

import openpyxl
import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches

from knowledge_forge.engine import KBEngine
from knowledge_forge.models_runtime import OnnxEmbedder, PaddleOnnxOcr, Seq2SeqOnnxFormula
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p1


def _load_cached_runners():
    ocr_base = Path(".cache/d2_models/snowfluke__ppu-paddle-ocr-models")
    ocr = PaddleOnnxOcr(
        ocr_base,
        {
            "det": "detection/PP-OCRv5_mobile_det_infer.onnx",
            "rec": "recognition/PP-OCRv5_mobile_rec_infer.onnx",
            "dict": "recognition/ppocrv5_dict.txt",
        },
        tier="lite_cpu",
        model_id="pp-ocrv5-mobile",
    )
    mfr_base = Path(".cache/d2_models/breezedeus__pix2text-mfr-1.5")
    formula = Seq2SeqOnnxFormula(
        mfr_base,
        {
            "encoder": "encoder_model.onnx",
            "decoder": "decoder_model.onnx",
            "tokenizer": "tokenizer.json",
            "config": "config.json",
            "preprocessor": "preprocessor_config.json",
        },
        tier="lite_cpu",
        model_id="pix2text-mfr-1.5",
    )
    emb_base = Path(".cache/d2_models/Xenova__bge-small-zh-v1.5")
    embed = OnnxEmbedder(
        emb_base,
        {"model": "onnx/model.onnx", "tokenizer": "tokenizer.json"},
        tier="lite_cpu",
        model_id="bge-small-zh-v1.5",
        dim=512,
    )
    return ocr, formula, embed


def test_incremental_ingestion_unchanged_chunk_ids_kept_and_deleted_retired(engine: KBEngine, project_dir: Path):
    doc_path = project_dir / "raw_materials" / "evolving_notes.md"
    sec1 = "# 第1章 事务隔离级别\n\n读已提交（Read Committed）保证事务只能读取其他事务已经提交的数据修改，避免脏读。"
    sec2 = "# 第2章 多版本并发控制\n\nMVCC 通过保存数据行的历史版本链与一致性读视图（Read View）实现非阻塞快照读。"
    sec3 = "# 第3章 间隙锁机制\n\n可重复读隔离级别下使用 Next-Key Lock 锁定索引记录及其前开后闭区间以防止幻读。"
    sec4 = "# 第4章 旧版废弃附录\n\n本附录记录早期单线程存储引擎的配置项，后续版本将移除。"

    doc_path.write_text("\n\n".join([sec1, sec2, sec3, sec4]), encoding="utf-8")
    assert engine.dispatch("kb_init", {"title": "Incremental Test"})["ok"]
    r1 = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/evolving_notes.md"}]})
    assert r1["ok"]
    doc_id = r1["data"]["documents"][0]["doc_id"]

    chunks_v1 = {tuple(c["heading_path"]): c["chunk_id"] for c in engine.ws.chunks(doc_id)}
    assert len(chunks_v1) == 4
    cid_s1 = chunks_v1[("第1章 事务隔离级别",)]
    cid_s2 = chunks_v1[("第2章 多版本并发控制",)]
    cid_s3_old = chunks_v1[("第3章 间隙锁机制",)]
    cid_s4_deleted = chunks_v1[("第4章 旧版废弃附录",)]

    # Modify file: keep sec1 & sec2 untouched, edit sec3, delete sec4, add sec5
    sec3_modified = "# 第3章 间隙锁机制\n\n唯一索引等值查询命中存在记录时，Next-Key Lock 会退化为行级记录锁（Record Lock）。"
    sec5_added = "# 第5章 死锁检测与等待图\n\n存储引擎后台维护事务等待图（Wait-for Graph），发现环路时主动回滚持有最少排他锁的事务。"
    doc_path.write_text("\n\n".join([sec1, sec2, sec3_modified, sec5_added]), encoding="utf-8")

    r2 = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/evolving_notes.md"}]})
    assert r2["ok"]
    assert r2["data"]["documents"][0]["doc_id"] == doc_id
    assert r2["data"]["documents"][0]["cache_hit"] is False

    chunks_v2 = {tuple(c["heading_path"]): c["chunk_id"] for c in engine.ws.chunks(doc_id)}
    # 1. Unchanged sections MUST keep 100% identical chunk_ids!
    assert chunks_v2[("第1章 事务隔离级别",)] == cid_s1
    assert chunks_v2[("第2章 多版本并发控制",)] == cid_s2
    # 2. Modified section gets a new chunk_id
    assert chunks_v2[("第3章 间隙锁机制",)] != cid_s3_old
    assert ("第4章 旧版废弃附录",) not in chunks_v2
    assert ("第5章 死锁检测与等待图",) in chunks_v2

    # 3. Vanished chunk_ids MUST be recorded in manifest.json.retired_chunk_ids!
    retired = engine.ws.retired_chunk_ids(doc_id)
    assert cid_s3_old in retired
    assert cid_s4_deleted in retired
    assert cid_s1 not in retired and cid_s2 not in retired

    # 4. Linter MUST flag any atom referencing a retired chunk_id with SOURCE_REF_STALE
    from knowledge_forge.linter.atoms_linter import lint_atoms_batch

    _, findings = lint_atoms_batch(
        engine.ws,
        [
            {
                "type": "concept_rule",
                "title": "旧版配置",
                "content": "早期单线程配置",
                "source_refs": [
                    {
                        "doc_id": doc_id,
                        "doc_title": "evolving_notes.md",
                        "chunk_ids": [cid_s4_deleted],
                        "quotes": [{"chunk_id": cid_s4_deleted, "text": "早期单线程"}],
                    }
                ],
            }
        ],
    )
    assert any(f["code"] == "SOURCE_REF_STALE" for f in findings)


def _make_diagram_png(text: str = "Window State Diagram") -> bytes:
    im = Image.new("RGB", (360, 180), (242, 246, 252))
    d = ImageDraw.Draw(im)
    d.rectangle([20, 30, 150, 120], outline=(30, 80, 180), width=3)
    d.rectangle([200, 30, 330, 120], outline=(180, 70, 30), width=3)
    d.line([150, 75, 200, 75], fill=(20, 20, 20), width=3)
    d.text((35, 65), text, fill=(10, 10, 10))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _build_pptx_fixture(path: Path, img_bytes: bytes) -> None:
    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "第1讲 拥塞窗口控制"
    s1.placeholders[1].text = "慢启动阶段指数增长\n图 1-1 拥塞窗口随 RTT 变化示意图"
    img_stream = io.BytesIO(img_bytes)
    s1.shapes.add_picture(img_stream, Inches(1.5), Inches(3.2), width=Inches(3.0))
    notes = s1.notes_slide.notes_text_frame
    notes.text = "讲师提示：强调 ssthresh 减半的触发条件。"
    prs.save(str(path))


def _build_large_xlsx_fixture(path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "指标对照表"
    ws.append(["协议名称", "连接特性", "首包延迟", "典型应用说明"])
    for i in range(1, 65):
        ws.append([f"协议变体_{i}", "面向连接可靠字节流", f"{i} RTT", f"适用于高可靠数据同步场景编号 {i}，支持流量整形与拥塞窗口平滑控制。"])
    wb.save(str(path))


def _build_epub_fixture(path: Path, img_bytes: bytes) -> None:
    container_xml = (
        '<?xml version="1.0"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles><rootfile full-path=\"OEBPS/content.opf\" media-type=\"application/oebps-package+xml\"/></rootfiles>"
        "</container>"
    )
    opf_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">'
        "<metadata/>"
        "<manifest>"
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="fig1" href="images/fig2_1.png" media-type="image/png"/>'
        "</manifest>"
        '<spine><itemref idref="ch1"/></spine>'
        "</package>"
    )
    ch1_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<html xmlns=\"http://www.w3.org/1999/xhtml\"><body>"
        "<h1>第1章 流量整形算法</h1>"
        "<h2>1.1 令牌桶与漏桶</h2>"
        "<p>如图 2-1 所示，令牌桶以恒定速率放入令牌，允许短时突发流量通过；漏桶则强制恒定速率流出。</p>"
        "<figure><img src=\"images/fig2_1.png\" alt=\"令牌桶\"/><figcaption>图 2-1 令牌桶突发流量放行机制</figcaption></figure>"
        "</body></html>"
    )
    with zipfile.ZipFile(str(path), "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", opf_xml)
        zf.writestr("OEBPS/ch1.xhtml", ch1_xhtml)
        zf.writestr("OEBPS/images/fig2_1.png", img_bytes)


def _build_mixed_pdf_fixture(path: Path, img_bytes: bytes) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 60), "第1章 滑动窗口协议", fontname="china-s", fontsize=18)
    page.insert_textbox(
        fitz.Rect(50, 90, 540, 160),
        "如图 3-1 所示，发送窗口在收到累计确认后向右平移，从而实现连续流水线发送。",
        fontname="china-s",
        fontsize=11,
    )
    page.insert_image(fitz.Rect(100, 175, 420, 325), stream=img_bytes)
    page.insert_text((120, 348), "图 3-1 滑动窗口平移与确认边界示意", fontname="china-s", fontsize=10)
    doc.save(str(path))
    doc.close()


def _build_10page_scanned_pdf_and_image(pdf_path: Path, img_path: Path) -> None:
    font_candidates = [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc"]
    fpath = next((p for p in font_candidates if os.path.exists(p)), None)
    f_h = ImageFont.truetype(fpath, 26) if fpath else ImageFont.load_default()
    f_b = ImageFont.truetype(fpath, 20) if fpath else ImageFont.load_default()

    doc = fitz.open()
    first_png: bytes = b""
    for pno in range(1, 11):
        im = Image.new("RGB", (1000, 420), (255, 255, 255))
        d = ImageDraw.Draw(im)
        d.text((40, 40), f"第{pno}节 分布式共识与日志复制扫描讲义", fill=(10, 10, 10), font=f_h)
        d.text((40, 120), f"Raft 领导者选举依靠随机超时机制避免选票瓜分 Term={pno}", fill=(20, 20, 20), font=f_b)
        d.text((40, 190), "多数派节点持久化日志条目后才允许提交状态机指令", fill=(20, 20, 20), font=f_b)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_b = buf.getvalue()
        if pno == 1:
            first_png = png_b
        page = doc.new_page(width=595, height=320)
        page.insert_image(fitz.Rect(20, 20, 575, 300), stream=png_b)
    doc.save(str(pdf_path))
    doc.close()
    img_path.write_bytes(first_png)


def test_multiformat_caption_grounding_table_headers_ocr_perf_and_vectors(tmp_path: Path):
    ocr_fn, formula_fn, embed_fn = _load_cached_runners()

    pdir = tmp_path / "p1_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)

    diag_bytes = _make_diagram_png()
    pptx_p = raw / "lecture.pptx"
    xlsx_p = raw / "metrics.xlsx"
    epub_p = raw / "handbook.epub"
    mpdf_p = raw / "mixed.pdf"
    scan_p = raw / "scanned_10pages.pdf"
    note_img_p = raw / "handout_page1.png"

    _build_pptx_fixture(pptx_p, diag_bytes)
    _build_large_xlsx_fixture(xlsx_p)
    _build_epub_fixture(epub_p, diag_bytes)
    _build_mixed_pdf_fixture(mpdf_p, diag_bytes)
    _build_10page_scanned_pdf_and_image(scan_p, note_img_p)

    ws = Workspace(pdir)
    eng = KBEngine(ws, studio_enabled=False)
    eng.ocr_fn = ocr_fn
    eng.formula_fn = formula_fn
    eng.embed_fn = embed_fn

    assert eng.dispatch("kb_init", {"title": "Phase 1 Full Breadth"})["ok"]

    # 1. Ingest PPTX, XLSX, EPUB, mixed PDF, and standalone PNG
    ing1 = eng.dispatch(
        "kb_ingest",
        {
            "files": [
                {"path": "raw_materials/lecture.pptx"},
                {"path": "raw_materials/metrics.xlsx"},
                {"path": "raw_materials/handbook.epub"},
                {"path": "raw_materials/mixed.pdf"},
                {"path": "raw_materials/handout_page1.png"},
            ]
        },
    )
    assert ing1["ok"], ing1
    docs_by_name = {d["file_name"]: d for d in ing1["data"]["documents"]}

    # Verify cross-chunk table header compensation on XLSX (>60 rows split into >=2 chunks)
    xlsx_chunks = ws.chunks(docs_by_name["metrics.xlsx"]["doc_id"])
    assert len(xlsx_chunks) >= 2
    for xc in xlsx_chunks:
        assert xc["text"].startswith("| 协议名称 | 连接特性 | 首包延迟 | 典型应用说明 |\n| --- | --- | --- | --- |")

    # Verify caption-first asset grounding on mixed PDF & EPUB (without any VLM!)
    pdf_assets = ws.assets_meta(docs_by_name["mixed.pdf"]["doc_id"])
    assert len(pdf_assets) == 1
    assert "图 3-1" in pdf_assets[0]["caption_text"]
    assert "如图 3-1" in pdf_assets[0]["context_excerpt"]
    pdf_chunks = ws.chunks(docs_by_name["mixed.pdf"]["doc_id"])
    assert pdf_assets[0]["asset_id"] in pdf_chunks[0]["linked_asset_ids"]

    epub_assets = ws.assets_meta(docs_by_name["handbook.epub"]["doc_id"])
    assert len(epub_assets) == 1
    assert "图 2-1" in epub_assets[0]["caption_text"]
    assert "如图 2-1" in epub_assets[0]["context_excerpt"]

    # Verify PPTX notes + figure asset + standalone PNG OCR
    pptx_assets = ws.assets_meta(docs_by_name["lecture.pptx"]["doc_id"])
    assert len(pptx_assets) == 1 and "图 1-1" in pptx_assets[0]["caption_text"]
    img_chunks = ws.chunks(docs_by_name["handout_page1.png"]["doc_id"])
    assert any("Raft" in c["text"] or "分布式" in c["text"] for c in img_chunks)

    # 2. Performance reference & CPU OCR check: 10-page scanned handout PDF <= 120s on pure CPU!
    t0 = time.perf_counter()
    ing_scan = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/scanned_10pages.pdf"}]})
    assert ing_scan["ok"], ing_scan
    if ing_scan["data"].get("status") == "RUNNING":
        jid = ing_scan["data"]["job_id"]
        while True:
            jrec = eng.dispatch("kb_job_status", {"job_id": jid})
            assert jrec["ok"], jrec
            if jrec["data"]["status"] == "SUCCEEDED":
                scan_doc = jrec["data"]["result"]["documents"][0]
                break
            assert jrec["data"]["status"] in ("QUEUED", "RUNNING"), jrec
            time.sleep(0.25)
    else:
        scan_doc = ing_scan["data"]["documents"][0]
    scan_elapsed = time.perf_counter() - t0
    assert scan_elapsed <= 120.0, f"10-page scan OCR took {scan_elapsed:.2f}s (> 120s)"
    assert scan_doc["ocr_page_count"] == 10
    scan_chunks = ws.chunks(scan_doc["doc_id"])
    joined_ocr = "\n".join(c["text"] for c in scan_chunks)
    assert "Raft" in joined_ocr or "选举" in joined_ocr or "分布式" in joined_ocr

    # 3. Verify SQLite vector index model binding & semantic search + Slot 4 model change invalidation
    idx_db = eng.search_index
    assert idx_db.get_meta("embedding_model_id") == "bge-small-zh-v1.5"
    assert idx_db.get_meta("dim") == "512"
    assert idx_db.get_meta("vectors_valid") == "1"

    insp = eng.dispatch("kb_inspect_chunks", {"query": "突发流量控制与令牌速率"})
    assert insp["ok"] and any("令牌桶" in c["text"] for c in insp["data"]["chunks"])

    # Changing slot 4 embedding model invalidates old vectors & triggers reindex (during/after which search never fails)
    re_cfg = eng.dispatch(
        "kb_configure_slot",
        {"slot_id": "embedding", "mode": "openai_compatible", "base_url": "http://127.0.0.1:9999/v1", "model": "custom-embed-v2"},
    )
    assert re_cfg["ok"]
    # Wait briefly if async reindex job ran
    if re_cfg["data"].get("reindex_job_id"):
        time.sleep(0.3)
    # Search still works seamlessly via BM25 / rebuilt vectors
    insp_after = eng.dispatch("kb_inspect_chunks", {"query": "滑动窗口"})
    assert insp_after["ok"] and len(insp_after["data"]["chunks"]) >= 1
