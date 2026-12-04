"""Local hybrid search index (.kb/sources/index.sqlite, spec 4.5).

* Full-text: FTS5 with ``unicode61`` tokenizer fed by :func:`fts_tokenize`
  (overlapping CJK bigrams + Latin word tokens).
* Vector: tries ``sqlite-vec`` if installed & loadable; falls back cleanly to
  NumPy exact cosine similarity over BLOB float32 vectors stored in ``chunk_vectors``.
* Records ``embedding_model_id`` and ``dim`` in ``index_meta``; invalidates vectors
  whenever the configured embedding model changes.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Iterable

import numpy as np

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core.normalize import fts_tokenize, text_similarity


class SearchIndex:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._sqlite_vec_available: bool | None = None

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        if self._sqlite_vec_available is None:
            self._sqlite_vec_available = self._try_load_sqlite_vec(conn)
        elif self._sqlite_vec_available:
            self._try_load_sqlite_vec(conn)
        self._ensure_schema(conn)
        return conn

    @staticmethod
    def _try_load_sqlite_vec(conn: sqlite3.Connection) -> bool:
        try:
            import sqlite_vec  # type: ignore

            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            return True
        except Exception:
            return False

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunks_store (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                heading_str TEXT NOT NULL,
                raw_text TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                chunk_id UNINDEXED,
                doc_id UNINDEXED,
                heading_tokens,
                body_tokens,
                tokenize = 'unicode61'
            );
            CREATE TABLE IF NOT EXISTS chunk_vectors (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL,
                model_id TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vec BLOB NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO index_meta(key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,),
        )
        conn.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM index_meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            conn.commit()

    def index_doc_chunks(self, doc_id: str, chunks: Iterable[dict]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM chunks_store WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM chunk_vectors WHERE doc_id = ?", (doc_id,))
            for c in chunks:
                cid = c["chunk_id"]
                hp_str = " / ".join(c.get("heading_path") or [])
                txt = c.get("text") or ""
                conn.execute(
                    "INSERT INTO chunks_store(chunk_id, doc_id, heading_str, raw_text) VALUES (?, ?, ?, ?)",
                    (cid, doc_id, hp_str, txt),
                )
                conn.execute(
                    "INSERT INTO chunks_fts(chunk_id, doc_id, heading_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                    (cid, doc_id, fts_tokenize(hp_str), fts_tokenize(txt)),
                )
            conn.commit()

    def upsert_vectors(self, doc_id: str, model_id: str, vectors: dict[str, np.ndarray]) -> None:
        if not vectors:
            return
        with self._lock, self._connect() as conn:
            cur_model = conn.execute("SELECT value FROM index_meta WHERE key = 'embedding_model_id'").fetchone()
            if cur_model and cur_model["value"] != model_id:
                conn.execute("DELETE FROM chunk_vectors")
            first_vec = next(iter(vectors.values()))
            dim = int(first_vec.shape[-1])
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES ('embedding_model_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (model_id,),
            )
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES ('dim', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(dim),),
            )
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES ('vectors_valid', '1') "
                "ON CONFLICT(key) DO UPDATE SET value = '1'"
            )
            for cid, vec in vectors.items():
                arr = np.asarray(vec, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if norm > 0:
                    arr = arr / norm
                conn.execute(
                    "INSERT INTO chunk_vectors(chunk_id, doc_id, model_id, dim, vec) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(chunk_id) DO UPDATE SET model_id=excluded.model_id, dim=excluded.dim, vec=excluded.vec",
                    (cid, doc_id, model_id, dim, arr.tobytes()),
                )
            conn.commit()

    def invalidate_vectors(self, new_model_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM chunk_vectors")
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES ('embedding_model_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (new_model_id,),
            )
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES ('vectors_valid', '0') "
                "ON CONFLICT(key) DO UPDATE SET value = '0'"
            )
            conn.commit()

    def bm25_search(self, query: str, limit: int = 20, doc_ids: list[str] | None = None) -> list[tuple[str, float]]:
        tokens = fts_tokenize(query).split()
        if not tokens:
            return []
        # Deduplicate while keeping order, cap query length
        uniq = list(dict.fromkeys(tokens))[:32]
        match_expr = " OR ".join(f'"{t}"' for t in uniq if t)
        if not match_expr:
            return []
        with self._lock, self._connect() as conn:
            if doc_ids:
                placeholders = ",".join("?" for _ in doc_ids)
                rows = conn.execute(
                    f"SELECT chunk_id, -bm25(chunks_fts, 1.0, 1.0, 2.0, 1.0) AS score "
                    f"FROM chunks_fts WHERE chunks_fts MATCH ? AND doc_id IN ({placeholders}) "
                    f"ORDER BY score DESC LIMIT ?",
                    (match_expr, *doc_ids, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT chunk_id, -bm25(chunks_fts, 1.0, 1.0, 2.0, 1.0) AS score "
                    "FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY score DESC LIMIT ?",
                    (match_expr, limit),
                ).fetchall()
        return [(r["chunk_id"], float(r["score"])) for r in rows]

    def vector_search(
        self,
        query_vec: np.ndarray,
        limit: int = 20,
        doc_ids: list[str] | None = None,
    ) -> list[tuple[str, float]]:
        q = np.asarray(query_vec, dtype=np.float32)
        qnorm = float(np.linalg.norm(q))
        if qnorm <= 0:
            return []
        q = q / qnorm
        with self._lock, self._connect() as conn:
            valid = conn.execute("SELECT value FROM index_meta WHERE key = 'vectors_valid'").fetchone()
            if valid and valid["value"] == "0":
                return []
            if doc_ids:
                placeholders = ",".join("?" for _ in doc_ids)
                rows = conn.execute(
                    f"SELECT chunk_id, dim, vec FROM chunk_vectors WHERE doc_id IN ({placeholders})",
                    tuple(doc_ids),
                ).fetchall()
            else:
                rows = conn.execute("SELECT chunk_id, dim, vec FROM chunk_vectors").fetchall()
        if not rows:
            return []
        dim = int(rows[0]["dim"])
        if dim != q.shape[-1]:
            return []
        cids = [r["chunk_id"] for r in rows]
        mat = np.frombuffer(b"".join(r["vec"] for r in rows), dtype=np.float32).reshape(len(rows), dim)
        sims = mat @ q
        order = np.argsort(-sims)[:limit]
        return [(cids[int(i)], float(sims[int(i)])) for i in order]

    def hybrid_search(
        self,
        query: str,
        limit: int = 20,
        query_vec: np.ndarray | None = None,
        doc_ids: list[str] | None = None,
    ) -> list[tuple[str, float]]:
        bm25_hits = self.bm25_search(query, limit=limit * 2, doc_ids=doc_ids)
        if query_vec is None:
            if bm25_hits:
                return bm25_hits[:limit]
            # Fallback substring / bigram scan when query has no FTS hits
            with self._lock, self._connect() as conn:
                rows = conn.execute("SELECT chunk_id, raw_text FROM chunks_store").fetchall()
            scored = [(r["chunk_id"], text_similarity(query, r["raw_text"])) for r in rows]
            scored = [x for x in scored if x[1] > 0]
            scored.sort(key=lambda x: x[1], reverse=True)
            return scored[:limit]

        vec_hits = self.vector_search(query_vec, limit=limit * 2, doc_ids=doc_ids)
        if not vec_hits:
            return bm25_hits[:limit]
        # Reciprocal Rank Fusion (RRF)
        scores: dict[str, float] = {}
        for rank, (cid, _) in enumerate(bm25_hits, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (60.0 + rank)
        for rank, (cid, _) in enumerate(vec_hits, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (60.0 + rank)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        return ranked[:limit]
