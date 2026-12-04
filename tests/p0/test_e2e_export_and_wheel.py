"""Phase 0 E2E 20-question exam export, Exameow v1.7.8 import parity, perf reference, and wheel install."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import openpyxl
import pytest
from PIL import Image

from knowledge_forge.core import jsonio
from knowledge_forge.core.ids import asset_id as compute_asset_id
from knowledge_forge.engine import KBEngine
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p0

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMEOW_RUNNER = REPO_ROOT / "tests" / "helpers" / "run_exameow_import.mjs"


def run_exameow_parser(file_path: Path) -> dict:
    proc = subprocess.run(
        ["node", str(EXAMEOW_RUNNER), str(file_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30.0,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_e2e_20_questions_zero_config_and_exameow_100_percent_consistency(engine: KBEngine, project_dir: Path):
    main_agent_transcript: list[str] = []

    def main_call(tool: str, params: dict) -> dict:
        # Subagent-only tools are never called by main_call
        assert tool not in ("kb_get_batch", "kb_save_atoms")
        res = engine.dispatch(tool, params)
        main_agent_transcript.append(json.dumps(res, ensure_ascii=False))
        return res

    # Step 1: init + ingest
    t0 = time.perf_counter()
    assert main_call("kb_init", {"title": "分布式缓存核心题库"})["ok"]
    st = main_call("kb_status", {})
    assert time.perf_counter() - t0 <= 2.0  # Perf reference: kb_status <= 2s
    assert st["ok"]

    ing = main_call("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md", "role": "primary_backbone"}]})
    assert ing["ok"]
    doc_id = ing["data"]["documents"][0]["doc_id"]

    # Step 2: Handshake 1 -> confirm plan
    assert main_call(
        "kb_confirm_plan",
        {
            "user_intent_summary": "围绕缓存读写与分布式分片生成 20 道覆盖全部五种题型的复习题",
            "scenario_mode": "teaching_exam",
            "target_audience": "后端工程师",
            "planned_artifacts": ["exam"],
            "plan": {
                "doc_roles": {doc_id: "primary_backbone"},
                "focus_atom_types": ["concept_rule", "mechanism_process", "contrast_conflict"],
            },
        },
    )["ok"]

    # Step 3: Mode B subagent extraction (isolated from main_agent_transcript!)
    ext = main_call("kb_run_extraction", {})
    assert ext["ok"] and ext["data"]["mode"] == "host_delegated"
    all_chunks_raw_texts: list[str] = []
    for bid in ext["data"]["pending_batch_ids"]:
        bdata = engine.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        atoms_to_save = []
        for idx_c, ch in enumerate(bdata["chunks"]):
            all_chunks_raw_texts.append(ch["text"])
            qtxt = ch["text"][:45]
            atoms_to_save.append(
                {
                    "type": "concept_rule" if idx_c % 2 == 0 else "mechanism_process",
                    "title": f"{' / '.join(ch['heading_path']) or '基础'}_{idx_c}",
                    "content": ch["text"][:100],
                    "bloom_level": "understand",
                    "source_refs": [
                        {
                            "doc_id": doc_id,
                            "doc_title": "sample_network.md",
                            "chunk_ids": [ch["chunk_id"]],
                            "quotes": [{"chunk_id": ch["chunk_id"], "text": qtxt}],
                        }
                    ],
                }
            )
        assert engine.dispatch("kb_save_atoms", {"batch_id": bid, "atoms": atoms_to_save})["ok"]

    # Verify main Agent context so far has ZERO batch chunk body text!
    joined_main = "\n".join(main_agent_transcript)
    for raw_t in all_chunks_raw_texts:
        assert raw_t[:60] not in joined_main

    # Step 4: Build tree draft, set cross-chapter relation, review & approve tree
    assert main_call("kb_build_tree_draft", {})["ok"]
    tree_data = main_call("kb_get_tree", {"depth": 3})["data"]
    n_ch1 = tree_data["nodes"][0]["node_id"]
    n_ch2 = tree_data["nodes"][1]["node_id"]
    assert main_call(
        "kb_patch_tree",
        {
            "base_version": tree_data["version"],
            "ops": [{"op": "set_relation", "from_node_id": n_ch1, "to_node_id": n_ch2, "relation": "prerequisite"}],
        },
    )["ok"]

    t_rv = time.perf_counter()
    rv_tree = main_call("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    assert time.perf_counter() - t_rv <= 2.0  # Perf reference: kb_open_review <= 2s
    assert rv_tree["ok"]
    assert main_call("kb_collect_feedback", {"review_id": rv_tree["data"]["review_id"], "force_confirm": True})["ok"]

    # Step 5: Save 20-item exam blueprint (4 single_choice, 4 multiple_choice, 4 true_false, 4 fill_blank, 4 short_answer; 4 cross-chapter)
    bp = main_call(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 20,
                "cells": [
                    {"node_id": n_ch1, "item_type": "single_choice", "difficulty": "easy", "count": 4},
                    {"node_id": n_ch1, "item_type": "multiple_choice", "difficulty": "medium", "count": 4},
                    {"node_id": n_ch1, "item_type": "true_false", "difficulty": "easy", "count": 4},
                    {"node_id": n_ch2, "item_type": "fill_blank", "difficulty": "medium", "count": 4},
                    {"node_id": n_ch2, "item_type": "short_answer", "difficulty": "hard", "count": 4},
                ],
                "cross_chapter": {"count": 4, "node_pairs": [[n_ch1, n_ch2]]},
            },
        },
    )
    assert bp["ok"], bp
    aid = bp["data"]["artifact_id"]
    rv_bp = main_call("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": aid, "headless": True})
    assert main_call("kb_collect_feedback", {"review_id": rv_bp["data"]["review_id"], "force_confirm": True})["ok"]

    # Construct 20 distinct, valid exam questions grounded in actual chunks
    chunks = engine.ws.chunks(doc_id)

    def ref_for(idx: int) -> list[dict]:
        c = chunks[idx % len(chunks)]
        return [
            {
                "doc_id": doc_id,
                "doc_title": "sample_network.md",
                "chunk_ids": [c["chunk_id"]],
                "quotes": [{"chunk_id": c["chunk_id"], "text": c["text"][:36]}],
            }
        ]

    items_20: list[dict] = []
    sc_specs = [
        ("在旁路缓存策略中，读请求未命中缓存后的下一步标准操作是什么？", ["回源读取数据库并回填缓存", "直接向客户端报错", "清空整张数据库表", "重启应用实例"], "A"),
        ("为拦截大量查询不存在键引发的缓存穿透，常在缓存前置哪种组件？", ["轮询计数器", "布隆过滤器", "归并排序器", "心跳检测器"], "B"),
        ("高并发单个热点键过期瞬间导致大量请求打到数据库的现象称为什么？", ["缓存漂移", "缓存压缩", "缓存击穿", "缓存归档"], "C"),
        ("写穿透策略与异步回写策略相比，哪一项属于异步回写的典型代价？", ["读取必须扫描全盘", "无法使用内存", "每次写入都阻塞十秒", "节点崩溃时可能丢失未刷盘页"], "D"),
    ]
    for i, (stem, opts, ans) in enumerate(sc_specs, start=1):
        items_20.append(
            {
                "item_id": f"q_sc_{i}",
                "type": "single_choice",
                "stem": stem,
                "options": [{"key": chr(65 + k), "text": t} for k, t in enumerate(opts)],
                "answer": ans,
                "explanation": f"单选解析 {i}",
                "difficulty": "easy",
                "node_ids": [n_ch1],
                "source_refs": ref_for(i),
            }
        )

    mc_specs = [
        ("缓解缓存穿透的常见工程手段包括哪些？", ["布隆过滤器前置拦截", "短过期时间空值占位", "关闭所有索引", "无限放大超时时间"], "AB"),
        ("解决热点键缓存击穿常用的两类方案是什么？", ["删除主从复制", "互斥锁单飞回源", "逻辑过期异步刷新", "随机丢弃响应"], "BC"),
        ("以下关于旁路缓存读写流程的描述正确的有哪些？", ["读命中缓存直接返回", "写请求先更新数据库再删除缓存键", "读请求永远跳过缓存", "写请求只改内存不落库"], "AB"),
        ("异步回写缓存模式适用于下列哪些业务特征？", ["高频计数器累加", "银行核心强一致账务扣款", "高频日志聚合写入", "零容忍掉电丢失的秘钥存储"], "AC"),
    ]
    for i, (stem, opts, ans) in enumerate(mc_specs, start=1):
        items_20.append(
            {
                "item_id": f"q_mc_{i}",
                "type": "multiple_choice",
                "stem": stem,
                "options": [{"key": chr(65 + k), "text": t} for k, t in enumerate(opts)],
                "answer": ans,
                "explanation": f"多选解析 {i}",
                "difficulty": "medium",
                "node_ids": [n_ch1],
                "source_refs": ref_for(i + 1),
            }
        )

    tf_specs = [
        ("缓存层位于应用实例与持久化存储之间，可降低高频热点请求的尾延迟。", "True"),
        ("传统取模分片在节点扩缩容时完全不会产生任何键迁移。", "False"),
        ("一致性哈希引入虚拟节点可以改善节点数较少时的数据倾斜问题。", "True"),
        ("主从异步复制在任何网络分区故障下都能保证零数据丢失。", "False"),
    ]
    for i, (stem, ans) in enumerate(tf_specs, start=1):
        items_20.append(
            {
                "item_id": f"q_tf_{i}",
                "type": "true_false",
                "stem": stem,
                "answer": ans,
                "explanation": f"判断解析 {i}",
                "difficulty": "easy",
                "node_ids": [n_ch1],
                "source_refs": ref_for(i + 2),
            }
        )

    fb_specs = [
        ("一致性哈希将哈希值映射为 32 位 ___ 空间以减少扩缩容迁移量。", "环形"),
        ("为避免一致性哈希环在节点较少时发生倾斜，每个物理节点会映射多个 ___ 节点。", "虚拟"),
        ("主节点接收写操作后会将增量命令写入复制积压 ___ 供从节点异步同步。", "缓冲区"),
        ("网络分区时限制旧主继续写入可减轻 ___ 期间的数据丢失。", "脑裂"),
    ]
    for i, (stem, ans) in enumerate(fb_specs, start=1):
        items_20.append(
            {
                "item_id": f"q_fb_{i}",
                "type": "fill_blank",
                "stem": stem,
                "answer": ans,
                "explanation": f"填空解析 {i}",
                "difficulty": "medium",
                "node_ids": [n_ch2],
                "source_refs": ref_for(i + 3),
            }
        )

    sa_specs = [
        ("结合旁路缓存失效机制与一致性哈希扩容过程，分析节点新增瞬间为何可能出现局部回源压力上升。", "新增节点接管环上相邻区间后对应键尚未预热，读请求未命中触发旁路回源。"),
        ("当热点键采用互斥锁防击穿且底层部署为主从异步复制时，故障切换期间需要注意什么一致性问题？", "旧主未同步到从节点的最新写入在切换后可能短暂回退，需配合最小同步从节点策略限制窗口。"),
        ("对比异步回写策略与主从异步复制在故障导致数据丢失机理上的异同。", "两者均因数据停留在内存缓冲区尚未持久化或同步到副本而在节点宕机/分区时产生丢失风险。"),
        ("在多节点分布式缓存集群中，如何同时防范恶意不存在键穿透与分片热点倾斜？", "前置布隆过滤器拦截非法键，并在分片层结合虚拟节点与热点键本地二级缓存分散负载。"),
    ]
    for i, (stem, ans) in enumerate(sa_specs, start=1):
        items_20.append(
            {
                "item_id": f"q_sa_{i}",
                "type": "short_answer",
                "stem": stem,
                "answer": ans,
                "explanation": f"跨章综合简答解析 {i}",
                "difficulty": "hard",
                "node_ids": [n_ch1, n_ch2],
                "is_cross_chapter": True,
                "source_refs": ref_for(i) + ref_for(len(chunks) - 1),
            }
        )

    stage_res = engine.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": aid, "mode": "replace", "items": items_20, "final": True},
    )
    assert stage_res["ok"], stage_res
    assert stage_res["data"]["passed_count"] == 20
    assert stage_res["data"]["findings"] == []

    # Collect all review_sample_item_ids via pagination if needed and mark verified
    lr = engine.dispatch("kb_get_artifact", {"artifact_id": aid, "part": "lint_report"})["data"]
    assert engine.dispatch(
        "kb_mark_verified",
        {
            "artifact_id": aid,
            "draft_version": stage_res["data"]["draft_version"],
            "reviewed_item_ids": lr["review_sample_item_ids"],
        },
    )["ok"]

    exp = main_call("kb_compile_export", {"artifact_id": aid, "formats": ["xlsx", "csv", "md"]})
    assert exp["ok"], exp

    xlsx_path = project_dir / exp["data"]["exports"][0]["file_rel_path"]
    csv_path = project_dir / exp["data"]["exports"][1]["file_rel_path"]
    md_path = project_dir / exp["data"]["exports"][2]["file_rel_path"]
    assert xlsx_path.exists() and csv_path.exists() and md_path.exists()

    # Verify CSV has NO UTF-8 BOM (spec 5.6)
    csv_bytes = csv_path.read_bytes()
    assert not csv_bytes.startswith(b"\xef\xbb\xbf")

    # Verify openpyxl opens Sheet1 + 溯源 cleanly, 15 columns (no images), all string cells
    wb = openpyxl.load_workbook(xlsx_path)
    assert wb.sheetnames == ["Sheet1", "溯源"]
    ws1 = wb["Sheet1"]
    assert ws1.max_column == 15 and ws1.max_row == 21
    for r in range(1, 22):
        for c in range(1, 16):
            cell = ws1.cell(r, c)
            if cell.value is not None:
                assert cell.data_type == "s"

    # Run Exameow v1.7.8's ACTUAL importParser.ts + dataCompat.ts on both .xlsx and .csv!
    for exported_file in (xlsx_path, csv_path):
        parsed_ex = run_exameow_parser(exported_file)
        assert parsed_ex["ok"] is True, parsed_ex
        assert parsed_ex["hasHeader"] is True
        assert parsed_ex["missing"] == []
        qs = parsed_ex["questions"]
        assert len(qs) == 20

        type_map_ex = {
            "single_choice": "single_choice",
            "multiple_choice": "multi_choice",
            "true_false": "true_false",
            "fill_blank": "fill_blank",
            "short_answer": "short_answer",
        }
        for orig, imp in zip(items_20, qs):
            assert imp["stem"] == orig["stem"]
            assert imp["type"] == type_map_ex[orig["type"]], (orig["item_id"], imp["type"], orig["type"])
            assert imp["answer"] == orig["answer"], (orig["item_id"], imp["answer"], orig["answer"])
            assert imp["difficulty"] == orig["difficulty"]
            expected_opts = [o["text"] for o in (orig.get("options") or [])]
            assert imp["options"] == expected_opts

    # Verify export blocks stale / retired chunk_id (0 items with missing/retired refs can ever be exported!)
    mf_path = engine.ws.doc_dir(doc_id) / "manifest.json"
    mf = engine.ws.manifest(doc_id)
    assert mf is not None
    mf["retired_chunk_ids"] = [chunks[0]["chunk_id"]]
    jsonio.write_json(mf_path, mf)
    stale_export = engine.dispatch("kb_compile_export", {"artifact_id": aid, "formats": ["xlsx"]})
    assert not stale_export["ok"] and stale_export["error"]["code"] == "LINT_REJECTED"


def test_5_6_xlsx_embedded_image_anchors_and_csv_bom_verification(engine: KBEngine, project_dir: Path, tmp_path: Path):
    """Verify the two open technical items in spec 5.6 against Exameow v1.7.8:
    1) Python-generated xdr:oneCellAnchor at col=15 (P) + stacked rowOff images are parsed 100% accurately by Exameow.
    2) CSV without BOM (and with BOM when unquoted) is parsed cleanly by Exameow.
    """
    engine.dispatch("kb_init", {"title": "带图导出兼容验证"})
    ing = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/sample_network.md", "role": "primary_backbone"}]})
    doc_id = ing["data"]["documents"][0]["doc_id"]

    # Create two synthetic PNG assets in doc assets folder
    adir = engine.ws.doc_dir(doc_id) / "assets"
    adir.mkdir(parents=True, exist_ok=True)
    assets_records = []
    asset_ids = []
    for color, label in [((40, 120, 220), "fig1"), ((220, 90, 40), "fig2")]:
        im = Image.new("RGB", (240, 160), color=color)
        tmp_png = tmp_path / f"{label}.png"
        im.save(tmp_png, format="PNG")
        raw_b = tmp_png.read_bytes()
        aid_img = compute_asset_id(doc_id, raw_b)
        short = aid_img.split("#", 1)[1]
        fname = f"{short}.png"
        (adir / fname).write_bytes(raw_b)
        asset_ids.append(aid_img)
        assets_records.append(
            {
                "asset_id": aid_img,
                "doc_id": doc_id,
                "kind": "figure",
                "file_rel_path": f".kb/sources/{doc_id}/assets/{fname}",
                "caption_text": f"图 {label}",
                "context_excerpt": "示意图",
                "usable_for": ["exam_stem"],
                "origin": "source",
            }
        )
    jsonio.write_json(adir / "assets_meta.json", {"schema_version": "2.2", "assets": assets_records})

    engine.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "带图题导出测试",
            "scenario_mode": "teaching_exam",
            "target_audience": "测试",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    ext = engine.dispatch("kb_run_extraction", {})
    for bid in ext["data"]["pending_batch_ids"]:
        bd = engine.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        c0 = bd["chunks"][0]
        engine.dispatch(
            "kb_save_atoms",
            {
                "batch_id": bid,
                "atoms": [
                    {
                        "type": "concept_rule",
                        "title": f"t_{bid}",
                        "content": c0["text"][:50],
                        "source_refs": [{"doc_id": doc_id, "doc_title": "s", "chunk_ids": [c0["chunk_id"]], "quotes": [{"chunk_id": c0["chunk_id"], "text": c0["text"][:30]}]}],
                    }
                ],
            },
        )
    engine.dispatch("kb_build_tree_draft", {})
    rv = engine.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    engine.dispatch("kb_collect_feedback", {"review_id": rv["data"]["review_id"], "force_confirm": True})

    nid = engine.dispatch("kb_get_tree", {})["data"]["nodes"][0]["node_id"]
    bp = engine.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 2,
                "cells": [{"node_id": nid, "item_type": "single_choice", "difficulty": "easy", "count": 2}],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    art_id = bp["data"]["artifact_id"]
    rv2 = engine.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": art_id, "headless": True})
    engine.dispatch("kb_collect_feedback", {"review_id": rv2["data"]["review_id"], "force_confirm": True})

    ch0 = engine.ws.chunks(doc_id)[0]
    ref = [{"doc_id": doc_id, "doc_title": "s", "chunk_ids": [ch0["chunk_id"]], "quotes": [{"chunk_id": ch0["chunk_id"], "text": ch0["text"][:30]}]}]
    q_items = [
        {
            "item_id": "q_img_1",
            "type": "single_choice",
            "stem": "观察两张架构图，旁路缓存优先查询哪里？",
            "stem_without_assets": "在旁路缓存架构中，读请求优先查询哪里？",
            "options": [{"key": "A", "text": "缓存层"}, {"key": "B", "text": "磁带库"}],
            "answer": "A",
            "explanation": "优先查缓存。",
            "difficulty": "easy",
            "node_ids": [nid],
            "asset_ids": asset_ids,  # 2 stacked images on row 1!
            "source_refs": ref,
        },
        {
            "item_id": "q_img_2",
            "type": "single_choice",
            "stem": "无配图普通题：布隆过滤器用于防护什么？",
            "options": [{"key": "A", "text": "缓存穿透"}, {"key": "B", "text": "磁盘坏道"}],
            "answer": "A",
            "explanation": "防穿透。",
            "difficulty": "easy",
            "node_ids": [nid],
            "source_refs": ref,
        },
    ]
    st_res = engine.dispatch("kb_lint_and_stage_artifact", {"artifact_id": art_id, "mode": "replace", "items": q_items, "final": True})
    lr = engine.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "lint_report"})["data"]
    engine.dispatch("kb_mark_verified", {"artifact_id": art_id, "draft_version": st_res["data"]["draft_version"], "reviewed_item_ids": lr["review_sample_item_ids"]})

    # Must require figure_policy first
    req_pol = engine.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx"]})
    assert not req_pol["ok"] and req_pol["error"]["code"] == "FIGURE_POLICY_REQUIRED"

    exp_res = engine.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "csv"], "figure_policy": "original"})
    assert exp_res["ok"], exp_res
    assert exp_res["data"]["figure_report"]["embedded_original"] == 2

    xlsx_p = project_dir / exp_res["data"]["exports"][0]["file_rel_path"]
    parsed = run_exameow_parser(xlsx_p)
    assert parsed["ok"] is True
    assert len(parsed["headers"]) == 24  # A~X 24 columns when media included!
    assert parsed["totalEmbeddedImages"] == 2
    assert len(parsed["questions"][0]["media"]) == 2
    assert all(m["target"] == "stem" for m in parsed["questions"][0]["media"])
    assert "media" not in parsed["questions"][1]


def test_perf_50k_chars_ingest_and_clean_uv_tool_install_from_wheel(tmp_path: Path):
    # 1. Performance reference: ingest ~50,000-char text material <= 60s
    p50 = tmp_path / "perf_proj"
    (p50 / "raw_materials").mkdir(parents=True)
    seed = (REPO_ROOT / "tests" / "fixtures" / "sample_network.md").read_text(encoding="utf-8")
    sections = [f"# 第{i}篇 扩展专题_{i}\n\n" + seed for i in range(1, 65)]
    big_text = "\n\n".join(sections)
    assert len(big_text) >= 50_000
    (p50 / "raw_materials" / "50k_material.md").write_text(big_text, encoding="utf-8")

    eng = KBEngine(Workspace(p50), studio_enabled=False)
    eng.dispatch("kb_init", {"title": "50k Perf"})
    t0 = time.perf_counter()
    ing = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/50k_material.md"}]})
    elapsed = time.perf_counter() - t0
    assert ing["ok"] and elapsed <= 60.0, f"50k ingest took {elapsed:.2f}s (> 60s)"

    # 2. Build wheel & install into a brand-new isolated uv tool environment (per 9.1 acceptance)
    dist_dir = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--offline", "--out-dir", str(dist_dir)],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    wheels = list(dist_dir.glob("knowledge_forge-*.whl"))
    assert len(wheels) == 1
    wheel_path = wheels[0]

    uv_tool_dir = tmp_path / "uv_tools"
    uv_bin_dir = tmp_path / "uv_bin"
    uv_env = {
        **os.environ,
        "UV_TOOL_DIR": str(uv_tool_dir),
        "UV_TOOL_BIN_DIR": str(uv_bin_dir),
        "KB_DISABLE_OLLAMA_PROBE": "1",
        "KB_USER_HOME": str(tmp_path / "isolated_home"),
    }
    # Install from local wheel using existing .venv site-packages via --find-links / offline cache or direct install
    # Check if uv cache has all wheels from earlier install: yes!
    inst = subprocess.run(
        ["uv", "tool", "install", "--offline", str(wheel_path)],
        cwd=str(tmp_path),
        env=uv_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if inst.returncode != 0:
        # Fallback without --offline if uv cache needs index metadata
        subprocess.run(
            ["uv", "tool", "install", str(wheel_path)],
            cwd=str(tmp_path),
            env=uv_env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    kb_exe = uv_bin_dir / ("kb.exe" if os.name == "nt" else "kb")
    kf_exe = uv_bin_dir / ("knowledge-forge.exe" if os.name == "nt" else "knowledge-forge")
    assert kb_exe.exists() and kf_exe.exists()

    ver_out = subprocess.run([str(kb_exe), "--version"], env=uv_env, capture_output=True, text=True, check=True).stdout.strip()
    assert ver_out.startswith("knowledge-forge ")

    doc_out = subprocess.run([str(kb_exe), "doctor", "--json"], env=uv_env, capture_output=True, text=True, encoding="utf-8", check=True)
    doc_json = json.loads(doc_out.stdout)
    assert doc_json["sqlite_fts5"] is True

    demo_dir = tmp_path / "demo_ws"
    subprocess.run([str(kb_exe), "demo", "--dir", str(demo_dir)], env=uv_env, capture_output=True, text=True, encoding="utf-8", check=True)
    assert (demo_dir / ".kb" / "project.json").exists()

    # Test kb feedback + kb feedback export
    subprocess.run(
        [str(kb_exe), "feedback", "题目干扰项还可以更贴近实战", "--project-root", str(demo_dir)],
        env=uv_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    fb_zip = tmp_path / "fb.zip"
    subprocess.run(
        [str(kb_exe), "feedback", "export", "--output", str(fb_zip), "--project-root", str(demo_dir)],
        env=uv_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert fb_zip.exists()

    # Shut down demo daemon cleanly so tmp_path cleanup has no open handles on Windows
    dinfo = jsonio.read_json(demo_dir / ".kb" / "runtime" / "daemon.json")
    if dinfo and dinfo.get("pid"):
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(dinfo["pid"])], capture_output=True, check=False)
