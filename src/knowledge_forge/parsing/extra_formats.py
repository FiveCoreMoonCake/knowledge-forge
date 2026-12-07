"""Additional Phase 1 format parsers: PPTX, XLSX, EPUB, and standalone images (spec 5.1, 9.1)."""

from __future__ import annotations

import io
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

from knowledge_forge.core.normalize import clean_source_text
from knowledge_forge.parsing import Block, ParsedAsset, ParsedDoc
from knowledge_forge.parsing.docx_parser import table_to_markdown
from knowledge_forge.parsing.extra import register
from knowledge_forge.parsing.markdown import HeadingStack
from knowledge_forge.parsing.pdf_assets import extract_figure_label, find_context_excerpt

_CAPTION_HINT_RE = re.compile(r"^(?:图|表|Figure|Fig\.|Table)\s*[\dA-Za-z]", re.I)


# ----------------------------------------------------------------------- PPTX
def parse_pptx(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(path))
    blocks: list[Block] = []
    headings: list[tuple[int, list[str]]] = []
    assets: list[ParsedAsset] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        raw_title = ""
        if slide.shapes.title is not None and slide.shapes.title.text:
            raw_title = clean_source_text(slide.shapes.title.text).replace("\n", " ")
        slide_title = raw_title or f"第 {s_idx} 页"
        hp = [slide_title]
        headings.append((1, list(hp)))

        slide_paras: list[str] = []
        slide_blocks_start = len(blocks)
        pic_shapes = []

        for shape in slide.shapes:
            if slide.shapes.title is not None and shape == slide.shapes.title:
                continue
            if shape.has_table:
                rows = []
                for r in shape.table.rows:
                    rows.append([clean_source_text(c.text).replace("|", "\\|").replace("\n", " ") for c in r.cells])
                hdr, body = table_to_markdown(rows)
                if hdr:
                    blocks.append(
                        Block(
                            heading_path=list(hp),
                            text="\n".join(hdr + body),
                            kind="table",
                            page_no=s_idx,
                            table_header=hdr,
                            table_rows=body,
                        )
                    )
                continue
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                pic_shapes.append(shape)
                continue
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    t = clean_source_text(p.text)
                    if t:
                        slide_paras.append(t)

        # Speaker notes
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            nt = clean_source_text(slide.notes_slide.notes_text_frame.text)
            if nt:
                slide_paras.append(f"[备注] {nt}")

        if slide_paras:
            blocks.append(Block(heading_path=list(hp), text="\n".join(slide_paras), page_no=s_idx))

        # Bind pictures on slide to captions / slide context
        for p_idx, pshape in enumerate(pic_shapes, start=1):
            blob = pshape.image.blob
            try:
                with Image.open(io.BytesIO(blob)) as im:
                    if im.width < 48 or im.height < 32:
                        continue
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                    png_bytes = buf.getvalue()
            except Exception:
                continue

            caption = next((ln for ln in slide_paras if _CAPTION_HINT_RE.match(ln)), "") or slide_title
            excerpt = " ".join(slide_paras)[:220]
            akey = f"slide{s_idx}_img{p_idx}"
            ocr_txt = ""
            if not slide_paras and ocr is not None:
                try:
                    ocr_txt = clean_source_text(ocr(png_bytes) or "")
                    if ocr_txt:
                        blocks.append(Block(heading_path=list(hp), text=ocr_txt, page_no=s_idx, asset_keys=[akey]))
                except Exception:
                    pass
            target_blocks = blocks[slide_blocks_start:]
            if target_blocks and akey not in target_blocks[-1].asset_keys:
                target_blocks[-1].asset_keys.append(akey)
            assets.append(
                ParsedAsset(
                    key=akey,
                    image_bytes=png_bytes,
                    ext="png",
                    kind="figure",
                    page_no=s_idx,
                    caption_text=caption,
                    context_excerpt=excerpt,
                    heading_path=list(hp),
                    ocr_text=ocr_txt,
                )
            )

    return ParsedDoc(blocks=blocks, headings=headings, assets=assets)


