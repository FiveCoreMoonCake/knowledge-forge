"""Chunker + TOC builder (spec 3.0, 3.1, 3.2, 5.1).

* Splits :class:`ParsedDoc` blocks into :class:`ChunkRecord` dicts (~1200 chars target,
  hard cap <= 2400 chars so batches easily stay <= 10,000 chars).
* Cross-chunk split tables automatically repeat the Markdown table header (spec 3.2, 5.1).
* Builds ``TocEntry[]`` with per-section ``char_count``, ``chunk_count``, ``asset_count``.
* Assigns deterministic content-derived ``chunk_id`` values (spec 3.0).
"""

from __future__ import annotations

from typing import Any

from knowledge_forge.core.ids import assign_chunk_ids
from knowledge_forge.parsing import Block, ParsedDoc

TARGET_CHUNK_CHARS = 1200
MAX_CHUNK_CHARS = 2200


def _split_long_paragraph(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    cur: list[str] = []
    cur_len = 0
    # Split along sentence / line boundaries
    tokens: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "。！？；\n.!?;":
            tokens.append(buf)
            buf = ""
    if buf:
        tokens.append(buf)

    for tok in tokens:
        if len(tok) > max_chars:
            if cur:
                parts.append("".join(cur).strip())
                cur, cur_len = [], 0
            for i in range(0, len(tok), max_chars):
                seg = tok[i : i + max_chars].strip()
                if seg:
                    parts.append(seg)
            continue
        if cur_len + len(tok) > max_chars and cur:
            parts.append("".join(cur).strip())
            cur, cur_len = [tok], len(tok)
        else:
            cur.append(tok)
            cur_len += len(tok)
    if cur:
        seg = "".join(cur).strip()
        if seg:
            parts.append(seg)
    return parts or [text]


def _split_table_block(block: Block, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    header = block.table_header or []
    rows = block.table_rows or []
    if not header or not rows:
        return _split_long_paragraph(block.text, max_chars=max_chars)
    full = "\n".join(header + rows)
    if len(full) <= max_chars:
        return [full]
    header_str = "\n".join(header)
    chunks: list[str] = []
    cur_rows: list[str] = []
    cur_len = len(header_str)
    for r in rows:
        add_len = len(r) + 1
        if cur_rows and cur_len + add_len > max_chars:
            chunks.append(header_str + "\n" + "\n".join(cur_rows))
            cur_rows = [r]
            cur_len = len(header_str) + add_len
        else:
            cur_rows.append(r)
            cur_len += add_len
    if cur_rows:
        chunks.append(header_str + "\n" + "\n".join(cur_rows))
    return chunks


def build_chunks_and_toc(
    doc_id: str,
    parsed: ParsedDoc,
    asset_key_to_id: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    asset_key_to_id = asset_key_to_id or {}
    raw_chunks: list[dict[str, Any]] = []

    cur_hp: list[str] | None = None
    cur_texts: list[str] = []
    cur_len = 0
    cur_pmin: int | None = None
    cur_pmax: int | None = None
    cur_assets: list[str] = []

    def flush() -> None:
        nonlocal cur_hp, cur_texts, cur_len, cur_pmin, cur_pmax, cur_assets
        if not cur_texts:
            return
        body = "\n\n".join(cur_texts).strip()
        if body:
            rec: dict[str, Any] = {
                "heading_path": list(cur_hp or []),
                "text": body,
                "linked_asset_ids": list(dict.fromkeys(cur_assets)),
                "char_len": len(body),
            }
            if cur_pmin is not None:
                rec["page_range"] = [cur_pmin, cur_pmax if cur_pmax is not None else cur_pmin]
            raw_chunks.append(rec)
        cur_texts = []
        cur_len = 0
        cur_pmin = None
        cur_pmax = None
        cur_assets = []

    for blk in parsed.blocks:
        hp = list(blk.heading_path)
        mapped_assets = [asset_key_to_id[k] for k in blk.asset_keys if k in asset_key_to_id]
        if blk.kind == "table" and blk.table_header:
            flush()
            for piece in _split_table_block(blk):
                rec = {
                    "heading_path": hp,
                    "text": piece,
                    "linked_asset_ids": list(dict.fromkeys(mapped_assets)),
                    "char_len": len(piece),
                }
                if blk.page_no is not None:
                    rec["page_range"] = [blk.page_no, blk.page_no]
                raw_chunks.append(rec)
            cur_hp = hp
            continue

        pieces = _split_long_paragraph(blk.text)
        for piece in pieces:
            if cur_hp is not None and hp != cur_hp:
                flush()
            if cur_len + len(piece) > TARGET_CHUNK_CHARS and cur_texts:
                flush()
            cur_hp = hp
            cur_texts.append(piece)
            cur_len += len(piece) + 2
            if blk.page_no is not None:
                cur_pmin = blk.page_no if cur_pmin is None else min(cur_pmin, blk.page_no)
                cur_pmax = blk.page_no if cur_pmax is None else max(cur_pmax, blk.page_no)
            cur_assets.extend(mapped_assets)
    flush()

    ids = assign_chunk_ids(doc_id, [(c["text"], c["heading_path"]) for c in raw_chunks])
    chunks: list[dict[str, Any]] = []
    for seq, (cid, c) in enumerate(zip(ids, raw_chunks), start=1):
        entry: dict[str, Any] = {
            "chunk_id": cid,
            "doc_id": doc_id,
            "seq": seq,
            "heading_path": c["heading_path"],
            "text": c["text"],
            "linked_asset_ids": c["linked_asset_ids"],
            "char_len": c["char_len"],
        }
        if "page_range" in c:
            entry["page_range"] = c["page_range"]
        chunks.append(entry)

    # Build TOC preserving heading appearance order, aggregating subtree stats
    seen_paths: list[tuple[int, list[str]]] = []
    seen_keys: set[tuple[str, ...]] = set()
    for lvl, hp in parsed.headings:
        key = tuple(hp)
        if key and key not in seen_keys:
            seen_keys.add(key)
            seen_paths.append((lvl, list(hp)))
    for c in chunks:
        hp = c["heading_path"]
        for k in range(1, len(hp) + 1):
            sub = hp[:k]
            key = tuple(sub)
            if key not in seen_keys:
                seen_keys.add(key)
                seen_paths.append((k, sub))

    toc: list[dict[str, Any]] = []
    for lvl, hp in seen_paths:
        plen = len(hp)
        matching = [c for c in chunks if c["heading_path"][:plen] == hp]
        char_count = sum(c["char_len"] for c in matching)
        chunk_count = len(matching)
        asset_ids = {aid for c in matching for aid in c["linked_asset_ids"]}
        toc.append(
            {
                "heading_path": hp,
                "level": lvl,
                "char_count": char_count,
                "chunk_count": chunk_count,
                "asset_count": len(asset_ids),
            }
        )
    return chunks, toc
