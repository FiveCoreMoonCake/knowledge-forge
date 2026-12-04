"""Phase 3 deterministic checks:
1) Single-question regeneration isolates target item without disturbing sibling items or version invariants;
   View 3 blueprint slider ReviewDiff, cross-chapter synthesis, semantic dedup, and daemon-persisted interactive quiz.
2) All 6 deterministic `code` figure spec renderers (with SVG XSS sanitization) + all 3 figure policies
   (`original`, `omit`, `redraw`) verified against actual embedded media inside .xlsx and .docx;
   unapproved (`pending` / `rejected`) redrawn figures NEVER enter exported files."""

from __future__ import annotations

import asyncio
import copy
import io
import zipfile
from pathlib import Path

import docx
import httpx
import numpy as np
import pytest
from PIL import Image

from knowledge_forge.core import jsonio
from knowledge_forge.core.ids import asset_id as compute_asset_id
from knowledge_forge.daemon import DaemonState, create_app
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p3


def _count_zip_media(path: Path, prefix: str) -> list[bytes]:
    with zipfile.ZipFile(str(path), "r") as zf:
        media_names = sorted(n for n in zf.namelist() if n.startswith(prefix))
        return [zf.read(n) for n in media_names]


def test_view3_blueprint_quiz_and_single_item_regeneration_isolation(tmp_path: Path):
    pdir = tmp_path / "p3_exam_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    (raw / "net_ch1_ch2.md").write_text(
        "# 第1章 链路层差错控制\n\n循环冗余校验（CRC）通过模 2 多项式除法计算帧检验序列（FCS），仅提供无比特差错检测而不直接纠错。\n\n"
        "# 第2章 运输层拥塞控制\n\nTCP 慢启动阶段每经过一个 RTT 将拥塞窗口翻倍；收到 3 个重复 ACK 时触发快重传与快恢复。",
        encoding="utf-8",
    )

    ws = Workspace(pdir)
    state = DaemonState(ws, token="p3_tok", port=18901)
    state.engine.studio_enabled = True
    eng = state.engine

    # Attach semantic embedder for semantic dedup check
    def _semantic_embed(texts: list[str]) -> np.ndarray:
        vecs = []
        for t in texts:
            v = np.zeros(32, dtype=np.float32)
            # Map semantically equivalent congestion-window phrasing onto the same basis dimensions
            if "慢启动" in t or "拥塞窗口" in t or "翻倍" in t:
                v[0] = 1.0
            for i, ch in enumerate(t):
                v[1 + (ord(ch) % 31)] += 0.05
            v /= np.linalg.norm(v)
            vecs.append(v)
        return np.vstack(vecs)

    eng.embed_fn = _semantic_embed

    assert eng.dispatch("kb_init", {"title": "网络期末精选题库"})["ok"]
    ing = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/net_ch1_ch2.md", "role": "primary_backbone"}]})
    doc_id = ing["data"]["documents"][0]["doc_id"]

    eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "生成含跨章综合题的高质量考卷",
            "scenario_mode": "teaching_exam",
            "target_audience": "本科生",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    ext = eng.dispatch("kb_run_extraction", {})
    for bid in ext["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        atoms = [
            {
                "type": "concept_rule",
                "title": f"考点_{c['chunk_id'][-6:]}",
                "content": c["text"],
                "source_refs": [{"doc_id": doc_id, "doc_title": "net", "chunk_ids": [c["chunk_id"]], "quotes": [{"chunk_id": c["chunk_id"], "text": c["text"][:30]}]}],
            }
            for c in bd["chunks"]
        ]
        eng.dispatch("kb_save_atoms", {"batch_id": bid, "atoms": atoms})

    eng.dispatch("kb_build_tree_draft", {})
    t_init = eng.dispatch("kb_get_tree", {"depth": 2})["data"]
    n1, n2 = t_init["nodes"][0]["node_id"], t_init["nodes"][1]["node_id"]
    eng.dispatch(
        "kb_patch_tree",
        {"base_version": t_init["version"], "ops": [{"op": "set_relation", "from_node_id": n1, "to_node_id": n2, "relation": "prerequisite"}]},
    )
    rv_t = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    eng.dispatch("kb_collect_feedback", {"review_id": rv_t["data"]["review_id"], "force_confirm": True})

    # Save initial 3-item blueprint, then adjust slider quota to 4 items in View 3 Studio!
    bp = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 3,
                "cells": [
                    {"node_id": n1, "item_type": "single_choice", "difficulty": "easy", "count": 1},
                    {"node_id": n2, "item_type": "true_false", "difficulty": "easy", "count": 1},
                    {"node_id": n1, "item_type": "short_answer", "difficulty": "hard", "count": 1},
                ],
                "cross_chapter": {"count": 1, "node_pairs": [[n1, n2]]},
            },
        },
    )
    art_id = bp["data"]["artifact_id"]
    rv_bp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": art_id})

    app = create_app(state)
    auth_hdr = {"Authorization": f"Bearer {state.token}"}

    async def _studio_adjust_blueprint():
        base_url = f"http://127.0.0.1:{state.port}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url, headers=auth_hdr) as client:
            boot = (await client.get("/api/studio/bootstrap")).json()["data"]
            cur_bp = boot["artifacts"][0]["blueprint"]
            cells = copy.deepcopy(cur_bp["cells"])
            cells[0]["count"] = 2  # Slider adjusted from 1 -> 2 (total 3 -> 4)
            upd = await client.post(
                "/api/studio/artifact/blueprint",
                json={"artifact_id": art_id, "base_version": cur_bp["version"], "blueprint": {**cur_bp, "cells": cells}},
            )
            assert upd.status_code == 200 and upd.json()["data"]["blueprint"]["total_items"] == 4
            conf = await client.post("/api/studio/review/confirm", json={})
            assert conf.status_code == 200

    asyncio.run(_studio_adjust_blueprint())
    fb_bp = eng.dispatch("kb_collect_feedback", {"review_id": rv_bp["data"]["review_id"]})
    assert fb_bp["ok"]
    qchanges = fb_bp["data"]["diff"]["changes"]["quota_changes"]
    assert qchanges == [{"node_id": n1, "item_type": "single_choice", "difficulty": "easy", "from": 1, "to": 2}]

    chunks = ws.chunks(doc_id)
    ref1 = [{"doc_id": doc_id, "doc_title": "net", "chunk_ids": [chunks[0]["chunk_id"]], "quotes": [{"chunk_id": chunks[0]["chunk_id"], "text": chunks[0]["text"][:28]}]}]
    ref2 = [{"doc_id": doc_id, "doc_title": "net", "chunk_ids": [chunks[1]["chunk_id"]], "quotes": [{"chunk_id": chunks[1]["chunk_id"], "text": chunks[1]["text"][:28]}]}]

    # Test semantic dedup: two differently worded questions both asking about slow-start doubling -> DUPLICATE_STEM!
    sem_dup_check = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": art_id,
            "mode": "replace",
            "items": [
                {
                    "item_id": "sd_1",
                    "type": "true_false",
                    "stem": "慢启动期间每过一轮往返，拥塞窗口就会翻倍。",
                    "answer": "True",
                    "explanation": "指数增长。",
                    "difficulty": "easy",
                    "node_ids": [n2],
                    "source_refs": ref2,
                },
                {
                    "item_id": "sd_2",
                    "type": "true_false",
                    "stem": "在 TCP 慢启动机制下，拥塞窗口随每个 RTT 成倍扩大。",
                    "answer": "True",
                    "explanation": "同样考慢启动翻倍。",
                    "difficulty": "easy",
                    "node_ids": [n2],
                    "source_refs": ref2,
                },
            ],
            "final": True,
        },
    )
    assert any(f["code"] == "DUPLICATE_STEM" for f in sem_dup_check["data"]["findings"])

    # Now stage 4 distinct items matching the updated 4-item blueprint (including 1 cross-chapter item)
    eng.embed_fn = None  # restore clean lexical dedup for distinct stems
    four_items = [
        {
            "item_id": "q_1",
            "type": "single_choice",
            "stem": "CRC 循环冗余校验在数据链路层主要承担什么职责？",
            "options": [{"key": "A", "text": "比特差错检测"}, {"key": "B", "text": "路由路径规划"}],
            "answer": "A",
            "explanation": "CRC 负责检错。",
            "difficulty": "easy",
            "node_ids": [n1],
            "source_refs": ref1,
        },
        {
            "item_id": "q_2",
            "type": "single_choice",
            "stem": "帧检验序列 FCS 是由哪种数学运算得出的余数？",
            "options": [{"key": "A", "text": "模 2 多项式除法"}, {"key": "B", "text": "矩阵特征值分解"}],
            "answer": "A",
            "explanation": "模 2 除法。",
            "difficulty": "easy",
            "node_ids": [n1],
            "source_refs": ref1,
        },
        {
            "item_id": "q_3",
            "type": "true_false",
            "stem": "收到 3 个重复 ACK 时会立即触发快重传机制。",
            "answer": "True",
            "explanation": "3 个重复 ACK 触发快重传。",
            "difficulty": "easy",
            "node_ids": [n2],
            "source_refs": ref2,
        },
        {
            "item_id": "q_4",
            "type": "short_answer",
            "stem": "跨章分析：当链路层 CRC 检出坏帧并丢弃后，运输层 TCP 如何感知并调整拥塞窗口？",
            "answer": "接收端因缺口回发重复 ACK 或发送端超时重传，进而触发快恢复或慢启动调整拥塞窗口。",
            "explanation": "链路丢弃传导至运输层重传与拥塞控制。",
            "difficulty": "hard",
            "node_ids": [n1, n2],
            "is_cross_chapter": True,
            "source_refs": ref1 + ref2,
        },
    ]
    st_ok = eng.dispatch("kb_lint_and_stage_artifact", {"artifact_id": art_id, "mode": "replace", "items": four_items, "final": True})
    assert st_ok["ok"] and st_ok["data"]["findings"] == []
    ver_before = st_ok["data"]["draft_version"]
    bp_ver_before = eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "meta"})["data"]["blueprint_version"]

    lr = eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "lint_report"})["data"]
    assert eng.dispatch("kb_mark_verified", {"artifact_id": art_id, "draft_version": ver_before, "reviewed_item_ids": lr["review_sample_item_ids"]})["ok"]
    assert eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["interactive_quiz", "md"]})["ok"]

    # Test daemon-persisted interactive quiz grading + Pin single-question regenerate via Studio API
    async def _quiz_and_pin():
        base_url = f"http://127.0.0.1:{state.port}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url, headers=auth_hdr) as client:
            ans_r = await client.post("/api/studio/practice", json={"artifact_id": art_id, "action": "answer", "item_id": "q_1", "user_answer": "A"})
            assert ans_r.status_code == 200
            assert ans_r.json()["data"]["answers"]["q_1"]["is_correct"] is True
            pin_r = await client.post(
                "/api/studio/pinned",
                json={"target_scope": "artifact_item", "artifact_id": art_id, "target_ids": ["q_2"], "user_instruction": "改为从接收端校验余数是否为零的角度设问"},
            )
            assert pin_r.status_code == 200
            return pin_r.json()["data"]["request_id"]

    pin_req_id = asyncio.run(_quiz_and_pin())
    snapshot_before = copy.deepcopy(eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "draft"})["data"]["items"])
    by_id_before = {x["item_id"]: x for x in snapshot_before}

    # Agent regenerates ONLY q_2 via mode="upsert"
    new_q2 = {
        "item_id": "q_2",
        "type": "single_choice",
        "stem": "接收端对收到的帧执行 CRC 模 2 除法后，若无比特差错则余数应当是什么？",
        "options": [{"key": "A", "text": "全零（余数为 0）"}, {"key": "B", "text": "全 1 序列"}],
        "answer": "A",
        "explanation": "无差错时模 2 除法余数为零。",
        "difficulty": "easy",
        "node_ids": [n1],
        "source_refs": ref1,
    }
    regen_res = eng.dispatch("kb_lint_and_stage_artifact", {"artifact_id": art_id, "mode": "upsert", "items": [new_q2]})
    assert regen_res["ok"]
    eng.dispatch("kb_resolve_pinned", {"request_id": pin_req_id, "status": "resolved", "resolution_note": "已按接收端余数为零角度重出 q_2"})

    meta_after = eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "meta"})["data"]
    items_after = eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "draft"})["data"]["items"]
    by_id_after = {x["item_id"]: x for x in items_after}

    # Assertions for 9.2 P3 Check 1:
    assert [x["item_id"] for x in items_after] == ["q_1", "q_2", "q_3", "q_4"]  # exact order preserved
    assert meta_after["draft_version"] == ver_before + 1
    assert meta_after["blueprint_version"] == bp_ver_before  # blueprint version untouched
    assert meta_after["state"] == "STAGED"
    assert by_id_after["q_2"]["stem"].startswith("接收端对收到的帧执行 CRC")
    for untouched_id in ("q_1", "q_3", "q_4"):
        assert by_id_after[untouched_id] == by_id_before[untouched_id], f"{untouched_id} was unexpectedly modified!"


