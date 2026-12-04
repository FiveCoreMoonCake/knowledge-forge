"""Review baseline snapshot, deterministic ReviewDiff calculation, and text digests (spec 3.4, 5.3, 6)."""

from __future__ import annotations

from typing import Any

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.tree_builder import iter_nodes
from knowledge_forge.workspace import Workspace, now_iso

REVIEW_STAGES = {"assets", "knowledge_tree", "artifact_blueprint", "artifact_draft"}


def build_text_digest(ws: Workspace, stage: str, artifact_id: str | None = None) -> str:
    """Deterministic <= 1,500-char text summary for headless review (spec 5.3)."""
    lines: list[str] = []
    if stage == "assets":
        proj = ws.load_project()
        lines.append("【资料与图表资产摘要】")
        for s in proj.get("sources") or []:
            lines.append(f"- {s['file_name']} ({s['doc_id']}): 角色={s['role']}, 图表数={s.get('asset_count', 0)}")
    elif stage == "knowledge_tree":
        tree = ws.load_tree() or {}
        lines.append(f"【中心知识树摘要 (v{tree.get('version', 1)})】")
        for rn in tree.get("root_nodes") or []:
            sub_atoms = sum(len(n.get("atom_ids") or []) for n in iter_nodes([rn]))
            sub_conf = sum(len(n.get("conflicts") or []) for n in iter_nodes([rn]))
            inc = "✓" if rn.get("included", True) else "✗"
            stars = "★" * int(rn.get("importance", 3))
            lines.append(
                f"- [{inc}] {rn['title']} ({stars}, 共现={rn.get('cross_source_count', 0)}, 原子={sub_atoms}, 冲突={sub_conf})"
            )
        if tree.get("unassigned_atom_ids"):
            lines.append(f"（未归属原子：{len(tree['unassigned_atom_ids'])} 条）")
    elif stage == "artifact_blueprint" and artifact_id:
        bp = jsonio.read_json(ws.artifact_dir(artifact_id) / "blueprint.json") or {}
        kind = bp.get("kind", "exam")
        lines.append(f"【产物蓝图摘要 ({artifact_id} · {kind} · v{bp.get('version', 1)})】")
        if kind == "exam":
            lines.append(f"总题量: {bp.get('total_items', 0)}，跨章综合题: {(bp.get('cross_chapter') or {}).get('count', 0)}")
            for cell in (bp.get("cells") or [])[:25]:
                lines.append(f"- 节点 {cell['node_id']} | {cell['item_type']} | {cell['difficulty']}: {cell['count']} 题")
        else:
            b = bp.get("budget") or {}
            lines.append(f"受众: {bp.get('audience', '')} | 总预算: {b.get('total')} {b.get('unit')}")
            for sec in (bp.get("sections") or [])[:25]:
                lines.append(f"- [{sec.get('role')}] {sec.get('title')}: 预算={sec.get('budget')} 节点={sec.get('node_ids')}")
    elif stage == "artifact_draft" and artifact_id:
        draft = jsonio.read_json(ws.artifact_dir(artifact_id) / "draft.json") or {}
        items = draft.get("items") or []
        lines.append(f"【产物草稿摘要 ({artifact_id} · v{draft.get('version', 1)} · 共 {len(items)} 条)】")
        for it in items[:15]:
            label = it.get("stem") or it.get("title") or it.get("narration") or it.get("text") or it["item_id"]
            lines.append(f"- {it['item_id']}: {str(label)[:60]}")

    out = "\n".join(lines)
    return out[:1480] + "…" if len(out) > 1500 else out


