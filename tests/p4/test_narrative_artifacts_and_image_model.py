"""Phase 4 deterministic checks (spec 3.5.1, 5.4, 5.5, 9.1, 9.2):
1) One approved KnowledgeTree (without re-extraction) drives all 4 narrative artifact kinds:
   `lesson_plan`, `slides`, `video_script`, and `copywriting`.
2) Pass and fail test cases for every Section 3.5.1 narrative Linter rule (including configurable
   `.kb/config/narrative_limits.json`, linked exam verification, structural-item ungrounded data guard,
   View 3 storyboard card reorder + asset drag-binding ReviewDiff).
3) Compiled `.docx` and `.pptx` files open cleanly via `python-docx` / `python-pptx`, with exact
   slide/segment counts matching `draft.json`, speaker notes & provenance appendices, 18pt shrink/overflow
   protection, and user `.kb/config/templates/*.pptx` custom template layout matching + fallback.
4) Section 5.5 `image_model` redraw method against local `MockOpenAIServer`: rejects exact-numeric charts,
   logs CNY cost to `ledger/usage.jsonl`, enforces View 1 side-by-side approval gate (`pending` never enters
   exported `.pptx`, `approved` embeds cleanly)."""

from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

import docx
import httpx
import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches as PptInches

from knowledge_forge.core import jsonio
from knowledge_forge.daemon import DaemonState, create_app
from knowledge_forge.secrets_store import store_secret
from knowledge_forge.workspace import Workspace
from tests.helpers.mock_openai_server import MockOpenAIServer

pytestmark = pytest.mark.p4


def _count_zip_media(path: Path, prefix: str) -> list[bytes]:
    with zipfile.ZipFile(str(path), "r") as zf:
        names = sorted(n for n in zf.namelist() if n.startswith(prefix))
        return [zf.read(n) for n in names]