def test_all_6_code_figure_specs_svg_sanitization_and_3_figure_policies(tmp_path: Path):
    pdir = tmp_path / "p3_fig_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    (raw / "doc.md").write_text("# 第1章 图表实验数据\n\n实验记录了不同并发度下的吞吐率曲线与状态迁移过程。", encoding="utf-8")

    ws = Workspace(pdir)
    state = DaemonState(ws, token="p3_fig_tok", port=18902)
    eng = state.engine

    eng.dispatch("kb_init", {"title": "图表版权策略测试卷"})
    ing = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/doc.md", "role": "primary_backbone"}]})
    doc_id = ing["data"]["documents"][0]["doc_id"]

    # Create 2 distinct original source images (solid red & solid blue so byte comparison is 100% unambiguous)
    adir = ws.doc_dir(doc_id) / "assets"
    adir.mkdir(parents=True, exist_ok=True)
    orig_ids = []
    orig_bytes_map: dict[str, bytes] = {}
    for idx, rgb in enumerate([(210, 40, 40), (40, 80, 210)], start=1):
        im = Image.new("RGB", (220, 140), rgb)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        b = buf.getvalue()
        aid = compute_asset_id(doc_id, b)
        fn = aid.split("#", 1)[1] + ".png"
        (adir / fn).write_bytes(b)
        orig_ids.append(aid)
        orig_bytes_map[aid] = b

    jsonio.write_json(
        adir / "assets_meta.json",
        {
            "schema_version": "2.2",
            "assets": [
                {
                    "asset_id": orig_ids[0],
                    "doc_id": doc_id,
                    "kind": "chart",
                    "file_rel_path": f".kb/sources/{doc_id}/assets/{orig_ids[0].split('#')[1]}.png",
                    "caption_text": "图 1-1 并发吞吐率柱状图",
                    "context_excerpt": "",
                    "usable_for": ["exam_stem"],
                    "origin": "source",
                },
                {
                    "asset_id": orig_ids[1],
                    "doc_id": doc_id,
                    "kind": "figure",
                    "file_rel_path": f".kb/sources/{doc_id}/assets/{orig_ids[1].split('#')[1]}.png",
                    "caption_text": "图 1-2 复杂架构原图（无文字替代版）",
                    "context_excerpt": "",
                    "usable_for": ["exam_stem"],
                    "origin": "source",
                },
            ],
        },
    )

    # Exercise ALL 6 deterministic `code` figure spec kinds!
    six_specs = [
        ("table", {"title": "吞吐对照", "headers": ["并发数", "QPS"], "rows": [["8", "1200"], ["16", "2150"]]}),
        ("diagram", {"mermaid": 'A["空闲"] -->|收到请求| B["处理中"]\nB -->|完成| C["返回"]'}),
        ("formula", {"latex": r"R = \frac{W}{RTT}"}),
        ("plot", {"expression": "sin(x) * exp(-0.2 * x)", "domain": [0, 6.28], "title": "阻尼振荡"}),
        (
            "svg",
            {
                "svg": '<svg width="300" height="160" onload="alert(1)"><script>evil()</script>'
                '<image href="https://evil.example.com/track.png"/>'
                '<rect x="20" y="20" width="120" height="80" stroke="#1e293b" fill="#e0e7ff"/>'
                '<text x="35" y="65">Safe SVG</text></svg>'
            },
        ),
        (
            "chart",
            {
                "chart_type": "bar",
                "title": "并发吞吐率重绘图",
                "x": ["8线程", "16线程"],
                "series": [{"name": "QPS", "values": [1200, 2150]}],
                "uncertain_values": ["32线程峰值模糊未录入"],
            },
        ),
    ]
    last_redrawn_for_a0 = ""
    for skind, sbody in six_specs:
        r_spec = eng.dispatch("kb_save_figure_spec", {"asset_id": orig_ids[0], "kind": skind, "spec": sbody})
        assert r_spec["ok"], (skind, r_spec)
        assert r_spec["data"]["review"] == "pending"
        assert (pdir / r_spec["data"]["preview_rel_path"]).exists()
        if skind == "svg":
            # Verify malicious script, onload, and external href were sanitized & reported in warnings!
            assert len(r_spec["data"]["warnings"]) >= 3
            saved_spec_short = r_spec["data"]["redrawn_asset_id"].split("#")[1]
            saved_svg = jsonio.read_json(adir / "figure_specs" / f"{saved_spec_short}.json")["spec"]["svg"]
            assert "<script" not in saved_svg and "onload" not in saved_svg and "evil.example.com" not in saved_svg
        if skind == "chart":
            assert any("32线程" in w for w in r_spec["data"]["warnings"])
            last_redrawn_for_a0 = r_spec["data"]["redrawn_asset_id"]

    # Also render a redrawn candidate for orig_ids[1] (which we will REJECT in review!)
    r_spec_a1 = eng.dispatch(
        "kb_save_figure_spec",
        {"asset_id": orig_ids[1], "kind": "diagram", "spec": {"nodes": [{"id": "X", "label": "模块X"}], "edges": []}},
    )
    assert r_spec_a1["ok"]
    redrawn_for_a1 = r_spec_a1["data"]["redrawn_asset_id"]

    # Drive project to VERIFIED exam with 2 illustrated items:
    # - fq_1 uses orig_ids[0] AND has stem_without_assets
    # - fq_2 uses orig_ids[1] and does NOT have stem_without_assets
    eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "带图考题策略验证",
            "scenario_mode": "teaching_exam",
            "target_audience": "学生",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    ext = eng.dispatch("kb_run_extraction", {})
    for bid in ext["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        c0 = bd["chunks"][0]
        eng.dispatch(
            "kb_save_atoms",
            {"batch_id": bid, "atoms": [{"type": "concept_rule", "title": "实验", "content": c0["text"], "source_refs": [{"doc_id": doc_id, "doc_title": "d", "chunk_ids": [c0["chunk_id"]], "quotes": [{"chunk_id": c0["chunk_id"], "text": c0["text"][:20]}]}]}]},
        )
    eng.dispatch("kb_build_tree_draft", {})
    rv_t = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})
    eng.dispatch("kb_collect_feedback", {"review_id": rv_t["data"]["review_id"], "force_confirm": True})
    nid = eng.dispatch("kb_get_tree", {})["data"]["nodes"][0]["node_id"]

    bp = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 2,
                "cells": [{"node_id": nid, "item_type": "single_choice", "difficulty": "medium", "count": 2}],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    art_id = bp["data"]["artifact_id"]
    rv_b = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": art_id, "headless": True})
    eng.dispatch("kb_collect_feedback", {"review_id": rv_b["data"]["review_id"], "force_confirm": True})

    c0 = ws.chunks(doc_id)[0]
    ref = [{"doc_id": doc_id, "doc_title": "doc.md", "chunk_ids": [c0["chunk_id"]], "quotes": [{"chunk_id": c0["chunk_id"], "text": c0["text"][:20]}]}]
    st = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": art_id,
            "mode": "replace",
            "items": [
                {
                    "item_id": "fq_1",
                    "type": "single_choice",
                    "stem": "观察图 1-1，16 线程相比 8 线程吞吐率如何变化？",
                    "stem_without_assets": "当并发数从 8 线程提升到 16 线程（QPS 从 1200 升至 2150）时，吞吐率如何变化？",
                    "options": [{"key": "A", "text": "显著上升"}, {"key": "B", "text": "降为零"}],
                    "answer": "A",
                    "explanation": "由 1200 升至 2150。",
                    "difficulty": "medium",
                    "node_ids": [nid],
                    "asset_ids": [orig_ids[0]],
                    "source_refs": ref,
                },
                {
                    "item_id": "fq_2",
                    "type": "single_choice",
                    "stem": "观察图 1-2 中的拓扑连线，核心瓶颈位于哪个模块？",
                    # No stem_without_assets!
                    "options": [{"key": "A", "text": "模块甲"}, {"key": "B", "text": "模块乙"}],
                    "answer": "A",
                    "explanation": "拓扑识图题。",
                    "difficulty": "medium",
                    "node_ids": [nid],
                    "asset_ids": [orig_ids[1]],
                    "source_refs": ref,
                },
            ],
            "final": True,
        },
    )
    lr = eng.dispatch("kb_get_artifact", {"artifact_id": art_id, "part": "lint_report"})["data"]
    eng.dispatch("kb_mark_verified", {"artifact_id": art_id, "draft_version": st["data"]["draft_version"], "reviewed_item_ids": lr["review_sample_item_ids"]})

    # 0) Without policy -> FIGURE_POLICY_REQUIRED
    assert eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "docx"]})["error"]["code"] == "FIGURE_POLICY_REQUIRED"

    xlsx_file = ws.artifact_dir(art_id) / "exports" / f"{art_id}.xlsx"
    docx_file = ws.artifact_dir(art_id) / "exports" / f"{art_id}.docx"

    # 1) Policy = 'original': embeds BOTH original images in .xlsx and .docx + personal-study disclaimer!
    eng.dispatch("kb_set_figure_policy", {"policy": "original"})
    exp_orig = eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "docx"]})
    assert exp_orig["ok"]
    rep_orig = exp_orig["data"]["figure_report"]
    assert rep_orig == {
        "policy": "original",
        "embedded_original": 2,
        "redrawn": 0,
        "replaced_by_text": 0,
        "items_dropped": [],
    }
    assert len(_count_zip_media(xlsx_file, "xl/media/")) == 2
    assert len(_count_zip_media(docx_file, "word/media/")) == 2
    d_orig = docx.Document(str(docx_file))
    assert any("仅供个人学习" in p.text for p in d_orig.paragraphs)

    # 2) Policy = 'omit': embeds ZERO images; fq_1 uses stem_without_assets, fq_2 is dropped!
    eng.dispatch("kb_set_figure_policy", {"policy": "omit"})
    exp_omit = eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "docx"]})
    assert exp_omit["ok"]
    rep_omit = exp_omit["data"]["figure_report"]
    assert rep_omit == {
        "policy": "omit",
        "embedded_original": 0,
        "redrawn": 0,
        "replaced_by_text": 1,
        "items_dropped": ["fq_2"],
    }
    assert len(_count_zip_media(xlsx_file, "xl/media/")) == 0
    assert len(_count_zip_media(docx_file, "word/media/")) == 0
    d_omit = docx.Document(str(docx_file))
    full_omit_txt = "\n".join(p.text for p in d_omit.paragraphs)
    assert "QPS 从 1200 升至 2150" in full_omit_txt
    assert "图 1-2" not in full_omit_txt

    # 3) Policy = 'redraw' BEFORE user approves any redrawn image (both are still 'pending'!):
    #    Unapproved redrawn images MUST NOT enter exports! With redraw_fallback='omit', redrawn == 0!
    eng.dispatch("kb_set_figure_policy", {"policy": "redraw", "redraw_fallback": "omit"})
    exp_pending = eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "docx"]})
    assert exp_pending["ok"]
    assert exp_pending["data"]["figure_report"]["redrawn"] == 0
    assert len(_count_zip_media(xlsx_file, "xl/media/")) == 0
    assert len(_count_zip_media(docx_file, "word/media/")) == 0

    # 4) User reviews side-by-side in View 1 Studio: APPROVES last_redrawn_for_a0, REJECTS redrawn_for_a1!
    app = create_app(state)
    auth_hdr = {"Authorization": f"Bearer {state.token}"}

    async def _review_redraws_in_studio():
        base_url = f"http://127.0.0.1:{state.port}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url, headers=auth_hdr) as client:
            r1 = await client.post("/api/studio/assets/review-redraw", json={"asset_id": last_redrawn_for_a0, "decision": "approved"})
            r2 = await client.post("/api/studio/assets/review-redraw", json={"asset_id": redrawn_for_a1, "decision": "rejected"})
            assert r1.status_code == 200 and r2.status_code == 200

    asyncio.run(_review_redraws_in_studio())

    # Export under 'redraw' (fallback='omit'):
    # - fq_1 embeds the APPROVED redrawn image (redrawn=1)
    # - fq_2's redrawn was REJECTED, so it falls back to omit -> dropped (items_dropped=['fq_2'])!
    exp_redraw = eng.dispatch("kb_compile_export", {"artifact_id": art_id, "formats": ["xlsx", "docx"]})
    assert exp_redraw["ok"]
    rep_redraw = exp_redraw["data"]["figure_report"]
    assert rep_redraw == {
        "policy": "redraw",
        "embedded_original": 0,
        "redrawn": 1,
        "replaced_by_text": 0,
        "items_dropped": ["fq_2"],
    }
    xlsx_media = _count_zip_media(xlsx_file, "xl/media/")
    docx_media = _count_zip_media(docx_file, "word/media/")
    assert len(xlsx_media) == 1 and len(docx_media) == 1
    # Verify the embedded image is NOT the original red/blue PNG bytes!
    assert xlsx_media[0] != orig_bytes_map[orig_ids[0]] and xlsx_media[0] != orig_bytes_map[orig_ids[1]]
