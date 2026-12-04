"""DOCX parser: heading levels from paragraph styles / outline level; tables → Markdown."""

from __future__ import annotations

import re
from pathlib import Path

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedDoc
from knowledge_forge.parsing.markdown import HeadingStack

_HEADING_STYLE = re.compile(r"^(?:heading|标题)\s*(\d)$", re.I)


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
    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            par = Paragraph(child, document)
            text = clean_source_text(par.text)
            if not text:
                continue
            level = _heading_level(par)
            if level is not None:
                path_ = hs.push(level, text)
                headings.append((len(path_), list(path_)))
            else:
                blocks.append(Block(heading_path=hs.path(), text=text))
        elif tag == "tbl":
            table = Table(child, document)
            rows = []
            for r in table.rows:
                cells = []
                prev = None
                for c in r.cells:
                    # merged cells repeat the same object; keep each grid cell
                    cells.append(_cell_text(c))
                    prev = c
                rows.append(cells)
            header, body_rows = table_to_markdown(rows)
            if header:
                text = "\n".join(header + body_rows)
                blocks.append(
                    Block(heading_path=hs.path(), text=text, kind="table", table_header=header, table_rows=body_rows)
                )
    return ParsedDoc(blocks=blocks, headings=headings)
