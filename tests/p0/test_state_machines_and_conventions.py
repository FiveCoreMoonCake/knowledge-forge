"""Phase 0 deterministic checks: Tables 6.1 & 6.2 state machines + Section 5.0 universal conventions."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from knowledge_forge.core import jsonio
from knowledge_forge.engine import KBEngine
from knowledge_forge.envelope import DEFAULT_MAX_CHARS, EXEMPT_MAX_CHARS, serialize_envelope
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p0


def _assert_payload_ceiling(tool_name: str, env: dict) -> None:
    s = serialize_envelope(env)
    limit = EXEMPT_MAX_CHARS if tool_name in ("kb_inspect_chunks", "kb_get_batch") else DEFAULT_MAX_CHARS
    assert len(s) <= limit, f"{tool_name} exceeded {limit}: {len(s)}"


def test_uninitialized_rejects_all_tools_except_kb_init(project_dir: Path):
    eng = KBEngine(Workspace(project_dir), studio_enabled=False)
    for tname in (
        "kb_status",
        "kb_ingest",
        "kb_confirm_plan",
        "kb_run_extraction",
        "kb_get_batch",
        "kb_save_atoms",
        "kb_build_tree_draft",
        "kb_get_tree",
        "kb_patch_tree",
        "kb_open_review",
        "kb_collect_feedback",
        "kb_save_blueprint",
        "kb_lint_and_stage_artifact",
        "kb_mark_verified",
        "kb_compile_export",
    ):
        r = eng.dispatch(tname, {})
        assert not r["ok"] and r["error"]["code"] == "NOT_INITIALIZED", (tname, r)
        _assert_payload_ceiling(tname, r)


def test_project_and_artifact_state_machines_exhaustive(engine: KBEngine, project_dir: Path):
    # INIT
    r_init = engine.dispatch("kb_init", {"title": "State Machine Project"})
    assert r_init["ok"] and r_init["data"]["stage"] == "INIT"
    _assert_payload_ceiling("kb_init", r_init)

    # Illegal transitions from INIT
    for bad_tool, bad_args in [
        ("kb_confirm_plan", {}),
        ("kb_run_extraction", {}),
        ("kb_get_batch", {"batch_id": "b_0001"}),
        ("kb_build_tree_draft", {}),
        ("kb_patch_tree", {"base_version": 1, "ops": [{"op": "set_style_profile", "style_profile": None}]}),
        ("kb_open_review", {"stage": "assets"}),
        ("kb_open_review", {"stage": "knowledge_tree"}),
        ("kb_save_blueprint", {"kind": "exam", "blueprint": {}}),
    ]:
        res = engine.dispatch(bad_tool, bad_args)
        assert not res["ok"] and res["error"]["code"] == "INVALID_STAGE", (bad_tool, res)

    # INIT -> INGESTED
    r_ing = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})
    assert r_ing["ok"] and engine.ws.stage() == "INGESTED"
    doc_id = r_ing["data"]["documents"][0]["doc_id"]

    # Illegal from INGESTED
    assert engine.dispatch("kb_run_extraction", {})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_build_tree_draft", {})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_open_review", {"stage": "knowledge_tree"})["error"]["code"] == "INVALID_STAGE"
    # assets review IS allowed in INGESTED and does NOT change project stage
    rv_assets = engine.dispatch("kb_open_review", {"stage": "assets", "headless": True})
    assert rv_assets["ok"] and engine.ws.stage() == "INGESTED"
    assert engine.dispatch("kb_collect_feedback", {"review_id": rv_assets["data"]["review_id"], "force_confirm": True})["ok"]

    # INGESTED -> PLAN_CONFIRMED
    r_plan = engine.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "状态机测试",
            "scenario_mode": "teaching_exam",
            "target_audience": "工程师",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    assert r_plan["ok"] and engine.ws.stage() == "PLAN_CONFIRMED"

    # PLAN_CONFIRMED -> EXTRACTING
    r_ext = engine.dispatch("kb_run_extraction", {})
    assert r_ext["ok"] and engine.ws.stage() == "EXTRACTING"
    batches = r_ext["data"]["pending_batch_ids"]

    # Illegal during EXTRACTING: kb_ingest, kb_confirm_plan, kb_build_tree_draft while batches pending
    assert engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_confirm_plan", {"user_intent_summary": "x", "scenario_mode": "teaching_exam", "target_audience": "y", "planned_artifacts": ["exam"], "plan": {}})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_build_tree_draft", {})["error"]["code"] == "INVALID_STAGE"

    # Resume in EXTRACTING keeps already-done batches intact
    b0 = batches[0]
    b0_data = engine.dispatch("kb_get_batch", {"batch_id": b0})["data"]
    c0 = b0_data["chunks"][0]
    assert engine.dispatch(
        "kb_save_atoms",
        {
            "batch_id": b0,
            "atoms": [
                {
                    "type": "concept_rule",
                    "title": "旁路缓存读写规则",
                    "content": c0["text"][:60],
                    "source_refs": [
                        {"doc_id": doc_id, "doc_title": "s", "chunk_ids": [c0["chunk_id"]], "quotes": [{"chunk_id": c0["chunk_id"], "text": c0["text"][:30]}]}
                    ],
                }
            ],
        },
    )["ok"]
    r_resume = engine.dispatch("kb_run_extraction", {})
    assert r_resume["ok"]
    assert b0 not in r_resume["data"]["pending_batch_ids"]

    # Complete remaining batches
    for bid in r_resume["data"]["pending_batch_ids"]:
        bd = engine.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        ch = bd["chunks"][0]
        assert engine.dispatch(
            "kb_save_atoms",
            {
                "batch_id": bid,
                "atoms": [
                    {
                        "type": "concept_rule",
                        "title": f"知识点_{bid}",
                        "content": ch["text"][:60],
                        "source_refs": [
                            {"doc_id": doc_id, "doc_title": "s", "chunk_ids": [ch["chunk_id"]], "quotes": [{"chunk_id": ch["chunk_id"], "text": ch["text"][:30]}]}
                        ],
                    }
                ],
            },
        )["ok"]

    # EXTRACTING -> TREE_DRAFTED
    r_tree = engine.dispatch("kb_build_tree_draft", {})
    assert r_tree["ok"] and engine.ws.stage() == "TREE_DRAFTED"

    # Cannot save blueprint before TREE_APPROVED
    assert engine.dispatch("kb_save_blueprint", {"kind": "exam", "blueprint": {}})["error"]["code"] == "INVALID_STAGE"

    # TREE_DRAFTED -> AWAITING_TREE_REVIEW -> cancel -> TREE_DRAFTED
    rv1 = engine.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    assert rv1["ok"] and engine.ws.stage() == "AWAITING_TREE_REVIEW"
    # Spec 6.1: kb_patch_tree MUST be rejected during AWAITING_TREE_REVIEW!
    p_during_rv = engine.dispatch(
        "kb_patch_tree", {"base_version": 1, "ops": [{"op": "set_style_profile", "style_profile": None}]}
    )
    assert not p_during_rv["ok"] and p_during_rv["error"]["code"] == "INVALID_STAGE"

    # Cancel review -> back to TREE_DRAFTED
    assert engine.dispatch("kb_open_review", {"cancel_review_id": rv1["data"]["review_id"]})["ok"]
    assert engine.ws.stage() == "TREE_DRAFTED"

    # Optimistic lock VERSION_CONFLICT on kb_patch_tree
    vc = engine.dispatch(
        "kb_patch_tree", {"base_version": 999, "ops": [{"op": "set_style_profile", "style_profile": None}]}
    )
    assert not vc["ok"] and vc["error"]["code"] == "VERSION_CONFLICT"

    # TREE_DRAFTED -> AWAITING_TREE_REVIEW -> TREE_APPROVED
    rv2 = engine.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    # Calling collect_feedback without force_confirm returns OPEN
    open_fb = engine.dispatch("kb_collect_feedback", {"review_id": rv2["data"]["review_id"]})
    assert open_fb["ok"] and open_fb["data"]["review_status"] == "OPEN"
    assert engine.ws.stage() == "AWAITING_TREE_REVIEW"
    # Confirm -> TREE_APPROVED
    conf_fb = engine.dispatch("kb_collect_feedback", {"review_id": rv2["data"]["review_id"], "force_confirm": True})
    assert conf_fb["ok"] and conf_fb["data"]["review_status"] == "CONFIRMED"
    assert engine.ws.stage() == "TREE_APPROVED"
    # Repeat collect_feedback is idempotent
    conf_fb2 = engine.dispatch("kb_collect_feedback", {"review_id": rv2["data"]["review_id"]})
    assert conf_fb2["data"]["diff"]["review_id"] == conf_fb["data"]["diff"]["review_id"]

    # ---------------- Table 6.2 Artifact State Machine ----------------
    tree_data = engine.dispatch("kb_get_tree", {"depth": 2})["data"]
    nid = tree_data["nodes"][0]["node_id"]
    bp_res = engine.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 1,
                "cells": [{"node_id": nid, "item_type": "true_false", "difficulty": "easy", "count": 1}],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    assert bp_res["ok"]
    aid = bp_res["data"]["artifact_id"]
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "BLUEPRINT_DRAFT"

    # Illegal from BLUEPRINT_DRAFT: lint_and_stage, mark_verified, compile_export, open_review(artifact_draft)
    assert engine.dispatch("kb_lint_and_stage_artifact", {"artifact_id": aid, "items": []})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_mark_verified", {"artifact_id": aid, "draft_version": 1, "reviewed_item_ids": []})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_compile_export", {"artifact_id": aid, "formats": ["md"]})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_open_review", {"stage": "artifact_draft", "artifact_id": aid})["error"]["code"] == "INVALID_STAGE"

    # BLUEPRINT_DRAFT -> AWAITING_BLUEPRINT_REVIEW -> cancel -> BLUEPRINT_DRAFT -> confirm -> BLUEPRINT_APPROVED
    rv_bp1 = engine.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": aid, "headless": True})
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "AWAITING_BLUEPRINT_REVIEW"
    engine.dispatch("kb_open_review", {"cancel_review_id": rv_bp1["data"]["review_id"]})
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "BLUEPRINT_DRAFT"

    rv_bp2 = engine.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": aid, "headless": True})
    engine.dispatch("kb_collect_feedback", {"review_id": rv_bp2["data"]["review_id"], "force_confirm": True})
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "BLUEPRINT_APPROVED"

    # BLUEPRINT_APPROVED -> GENERATING (final=False) -> STAGED (final=True)
    ch_any = engine.ws.chunks(doc_id)[0]
    item_1 = {
        "item_id": "q_sm_1",
        "type": "true_false",
        "stem": "缓存位于应用实例与持久化存储之间。",
        "answer": "True",
        "explanation": "基础定义。",
        "difficulty": "easy",
        "node_ids": [nid],
        "source_refs": [
            {"doc_id": doc_id, "doc_title": "s", "chunk_ids": [ch_any["chunk_id"]], "quotes": [{"chunk_id": ch_any["chunk_id"], "text": ch_any["text"][:25]}]}
        ],
    }
    g_res = engine.dispatch("kb_lint_and_stage_artifact", {"artifact_id": aid, "mode": "upsert", "items": [item_1], "final": False})
    assert g_res["ok"] and g_res["data"]["artifact_state"] == "GENERATING"
    # Cannot overwrite blueprint once in GENERATING
    assert engine.dispatch("kb_save_blueprint", {"artifact_id": aid, "kind": "exam", "blueprint": {"total_items": 1, "cells": [{"node_id": nid, "item_type": "true_false", "difficulty": "easy", "count": 1}]}})["error"]["code"] == "INVALID_STAGE"
    # Cannot mark_verified or export in GENERATING
    assert engine.dispatch("kb_mark_verified", {"artifact_id": aid, "draft_version": 1, "reviewed_item_ids": ["q_sm_1"]})["error"]["code"] == "INVALID_STAGE"
    assert engine.dispatch("kb_compile_export", {"artifact_id": aid, "formats": ["md"]})["error"]["code"] == "INVALID_STAGE"

    s_res = engine.dispatch("kb_lint_and_stage_artifact", {"artifact_id": aid, "mode": "upsert", "items": [], "final": True})
    assert s_res["ok"] and s_res["data"]["artifact_state"] == "STAGED"
    dver = s_res["data"]["draft_version"]

    # Cannot export in STAGED before kb_mark_verified
    assert engine.dispatch("kb_compile_export", {"artifact_id": aid, "formats": ["md"]})["error"]["code"] == "INVALID_STAGE"
    # Cannot mark_verified if review_samples not covered
    assert engine.dispatch("kb_mark_verified", {"artifact_id": aid, "draft_version": dver, "reviewed_item_ids": []})["error"]["code"] == "LINT_REJECTED"

    # STAGED -> VERIFIED
    assert engine.dispatch("kb_mark_verified", {"artifact_id": aid, "draft_version": dver, "reviewed_item_ids": ["q_sm_1"]})["ok"]
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "VERIFIED"

    # VERIFIED -> AWAITING_DRAFT_REVIEW -> confirm with NO edits -> returns to VERIFIED!
    rv_dr = engine.dispatch("kb_open_review", {"stage": "artifact_draft", "artifact_id": aid, "headless": True})
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "AWAITING_DRAFT_REVIEW"
    engine.dispatch("kb_collect_feedback", {"review_id": rv_dr["data"]["review_id"], "force_confirm": True})
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "VERIFIED"

    # VERIFIED -> EXPORTED -> kb_lint_and_stage_artifact -> STAGED
    assert engine.dispatch("kb_compile_export", {"artifact_id": aid, "formats": ["md"]})["ok"]
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["state"] == "EXPORTED"
    re_stage = engine.dispatch("kb_lint_and_stage_artifact", {"artifact_id": aid, "mode": "upsert", "items": [item_1]})
    assert re_stage["ok"] and re_stage["data"]["artifact_state"] == "STAGED"

    # Patching tree in TREE_APPROVED reverts project to TREE_DRAFTED and marks artifact stale=True!
    cur_t = engine.dispatch("kb_get_tree", {})["data"]
    assert engine.dispatch(
        "kb_patch_tree",
        {"base_version": cur_t["version"], "ops": [{"op": "update_node", "node_id": nid, "fields": {"summary": "新摘要"}}]},
    )["ok"]
    assert engine.ws.stage() == "TREE_DRAFTED"
    assert engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "meta"})["data"]["stale"] is True


def test_5_0_pagination_payload_ceiling_idempotency_and_async_jobs(project_dir: Path):
    # Create a large multi-section document (~35,000 chars, 40 headings) to stress pagination & payload caps
    big_lines = []
    for ch_i in range(1, 45):
        big_lines.append(f"# 第{ch_i}章 分布式架构专题_{ch_i}")
        big_lines.append(
            f"第{ch_i}章详细阐述分片路由、复制日志与故障切换协议的工程细节。" * 28
        )
    big_md = project_dir / "raw_materials" / "big_doc.md"
    big_md.write_text("\n\n".join(big_lines), encoding="utf-8")

    eng = KBEngine(Workspace(project_dir), studio_enabled=False)

    # 1. Idempotency: calling kb_init or kb_ingest with same idempotency_key returns identical result
    r1 = eng.dispatch("kb_init", {"title": "Conventions Test", "idempotency_key": "idem-init-1"})
    r2 = eng.dispatch("kb_init", {"title": "Different Title Ignored", "idempotency_key": "idem-init-1"})
    assert r1 == r2 and eng.ws.load_project()["title"] == "Conventions Test"

    # 2. Async job protocol + JOB_RUNNING + cancellation + rollback
    eng.ws.debug_ingest_delay = 0.6  # slow down ingest so _sync_wait_s=0.05 returns RUNNING job
    async_ing = eng.dispatch(
        "kb_ingest",
        {"files": [{"path": "raw_materials/big_doc.md"}], "_sync_wait_s": 0.05},
    )
    assert async_ing["ok"] and async_ing["data"]["status"] == "RUNNING"
    jid = async_ing["data"]["job_id"]

    # Concurrent job of same kind MUST be rejected with JOB_RUNNING
    dup_job = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md"}]})
    assert not dup_job["ok"] and dup_job["error"]["code"] == "JOB_RUNNING"

    # Cancel running job -> status becomes CANCELLED and project stage rolls back to INIT
    cancelled = eng.dispatch("kb_job_status", {"job_id": jid, "cancel": True})
    assert cancelled["ok"] and cancelled["data"]["status"] == "CANCELLED"
    assert eng.ws.stage() == "INIT"
    eng.ws.debug_ingest_delay = 0.0

    # Now ingest normally and test pagination + payload ceiling across tools
    ing_ok = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/big_doc.md"}]})
    assert ing_ok["ok"]
    _assert_payload_ceiling("kb_ingest", ing_ok)
    doc_id = ing_ok["data"]["documents"][0]["doc_id"]

    # Paginate kb_get_toc with many chapters; verify every page <= 8000 chars
    seen_toc = []
    cursor = None
    while True:
        page = eng.dispatch("kb_get_toc", {"doc_id": doc_id, "cursor": cursor})
        assert page["ok"]
        _assert_payload_ceiling("kb_get_toc", page)
        seen_toc.extend(page["data"]["toc"])
        if not page.get("truncated"):
            break
        assert page.get("next_cursor")
        cursor = page["next_cursor"]
    assert len(seen_toc) == 44

    # Stress kb_inspect_chunks with max_chars=12000; verify envelope NEVER exceeds 12,000 chars!
    insp = eng.dispatch("kb_inspect_chunks", {"query": "分布式架构 分片路由", "max_chars": 12000})
    assert insp["ok"]
    _assert_payload_ceiling("kb_inspect_chunks", insp)

    # 3. Crash recovery test: simulate daemon restart when a job was left RUNNING on disk
    fake_job_p = eng.ws.p("jobs", "job_9999.json")
    jsonio.write_json(
        fake_job_p,
        {
            "job_id": "job_9999",
            "kind": "extraction",
            "status": "RUNNING",
            "progress": {"done": 1, "total": 5, "unit": "batches", "message": "running"},
            "resumable": True,
            "created_at": "2026-12-03T00:00:00+00:00",
            "updated_at": "2026-12-03T00:00:00+00:00",
        },
    )
    eng_restarted = KBEngine(Workspace(project_dir), studio_enabled=False)
    recovered = eng_restarted.dispatch("kb_job_status", {"job_id": "job_9999"})
    assert recovered["ok"]
    assert recovered["data"]["status"] == "FAILED" and recovered["data"]["resumable"] is True
