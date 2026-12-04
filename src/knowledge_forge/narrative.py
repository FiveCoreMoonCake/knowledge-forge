"""Narrative polymorphic artifacts: Lesson Plan, Slides, Video Script, and Copywriting (spec 3.5.1, 5.4)."""

from __future__ import annotations

import copy
import io
import re
from pathlib import Path
from typing import Any

import docx
from docx.shared import Inches, Pt
from pptx import Presentation
from pptx.util import Inches as PptInches, Pt as PptPt

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.exporters.exam_exporter import _provenance_tuple
from knowledge_forge.linter.atoms_linter import validate_source_refs
from knowledge_forge.workspace import Workspace

NARRATIVE_KINDS = {"lesson_plan", "slides", "video_script", "copywriting"}
EXPECTED_BUDGET_UNIT = {
    "lesson_plan": "minutes",
    "slides": "slides",
    "video_script": "seconds",
    "copywriting": "chars",
}

LESSON_ROLES = {"objectives", "lead_in", "new_content", "key_difficulty", "practice", "summary", "homework"}
SLIDE_STRUCTURAL_LAYOUTS = {"cover", "agenda", "section", "closing"}
SLIDE_CONTENT_LAYOUTS = {"bullets", "two_column", "figure", "process", "comparison", "table", "quote", "summary"}
SLIDE_LAYOUTS = SLIDE_STRUCTURAL_LAYOUTS | SLIDE_CONTENT_LAYOUTS
SCRIPT_ROLES = {"hook", "setup", "body", "turn", "recap", "cta"}
COPY_ROLES = {"headline", "lead", "body", "evidence", "closing", "cta"}

DEFAULT_NARRATIVE_LIMITS = {
    "section_budget_tolerance": 0.10,
    "copy_total_chars_tolerance": 0.10,
    "script_pace_cps": 4.5,
    "script_pace_tolerance": 0.20,
    "slide_max_title_chars": 30,
    "slide_max_bullets": 6,
    "slide_max_bullet_chars": 40,
    "slide_max_table_rows": 6,
    "slide_max_table_cols": 5,
    "slide_hard_overflow_chars": 650,
}

# Unsourced quantitative claims forbidden inside purely structural items (cover/agenda/section/closing/cta)
_UNGROUNDED_DATA_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|倍|ms|MB|GB|亿元|万人)")


def load_narrative_limits(ws: Workspace) -> dict[str, float]:
    cfg = ws.read_config("narrative_limits.json")
    merged = dict(DEFAULT_NARRATIVE_LIMITS)
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k in merged and isinstance(v, (int, float)):
                merged[k] = float(v)
    return merged


def _check_linked_exam_verified(ws: Workspace, exam_art_id: str) -> dict[str, dict[str, Any]]:
    adir = ws.artifact_dir(exam_art_id)
    meta = jsonio.read_json(adir / "artifact.json")
    if not meta or meta.get("kind") != "exam":
        raise KBError("INVALID_INPUT", f"linked_exam_artifact_id {exam_art_id!r} 不存在或不是题库产物")
    if meta.get("state") not in ("VERIFIED", "EXPORTED"):
        raise KBError(
            "INVALID_INPUT",
            f"linked_exam_artifact_id {exam_art_id!r} 当前状态为 {meta.get('state')}，必须先达到 VERIFIED",
        )
    draft = jsonio.read_json(adir / "draft.json") or {"items": []}
    return {it["item_id"]: it for it in (draft.get("items") or [])}


