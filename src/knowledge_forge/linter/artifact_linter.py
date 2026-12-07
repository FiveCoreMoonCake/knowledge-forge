"""Artifact Linter for ExamDraft (and hook for Phase 4 NarrativeDraft) (spec 3.5, 5.4, 5.6)."""

from __future__ import annotations

import copy
import math
import random
import re
from typing import Any, Callable

import numpy as np

from knowledge_forge.core.ids import random_short
from knowledge_forge.core.normalize import text_similarity
from knowledge_forge.linter.atoms_linter import BLOOM_LEVELS, validate_source_refs
from knowledge_forge.linter.exameow_compat import (
    JUDGE_ANSWERS,
    clean_option_text,
    canonical_true_false_answer,
    normalize_choice_answer,
    strip_option_label,
)
from knowledge_forge.workspace import Workspace

EXAM_ITEM_TYPES = {
    "single_choice",
    "multiple_choice",
    "true_false",
    "fill_blank",
    "short_answer",
}
DIFFICULTIES = {"easy", "medium", "hard"}

DEFAULT_VAGUE_PHRASES = [
    "根据本文",
    "材料中提到",
    "由上文可知",
    "原文指出",
    "根据上文",
    "在本书中",
    "根据材料",
    "文中提到",
    "如上文所述",
    "根据本节",
    "如材料所示",
]

_BLANK_SLOT_RE = re.compile(r"_{2,}|（\s*）|\(\s*\)")


