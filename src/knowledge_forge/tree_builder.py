"""Deterministic Canonical Knowledge Tree builder, incremental merger, and patch applier (spec 3.3, 5.2)."""

from __future__ import annotations

import copy
from typing import Any

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.core.normalize import normalize_text, text_similarity
from knowledge_forge.linter.atoms_linter import lint_atoms_batch
from knowledge_forge.workspace import Workspace, now_iso

LOCKABLE_FIELDS = {"title", "summary", "importance", "included", "position"}
VALID_RELATIONS = {"prerequisite", "echo", "contrast", None}


def iter_nodes(nodes: list[dict[str, Any]]):
    for n in nodes:
        yield n
        yield from iter_nodes(n.get("children") or [])


def find_node_and_parent(
    root_nodes: list[dict[str, Any]], node_id: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None, int]:
    def _search(lst: list[dict[str, Any]]):
        for idx, n in enumerate(lst):
            if n["node_id"] == node_id:
                return n, lst, idx
            hit, plst, pidx = _search(n.get("children") or [])
            if hit is not None:
                return hit, plst, pidx
        return None, None, -1

    return _search(root_nodes)


def mark_all_artifacts_stale(ws: Workspace) -> None:
    art_root = ws.p("artifacts")
    if not art_root.exists():
        return
    for d in art_root.iterdir():
        meta_p = d / "artifact.json"
        if meta_p.exists():
            meta = jsonio.read_json(meta_p)
            if isinstance(meta, dict) and not meta.get("stale"):
                meta["stale"] = True
                meta["updated_at"] = now_iso()
                jsonio.write_json(meta_p, meta)


def _recompute_node_stats(node: dict[str, Any], atoms_map: dict[str, dict[str, Any]], depth: int = 1) -> set[str]:
    docs: set[str] = set()
    for aid in node.get("atom_ids") or []:
        at = atoms_map.get(aid)
        if not at:
            continue
        for ref in at.get("source_refs") or []:
            if ref.get("doc_id"):
                docs.add(ref["doc_id"])
    for ch in node.get("children") or []:
        docs |= _recompute_node_stats(ch, atoms_map, depth=depth + 1)

    node["cross_source_count"] = len(docs)
    locked = set(node.get("user_locked_fields") or [])
    if "importance" not in locked:
        base = 4 if depth == 1 else (3 if depth == 2 else 2)
        if len(docs) >= 3:
            base += 2
        elif len(docs) == 2:
            base += 1
        elif len(node.get("atom_ids") or []) >= 3:
            base += 1
        elif len(node.get("atom_ids") or []) == 0 and not node.get("children"):
            base = max(1, base - 1)
        node["importance"] = max(1, min(5, base))
    if "summary" not in locked and not node.get("summary"):
        titles = [atoms_map[a]["title"] for a in (node.get("atom_ids") or [])[:3] if a in atoms_map]
        node["summary"] = "；".join(titles) if titles else f"{node['title']} 核心知识点"
    return docs


