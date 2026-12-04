"""Atomic JSON / JSONL persistence (spec 1.2 #9: temp file + atomic rename)."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable

from knowledge_forge import SCHEMA_VERSION


def dumps(obj: Any, indent: int | None = None) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        last_err: Exception | None = None
        for _ in range(50):  # Windows: target may be briefly locked by a reader
            try:
                os.replace(tmp, path)
                return
            except PermissionError as e:  # pragma: no cover - timing dependent
                last_err = e
                time.sleep(0.02)
        raise last_err  # type: ignore[misc]
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:  # pragma: no cover
                pass


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def write_json(path: Path, obj: dict, add_schema: bool = True) -> None:
    if add_schema and isinstance(obj, dict) and "schema_version" not in obj:
        obj = {"schema_version": SCHEMA_VERSION, **obj}
    atomic_write_text(path, dumps(obj, indent=2) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_jsonl(path: Path, records: Iterable[dict], kind: str = "") -> None:
    header = {"schema_version": SCHEMA_VERSION}
    if kind:
        header["kind"] = kind
    lines = [dumps(header)]
    lines.extend(dumps(r) for r in records)
    atomic_write_text(path, "\n".join(lines) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    """Read records (the schema header line is skipped)."""
    path = Path(path)
    if not path.exists():
        return []
    out: list[dict] = []
    with open(path, "r", encoding="utf-8") as f:
        first = True
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if first:
                first = False
                if isinstance(rec, dict) and set(rec.keys()) <= {"schema_version", "kind"} and "schema_version" in rec:
                    continue
            out.append(rec)
    return out


def jsonl_schema_version(path: Path) -> str | None:
    path = Path(path)
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rec = json.loads(line)
                return rec.get("schema_version") if isinstance(rec, dict) else None
    return None


def append_jsonl(path: Path, record: dict, kind: str = "") -> None:
    """Append via rewrite (atomic). Files appended this way are small (ledger/feedback/pinned)."""
    records = read_jsonl(path)
    records.append(record)
    write_jsonl(path, records, kind=kind)