def _tree_node_index(tree: dict | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not tree:
        return out

    def walk(nodes: list[dict]) -> None:
        for n in nodes:
            out[n["node_id"]] = n
            walk(n.get("children") or [])

    walk(tree.get("root_nodes") or [])
    return out


def _vague_phrases(ws: Workspace) -> list[str]:
    cfg = ws.read_config("vague_phrases.json", None)
    if isinstance(cfg, dict) and isinstance(cfg.get("phrases"), list):
        return [str(x) for x in cfg["phrases"] if str(x).strip()]
    return DEFAULT_VAGUE_PHRASES


def _dedup_threshold(ws: Workspace) -> float:
    cfg = ws.read_config("dedup.json", None)
    if isinstance(cfg, dict) and isinstance(cfg.get("dedup_similarity_threshold"), (int, float)):
        return float(cfg["dedup_similarity_threshold"])
    return 0.88


def lint_single_exam_item(
    ws: Workspace,
    raw: dict[str, Any],
    *,
    node_index: dict[str, dict],
    vague_phrases: list[str],
    origin_default: str = "generated",
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
    """Lint and canonicalize one ExamItem.

    Returns ``(canonical_item_or_None_if_hard_error, findings, was_auto_fixed)``.
    """
    findings: list[dict[str, Any]] = []
    auto_fixed = False

    if not isinstance(raw, dict):
        return (
            None,
            [
                {
                    "item_id": "unknown",
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "条目必须是对象",
                }
            ],
            False,
        )

    item = copy.deepcopy(raw)
    iid = str(item.get("item_id") or "").strip() or ws.new_random_id("q_", 6)
    item["item_id"] = iid

    itype = str(item.get("type") or "").strip()
    if itype == "multi_choice":
        itype = "multiple_choice"
        auto_fixed = True
    if itype not in EXAM_ITEM_TYPES:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"无效的题型 {itype!r}",
            }
        )
        return None, findings, auto_fixed

    stem = str(item.get("stem") or "").strip()
    if not stem:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "题干 stem 不能为空",
            }
        )
        return None, findings, auto_fixed

    diff = str(item.get("difficulty") or "medium").strip()
    if diff not in DIFFICULTIES:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"无效的难度 {diff!r}",
            }
        )
        return None, findings, auto_fixed

    bloom = item.get("bloom_level")
    if bloom is not None and bloom not in BLOOM_LEVELS:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"无效的 bloom_level {bloom!r}",
            }
        )
        return None, findings, auto_fixed

    # Node inclusion check
    node_ids = item.get("node_ids") or []
    if not isinstance(node_ids, list) or not node_ids:
        findings.append(
            {
                "item_id": iid,
                "code": "NODE_NOT_INCLUDED",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "node_ids 不能为空",
            }
        )
    else:
        for nid in node_ids:
            node = node_index.get(nid)
            if node is None or not node.get("included", True):
                findings.append(
                    {
                        "item_id": iid,
                        "code": "NODE_NOT_INCLUDED",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"节点 {nid!r} 不存在或未纳入生成范围 (included=false)",
                    }
                )

    # Asset check
    all_assets = ws.all_assets()
    asset_ids = item.get("asset_ids") or []
    if asset_ids:
        for aid in asset_ids:
            ameta = all_assets.get(aid)
            if ameta is None or ameta.get("excluded_by_user"):
                findings.append(
                    {
                        "item_id": iid,
                        "code": "ASSET_EXCLUDED",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"配图资产 {aid!r} 不存在或已被用户排除",
                    }
                )

    # Source refs + verbatim quotes check (Iron Law 6)
    findings.extend(
        validate_source_refs(
            ws,
            item.get("source_refs"),
            require_quotes=True,
            item_id=iid,
        )
    )

    # Options & answers per type + Exameow 5.6 compatibility checks
    raw_answer = str(item.get("answer") if item.get("answer") is not None else "").strip()
    norm_options: list[dict[str, str]] | None = None

    if itype in ("single_choice", "multiple_choice"):
        raw_opts = item.get("options")
        if not isinstance(raw_opts, list) or len(raw_opts) < 2 or len(raw_opts) > 8:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "选择题选项数量必须在 2~8 个之间（5.6 导入兼容性规则 1）",
                }
            )
        else:
            opt_texts: list[str] = []
            norm_options = []
            empty_found = False
            for idx, opt in enumerate(raw_opts):
                raw_text = str(opt.get("text") if isinstance(opt, dict) else opt or "")
                stripped = strip_option_label(raw_text)
                expected_key = chr(65 + idx)
                orig_key = str(opt.get("key") or "") if isinstance(opt, dict) else ""
                if stripped != raw_text.strip() or (orig_key and orig_key != expected_key):
                    auto_fixed = True
                if not stripped:
                    empty_found = True
                opt_texts.append(stripped)
                norm_options.append({"key": expected_key, "text": stripped})
            if empty_found:
                findings.append(
                    {
                        "item_id": iid,
                        "code": "EXPORT_INCOMPATIBLE",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": "选择题不得包含空白选项（5.6 导入兼容性规则 1）",
                    }
                )
            else:
                cleaned_for_dup = [clean_option_text(t) for t in opt_texts]
                if len(set(cleaned_for_dup)) < len(cleaned_for_dup):
                    findings.append(
                        {
                            "item_id": iid,
                            "code": "OPTION_DUPLICATE",
                            "severity": "hard_error",
                            "auto_fixed": False,
                            "message": "选择题存在内容重复的选项",
                        }
                    )
                folded = normalize_choice_answer(raw_answer, itype, opt_texts)
                if folded != raw_answer:
                    auto_fixed = True
                raw_answer = folded
                if itype == "single_choice" and re.fullmatch(r"[A-H]{2,}", raw_answer):
                    itype = "multiple_choice"
                    auto_fixed = True

                valid_keys = {chr(65 + i) for i in range(len(opt_texts))}
                if itype == "single_choice":
                    if len(raw_answer) != 1 or raw_answer not in valid_keys:
                        findings.append(
                            {
                                "item_id": iid,
                                "code": "ANSWER_NOT_IN_OPTIONS",
                                "severity": "hard_error",
                                "auto_fixed": False,
                                "message": f"单选题答案 {raw_answer!r} 无法对应有效选项",
                            }
                        )
                else:
                    if len(raw_answer) < 2 or not all(ch in valid_keys for ch in raw_answer):
                        findings.append(
                            {
                                "item_id": iid,
                                "code": "ANSWER_NOT_IN_OPTIONS",
                                "severity": "hard_error",
                                "auto_fixed": False,
                                "message": f"多选题答案 {raw_answer!r} 必须包含至少 2 个有效选项字母",
                            }
                        )

    elif itype == "true_false":
        if not raw_answer:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "判断题答案不能为空（5.6 规则）",
                }
            )
        else:
            folded = canonical_true_false_answer(raw_answer)
            if folded != raw_answer:
                auto_fixed = True
            raw_answer = folded

    elif itype == "fill_blank":
        if not raw_answer:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "填空题答案不能为空",
                }
            )
        if "|" in raw_answer:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "填空题答案不得包含 '|'（5.6 导入兼容性规则 4）",
                }
            )
        blank_count = len(_BLANK_SLOT_RE.findall(stem))
        if blank_count > 1:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"填空题只允许设一个空，当前检测到 {blank_count} 个空（5.6 导入兼容性规则 3）",
                }
            )

    elif itype == "short_answer":
        if not raw_answer:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "简答题答案不能为空",
                }
            )
        if "_____" in stem or (item.get("stem_without_assets") and "_____" in str(item.get("stem_without_assets"))):
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "简答题题干不得含 5 个及以上连续下划线，否则导入 Exameow 时会被误判为填空题（5.6 规则 2）",
                }
            )
        ans_probe = raw_answer.strip().replace(".", "").replace("。", "")
        if ans_probe in JUDGE_ANSWERS or raw_answer.strip().lower() in JUDGE_ANSWERS:
            findings.append(
                {
                    "item_id": iid,
                    "code": "EXPORT_INCOMPATIBLE",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"简答题答案不得恰好为判断词 {raw_answer!r}，否则导入 Exameow 时会被误判为判断题（5.6 规则 2）",
                }
            )

    # Vague reference scan (stem + stem_without_assets)
    stem_alt = str(item.get("stem_without_assets") or "").strip()
    for target_text in (stem, stem_alt):
        if not target_text:
            continue
        hit = next((p for p in vague_phrases if p in target_text), None)
        if hit:
            findings.append(
                {
                    "item_id": iid,
                    "code": "VAGUE_REFERENCE",
                    "severity": "warning",
                    "auto_fixed": False,
                    "message": f"题干含模糊指代词 {hit!r}，脱离原书后考生无法作答",
                }
            )
            break

    has_hard = any(f["severity"] == "hard_error" for f in findings)
    if has_hard:
        return None, findings, auto_fixed

    has_warn = any(f["severity"] == "warning" for f in findings)
    lint_status = "flagged" if has_warn else ("auto_fixed" if auto_fixed else "passed")

    out: dict[str, Any] = {
        "item_id": iid,
        "type": itype,
        "stem": stem,
        "answer": raw_answer,
        "explanation": str(item.get("explanation") or "").strip(),
        "difficulty": diff,
        "node_ids": list(node_ids),
        "is_cross_chapter": bool(item.get("is_cross_chapter", len(set(node_ids)) >= 2)),
        "atom_ids": list(item.get("atom_ids") or []),
        "source_refs": item["source_refs"],
        "lint_status": lint_status,
        "origin": str(item.get("origin") or origin_default),
    }
    if norm_options is not None:
        out["options"] = norm_options
    if bloom:
        out["bloom_level"] = bloom
    if asset_ids:
        out["asset_ids"] = list(asset_ids)
    if stem_alt:
        out["stem_without_assets"] = stem_alt
    if auto_fixed:
        findings.append(
            {
                "item_id": iid,
                "code": "ANSWER_NOT_IN_OPTIONS" if False else "OPTION_NORMALIZED",  # internal marker filtered below
                "severity": "info",
                "auto_fixed": True,
                "message": "已自动归一化选项或答案格式",
            }
        )
    # Keep only valid LintCode findings in output
    findings = [f for f in findings if f["severity"] in ("hard_error", "warning")]
    return out, findings, auto_fixed


