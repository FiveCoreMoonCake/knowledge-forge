"""Project workspace (.kb/) access. Only the daemon process instantiates writers (spec 1.2 #9)."""

from __future__ import annotations

import datetime as _dt
import os
import threading
from pathlib import Path
from typing import Any

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.core.ids import random_short

SUPPORTED_SCHEMA_VERSIONS = {SCHEMA_VERSION}

PROJECT_STAGES = [
    "INIT",
    "INGESTING",
    "INGESTED",
    "PLAN_CONFIRMED",
    "EXTRACTING",
    "TREE_DRAFTED",
    "AWAITING_TREE_REVIEW",
    "TREE_APPROVED",
]


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def find_project_root(start: Path) -> Path | None:
    cur = Path(start).resolve()
    for p in [cur, *cur.parents]:
        if (p / ".kb" / "project.json").exists():
            return p
    return None


class Workspace:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.kb = self.root / ".kb"
        self.lock = threading.RLock()
        self._chunk_cache: dict[str, tuple[float, list[dict]]] = {}
        # test hooks
        self.debug_ingest_delay: float = 0.0

    # ------------------------------------------------------------------ paths
    @property
    def project_path(self) -> Path:
        return self.kb / "project.json"

    def p(self, *parts: str) -> Path:
        return self.kb.joinpath(*parts)

    def doc_dir(self, doc_id: str) -> Path:
        return self.kb / "sources" / doc_id

    def artifact_dir(self, artifact_id: str) -> Path:
        return self.kb / "artifacts" / artifact_id

    def review_dir(self, review_id: str) -> Path:
        return self.kb / "reviews" / review_id

    @property
    def initialized(self) -> bool:
        return self.project_path.exists()

    # ------------------------------------------------------------ path policy
    def resolve_inside(self, rel_or_abs: str) -> Path:
        """Resolve a tool-supplied path; must stay inside project_root (symlinks resolved)."""
        if not isinstance(rel_or_abs, str) or not rel_or_abs.strip():
            raise KBError("INVALID_INPUT", "path must be a non-empty string")
        p = Path(rel_or_abs)
        if not p.is_absolute():
            p = self.root / p
        try:
            resolved = p.resolve(strict=False)
        except OSError as e:  # pragma: no cover
            raise KBError("PATH_NOT_ALLOWED", f"cannot resolve path: {e}")
        root = self.root
        try:
            resolved.relative_to(root)
        except ValueError:
            raise KBError(
                "PATH_NOT_ALLOWED",
                "path is outside project_root",
                hint="请先把项目外的文件复制到 raw_materials/ 目录，再用相对路径调用 kb_ingest",
            )
        if resolved == self.kb or self.kb in resolved.parents:
            raise KBError("PATH_NOT_ALLOWED", "paths inside .kb/ are not accepted")
        return resolved

    def rel(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root).as_posix()

    # ---------------------------------------------------------------- project
    def require_init(self) -> None:
        if not self.initialized:
            raise KBError("NOT_INITIALIZED", "project is not initialized", hint="kb_init")

    def check_schema(self) -> None:
        """Called at daemon start: refuse unsupported schema versions."""
        if not self.initialized:
            return
        proj = jsonio.read_json(self.project_path, {})
        v = proj.get("schema_version")
        if v not in SUPPORTED_SCHEMA_VERSIONS:
            raise KBError(
                "SCHEMA_VERSION_UNSUPPORTED",
                f"workspace schema_version {v!r} is not supported (supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)})",
                hint="升级 knowledge-forge（uv tool upgrade knowledge-forge）",
            )

    def load_project(self) -> dict:
        self.require_init()
        return jsonio.read_json(self.project_path)

    def save_project(self, proj: dict) -> None:
        proj["updated_at"] = now_iso()
        proj["schema_version"] = SCHEMA_VERSION
        jsonio.write_json(self.project_path, proj)

    def stage(self) -> str:
        return self.load_project()["stage"]

    def set_stage(self, stage: str) -> None:
        assert stage in PROJECT_STAGES, stage
        with self.lock:
            proj = self.load_project()
            proj["stage"] = stage
            self.save_project(proj)

    # --------------------------------------------------------------- counters
    def next_seq(self, prefix: str, width: int = 4) -> str:
        """Monotonic per-project sequence ids: job_0012, rv_0003, b_0007, pr_0005."""
        with self.lock:
            path = self.p("counters.json")
            data = jsonio.read_json(path, {}) or {}
            n = int(data.get(prefix, 0)) + 1
            data[prefix] = n
            jsonio.write_json(path, data)
            return f"{prefix}_{n:0{width}d}"

    def new_random_id(self, prefix: str, length: int = 6) -> str:
        """Random short id never reused within the project (issued ids are persisted)."""
        with self.lock:
            path = self.p("knowledge", "issued_ids.json")
            data = jsonio.read_json(path, {}) or {}
            issued = set(data.get("ids", []))
            while True:
                cand = random_short(prefix, length)
                if cand not in issued:
                    break
            issued.add(cand)
            data["ids"] = sorted(issued)
            jsonio.write_json(path, data)
            return cand

    # ----------------------------------------------------------------- config
    def read_config(self, name: str, default: Any = None) -> Any:
        return jsonio.read_json(self.p("config", name), default)

    def write_config(self, name: str, data: dict) -> None:
        jsonio.write_json(self.p("config", name), data)

    # ---------------------------------------------------------------- sources
    def manifest(self, doc_id: str) -> dict | None:
        return jsonio.read_json(self.doc_dir(doc_id) / "manifest.json")

    def chunks(self, doc_id: str) -> list[dict]:
        path = self.doc_dir(doc_id) / "chunks.jsonl"
        if not path.exists():
            return []
        mtime = path.stat().st_mtime_ns
        cached = self._chunk_cache.get(doc_id)
        if cached and cached[0] == mtime:
            return cached[1]
        recs = jsonio.read_jsonl(path)
        self._chunk_cache[doc_id] = (mtime, recs)
        return recs

    def chunk_map(self, doc_id: str) -> dict[str, dict]:
        return {c["chunk_id"]: c for c in self.chunks(doc_id)}

    def get_chunk(self, chunk_id: str) -> dict | None:
        doc_id = chunk_id.split("#", 1)[0]
        return self.chunk_map(doc_id).get(chunk_id)

    def retired_chunk_ids(self, doc_id: str) -> set[str]:
        m = self.manifest(doc_id) or {}
        return set(m.get("retired_chunk_ids", []))

    def assets_meta(self, doc_id: str) -> list[dict]:
        data = jsonio.read_json(self.doc_dir(doc_id) / "assets" / "assets_meta.json", None)
        if not data:
            return []
        return data.get("assets", [])

    def all_assets(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        proj = self.load_project()
        for s in proj.get("sources", []):
            for a in self.assets_meta(s["doc_id"]):
                out[a["asset_id"]] = a
        return out

    def doc_title(self, doc_id: str) -> str:
        proj = self.load_project()
        for s in proj.get("sources", []):
            if s["doc_id"] == doc_id:
                return s["file_name"]
        return doc_id

    def source_entry(self, doc_id: str) -> dict | None:
        for s in self.load_project().get("sources", []):
            if s["doc_id"] == doc_id:
                return s
        return None

    # -------------------------------------------------------------- knowledge
    def load_tree(self) -> dict | None:
        return jsonio.read_json(self.p("knowledge", "knowledge_tree.json"))

    def save_tree(self, tree: dict) -> None:
        jsonio.write_json(self.p("knowledge", "knowledge_tree.json"), tree)

    def load_atoms(self) -> dict[str, dict]:
        return {a["atom_id"]: a for a in jsonio.read_jsonl(self.p("knowledge", "atoms.jsonl"))}

    def save_atoms(self, atoms: dict[str, dict]) -> None:
        jsonio.write_jsonl(self.p("knowledge", "atoms.jsonl"), list(atoms.values()), kind="atoms")

    # --------------------------------------------------------------- creation
    def create(self, title: str) -> dict:
        self.kb.mkdir(parents=True, exist_ok=True)
        for d in ["config", "runtime", "jobs", "ledger", "sources", "extraction/doc_atoms", "knowledge", "reviews", "artifacts", "feedback"]:
            (self.kb / d).mkdir(parents=True, exist_ok=True)
        (self.root / "raw_materials").mkdir(exist_ok=True)
        jsonio.atomic_write_text(self.kb / ".gitignore", "runtime/\n")
        proj = {
            "schema_version": SCHEMA_VERSION,
            "project_id": "p_" + os.urandom(4).hex(),
            "title": title or self.root.name,
            "user_intent_summary": "",
            "scenario_mode": "teaching_exam",
            "target_audience": "",
            "planned_artifacts": [],
            "stage": "INIT",
            "sources": [],
            "updated_at": now_iso(),
        }
        jsonio.write_json(self.project_path, proj)
        return proj