def validate_narrative_blueprint(
    ws: Workspace,
    *,
    artifact_id: str,
    kind: str,
    version: int,
    bp_in: dict[str, Any],
    node_idx: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    if kind not in NARRATIVE_KINDS:
        raise KBError("INVALID_INPUT", f"未知的叙事产物类型: {kind!r}")
    audience = str(bp_in.get("audience") or "").strip()
    goal = str(bp_in.get("goal") or "").strip()
    budget = bp_in.get("budget")
    sections = bp_in.get("sections")
    if not audience or not goal or not isinstance(budget, dict) or not isinstance(sections, list) or not sections:
        raise KBError("INVALID_INPUT", "叙事蓝图必须提供非空 audience、goal、budget 与 sections")

    exp_unit = EXPECTED_BUDGET_UNIT[kind]
    if budget.get("unit") != exp_unit:
        raise KBError("INVALID_INPUT", f"{kind} 的 budget.unit 必须为 {exp_unit!r}")
    total_b = int(budget.get("total") or 0)
    if total_b <= 0:
        raise KBError("INVALID_INPUT", "budget.total 必须 > 0")

    sec_sum = 0
    seen_sids: set[str] = set()
    clean_secs: list[dict[str, Any]] = []
    for s in sections:
        if not isinstance(s, dict):
            raise KBError("INVALID_INPUT", "sections 元素必须是对象")
        sid = str(s.get("section_id") or "").strip()
        stitle = str(s.get("title") or "").strip()
        srole = str(s.get("role") or "").strip()
        sb = int(s.get("budget") or 0)
        if not sid or not stitle or sb <= 0 or sid in seen_sids:
            raise KBError("INVALID_INPUT", f"section {sid!r} 缺少唯一 section_id、title 或正整数 budget")
        seen_sids.add(sid)

        if kind == "slides" and srole != "slide_group":
            raise KBError("INVALID_INPUT", "PPT 蓝图每段的 role 必须固定为 'slide_group'")
        if kind == "lesson_plan" and srole not in LESSON_ROLES:
            raise KBError("INVALID_INPUT", f"教案段无效 role: {srole!r}")
        if kind == "video_script" and srole not in SCRIPT_ROLES:
            raise KBError("INVALID_INPUT", f"视频稿段无效 role: {srole!r}")
        if kind == "copywriting" and srole not in COPY_ROLES:
            raise KBError("INVALID_INPUT", f"文案段无效 role: {srole!r}")

        nids = [str(x) for x in (s.get("node_ids") or [])]
        for nid in nids:
            node = node_idx.get(nid)
            if node is None or not node.get("included", True):
                raise KBError("NODE_NOT_INCLUDED", f"蓝图段 {sid} 引用的节点 {nid!r} 不存在或未纳入范围")
        sec_sum += sb
        sec_out: dict[str, Any] = {
            "section_id": sid,
            "title": stitle,
            "role": srole,
            "node_ids": nids,
            "budget": sb,
        }
        for opt_k in ("atom_ids", "asset_ids", "note"):
            if s.get(opt_k) is not None:
                sec_out[opt_k] = s[opt_k]
        clean_secs.append(sec_out)

    if sec_sum != total_b:
        raise KBError("INVALID_INPUT", f"蓝图各段预算之和 ({sec_sum}) 必须等于 budget.total ({total_b})")

    linked_exam = bp_in.get("linked_exam_artifact_id")
    if linked_exam:
        if kind != "lesson_plan":
            raise KBError("INVALID_INPUT", "仅教案 (lesson_plan) 支持 linked_exam_artifact_id")
        _check_linked_exam_verified(ws, str(linked_exam))

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "artifact_id": artifact_id,
        "kind": kind,
        "version": version,
        "audience": audience,
        "goal": goal,
        "budget": {"unit": exp_unit, "total": total_b},
        "sections": clean_secs,
    }
    if bp_in.get("tone"):
        out["tone"] = str(bp_in["tone"])
    if bp_in.get("platform"):
        out["platform"] = str(bp_in["platform"])
    if linked_exam:
        out["linked_exam_artifact_id"] = str(linked_exam)
    return out, []


def _is_structural_item(kind: str, item: dict[str, Any]) -> bool:
    if kind == "slides" and item.get("layout") in SLIDE_STRUCTURAL_LAYOUTS:
        return True
    if kind in ("video_script", "copywriting") and item.get("role") == "cta":
        return True
    return False