def snapshot_for_stage(ws: Workspace, stage: str, artifact_id: str | None) -> tuple[int, dict[str, Any]]:
    if stage == "assets":
        proj = ws.load_project()
        roles = {s["doc_id"]: s["role"] for s in proj.get("sources") or []}
        assets = ws.all_assets()
        return 1, {"roles": roles, "assets": assets}
    if stage == "knowledge_tree":
        tree = ws.load_tree()
        if not tree:
            raise KBError("NOT_FOUND", "知识树不存在")
        atoms = ws.load_atoms()
        return int(tree.get("version") or 1), {"tree": tree, "atoms": atoms}
    if stage == "artifact_blueprint":
        if not artifact_id:
            raise KBError("INVALID_INPUT", "artifact_blueprint 审阅必须指定 artifact_id")
        bp = jsonio.read_json(ws.artifact_dir(artifact_id) / "blueprint.json")
        if not bp:
            raise KBError("NOT_FOUND", f"产物 {artifact_id} 的蓝图不存在")
        return int(bp.get("version") or 1), {"blueprint": bp}
    if stage == "artifact_draft":
        if not artifact_id:
            raise KBError("INVALID_INPUT", "artifact_draft 审阅必须指定 artifact_id")
        draft = jsonio.read_json(ws.artifact_dir(artifact_id) / "draft.json")
        if not draft:
            raise KBError("NOT_FOUND", f"产物 {artifact_id} 的草稿不存在")
        return int(draft.get("version") or 1), {"draft": draft}
    raise KBError("INVALID_INPUT", f"未知的审阅阶段 {stage!r}")


