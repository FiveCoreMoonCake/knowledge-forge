"""Document parsers. Each parser returns a :class:`ParsedDoc` of ordered blocks.

Parsing is deterministic and fully local. The parsing layer keeps a replaceable
interface (spec D1): ``parse_file(path) -> ParsedDoc``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Block:
    heading_path: list[str]
    text: str
    kind: str = "para"  # para | table
    page_no: int | None = None
    # tables: header line(s) + separator for cross-chunk header compensation
    table_header: list[str] | None = None
    table_rows: list[str] | None = None
    asset_keys: list[str] = field(default_factory=list)  # local keys of assets adjacent to the block


@dataclass
class ParsedAsset:
    key: str  # parser-local key
    image_bytes: bytes
    ext: str  # png / jpeg
    kind: str  # figure | chart | table_image | formula_block
    page_no: int | None
    caption_text: str = ""
    context_excerpt: str = ""
    heading_path: list[str] = field(default_factory=list)
    bbox: tuple | None = None
    ocr_text: str = ""


@dataclass
class ParsedDoc:
    blocks: list[Block]
    headings: list[tuple[int, list[str]]]  # (level, full heading path) in order of appearance
    ocr_page_count: int = 0
    assets: list[ParsedAsset] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class UnsupportedFormat(Exception):
    pass


def parse_file(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    ext = Path(path).suffix.lower()
    if ext in (".md", ".markdown", ".txt"):
        from knowledge_forge.parsing.markdown import parse_markdown

        return parse_markdown(Path(path))
    if ext == ".docx":
        from knowledge_forge.parsing.docx_parser import parse_docx

        return parse_docx(Path(path))
    if ext == ".pdf":
        from knowledge_forge.parsing.pdf import parse_pdf

        return parse_pdf(Path(path), ocr=ocr, formula=formula)
    from knowledge_forge.parsing import extra, extra_formats

    extra_formats.register_all_extra_formats()
    handler = extra.handler_for(ext)
    if handler is None:
        raise UnsupportedFormat(ext)
    return handler(Path(path), ocr=ocr, formula=formula)


SUPPORTED_EXTENSIONS_P0 = {".md", ".markdown", ".txt", ".docx", ".pdf"}
