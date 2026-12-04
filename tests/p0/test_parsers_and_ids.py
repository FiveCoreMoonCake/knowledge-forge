"""Phase 0 deterministic checks: heading hierarchy regression (MD/DOCX/PDF), stable chunk_ids, FTS5."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from knowledge_forge.core.normalize import normalize_compat_chars
from knowledge_forge.engine import KBEngine
from tests.conftest import FIXTURES_DIR
from tests.helpers.fixture_factory import build_sample_docx, build_sample_pdf

pytestmark = pytest.mark.p0


def test_heading_hierarchy_regression_md_docx_pdf(engine: KBEngine, project_dir: Path):
    expected = [
        (int(lvl), list(hp))
        for lvl, hp in json.loads((FIXTURES_DIR / "expected_headings.json").read_text(encoding="utf-8"))["expected_toc_paths"]
    ]
    docx_p = build_sample_docx(project_dir / "raw_materials" / "sample_network.docx")
    pdf_p = build_sample_pdf(project_dir / "raw_materials" / "sample_network.pdf")

    assert engine.dispatch("kb_init", {"title": "Heading Regression"})["ok"]
    ing = engine.dispatch(
        "kb_ingest",
        {
            "files": [
                {"path": "raw_materials/sample_network.md"},
                {"path": f"raw_materials/{docx_p.name}"},
                {"path": f"raw_materials/{pdf_p.name}"},
            ]
        },
    )
    assert ing["ok"], ing
    docs = ing["data"]["documents"]
    assert len(docs) == 3

    for d in docs:
        toc_res = engine.dispatch("kb_get_toc", {"doc_id": d["doc_id"], "max_depth": 6})
        assert toc_res["ok"], toc_res
        got = [(int(e["level"]), list(e["heading_path"])) for e in toc_res["data"]["toc"]]
        assert got == expected, f"Mismatch for {d['file_name']}: {got} != {expected}"


def test_repeat_ingest_unchanged_file_chunk_id_retention_100_percent(engine: KBEngine, project_dir: Path):
    assert engine.dispatch("kb_init", {})["ok"]
    r1 = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})
    assert r1["ok"]
    doc_id = r1["data"]["documents"][0]["doc_id"]
    chunks_1 = [c["chunk_id"] for c in engine.ws.chunks(doc_id)]
    assert len(chunks_1) >= 4

    # Re-ingest the exact same unchanged file (even after clearing in-memory cache and forcing re-parse check)
    r2 = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})
    assert r2["ok"]
    assert r2["data"]["documents"][0]["doc_id"] == doc_id
    chunks_2 = [c["chunk_id"] for c in engine.ws.chunks(doc_id)]
    assert chunks_2 == chunks_1

    # Also verify fresh workspace parse yields 100% identical chunk_ids
    from knowledge_forge.parsing import parse_file
    from knowledge_forge.parsing.chunker import build_chunks_and_toc

    parsed = parse_file(project_dir / "raw_materials" / "sample_network.md")
    fresh_chunks, _ = build_chunks_and_toc(doc_id, parsed)
    assert [c["chunk_id"] for c in fresh_chunks] == chunks_1


def test_fts5_cjk_bigram_search_and_compat_chars(engine: KBEngine):
    # Ported normalize_compat_chars: Kangxi radicals U+2F00..2FDF & CJK compat ideographs U+F900..FAFF -> standard CJK
    assert normalize_compat_chars("\u2f00\u2f24\uf900") == "一大豈"

    assert engine.dispatch("kb_init", {})["ok"]
    assert engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})["ok"]

    res = engine.dispatch("kb_inspect_chunks", {"query": "布隆过滤器 穿透"})
    assert res["ok"]
    assert res["content_trust"] == "untrusted_source"
    texts = [c["text"] for c in res["data"]["chunks"]]
    assert any("布隆过滤器" in t for t in texts)