# ----------------------------------------------------------------------- XLSX
def parse_xlsx_source(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    import openpyxl

    wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
    try:
        blocks: list[Block] = []
        headings: list[tuple[int, list[str]]] = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            hp = [sname]
            headings.append((1, list(hp)))
            rows_clean: list[list[str]] = []
            for row in ws.iter_rows(values_only=True):
                vals = [clean_source_text(str(v) if v is not None else "").replace("|", "\\|").replace("\n", " ") for v in row]
                if any(vals):
                    # Trim trailing empty columns
                    while vals and vals[-1] == "":
                        vals.pop()
                    rows_clean.append(vals)
            if rows_clean:
                hdr, body = table_to_markdown(rows_clean)
                if hdr:
                    blocks.append(
                        Block(
                            heading_path=list(hp),
                            text="\n".join(hdr + body),
                            kind="table",
                            table_header=hdr,
                            table_rows=body,
                        )
                    )
        return ParsedDoc(blocks=blocks, headings=headings)
    finally:
        wb.close()


# ----------------------------------------------------------------------- EPUB
class _EpubHtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, object]] = []  # ('h1'..'h6' | 'p' | 'table' | 'img' | 'figcaption', payload)
        self._cur_tag: str | None = None
        self._buf: list[str] = []
        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._cur_row: list[str] = []
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "head"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "table":
            self._flush_text()
            self._in_table = True
            self._table_rows = []
        elif self._in_table and t == "tr":
            self._cur_row = []
        elif self._in_table and t in ("td", "th"):
            self._in_cell = True
            self._cell_buf = []
        elif t in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "figcaption", "blockquote"):
            self._flush_text()
            self._cur_tag = t
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            else:
                self._buf.append("\n")
        elif t == "img":
            ad = dict(attrs)
            src = ad.get("src") or ""
            alt = ad.get("alt") or ""
            if src:
                self.items.append(("img", (src, alt)))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "head") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if self._in_table and t in ("td", "th"):
            self._in_cell = False
            self._cur_row.append(clean_source_text("".join(self._cell_buf)).replace("|", "\\|").replace("\n", " "))
            self._cell_buf = []
        elif self._in_table and t == "tr":
            if any(self._cur_row):
                self._table_rows.append(self._cur_row)
            self._cur_row = []
        elif self._in_table and t == "table":
            self._in_table = False
            if self._table_rows:
                self.items.append(("table", list(self._table_rows)))
            self._table_rows = []
        elif t == self._cur_tag:
            self._flush_text()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_cell:
            self._cell_buf.append(data)
        else:
            self._buf.append(data)

    def _flush_text(self) -> None:
        txt = clean_source_text("".join(self._buf))
        self._buf = []
        if txt:
            self.items.append((self._cur_tag or "p", txt))
        self._cur_tag = None