def check_exam_whole_draft(
    ws: Workspace,
    items: list[dict[str, Any]],
    blueprint: dict[str, Any] | None,
    *,
    embed_fn: Callable[[list[str]], np.ndarray] | None = None,
) -> list[dict[str, Any]]:
    """Whole-draft checks run when ``final=True``: duplicate stems + blueprint quota."""
    findings: list[dict[str, Any]] = []
    threshold = _dedup_threshold(ws)

    # 1. Duplicate stem detection
    if len(items) >= 2:
        stems = [it["stem"] for it in items]
        vecs: np.ndarray | None = None
        if embed_fn is not None:
            try:
                vecs = embed_fn(stems)
            except Exception:
                vecs = None
        flagged_ids: set[str] = set()
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if vecs is not None and vecs.shape[0] == len(items):
                    vi, vj = vecs[i], vecs[j]
                    ni, nj = float(np.linalg.norm(vi)), float(np.linalg.norm(vj))
                    sim = float(np.dot(vi, vj) / (ni * nj)) if ni > 0 and nj > 0 else 0.0
                    # Combine with lexical similarity so near-identical stems never slip through
                    sim = max(sim, text_similarity(stems[i], stems[j]))
                else:
                    sim = text_similarity(stems[i], stems[j])
                if sim >= threshold and items[j]["item_id"] not in flagged_ids:
                    flagged_ids.add(items[j]["item_id"])
                    items[j]["lint_status"] = "flagged"
                    findings.append(
                        {
                            "item_id": items[j]["item_id"],
                            "code": "DUPLICATE_STEM",
                            "severity": "warning",
                            "auto_fixed": False,
                            "message": f"与题目 {items[i]['item_id']} 题干重复度 {sim:.2f} >= {threshold:.2f}",
                        }
                    )

    # 2. Blueprint quota comparison
    if blueprint:
        expected_total = int(blueprint.get("total_items") or 0)
        if expected_total and len(items) != expected_total:
            findings.append(
                {
                    "item_id": items[0]["item_id"] if items else "blueprint",
                    "code": "BLUEPRINT_MISMATCH",
                    "severity": "warning",
                    "auto_fixed": False,
                    "message": f"当前题量 ({len(items)}) 与蓝图 total_items ({expected_total}) 不一致",
                }
            )
        expected_cross = int((blueprint.get("cross_chapter") or {}).get("count") or 0)
        actual_cross = sum(1 for it in items if it.get("is_cross_chapter") or len(set(it.get("node_ids") or [])) >= 2)
        if expected_cross and actual_cross < expected_cross:
            findings.append(
                {
                    "item_id": items[0]["item_id"] if items else "blueprint",
                    "code": "BLUEPRINT_MISMATCH",
                    "severity": "warning",
                    "auto_fixed": False,
                    "message": f"跨章综合题数量 ({actual_cross}) 少于蓝图配额 ({expected_cross})",
                }
            )
        # Per-type distribution check
        bp_by_type: dict[str, int] = {}
        for cell in blueprint.get("cells") or []:
            t = cell.get("item_type")
            bp_by_type[t] = bp_by_type.get(t, 0) + int(cell.get("count") or 0)
        act_by_type: dict[str, int] = {}
        for it in items:
            t = it["type"]
            act_by_type[t] = act_by_type.get(t, 0) + 1
        if bp_by_type and bp_by_type != act_by_type and len(items) == expected_total:
            findings.append(
                {
                    "item_id": items[0]["item_id"] if items else "blueprint",
                    "code": "BLUEPRINT_MISMATCH",
                    "severity": "warning",
                    "auto_fixed": False,
                    "message": f"题型分布 {act_by_type} 与蓝图配额 {bp_by_type} 不一致",
                }
            )
    return findings