def compute_review_diff(
    ws: Workspace,
    baseline_doc: dict[str, Any],
) -> dict[str, Any]:
    """Deterministically compute ``ReviewDiff`` between ``baseline.json`` and current disk state."""
    stage = baseline_doc["stage"]
    review_id = baseline_doc["review_id"]
    artifact_id = baseline_doc.get("artifact_id")
    base_version = int(baseline_doc.get("base_version") or 1)
    snap = baseline_doc.get("snapshot") or {}

    new_version, cur_snap = snapshot_for_stage(ws, stage, artifact_id)
    annotations: list[dict[str, str]] = list(baseline_doc.get("extra_annotations") or [])
    digest_parts: list[str] = []

    if stage == "assets":
        old_roles: dict[str, str] = snap.get("roles") or {}
        cur_roles: dict[str, str] = cur_snap.get("roles") or {}
        role_changes = [
            {"doc_id": did, "from": old_roles[did], "to": cur_roles[did]}
            for did in cur_roles
            if did in old_roles and old_roles[did] != cur_roles[did]
        ]
        old_assets: dict[str, dict] = snap.get("assets") or {}
        cur_assets: dict[str, dict] = cur_snap.get("assets") or {}
        excluded_ids: list[str] = []
        restored_ids: list[str] = []
        redraw_reviews: list[dict[str, str]] = []
        for aid, cur_a in cur_assets.items():
            old_a = old_assets.get(aid) or {}
            was_exc = bool(old_a.get("excluded_by_user"))
            now_exc = bool(cur_a.get("excluded_by_user"))
            if not was_exc and now_exc:
                excluded_ids.append(aid)
            elif was_exc and not now_exc:
                restored_ids.append(aid)
            if cur_a.get("origin") == "redrawn":
                old_rev = (old_a.get("redraw") or {}).get("review")
                now_rev = (cur_a.get("redraw") or {}).get("review")
                if now_rev in ("approved", "rejected") and now_rev != old_rev:
                    redraw_reviews.append({"asset_id": aid, "decision": now_rev})
        vlm_reqs = list(baseline_doc.get("vlm_reread_requested_asset_ids") or [])
        changes: dict[str, Any] = {
            "excluded_asset_ids": excluded_ids,
            "restored_asset_ids": restored_ids,
            "role_changes": role_changes,
            "vlm_reread_requested_asset_ids": vlm_reqs,
            "redraw_reviews": redraw_reviews,
        }
        if excluded_ids:
            digest_parts.append(f"排除图表 {len(excluded_ids)} 张")
        if restored_ids:
            digest_parts.append(f"恢复图表 {len(restored_ids)} 张")
        if role_changes:
            digest_parts.append(f"修改资料角色 {len(role_changes)} 份")
        if redraw_reviews:
            digest_parts.append(f"审核重绘图 {len(redraw_reviews)} 张")

    elif stage == "knowledge_tree":
        old_tree = snap.get("tree") or {}
        cur_tree = cur_snap.get("tree") or {}
        old_atoms: dict[str, dict] = snap.get("atoms") or {}
        cur_atoms: dict[str, dict] = cur_snap.get("atoms") or {}

        old_nodes = {n["node_id"]: n for n in iter_nodes(old_tree.get("root_nodes") or [])}
        cur_nodes = {n["node_id"]: n for n in iter_nodes(cur_tree.get("root_nodes") or [])}

        def _parent_and_sibling_order(root_list: list[dict]) -> tuple[dict[str, str | None], dict[str | None, list[str]]]:
            pmap: dict[str, str | None] = {}
            smap: dict[str | None, list[str]] = {None: [n["node_id"] for n in root_list]}

            def _w(lst: list[dict], pid: str | None) -> None:
                for n in lst:
                    pmap[n["node_id"]] = pid
                    ch = n.get("children") or []
                    smap[n["node_id"]] = [c["node_id"] for c in ch]
                    _w(ch, n["node_id"])

            _w(root_list, None)
            return pmap, smap

        old_parent, old_sibs = _parent_and_sibling_order(old_tree.get("root_nodes") or [])
        cur_parent, cur_sibs = _parent_and_sibling_order(cur_tree.get("root_nodes") or [])

        excluded_node_ids: list[str] = []
        included_node_ids: list[str] = []
        importance_changes: list[dict[str, Any]] = []
        structural_edits: list[dict[str, Any]] = []
        conflict_resolutions: list[dict[str, str]] = []
        reordered = False

        for pid, cur_order in cur_sibs.items():
            if pid in old_sibs:
                common_old = [x for x in old_sibs[pid] if x in cur_nodes and cur_parent.get(x) == pid]
                common_cur = [x for x in cur_order if x in old_nodes and old_parent.get(x) == pid]
                if common_old != common_cur:
                    reordered = True

        for nid, cn in cur_nodes.items():
            if nid not in old_nodes:
                structural_edits.append({"op": "add", "node_id": nid, "title": cn["title"]})
                continue
            on = old_nodes[nid]
            if on.get("included", True) and not cn.get("included", True):
                excluded_node_ids.append(nid)
            elif not on.get("included", True) and cn.get("included", True):
                included_node_ids.append(nid)
            if int(on.get("importance", 3)) != int(cn.get("importance", 3)):
                importance_changes.append(
                    {
                        "node_id": nid,
                        "title": cn["title"],
                        "from": int(on.get("importance", 3)),
                        "to": int(cn.get("importance", 3)),
                    }
                )
            if on.get("title") != cn.get("title"):
                structural_edits.append(
                    {"op": "rename", "node_id": nid, "title": cn["title"], "detail": f"{on.get('title')} -> {cn['title']}"}
                )
            if old_parent.get(nid) != cur_parent.get(nid):
                structural_edits.append({"op": "move", "node_id": nid, "title": cn["title"]})
            if (cn.get("user_annotation") or "") != (on.get("user_annotation") or "") and cn.get("user_annotation"):
                annotations.append({"target_id": nid, "target_title": cn["title"], "note": cn["user_annotation"]})

            old_cfs = {c["conflict_id"]: c for c in on.get("conflicts") or []}
            for c in cn.get("conflicts") or []:
                oc = old_cfs.get(c["conflict_id"]) or {}
                if c.get("resolution_policy") and c.get("resolution_policy") != oc.get("resolution_policy"):
                    conflict_resolutions.append(
                        {"conflict_id": c["conflict_id"], "resolution_policy": c["resolution_policy"]}
                    )

        merged_away_ids = {m["from_node_id"] for m in (baseline_doc.get("explicit_merges") or []) if m.get("from_node_id")}
        for nid, on in old_nodes.items():
            if nid not in cur_nodes and nid not in merged_away_ids:
                structural_edits.append({"op": "delete", "node_id": nid, "title": on["title"]})

        for mrec in baseline_doc.get("explicit_merges") or []:
            structural_edits.append(
                {
                    "op": "merge",
                    "node_id": mrec["node_id"],
                    "title": mrec["title"],
                    "detail": mrec.get("detail", ""),
                }
            )
        atom_to_cur_node: dict[str, str] = {}
        for nid, cn in cur_nodes.items():
            for aid in cn.get("atom_ids") or []:
                atom_to_cur_node[aid] = nid
        atom_to_old_node: dict[str, str] = {}
        for nid, on in old_nodes.items():
            for aid in on.get("atom_ids") or []:
                atom_to_old_node[aid] = nid

        atom_edits: list[dict[str, str]] = []
        for aid, ca in cur_atoms.items():
            if aid not in old_atoms:
                atom_edits.append(
                    {"op": "add", "atom_id": aid, "node_id": atom_to_cur_node.get(aid, ""), "title": ca["title"]}
                )
            else:
                oa = old_atoms[aid]
                if oa.get("title") != ca.get("title") or oa.get("content") != ca.get("content"):
                    atom_edits.append(
                        {"op": "edit", "atom_id": aid, "node_id": atom_to_cur_node.get(aid, ""), "title": ca["title"]}
                    )
        for aid, oa in old_atoms.items():
            if aid not in cur_atoms:
                atom_edits.append(
                    {"op": "delete", "atom_id": aid, "node_id": atom_to_old_node.get(aid, ""), "title": oa["title"]}
                )

        changes = {
            "excluded_node_ids": excluded_node_ids,
            "included_node_ids": included_node_ids,
            "importance_changes": importance_changes,
            "reordered_nodes": reordered,
            "structural_edits": structural_edits,
            "atom_edits": atom_edits,
            "conflict_resolutions": conflict_resolutions,
        }
        if excluded_node_ids:
            digest_parts.append(f"取消勾选节点 {len(excluded_node_ids)} 个")
        if included_node_ids:
            digest_parts.append(f"新增勾选节点 {len(included_node_ids)} 个")
        if importance_changes:
            digest_parts.append(f"调整星级 {len(importance_changes)} 处")
        if structural_edits:
            digest_parts.append(f"结构编辑 {len(structural_edits)} 处")
        if atom_edits:
            digest_parts.append(f"原子编辑 {len(atom_edits)} 处")
        if conflict_resolutions:
            digest_parts.append(f"裁决冲突 {len(conflict_resolutions)} 处")

    elif stage == "artifact_blueprint":
        old_bp = snap.get("blueprint") or {}
        cur_bp = cur_snap.get("blueprint") or {}
        quota_changes: list[dict[str, Any]] = []
        outline_edits: list[dict[str, Any]] = []
        asset_bindings: list[dict[str, Any]] = []

        if cur_bp.get("kind") == "exam":
            old_cells = {
                (c["node_id"], c["item_type"], c["difficulty"]): int(c["count"])
                for c in old_bp.get("cells") or []
            }
            cur_cells = {
                (c["node_id"], c["item_type"], c["difficulty"]): int(c["count"])
                for c in cur_bp.get("cells") or []
            }
            for key in sorted(set(old_cells) | set(cur_cells)):
                f_cnt = old_cells.get(key, 0)
                t_cnt = cur_cells.get(key, 0)
                if f_cnt != t_cnt:
                    quota_changes.append(
                        {
                            "node_id": key[0],
                            "item_type": key[1],
                            "difficulty": key[2],
                            "from": f_cnt,
                            "to": t_cnt,
                        }
                    )
        else:
            old_secs = {s["section_id"]: s for s in old_bp.get("sections") or []}
            cur_secs = {s["section_id"]: s for s in cur_bp.get("sections") or []}
            old_order = [s["section_id"] for s in old_bp.get("sections") or [] if s["section_id"] in cur_secs]
            cur_order = [s["section_id"] for s in cur_bp.get("sections") or [] if s["section_id"] in old_secs]
            if old_order != cur_order and cur_order:
                outline_edits.append({"op": "move", "card_id": cur_order[0], "title": cur_secs[cur_order[0]]["title"]})
            for sid, cs in cur_secs.items():
                if sid not in old_secs:
                    outline_edits.append({"op": "add", "card_id": sid, "title": cs["title"]})
                else:
                    os_ = old_secs[sid]
                    if os_.get("title") != cs.get("title"):
                        outline_edits.append({"op": "rename", "card_id": sid, "title": cs["title"]})
                    if int(os_.get("budget") or 0) != int(cs.get("budget") or 0):
                        quota_changes.append(
                            {
                                "node_id": (cs.get("node_ids") or [sid])[0],
                                "item_type": str(cs.get("role") or "section"),
                                "difficulty": "budget",
                                "from": int(os_.get("budget") or 0),
                                "to": int(cs.get("budget") or 0),
                            }
                        )
                    old_a = set(os_.get("asset_ids") or [])
                    cur_a = set(cs.get("asset_ids") or [])
                    for aid in sorted(cur_a - old_a):
                        asset_bindings.append({"card_id": sid, "asset_id": aid, "op": "bind"})
                    for aid in sorted(old_a - cur_a):
                        asset_bindings.append({"card_id": sid, "asset_id": aid, "op": "unbind"})
            for sid, os_ in old_secs.items():
                if sid not in cur_secs:
                    outline_edits.append({"op": "delete", "card_id": sid, "title": os_["title"]})

        changes = {
            "quota_changes": quota_changes,
            "outline_edits": outline_edits,
            "asset_bindings": asset_bindings,
        }
        if quota_changes:
            digest_parts.append(f"调整配额 {len(quota_changes)} 项")
        if outline_edits:
            digest_parts.append(f"编辑大纲卡片 {len(outline_edits)} 项")
        if asset_bindings:
            digest_parts.append(f"变更图表绑定 {len(asset_bindings)} 项")

    elif stage == "artifact_draft":
        old_items = (snap.get("draft") or {}).get("items") or []
        cur_items = (cur_snap.get("draft") or {}).get("items") or []
        old_map = {it["item_id"]: it for it in old_items}
        cur_map = {it["item_id"]: it for it in cur_items}
        edited_ids: list[str] = []
        deleted_ids = [iid for iid in old_map if iid not in cur_map]
        for iid, cit in cur_map.items():
            oit = old_map.get(iid)
            if oit is None or oit != cit:
                edited_ids.append(iid)
        common_old = [it["item_id"] for it in old_items if it["item_id"] in cur_map]
        common_cur = [it["item_id"] for it in cur_items if it["item_id"] in old_map]
        reordered = common_old != common_cur
        changes = {
            "edited_item_ids": edited_ids,
            "deleted_item_ids": deleted_ids,
            "reordered": reordered,
        }
        if edited_ids:
            digest_parts.append(f"编辑条目 {len(edited_ids)} 条")
        if deleted_ids:
            digest_parts.append(f"删除条目 {len(deleted_ids)} 条")
        if reordered:
            digest_parts.append("调整了条目顺序")

    else:
        raise KBError("INVALID_INPUT", f"未知审阅阶段 {stage!r}")

    if annotations:
        digest_parts.append(f"新增批注 {len(annotations)} 条")

    digest = ("用户确认审阅：" + "，".join(digest_parts) + "。") if digest_parts else "用户直接确认了当前内容，未做修改。"
    if len(digest) > 400:
        digest = digest[:397] + "…"

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "review_id": review_id,
        "stage": stage,
        "status": "CONFIRMED",
        "base_version": base_version,
        "new_version": new_version,
        "opened_at": baseline_doc["opened_at"],
        "confirmed_at": now_iso(),
        "user_annotations": annotations,
        "human_readable_digest": digest,
        "changes": changes,
    }
    if artifact_id:
        out["artifact_id"] = artifact_id
    return out