def build_tree_draft(
    ws: Workspace,
    *,
    embed_fn=None,
) -> dict[str, Any]:
    """Deterministic Map-to-Tree synthesis & incremental merge (spec 3.3, 5.2)."""
    proj = ws.load_project()
    sources = proj.get("sources") or []
    plan = jsonio.read_json(ws.p("extraction", "plan.json"), {}) or {}
    doc_roles: dict[str, str] = plan.get("doc_roles") or {s["doc_id"]: s["role"] for s in sources}

    existing_tree = ws.load_tree()
    existing_atoms = ws.load_atoms()

    # Keep user-created / user-edited atoms unconditionally (spec 3.3 rule 2)
    preserved_atoms: dict[str, dict[str, Any]] = {
        aid: copy.deepcopy(at)
        for aid, at in existing_atoms.items()
        if at.get("origin") in ("user_edited", "user_created")
    }

    # Collect extracted atoms from non-style_sample sources
    raw_doc_atoms: list[dict[str, Any]] = []
    style_profile: dict[str, Any] = copy.deepcopy((existing_tree or {}).get("style_profile") or {})

    for s in sources:
        did = s["doc_id"]
        role = doc_roles.get(did, s.get("role", "detail_reference"))
        s["role"] = role
        if role == "style_sample":
            sp_file = ws.p("extraction", "doc_atoms", f"{did}_style.json")
            sp_obs = jsonio.read_json(sp_file)
            if isinstance(sp_obs, dict):
                for k in ("question_tone", "typical_difficulty_distribution", "writing_voice"):
                    if sp_obs.get(k) is not None:
                        style_profile[k] = sp_obs[k]
            continue
        da_path = ws.p("extraction", "doc_atoms", f"{did}.jsonl")
        for at in jsonio.read_jsonl(da_path):
            raw_doc_atoms.append(copy.deepcopy(at))

    # Build or preserve skeleton
    root_nodes: list[dict[str, Any]] = []
    path_to_node: dict[tuple[str, ...], dict[str, Any]] = {}

    if existing_tree and existing_tree.get("root_nodes"):
        root_nodes = copy.deepcopy(existing_tree["root_nodes"])
        # Clear only extracted atom_ids on nodes so re-merge is clean while keeping user atoms in place
        for node in iter_nodes(root_nodes):
            node["atom_ids"] = [aid for aid in (node.get("atom_ids") or []) if aid in preserved_atoms]

        def _index_existing(nodes: list[dict[str, Any]], prefix: tuple[str, ...]) -> None:
            for n in nodes:
                cur_p = (*prefix, n["title"])
                path_to_node[cur_p] = n
                _index_existing(n.get("children") or [], cur_p)

        _index_existing(root_nodes, ())

    # Choose backbone docs
    backbones = [s for s in sources if doc_roles.get(s["doc_id"], s["role"]) == "primary_backbone"]
    if not backbones:
        refs = [s for s in sources if doc_roles.get(s["doc_id"], s["role"]) == "detail_reference"]
        refs.sort(key=lambda x: int(x.get("char_count") or 0), reverse=True)
        if refs:
            backbones = [refs[0]]

    ignore_prefixes = [tuple(p) for p in (plan.get("ignore_sections") or []) if p]

    def _is_ignored(hp: list[str]) -> bool:
        t = tuple(hp)
        return any(t[: len(pref)] == pref for pref in ignore_prefixes)

    for bdoc in backbones:
        manifest = ws.manifest(bdoc["doc_id"]) or {}
        toc = manifest.get("toc") or []
        if not toc:
            title = Path(bdoc["file_name"]).stem
            key = (title,)
            if key not in path_to_node:
                node = {
                    "node_id": ws.new_random_id("n_", 6),
                    "title": title,
                    "summary": "",
                    "importance": 3,
                    "cross_source_count": 0,
                    "included": True,
                    "related": [],
                    "atom_ids": [],
                    "conflicts": [],
                    "user_locked_fields": [],
                    "children": [],
                }
                root_nodes.append(node)
                path_to_node[key] = node
            continue

        for entry in toc:
            hp = entry.get("heading_path") or []
            if not hp or _is_ignored(hp):
                continue
            cur_list = root_nodes
            for depth_idx in range(len(hp)):
                sub_key = tuple(hp[: depth_idx + 1])
                node = path_to_node.get(sub_key)
                if node is None:
                    node = {
                        "node_id": ws.new_random_id("n_", 6),
                        "title": hp[depth_idx],
                        "summary": "",
                        "importance": 3,
                        "cross_source_count": 0,
                        "included": True,
                        "related": [],
                        "atom_ids": [],
                        "conflicts": [],
                        "user_locked_fields": [],
                        "children": [],
                    }
                    cur_list.append(node)
                    path_to_node[sub_key] = node
                cur_list = node["children"]

    if not root_nodes and sources:
        title = proj.get("title") or Path(sources[0]["file_name"]).stem
        node = {
            "node_id": ws.new_random_id("n_", 6),
            "title": title,
            "summary": "",
            "importance": 3,
            "cross_source_count": 0,
            "included": True,
            "related": [],
            "atom_ids": [],
            "conflicts": [],
            "user_locked_fields": [],
            "children": [],
        }
        root_nodes.append(node)
        path_to_node[(title,)] = node

    all_nodes = list(iter_nodes(root_nodes))
    # Build node text representation for matching
    node_paths: dict[str, tuple[str, ...]] = {n["node_id"]: (n["title"],) for n in all_nodes}
    for ptuple, n in path_to_node.items():
        node_paths[n["node_id"]] = ptuple

    merged_atoms: dict[str, dict[str, Any]] = dict(preserved_atoms)
    unassigned_ids: list[str] = [
        aid for aid in ((existing_tree or {}).get("unassigned_atom_ids") or []) if aid in preserved_atoms
    ]

    # Attach each extracted atom to best node
    for at in raw_doc_atoms:
        aid = at["atom_id"]
        if aid in preserved_atoms:
            # Never overwrite user_edited / user_created atom
            continue

        # Find chunk heading_path of first source_ref
        src_hp: list[str] = []
        for ref in at.get("source_refs") or []:
            for cid in ref.get("chunk_ids") or []:
                ch = ws.get_chunk(cid)
                if ch and ch.get("heading_path"):
                    src_hp = ch["heading_path"]
                    break
            if src_hp:
                break

        best_node: dict[str, Any] | None = None
        best_score = 0.0
        # 1. Exact or prefix heading path match
        if src_hp:
            for k in range(len(src_hp), 0, -1):
                cand = path_to_node.get(tuple(src_hp[:k]))
                if cand is not None:
                    best_node = cand
                    best_score = 1.0
                    break
        # 2. Title / content similarity match across nodes
        if best_node is None and all_nodes:
            query_txt = " ".join(src_hp) + " " + at["title"] + " " + at["content"][:120]
            for n in all_nodes:
                n_txt = " ".join(node_paths.get(n["node_id"], (n["title"],))) + " " + (n.get("summary") or "")
                sc = max(
                    text_similarity(at["title"], n["title"]),
                    text_similarity(" ".join(src_hp), n["title"]) if src_hp else 0.0,
                    text_similarity(query_txt, n_txt),
                )
                if sc > best_score:
                    best_score = sc
                    best_node = n
            if len(all_nodes) == 1 and best_score < 0.12:
                best_node = all_nodes[0]
                best_score = 0.5

        if best_node is None or best_score < 0.12:
            merged_atoms[aid] = at
            if aid not in unassigned_ids:
                unassigned_ids.append(aid)
            continue

        # Step 3: Deduplicate high-similarity extracted atoms within the same node
        dup_target: dict[str, Any] | None = None
        for existing_aid in best_node["atom_ids"]:
            eat = merged_atoms.get(existing_aid)
            if not eat or eat.get("origin") != "extracted":
                continue
            sim = max(
                text_similarity(at["title"], eat["title"]),
                text_similarity(at["title"] + at["content"], eat["title"] + eat["content"]),
            )
            if eat["type"] == at["type"] and (
                normalize_text(at["title"]) == normalize_text(eat["title"]) or sim >= 0.85
            ):
                dup_target = eat
                break

        if dup_target is not None:
            existing_doc_cids = {
                (r.get("doc_id"), tuple(r.get("chunk_ids") or [])) for r in dup_target.get("source_refs") or []
            }
            for r in at.get("source_refs") or []:
                key = (r.get("doc_id"), tuple(r.get("chunk_ids") or []))
                if key not in existing_doc_cids:
                    dup_target["source_refs"].append(r)
                    existing_doc_cids.add(key)
        else:
            merged_atoms[aid] = at
            if aid not in best_node["atom_ids"]:
                best_node["atom_ids"].append(aid)

    # Step 4: Recompute stats & initial ratings (respecting user_locked_fields)
    for rnode in root_nodes:
        _recompute_node_stats(rnode, merged_atoms, depth=1)

    # Step 5: Conflict candidates & cross-chapter relation candidates
    conflict_candidates: list[dict[str, Any]] = []
    atoms_list = list(merged_atoms.values())
    for at in atoms_list:
        if at.get("type") == "contrast_conflict":
            conflict_candidates.append(
                {
                    "kind": "contrast_conflict_atom",
                    "atom_id": at["atom_id"],
                    "title": at["title"],
                    "source_doc_ids": list({r["doc_id"] for r in at.get("source_refs") or [] if r.get("doc_id")}),
                }
            )
    for i in range(len(atoms_list)):
        docs_i = {r["doc_id"] for r in atoms_list[i].get("source_refs") or [] if r.get("doc_id")}
        for j in range(i + 1, len(atoms_list)):
            docs_j = {r["doc_id"] for r in atoms_list[j].get("source_refs") or [] if r.get("doc_id")}
            if docs_i and docs_j and docs_i != docs_j:
                sim = max(
                    text_similarity(atoms_list[i]["title"], atoms_list[j]["title"]),
                    text_similarity(atoms_list[i]["content"], atoms_list[j]["content"]),
                )
                if sim >= 0.45:
                    conflict_candidates.append(
                        {
                            "kind": "cross_source_pair",
                            "atom_ids": [atoms_list[i]["atom_id"], atoms_list[j]["atom_id"]],
                            "titles": [atoms_list[i]["title"], atoms_list[j]["title"]],
                            "similarity": round(sim, 3),
                        }
                    )

    relation_candidates: list[dict[str, Any]] = []
    # Map node -> root_id so we only propose cross-chapter pairs
    node_root_map: dict[str, str] = {}
    for rn in root_nodes:
        for sub in iter_nodes([rn]):
            node_root_map[sub["node_id"]] = rn["node_id"]
    for i in range(len(all_nodes)):
        for j in range(i + 1, len(all_nodes)):
            ni, nj = all_nodes[i], all_nodes[j]
            if node_root_map.get(ni["node_id"]) == node_root_map.get(nj["node_id"]):
                continue
            ti = ni["title"] + " " + " ".join(merged_atoms[a]["title"] for a in ni["atom_ids"][:5] if a in merged_atoms)
            tj = nj["title"] + " " + " ".join(merged_atoms[a]["title"] for a in nj["atom_ids"][:5] if a in merged_atoms)
            sim = text_similarity(ti, tj)
            if sim >= 0.30:
                relation_candidates.append(
                    {
                        "from_node_id": ni["node_id"],
                        "from_title": ni["title"],
                        "to_node_id": nj["node_id"],
                        "to_title": nj["title"],
                        "similarity": round(sim, 3),
                    }
                )
    relation_candidates.sort(key=lambda x: x["similarity"], reverse=True)

    new_version = int((existing_tree or {}).get("version") or 0) + 1
    new_tree: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project_id": proj["project_id"],
        "version": new_version,
        "root_nodes": root_nodes,
        "unassigned_atom_ids": unassigned_ids,
    }
    if style_profile:
        new_tree["style_profile"] = style_profile

    prev_stage = proj["stage"]
    ws.save_atoms(merged_atoms)
    ws.save_tree(new_tree)

    for s in sources:
        s["extracted"] = True
    proj["stage"] = "TREE_DRAFTED"
    ws.save_project(proj)

    if prev_stage == "TREE_APPROVED" or existing_tree is not None:
        mark_all_artifacts_stale(ws)

    batches = jsonio.read_jsonl(ws.p("extraction", "batches.jsonl"))
    failed_batch_ids = [b["batch_id"] for b in batches if b.get("status") == "failed"]

    return {
        "tree_version": new_version,
        "node_count": len(all_nodes),
        "atom_count": len(merged_atoms),
        "unassigned_count": len(unassigned_ids),
        "conflict_candidates": conflict_candidates[:20],
        "relation_candidates": relation_candidates[:20],
        "failed_batch_ids": failed_batch_ids,
    }


