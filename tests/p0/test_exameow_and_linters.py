"""Phase 0 deterministic checks: Exameow ported normalization rules + every Atom & Exam Linter rule."""

from __future__ import annotations

import pytest

from knowledge_forge.engine import KBEngine
from knowledge_forge.linter.exameow_compat import (
    canonical_true_false_answer,
    grade_true_false,
    is_true_answer,
    matches_fill_blank,
    normalize_fill_blank,
    normalize_question_dict,
    strip_option_label,
    true_false_letter,
)

pytestmark = pytest.mark.p0


def test_exameow_ported_true_false_and_data_compat():
    # Exact parity with Exameow frontend/src/utils/dataCompat.test.ts
    def tf(ans: str) -> dict:
        return normalize_question_dict(
            {"id": "q", "type": "true_false", "stem": "Stem", "options": ["True", "False"], "answer": ans, "analysis": ""},
            "fallback",
        )

    for true_sp in ("对", "√", "正确", "True", "T", "A", "1", "是", "YES", "Y"):
        assert tf(true_sp)["answer"] == "True", true_sp
        assert canonical_true_false_answer(true_sp) == "True"
        assert true_false_letter(true_sp) == "A"

    # Issue #17 regression: "FALSE" contains "A" & "不正确" contains "正确" with negation
    for false_sp in ("False", "FALSE", "错", "×", "错误", "B", "0", "不正确", "不对", "没有正确", "并非正确", ""):
        assert tf(false_sp)["answer"] == "False", false_sp
        assert not is_true_answer(false_sp), false_sp
        assert true_false_letter(false_sp) == "B"

    # Idempotency on reload
    assert normalize_question_dict(tf("对"), "again")["answer"] == "True"
    assert normalize_question_dict(tf("错"), "again")["answer"] == "False"

    # gradeTrueFalse
    assert grade_true_false("", "True") is None
    assert grade_true_false("A", "True") is True
    assert grade_true_false("B", "True") is False
    assert grade_true_false("B", "False") is True

    # Other types untouched
    assert (
        normalize_question_dict(
            {"id": "f", "type": "fill_blank", "stem": "S ___", "options": [], "answer": "对", "analysis": ""}, "x"
        )["answer"]
        == "对"
    )
    assert (
        normalize_question_dict({"stem": "Earth is round.", "options": [], "answer": "√", "analysis": ""}, "inf")["type"]
        == "true_false"
    )

    # Choice answer folding
    opts = ["北京", "上海", "广州", "深圳"]

    def choice(ans: str, o=opts, t="single_choice"):
        return normalize_question_dict({"id": "c", "type": t, "stem": "S", "options": o, "answer": ans, "analysis": ""})

    assert choice("A")["answer"] == "A"
    assert choice("1")["answer"] == "A"
    assert choice("北京")["answer"] == "A"
    assert choice("上海")["answer"] == "B"
    assert choice("A. 北京")["answer"] == "A"
    assert choice("北京。")["answer"] == "A"
    assert choice("北京、上海", opts, "multi_choice")["answer"] == "AB"
    assert choice("上海、北京", opts, "single_choice")["type"] == "multiple_choice"
    assert choice("亚运会")["answer"] == "亚运会"
    assert choice("北京", ["北京", "北京"])["answer"] == "北京"


def test_exameow_ported_option_strip_and_fill_blank():
    assert strip_option_label("A. 选项内容") == "选项内容"
    assert strip_option_label("（B） A、 多层前缀") == "多层前缀"
    assert strip_option_label("A.") == "A."
    assert strip_option_label("") == ""

    assert normalize_fill_blank("  ＡＢＣ。 ") == "abc"
    assert matches_fill_blank("beijing。", "北京/Beijing") is True
    assert matches_fill_blank("北京", "北京/Beijing") is True
    # Slash without CJK is a single token, NOT alternatives
    assert matches_fill_blank("TCP", "TCP/IP") is False
    assert matches_fill_blank("tcp/ip", "TCP/IP") is True
    assert matches_fill_blank("", "北京") is False


