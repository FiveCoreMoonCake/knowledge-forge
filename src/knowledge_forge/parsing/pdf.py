"""PDF parser based on PyMuPDF (spec D1, 5.1, 9.1).

Phase 0 parses text-based PDFs with deterministic heading hierarchy detection
(outline bookmarks + font-size tiers + numbered heading patterns) without
producing cropped assets. Phase 1 plugs in OCR (<30 chars/page), formula
recognition, and caption-first figure cropping via optional hooks.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedAsset, ParsedDoc
from knowledge_forge.parsing.markdown import HeadingStack

_H1_NUM = re.compile(r"^(?:第\s*[一二三四五六七八九十百零\d]+\s*[章篇部]|chapter\s+\d+\b)", re.I)
_H2_NUM = re.compile(r"^(?:第\s*[一二三四五六七八九十百零\d]+\s*节|\d+\.\d+(?!\.\d)\s+\S+)")
_H3_NUM = re.compile(r"^\d+\.\d+\.\d+(?!\.\d)\s+\S+")


def _numbered_heading_level(text: str) -> int | None:
    s = text.strip()
    if not s or len(s) > 80 or "\n" in s:
        return None
    if _H1_NUM.match(s):
        return 1
    if _H3_NUM.match(s):
        return 3
    if _H2_NUM.match(s):
        return 2
    return None


def parse_pdf(
    path: Path,
    *,
    ocr=None,
    formula=None,
    extract_assets: bool = False,
) -> ParsedDoc:
    import pymupdf as fitz  # PyMuPDF

    doc = fitz.open(str(path))
    try:
        toc_entries = doc.get_toc() or []  # [[lvl, title, page], ...]
        toc_by_title: dict[str, int] = {}
        for lvl, title, _pg in toc_entries:
            ct = clean_source_text(title)
            if ct and ct not in toc_by_title:
                toc_by_title[ct] = max(1, min(6, int(lvl)))

        # First pass: collect span font sizes across pages to determine body font size
        size_counter: Counter[float] = Counter()
        raw_pages: list[dict] = []
        for pno in range(len(doc)):
            page = doc[pno]
            pdict = page.get_text("dict")
            raw_pages.append(pdict)
            for b in pdict.get("blocks", []):
                if b.get("type") != 0:
                    continue
                for ln in b.get("lines", []):
                    for sp in ln.get("spans", []):
                        txt = (sp.get("text") or "").strip()
                        if txt:
                            sz = round(float(sp.get("size", 10.0)), 1)
                            size_counter[sz] += len(txt)

        body_size = size_counter.most_common(1)[0][0] if size_counter else 10.0
        larger_sizes = sorted({sz for sz in size_counter if sz >= body_size * 1.15}, reverse=True)
        size_to_level: dict[float, int] = {}
        for idx, sz in enumerate(larger_sizes[:4]):
            size_to_level[sz] = idx + 1

        hs = HeadingStack()
        blocks: list[Block] = []
        headings: list[tuple[int, list[str]]] = []
        assets: list[ParsedAsset] = []
        ocr_pages = 0

        for pno, pdict in enumerate(raw_pages, start=1):
            page = doc[pno - 1]
            page_text_items: list[tuple[float, float, str, float]] = []  # (y0, y1, text, max_size)
            total_chars = 0
            for b in pdict.get("blocks", []):
                if b.get("type") != 0:
                    continue
                bbox = b.get("bbox", (0, 0, 0, 0))
                lines_out: list[tuple[str, float, float, float]] = []
                for ln in b.get("lines", []):
                    lbbox = ln.get("bbox", bbox)
                    spans = ln.get("spans", [])
                    ltxt = "".join(sp.get("text", "") for sp in spans)
                    ltxt_clean = clean_source_text(ltxt)
                    if not ltxt_clean:
                        continue
                    max_sz = max((round(float(sp.get("size", body_size)), 1) for sp in spans), default=body_size)
                    lines_out.append((ltxt_clean, max_sz, float(lbbox[1]), float(lbbox[3])))
                    total_chars += len(ltxt_clean)
                if not lines_out:
                    continue
                # Check if individual lines are headings; group consecutive body lines into paragraphs
                buf: list[str] = []
                buf_y0 = lines_out[0][2]
                buf_y1 = lines_out[0][3]
                for ltxt_clean, max_sz, ly0, ly1 in lines_out:
                    lvl = toc_by_title.get(ltxt_clean)
                    if lvl is None:
                        lvl = _numbered_heading_level(ltxt_clean)
                    if lvl is None and max_sz in size_to_level and len(ltxt_clean) <= 80 and not ltxt_clean.endswith(("。", ".", "；", ";")):
                        lvl = size_to_level[max_sz]
                    if lvl is not None:
                        if buf:
                            page_text_items.append((buf_y0, buf_y1, "\n".join(buf), body_size))
                            buf.clear()
                        page_text_items.append((ly0, ly1, ltxt_clean, -float(lvl)))  # negative encodes heading level
                        buf_y0 = ly1
                    else:
                        if not buf:
                            buf_y0 = ly0
                        buf.append(ltxt_clean)
                        buf_y1 = ly1
                if buf:
                    page_text_items.append((buf_y0, buf_y1, "\n".join(buf), body_size))

            # Phase 1 hook: OCR when page has < 30 chars
            if total_chars < 30 and ocr is not None:
                pix = page.get_pixmap(dpi=180)
                png_bytes = pix.tobytes("png")
                ocr_text = clean_source_text(ocr(png_bytes) or "")
                if ocr_text:
                    ocr_pages += 1
                    for raw_ln in ocr_text.split("\n"):
                        ln_s = raw_ln.strip()
                        if not ln_s:
                            continue
                        lvl = _numbered_heading_level(ln_s)
                        if lvl is not None:
                            path_ = hs.push(lvl, ln_s)
                            headings.append((len(path_), list(path_)))
                        else:
                            blocks.append(Block(heading_path=hs.path(), text=ln_s, page_no=pno))
                    continue

            page_blocks_start = len(blocks)
            for _y0, _y1, txt, tag_sz in page_text_items:
                if tag_sz < 0:
                    lvl = int(-tag_sz)
                    path_ = hs.push(lvl, txt)
                    headings.append((len(path_), list(path_)))
                else:
                    cleaned = clean_source_text(txt)
                    if cleaned:
                        blocks.append(Block(heading_path=hs.path(), text=cleaned, page_no=pno))

            if extract_assets:
                from knowledge_forge.parsing.pdf_assets import extract_page_assets

                extract_page_assets(
                    page=page,
                    pdict=pdict,
                    page_no=pno,
                    heading_path=hs.path(),
                    page_blocks=blocks[page_blocks_start:],
                    all_blocks=blocks,
                    assets_out=assets,
                    ocr=ocr,
                    formula=formula,
                )

        return ParsedDoc(blocks=blocks, headings=headings, ocr_page_count=ocr_pages, assets=assets)
    finally:
        doc.close()
