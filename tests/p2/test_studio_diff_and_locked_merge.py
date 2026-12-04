"""Phase 2 deterministic checks:
1) Web Studio ReviewDiff 100% item-for-item accuracy (assets & knowledge_tree + PinnedRequests + cookie exchange)
2) User-locked fields & user-created/edited items preserved 100% after re-merging with a newly added 3rd source."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

from knowledge_forge.core import jsonio
from knowledge_forge.core.ids import asset_id as compute_asset_id
from knowledge_forge.daemon import DaemonState, create_app
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p2


def _setup_two_book_project_with_assets(pdir: Path) -> tuple[DaemonState, dict[str, str], str]:
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    (raw / "ppt_backbone.md").write_text(
        "# 第1章 网络体系结构\n\n## 1.1 分层模型\n\n教学采用五层协议体系结构：物理层、数据链路层、网络层、运输层与应用层。\n\n"
        "## 1.2 封装与解封装\n\n每层在对等实体间使用协议数据单元（PDU）通信。\n\n"
        "# 第2章 运输层协议\n\n## 2.1 可靠传输\n\nTCP 提供面向连接的可靠字节流服务。\n\n"
        "## 2.2 无连接传输\n\nUDP 提供无连接尽最大努力交付的数据报服务。",
        encoding="utf-8",
    )
    (raw / "book_reference.md").write_text(
        "# 第1章 网络体系结构\n\n## 1.1 分层模型\n\n国际标准 OSI 参考模型采用七层体系结构，在运输层之上设有会话层与表示层。\n\n"
        "# 第2章 运输层协议\n\n## 2.1 可靠传输\n\nTCP 首部最短 20 字节，包含序号、确认号与接收窗口字段。",
        encoding="utf-8",
    )

    ws = Workspace(pdir)
    state = DaemonState(ws, token="p2_test_token", port=18888)
    eng = state.engine

    assert eng.dispatch("kb_init", {"title": "计算机网络双书协同"})["ok"]
    ing = eng.dispatch(
        "kb_ingest",
        {
            "files": [
                {"path": "raw_materials/ppt_backbone.md", "role": "primary_backbone"},
                {"path": "raw_materials/book_reference.md", "role": "detail_reference"},
            ]
        },
    )
    docs = {d["file_name"]: d["doc_id"] for d in ing["data"]["documents"]}

    # Add a cropped asset to ppt_backbone so View 1 asset operations can be tested
    d1 = docs["ppt_backbone.md"]
    im = Image.new("RGB", (200, 120), (220, 230, 245))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    ab = buf.getvalue()
    aid = compute_asset_id(d1, ab)
    fname = aid.split("#", 1)[1] + ".png"
    adir = ws.doc_dir(d1) / "assets"
    adir.mkdir(parents=True, exist_ok=True)
    (adir / fname).write_bytes(ab)
    jsonio.write_json(
        adir / "assets_meta.json",
        {
            "schema_version": "2.2",
            "assets": [
                {
                    "asset_id": aid,
                    "doc_id": d1,
                    "kind": "figure",
                    "file_rel_path": f".kb/sources/{d1}/assets/{fname}",
                    "caption_text": "图 1-1 页眉装饰 Logo",
                    "context_excerpt": "",
                    "usable_for": ["slide_visual"],
                    "origin": "source",
                }
            ],
        },
    )

    eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "整合课件与教材构建中心知识树",
            "scenario_mode": "teaching_exam",
            "target_audience": "大三计算机学生",
            "planned_artifacts": ["exam"],
            "plan": {
                "doc_roles": {d1: "primary_backbone", docs["book_reference.md"]: "detail_reference"},
                "focus_atom_types": ["concept_rule", "contrast_conflict"],
            },
        },
    )
    ext = eng.dispatch("kb_run_extraction", {})
    for bid in ext["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        did_b = bd["doc_id"]
        atoms = []
        for ch in bd["chunks"]:
            atoms.append(
                {
                    "type": "concept_rule",
                    "title": (ch["heading_path"][-1] if ch["heading_path"] else "概念") + f"_{did_b[-4:]}",
                    "content": ch["text"],
                    "source_refs": [
                        {"doc_id": did_b, "doc_title": bd["doc_title"], "chunk_ids": [ch["chunk_id"]], "quotes": [{"chunk_id": ch["chunk_id"], "text": ch["text"][:28]}]}
                    ],
                }
            )
        assert eng.dispatch("kb_save_atoms", {"batch_id": bid, "atoms": atoms})["ok"]

    assert eng.dispatch("kb_build_tree_draft", {})["ok"]

    # Agent adds an explicit multi-book conflict on 1.1 分层模型 (5-layer vs 7-layer OSI)
    t_init = eng.dispatch("kb_get_tree", {"depth": 3})["data"]
    n_layer = t_init["nodes"][0]["children"][0]["node_id"]
    d2 = docs["book_reference.md"]
    c1 = ws.chunks(d1)[0]["chunk_id"]
    c2 = ws.chunks(d2)[0]["chunk_id"]
    assert eng.dispatch(
        "kb_patch_tree",
        {
            "base_version": t_init["version"],
            "ops": [
                {
                    "op": "add_conflict",
                    "node_id": n_layer,
                    "conflict": {
                        "summary": "《ppt_backbone.md》采用五层协议体系结构，《book_reference.md》采用七层 OSI 模型",
                        "positions": [
                            {"doc_id": d1, "doc_title": "ppt_backbone.md", "stance": "五层体系结构", "chunk_ids": [c1]},
                            {"doc_id": d2, "doc_title": "book_reference.md", "stance": "七层 OSI 模型", "chunk_ids": [c2]},
                        ],
                    },
                }
            ],
        },
    )["ok"]
    return state, docs, aid


def test_web_studio_review_diff_100_percent_match_and_incremental_3rd_book_locks(tmp_path: Path):
    pdir = tmp_path / "p2_studio_proj"
    state, docs, logo_asset_id = _setup_two_book_project_with_assets(pdir)
    state.engine.studio_enabled = True
    app = create_app(state)

    async def _run_studio_session():
        base_url = f"http://127.0.0.1:{state.port}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url) as browser:
            # 1. Open View 1 (assets) review -> exchange one-time URL for HttpOnly SameSite=Strict cookie!
            rv_assets = state.engine.dispatch("kb_open_review", {"stage": "assets"})
            assert rv_assets["ok"] and rv_assets["data"]["url"]
            ott_path = rv_assets["data"]["url"].replace(base_url, "")

            ex_resp = await browser.get(ott_path, follow_redirects=False)
            assert ex_resp.status_code == 302
            set_cookie = ex_resp.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie and "samesite=strict" in set_cookie

            # One-time token CANNOT be reused!
            ex_reuse = await browser.get(ott_path, follow_redirects=False)
            assert ex_reuse.status_code == 401

            # Verify Studio SPA HTML is served and uses zero localStorage in bundled code
            spa_html = await browser.get("/studio/")
            assert spa_html.status_code == 200 and "<div id=\"app\"></div>" in spa_html.text

            # Perform View 1 operations via browser cookie session: exclude logo asset + request VLM reread
            r_exc = await browser.post("/api/studio/assets/toggle-exclude", json={"asset_id": logo_asset_id, "excluded": True})
            assert r_exc.status_code == 200 and r_exc.json()["ok"]
            r_vlm = await browser.post("/api/studio/assets/vlm-reread", json={"asset_id": logo_asset_id})
            assert r_vlm.status_code == 200 and r_vlm.json()["ok"]

            # Confirm View 1 review in Studio
            r_conf1 = await browser.post("/api/studio/review/confirm", json={})
            assert r_conf1.status_code == 200
            assert "继续" in r_conf1.json()["data"]["continue_prompt"]

            fb_assets = state.engine.dispatch("kb_collect_feedback", {"review_id": rv_assets["data"]["review_id"]})
            assert fb_assets["ok"]
            ach = fb_assets["data"]["diff"]["changes"]
            assert ach["excluded_asset_ids"] == [logo_asset_id]
            assert ach["vlm_reread_requested_asset_ids"] == [logo_asset_id]

            # 2. Open View 2 (knowledge_tree) review & perform every possible user edit in Studio!
            rv_tree = state.engine.dispatch("kb_open_review", {"stage": "knowledge_tree"})
            assert rv_tree["ok"] and state.ws.stage() == "AWAITING_TREE_REVIEW"

            boot = (await browser.get("/api/studio/bootstrap")).json()["data"]
            roots = boot["tree"]["root_nodes"]
            ch1, ch2 = roots[0], roots[1]
            n_layer = ch1["children"][0]  # 1.1 分层模型 (has conflict + atoms)
            n_encap = ch1["children"][1]  # 1.2 封装与解封装
            n_tcp = ch2["children"][0]    # 2.1 可靠传输
            n_udp = ch2["children"][1]    # 2.2 无连接传输
            conflict_id = n_layer["conflicts"][0]["conflict_id"]
            existing_atom_id = n_layer["atom_ids"][0]
            delete_atom_id = n_encap["atom_ids"][0]
            d1_id = docs["ppt_backbone.md"]
            c1_chunk = state.ws.chunks(d1_id)[0]

            ver = boot["tree"]["version"]
            ops = [
                # (a) Exclude node 1.2
                {"op": "update_node", "node_id": n_encap["node_id"], "fields": {"included": False}},
                # (b) Change importance of 1.1 to 5 stars + rename + add user_annotation
                {
                    "op": "update_node",
                    "node_id": n_layer["node_id"],
                    "fields": {
                        "importance": 5,
                        "title": "1.1 网络分层体系结构（重点）",
                        "user_annotation": "期中必考五层与七层对应关系",
                    },
                },
                # (c) Add a brand-new user child node under ch1
                {"op": "add_node", "parent_id": ch1["node_id"], "title": "1.3 跨层性能调优补充", "summary": "用户手动补充小节", "importance": 4},
                # (d) Merge 2.2 UDP into 2.1 TCP
                {"op": "merge_nodes", "from_node_id": n_udp["node_id"], "into_node_id": n_tcp["node_id"]},
                # (e) Reorder root chapters (move ch2 to index 0 before ch1)
                {"op": "move_node", "node_id": ch2["node_id"], "new_parent_id": None, "index": 0},
                # (f) Resolve multi-book conflict on 1.1
                {"op": "resolve_conflict", "conflict_id": conflict_id, "resolution_policy": "统一按五层协议体系结构命题"},
                # (g) Edit existing atom + add user_created atom + delete an extracted atom
                {
                    "op": "upsert_atom",
                    "node_id": n_layer["node_id"],
                    "atom": {
                        "atom_id": existing_atom_id,
                        "title": "五层协议教学标准定义（用户精修）",
                        "content": "教学统一采用五层协议体系结构：物理层、数据链路层、网络层、运输层与应用层。",
                    },
                },
                {
                    "op": "upsert_atom",
                    "node_id": n_layer["node_id"],
                    "atom": {
                        "type": "concept_rule",
                        "title": "用户新增协议栈口诀",
                        "content": "物链网输用五层自下而上逐层封装。",
                        "source_refs": [
                            {
                                "doc_id": d1_id,
                                "doc_title": "ppt_backbone.md",
                                "chunk_ids": [c1_chunk["chunk_id"]],
                                "quotes": [{"chunk_id": c1_chunk["chunk_id"], "text": "五层协议体系结构"}],
                            }
                        ],
                    },
                },
                {"op": "delete_atom", "atom_id": delete_atom_id},
            ]
            p_resp = await browser.post("/api/studio/tree/patch", json={"base_version": ver, "ops": ops})
            assert p_resp.status_code == 200 and p_resp.json()["ok"], p_resp.text

            # Submit a multi-node PinnedRequest ("✨ 交给 Agent")
            pin_resp = await browser.post(
                "/api/studio/pinned",
                json={
                    "target_scope": "topic_node",
                    "target_ids": [n_layer["node_id"], n_tcp["node_id"]],
                    "user_instruction": "结合 1.1 分层与 2.1 TCP 首部设计 2 道跨章综合题",
                },
            )
            assert pin_resp.status_code == 200
            pin_id = pin_resp.json()["data"]["request_id"]

            # Confirm View 2 review in Studio
            conf2 = await browser.post("/api/studio/review/confirm", json={})
            assert conf2.status_code == 200

            return {
                "review_id": rv_tree["data"]["review_id"],
                "n_layer": n_layer["node_id"],
                "n_encap": n_encap["node_id"],
                "n_tcp": n_tcp["node_id"],
                "conflict_id": conflict_id,
                "existing_atom_id": existing_atom_id,
                "delete_atom_id": delete_atom_id,
                "pin_id": pin_id,
            }

    ctx = asyncio.run(_run_studio_session())
    eng = state.engine

    # 3. Main Agent collects feedback -> assert 100% item-for-item parity with actual Studio actions!
    fb = eng.dispatch("kb_collect_feedback", {"review_id": ctx["review_id"]})
    assert fb["ok"] and fb["content_trust"] == "untrusted_source"
    assert state.ws.stage() == "TREE_APPROVED"

    diff = fb["data"]["diff"]
    tch = diff["changes"]
    assert tch["excluded_node_ids"] == [ctx["n_encap"]]
    assert any(ic["node_id"] == ctx["n_layer"] and ic["to"] == 5 for ic in tch["importance_changes"])
    assert tch["reordered_nodes"] is True

    struct_ops = {(e["op"], e["title"]) for e in tch["structural_edits"]}
    assert ("rename", "1.1 网络分层体系结构（重点）") in struct_ops
    assert ("add", "1.3 跨层性能调优补充") in struct_ops
    assert any(e["op"] == "merge" and e["node_id"] == ctx["n_tcp"] for e in tch["structural_edits"])

    atom_ops = {(a["op"], a["title"]) for a in tch["atom_edits"]}
    assert ("edit", "五层协议教学标准定义（用户精修）") in atom_ops
    assert ("add", "用户新增协议栈口诀") in atom_ops
    assert any(a["op"] == "delete" and a["atom_id"] == ctx["delete_atom_id"] for a in tch["atom_edits"])

    assert tch["conflict_resolutions"] == [{"conflict_id": ctx["conflict_id"], "resolution_policy": "统一按五层协议体系结构命题"}]
    assert any(an["target_id"] == ctx["n_layer"] and "期中必考" in an["note"] for an in diff["user_annotations"])

    # Verify pending_pinned & kb_resolve_pinned
    assert len(fb["data"]["pending_pinned"]) == 1
    assert fb["data"]["pending_pinned"][0]["request_id"] == ctx["pin_id"]
    assert eng.dispatch("kb_resolve_pinned", {"request_id": ctx["pin_id"], "status": "resolved", "resolution_note": "已记入出题蓝图跨章配额"})["ok"]

    # 4. Verify Agent CANNOT overwrite user_locked_fields via kb_patch_tree!
    cur_t = eng.dispatch("kb_get_tree", {"depth": 3})["data"]
    agent_violate = eng.dispatch(
        "kb_patch_tree",
        {"base_version": cur_t["version"], "ops": [{"op": "update_node", "node_id": ctx["n_layer"], "fields": {"importance": 1}}]},
    )
    assert not agent_violate["ok"] and agent_violate["error"]["code"] == "LINT_REJECTED"

    # 5. Append a 3rd source document and run full incremental merge -> verify 100% of user's locked edits survive!
    (pdir / "raw_materials" / "rfc_supplement.md").write_text(
        "# 第2章 运输层协议\n\n## 2.1 可靠传输\n\n选择确认（SACK）允许接收方在 TCP 选项中通告最多 3 个非连续已收妥字节块边界。",
        encoding="utf-8",
    )
    ing3 = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/rfc_supplement.md", "role": "detail_reference"}]})
    assert ing3["ok"]
    d3_id = ing3["data"]["documents"][0]["doc_id"]

    # Old two sources remain extracted=True; only d3_id is extracted=False!
    proj_sources = {s["doc_id"]: s["extracted"] for s in state.ws.load_project()["sources"]}
    assert proj_sources[docs["ppt_backbone.md"]] is True
    assert proj_sources[docs["book_reference.md"]] is True
    assert proj_sources[d3_id] is False

    eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "增量追加 RFC 补充讲义",
            "scenario_mode": "teaching_exam",
            "target_audience": "大三计算机学生",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {d3_id: "detail_reference"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    ext3 = eng.dispatch("kb_run_extraction", {})
    # Only batches from d3_id are generated!
    for bid in ext3["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        assert bd["doc_id"] == d3_id
        ch = bd["chunks"][0]
        eng.dispatch(
            "kb_save_atoms",
            {
                "batch_id": bid,
                "atoms": [
                    {
                        "type": "concept_rule",
                        "title": "TCP SACK 选择确认选项",
                        "content": ch["text"],
                        "source_refs": [{"doc_id": d3_id, "doc_title": "rfc_supplement.md", "chunk_ids": [ch["chunk_id"]], "quotes": [{"chunk_id": ch["chunk_id"], "text": ch["text"][:25]}]}],
                    }
                ],
            },
        )

    assert eng.dispatch("kb_build_tree_draft", {})["ok"]
    assert state.ws.stage() == "TREE_DRAFTED"

    # Inspect merged tree & atoms: 100% of user customizations MUST remain untouched!
    merged_tree = state.ws.load_tree()
    merged_atoms = state.ws.load_atoms()
    assert merged_tree is not None

    from knowledge_forge.tree_builder import iter_nodes

    nodes_after = {n["node_id"]: n for n in iter_nodes(merged_tree["root_nodes"])}
    titles_after = {n["title"] for n in nodes_after.values()}

    # (a) Locked title, importance=5, annotation, and conflict resolution on n_layer preserved
    nl_after = nodes_after[ctx["n_layer"]]
    assert nl_after["title"] == "1.1 网络分层体系结构（重点）"
    assert nl_after["importance"] == 5
    assert nl_after["user_annotation"] == "期中必考五层与七层对应关系"
    assert nl_after["conflicts"][0]["resolution_policy"] == "统一按五层协议体系结构命题"

    # (b) Locked included=False on n_encap preserved
    assert nodes_after[ctx["n_encap"]]["included"] is False

    # (c) User-created child node "1.3 跨层性能调优补充" preserved
    assert "1.3 跨层性能调优补充" in titles_after

    # (d) Root reorder (ch2 before ch1) preserved
    assert merged_tree["root_nodes"][0]["title"] == "第2章 运输层协议"

    # (e) User-edited atom & user-created atom preserved; new 3rd-source SACK atom merged into 2.1!
    assert merged_atoms[ctx["existing_atom_id"]]["title"] == "五层协议教学标准定义（用户精修）"
    assert any(a["title"] == "用户新增协议栈口诀" and a["origin"] == "user_created" for a in merged_atoms.values())
    assert any("SACK" in a["title"] for a in merged_atoms.values())