def _prepare_approved_tree(engine: KBEngine) -> tuple[str, dict, str]:
    """Helper driving project to TREE_APPROVED + BLUEPRINT_APPROVED, returning (doc_id, chunk, artifact_id)."""
    engine.dispatch("kb_init", {"title": "Linter Test"})
    ing = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md", "role": "primary_backbone"}]})
    doc_id = ing["data"]["documents"][0]["doc_id"]
    engine.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "测试全部校验规则",
            "scenario_mode": "teaching_exam",
            "target_audience": "软件工程学生",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule", "contrast_conflict"]},
        },
    )
    ext = engine.dispatch("kb_run_extraction", {})
    bid = ext["data"]["pending_batch_ids"][0]
    batch = engine.dispatch("kb_get_batch", {"batch_id": bid})["data"]
    ch0 = batch["chunks"][0]

    # Atom Linter FAIL cases:
    # 1. Non-substring quote -> LINT_REJECTED, 0 atoms persisted
    bad_quote = engine.dispatch(
        "kb_save_atoms",
        {
            "batch_id": bid,
            "atoms": [
                {
                    "type": "concept_rule",
                    "title": "旁路缓存",
                    "content": "读命中直接返回",
                    "source_refs": [
                        {
                            "doc_id": doc_id,
                            "doc_title": "sample",
                            "chunk_ids": [ch0["chunk_id"]],
                            "quotes": [{"chunk_id": ch0["chunk_id"], "text": "这段文字在原文中完全不存在12345"}],
                        }
                    ],
                }
            ],
        },
    )
    assert not bad_quote["ok"] and bad_quote["error"]["code"] == "LINT_REJECTED"
    assert bad_quote["data"]["findings"][0]["code"] == "QUOTE_NOT_FOUND"
    assert not (engine.ws.p("extraction", "doc_atoms", f"{doc_id}.jsonl")).exists()

    # 2. Missing source_refs -> LINT_REJECTED
    missing_ref = engine.dispatch(
        "kb_save_atoms",
        {
            "batch_id": bid,
            "atoms": [{"type": "concept_rule", "title": "无源原子", "content": "内容", "source_refs": []}],
        },
    )
    assert not missing_ref["ok"] and missing_ref["data"]["findings"][0]["code"] == "SOURCE_REF_MISSING"

    # Save valid atoms across all batches
    for b_id in ext["data"]["pending_batch_ids"]:
        b_data = engine.dispatch("kb_get_batch", {"batch_id": b_id})["data"]
        c_first = b_data["chunks"][0]
        quote_txt = c_first["text"][:40]
        ok_save = engine.dispatch(
            "kb_save_atoms",
            {
                "batch_id": b_id,
                "atoms": [
                    {
                        "type": "concept_rule",
                        "title": f"核心概念_{b_id}",
                        "content": c_first["text"][:80],
                        "source_refs": [
                            {
                                "doc_id": doc_id,
                                "doc_title": "sample_network.md",
                                "chunk_ids": [c_first["chunk_id"]],
                                "quotes": [{"chunk_id": c_first["chunk_id"], "text": quote_txt}],
                            }
                        ],
                    }
                ],
            },
        )
        assert ok_save["ok"], ok_save

    assert engine.dispatch("kb_build_tree_draft", {})["ok"]
    tree = engine.dispatch("kb_get_tree", {"depth": 3})["data"]
    # Exclude second root node so we can also test NODE_NOT_INCLUDED
    n_included = tree["nodes"][0]["node_id"]
    n_excluded = tree["nodes"][1]["node_id"]
    assert engine.dispatch(
        "kb_patch_tree",
        {"base_version": tree["version"], "ops": [{"op": "update_node", "node_id": n_excluded, "fields": {"included": False}}]},
    )["ok"]

    rv = engine.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    assert rv["ok"]
    assert engine.dispatch("kb_collect_feedback", {"review_id": rv["data"]["review_id"], "force_confirm": True})["ok"]

    bp = engine.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 5,
                "cells": [
                    {"node_id": n_included, "item_type": "single_choice", "difficulty": "easy", "count": 2},
                    {"node_id": n_included, "item_type": "true_false", "difficulty": "easy", "count": 1},
                    {"node_id": n_included, "item_type": "fill_blank", "difficulty": "medium", "count": 1},
                    {"node_id": n_included, "item_type": "short_answer", "difficulty": "hard", "count": 1},
                ],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    assert bp["ok"], bp
    aid = bp["data"]["artifact_id"]
    rv_bp = engine.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": aid, "headless": True})
    assert engine.dispatch("kb_collect_feedback", {"review_id": rv_bp["data"]["review_id"], "force_confirm": True})["ok"]
    return doc_id, ch0, aid