def apply_tree_ops(
    ws: Workspace,
    base_version: int,
    ops: list[dict[str, Any]],
    *,
    by_user: bool = False,
) -> dict[str, Any]:
    """Atomically apply <= 50 TreeOp patches with optimistic locking (spec 5.2)."""
    if not isinstance(ops, list) or len(ops) == 0 or len(ops) > 50:
        raise KBError("INVALID_INPUT", "ops 必须是非空数组且单次不超过 50 条")

    with ws.lock:
        proj = ws.load_project()
        if not by_user and proj["stage"] not in ("TREE_DRAFTED", "TREE_APPROVED"):
            raise KBError(
                "INVALID_STAGE",
                f"当前阶段 {proj['stage']} 不允许调用 kb_patch_tree",
                hint="请先完成提取归并或收集审阅反馈 (kb_collect_feedback)",
            )

        orig_tree = ws.load_tree()
        if not orig_tree:
            raise KBError("NOT_FOUND", "知识树尚未构建")
        if int(orig_tree.get("version") or 0) != int(base_version):
            raise KBError(
                "VERSION_CONFLICT",
                f"知识树版本不匹配：期望 {base_version}，当前为 {orig_tree.get('version')}",
                hint="请先调用 kb_get_tree 读取最新版本后重试",
            )

        tree = copy.deepcopy(orig_tree)
        atoms = copy.deepcopy(ws.load_atoms())
        root_nodes = tree["root_nodes"]
        applied = 0

        for op_obj in ops:
            if not isinstance(op_obj, dict):
                raise KBError("INVALID_INPUT", "TreeOp 必须是对象")
            op = op_obj.get("op")

            if op == "add_node":
                parent_id = op_obj.get("parent_id")
                title = str(op_obj.get("title") or "").strip()
                if not title:
                    raise KBError("INVALID_INPUT", "add_node.title 不能为空")
                imp = int(op_obj.get("importance") or 3)
                if imp < 1 or imp > 5:
                    raise KBError("INVALID_INPUT", "importance 必须在 1~5 之间")
                new_node: dict[str, Any] = {
                    "node_id": ws.new_random_id("n_", 6),
                    "title": title,
                    "summary": str(op_obj.get("summary") or ""),
                    "importance": imp,
                    "cross_source_count": 0,
                    "included": True,
                    "related": [],
                    "atom_ids": [],
                    "conflicts": [],
                    "user_locked_fields": ["title", "position"] if by_user else [],
                    "children": [],
                }
                if by_user:
                    new_node["created_by"] = "user"
                if parent_id is None:
                    root_nodes.append(new_node)
                else:
                    pnode, _, _ = find_node_and_parent(root_nodes, str(parent_id))
                    if pnode is None:
                        raise KBError("NOT_FOUND", f"父节点 {parent_id!r} 不存在")
                    pnode.setdefault("children", []).append(new_node)

            elif op == "update_node":
                nid = str(op_obj.get("node_id") or "")
                node, _, _ = find_node_and_parent(root_nodes, nid)
                if node is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                fields = op_obj.get("fields") or {}
                if not isinstance(fields, dict):
                    raise KBError("INVALID_INPUT", "update_node.fields 必须是对象")
                locked = set(node.get("user_locked_fields") or [])
                for fk, fv in fields.items():
                    if fk not in ("title", "summary", "importance", "included", "user_annotation"):
                        raise KBError("INVALID_INPUT", f"不允许更新字段 {fk!r}")
                    if not by_user and fk in locked:
                        raise KBError(
                            "LINT_REJECTED",
                            f"节点 {nid} 的字段 {fk!r} 已被用户锁定 (user_locked_fields)，Agent 不得覆盖",
                            data={"findings": [{"item_id": nid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": f"locked field: {fk}"}]},
                        )
                    if fk == "importance":
                        fv = int(fv)
                        if fv < 1 or fv > 5:
                            raise KBError("INVALID_INPUT", "importance 必须在 1~5 之间")
                    elif fk == "included":
                        fv = bool(fv)
                    else:
                        fv = str(fv)
                    node[fk] = fv
                    if by_user and fk in LOCKABLE_FIELDS and fk not in locked:
                        locked.add(fk)
                node["user_locked_fields"] = sorted(locked)

            elif op == "move_node":
                nid = str(op_obj.get("node_id") or "")
                node, old_list, old_idx = find_node_and_parent(root_nodes, nid)
                if node is None or old_list is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                locked = set(node.get("user_locked_fields") or [])
                if not by_user and "position" in locked:
                    raise KBError("LINT_REJECTED", f"节点 {nid} 的位置已被用户锁定")
                new_parent_id = op_obj.get("new_parent_id")
                if new_parent_id is not None:
                    # Prevent moving a node into its own descendant
                    if any(sub["node_id"] == new_parent_id for sub in iter_nodes([node])):
                        raise KBError("INVALID_INPUT", "不能将节点移动到自身或其子节点下")
                    target_parent, _, _ = find_node_and_parent(root_nodes, str(new_parent_id))
                    if target_parent is None:
                        raise KBError("NOT_FOUND", f"目标父节点 {new_parent_id!r} 不存在")
                    target_list = target_parent.setdefault("children", [])
                else:
                    target_list = root_nodes
                old_list.pop(old_idx)
                idx = op_obj.get("index")
                if isinstance(idx, int) and 0 <= idx <= len(target_list):
                    target_list.insert(idx, node)
                else:
                    target_list.append(node)
                if by_user and "position" not in locked:
                    locked.add("position")
                    node["user_locked_fields"] = sorted(locked)

            elif op == "merge_nodes":
                fid = str(op_obj.get("from_node_id") or "")
                tid = str(op_obj.get("into_node_id") or "")
                if fid == tid:
                    raise KBError("INVALID_INPUT", "from_node_id 与 into_node_id 不能相同")
                fnode, flist, fidx = find_node_and_parent(root_nodes, fid)
                tnode, _, _ = find_node_and_parent(root_nodes, tid)
                if fnode is None or flist is None or tnode is None:
                    raise KBError("NOT_FOUND", "merge_nodes 指定的节点不存在")
                if not by_user and ("position" in (fnode.get("user_locked_fields") or []) or fnode.get("created_by") == "user"):
                    raise KBError("LINT_REJECTED", f"节点 {fid} 已被用户锁定，不得合并删除")
                for aid in fnode.get("atom_ids") or []:
                    if aid not in tnode["atom_ids"]:
                        tnode["atom_ids"].append(aid)
                tnode.setdefault("children", []).extend(fnode.get("children") or [])
                tnode.setdefault("conflicts", []).extend(fnode.get("conflicts") or [])
                flist.pop(fidx)

            elif op == "delete_node":
                nid = str(op_obj.get("node_id") or "")
                node, plist, pidx = find_node_and_parent(root_nodes, nid)
                if node is None or plist is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                if not by_user and (node.get("user_locked_fields") or node.get("created_by") == "user"):
                    raise KBError("LINT_REJECTED", f"节点 {nid} 含用户锁定项，Agent 不得删除")
                # Move all atoms under deleted subtree to unassigned_atom_ids (spec 5.2)
                for sub in iter_nodes([node]):
                    for aid in sub.get("atom_ids") or []:
                        if aid not in tree["unassigned_atom_ids"]:
                            tree["unassigned_atom_ids"].append(aid)
                plist.pop(pidx)

            elif op == "assign_atoms":
                nid = str(op_obj.get("node_id") or "")
                node, _, _ = find_node_and_parent(root_nodes, nid)
                if node is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                aids = op_obj.get("atom_ids") or []
                for aid in aids:
                    if aid not in atoms:
                        raise KBError("NOT_FOUND", f"原子 {aid!r} 不存在")
                    for other in iter_nodes(root_nodes):
                        if aid in (other.get("atom_ids") or []) and other["node_id"] != nid:
                            other["atom_ids"].remove(aid)
                    if aid in tree["unassigned_atom_ids"]:
                        tree["unassigned_atom_ids"].remove(aid)
                    if aid not in node["atom_ids"]:
                        node["atom_ids"].append(aid)

            elif op == "upsert_atom":
                nid = str(op_obj.get("node_id") or "")
                node, _, _ = find_node_and_parent(root_nodes, nid)
                if node is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                raw_atom = op_obj.get("atom")
                if not isinstance(raw_atom, dict):
                    raise KBError("INVALID_INPUT", "upsert_atom.atom 必须是对象")
                existing_aid = raw_atom.get("atom_id")
                if existing_aid and existing_aid in atoms:
                    prev_origin = atoms[existing_aid].get("origin")
                    if not by_user and prev_origin in ("user_edited", "user_created"):
                        raise KBError("LINT_REJECTED", f"原子 {existing_aid} 为用户编辑/新建，Agent 不得覆盖")
                    origin = "user_edited" if by_user else prev_origin
                else:
                    origin = "user_created" if by_user else "extracted"

                if by_user and existing_aid and existing_aid in atoms and "source_refs" not in raw_atom:
                    raw_atom = {**atoms[existing_aid], **raw_atom}

                clean_list, findings = lint_atoms_batch(ws, [raw_atom], origin=origin)
                if findings or not clean_list:
                    raise KBError("LINT_REJECTED", "upsert_atom 未通过原子 Linter 校验", data={"findings": findings})
                catom = clean_list[0]
                atoms[catom["atom_id"]] = catom
                if catom["atom_id"] in tree["unassigned_atom_ids"]:
                    tree["unassigned_atom_ids"].remove(catom["atom_id"])
                if catom["atom_id"] not in node["atom_ids"]:
                    node["atom_ids"].append(catom["atom_id"])

            elif op == "delete_atom":
                aid = str(op_obj.get("atom_id") or "")
                if aid not in atoms:
                    raise KBError("NOT_FOUND", f"原子 {aid!r} 不存在")
                if not by_user and atoms[aid].get("origin") in ("user_edited", "user_created"):
                    raise KBError("LINT_REJECTED", f"原子 {aid} 为用户编辑/新建，Agent 不得删除")
                atoms.pop(aid, None)
                for n in iter_nodes(root_nodes):
                    if aid in (n.get("atom_ids") or []):
                        n["atom_ids"].remove(aid)
                if aid in tree["unassigned_atom_ids"]:
                    tree["unassigned_atom_ids"].remove(aid)

            elif op == "add_conflict":
                nid = str(op_obj.get("node_id") or "")
                node, _, _ = find_node_and_parent(root_nodes, nid)
                if node is None:
                    raise KBError("NOT_FOUND", f"节点 {nid!r} 不存在")
                cf = op_obj.get("conflict") or {}
                summary = str(cf.get("summary") or "").strip()
                positions = cf.get("positions") or []
                if not summary or not isinstance(positions, list) or not positions:
                    raise KBError("INVALID_INPUT", "add_conflict 需要 summary 与非空 positions")
                cf_obj: dict[str, Any] = {
                    "conflict_id": ws.new_random_id("cf_", 4),
                    "summary": summary,
                    "positions": positions,
                }
                if cf.get("resolution_policy"):
                    cf_obj["resolution_policy"] = str(cf["resolution_policy"])
                node.setdefault("conflicts", []).append(cf_obj)

            elif op == "resolve_conflict":
                cid = str(op_obj.get("conflict_id") or "")
                pol = str(op_obj.get("resolution_policy") or "").strip()
                if not pol:
                    raise KBError("INVALID_INPUT", "resolution_policy 不能为空")
                found_cf = False
                for n in iter_nodes(root_nodes):
                    for c in n.get("conflicts") or []:
                        if c.get("conflict_id") == cid:
                            c["resolution_policy"] = pol
                            found_cf = True
                            break
                if not found_cf:
                    raise KBError("NOT_FOUND", f"冲突项 {cid!r} 不存在")

            elif op == "set_relation":
                fid = str(op_obj.get("from_node_id") or "")
                tid = str(op_obj.get("to_node_id") or "")
                rel = op_obj.get("relation")
                if rel not in VALID_RELATIONS:
                    raise KBError("INVALID_INPUT", f"无效的关联类型 {rel!r}")
                fnode, _, _ = find_node_and_parent(root_nodes, fid)
                tnode, _, _ = find_node_and_parent(root_nodes, tid)
                if fnode is None or tnode is None:
                    raise KBError("NOT_FOUND", "set_relation 指定的节点不存在")
                rels = [r for r in (fnode.get("related") or []) if r.get("node_id") != tid]
                if rel is not None:
                    rels.append({"node_id": tid, "relation": rel})
                fnode["related"] = rels

            elif op == "set_style_profile":
                sp = op_obj.get("style_profile")
                if sp is None:
                    tree.pop("style_profile", None)
                elif isinstance(sp, dict):
                    tree["style_profile"] = sp
                else:
                    raise KBError("INVALID_INPUT", "style_profile 必须是对象或 null")

            else:
                raise KBError("INVALID_INPUT", f"未知的 TreeOp: {op!r}")

            applied += 1

        tree["version"] = int(orig_tree["version"]) + 1
        ws.save_atoms(atoms)
        ws.save_tree(tree)

        if not by_user and proj["stage"] == "TREE_APPROVED":
            proj["stage"] = "TREE_DRAFTED"
            ws.save_project(proj)
            mark_all_artifacts_stale(ws)

        return {"new_version": tree["version"], "applied_ops": applied}