def lint_single_narrative_item(
    ws: Workspace,
    *,
    kind: str,
    raw: dict[str, Any],
    blueprint: dict[str, Any] | None,
    node_index: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
    findings: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return (
            None,
            [{"item_id": "unknown", "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "条目必须是对象"}],
            False,
        )

    item = copy.deepcopy(raw)
    prefix = {"lesson_plan": "ls_", "slides": "sl_", "video_script": "sc_", "copywriting": "cp_"}.get(kind, "it_")
    iid = str(item.get("item_id") or "").strip() or ws.new_random_id(prefix, 6)
    item["item_id"] = iid

    limits = load_narrative_limits(ws)
    bp_secs = {s["section_id"]: s for s in ((blueprint or {}).get("sections") or [])}
    sec_id = str(item.get("section_id") or "").strip()
    if not sec_id or (bp_secs and sec_id not in bp_secs):
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"section_id {sec_id!r} 在蓝图中不存在",
            }
        )

    structural = _is_structural_item(kind, item)
    nids = [str(x) for x in (item.get("node_ids") or [])]
    if not structural and not nids:
        findings.append(
            {
                "item_id": iid,
                "code": "NODE_NOT_INCLUDED",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "非结构性条目 node_ids 不能为空",
            }
        )
    for nid in nids:
        node = node_index.get(nid)
        if node is None or not node.get("included", True):
            findings.append(
                {
                    "item_id": iid,
                    "code": "NODE_NOT_INCLUDED",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"节点 {nid!r} 不存在或未纳入范围",
                }
            )

    all_assets = ws.all_assets()
    aids = [str(x) for x in (item.get("asset_ids") or []) if str(x).strip()]
    for aid in aids:
        am = all_assets.get(aid)
        if am is None or am.get("excluded_by_user"):
            findings.append(
                {
                    "item_id": iid,
                    "code": "ASSET_EXCLUDED",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"引用的图表资产 {aid!r} 不存在或已被排除",
                }
            )

    refs = item.get("source_refs") or []
    if structural and not refs:
        # Spec 3.5.1 #2: structural items without source_refs must not state statistics/definitions
        probe_txt = " ".join(
            str(item.get(k) or "") for k in ("title", "narration", "text", "speaker_notes")
        ) + " " + " ".join(str(x) for x in (item.get("bullets") or []))
        if _UNGROUNDED_DATA_RE.search(probe_txt):
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "无溯源纯结构性条目（封面/目录/CTA）不得包含统计数据或数值结论",
                }
            )
    else:
        findings.extend(validate_source_refs(ws, refs, require_quotes=True, item_id=iid))

    # ---------------- Per-Kind Structural & Density Checks ----------------
    if kind == "lesson_plan":
        role = str(item.get("role") or "")
        title = str(item.get("title") or "").strip()
        minutes = item.get("minutes")
        t_act = str(item.get("teacher_activity") or "").strip()
        s_act = str(item.get("student_activity") or "").strip()
        kpts = item.get("key_points")
        if role not in LESSON_ROLES or not title or not isinstance(minutes, (int, float)) or minutes <= 0 or not t_act or not s_act or not isinstance(kpts, list):
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "教案环节缺少有效的 role / title / minutes / teacher_activity / student_activity / key_points",
                }
            )
        quiz_ids = item.get("quiz_item_ids") or []
        if quiz_ids:
            linked_exam = (blueprint or {}).get("linked_exam_artifact_id")
            if not linked_exam:
                findings.append(
                    {
                        "item_id": iid,
                        "code": "STRUCTURE_INVALID",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": "引用 quiz_item_ids 时蓝图必须配置 linked_exam_artifact_id",
                    }
                )
            else:
                try:
                    exam_items_map = _check_linked_exam_verified(ws, str(linked_exam))
                    for qid in quiz_ids:
                        if str(qid) not in exam_items_map:
                            findings.append(
                                {
                                    "item_id": iid,
                                    "code": "STRUCTURE_INVALID",
                                    "severity": "hard_error",
                                    "auto_fixed": False,
                                    "message": f"随堂测验题目 {qid!r} 在题库 {linked_exam} 中不存在",
                                }
                            )
                except KBError as e:
                    findings.append(
                        {
                            "item_id": iid,
                            "code": "STRUCTURE_INVALID",
                            "severity": "hard_error",
                            "auto_fixed": False,
                            "message": e.message,
                        }
                    )

    elif kind == "slides":
        layout = str(item.get("layout") or "")
        title = str(item.get("title") or "").strip()
        snotes = str(item.get("speaker_notes") if item.get("speaker_notes") is not None else "")
        if layout not in SLIDE_LAYOUTS or not title:
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"无效的 PPT layout {layout!r} 或缺少 title",
                }
            )
        else:
            # Layout <-> required field correspondence (spec 3.5.1 row 4)
            if layout == "process" and not (isinstance(item.get("steps"), list) and len(item["steps"]) > 0):
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "process 版式必须提供非空 steps 数组"})
            elif layout in ("two_column", "comparison") and not (isinstance(item.get("columns"), list) and len(item["columns"]) == 2):
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": f"{layout} 版式必须包含恰好 2 栏 columns"})
            elif layout == "figure" and not aids:
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "figure 版式必须绑定至少 1 个 asset_id"})
            elif layout == "table":
                tbl = item.get("table")
                if not isinstance(tbl, dict) or not tbl.get("headers") or not tbl.get("rows"):
                    findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "table 版式必须提供 headers 与 rows"})
            elif layout == "quote" and not str(item.get("quote") or "").strip():
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "quote 版式必须提供非空 quote 字段"})
            elif layout in ("bullets", "summary") and not (isinstance(item.get("bullets"), list) and len(item["bullets"]) > 0):
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": f"{layout} 版式必须提供非空 bullets 数组"})

            # Density warnings (spec 3.5.1 row 5)
            max_t = int(limits["slide_max_title_chars"])
            max_b_cnt = int(limits["slide_max_bullets"])
            max_b_len = int(limits["slide_max_bullet_chars"])
            if len(title) > max_t:
                findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"单页标题 {len(title)} 字超过上限 {max_t} 字"})

            bullet_lists: list[list[str]] = []
            if isinstance(item.get("bullets"), list):
                bullet_lists.append([str(b) for b in item["bullets"]])
            if isinstance(item.get("steps"), list):
                bullet_lists.append([str(s) for s in item["steps"]])
            if isinstance(item.get("columns"), list):
                for col in item["columns"]:
                    if isinstance(col, dict) and isinstance(col.get("bullets"), list):
                        bullet_lists.append([str(b) for b in col["bullets"]])
            for bl in bullet_lists:
                if len(bl) > max_b_cnt:
                    findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"单页要点条数 ({len(bl)}) 超过上限 {max_b_cnt} 条，建议拆页"})
                    break
                if any(len(b) > max_b_len for b in bl):
                    findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"存在超过 {max_b_len} 字的超长要点，建议精简或拆页"})
                    break
            if isinstance(item.get("table"), dict):
                th = item["table"].get("headers") or []
                tr = item["table"].get("rows") or []
                if len(tr) > int(limits["slide_max_table_rows"]) or len(th) > int(limits["slide_max_table_cols"]):
                    findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"PPT 表格 ({len(tr)}行×{len(th)}列) 超出 6行×5列密度上限"})
        item["speaker_notes"] = snotes

    elif kind == "video_script":
        role = str(item.get("role") or "")
        secs = item.get("seconds")
        narr = str(item.get("narration") or "").strip()
        vis = str(item.get("visual") or "").strip()
        if role not in SCRIPT_ROLES or not isinstance(secs, (int, float)) or secs <= 0 or not narr or not vis:
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "视频稿分镜必须提供有效 role / seconds / narration / visual"})
        else:
            est_sec = len(narr) / float(limits["script_pace_cps"])
            rel_diff = abs(est_sec - float(secs)) / float(secs)
            if rel_diff > float(limits["script_pace_tolerance"]):
                findings.append(
                    {
                        "item_id": iid,
                        "code": "TIME_BUDGET_MISMATCH",
                        "severity": "warning",
                        "auto_fixed": False,
                        "message": f"口播字数 ({len(narr)}字，按 {limits['script_pace_cps']}字/秒约 {est_sec:.1f}s) 与分镜时长 ({secs}s) 偏差超过 20%",
                    }
                )

    elif kind == "copywriting":
        role = str(item.get("role") or "")
        txt = str(item.get("text") or "").strip()
        if role not in COPY_ROLES or not txt:
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "文案段落必须提供有效 role 与非空 text"})

    if any(f["severity"] == "hard_error" for f in findings):
        return None, findings, False

    has_warn = any(f["severity"] == "warning" for f in findings)
    item["node_ids"] = nids
    item["atom_ids"] = [str(x) for x in (item.get("atom_ids") or [])]
    if aids:
        item["asset_ids"] = aids
    item["source_refs"] = refs
    item["lint_status"] = "flagged" if has_warn else "passed"
    item["origin"] = str(item.get("origin") or "generated")
    return item, findings, False


