"""Markdown / plain text parser."""

from __future__ import annotations

import re
from pathlib import Path

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedDoc

_ATX = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


class HeadingStack:
    def __init__(self) -> None:
        self.stack: list[tuple[int, str]] = []

    def push(self, level: int, title: str) -> list[str]:
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, title))
        return self.path()

    def path(self) -> list[str]:
        return [t for _, t in self.stack]

    def depth(self) -> int:
        return len(self.stack)


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_markdown_text(text: str) -> ParsedDoc:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    hs = HeadingStack()
    blocks: list[Block] = []
    headings: list[tuple[int, list[str]]] = []
    para: list[str] = []
    in_code = False

    def flush_para() -> None:
        if para:
            t = clean_source_text("\n".join(para))
            if t:
                blocks.append(Block(heading_path=hs.path(), text=t))
            para.clear()

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code = not in_code
            para.append(line)
            i += 1
            continue
        if in_code:
            para.append(line)
            i += 1
            continue
        m = _ATX.match(stripped)
        if m:
            flush_para()
            level = len(m.group(1))
            title = clean_source_text(m.group(2))
            if title:
                path = hs.push(level, title)
                headings.append((len(path), list(path)))
            i += 1
            continue
        # setext headings
        if stripped and i + 1 < n and re.fullmatch(r"=+", lines[i + 1].strip() or "x") and not para:
            flush_para()
            path = hs.push(1, clean_source_text(stripped))
            headings.append((len(path), list(path)))
            i += 2
            continue
        if stripped and i + 1 < n and re.fullmatch(r"-{3,}", lines[i + 1].strip() or "x") and not para:
            flush_para()
            path = hs.push(2, clean_source_text(stripped))
            headings.append((len(path), list(path)))
            i += 2
            continue
        # tables
        if stripped.startswith("|") and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            flush_para()
            header = [stripped, lines[i + 1].strip()]
            rows: list[str] = []
            i += 2
            while i < n and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            text_tbl = "\n".join(header + rows)
            blocks.append(
                Block(heading_path=hs.path(), text=clean_source_text(text_tbl), kind="table", table_header=header, table_rows=rows)
            )
            continue
        if not stripped:
            flush_para()
        else:
            para.append(line)
        i += 1
    flush_para()
    return ParsedDoc(blocks=blocks, headings=headings)


def parse_markdown(path: Path) -> ParsedDoc:
    return parse_markdown_text(_read_text(path))
