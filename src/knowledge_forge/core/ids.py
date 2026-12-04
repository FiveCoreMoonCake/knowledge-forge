"""Stable identifiers (spec 3.0)."""

from __future__ import annotations

import hashlib
import json
import secrets
import string

from knowledge_forge.core.normalize import normalize_text


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def doc_id_from_hash(content_hash: str) -> str:
    return "d_" + content_hash[:8]


def _heading_key(heading_path: list[str]) -> str:
    return json.dumps(list(heading_path), ensure_ascii=False, separators=(",", ":"))


def chunk_id_base(doc_id: str, text: str, heading_path: list[str]) -> str:
    digest = sha256_hex(normalize_text(text) + _heading_key(heading_path))[:8]
    return f"{doc_id}#c_{digest}"


def assign_chunk_ids(doc_id: str, items: list[tuple[str, list[str]]]) -> list[str]:
    """Assign chunk ids in reading order; in-document collisions get -2, -3 …"""
    seen: dict[str, int] = {}
    out: list[str] = []
    for text, hp in items:
        base = chunk_id_base(doc_id, text, hp)
        n = seen.get(base, 0) + 1
        seen[base] = n
        out.append(base if n == 1 else f"{base}-{n}")
    return out


def asset_id(doc_id: str, image_bytes: bytes) -> str:
    return f"{doc_id}#a_{sha256_hex(image_bytes)[:8]}"


def atom_id(atom_type: str, title: str, first_chunk_id: str) -> str:
    return "at_" + sha256_hex(atom_type + normalize_text(title) + first_chunk_id)[:10]


_ALPHABET = string.ascii_lowercase + string.digits


def random_short(prefix: str, length: int = 6) -> str:
    return prefix + "".join(secrets.choice(_ALPHABET) for _ in range(length))


def doc_id_of_chunk(chunk_id: str) -> str:
    return chunk_id.split("#", 1)[0]