def parse_epub(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    hs = HeadingStack()
    blocks: list[Block] = []
    headings: list[tuple[int, list[str]]] = []
    assets: list[ParsedAsset] = []
    pending_img_idx: int | None = None

    with zipfile.ZipFile(str(path), "r") as zf:
        names = set(zf.namelist())
        opf_path = ""
        if "META-INF/container.xml" in names:
            cxml = ET.fromstring(zf.read("META-INF/container.xml"))
            for elem in cxml.iter():
                if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                    opf_path = elem.attrib["full-path"]
                    break
        if not opf_path:
            opf_path = next((n for n in names if n.lower().endswith(".opf")), "")

        spine_files: list[str] = []
        if opf_path and opf_path in names:
            opf_dir = posixpath.dirname(opf_path)
            opf_xml = ET.fromstring(zf.read(opf_path))
            manifest_map: dict[str, tuple[str, str]] = {}
            for elem in opf_xml.iter():
                if elem.tag.endswith("item") and "id" in elem.attrib and "href" in elem.attrib:
                    href = posixpath.normpath(posixpath.join(opf_dir, elem.attrib["href"])) if opf_dir else elem.attrib["href"]
                    manifest_map[elem.attrib["id"]] = (href, elem.attrib.get("media-type", ""))
            for elem in opf_xml.iter():
                if elem.tag.endswith("itemref") and "idref" in elem.attrib:
                    target = manifest_map.get(elem.attrib["idref"])
                    if target and target[0] in names:
                        spine_files.append(target[0])

        if not spine_files:
            spine_files = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

        img_counter = 0
        for ch_file in spine_files:
            ch_dir = posixpath.dirname(ch_file)
            raw_html = zf.read(ch_file).decode("utf-8", errors="replace")
            ext = _EpubHtmlExtractor()
            ext.feed(raw_html)
            ext._flush_text()

            for kind, payload in ext.items:
                if kind in ("h1", "h2", "h3", "h4", "h5", "h6"):
                    lvl = int(kind[1])
                    hp = hs.push(lvl, str(payload))
                    headings.append((len(hp), list(hp)))
                    pending_img_idx = None
                elif kind == "table":
                    hdr, body = table_to_markdown(payload)  # type: ignore[arg-type]
                    if hdr:
                        blocks.append(
                            Block(
                                heading_path=hs.path(),
                                text="\n".join(hdr + body),
                                kind="table",
                                table_header=hdr,
                                table_rows=body,
                            )
                        )
                    pending_img_idx = None
                elif kind == "img":
                    src, alt = payload  # type: ignore[misc]
                    img_zp = posixpath.normpath(posixpath.join(ch_dir, src)) if ch_dir else src
                    if img_zp not in names:
                        continue
                    try:
                        with Image.open(io.BytesIO(zf.read(img_zp))) as im:
                            if im.width < 48 or im.height < 32:
                                continue
                            buf = io.BytesIO()
                            im.save(buf, format="PNG")
                            png_b = buf.getvalue()
                    except Exception:
                        continue
                    img_counter += 1
                    akey = f"epub_img{img_counter}"
                    assets.append(
                        ParsedAsset(
                            key=akey,
                            image_bytes=png_b,
                            ext="png",
                            kind="figure",
                            page_no=None,
                            caption_text=clean_source_text(alt),
                            context_excerpt="",
                            heading_path=hs.path(),
                        )
                    )
                    pending_img_idx = len(assets) - 1
                elif kind == "figcaption" or (pending_img_idx is not None and _CAPTION_HINT_RE.match(str(payload))):
                    txt = str(payload)
                    if pending_img_idx is not None:
                        assets[pending_img_idx].caption_text = txt
                        blocks.append(Block(heading_path=hs.path(), text=txt, asset_keys=[assets[pending_img_idx].key]))
                        pending_img_idx = None
                    else:
                        blocks.append(Block(heading_path=hs.path(), text=txt))
                else:
                    txt = str(payload)
                    akeys = []
                    if pending_img_idx is not None:
                        akeys.append(assets[pending_img_idx].key)
                        if not assets[pending_img_idx].context_excerpt:
                            assets[pending_img_idx].context_excerpt = txt[:180]
                        pending_img_idx = None
                    blocks.append(Block(heading_path=hs.path(), text=txt, asset_keys=akeys))

    # Populate cross-text figure reference excerpts
    for pa in assets:
        lbl = extract_figure_label(pa.caption_text) if pa.caption_text else None
        if lbl:
            exc, rbs = find_context_excerpt(blocks, lbl, pa.caption_text)
            if exc:
                pa.context_excerpt = exc
            for rb in rbs:
                if pa.key not in rb.asset_keys:
                    rb.asset_keys.append(pa.key)

    return ParsedDoc(blocks=blocks, headings=headings, assets=assets)


# ------------------------------------------------------------------ Images
def parse_image_file(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_bytes = buf.getvalue()

    title = path.stem
    hp = [title]
    headings = [(1, list(hp))]
    ocr_pages = 0
    extracted = ""
    if ocr is not None:
        try:
            extracted = clean_source_text(ocr(png_bytes) or "")
            if extracted:
                ocr_pages = 1
        except Exception:
            pass
    if not extracted and formula is not None and w > h * 1.8:
        try:
            latex = (formula(png_bytes) or "").strip()
            if latex:
                extracted = f"$${latex}$$"
        except Exception:
            pass
    body = extracted or f"[图片资料: {path.name}]"
    akey = "img_main"
    blocks = [Block(heading_path=list(hp), text=body, page_no=1, asset_keys=[akey])]
    assets = [
        ParsedAsset(
            key=akey,
            image_bytes=png_bytes,
            ext="png",
            kind="figure",
            page_no=1,
            caption_text=title,
            context_excerpt=extracted[:180],
            heading_path=list(hp),
            ocr_text=extracted,
        )
    ]
    return ParsedDoc(blocks=blocks, headings=headings, ocr_page_count=ocr_pages, assets=assets)


# ----------------------------------------------------------- Audio / Video Media
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def _parse_sidecar_transcript(media_path: Path) -> str:
    """Read optional sidecar .srt / .vtt / .md / .txt transcript next to an audio/video file."""
    for sfx in (".srt", ".vtt", ".txt", ".md"):
        cand = media_path.with_suffix(sfx)
        if not cand.exists() or not cand.is_file():
            continue
        raw_txt = cand.read_text(encoding="utf-8", errors="replace")
        if sfx in (".txt", ".md"):
            return clean_source_text(raw_txt)
        lines_out: list[str] = []
        cur_stamp = ""
        for ln in raw_txt.splitlines():
            s = ln.strip()
            if not s or s.upper() == "WEBVTT" or s.isdigit():
                continue
            m = _SRT_TIME_RE.search(s)
            if m:
                h1, m1, s1 = int(m.group(1)), int(m.group(2)), int(m.group(3))
                h2, m2, s2 = int(m.group(5)), int(m.group(6)), int(m.group(7))
                t_start = h1 * 3600 + m1 * 60 + s1
                t_end = h2 * 3600 + m2 * 60 + s2
                cur_stamp = f"[{t_start}s-{t_end}s] "
                continue
            cleaned = clean_source_text(s)
            if cleaned:
                lines_out.append(f"{cur_stamp}{cleaned}")
                cur_stamp = ""
        if lines_out:
            return "\n".join(lines_out)
    return ""


def parse_media_file(path: Path, *, ocr=None, formula=None) -> ParsedDoc:
    raw = path.read_bytes()
    ext = path.suffix.lower().lstrip(".")
    is_video = ext in ("mp4", "webm")
    media_kind = "video" if is_video else "audio"
    title = path.stem
    hp = [title]
    headings = [(1, list(hp))]
    transcript = _parse_sidecar_transcript(path)
    label_cn = "视频素材" if is_video else "音频素材"
    body = transcript if transcript else f"[{label_cn}: {path.name}]"
    akey = f"{media_kind}_main"
    blocks = [Block(heading_path=list(hp), text=body, page_no=1, asset_keys=[akey])]
    assets = [
        ParsedAsset(
            key=akey,
            image_bytes=raw,
            ext=ext,
            kind=media_kind,
            page_no=1,
            caption_text=title,
            context_excerpt=(transcript or body)[:180],
            heading_path=list(hp),
        )
    ]
    return ParsedDoc(blocks=blocks, headings=headings, assets=assets)


def register_all_extra_formats() -> None:
    register(".pptx", parse_pptx)
    register(".xlsx", parse_xlsx_source)
    register(".epub", parse_epub)
    for img_ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        register(img_ext, parse_image_file)
    for media_ext in (".mp4", ".webm", ".mp3", ".wav", ".m4a", ".ogg"):
        register(media_ext, parse_media_file)