def test_every_exam_linter_rule_pass_and_fail(engine: KBEngine):
    doc_id, ch0, aid = _prepare_approved_tree(engine)
    tree = engine.dispatch("kb_get_tree", {"depth": 2})["data"]
    n_inc = tree["nodes"][0]["node_id"]
    n_exc = tree["nodes"][1]["node_id"]
    valid_quote = ch0["text"][:35]
    valid_ref = [
        {
            "doc_id": doc_id,
            "doc_title": "sample_network.md",
            "chunk_ids": [ch0["chunk_id"]],
            "quotes": [{"chunk_id": ch0["chunk_id"], "text": valid_quote}],
        }
    ]

    # Submit a gallery of bad items covering every hard_error LintCode; verify NONE of them get persisted
    bad_items = [
        # 1. SOURCE_REF_MISSING
        {
            "item_id": "bad_no_ref",
            "type": "single_choice",
            "stem": "无引用题？",
            "options": [{"key": "A", "text": "选项1"}, {"key": "B", "text": "选项2"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": [],
        },
        # 2. QUOTE_NOT_FOUND
        {
            "item_id": "bad_quote",
            "type": "single_choice",
            "stem": "伪造引文题？",
            "options": [{"key": "A", "text": "选项1"}, {"key": "B", "text": "选项2"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": [
                {
                    "doc_id": doc_id,
                    "doc_title": "s",
                    "chunk_ids": [ch0["chunk_id"]],
                    "quotes": [{"chunk_id": ch0["chunk_id"], "text": "完全编造的引文内容XYZ"}],
                }
            ],
        },
        # 3. ANSWER_NOT_IN_OPTIONS
        {
            "item_id": "bad_ans",
            "type": "single_choice",
            "stem": "答案越界题？",
            "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}],
            "answer": "D",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        # 4. OPTION_DUPLICATE
        {
            "item_id": "bad_dup_opt",
            "type": "single_choice",
            "stem": "重复选项题？",
            "options": [{"key": "A", "text": "A. 旁路缓存"}, {"key": "B", "text": "旁路缓存。"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        # 5. ASSET_EXCLUDED / missing asset
        {
            "item_id": "bad_asset",
            "type": "single_choice",
            "stem": "不存在的配图？",
            "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "asset_ids": [f"{doc_id}#a_deadbeef"],
            "source_refs": valid_ref,
        },
        # 6. NODE_NOT_INCLUDED
        {
            "item_id": "bad_node",
            "type": "single_choice",
            "stem": "考查了未纳入范围的章节？",
            "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_exc],
            "source_refs": valid_ref,
        },
        # 7. EXPORT_INCOMPATIBLE (5.6 #1: >8 options)
        {
            "item_id": "bad_9opts",
            "type": "single_choice",
            "stem": "9个选项？",
            "options": [{"key": chr(65 + i), "text": f"选{i}"} for i in range(9)],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        # 8. EXPORT_INCOMPATIBLE (5.6 #1: empty option)
        {
            "item_id": "bad_empty_opt",
            "type": "single_choice",
            "stem": "含空选项？",
            "options": [{"key": "A", "text": "非空"}, {"key": "B", "text": "   "}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        # 9. EXPORT_INCOMPATIBLE (5.6 #2: short_answer with _____ or judge word answer)
        {
            "item_id": "bad_sa_underline",
            "type": "short_answer",
            "stem": "简答题误写长下划线 _____ 请说明原因",
            "answer": "因为会被误判为填空题",
            "explanation": "解析",
            "difficulty": "hard",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "bad_sa_judge",
            "type": "short_answer",
            "stem": "这种做法是否正确？",
            "answer": "正确",
            "explanation": "解析",
            "difficulty": "hard",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        # 10. EXPORT_INCOMPATIBLE (5.6 #3 & #4: fill_blank multiple blanks or '|' in answer)
        {
            "item_id": "bad_fb_multiblank",
            "type": "fill_blank",
            "stem": "缓存防护常用 ___ 和 ___ 两种手段。",
            "answer": "布隆过滤器",
            "explanation": "解析",
            "difficulty": "medium",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "bad_fb_pipe",
            "type": "fill_blank",
            "stem": "穿透拦截常用 ___ 数据结构。",
            "answer": "布隆过滤器|BloomFilter",
            "explanation": "解析",
            "difficulty": "medium",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
    ]

    r_bad = engine.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": aid, "mode": "replace", "items": bad_items, "final": False},
    )
    assert r_bad["ok"]
    codes = {f["code"] for f in r_bad["data"]["findings"]}
    assert {
        "SOURCE_REF_MISSING",
        "QUOTE_NOT_FOUND",
        "ANSWER_NOT_IN_OPTIONS",
        "OPTION_DUPLICATE",
        "ASSET_EXCLUDED",
        "NODE_NOT_INCLUDED",
        "EXPORT_INCOMPATIBLE",
    } <= codes
    # Verify ZERO hard_error items landed in draft.json!
    draft_after_bad = engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "draft"})["data"]
    assert draft_after_bad["items"] == []

    # Test warning codes: VAGUE_REFERENCE, DUPLICATE_STEM, BLUEPRINT_MISMATCH
    warn_items = [
        {
            "item_id": "w_1",
            "type": "single_choice",
            "stem": "根据本文，旁路缓存写请求应采用什么顺序？",
            "options": [{"key": "A", "text": "A. 先更新数据库再删除缓存"}, {"key": "B", "text": "B. 只写缓存"}],
            "answer": "先更新数据库再删除缓存",  # tests auto_fixed option text -> letter 'A'
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "w_2",
            "type": "single_choice",
            "stem": "根据本文，旁路缓存写请求应当采用什么顺序？",  # near-identical -> DUPLICATE_STEM
            "options": [{"key": "A", "text": "先更新数据库再删除缓存"}, {"key": "B", "text": "只写缓存"}],
            "answer": "A",
            "explanation": "解析",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
    ]
    r_warn = engine.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": aid, "mode": "replace", "items": warn_items, "final": True},
    )
    assert r_warn["ok"]
    warn_codes = {f["code"] for f in r_warn["data"]["findings"]}
    assert {"VAGUE_REFERENCE", "DUPLICATE_STEM", "BLUEPRINT_MISMATCH"} <= warn_codes
    sample_ids = {s["item_id"] for s in r_warn["data"]["review_samples"]}
    assert {"w_1", "w_2"} <= sample_ids

    # Now replace with 5 clean passing items matching the blueprint 100%
    clean_5 = [
        {
            "item_id": "ok_1",
            "type": "single_choice",
            "stem": "在旁路缓存（Cache-Aside）模式中，写请求的标准处理顺序是什么？",
            "options": [{"key": "A", "text": "先更新数据库，再删除缓存键"}, {"key": "B", "text": "先写缓存，永不写库"}],
            "answer": "A",
            "explanation": "先更新数据库再删缓存可降低并发脏读窗口。",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "ok_2",
            "type": "single_choice",
            "stem": "针对大量请求查询不存在键导致的缓存穿透问题，常见的拦截组件是什么？",
            "options": [{"key": "A", "text": "轮询调度器"}, {"key": "B", "text": "布隆过滤器"}],
            "answer": "B",
            "explanation": "布隆过滤器可在内存侧快速过滤不存在的键。",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "ok_3",
            "type": "true_false",
            "stem": "在旁路缓存模式下，读请求未命中缓存时会回源读取数据库并将结果回填缓存。",
            "answer": "正确",  # auto_fixed -> 'True'
            "explanation": "符合旁路缓存读路径定义。",
            "difficulty": "easy",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "ok_4",
            "type": "fill_blank",
            "stem": "单个热点键过期瞬间引发大量并发回源的现象称为缓存 ___。",
            "answer": "击穿",
            "explanation": "热点键瞬时失效为缓存击穿。",
            "difficulty": "medium",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
        {
            "item_id": "ok_5",
            "type": "short_answer",
            "stem": "简述旁路缓存与异步回写两种策略在数据丢失风险上的核心差异。",
            "answer": "旁路缓存直接写入持久化数据库，风险低；异步回写先写内存页定期刷盘，节点崩溃时可能丢失未刷盘数据。",
            "explanation": "对比持久化时机即可。",
            "difficulty": "hard",
            "node_ids": [n_inc],
            "source_refs": valid_ref,
        },
    ]
    r_ok = engine.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": aid, "mode": "replace", "items": clean_5, "final": True},
    )
    assert r_ok["ok"]
    assert r_ok["data"]["findings"] == []
    assert r_ok["data"]["passed_count"] == 5

    # Test SOURCE_REF_STALE when chunk_id is retired
    mf_path = engine.ws.doc_dir(doc_id) / "manifest.json"
    mf = json.loads(mf_path.read_text(encoding="utf-8")) if False else engine.ws.manifest(doc_id)
    assert mf is not None
    mf["retired_chunk_ids"] = [ch0["chunk_id"]]
    from knowledge_forge.core import jsonio

    jsonio.write_json(mf_path, mf)
    stale_res = engine.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": aid, "mode": "upsert", "items": [clean_5[0]], "final": True},
    )
    assert stale_res["ok"]
    assert any(f["code"] == "SOURCE_REF_STALE" for f in stale_res["data"]["findings"])
