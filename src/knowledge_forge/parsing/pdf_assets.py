"""Caption-first PDF figure/chart/formula asset extraction (spec 1.2 #7, 3.2, 5.1)."""

from __future__ import annotations

import io
import re
from typing import Callable

from PIL import Image

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedAsset

_CAPTION_RE = re.compile(
    r"^(?:(图|表|公式|Figure|Fig\.|Table)\s*([A-Za-z]?\d+(?:[-.\u2013]\d+)*))\s*[:：.、\s]*(.*)$",
    re.I,
)


def extract_figure_label(caption: str) -> str | None:
    m = _CAPTION_RE.match(caption.strip())
    if not m:
        return None
    prefix = m.group(1)
    num = m.group(2)
    return f"{prefix} {num}" if prefix.isascii() else f"{prefix}{num}"


def find_context_excerpt(all_blocks: list[Block], label: str, caption_text: str) -> tuple[str, list[Block]]:
    """Find paragraphs referencing ``如图 3-2`` / ``Fig. 3-2`` and return (excerpt, matched_blocks)."""
    if not label:
        return "", []
    # Match both "图3-2" and "图 3-2"
    m = re.match(r"^(图|表|公式|Figure|Fig\.|Table)\s*(.+)$", label, re.I)
    if not m:
        variants = [label]
    else:
        p, n = m.group(1), m.group(2)
        variants = [f"{p}{n}", f"{p} {n}"]

    matched: list[Block] = []
    excerpts: list[str] = []
    for blk in all_blocks:
        if blk.text.strip() == caption_text.strip():
            continue
        if any(v in blk.text for v in variants):
            matched.append(blk)
            for sent in re.split(r"(?<=[。！？.!?\n])", blk.text):
                s = sent.strip()
                if s and any(v in s for v in variants):
                    excerpts.append(s)
    joined = " ".join(dict.fromkeys(excerpts))[:300]
    return joined, matched


def extract_page_assets(
    *,
    page,
    pdict: dict,
    page_no: int,
    heading_path: list[str],
    page_blocks: list[Block],
    all_blocks: list[Block],
    assets_out: list[ParsedAsset],
    ocr: Callable[[bytes], str] | None = None,
    formula: Callable[[bytes], str] | None = None,
) -> None:
    # Collect text lines with vertical coordinates for spatial caption matching
    line_boxes: list[tuple[float, float, float, float, str]] = []
    for b in pdict.get("blocks", []):
        if b.get("type") != 0:
            continue
        for ln in b.get("lines", []):
            lb = ln.get("bbox", b.get("bbox", (0, 0, 0, 0)))
            txt = clean_source_text("".join(sp.get("text", "") for sp in ln.get("spans", [])))
            if txt:
                line_boxes.append((float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3]), txt))

    img_idx = 0
    for b in pdict.get("blocks", []):
        if b.get("type") != 1:
            continue
        bbox = b.get("bbox")
        raw_img = b.get("image")
        w = int(b.get("width") or 0)
        h = int(b.get("height") or 0)
        # Skip tiny decorative icons / bullets
        if w < 48 or h < 32:
            continue
        if not raw_img:
            pix = page.get_pixmap(clip=bbox, dpi=150)
            raw_img = pix.tobytes("png")

        # Normalize to PNG/JPEG bytes
        try:
            with Image.open(io.BytesIO(raw_img)) as im:
                fmt = (im.format or "PNG").upper()
                buf = io.BytesIO()
                if fmt in ("JPEG", "JPG"):
                    im.convert("RGB").save(buf, format="JPEG", quality=90)
                    ext = "jpeg"
                else:
                    im.save(buf, format="PNG")
                    ext = "png"
                norm_bytes = buf.getvalue()
        except Exception:
            continue

        img_idx += 1
        akey = f"p{page_no}_img{img_idx}"
        ix0, iy0, ix1, iy1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))

        # Spatial caption search: prefer caption within 100pt below image, then 60pt above (tables)
        caption = ""
        best_dist = 9999.0
        for _lx0, ly0, _lx1, ly1, ltxt in line_boxes:
            if _CAPTION_RE.match(ltxt):
                if -8.0 <= (ly0 - iy1) <= 105.0:
                    dist = abs(ly0 - iy1)
                    if dist < best_dist:
                        best_dist = dist
                        caption = ltxt
                elif -8.0 <= (iy0 - ly1) <= 65.0 and dist_above_ok(iy0, ly1, best_dist):
                    best_dist = abs(iy0 - ly1) + 15.0
                    caption = ltxt
        if not caption:
            # Fallback: nearest short line immediately below image within 36pt
            for _lx0, ly0, _lx1, _ly1, ltxt in line_boxes:
                if 0.0 <= (ly0 - iy1) <= 36.0 and len(ltxt) <= 90:
                    caption = ltxt
                    break

        # Classify kind heuristic
        kind = "figure"
        cap_low = caption.lower()
        if cap_low.startswith(("表", "table")):
            kind = "table_image"
        elif any(k in cap_low for k in ("折线", "柱状", "分布", "趋势", "比例", "chart", "plot", "统计")):
            kind = "chart"
        elif (w > h * 2.6 and h < 160 and not caption) or cap_low.startswith("公式"):
            kind = "formula_block"

        ocr_txt = ""
        if kind == "formula_block" and formula is not None:
            try:
                latex = (formula(norm_bytes) or "").strip()
                if latex:
                    ocr_txt = f"$${latex}$$"
                    if not caption:
                        caption = f"公式识别: {latex[:80]}"
            except Exception:
                pass
        elif not caption and ocr is not None:
            try:
                ocr_txt = clean_source_text(ocr(norm_bytes) or "")[:200]
            except Exception:
                pass

        label = extract_figure_label(caption) if caption else None
        excerpt, ref_blocks = find_context_excerpt(all_blocks, label or "", caption)
        if not excerpt and page_blocks:
            # Bind to nearest paragraph on the same page
            nearest = page_blocks[-1]
            excerpt = nearest.text[:180]
            ref_blocks = [nearest]

        for rb in ref_blocks:
            if akey not in rb.asset_keys:
                rb.asset_keys.append(akey)
        if not ref_blocks and page_blocks:
            if akey not in page_blocks[-1].asset_keys:
                page_blocks[-1].asset_keys.append(akey)

        assets_out.append(
            ParsedAsset(
                key=akey,
                image_bytes=norm_bytes,
                ext=ext,
                kind=kind,
                page_no=page_no,
                caption_text=caption,
                context_excerpt=excerpt,
                heading_path=list(heading_path),
                bbox=bbox,
                ocr_text=ocr_txt,
            )
        )


def dist_above_ok(iy0: float, ly1: float, best_dist: float) -> bool:
    return (abs(iy0 - ly1) + 15.0) < best_dist