def check_narrative_whole_draft(
    ws: Workspace,
    kind: str,
    items: list[dict[str, Any]],
    blueprint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    limits = load_narrative_limits(ws)
    anchor_id = items[0]["item_id"] if items else "draft"

    if not items:
        findings.append({"item_id": anchor_id, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "叙事产物草稿不能为空"})
        return findings

    # Re-collect per-item warnings across all staged items so lint_report stays complete on upsert
    for it in items:
        if it.get("lint_status") == "flagged":
            it["lint_status"] = "passed"
        _, item_fs, _ = lint_single_narrative_item(ws, kind=kind, raw=it, blueprint=blueprint, node_index={nid: {"included": True} for nid in (it.get("node_ids") or [])})
        for f in item_fs:
            if f["severity"] == "warning":
                it["lint_status"] = "flagged"
                findings.append(f)

    # Mandatory whole-draft structural rules (hard_error per spec 3.5.1 table!)
    if kind == "lesson_plan":
        roles_present = {it.get("role") for it in items}
        missing_roles = {"objectives", "new_content", "summary"} - roles_present
        if missing_roles:
            findings.append(
                {
                    "item_id": anchor_id,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"教案缺少必备教学环节: {sorted(missing_roles)}",
                }
            )
    elif kind == "slides":
        if items[0].get("layout") != "cover":
            findings.append(
                {
                    "item_id": items[0]["item_id"],
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "PPT 第一页的版式必须为 'cover'",
                }
            )
    elif kind == "video_script":
        if items[0].get("role") != "hook":
            findings.append(
                {
                    "item_id": items[0]["item_id"],
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "视频稿第一个分镜的 role 必须为 'hook'",
                }
            )
    elif kind == "copywriting":
        if items[0].get("role") != "headline":
            findings.append(
                {
                    "item_id": items[0]["item_id"],
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "文案第一个段落的 role 必须为 'headline'",
                }
            )

    # Blueprint section coverage & budget deviation warnings (spec 3.5.1 row 2 & row 7)
    if blueprint:
        tol = float(limits["section_budget_tolerance"])
        by_sec: dict[str, list[dict[str, Any]]] = {}
        for it in items:
            by_sec.setdefault(it["section_id"], []).append(it)

        for sec in blueprint.get("sections") or []:
            sid = sec["section_id"]
            s_items = by_sec.get(sid) or []
            if not s_items:
                findings.append(
                    {
                        "item_id": anchor_id,
                        "code": "BLUEPRINT_MISMATCH",
                        "severity": "warning",
                        "auto_fixed": False,
                        "message": f"蓝图段 {sid!r} ({sec['title']}) 下没有任何草稿条目",
                    }
                )
                continue
            target_b = float(sec["budget"])
            if kind == "lesson_plan":
                actual_b = sum(float(x.get("minutes") or 0) for x in s_items)
            elif kind == "slides":
                actual_b = float(len(s_items))
            elif kind == "video_script":
                actual_b = sum(float(x.get("seconds") or 0) for x in s_items)
            else:
                actual_b = sum(float(len(str(x.get("text") or ""))) for x in s_items)

            if target_b > 0 and abs(actual_b - target_b) / target_b > tol:
                findings.append(
                    {
                        "item_id": s_items[0]["item_id"],
                        "code": "TIME_BUDGET_MISMATCH",
                        "severity": "warning",
                        "auto_fixed": False,
                        "message": f"蓝图段 {sid!r} 实际预算 ({actual_b:.1f}) 与蓝图目标 ({target_b:.1f}) 偏差超过 {int(tol * 100)}%",
                    }
                )

        if kind == "copywriting":
            total_chars = sum(len(str(x.get("text") or "")) for x in items)
            bp_total = float((blueprint.get("budget") or {}).get("total") or 0)
            ctol = float(limits["copy_total_chars_tolerance"])
            if bp_total > 0 and abs(total_chars - bp_total) / bp_total > ctol:
                findings.append(
                    {
                        "item_id": anchor_id,
                        "code": "TIME_BUDGET_MISMATCH",
                        "severity": "warning",
                        "auto_fixed": False,
                        "message": f"文案全文总字数 ({total_chars}) 与蓝图预算 ({int(bp_total)}) 偏差超过 {int(ctol * 100)}%",
                    }
                )

    return findings


# ==============================================================================
# Narrative Compilers (.docx / .pptx / .md)
# ==============================================================================
def _append_provenance_docx(ws: Workspace, doc, rows: list[tuple[dict[str, Any], str, list[Path]]]) -> None:
    doc.add_heading("溯源附录", level=1)
    tbl = doc.add_table(rows=1, cols=5)
    for ci, h in enumerate(["序号", "item_id", "来源文档", "页码", "逐字引文"]):
        tbl.rows[0].cells[ci].text = h
    for idx, (it, _, _) in enumerate(rows, start=1):
        docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
        rc = tbl.add_row().cells
        rc[0].text = str(idx)
        rc[1].text = it["item_id"]
        rc[2].text = docs_s or "（结构性条目）"
        rc[3].text = pages_s
        rc[4].text = quotes_s


def _append_provenance_md(ws: Workspace, lines: list[str], rows: list[tuple[dict[str, Any], str, list[Path]]]) -> None:
    lines.extend(["", "---", "", "## 溯源附录", "", "| 序号 | item_id | 来源文档 | 页码 | 逐字引文 |", "| --- | --- | --- | --- | --- |"])
    for idx, (it, _, _) in enumerate(rows, start=1):
        docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
        q_clean = quotes_s.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {idx} | `{it['item_id']}` | {docs_s or '结构性条目'} | {pages_s} | {q_clean} |")


def _export_lesson_plan(
    ws: Workspace,
    fmt: str,
    out_file: Path,
    project_title: str,
    blueprint: dict[str, Any],
    rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
) -> None:
    linked_exam_id = blueprint.get("linked_exam_artifact_id")
    linked_quiz_map = _check_linked_exam_verified(ws, linked_exam_id) if linked_exam_id else {}
    referenced_qids: list[str] = []
    for it, _, _ in rows:
        for qid in it.get("quiz_item_ids") or []:
            if qid in linked_quiz_map and qid not in referenced_qids:
                referenced_qids.append(qid)

    if fmt == "md":
        lines = [
            f"# 教学设计教案：{project_title}",
            "",
            f"- **授课对象**：{blueprint.get('audience', '')}",
            f"- **总时长**：{(blueprint.get('budget') or {}).get('total', 0)} 分钟",
            f"- **教学目标**：{blueprint.get('goal', '')}",
            "",
            "| 环节 | 时长(分) | 教师活动 | 学生活动 | 核心要点 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for it, _, _ in rows:
            kpts = "；".join(it.get("key_points") or [])
            lines.append(
                f"| {it['title']} (`{it['role']}`) | {it['minutes']} | {it['teacher_activity']} | {it['student_activity']} | {kpts} |"
            )
        if referenced_qids:
            lines.extend(["", "## 随堂测验题", ""])
            for qi, qid in enumerate(referenced_qids, start=1):
                q = linked_quiz_map[qid]
                lines.append(f"{qi}. **{q['stem']}** （答案：`{q['answer']}`）")
        _append_provenance_md(ws, lines, rows)
        jsonio.atomic_write_text(out_file, "\n".join(lines) + "\n")
        return

    if fmt == "docx":
        doc = docx.Document()
        doc.add_heading(f"教学设计教案：{project_title}", level=0)
        if figure_report.get("embedded_original", 0) > 0:
            doc.add_paragraph("声明：仅供个人学习 / 内部教学使用。").runs[0].bold = True

        # Header meta table
        meta_tbl = doc.add_table(rows=2, cols=2)
        meta_tbl.rows[0].cells[0].text = f"课题：{project_title}"
        meta_tbl.rows[0].cells[1].text = f"授课对象：{blueprint.get('audience', '')}"
        meta_tbl.rows[1].cells[0].text = f"总时长：{(blueprint.get('budget') or {}).get('total', 0)} 分钟"
        meta_tbl.rows[1].cells[1].text = f"教学目标：{blueprint.get('goal', '')}"
        doc.add_paragraph()

        # Segment table
        seg_tbl = doc.add_table(rows=1, cols=5)
        for ci, h in enumerate(["环节", "时间(分)", "教师活动", "学生活动", "要点"]):
            seg_tbl.rows[0].cells[ci].text = h
        for it, _, imgs in rows:
            rc = seg_tbl.add_row().cells
            rc[0].text = f"{it['title']} ({it['role']})"
            rc[1].text = str(it["minutes"])
            rc[2].text = it["teacher_activity"]
            rc[3].text = it["student_activity"]
            rc[4].text = "\n".join(f"• {kp}" for kp in (it.get("key_points") or []))
            for img_p in imgs:
                if img_p.exists():
                    doc.add_picture(str(img_p), width=Inches(3.2))

        if referenced_qids:
            doc.add_heading("随堂测验附录", level=1)
            for qi, qid in enumerate(referenced_qids, start=1):
                q = linked_quiz_map[qid]
                doc.add_paragraph(f"{qi}. {q['stem']}  [答案: {q['answer']}]")

        _append_provenance_docx(ws, doc, rows)
        mem = io.BytesIO()
        doc.save(mem)
        jsonio.atomic_write_bytes(out_file, mem.getvalue())
        return

    raise KBError("INVALID_INPUT", f"教案不支持导出格式 {fmt!r}")


def _pick_pptx_slide_layout(prs: Presentation, layout_name: str):
    # If user placed a custom .pptx template with layout names matching SlideLayout, use it!
    for sl in prs.slide_layouts:
        if (sl.name or "").strip().lower() == layout_name.lower():
            return sl
    # Built-in fallback layout mapping: 0=Title, 6=Blank (we place clean structured frames deterministically)
    if layout_name in ("cover", "section", "closing") and len(prs.slide_layouts) > 0:
        return prs.slide_layouts[6 if len(prs.slide_layouts) > 6 else 0]
    return prs.slide_layouts[6 if len(prs.slide_layouts) > 6 else 0]


def _fit_font_pt(total_chars: int, hard_limit: int, item_id: str) -> int:
    """Spec 3.5.1: shrink font down to >= 18pt when dense; raise DENSITY_EXCEEDED if still overflowing."""
    if total_chars > hard_limit:
        raise KBError(
            "LINT_REJECTED",
            f"PPT 页面 {item_id} 正文总字数 ({total_chars}) 缩至最小 18 磅后仍超出页面容量 ({hard_limit})",
            data={"findings": [{"item_id": item_id, "code": "DENSITY_EXCEEDED", "severity": "hard_error", "auto_fixed": False, "message": "Text overflow at 18pt"}]},
        )
    if total_chars <= 140:
        return 22
    if total_chars <= 260:
        return 20
    return 18


def _export_slides(
    ws: Workspace,
    fmt: str,
    out_file: Path,
    project_title: str,
    rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
) -> None:
    limits = load_narrative_limits(ws)
    hard_cap = int(limits["slide_hard_overflow_chars"])

    if fmt == "md":
        lines = [f"# {project_title}（课件讲义版）", ""]
        if figure_report.get("embedded_original", 0) > 0:
            lines.extend(["> 声明：仅供个人学习 / 内部教学使用。", ""])
        for idx, (it, _, imgs) in enumerate(rows, start=1):
            lines.append(f"## Slide {idx}: {it['title']} (`{it['layout']}`)")
            lines.append("")
            for b in it.get("bullets") or []:
                lines.append(f"- {b}")
            for st in it.get("steps") or []:
                lines.append(f"1. {st}")
            for col in it.get("columns") or []:
                if col.get("heading"):
                    lines.append(f"### {col['heading']}")
                for cb in col.get("bullets") or []:
                    lines.append(f"- {cb}")
            if it.get("quote"):
                lines.append(f"> {it['quote']}")
            for p in imgs:
                lines.append(f"![配图]({ws.rel(p)})")
            if it.get("speaker_notes"):
                lines.append(f"\n*讲稿备注：{it['speaker_notes']}*")
            lines.append("")
        _append_provenance_md(ws, lines, rows)
        jsonio.atomic_write_text(out_file, "\n".join(lines))
        return

    if fmt == "pptx":
        # Check user custom template in .kb/config/templates/ first (spec 3.5.1)
        tpl_dir = ws.p("config", "templates")
        custom_tpls = sorted(tpl_dir.glob("*.pptx")) if tpl_dir.exists() else []
        prs = Presentation(str(custom_tpls[0])) if custom_tpls else Presentation()
        if not custom_tpls:
            prs.slide_width = PptInches(13.333)
            prs.slide_height = PptInches(7.5)

        for idx, (it, _, imgs) in enumerate(rows, start=1):
            lname = it["layout"]
            sl_layout = _pick_pptx_slide_layout(prs, lname)
            slide = prs.slides.add_slide(sl_layout)

            # Title box
            tbox = slide.shapes.add_textbox(PptInches(0.7), PptInches(0.45), PptInches(11.8), PptInches(0.95))
            tf_t = tbox.text_frame
            tf_t.word_wrap = True
            p0 = tf_t.paragraphs[0]
            p0.text = it["title"]
            p0.font.size = PptPt(28 if lname in SLIDE_STRUCTURAL_LAYOUTS else 24)
            p0.font.bold = True

            if idx == 1 and figure_report.get("embedded_original", 0) > 0:
                p_sub = tf_t.add_paragraph()
                p_sub.text = "声明：仅供个人学习 / 内部教学使用"
                p_sub.font.size = PptPt(18)

            # Body rendering by SlideLayout
            if lname in ("two_column", "comparison") and it.get("columns"):
                for col_i, col_data in enumerate(it["columns"][:2]):
                    col_txt = "\n".join(col_data.get("bullets") or [])
                    fpt = _fit_font_pt(len(col_txt), hard_cap, it["item_id"])
                    cbox = slide.shapes.add_textbox(PptInches(0.7 + col_i * 6.0), PptInches(1.65), PptInches(5.6), PptInches(5.0))
                    ctf = cbox.text_frame
                    ctf.word_wrap = True
                    if col_data.get("heading"):
                        hp = ctf.paragraphs[0]
                        hp.text = str(col_data["heading"])
                        hp.font.bold = True
                        hp.font.size = PptPt(max(18, fpt))
                    for b in col_data.get("bullets") or []:
                        bp = ctf.add_paragraph()
                        bp.text = f"• {b}"
                        bp.font.size = PptPt(fpt)
            elif lname == "table" and isinstance(it.get("table"), dict):
                hdrs = it["table"].get("headers") or []
                trows = it["table"].get("rows") or []
                tshape = slide.shapes.add_table(len(trows) + 1, len(hdrs), PptInches(0.8), PptInches(1.8), PptInches(11.5), PptInches(4.5))
                for ci, h in enumerate(hdrs):
                    cell = tshape.table.cell(0, ci)
                    cell.text = str(h)
                    cell.text_frame.paragraphs[0].font.size = PptPt(18)
                for ri, rvals in enumerate(trows, start=1):
                    for ci, val in enumerate(rvals[: len(hdrs)]):
                        cell = tshape.table.cell(ri, ci)
                        cell.text = str(val)
                        cell.text_frame.paragraphs[0].font.size = PptPt(18)
            else:
                lines_body: list[str] = []
                if lname == "process":
                    lines_body = [f"{si}. {s}" for si, s in enumerate(it.get("steps") or [], start=1)]
                elif lname == "quote" and it.get("quote"):
                    lines_body = [f"“{it['quote']}”"]
                else:
                    lines_body = [f"• {b}" for b in (it.get("bullets") or [])]

                total_c = sum(len(x) for x in lines_body)
                fpt = _fit_font_pt(total_c, hard_cap, it["item_id"])
                has_pic = len(imgs) > 0
                body_w = PptInches(6.2) if has_pic else PptInches(11.6)
                if lines_body:
                    bbox = slide.shapes.add_textbox(PptInches(0.7), PptInches(1.7), body_w, PptInches(5.0))
                    btf = bbox.text_frame
                    btf.word_wrap = True
                    for li, lstr in enumerate(lines_body):
                        lp = btf.paragraphs[0] if li == 0 else btf.add_paragraph()
                        lp.text = lstr
                        lp.font.size = PptPt(fpt)

                if has_pic and imgs[0].exists():
                    slide.shapes.add_picture(str(imgs[0]), PptInches(7.2 if lines_body else 2.5), PptInches(1.8), width=PptInches(5.2))

            # Speaker notes + inline provenance summary in notes
            docs_s, pages_s, quotes_s = _provenance_tuple(ws, it)
            note_lines = [it.get("speaker_notes") or ""]
            if docs_s:
                note_lines.append(f"[出处] {docs_s} ({pages_s}): {quotes_s}")
            slide.notes_slide.notes_text_frame.text = "\n".join(x for x in note_lines if x)

        mem = io.BytesIO()
        prs.save(mem)
        jsonio.atomic_write_bytes(out_file, mem.getvalue())
        return

    raise KBError("INVALID_INPUT", f"PPT 不支持导出格式 {fmt!r}")


def _export_video_script(
    ws: Workspace,
    fmt: str,
    out_file: Path,
    project_title: str,
    rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
) -> None:
    total_sec = sum(int(it.get("seconds") or 0) for it, _, _ in rows)
    if fmt == "md":
        lines = [
            f"# 视频分镜口播稿：{project_title}",
            "",
            f"**总时长**：{total_sec} 秒",
            "",
            "| 时间(秒) | 画面与字幕 | 口播词 |",
            "| --- | --- | --- |",
        ]
        for it, _, _ in rows:
            vis = it["visual"] + (f" （字幕：{it['on_screen_text']}）" if it.get("on_screen_text") else "")
            lines.append(f"| {it['seconds']}s (`{it['role']}`) | {vis} | {it['narration']} |")
        _append_provenance_md(ws, lines, rows)
        jsonio.atomic_write_text(out_file, "\n".join(lines) + "\n")
        return

    if fmt == "docx":
        doc = docx.Document()
        doc.add_heading(f"视频分镜口播稿：{project_title}", level=0)
        if figure_report.get("embedded_original", 0) > 0:
            doc.add_paragraph("声明：仅供个人学习 / 内部教学使用。").runs[0].bold = True
        doc.add_paragraph(f"总时长：{total_sec} 秒").runs[0].bold = True

        tbl = doc.add_table(rows=1, cols=3)
        for ci, h in enumerate(["时间", "画面", "口播"]):
            tbl.rows[0].cells[ci].text = h
        for it, _, imgs in rows:
            rc = tbl.add_row().cells
            rc[0].text = f"{it['seconds']}s ({it['role']})"
            vis = it["visual"] + (f"\n[画面字幕] {it['on_screen_text']}" if it.get("on_screen_text") else "")
            rc[1].text = vis
            rc[2].text = it["narration"]
            for img_p in imgs:
                if img_p.exists():
                    rc[1].paragraphs[0].add_run().add_picture(str(img_p), width=Inches(1.8))

        _append_provenance_docx(ws, doc, rows)
        mem = io.BytesIO()
        doc.save(mem)
        jsonio.atomic_write_bytes(out_file, mem.getvalue())
        return

    raise KBError("INVALID_INPUT", f"视频稿不支持导出格式 {fmt!r}")


def _export_copywriting(
    ws: Workspace,
    fmt: str,
    out_file: Path,
    project_title: str,
    rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
) -> None:
    if fmt == "md":
        lines: list[str] = []
        if figure_report.get("embedded_original", 0) > 0:
            lines.extend(["> 声明：仅供个人学习 / 内部教学使用。", ""])
        for it, _, imgs in rows:
            if it["role"] == "headline":
                lines.append(f"# {it['text']}")
            else:
                lines.append(it["text"])
            lines.append("")
            for p in imgs:
                lines.append(f"![配图]({ws.rel(p)})")
                lines.append("")
        _append_provenance_md(ws, lines, rows)
        jsonio.atomic_write_text(out_file, "\n".join(lines))
        return

    if fmt == "docx":
        doc = docx.Document()
        if figure_report.get("embedded_original", 0) > 0:
            doc.add_paragraph("声明：仅供个人学习 / 内部教学使用。").runs[0].bold = True
        for it, _, imgs in rows:
            if it["role"] == "headline":
                doc.add_heading(it["text"], level=0)
            else:
                p = doc.add_paragraph(it["text"])
                p.paragraph_format.space_after = Pt(8)
            for img_p in imgs:
                if img_p.exists():
                    doc.add_picture(str(img_p), width=Inches(4.0))
        _append_provenance_docx(ws, doc, rows)
        mem = io.BytesIO()
        doc.save(mem)
        jsonio.atomic_write_bytes(out_file, mem.getvalue())
        return

    raise KBError("INVALID_INPUT", f"文案不支持导出格式 {fmt!r}")


def export_narrative_artifact(
    ws: Workspace,
    *,
    kind: str,
    fmt: str,
    out_file: Path,
    artifact_id: str,
    project_title: str,
    blueprint: dict[str, Any],
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
) -> None:
    if kind == "lesson_plan":
        _export_lesson_plan(ws, fmt, out_file, project_title, blueprint, resolved_rows, figure_report)
    elif kind == "slides":
        _export_slides(ws, fmt, out_file, project_title, resolved_rows, figure_report)
    elif kind == "video_script":
        _export_video_script(ws, fmt, out_file, project_title, resolved_rows, figure_report)
    elif kind == "copywriting":
        _export_copywriting(ws, fmt, out_file, project_title, resolved_rows, figure_report)
    else:
        raise KBError("INVALID_INPUT", f"未知的叙事产物类型: {kind!r}")
