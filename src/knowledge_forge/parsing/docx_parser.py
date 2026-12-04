"""DOCX parser: heading levels from paragraph styles / outline level; tables → Markdown."""

from __future__ import annotations

import io
import re
from pathlib import Path

from PIL import Image

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedAsset, ParsedDoc
from knowledge_forge.parsing.markdown import HeadingStack

_HEADING_STYLE = re.compile(r"^(?:heading|标题)\s*(\d)$", re.I)
_CAPTION_RE = re.compile(r"^(?:图|表|Figure|Fig\.|Table)\s*[\dA-Za-z]", re.I)
_REL_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _heading_level(par) -> int | None:
    style = (par.style.name if par.style is not None else "") or ""
    m = _HEADING_STYLE.match(style.strip())
    if m:
        return int(m.group(1))
    if style.strip().lower() == "title":
        return 1
    # explicit outline level on paragraph properties
    ppr = par._p.pPr
    if ppr is not None:
        for child in ppr.iterchildren():
            if child.tag.endswith("}outlineLvl"):
                val = child.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val")
                if val is not None and val.isdigit() and int(val) < 9:
                    return int(val) + 1
    return None


def _cell_text(cell) -> str:
    return clean_source_text(" ".join(p.text for p in cell.paragraphs)).replace("|", "\\|").replace("\n", " ")


def table_to_markdown(rows: list[list[str]]) -> tuple[list[str], list[str]]:
    if not rows:
        return [], []
    width = max(len(r) for r in rows)
    norm = [r + [""] * (width - len(r)) for r in rows]
    header = "| " + " | ".join(norm[0]) + " |"
    sep = "| " + " | ".join(["---"] * width) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return [header, sep], body


def parse_docx(path: Path) -> ParsedDoc:
    import docx  # python-docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(str(path))
    hs = HeadingStack()
    blocks: list[Block] = []
    headings: list[tuple[int, list[str]]] = []
    assets: list[ParsedAsset] = []
    pending_assets: list[ParsedAsset] = []
    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            par = Paragraph(child, document)
            # Extract any inline drawing images (`a:blip`) inside this paragraph
            para_assets: list[ParsedAsset] = []
            for elem in child.iter():
                if elem.tag.endswith("}blip"):
                    rid = elem.get(_REL_EMBED)
                    part = document.part.related_parts.get(rid) if rid else None
                    if part is not None and getattr(part, "blob", None):
                        blob = part.blob
                        try:
                            with Image.open(io.BytesIO(blob)) as im:
                                if im.width < 48 or im.height < 32:
                                    continue
                                fmt = (im.format or "PNG").upper()
                                ext = "jpeg" if fmt in ("JPEG", "JPG") else "png"
                                if fmt not in ("PNG", "JPEG", "JPG"):
                                    conv = io.BytesIO()
                                    im.convert("RGB").save(conv, format="PNG")
                                    blob = conv.getvalue()
                                    ext = "png"
                        except Exception:
                            continue
                        akey = f"docx_img_{len(assets) + 1}"
                        prev_ctx = blocks[-1].text[:180] if blocks else ""
                        pa = ParsedAsset(
                            key=akey,
                            image_bytes=blob,
                            ext=ext,
                            kind="figure",
                            page_no=None,
                            context_excerpt=prev_ctx,
                            heading_path=hs.path(),
                        )
                        assets.append(pa)
                        para_assets.append(pa)

            text = clean_source_text(par.text)
            if para_assets and not text:
                if blocks and blocks[-1].heading_path == hs.path():
                    for pa in para_assets:
                        blocks[-1].asset_keys.append(pa.key)
                pending_assets.extend(para_assets)
                continue
            if not text:
                continue
            level = _heading_level(par)
            if level is not None:
                pending_assets.clear()
                path_ = hs.push(level, text)
                headings.append((len(path_), list(path_)))
            else:
                if pending_assets and _CAPTION_RE.match(text):
                    for pa in pending_assets:
                        pa.caption_text = text
                blk = Block(heading_path=hs.path(), text=text)
                for pa in para_assets + pending_assets:
                    if pa.key not in blk.asset_keys:
                        blk.asset_keys.append(pa.key)
                    if not pa.context_excerpt:
                        pa.context_excerpt = text[:180]
                pending_assets.clear()
                blocks.append(blk)
        elif tag == "tbl":
            pending_assets.clear()
            table = Table(child, document)
            rows = []
            for r in table.rows:
                cells = []
                for c in r.cells:
                    # merged cells repeat the same object; keep each grid cell
                    cells.append(_cell_text(c))
                rows.append(cells)
            header, body_rows = table_to_markdown(rows)
            if header:
                text = "\n".join(header + body_rows)
                blocks.append(
                    Block(heading_path=hs.path(), text=text, kind="table", table_header=header, table_rows=body_rows)
                )
    return ParsedDoc(blocks=blocks, headings=headings, assets=assets)