def _make_illustrated_docx(path: Path) -> None:
    doc = docx.Document()
    doc.add_heading("第1章 TCP 拥塞控制机制", level=1)
    doc.add_paragraph(
        "TCP 慢启动阶段每经过一个往返时间 RTT 将拥塞窗口 cwnd 翻倍增长，直至达到慢启动阈值 ssthresh 后切换为拥塞避免线性增长。"
    )
    im = Image.new("RGB", (320, 200), (242, 246, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([20, 20, 300, 180], outline=(30, 64, 175), width=3)
    d.text((60, 90), "Congestion Window Concept", fill=(15, 23, 42))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    buf.seek(0)
    doc.add_picture(buf, width=docx.shared.Inches(3.0))
    doc.add_paragraph("图 1-1 TCP 拥塞窗口阶段演化概念图")

    doc.add_heading("第2章 快重传与快恢复", level=1)
    doc.add_paragraph(
        "当发送方连续收到 3 个重复确认 ACK 时，无需等待重传计时器超时即可立即重传丢失报文段，并将 ssthresh 减半后进入快恢复。"
    )
    doc.save(str(path))


def test_single_tree_drives_all_four_narrative_artifacts_and_linter_rules(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KB_USER_HOME", str(tmp_path / "kf_home"))
    pdir = tmp_path / "p4_narrative_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    _make_illustrated_docx(raw / "tcp_course.docx")

    ws = Workspace(pdir)
    state = DaemonState(ws, token="p4_tok", port=18941)
    state.engine.studio_enabled = True
    eng = state.engine

    assert eng.dispatch("kb_init", {"title": "计算机网络：拥塞控制专题课"})["ok"]
    ing = eng.dispatch(
        "kb_ingest",
        {"files": [{"path": "raw_materials/tcp_course.docx", "role": "primary_backbone"}]},
    )
    assert ing["ok"]
    doc_id = ing["data"]["documents"][0]["doc_id"]
    chunks = ws.chunks(doc_id)
    assert len(chunks) >= 2
    c1, c2 = chunks[0], chunks[1]
    assets = ws.assets_meta(doc_id)
    assert len(assets) == 1
    orig_aid = assets[0]["asset_id"]

    # Confirm plan with all polymorphic artifacts
    assert eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "一套知识树同时衍生随堂题、45分钟教案、6页课件、60秒视频稿与公众号科普文案",
            "scenario_mode": "hybrid",
            "target_audience": "计算机专业大二本科生",
            "planned_artifacts": ["exam", "lesson_plan", "slides", "video_script", "copywriting"],
            "plan": {
                "doc_roles": {doc_id: "primary_backbone"},
                "focus_atom_types": ["concept_rule", "mechanism_process", "contrast_conflict"],
            },
        },
    )["ok"]

    ext = eng.dispatch("kb_run_extraction", {})
    batches_before = jsonio.read_jsonl(ws.p("extraction", "batches.jsonl"))
    for bid in ext["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        atoms = []
        for idx, ch in enumerate(bd["chunks"]):
            atoms.append(
                {
                    "type": "mechanism_process" if idx == 0 else "contrast_conflict",
                    "title": " / ".join(ch["heading_path"]) or f"核心机制_{idx}",
                    "content": ch["text"],
                    "source_refs": [
                        {
                            "doc_id": doc_id,
                            "doc_title": "tcp_course.docx",
                            "chunk_ids": [ch["chunk_id"]],
                            "quotes": [{"chunk_id": ch["chunk_id"], "text": ch["text"][:32]}],
                        }
                    ],
                }
            )
        assert eng.dispatch("kb_save_atoms", {"batch_id": bid, "atoms": atoms})["ok"]

    assert eng.dispatch("kb_build_tree_draft", {})["ok"]
    tree_data = eng.dispatch("kb_get_tree", {"depth": 2})["data"]
    n1 = tree_data["nodes"][0]["node_id"]
    n2 = tree_data["nodes"][-1]["node_id"]
    rv_tree = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})["data"]["review_id"]
    assert eng.dispatch("kb_collect_feedback", {"review_id": rv_tree, "force_confirm": True})["ok"]
    approved_tree_version = ws.load_tree()["version"]
    extraction_mtime_snapshot = (ws.p("extraction", "batches.jsonl")).stat().st_mtime_ns

    ref1 = [
        {
            "doc_id": doc_id,
            "doc_title": "tcp_course.docx",
            "chunk_ids": [c1["chunk_id"]],
            "quotes": [{"chunk_id": c1["chunk_id"], "text": c1["text"][:28]}],
        }
    ]
    ref2 = [
        {
            "doc_id": doc_id,
            "doc_title": "tcp_course.docx",
            "chunk_ids": [c2["chunk_id"]],
            "quotes": [{"chunk_id": c2["chunk_id"], "text": c2["text"][:28]}],
        }
    ]

    # Set project figure policy explicitly to 'original' for deterministic multi-artifact verification
    assert eng.dispatch("kb_set_figure_policy", {"policy": "original"})["ok"]

    # -------------------------------------------------------------------------
    # 0. Build a small Exam artifact first (first in STAGED to test fail-gate, then VERIFIED)
    # -------------------------------------------------------------------------
    bp_exam = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 1,
                "cells": [{"node_id": n1, "item_type": "single_choice", "difficulty": "easy", "count": 1}],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    exam_id = bp_exam["data"]["artifact_id"]
    rv_ebp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": exam_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_ebp, "force_confirm": True})
    st_exam = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": exam_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "q_quiz_01",
                    "type": "single_choice",
                    "stem": "TCP 慢启动阶段每经过一个 RTT 后拥塞窗口如何变化？",
                    "options": [{"key": "A", "text": "翻倍增长"}, {"key": "B", "text": "减半"}],
                    "answer": "A",
                    "explanation": "慢启动阶段每经过一个 RTT 将 cwnd 翻倍。",
                    "difficulty": "easy",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                }
            ],
        },
    )
    assert st_exam["ok"] and st_exam["data"]["artifact_state"] == "STAGED"

    # =========================================================================
    # 1. LESSON PLAN (`lesson_plan`) — Linter Fail/Pass + Linked Quiz + .docx/.md
    # =========================================================================
    # Fail case: linking an exam that is only STAGED (not yet VERIFIED) MUST fail!
    bad_lp_bp = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "lesson_plan",
            "blueprint": {
                "audience": "大二本科生",
                "goal": "掌握 TCP 慢启动与快重传机制",
                "budget": {"unit": "minutes", "total": 45},
                "linked_exam_artifact_id": exam_id,
                "sections": [
                    {"section_id": "s_obj", "title": "教学目标", "role": "objectives", "node_ids": [n1], "budget": 5},
                    {"section_id": "s_new", "title": "核心新授", "role": "new_content", "node_ids": [n1, n2], "budget": 25},
                    {"section_id": "s_prac", "title": "随堂测验", "role": "practice", "node_ids": [n1], "budget": 10},
                    {"section_id": "s_sum", "title": "课堂小结", "role": "summary", "node_ids": [n2], "budget": 5},
                ],
            },
        },
    )
    assert not bad_lp_bp["ok"] and bad_lp_bp["error"]["code"] == "INVALID_INPUT"

    # Now verify exam_01 so it reaches VERIFIED
    sample_ids_exam = [s["item_id"] for s in st_exam["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": exam_id, "draft_version": st_exam["data"]["draft_version"], "reviewed_item_ids": sample_ids_exam},
    )["ok"]

    # Blueprint now succeeds with VERIFIED linked_exam_artifact_id
    ok_lp_bp = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "lesson_plan",
            "blueprint": {
                "audience": "大二本科生",
                "goal": "掌握 TCP 慢启动与快重传机制",
                "budget": {"unit": "minutes", "total": 45},
                "linked_exam_artifact_id": exam_id,
                "sections": [
                    {"section_id": "s_obj", "title": "教学目标", "role": "objectives", "node_ids": [n1], "budget": 5},
                    {"section_id": "s_new", "title": "核心新授", "role": "new_content", "node_ids": [n1, n2], "budget": 25},
                    {"section_id": "s_prac", "title": "随堂测验", "role": "practice", "node_ids": [n1], "budget": 10},
                    {"section_id": "s_sum", "title": "课堂小结", "role": "summary", "node_ids": [n2], "budget": 5},
                ],
            },
        },
    )
    assert ok_lp_bp["ok"]
    lp_id = ok_lp_bp["data"]["artifact_id"]
    rv_lp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": lp_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_lp, "force_confirm": True})

    # Fail cases on lesson_plan items:
    # (a) missing source_refs -> SOURCE_REF_MISSING (not persisted)
    # (b) invalid quote -> QUOTE_NOT_FOUND (not persisted)
    # (c) non-existent quiz_item_id -> STRUCTURE_INVALID (not persisted)
    # (d) missing required role 'summary' on whole draft -> STRUCTURE_INVALID hard_error, blocks kb_mark_verified!
    st_lp_fail = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": lp_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "ls_bad_noref",
                    "section_id": "s_obj",
                    "role": "objectives",
                    "title": "无溯源目标",
                    "minutes": 5,
                    "teacher_activity": "讲解目标",
                    "student_activity": "记录",
                    "key_points": ["慢启动"],
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": [],
                },
                {
                    "item_id": "ls_bad_quote",
                    "section_id": "s_obj",
                    "role": "objectives",
                    "title": "假引文目标",
                    "minutes": 5,
                    "teacher_activity": "讲解目标",
                    "student_activity": "记录",
                    "key_points": ["慢启动"],
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": [{"doc_id": doc_id, "chunk_ids": [c1["chunk_id"]], "quotes": [{"chunk_id": c1["chunk_id"], "text": "原文根本没有这句话"}]}],
                },
                {
                    "item_id": "ls_bad_quiz",
                    "section_id": "s_prac",
                    "role": "practice",
                    "title": "假测验题",
                    "minutes": 10,
                    "teacher_activity": "提问",
                    "student_activity": "作答",
                    "key_points": ["测验"],
                    "quiz_item_ids": ["q_nonexistent_999"],
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "ls_ok_obj",
                    "section_id": "s_obj",
                    "role": "objectives",
                    "title": "明确学习目标",
                    "minutes": 5,
                    "teacher_activity": "展示拥塞控制学习目标",
                    "student_activity": "对照预习提纲思考",
                    "key_points": ["理解 cwnd 与 ssthresh"],
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "ls_ok_new",
                    "section_id": "s_new",
                    "role": "new_content",
                    "title": "慢启动与快重传推演",
                    "minutes": 25,
                    "teacher_activity": "结合图示推导慢启动指数增长与 3 个重复 ACK 快重传",
                    "student_activity": "绘制窗口变化曲线",
                    "key_points": ["每 RTT 翻倍", "3 个重复 ACK 立即重传"],
                    "node_ids": [n1, n2],
                    "atom_ids": [],
                    "asset_ids": [orig_aid],
                    "source_refs": ref1 + ref2,
                },
            ],
        },
    )
    assert st_lp_fail["ok"]
    lp_codes = {f["code"] for f in st_lp_fail["data"]["findings"]}
    assert {"SOURCE_REF_MISSING", "QUOTE_NOT_FOUND", "STRUCTURE_INVALID"}.issubset(lp_codes)
    # Hard-error items were NEVER persisted to draft.json
    persisted_lp_ids = [it["item_id"] for it in jsonio.read_json(ws.artifact_dir(lp_id) / "draft.json")["items"]]
    assert persisted_lp_ids == ["ls_ok_obj", "ls_ok_new"]
    # Because 'summary' is still missing (whole-draft STRUCTURE_INVALID), kb_mark_verified MUST reject!
    mv_lp_fail = eng.dispatch(
        "kb_mark_verified",
        {
            "artifact_id": lp_id,
            "draft_version": st_lp_fail["data"]["draft_version"],
            "reviewed_item_ids": ["ls_ok_obj", "ls_ok_new"],
        },
    )
    assert not mv_lp_fail["ok"] and mv_lp_fail["error"]["code"] == "LINT_REJECTED"

    # Upsert remaining valid practice + summary segments -> all 4 sections covered within 10% budget
    st_lp_ok = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": lp_id,
            "mode": "upsert",
            "final": True,
            "items": [
                {
                    "item_id": "ls_ok_prac",
                    "section_id": "s_prac",
                    "role": "practice",
                    "title": "随堂即时检测",
                    "minutes": 10,
                    "teacher_activity": "投放单选题并讲解易错项",
                    "student_activity": "独立作答并举手反馈",
                    "key_points": ["慢启动倍增规律核验"],
                    "quiz_item_ids": ["q_quiz_01"],
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "ls_ok_sum",
                    "section_id": "s_sum",
                    "role": "summary",
                    "title": "四阶段状态机总结",
                    "minutes": 5,
                    "teacher_activity": "归纳慢启动、拥塞避免、快重传、快恢复转换条件",
                    "student_activity": "完善课堂思维导图",
                    "key_points": ["超时 vs 3 个重复 ACK"],
                    "node_ids": [n2],
                    "atom_ids": [],
                    "source_refs": ref2,
                },
            ],
        },
    )
    assert st_lp_ok["ok"]
    assert st_lp_ok["data"]["findings"] == []
    assert st_lp_ok["data"]["passed_count"] == 4
    lp_samples = [s["item_id"] for s in st_lp_ok["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": lp_id, "draft_version": st_lp_ok["data"]["draft_version"], "reviewed_item_ids": lp_samples},
    )["ok"]
    exp_lp = eng.dispatch("kb_compile_export", {"artifact_id": lp_id, "formats": ["docx", "md"]})
    assert exp_lp["ok"] and exp_lp["data"]["figure_report"]["embedded_original"] == 1

    lp_docx_path = ws.root / next(e["file_rel_path"] for e in exp_lp["data"]["exports"] if e["format"] == "docx")
    lp_doc = docx.Document(str(lp_docx_path))
    # Table 0 = header meta (2x2), Table 1 = lesson segments (1 header + 4 segment rows = 5), Table 2 = provenance (1 + 4 = 5)
    assert len(lp_doc.tables) == 3
    assert len(lp_doc.tables[1].rows) == 1 + 4
    assert len(lp_doc.tables[2].rows) == 1 + 4
    full_lp_txt = "\n".join(p.text for p in lp_doc.paragraphs)
    assert "仅供个人学习" in full_lp_txt
    assert "TCP 慢启动阶段每经过一个 RTT 后拥塞窗口如何变化？" in full_lp_txt

    # =========================================================================
    # 2. SLIDES (`slides`) — View 3 Storyboard Drag/Bind + Linter + .pptx + Custom Template
    # =========================================================================
    bp_sl = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "slides",
            "blueprint": {
                "audience": "大二本科生",
                "goal": "可视化讲解拥塞控制",
                "budget": {"unit": "slides", "total": 6},
                "sections": [
                    {"section_id": "sg_intro", "title": "开场导引", "role": "slide_group", "node_ids": [n1], "budget": 1},
                    {"section_id": "sg_fast", "title": "快重传机制", "role": "slide_group", "node_ids": [n2], "budget": 2},
                    {"section_id": "sg_slow", "title": "慢启动与图示", "role": "slide_group", "node_ids": [n1], "budget": 3},
                ],
            },
        },
    )
    assert bp_sl["ok"]
    sl_id = bp_sl["data"]["artifact_id"]

    # Open View 3 blueprint review and simulate user dragging `sg_slow` before `sg_fast` AND binding `orig_aid`!
    rv_sl_bp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": sl_id})
    assert rv_sl_bp["ok"] and "ott=" in rv_sl_bp["data"]["url"]

    async def _studio_reorder_and_bind():
        app = create_app(state)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18941") as client:
            r_auth = await client.get(rv_sl_bp["data"]["url"], follow_redirects=False)
            assert r_auth.status_code == 302
            r_upd = await client.post(
                "/api/studio/artifact/blueprint",
                json={
                    "artifact_id": sl_id,
                    "base_version": 1,
                    "blueprint": {
                        "sections": [
                            {"section_id": "sg_intro", "title": "开场导引", "role": "slide_group", "node_ids": [n1], "budget": 1},
                            {
                                "section_id": "sg_slow",
                                "title": "慢启动与图示",
                                "role": "slide_group",
                                "node_ids": [n1],
                                "asset_ids": [orig_aid],
                                "budget": 3,
                            },
                            {"section_id": "sg_fast", "title": "快重传机制", "role": "slide_group", "node_ids": [n2], "budget": 2},
                        ]
                    },
                },
            )
            assert r_upd.status_code == 200
            r_cfm = await client.post("/api/studio/review/confirm", json={"review_id": rv_sl_bp["data"]["review_id"]})
            assert r_cfm.status_code == 200

    asyncio.run(_studio_reorder_and_bind())
    fb_sl_bp = eng.dispatch("kb_collect_feedback", {"review_id": rv_sl_bp["data"]["review_id"]})
    assert fb_sl_bp["ok"]
    bp_changes = fb_sl_bp["data"]["diff"]["changes"]
    assert any(e["op"] == "move" for e in bp_changes["outline_edits"])
    assert bp_changes["asset_bindings"] == [{"card_id": "sg_slow", "asset_id": orig_aid, "op": "bind"}]

    # Fail cases for Slides Linter:
    # - structural cover smuggling ungrounded stats ("提升 95%") without source_refs -> STRUCTURE_INVALID
    # - two_column with only 1 column -> STRUCTURE_INVALID
    # - process without steps -> STRUCTURE_INVALID
    # - figure without asset_ids -> STRUCTURE_INVALID
    # - first slide not 'cover' -> whole-draft STRUCTURE_INVALID
    # - >6 bullets -> DENSITY_EXCEEDED warning
    st_sl_fail = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": sl_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "sl_smuggle",
                    "section_id": "sg_intro",
                    "layout": "cover",
                    "title": "TCP 吞吐率提升 95% 揭秘",
                    "speaker_notes": "",
                    "node_ids": [],
                    "atom_ids": [],
                    "source_refs": [],
                },
                {
                    "item_id": "sl_bad_col",
                    "section_id": "sg_slow",
                    "layout": "two_column",
                    "title": "单栏错误示范",
                    "columns": [{"heading": "只有一栏", "bullets": ["缺少右栏"]}],
                    "speaker_notes": "说明",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "sl_bad_proc",
                    "section_id": "sg_slow",
                    "layout": "process",
                    "title": "缺少步骤数组",
                    "bullets": ["用错字段"],
                    "speaker_notes": "说明",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "sl_bad_fig",
                    "section_id": "sg_slow",
                    "layout": "figure",
                    "title": "缺少配图绑定",
                    "bullets": ["未传 asset_ids"],
                    "speaker_notes": "说明",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "sl_dense_first",
                    "section_id": "sg_slow",
                    "layout": "bullets",
                    "title": "这页既不是封面而且要点有七条触发密度告警同时标题超过三十个汉字上限阈值测试",
                    "bullets": ["要点1", "要点2", "要点3", "要点4", "要点5", "要点6", "要点7"],
                    "speaker_notes": "详细讲稿",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
            ],
        },
    )
    assert st_sl_fail["ok"]
    # The 4 invalid items were rejected; only sl_dense_first persisted, flagged with DENSITY_EXCEEDED,
    # AND whole-draft emitted STRUCTURE_INVALID because slide 1 is 'bullets' instead of 'cover'!
    persisted_sl = jsonio.read_json(ws.artifact_dir(sl_id) / "draft.json")["items"]
    assert [x["item_id"] for x in persisted_sl] == ["sl_dense_first"]
    assert any(f["code"] == "DENSITY_EXCEEDED" and f["severity"] == "warning" for f in st_sl_fail["data"]["findings"])
    assert any(f["code"] == "STRUCTURE_INVALID" and f["severity"] == "hard_error" and "cover" in f["message"] for f in st_sl_fail["data"]["findings"])
    assert not eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": sl_id, "draft_version": st_sl_fail["data"]["draft_version"], "reviewed_item_ids": ["sl_dense_first"]},
    )["ok"]

    # Test configurable `.kb/config/narrative_limits.json`: allow up to 7 bullets cleanly
    ws.write_config("narrative_limits.json", {"slide_max_bullets": 7})

    # Stage clean 6-slide deck matching the 1 + 3 + 2 = 6 section budgets
    valid_slides = [
        {
            "item_id": "sl_01",
            "section_id": "sg_intro",
            "layout": "cover",
            "title": "TCP 拥塞控制核心机制",
            "bullets": ["面向计算机专业本科生"],
            "speaker_notes": "欢迎来到网络传输层核心课程。",
            "node_ids": [],
            "atom_ids": [],
            "source_refs": [],
        },
        {
            "item_id": "sl_02",
            "section_id": "sg_slow",
            "layout": "bullets",
            "title": "慢启动指数增长规律",
            "bullets": ["初值拥塞窗口按倍增推进", "每经过一个 RTT 拥塞窗口翻倍", "抵达 ssthresh 后转入拥塞避免", "避免初期盲目注入过量分组", "充分利用探测到的可用带宽", "门限成为两阶段关键分界", "第7条在自定义阈值下合法通过"],
            "speaker_notes": "慢启动并非速度慢，而是起点低、每 RTT 翻倍。",
            "node_ids": [n1],
            "atom_ids": [],
            "source_refs": ref1,
        },
        {
            "item_id": "sl_03",
            "section_id": "sg_slow",
            "layout": "figure",
            "title": "拥塞窗口演化示意图",
            "bullets": ["慢启动指数段与拥塞避免线性段过渡"],
            "asset_ids": [orig_aid],
            "speaker_notes": "请结合图 1-1 观察斜率拐点 ssthresh。",
            "node_ids": [n1],
            "atom_ids": [],
            "source_refs": ref1,
        },
        {
            "item_id": "sl_04",
            "section_id": "sg_slow",
            "layout": "process",
            "title": "慢启动至拥塞避免三步流程",
            "steps": ["发送方初始化 cwnd 并发出报文", "每收到一轮确认在每 RTT 将 cwnd 翻倍", "达到 ssthresh 后改为线性加一增长"],
            "speaker_notes": "三步拆解窗口增长。",
            "node_ids": [n1],
            "atom_ids": [],
            "source_refs": ref1,
        },
        {
            "item_id": "sl_05",
            "section_id": "sg_fast",
            "layout": "two_column",
            "title": "超时重传与快重传对比",
            "columns": [
                {"heading": "慢启动触发场景", "bullets": ["等待重传计时器超时", "拥塞窗口重置回初始值"]},
                {"heading": "快重传与快恢复", "bullets": ["连续收到 3 个重复 ACK 立即重传", "ssthresh 减半并直接进入快恢复"]},
            ],
            "speaker_notes": "区分网络轻度丢包与严重拥塞。",
            "node_ids": [n1, n2],
            "atom_ids": [],
            "source_refs": ref1 + ref2,
        },
        {
            "item_id": "sl_06",
            "section_id": "sg_fast",
            "layout": "summary",
            "title": "本章核心要点回顾",
            "bullets": ["慢启动每 RTT 翻倍探路", "3 个重复 ACK 触发快重传与减半恢复"],
            "speaker_notes": "课后请完成配套随堂练习。",
            "node_ids": [n2],
            "atom_ids": [],
            "source_refs": ref2,
        },
    ]
    st_sl_ok = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": sl_id, "mode": "replace", "final": True, "items": valid_slides},
    )
    assert st_sl_ok["ok"]
    assert st_sl_ok["data"]["findings"] == []
    assert st_sl_ok["data"]["passed_count"] == 6
    sl_samples = [s["item_id"] for s in st_sl_ok["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": sl_id, "draft_version": st_sl_ok["data"]["draft_version"], "reviewed_item_ids": sl_samples},
    )["ok"]

    # Export .pptx + .md with built-in neutral template
    exp_sl = eng.dispatch("kb_compile_export", {"artifact_id": sl_id, "formats": ["pptx", "md"]})
    assert exp_sl["ok"] and exp_sl["data"]["figure_report"]["embedded_original"] == 1
    pptx_path = ws.root / next(e["file_rel_path"] for e in exp_sl["data"]["exports"] if e["format"] == "pptx")
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == 6  # Exact slide count == draft items count!
    assert "慢启动并非速度慢" in prs.slides[1].notes_slide.notes_text_frame.text
    assert "[出处]" in prs.slides[1].notes_slide.notes_text_frame.text
    assert len(_count_zip_media(pptx_path, "ppt/media/")) == 1

    # Test 18pt hard overflow guard during .pptx compilation: shrink cap exceeded -> LINT_REJECTED (DENSITY_EXCEEDED)
    ws.write_config("narrative_limits.json", {"slide_max_bullets": 7, "slide_hard_overflow_chars": 40})
    overflow_exp = eng.dispatch("kb_compile_export", {"artifact_id": sl_id, "formats": ["pptx"]})
    assert not overflow_exp["ok"] and overflow_exp["error"]["code"] == "LINT_REJECTED"
    ws.write_config("narrative_limits.json", {"slide_max_bullets": 7, "slide_hard_overflow_chars": 650})

    # Test user custom `.pptx` template in `.kb/config/templates/` (layout matching + missing layout fallback)
    tpl_dir = ws.p("config", "templates")
    tpl_dir.mkdir(parents=True, exist_ok=True)
    user_tpl = Presentation()
    user_tpl.slide_width = PptInches(10.0)
    user_tpl.slide_height = PptInches(5.625)
    user_tpl.slide_layouts[0].name = "cover"  # Named match for 'cover'; others fallback cleanly!
    user_tpl.save(str(tpl_dir / "corporate_theme.pptx"))

    exp_sl_custom = eng.dispatch("kb_compile_export", {"artifact_id": sl_id, "formats": ["pptx"]})
    assert exp_sl_custom["ok"]
    prs_custom = Presentation(str(pptx_path))
    assert len(prs_custom.slides) == 6
    assert prs_custom.slide_width == PptInches(10.0)

    # =========================================================================
    # 3. VIDEO SCRIPT (`video_script`) — Hook First + Pace Check + 3-Col .docx/.md
    # =========================================================================
    bp_sc = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "video_script",
            "blueprint": {
                "audience": "短视频技术学习者",
                "goal": "60秒讲透慢启动与快重传",
                "platform": "B站知识区",
                "budget": {"unit": "seconds", "total": 20},
                "sections": [
                    {"section_id": "v_hook", "title": "悬念开场", "role": "hook", "node_ids": [n1], "budget": 5},
                    {"section_id": "v_body", "title": "机制拆解", "role": "body", "node_ids": [n1, n2], "budget": 10},
                    {"section_id": "v_cta", "title": "互动关注", "role": "cta", "node_ids": [], "budget": 5},
                ],
            },
        },
    )
    assert bp_sc["ok"]
    sc_id = bp_sc["data"]["artifact_id"]
    rv_sc = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": sc_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_sc, "force_confirm": True})

    # Fail & Warning case: first item is 'body' (not 'hook' -> STRUCTURE_INVALID hard_error) + pace mismatch (>20% -> TIME_BUDGET_MISMATCH warning)
    st_sc_fail = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": sc_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "sc_wrong_first",
                    "section_id": "v_body",
                    "role": "body",
                    "seconds": 20,  # Expects ~90 chars at 4.5 cps, give 6 chars -> >20% deviation!
                    "narration": "太短了口播词",
                    "visual": "展示曲线",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                }
            ],
        },
    )
    assert st_sc_fail["ok"]
    sc_f_codes = {(f["code"], f["severity"]) for f in st_sc_fail["data"]["findings"]}
    assert ("STRUCTURE_INVALID", "hard_error") in sc_f_codes
    assert ("TIME_BUDGET_MISMATCH", "warning") in sc_f_codes

    # Valid video script: 5s (~22 chars), 10s (~45 chars), 5s (~22 chars CTA with empty source_refs)
    st_sc_ok = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": sc_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "sc_01",
                    "section_id": "v_hook",
                    "role": "hook",
                    "seconds": 5,
                    "narration": "为什么叫做慢启动却按指数翻倍狂飙突进呢？",  # 20 chars / 4.5 = 4.44s (within 20% of 5s)
                    "on_screen_text": "慢启动 ≠ 涨得慢！",
                    "visual": "弹出拥塞窗口陡升动画",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                },
                {
                    "item_id": "sc_02",
                    "section_id": "v_body",
                    "role": "body",
                    "seconds": 10,
                    "narration": "每经过一个往返时间窗口就翻倍直到阈值，收到三个重复确认立刻触发快重传与减半快恢复！",  # 43 chars / 4.5 = 9.55s
                    "visual": "并排展示图 1-1 与重复 ACK 箭头",
                    "node_ids": [n1, n2],
                    "atom_ids": [],
                    "asset_ids": [orig_aid],
                    "source_refs": ref1 + ref2,
                },
                {
                    "item_id": "sc_03",
                    "section_id": "v_cta",
                    "role": "cta",
                    "seconds": 5,
                    "narration": "点个关注收藏下期继续拆解计算机网络干货！",  # 20 chars, pure CTA without stats
                    "visual": "片尾关注三连动效",
                    "node_ids": [],
                    "atom_ids": [],
                    "source_refs": [],
                },
            ],
        },
    )
    assert st_sc_ok["ok"] and st_sc_ok["data"]["findings"] == []
    sc_samples = [s["item_id"] for s in st_sc_ok["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": sc_id, "draft_version": st_sc_ok["data"]["draft_version"], "reviewed_item_ids": sc_samples},
    )["ok"]
    exp_sc = eng.dispatch("kb_compile_export", {"artifact_id": sc_id, "formats": ["docx", "md"]})
    assert exp_sc["ok"]
    sc_docx_path = ws.root / next(e["file_rel_path"] for e in exp_sc["data"]["exports"] if e["format"] == "docx")
    sc_doc = docx.Document(str(sc_docx_path))
    # Table 0 = 3-col storyboard (1 header + 3 segments = 4 rows), Table 1 = provenance (1 + 3 = 4 rows)
    assert len(sc_doc.tables[0].columns) == 3
    assert len(sc_doc.tables[0].rows) == 1 + 3
    assert len(sc_doc.tables[1].rows) == 1 + 3

    # =========================================================================
    # 4. COPYWRITING (`copywriting`) — Headline First + Char Budget + .docx/.md
    # =========================================================================
    bp_cp = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "copywriting",
            "blueprint": {
                "audience": "后端工程师读者",
                "goal": "厘清慢启动与快重传核心考点",
                "platform": "微信公众号",
                "tone": "专业清晰",
                "budget": {"unit": "chars", "total": 100},
                "sections": [
                    {"section_id": "c_head", "title": "主标题", "role": "headline", "node_ids": [n1], "budget": 20},
                    {"section_id": "c_body", "title": "核心解析", "role": "body", "node_ids": [n1, n2], "budget": 60},
                    {"section_id": "c_cta", "title": "文末引导", "role": "cta", "node_ids": [], "budget": 20},
                ],
            },
        },
    )
    assert bp_cp["ok"]
    cp_id = bp_cp["data"]["artifact_id"]
    rv_cp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": cp_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_cp, "force_confirm": True})

    # Fail & Warning case: first block is 'body' (not 'headline' -> STRUCTURE_INVALID) + total chars way below 100 -> TIME_BUDGET_MISMATCH + missing section -> BLUEPRINT_MISMATCH
    st_cp_fail = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": cp_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "cp_bad",
                    "section_id": "c_body",
                    "role": "body",
                    "text": "只有短短十几个字的正文段落。",
                    "node_ids": [n1],
                    "atom_ids": [],
                    "source_refs": ref1,
                }
            ],
        },
    )
    assert st_cp_fail["ok"]
    cp_f_codes = {(f["code"], f["severity"]) for f in st_cp_fail["data"]["findings"]}
    assert ("STRUCTURE_INVALID", "hard_error") in cp_f_codes
    assert ("BLUEPRINT_MISMATCH", "warning") in cp_f_codes
    assert ("TIME_BUDGET_MISMATCH", "warning") in cp_f_codes

    # Valid copywriting blocks matching 20 + 60 + 20 = 100 chars within 10% tolerance
    t_head = "一文读懂TCP慢启动与快重传核心状态转换"  # 20 chars
    t_body = "慢启动每经一个RTT将拥塞窗口翻倍直至阈值转线性增长；连续收到三个重复ACK则无需等超时立即重传并将阈值减半进入快恢复。"  # 60 chars
    t_cta = "欢迎转发收藏本篇计算机网络核心复习笔记！"  # 20 chars
    assert len(t_head) == 20 and len(t_body) == 60 and len(t_cta) == 20

    st_cp_ok = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": cp_id,
            "mode": "replace",
            "final": True,
            "items": [
                {"item_id": "cp_01", "section_id": "c_head", "role": "headline", "text": t_head, "node_ids": [n1], "atom_ids": [], "source_refs": ref1},
                {"item_id": "cp_02", "section_id": "c_body", "role": "body", "text": t_body, "node_ids": [n1, n2], "atom_ids": [], "source_refs": ref1 + ref2},
                {"item_id": "cp_03", "section_id": "c_cta", "role": "cta", "text": t_cta, "node_ids": [], "atom_ids": [], "source_refs": []},
            ],
        },
    )
    assert st_cp_ok["ok"] and st_cp_ok["data"]["findings"] == []
    cp_samples = [s["item_id"] for s in st_cp_ok["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": cp_id, "draft_version": st_cp_ok["data"]["draft_version"], "reviewed_item_ids": cp_samples},
    )["ok"]
    exp_cp = eng.dispatch("kb_compile_export", {"artifact_id": cp_id, "formats": ["md", "docx"]})
    assert exp_cp["ok"]
    cp_docx_path = ws.root / next(e["file_rel_path"] for e in exp_cp["data"]["exports"] if e["format"] == "docx")
    cp_doc = docx.Document(str(cp_docx_path))
    assert any(t_head in p.text for p in cp_doc.paragraphs)
    assert any(t_body in p.text for p in cp_doc.paragraphs)
    assert len(cp_doc.tables[0].rows) == 1 + 3  # Provenance table has all 3 blocks

    # Verify the core Phase 4 milestone invariant:
    # ZERO re-extraction occurred across all 5 artifacts (exam + 4 narrative kinds), same approved tree!
    assert ws.load_tree()["version"] == approved_tree_version
    assert (ws.p("extraction", "batches.jsonl")).stat().st_mtime_ns == extraction_mtime_snapshot
    assert len(jsonio.read_jsonl(ws.p("extraction", "batches.jsonl"))) == len(batches_before)