def build_review_samples(
    ws: Workspace,
    artifact_id: str,
    draft_version: int,
    items: list[dict[str, Any]],
    findings: list[dict[str, Any]],
    node_index: dict[str, dict],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Select review sample items (flagged + multi-book conflict nodes + >=10% random sample)."""
    if not items:
        return [], []

    reasons_by_id: dict[str, list[str]] = {}
    warning_by_item: dict[str, list[str]] = {}
    for f in findings:
        if f["severity"] == "warning":
            warning_by_item.setdefault(f["item_id"], []).append(f"{f['code']}: {f['message']}")

    for it in items:
        iid = it["item_id"]
        rs: list[str] = []
        if iid in warning_by_item:
            rs.extend(warning_by_item[iid])
        for nid in it.get("node_ids") or []:
            node = node_index.get(nid)
            if node and node.get("conflicts"):
                rs.append(f"涉及多书冲突节点：{node.get('title', nid)}")
                break
        if rs:
            reasons_by_id[iid] = rs

    min_sample = max(1, math.ceil(0.10 * len(items)))
    remaining = [it["item_id"] for it in items if it["item_id"] not in reasons_by_id]
    rng = random.Random(f"{artifact_id}:{draft_version}")
    rng.shuffle(remaining)
    while len(reasons_by_id) < min_sample and remaining:
        pick = remaining.pop(0)
        reasons_by_id[pick] = ["10% 随机溯源抽样"]

    sample_ids = [it["item_id"] for it in items if it["item_id"] in reasons_by_id]
    samples: list[dict[str, Any]] = []
    item_map = {it["item_id"]: it for it in items}
    for iid in sample_ids:
        it = item_map[iid]
        excerpts: list[dict[str, str]] = []
        seen_cids: set[str] = set()
        for ref in it.get("source_refs") or []:
            for cid in ref.get("chunk_ids") or []:
                if cid in seen_cids:
                    continue
                seen_cids.add(cid)
                ch = ws.get_chunk(cid)
                if ch:
                    excerpts.append({"chunk_id": cid, "excerpt": ch["text"][:400]})
        brief: dict[str, Any] = {"item_id": iid}
        if "stem" in it:
            brief["type"] = it["type"]
            brief["stem"] = it["stem"][:240]
            brief["answer"] = it["answer"]
            if it.get("options"):
                brief["options"] = it["options"]
        else:
            # Phase 4/5 narrative & courseware item brief
            for k in ("role", "layout", "page_type", "title", "subtitle", "narration", "text", "teacher_activity"):
                if k in it:
                    brief[k] = str(it[k])[:200]
        samples.append(
            {
                "item_id": iid,
                "reasons": reasons_by_id[iid],
                "item_brief": brief,
                "source_excerpts": excerpts[:3],
            }
        )
    return sample_ids, samples