def test_image_model_redraw_workflow_and_side_by_side_approval_gate(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KB_USER_HOME", str(tmp_path / "kf_home_img"))
    pdir = tmp_path / "p4_img_model_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    _make_illustrated_docx(raw / "concept_book.docx")

    with MockOpenAIServer() as mock_srv:
        mock_srv.expected_bearer = "sk-img-mock-999"
        store_secret("kf_img_key", "sk-img-mock-999")

        ws = Workspace(pdir)
        state = DaemonState(ws, token="p4_img_tok", port=18942)
        state.engine.studio_enabled = True
        eng = state.engine

        assert eng.dispatch("kb_init", {"title": "概念插图重绘验证"})["ok"]
        assert eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "image_generator",
                "mode": "openai_compatible",
                "base_url": mock_srv.base_url,
                "model": "gpt-image-mock",
                "api_key_ref": "kf_img_key",
                "price_per_image_cny": 0.25,
            },
        )["ok"]

        ing = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/concept_book.docx", "role": "primary_backbone"}]})
        doc_id = ing["data"]["documents"][0]["doc_id"]
        c1 = ws.chunks(doc_id)[0]
        orig_aid = ws.assets_meta(doc_id)[0]["asset_id"]

        eng.dispatch(
            "kb_confirm_plan",
            {
                "user_intent_summary": "生成带概念重绘插图的幻灯片",
                "scenario_mode": "hybrid",
                "target_audience": "本科生",
                "planned_artifacts": ["slides"],
                "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
            },
        )
        ext = eng.dispatch("kb_run_extraction", {})
        for bid in ext["data"]["pending_batch_ids"]:
            bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
            eng.dispatch(
                "kb_save_atoms",
                {
                    "batch_id": bid,
                    "atoms": [
                        {
                            "type": "concept_rule",
                            "title": "拥塞窗口概念",
                            "content": bd["chunks"][0]["text"],
                            "source_refs": [
                                {
                                    "doc_id": doc_id,
                                    "chunk_ids": [bd["chunks"][0]["chunk_id"]],
                                    "quotes": [{"chunk_id": bd["chunks"][0]["chunk_id"], "text": bd["chunks"][0]["text"][:25]}],
                                }
                            ],
                        }
                    ],
                },
            )
        eng.dispatch("kb_build_tree_draft", {})
        nid = eng.dispatch("kb_get_tree", {"depth": 2})["data"]["nodes"][0]["node_id"]
        rv_t = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})["data"]["review_id"]
        eng.dispatch("kb_collect_feedback", {"review_id": rv_t, "force_confirm": True})

        # 1. Spec 5.5 hard rule: `image_model` MUST reject exact-number / coordinate figures!
        bad_num_fig = eng.dispatch(
            "kb_save_figure_spec",
            {
                "asset_id": orig_aid,
                "kind": "image_model",
                "spec": {"prompt": "精确刻度折线图", "contains_exact_numbers": True},
            },
        )
        assert not bad_num_fig["ok"] and bad_num_fig["error"]["code"] == "INVALID_INPUT"

        # 2. Valid conceptual illustration via `image_model` -> saved as `origin='redrawn'`, `review='pending'`
        ok_fig = eng.dispatch(
            "kb_save_figure_spec",
            {
                "asset_id": orig_aid,
                "kind": "image_model",
                "spec": {"prompt": "扁平教学概念插图：网络管道水阀控制流量意象"},
            },
        )
        assert ok_fig["ok"]
        redrawn_aid = ok_fig["data"]["redrawn_asset_id"]
        assert ok_fig["data"]["review"] == "pending"
        redrawn_bytes = (ws.root / ok_fig["data"]["preview_rel_path"]).read_bytes()

        # Verify CNY cost ledger recorded `image_generator` call accurately
        usage = jsonio.read_jsonl(ws.p("ledger", "usage.jsonl"))
        img_usage = [u for u in usage if u["slot_id"] == "image_generator"]
        assert len(img_usage) == 1
        assert img_usage[0]["metered"] is True
        assert img_usage[0]["images_count"] == 1
        assert img_usage[0]["estimated_cost_cny"] == pytest.approx(0.25)

        # Build a 2-slide deck referencing `orig_aid`
        bp_s = eng.dispatch(
            "kb_save_blueprint",
            {
                "kind": "slides",
                "blueprint": {
                    "audience": "本科生",
                    "goal": "概念讲解",
                    "budget": {"unit": "slides", "total": 2},
                    "sections": [{"section_id": "s1", "title": "概念", "role": "slide_group", "node_ids": [nid], "budget": 2}],
                },
            },
        )
        sl_id = bp_s["data"]["artifact_id"]
        rv_bp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": sl_id, "headless": True})["data"]["review_id"]
        eng.dispatch("kb_collect_feedback", {"review_id": rv_bp, "force_confirm": True})
        st_s = eng.dispatch(
            "kb_lint_and_stage_artifact",
            {
                "artifact_id": sl_id,
                "mode": "replace",
                "final": True,
                "items": [
                    {"item_id": "sl_c", "section_id": "s1", "layout": "cover", "title": "网络流量概念课", "speaker_notes": "", "node_ids": [], "atom_ids": [], "source_refs": []},
                    {
                        "item_id": "sl_f",
                        "section_id": "s1",
                        "layout": "figure",
                        "title": "拥塞窗口概念图解",
                        "bullets": ["流量注入与反馈调节关系"],
                        "asset_ids": [orig_aid],
                        "speaker_notes": "结合插图理解拥塞反馈。",
                        "node_ids": [nid],
                        "atom_ids": [],
                        "source_refs": [{"doc_id": doc_id, "chunk_ids": [c1["chunk_id"]], "quotes": [{"chunk_id": c1["chunk_id"], "text": c1["text"][:25]}]}],
                    },
                ],
            },
        )
        eng.dispatch(
            "kb_mark_verified",
            {"artifact_id": sl_id, "draft_version": st_s["data"]["draft_version"], "reviewed_item_ids": [s["item_id"] for s in st_s["data"]["review_samples"]]},
        )

        # 3. Export under `redraw` (fallback='omit') BEFORE View 1 side-by-side approval -> pending image NEVER embedded!
        eng.dispatch("kb_set_figure_policy", {"policy": "redraw", "redraw_fallback": "omit"})
        exp_pending = eng.dispatch("kb_compile_export", {"artifact_id": sl_id, "formats": ["pptx"]})
        assert exp_pending["ok"]
        assert exp_pending["data"]["figure_report"]["redrawn"] == 0
        assert exp_pending["data"]["figure_report"]["embedded_original"] == 0
        pptx_p = ws.root / exp_pending["data"]["exports"][0]["file_rel_path"]
        assert _count_zip_media(pptx_p, "ppt/media/") == []

        # 4. Approve side-by-side in View 1 Companion Studio -> re-export embeds the approved `image_model` PNG!
        rv_assets = eng.dispatch("kb_open_review", {"stage": "assets"})

        async def _approve_in_view1():
            app = create_app(state)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:18942") as client:
                r0 = await client.get(rv_assets["data"]["url"], follow_redirects=False)
                assert r0.status_code == 302
                r1 = await client.post(
                    "/api/studio/assets/review-redraw",
                    json={"asset_id": redrawn_aid, "decision": "approved"},
                )
                assert r1.status_code == 200
                r2 = await client.post(
                    "/api/studio/review/confirm",
                    json={"review_id": rv_assets["data"]["review_id"]},
                )
                assert r2.status_code == 200

        asyncio.run(_approve_in_view1())
        fb_a = eng.dispatch("kb_collect_feedback", {"review_id": rv_assets["data"]["review_id"]})
        assert fb_a["data"]["diff"]["changes"]["redraw_reviews"] == [{"asset_id": redrawn_aid, "decision": "approved"}]

        exp_approved = eng.dispatch("kb_compile_export", {"artifact_id": sl_id, "formats": ["pptx"]})
        assert exp_approved["ok"]
        assert exp_approved["data"]["figure_report"]["redrawn"] == 1
        assert exp_approved["data"]["figure_report"]["embedded_original"] == 0
        embedded_media = _count_zip_media(pptx_p, "ppt/media/")
        assert len(embedded_media) == 1
        assert embedded_media[0] == redrawn_bytes
