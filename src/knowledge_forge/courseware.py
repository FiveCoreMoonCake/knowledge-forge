"""Interactive Rich-Media HTML5 Courseware (`courseware`): Blueprint, Linter, TTS Binder & Offline/CDN Compiler."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import mimetypes
import shutil
from pathlib import Path
from typing import Any

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.exporters.exam_exporter import _provenance_tuple
from knowledge_forge.linter.atoms_linter import validate_source_refs
from knowledge_forge.narrative import (
    _UNGROUNDED_DATA_RE,
    _append_provenance_md,
    _check_linked_exam_verified,
    load_narrative_limits,
)
from knowledge_forge.workspace import Workspace, now_iso

COURSEWARE_STRUCTURAL_PAGES = {"cover", "agenda", "section", "closing"}
COURSEWARE_CONTENT_PAGES = {
    "reveal_bullets",
    "two_column",
    "stepper_process",
    "interactive_tabs",
    "figure_spotlight",
    "table",
    "quote",
}
COURSEWARE_MEDIA_PAGES = {"video_lesson", "audio_story"}
COURSEWARE_QUIZ_PAGES = {"quiz_checkpoint"}
COURSEWARE_PAGE_TYPES = (
    COURSEWARE_STRUCTURAL_PAGES | COURSEWARE_CONTENT_PAGES | COURSEWARE_MEDIA_PAGES | COURSEWARE_QUIZ_PAGES
)

COURSEWARE_THEMES = {"modern_light", "academic_slate", "cyber_dark"}
COURSEWARE_ANIMATIONS = {"none", "fade", "stagger", "step_click"}

INLINE_SINGLE_ASSET_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB per asset inline threshold in offline mode
INLINE_TOTAL_MAX_BYTES = 16 * 1024 * 1024        # 16 MiB total inline threshold before auto-bundling media/


def validate_courseware_blueprint(
    ws: Workspace,
    *,
    artifact_id: str,
    version: int,
    bp_in: dict[str, Any],
    node_idx: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[str]]:
    audience = str(bp_in.get("audience") or "").strip()
    goal = str(bp_in.get("goal") or "").strip()
    budget = bp_in.get("budget")
    sections = bp_in.get("sections")
    if not audience or not goal or not isinstance(budget, dict) or not isinstance(sections, list) or not sections:
        raise KBError("INVALID_INPUT", "互动课件蓝图必须提供非空 audience、goal、budget 与 sections")

    if budget.get("unit") != "pages":
        raise KBError("INVALID_INPUT", "courseware 的 budget.unit 必须为 'pages'")
    total_b = int(budget.get("total") or 0)
    if total_b <= 0:
        raise KBError("INVALID_INPUT", "budget.total 必须 > 0")

    theme = str(bp_in.get("theme") or "modern_light").strip()
    if theme not in COURSEWARE_THEMES:
        raise KBError("INVALID_INPUT", f"无效的课件主题 theme: {theme!r}（可选: {sorted(COURSEWARE_THEMES)}）")

    delivery_pref = str(bp_in.get("delivery_preference") or "both").strip()
    if delivery_pref not in ("offline", "cdn", "both"):
        raise KBError("INVALID_INPUT", f"无效的 delivery_preference: {delivery_pref!r}")

    sec_sum = 0
    seen_sids: set[str] = set()
    clean_secs: list[dict[str, Any]] = []
    for s in sections:
        if not isinstance(s, dict):
            raise KBError("INVALID_INPUT", "sections 元素必须是对象")
        sid = str(s.get("section_id") or "").strip()
        stitle = str(s.get("title") or "").strip()
        srole = str(s.get("role") or "courseware_module").strip()
        sb = int(s.get("budget") or 0)
        if not sid or not stitle or sb <= 0 or sid in seen_sids:
            raise KBError("INVALID_INPUT", f"section {sid!r} 缺少唯一 section_id、title 或正整数 budget")
        if srole != "courseware_module":
            raise KBError("INVALID_INPUT", "互动课件蓝图每段的 role 必须固定为 'courseware_module'")
        seen_sids.add(sid)

        nids = [str(x) for x in (s.get("node_ids") or [])]
        for nid in nids:
            node = node_idx.get(nid)
            if node is None or not node.get("included", True):
                raise KBError("NODE_NOT_INCLUDED", f"蓝图段 {sid} 引用的节点 {nid!r} 不存在或未纳入范围")
        sec_sum += sb
        sec_out: dict[str, Any] = {
            "section_id": sid,
            "title": stitle,
            "role": "courseware_module",
            "node_ids": nids,
            "budget": sb,
        }
        for opt_k in ("atom_ids", "asset_ids", "note"):
            if s.get(opt_k) is not None:
                sec_out[opt_k] = s[opt_k]
        clean_secs.append(sec_out)

    if sec_sum != total_b:
        raise KBError("INVALID_INPUT", f"蓝图各模块页数预算之和 ({sec_sum}) 必须等于 budget.total ({total_b})")

    linked_exam = bp_in.get("linked_exam_artifact_id")
    if linked_exam:
        _check_linked_exam_verified(ws, str(linked_exam))

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "artifact_id": artifact_id,
        "kind": "courseware",
        "version": version,
        "audience": audience,
        "goal": goal,
        "theme": theme,
        "delivery_preference": delivery_pref,
        "budget": {"unit": "pages", "total": total_b},
        "sections": clean_secs,
    }
    if bp_in.get("tone"):
        out["tone"] = str(bp_in["tone"])
    if linked_exam:
        out["linked_exam_artifact_id"] = str(linked_exam)
    return out, []


def _validate_safe_https_url(url: str) -> bool:
    u = (url or "").strip()
    if not u.startswith("https://"):
        return False
    low = u.lower()
    if any(tok in low for tok in ("javascript:", "data:", "<script", "\"", "'", "\n", "\r")):
        return False
    return len(u) > len("https://a.b")


def is_courseware_exempt_from_own_refs(item: dict[str, Any]) -> bool:
    ptype = item.get("page_type")
    return ptype in COURSEWARE_STRUCTURAL_PAGES or ptype in COURSEWARE_QUIZ_PAGES


def lint_single_courseware_item(
    ws: Workspace,
    *,
    raw: dict[str, Any],
    blueprint: dict[str, Any] | None,
    node_index: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
    findings: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return (
            None,
            [{"item_id": "unknown", "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "课件页必须是对象"}],
            False,
        )

    item = copy.deepcopy(raw)
    iid = str(item.get("item_id") or "").strip() or ws.new_random_id("cw_", 6)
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
                "message": f"section_id {sec_id!r} 在课件蓝图中不存在",
            }
        )

    ptype = str(item.get("page_type") or "").strip()
    title = str(item.get("title") or "").strip()
    if ptype not in COURSEWARE_PAGE_TYPES or not title:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"无效的课件 page_type {ptype!r} 或缺少页面标题 title",
            }
        )
        return None, findings, False

    anim = str(item.get("animation") or ("step_click" if ptype in ("reveal_bullets", "stepper_process", "two_column") else "fade")).strip()
    if anim not in COURSEWARE_ANIMATIONS:
        findings.append(
            {
                "item_id": iid,
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": f"无效的动画效果 animation: {anim!r}",
            }
        )
    item["animation"] = anim
    item["speaker_notes"] = str(item.get("speaker_notes") if item.get("speaker_notes") is not None else "")

    structural = ptype in COURSEWARE_STRUCTURAL_PAGES
    is_quiz = ptype in COURSEWARE_QUIZ_PAGES

    nids = [str(x) for x in (item.get("node_ids") or [])]
    if not (structural or is_quiz) and not nids:
        findings.append(
            {
                "item_id": iid,
                "code": "NODE_NOT_INCLUDED",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "承载知识内容的课件页 node_ids 不能为空",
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
    # Visual image assets (`asset_ids`)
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
                    "message": f"引用的视觉图表资产 {aid!r} 不存在或已被排除",
                }
            )
        elif am.get("kind") in ("video", "audio"):
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"音视频资产 {aid!r} 请通过 media_asset_id 或 audio_asset_id 绑定，而非视觉图片 asset_ids",
                }
            )

    # Optional per-page narration audio asset (`audio_asset_id`)
    narration_aid = str(item.get("audio_asset_id") or "").strip()
    if narration_aid:
        nam = all_assets.get(narration_aid)
        if nam is None or nam.get("excluded_by_user"):
            findings.append(
                {
                    "item_id": iid,
                    "code": "ASSET_EXCLUDED",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"配音音频资产 {narration_aid!r} 不存在或已被排除",
                }
            )
        elif nam.get("kind") != "audio":
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"audio_asset_id {narration_aid!r} 必须是音频类型资产 (kind='audio')",
                }
            )

    # Provenance checks
    refs = item.get("source_refs") or []
    if structural and not refs:
        probe_txt = " ".join(str(item.get(k) or "") for k in ("title", "subtitle", "speaker_notes")) + " " + " ".join(
            str(x) for x in (item.get("bullets") or [])
        )
        if _UNGROUNDED_DATA_RE.search(probe_txt):
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "无溯源纯结构性课件页（封面/目录/章节页/结束页）不得包含统计数据或数值结论",
                }
            )
    elif is_quiz and not refs:
        # Quiz checkpoint inherits verified provenance from linked_exam_artifact_id
        pass
    else:
        findings.extend(validate_source_refs(ws, refs, require_quotes=True, item_id=iid))

    # Page-type specific structural checks
    if ptype == "reveal_bullets":
        if not (isinstance(item.get("bullets"), list) and len(item["bullets"]) > 0):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "reveal_bullets 页面必须提供非空 bullets 数组"})
    elif ptype == "two_column":
        if not (isinstance(item.get("columns"), list) and len(item["columns"]) == 2):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "two_column 页面必须包含恰好 2 栏 columns"})
    elif ptype == "stepper_process":
        steps = item.get("steps")
        if not (isinstance(steps, list) and len(steps) >= 2):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "stepper_process 页面必须提供至少 2 个步骤的 steps 数组"})
    elif ptype == "interactive_tabs":
        tabs = item.get("tabs")
        if not (
            isinstance(tabs, list)
            and len(tabs) >= 2
            and all(isinstance(t, dict) and str(t.get("label") or "").strip() and str(t.get("content") or "").strip() for t in tabs)
        ):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "interactive_tabs 页面必须提供至少 2 个含非空 label 与 content 的选项卡"})
    elif ptype == "figure_spotlight":
        if not aids:
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "figure_spotlight 页面必须绑定至少 1 个视觉图表 asset_id"})
    elif ptype == "table":
        tbl = item.get("table")
        if not isinstance(tbl, dict) or not tbl.get("headers") or not tbl.get("rows"):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "table 页面必须提供非空 headers 与 rows"})
    elif ptype == "quote":
        if not str(item.get("quote") or "").strip():
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "quote 页面必须提供非空 quote 字段"})
    elif ptype in ("video_lesson", "audio_story"):
        expected_mkind = "video" if ptype == "video_lesson" else "audio"
        maid = str(item.get("media_asset_id") or "").strip()
        ext_url = str(item.get("external_media_url") or "").strip()
        if not maid and not ext_url:
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"{ptype} 页面必须提供本地 media_asset_id 或受控 https:// external_media_url",
                }
            )
        if maid:
            mam = all_assets.get(maid)
            if mam is None or mam.get("excluded_by_user"):
                findings.append({"item_id": iid, "code": "ASSET_EXCLUDED", "severity": "hard_error", "auto_fixed": False, "message": f"媒体资产 {maid!r} 不存在或已被排除"})
            elif mam.get("kind") != expected_mkind:
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": f"{ptype} 的 media_asset_id 必须为 {expected_mkind!r} 资产，实际为 {mam.get('kind')!r}"})
        if ext_url and not _validate_safe_https_url(ext_url):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "external_media_url 仅允许合法的 https:// 地址，严禁 javascript:/data:/http:"})
        s_sec = item.get("start_sec")
        e_sec = item.get("end_sec")
        if s_sec is not None and (not isinstance(s_sec, (int, float)) or s_sec < 0):
            findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "start_sec 必须为 >= 0 的秒数"})
        if e_sec is not None:
            if not isinstance(e_sec, (int, float)) or e_sec <= 0 or (isinstance(s_sec, (int, float)) and e_sec <= s_sec):
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "end_sec 必须大于 start_sec 且 > 0"})
    elif ptype == "quiz_checkpoint":
        qids = [str(x) for x in (item.get("quiz_item_ids") or []) if str(x).strip()]
        linked_exam = (blueprint or {}).get("linked_exam_artifact_id")
        if not qids or not linked_exam:
            findings.append(
                {
                    "item_id": iid,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "quiz_checkpoint 互动练习页必须提供非空 quiz_item_ids，且蓝图须配置已 VERIFIED 的 linked_exam_artifact_id",
                }
            )
        else:
            try:
                exam_map = _check_linked_exam_verified(ws, str(linked_exam))
                for qid in qids:
                    if qid not in exam_map:
                        findings.append(
                            {
                                "item_id": iid,
                                "code": "STRUCTURE_INVALID",
                                "severity": "hard_error",
                                "auto_fixed": False,
                                "message": f"互动练习题 {qid!r} 在题库 {linked_exam} 中不存在",
                            }
                        )
            except KBError as e:
                findings.append({"item_id": iid, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": e.message})
        item["quiz_item_ids"] = qids

    # Density warnings
    max_t = int(limits["slide_max_title_chars"])
    max_b = int(limits["slide_max_bullets"])
    if len(title) > max_t:
        findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"课件页标题 {len(title)} 字超过上限 {max_t} 字"})
    for seq_field in ("bullets", "steps", "tabs"):
        seq_val = item.get(seq_field)
        if isinstance(seq_val, list) and len(seq_val) > max_b:
            findings.append({"item_id": iid, "code": "DENSITY_EXCEEDED", "severity": "warning", "auto_fixed": False, "message": f"单页 {seq_field} 条目数 ({len(seq_val)}) 超过上限 {max_b}，建议拆页保持动态展示清晰度"})
            break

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


def check_courseware_whole_draft(
    ws: Workspace,
    items: list[dict[str, Any]],
    blueprint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    limits = load_narrative_limits(ws)
    anchor_id = items[0]["item_id"] if items else "draft"
    if not items:
        findings.append({"item_id": anchor_id, "code": "STRUCTURE_INVALID", "severity": "hard_error", "auto_fixed": False, "message": "互动课件草稿不能为空"})
        return findings

    for it in items:
        if it.get("lint_status") == "flagged":
            it["lint_status"] = "passed"
        _, item_fs, _ = lint_single_courseware_item(
            ws,
            raw=it,
            blueprint=blueprint,
            node_index={nid: {"included": True} for nid in (it.get("node_ids") or [])},
        )
        for f in item_fs:
            if f["severity"] == "warning":
                it["lint_status"] = "flagged"
                findings.append(f)

    if items[0].get("page_type") != "cover":
        findings.append(
            {
                "item_id": items[0]["item_id"],
                "code": "STRUCTURE_INVALID",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "互动课件第 1 页的 page_type 必须为 'cover'",
            }
        )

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
                        "message": f"蓝图模块 {sid!r} ({sec['title']}) 下没有任何课件页",
                    }
                )
                continue
            target_b = float(sec["budget"])
            actual_b = float(len(s_items))
            if target_b > 0 and abs(actual_b - target_b) / target_b > tol:
                findings.append(
                    {
                        "item_id": s_items[0]["item_id"],
                        "code": "TIME_BUDGET_MISMATCH",
                        "severity": "warning",
                        "auto_fixed": False,
                        "message": f"蓝图模块 {sid!r} 实际页数 ({int(actual_b)}) 与目标页数 ({int(target_b)}) 偏差超过 {int(tol * 100)}%",
                    }
                )
    return findings


# ==============================================================================
# TTS Synthesis Binder (`kb_synthesize_speech`)
# ==============================================================================
def synthesize_courseware_speech(
    ws: Workspace,
    params: dict[str, Any],
    *,
    slot_router=None,
) -> dict[str, Any]:
    artifact_id = str(params.get("artifact_id") or "").strip()
    if not artifact_id:
        raise KBError("INVALID_INPUT", "artifact_id 不能为空")
    adir = ws.artifact_dir(artifact_id)
    meta = jsonio.read_json(adir / "artifact.json")
    draft = jsonio.read_json(adir / "draft.json")
    if not meta or not draft:
        raise KBError("NOT_FOUND", f"产物 {artifact_id!r} 或草稿不存在")
    if meta.get("kind") not in ("courseware", "slides", "video_script"):
        raise KBError("INVALID_INPUT", f"产物类型 {meta.get('kind')!r} 不支持批量语音合成")

    if slot_router is None:
        from knowledge_forge.slots import SlotRouter

        slot_router = SlotRouter(ws)

    req_ids = {str(x) for x in (params.get("item_ids") or []) if str(x).strip()}
    text_override = str(params.get("text_override") or "").strip()
    voice = str(params.get("voice") or "").strip() or None
    rate = float(params.get("rate") or 1.0)
    force = bool(params.get("force", False))

    if text_override and len(req_ids) != 1:
        raise KBError("INVALID_INPUT", "使用 text_override 时必须通过 item_ids 指定唯一目标条目")

    tts_dir = adir / "tts_media"
    tts_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = draft.get("items") or []
    synthesized: list[dict[str, Any]] = []

    for it in items:
        iid = it["item_id"]
        if req_ids and iid not in req_ids:
            continue
        if not req_ids and not force and (it.get("audio_asset_id") or it.get("tts_audio_rel_path")):
            continue
        spoken = text_override or str(it.get("speaker_notes") or it.get("narration") or "").strip()
        if not spoken:
            if req_ids:
                spoken = str(it.get("title") or "").strip()
            if not spoken:
                continue

        audio_bytes, ext = slot_router.synthesize_speech(spoken, voice_override=voice, rate=rate)
        digest8 = hashlib.sha256(audio_bytes).hexdigest()[:8]
        fname = f"tts_{iid}_{digest8}.{ext}"
        fpath = tts_dir / fname
        jsonio.atomic_write_bytes(fpath, audio_bytes)
        rel_p = ws.rel(fpath)
        it["tts_audio_rel_path"] = rel_p
        synthesized.append({"item_id": iid, "audio_rel_path": rel_p, "char_count": len(spoken)})

    if synthesized:
        with ws.lock:
            cur_draft = jsonio.read_json(adir / "draft.json") or draft
            by_id = {x["item_id"]: x for x in items}
            for x in cur_draft.get("items") or []:
                if x["item_id"] in by_id and by_id[x["item_id"]].get("tts_audio_rel_path"):
                    x["tts_audio_rel_path"] = by_id[x["item_id"]]["tts_audio_rel_path"]
            jsonio.write_json(adir / "draft.json", cur_draft)
            cur_meta = jsonio.read_json(adir / "artifact.json")
            if cur_meta:
                cur_meta["updated_at"] = now_iso()
                jsonio.write_json(adir / "artifact.json", cur_meta)

    return {
        "artifact_id": artifact_id,
        "synthesized_count": len(synthesized),
        "items": synthesized,
    }


# ==============================================================================
# Safe JSON Embedding & Dual-Mode HTML5 Courseware Compiler (`offline` & `cdn`)
# ==============================================================================
def _safe_json_for_html_script(payload: Any) -> str:
    """Serialize payload into JSON safe for `<script type='application/json'>` with zero XSS risk."""
    raw = json.dumps(payload, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    explicit = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
    }
    if ext in explicit:
        return explicit[ext]
    m, _ = mimetypes.guess_type(str(path))
    return m or "application/octet-stream"


def _resolve_media_uri(
    src_path: Path,
    *,
    mode: str,
    media_bundle_dir: Path,
    media_rel_prefix: str,
    inline_budget_state: dict[str, int],
    force_bundle: bool,
) -> tuple[str, bool]:
    """Return ``(uri_for_html, was_bundled_to_disk)``."""
    data = src_path.read_bytes()
    mime = _guess_mime(src_path)
    can_inline = (
        mode == "offline"
        and not force_bundle
        and len(data) <= INLINE_SINGLE_ASSET_MAX_BYTES
        and (inline_budget_state["used"] + len(data)) <= INLINE_TOTAL_MAX_BYTES
    )
    if can_inline:
        inline_budget_state["used"] += len(data)
        b64 = base64.b64encode(data).decode("ascii")
        return f"data:{mime};base64,{b64}", False

    media_bundle_dir.mkdir(parents=True, exist_ok=True)
    h8 = hashlib.sha256(data).hexdigest()[:10]
    out_name = f"{src_path.stem}_{h8}{src_path.suffix.lower()}"
    dest = media_bundle_dir / out_name
    if not dest.exists():
        shutil.copy2(src_path, dest)
    return f"{media_rel_prefix}/{out_name}", True


_COURSEWARE_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
__CSP_META__
<title>__PAGE_TITLE__</title>
__CDN_HEAD__
<style>
:root {
  --bg: #f8fafc; --surface: #ffffff; --surface-2: #f1f5f9; --text: #0f172a; --muted: #475569;
  --accent: #4f46e5; --accent-soft: #eef2ff; --border: #e2e8f0; --ok: #059669; --err: #dc2626;
}
[data-theme="academic_slate"] {
  --bg: #eef2f6; --surface: #ffffff; --surface-2: #e2e8f0; --text: #1e293b; --muted: #475569;
  --accent: #0f766e; --accent-soft: #ccfbf1; --border: #cbd5e1; --ok: #047857; --err: #b91c1c;
}
[data-theme="cyber_dark"] {
  --bg: #0b1120; --surface: #111827; --surface-2: #1f2937; --text: #f8fafc; --muted: #94a3b8;
  --accent: #38bdf8; --accent-soft: rgba(56,189,248,0.14); --border: #334155; --ok: #34d399; --err: #f87171;
}
* { box-sizing: border-box; }
body {
  margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; overflow: hidden;
}
.topbar {
  height: 54px; padding: 0 18px; background: var(--surface); border-bottom: 1px solid var(--border);
  display: flex; align-items: center; justify-content: space-between; gap: 12px; z-index: 20;
}
.brand { display: flex; align-items: center; gap: 10px; font-weight: 700; font-size: 15px; }
.badge {
  font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px;
  background: var(--accent-soft); color: var(--accent);
}
.controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
button {
  background: var(--surface-2); color: var(--text); border: 1px solid var(--border); border-radius: 8px;
  padding: 6px 11px; font-size: 12.5px; font-weight: 600; cursor: pointer; transition: all 0.16s ease;
}
button:hover { border-color: var(--accent); color: var(--accent); }
button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
button.primary:hover { opacity: 0.92; color: #fff; }
.workspace { flex: 1; display: flex; overflow: hidden; position: relative; }
.sidebar {
  width: 250px; background: var(--surface); border-right: 1px solid var(--border);
  overflow-y: auto; padding: 14px 10px; transition: margin-left 0.25s ease;
}
.sidebar.hidden { margin-left: -250px; }
.sec-label { font-size: 11px; font-weight: 700; color: var(--muted); margin: 10px 6px 4px; text-transform: uppercase; }
.nav-item {
  padding: 8px 10px; border-radius: 8px; font-size: 13px; cursor: pointer; margin-bottom: 3px;
  display: flex; align-items: center; gap: 8px; color: var(--text);
}
.nav-item:hover { background: var(--surface-2); }
.nav-item.active { background: var(--accent-soft); color: var(--accent); font-weight: 700; }
.stage-wrap { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 22px 28px; overflow-y: auto; }
.slide-card {
  width: min(1060px, 100%); min-height: min(620px, calc(100vh - 165px)); background: var(--surface);
  border: 1px solid var(--border); border-radius: 20px; padding: 38px 46px;
  box-shadow: 0 16px 40px -14px rgba(15,23,42,0.12); display: flex; flex-direction: column; justify-content: space-between;
  animation: slideEnter 0.34s cubic-bezier(0.22, 1, 0.36, 1); position: relative;
}
@keyframes slideEnter { from { opacity: 0; transform: translateY(14px) scale(0.99); } to { opacity: 1; transform: translateY(0) scale(1); } }
.slide-card.cover-layout, .slide-card.section-layout, .slide-card.closing-layout {
  justify-content: center; text-align: center; background: linear-gradient(135deg, var(--surface) 0%, var(--accent-soft) 100%);
}
.slide-title { font-size: 30px; font-weight: 800; margin: 0 0 18px; line-height: 1.3; letter-spacing: -0.01em; }
.cover-layout .slide-title { font-size: 40px; }
.slide-sub { font-size: 17px; color: var(--muted); margin: 0 0 20px; }
.frag { opacity: 1; transform: translateY(0); transition: opacity 0.32s ease, transform 0.32s ease; }
.frag.frag-hidden { opacity: 0.08; transform: translateY(10px); filter: blur(1.5px); pointer-events: none; }
.bullet-list { list-style: none; padding: 0; margin: 8px 0; display: flex; flex-direction: column; gap: 14px; }
.bullet-item {
  font-size: 19px; line-height: 1.55; padding: 12px 16px; border-radius: 12px;
  background: var(--surface-2); border-left: 4px solid var(--accent);
}
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 22px; align-items: start; }
.col-card { background: var(--surface-2); border: 1px solid var(--border); border-radius: 14px; padding: 18px 20px; }
.col-card h3 { margin: 0 0 12px; color: var(--accent); font-size: 19px; }
.stepper-nav { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
.step-pill { padding: 8px 14px; border-radius: 999px; font-weight: 700; font-size: 13.5px; }
.step-pill.active { background: var(--accent); color: #fff; border-color: var(--accent); }
.step-panel { background: var(--surface-2); border-radius: 14px; padding: 22px; font-size: 18px; line-height: 1.6; border: 1px solid var(--border); }
.tabs-bar { display: flex; gap: 8px; border-bottom: 2px solid var(--border); padding-bottom: 10px; margin-bottom: 16px; flex-wrap: wrap; }
.tab-btn.active { background: var(--accent); color: #fff; border-color: var(--accent); }
.fig-img { max-width: 100%; max-height: 370px; border-radius: 12px; border: 1px solid var(--border); object-fit: contain; cursor: zoom-in; background: #fff; }
.media-box { background: var(--surface-2); border-radius: 14px; padding: 16px; border: 1px solid var(--border); text-align: center; }
video.cw-video { width: 100%; max-height: 360px; border-radius: 10px; background: #000; }
audio.cw-audio { width: 100%; margin-top: 8px; }
table.cw-table { width: 100%; border-collapse: collapse; font-size: 16px; }
table.cw-table th, table.cw-table td { border: 1px solid var(--border); padding: 10px 14px; text-align: left; }
table.cw-table th { background: var(--accent-soft); color: var(--accent); }
blockquote.cw-quote { font-size: 23px; font-weight: 600; line-height: 1.6; padding: 24px 28px; border-left: 6px solid var(--accent); background: var(--surface-2); border-radius: 12px; margin: 16px 0; }
.quiz-box { display: flex; flex-direction: column; gap: 16px; }
.quiz-card { background: var(--surface-2); border: 1px solid var(--border); border-radius: 14px; padding: 18px 20px; }
.quiz-stem { font-size: 18px; font-weight: 700; margin-bottom: 12px; }
.opt-list { display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; }
.opt-btn { text-align: left; font-size: 15.5px; padding: 10px 14px; border-radius: 10px; background: var(--surface); }
.opt-btn.selected { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.quiz-input { width: 100%; padding: 10px 12px; font-size: 16px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface); color: var(--text); margin-bottom: 10px; }
.quiz-feedback { margin-top: 10px; padding: 12px 14px; border-radius: 10px; font-size: 14.5px; line-height: 1.55; }
.quiz-feedback.ok { background: rgba(5,150,105,0.12); border: 1px solid var(--ok); }
.quiz-feedback.err { background: rgba(220,38,38,0.12); border: 1px solid var(--err); }
.bottombar {
  background: var(--surface); border-top: 1px solid var(--border); padding: 8px 18px;
  display: flex; align-items: center; justify-content: space-between; gap: 14px; z-index: 20;
}
.progress-track { height: 4px; background: var(--border); width: 100%; }
.progress-fill { height: 100%; background: var(--accent); transition: width 0.25s ease; }
.drawer {
  position: fixed; right: 20px; bottom: 68px; width: min(520px, 92vw); max-height: 62vh; overflow-y: auto;
  background: var(--surface); border: 1px solid var(--border); border-radius: 16px; padding: 18px 20px;
  box-shadow: 0 20px 45px rgba(0,0,0,0.22); z-index: 50;
}
.drawer.hidden, .modal.hidden { display: none; }
.modal {
  position: fixed; inset: 0; background: rgba(15,23,42,0.72); display: flex; align-items: center;
  justify-content: center; z-index: 80; padding: 24px;
}
.modal-inner { background: var(--surface); border-radius: 16px; padding: 24px; max-width: 960px; width: 100%; max-height: 86vh; overflow-y: auto; }
.overview-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px; margin-top: 14px; }
.ov-card { padding: 12px; border-radius: 10px; border: 1px solid var(--border); background: var(--surface-2); cursor: pointer; }
.ov-card.active { border-color: var(--accent); background: var(--accent-soft); }
@media (max-width: 820px) { .grid-2 { grid-template-columns: 1fr; } .sidebar { position: absolute; height: 100%; z-index: 30; } .slide-card { padding: 22px; } }
</style>
</head>
<body data-theme="__INITIAL_THEME__">
<header class="topbar">
  <div class="brand">
    <button id="btn-sidebar" title="切换章节目录">☰ 目录</button>
    <span id="course-title"></span>
    <span class="badge" id="mode-badge"></span>
    <span class="badge" id="quiz-score-badge" style="display:none"></span>
  </div>
  <div class="controls">
    <button id="btn-audio">🔊 朗读本页</button>
    <button id="btn-autoplay">▶ 自动微课连播</button>
    <button id="btn-notes" title="快捷键 S">📝 提词窗 (S)</button>
    <button id="btn-prov" title="快捷键 P">📖 原书溯源 (P)</button>
    <button id="btn-overview" title="快捷键 O">⊞ 总览 (O)</button>
    <button id="btn-theme" title="快捷键 T">🌓 主题</button>
    <button id="btn-full" title="快捷键 F">⛶ 全屏</button>
  </div>
</header>
<div class="progress-track"><div class="progress-fill" id="progress-fill"></div></div>

<div class="workspace">
  <aside class="sidebar" id="sidebar"></aside>
  <main class="stage-wrap">
    <section class="slide-card" id="slide-stage"></section>
  </main>
</div>

<footer class="bottombar">
  <div style="display:flex;align-items:center;gap:10px;">
    <button id="btn-prev">← 上一步</button>
    <span id="page-counter" style="font-size:13px;font-weight:700;min-width:95px;text-align:center;"></span>
    <button class="primary" id="btn-next">下一步 →</button>
  </div>
  <div id="audio-status" style="font-size:12.5px;color:var(--muted);"></div>
  <audio id="narration-player" style="height:30px;max-width:260px;display:none;" controls></audio>
</footer>

<div class="drawer hidden" id="notes-drawer">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
    <strong>📝 演讲者提词与授课时钟 (<span id="timer-label">00:00</span>)</strong>
    <button id="close-notes">关闭</button>
  </div>
  <div id="notes-content" style="font-size:15px;line-height:1.65;white-space:pre-wrap;"></div>
</div>

<div class="drawer hidden" id="prov-drawer">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
    <strong>📖 本页原书逐字溯源凭据</strong>
    <button id="close-prov">关闭</button>
  </div>
  <div id="prov-content" style="font-size:13.5px;line-height:1.6;"></div>
</div>

<div class="modal hidden" id="overview-modal">
  <div class="modal-inner">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <strong>课件全局分镜总览</strong>
      <button id="close-overview">关闭</button>
    </div>
    <div class="overview-grid" id="overview-grid"></div>
  </div>
</div>

<div class="modal hidden" id="lightbox-modal">
  <div class="modal-inner" style="text-align:center;">
    <img id="lightbox-img" style="max-width:100%;max-height:76vh;border-radius:10px;" alt="放大视图">
    <div style="margin-top:12px;"><button id="close-lightbox">关闭大图</button></div>
  </div>
</div>

<script id="kf-courseware-data" type="application/json">__COURSEWARE_JSON__</script>
<script>
(function() {
  const DATA = JSON.parse(document.getElementById('kf-courseware-data').textContent);
  const THEMES = ['modern_light', 'academic_slate', 'cyber_dark'];
  let curIdx = 0;
  let curFrag = 0;
  let maxFrag = 0;
  let autoPlay = false;
  let activeStepIdx = 0;
  let activeTabIdx = 0;
  const quizState = {}; // qid -> { userAns, submitted, isCorrect }
  const tStart = Date.now();

  document.getElementById('course-title').textContent = DATA.project_title;
  document.getElementById('mode-badge').textContent = DATA.delivery_mode === 'offline' ? '纯离线包' : '轻量在线版';

  setInterval(() => {
    const sec = Math.floor((Date.now() - tStart) / 1000);
    const mm = String(Math.floor(sec / 60)).padStart(2, '0');
    const ss = String(sec % 60).padStart(2, '0');
    document.getElementById('timer-label').textContent = mm + ':' + ss;
  }, 1000);

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null) continue;
        if (k === 'className') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, String(v));
      }
    }
    if (Array.isArray(children)) {
      for (const c of children) {
        if (typeof c === 'string') node.appendChild(document.createTextNode(c));
        else if (c) node.appendChild(c);
      }
    }
    return node;
  }

  function normFillText(s) {
    return String(s || '').normalize('NFKC').trim().toLowerCase().replace(/[\\s\\u3000]+/g, ' ');
  }
  function gradeQuestion(q, rawAns) {
    const u = String(rawAns || '').trim();
    if (!u) return false;
    if (q.type === 'single_choice' || q.type === 'multiple_choice') {
      const letters = Array.from(new Set(u.toUpperCase().replace(/[^A-H]/g, '').split(''))).sort().join('');
      return letters.length > 0 && letters === q.answer;
    }
    if (q.type === 'true_false') {
      const tSet = new Set(['true', 't', '1', 'yes', 'y', '对', '正确', '是', '√']);
      const fSet = new Set(['false', 'f', '0', 'no', 'n', '错', '错误', '否', '×']);
      const low = u.toLowerCase();
      if (q.answer === 'True') return tSet.has(low);
      return fSet.has(low);
    }
    if (q.type === 'fill_blank') {
      const parts = String(q.answer || '').split('/').map(normFillText).filter(Boolean);
      return parts.includes(normFillText(u));
    }
    return null;
  }

  function updateScoreBadge() {
    const keys = Object.keys(quizState).filter(k => quizState[k].submitted && quizState[k].isCorrect !== null);
    const badge = document.getElementById('quiz-score-badge');
    if (!keys.length) { badge.style.display = 'none'; return; }
    const okCnt = keys.filter(k => quizState[k].isCorrect).length;
    badge.style.display = 'inline-block';
    badge.textContent = '互动答题 ' + okCnt + '/' + keys.length + ' 正确';
  }

  function renderSidebar() {
    const sb = document.getElementById('sidebar');
    sb.textContent = '';
    const secMap = {};
    for (const s of (DATA.sections || [])) secMap[s.section_id] = s.title;
    let lastSec = null;
    DATA.pages.forEach((p, idx) => {
      if (p.section_id !== lastSec) {
        lastSec = p.section_id;
        sb.appendChild(el('div', { className: 'sec-label', text: secMap[lastSec] || lastSec }));
      }
      const iconMap = {
        cover: '🎯', agenda: '📋', section: '🔖', closing: '🏁',
        video_lesson: '🎬', audio_story: '🎧', quiz_checkpoint: '✍️',
        stepper_process: '⚡', interactive_tabs: '🗂️', figure_spotlight: '🖼️'
      };
      const ic = iconMap[p.page_type] || '📄';
      sb.appendChild(el('div', {
        className: 'nav-item' + (idx === curIdx ? ' active' : ''),
        text: ic + ' ' + (idx + 1) + '. ' + p.title,
        onClick: () => goToSlide(idx, false)
      }));
    });
  }

  function countFragments(page) {
    if (page.animation !== 'step_click') return 0;
    if (page.page_type === 'reveal_bullets') return Math.max(0, (page.bullets || []).length - 1);
    if (page.page_type === 'two_column') return 1;
    if (page.page_type === 'stepper_process') return Math.max(0, (page.steps || []).length - 1);
    return 0;
  }

  function applyFragmentVisibility() {
    const stage = document.getElementById('slide-stage');
    stage.querySelectorAll('[data-frag]').forEach(node => {
      const fIdx = parseInt(node.getAttribute('data-frag') || '0', 10);
      if (fIdx <= curFrag) node.classList.remove('frag-hidden');
      else node.classList.add('frag-hidden');
    });
    const p = DATA.pages[curIdx];
    if (p.page_type === 'stepper_process' && p.animation === 'step_click') {
      activeStepIdx = Math.min(curFrag, (p.steps || []).length - 1);
      renderStepperBody(p);
    }
    updateCounter();
  }

  function updateCounter() {
    const fragHint = maxFrag > 0 ? ' · 动画 ' + (curFrag + 1) + '/' + (maxFrag + 1) : '';
    document.getElementById('page-counter').textContent = (curIdx + 1) + ' / ' + DATA.pages.length + fragHint;
    const pct = ((curIdx + 1) / Math.max(1, DATA.pages.length)) * 100;
    document.getElementById('progress-fill').style.width = pct.toFixed(1) + '%';
  }

  let stepperMount = null;
  function renderStepperBody(p) {
    if (!stepperMount) return;
    stepperMount.textContent = '';
    const steps = p.steps || [];
    const nav = el('div', { className: 'stepper-nav' });
    steps.forEach((st, idx) => {
      const lbl = typeof st === 'string' ? ('步骤 ' + (idx + 1)) : ((idx + 1) + '. ' + (st.title || '步骤'));
      nav.appendChild(el('button', {
        className: 'step-pill' + (idx === activeStepIdx ? ' active' : ''),
        text: lbl,
        onClick: () => { activeStepIdx = idx; curFrag = Math.max(curFrag, idx); renderStepperBody(p); updateCounter(); }
      }));
    });
    const curSt = steps[activeStepIdx] || '';
    const detail = typeof curSt === 'string' ? curSt : ((curSt.title ? '【' + curSt.title + '】 ' : '') + (curSt.detail || ''));
    stepperMount.appendChild(nav);
    stepperMount.appendChild(el('div', { className: 'step-panel', text: detail }));
  }

  function renderQuizCard(q) {
    const st = quizState[q.item_id] || { userAns: q.type === 'multiple_choice' ? [] : '', submitted: false, isCorrect: null };
    quizState[q.item_id] = st;
    const card = el('div', { className: 'quiz-card' });
    const typeMap = { single_choice: '单选题', multiple_choice: '多选题', true_false: '判断题', fill_blank: '填空题', short_answer: '简答题' };
    card.appendChild(el('div', { className: 'quiz-stem', text: '【' + (typeMap[q.type] || q.type) + '】 ' + q.stem }));

    if (q.type === 'single_choice' || q.type === 'multiple_choice') {
      const list = el('div', { className: 'opt-list' });
      (q.options || []).forEach(opt => {
        const isSel = q.type === 'multiple_choice' ? st.userAns.includes(opt.key) : st.userAns === opt.key;
        list.appendChild(el('button', {
          className: 'opt-btn' + (isSel ? ' selected' : ''),
          text: opt.key + '. ' + opt.text,
          onClick: () => {
            if (st.submitted) return;
            if (q.type === 'multiple_choice') {
              const arr = new Set(st.userAns);
              if (arr.has(opt.key)) arr.delete(opt.key); else arr.add(opt.key);
              st.userAns = Array.from(arr).sort();
            } else {
              st.userAns = opt.key;
            }
            renderCurrentSlide(true);
          }
        }));
      });
      card.appendChild(list);
    } else if (q.type === 'true_false') {
      const row = el('div', { style: 'display:flex;gap:10px;margin-bottom:12px;' });
      [['True', '√ 正确'], ['False', '× 错误']].forEach(([val, label]) => {
        row.appendChild(el('button', {
          className: 'opt-btn' + (st.userAns === val ? ' selected' : ''),
          text: label,
          onClick: () => { if (!st.submitted) { st.userAns = val; renderCurrentSlide(true); } }
        }));
      });
      card.appendChild(row);
    } else {
      const inp = el('input', {
        className: 'quiz-input',
        type: 'text',
        placeholder: q.type === 'fill_blank' ? '输入填空答案…' : '输入你的简答思路后点击核对参考答案…',
        value: st.userAns
      });
      inp.addEventListener('input', e => { st.userAns = e.target.value; });
      card.appendChild(inp);
    }

    const actRow = el('div', { style: 'display:flex;gap:8px;align-items:center;' });
    if (!st.submitted) {
      actRow.appendChild(el('button', {
        className: 'primary',
        text: q.type === 'short_answer' ? '查看参考答案并自评' : '提交判分',
        onClick: () => {
          const raw = Array.isArray(st.userAns) ? st.userAns.join('') : st.userAns;
          if (!String(raw || '').trim() && q.type !== 'short_answer') return;
          st.submitted = true;
          st.isCorrect = gradeQuestion(q, raw);
          updateScoreBadge();
          renderCurrentSlide(true);
        }
      }));
    } else {
      actRow.appendChild(el('button', {
        text: '↺ 重做本题',
        onClick: () => {
          quizState[q.item_id] = { userAns: q.type === 'multiple_choice' ? [] : '', submitted: false, isCorrect: null };
          updateScoreBadge();
          renderCurrentSlide(true);
        }
      }));
      if (q.type === 'short_answer' && st.isCorrect === null) {
        actRow.appendChild(el('button', { className: 'primary', text: '✓ 我答对了', onClick: () => { st.isCorrect = true; updateScoreBadge(); renderCurrentSlide(true); } }));
        actRow.appendChild(el('button', { text: '✗ 需再复习', onClick: () => { st.isCorrect = false; updateScoreBadge(); renderCurrentSlide(true); } }));
      }
    }
    card.appendChild(actRow);

    if (st.submitted) {
      const statusTxt = st.isCorrect === true ? '✓ 回答正确！' : (st.isCorrect === false ? '✗ 回答有误' : '参考答案对照：');
      const fb = el('div', { className: 'quiz-feedback ' + (st.isCorrect === false ? 'err' : 'ok') }, [
        el('div', { style: 'font-weight:700;margin-bottom:4px;', text: statusTxt + ' 标准答案：' + q.display_answer }),
        q.explanation ? el('div', { text: '解析：' + q.explanation }) : null
      ]);
      card.appendChild(fb);
    }
    return card;
  }

  function renderVisualBox(images) {
    if (!images || !images.length) return null;
    const box = el('div', { style: 'display:flex;flex-direction:column;gap:10px;align-items:center;' });
    images.forEach(src => {
      box.appendChild(el('img', {
        className: 'fig-img',
        src: src,
        alt: '课件配图',
        onClick: () => {
          document.getElementById('lightbox-img').src = src;
          document.getElementById('lightbox-modal').classList.remove('hidden');
        }
      }));
    });
    return box;
  }

  function renderCurrentSlide(preserveState) {
    const p = DATA.pages[curIdx];
    const stage = document.getElementById('slide-stage');
    stage.textContent = '';
    stage.className = 'slide-card' + (['cover', 'section', 'closing'].includes(p.page_type) ? (' ' + p.page_type + '-layout') : '');
    if (!preserveState) {
      activeStepIdx = 0;
      activeTabIdx = 0;
    }
    stepperMount = null;

    const topWrap = el('div');
    if (DATA.copyright_notice && curIdx === 0) {
      topWrap.appendChild(el('div', { className: 'badge', style: 'margin-bottom:12px;display:inline-block;', text: DATA.copyright_notice }));
    }
    topWrap.appendChild(el('h1', { className: 'slide-title', text: p.title }));
    if (p.subtitle) topWrap.appendChild(el('p', { className: 'slide-sub', text: p.subtitle }));

    const body = el('div', { style: 'flex:1;' });

    if (p.page_type === 'cover' || p.page_type === 'section' || p.page_type === 'closing') {
      if ((p.bullets || []).length) {
        const ul = el('div', { style: 'display:flex;flex-direction:column;gap:8px;align-items:center;margin:14px 0;' });
        p.bullets.forEach(b => ul.appendChild(el('div', { style: 'font-size:18px;color:var(--muted);', text: b })));
        body.appendChild(ul);
      }
      if (p.page_type === 'cover') {
        body.appendChild(el('div', { style: 'margin-top:20px;' }, [
          el('button', { className: 'primary', style: 'padding:10px 24px;font-size:16px;', text: '开始互动学习 →', onClick: () => nextStep() })
        ]));
      }
    } else if (p.page_type === 'agenda') {
      const grid = el('div', { className: 'grid-2' });
      (DATA.sections || []).forEach((sec, sIdx) => {
        const firstIdx = DATA.pages.findIndex(pg => pg.section_id === sec.section_id);
        grid.appendChild(el('div', {
          className: 'col-card',
          style: 'cursor:pointer;',
          onClick: () => { if (firstIdx >= 0) goToSlide(firstIdx, false); }
        }, [
          el('h3', { text: '模块 ' + (sIdx + 1) + '：' + sec.title }),
          el('div', { style: 'color:var(--muted);font-size:14px;', text: '点击直达本模块（共 ' + sec.budget + ' 页）' })
        ]));
      });
      body.appendChild(grid);
    } else if (p.page_type === 'reveal_bullets') {
      const ul = el('ul', { className: 'bullet-list' });
      (p.bullets || []).forEach((b, bIdx) => {
        const attrs = { className: 'bullet-item frag', text: b };
        if (p.animation === 'step_click') attrs['data-frag'] = String(bIdx);
        ul.appendChild(el('li', attrs));
      });
      if ((p.images || []).length) {
        body.appendChild(el('div', { className: 'grid-2' }, [ul, renderVisualBox(p.images)]));
      } else {
        body.appendChild(ul);
      }
    } else if (p.page_type === 'two_column') {
      const grid = el('div', { className: 'grid-2' });
      (p.columns || []).slice(0, 2).forEach((col, cIdx) => {
        const cardAttrs = { className: 'col-card frag' };
        if (p.animation === 'step_click') cardAttrs['data-frag'] = String(cIdx);
        const ul = el('ul', { className: 'bullet-list' });
        (col.bullets || []).forEach(b => ul.appendChild(el('li', { className: 'bullet-item', style: 'font-size:16.5px;padding:9px 12px;', text: b })));
        grid.appendChild(el('div', cardAttrs, [col.heading ? el('h3', { text: col.heading }) : null, ul]));
      });
      body.appendChild(grid);
    } else if (p.page_type === 'stepper_process') {
      stepperMount = el('div');
      body.appendChild(stepperMount);
      renderStepperBody(p);
    } else if (p.page_type === 'interactive_tabs') {
      const tabs = p.tabs || [];
      const bar = el('div', { className: 'tabs-bar' });
      tabs.forEach((t, tIdx) => {
        bar.appendChild(el('button', {
          className: 'tab-btn' + (tIdx === activeTabIdx ? ' active' : ''),
          text: t.label,
          onClick: () => { activeTabIdx = tIdx; renderCurrentSlide(true); }
        }));
      });
      const curTab = tabs[activeTabIdx] || { content: '' };
      body.appendChild(bar);
      body.appendChild(el('div', { className: 'step-panel', text: curTab.content }));
    } else if (p.page_type === 'figure_spotlight') {
      const vis = renderVisualBox(p.images);
      if ((p.bullets || []).length) {
        const ul = el('ul', { className: 'bullet-list' });
        p.bullets.forEach(b => ul.appendChild(el('li', { className: 'bullet-item', text: b })));
        body.appendChild(el('div', { className: 'grid-2' }, [vis, ul]));
      } else if (vis) {
        body.appendChild(vis);
      } else {
        body.appendChild(el('div', { className: 'step-panel', text: '（当前图表按版权策略已省略原图）' }));
      }
    } else if (p.page_type === 'table' && p.table) {
      const tbl = el('table', { className: 'cw-table' });
      const thead = el('thead');
      const trH = el('tr');
      (p.table.headers || []).forEach(h => trH.appendChild(el('th', { text: String(h) })));
      thead.appendChild(trH);
      tbl.appendChild(thead);
      const tbody = el('tbody');
      (p.table.rows || []).forEach(r => {
        const tr = el('tr');
        (r || []).forEach(c => tr.appendChild(el('td', { text: String(c) })));
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      body.appendChild(tbl);
    } else if (p.page_type === 'quote') {
      body.appendChild(el('blockquote', { className: 'cw-quote', text: '“' + (p.quote || '') + '”' }));
    } else if (p.page_type === 'video_lesson') {
      const mbox = el('div', { className: 'media-box' });
      if (p.media_uri) {
        const vid = el('video', { className: 'cw-video', src: p.media_uri, controls: 'controls', preload: 'metadata' });
        if (typeof p.start_sec === 'number') {
          vid.addEventListener('loadedmetadata', () => { vid.currentTime = p.start_sec; }, { once: true });
        }
        if (typeof p.end_sec === 'number') {
          vid.addEventListener('timeupdate', () => {
            if (vid.currentTime >= p.end_sec && !vid.paused) vid.pause();
          });
        }
        mbox.appendChild(vid);
        if (typeof p.start_sec === 'number' || typeof p.end_sec === 'number') {
          const s0 = p.start_sec || 0;
          const rangeLbl = '▶ 播放重点片段 (' + s0 + 's' + (p.end_sec ? ' ~ ' + p.end_sec + 's' : ' 起') + ')';
          mbox.appendChild(el('div', { style: 'margin-top:10px;' }, [
            el('button', { className: 'primary', text: rangeLbl, onClick: () => { vid.currentTime = s0; vid.play(); } })
          ]));
        }
      } else {
        mbox.appendChild(el('div', { style: 'padding:26px;color:var(--muted);', text: p.offline_media_notice || '当前为纯离线模式，外链视频未加载。' }));
      }
      body.appendChild(mbox);
      if ((p.bullets || []).length) {
        const ul = el('ul', { className: 'bullet-list', style: 'margin-top:14px;' });
        p.bullets.forEach(b => ul.appendChild(el('li', { className: 'bullet-item', style: 'font-size:16px;padding:9px 14px;', text: b })));
        body.appendChild(ul);
      }
    } else if (p.page_type === 'audio_story') {
      const mbox = el('div', { className: 'media-box' }, [
        el('div', { style: 'font-weight:700;margin-bottom:6px;', text: '🎧 音频教学素材精听' })
      ]);
      if (p.media_uri) {
        const aud = el('audio', { className: 'cw-audio', src: p.media_uri, controls: 'controls' });
        mbox.appendChild(aud);
      } else {
        mbox.appendChild(el('div', { text: p.offline_media_notice || '音频素材未内嵌' }));
      }
      body.appendChild(mbox);
      if ((p.bullets || []).length) {
        const ul = el('ul', { className: 'bullet-list', style: 'margin-top:14px;' });
        p.bullets.forEach(b => ul.appendChild(el('li', { className: 'bullet-item', text: b })));
        body.appendChild(ul);
      }
    } else if (p.page_type === 'quiz_checkpoint') {
      const qbox = el('div', { className: 'quiz-box' });
      (p.quiz_items || []).forEach(q => qbox.appendChild(renderQuizCard(q)));
      body.appendChild(qbox);
    }

    topWrap.appendChild(body);
    stage.appendChild(topWrap);

    const footMeta = el('div', { style: 'display:flex;justify-content:space-between;font-size:12px;color:var(--muted);margin-top:16px;padding-top:10px;border-top:1px dashed var(--border);' }, [
      el('span', { text: p.provenance_docs ? ('出处：' + p.provenance_docs + ' (' + p.provenance_pages + ')') : '结构导航页' }),
      el('span', { text: '键盘 ← → 翻页 · S 提词 · P 溯源 · O 总览 · F 全屏' })
    ]);
    stage.appendChild(footMeta);

    document.getElementById('notes-content').textContent = p.speaker_notes || '（本页暂无演讲者讲稿备注）';
    const provBox = document.getElementById('prov-content');
    provBox.textContent = '';
    if (p.provenance_quotes) {
      provBox.appendChild(el('div', { style: 'font-weight:700;margin-bottom:6px;', text: p.provenance_docs + ' · ' + p.provenance_pages }));
      provBox.appendChild(el('div', { style: 'background:var(--surface-2);padding:10px 12px;border-radius:8px;', text: p.provenance_quotes }));
    } else {
      provBox.appendChild(el('div', { text: '本页为纯结构导航页，不包含事实论断。' }));
    }

    setupPageNarration(p, preserveState);
    applyFragmentVisibility();
    renderSidebar();
    if (window.renderMathInElement) {
      try { window.renderMathInElement(stage, { delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}] }); } catch (_) {}
    }
  }

  function stopNarration() {
    const player = document.getElementById('narration-player');
    player.pause();
    if (window.speechSynthesis) { try { window.speechSynthesis.cancel(); } catch (_) {} }
  }

  function setupPageNarration(p, preserveState) {
    if (preserveState) return;
    stopNarration();
    const player = document.getElementById('narration-player');
    const status = document.getElementById('audio-status');
    if (p.narration_uri) {
      player.src = p.narration_uri;
      player.style.display = 'inline-block';
      status.textContent = '已挂载合成/预录配音';
      if (autoPlay) player.play().catch(() => {});
    } else {
      player.removeAttribute('src');
      player.style.display = 'none';
      status.textContent = p.speaker_notes ? '可用浏览器语音朗读讲稿' : '';
      if (autoPlay) speakCurrentPage();
    }
  }

  function speakCurrentPage() {
    const p = DATA.pages[curIdx];
    const player = document.getElementById('narration-player');
    if (p.narration_uri) {
      player.currentTime = 0;
      player.play().catch(() => {});
      return;
    }
    const txt = p.speaker_notes || p.title;
    if (!window.speechSynthesis || !txt) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(txt);
    utter.lang = 'zh-CN';
    utter.onend = () => { if (autoPlay) advanceOnAutoPlay(); };
    window.speechSynthesis.speak(utter);
  }

  function advanceOnAutoPlay() {
    if (!autoPlay) return;
    if (curIdx < DATA.pages.length - 1) {
      goToSlide(curIdx + 1, false);
      if (!DATA.pages[curIdx].narration_uri) curFrag = maxFrag;
      applyFragmentVisibility();
    } else {
      autoPlay = false;
      document.getElementById('btn-autoplay').textContent = '▶ 自动微课连播';
    }
  }

  document.getElementById('narration-player').addEventListener('ended', () => {
    if (autoPlay) advanceOnAutoPlay();
  });

  function goToSlide(idx, revealAllFrags) {
    curIdx = Math.max(0, Math.min(DATA.pages.length - 1, idx));
    maxFrag = countFragments(DATA.pages[curIdx]);
    curFrag = revealAllFrags ? maxFrag : 0;
    renderCurrentSlide(false);
  }

  function nextStep() {
    if (curFrag < maxFrag) { curFrag++; applyFragmentVisibility(); return; }
    if (curIdx < DATA.pages.length - 1) goToSlide(curIdx + 1, false);
  }
  function prevStep() {
    if (curFrag > 0) { curFrag--; applyFragmentVisibility(); return; }
    if (curIdx > 0) goToSlide(curIdx - 1, true);
  }

  document.getElementById('btn-next').addEventListener('click', nextStep);
  document.getElementById('btn-prev').addEventListener('click', prevStep);
  document.getElementById('btn-sidebar').addEventListener('click', () => document.getElementById('sidebar').classList.toggle('hidden'));
  document.getElementById('btn-audio').addEventListener('click', speakCurrentPage);
  document.getElementById('btn-autoplay').addEventListener('click', () => {
    autoPlay = !autoPlay;
    document.getElementById('btn-autoplay').textContent = autoPlay ? '⏸ 停止连播' : '▶ 自动微课连播';
    if (autoPlay) speakCurrentPage(); else stopNarration();
  });
  document.getElementById('btn-notes').addEventListener('click', () => document.getElementById('notes-drawer').classList.toggle('hidden'));
  document.getElementById('close-notes').addEventListener('click', () => document.getElementById('notes-drawer').classList.add('hidden'));
  document.getElementById('btn-prov').addEventListener('click', () => document.getElementById('prov-drawer').classList.toggle('hidden'));
  document.getElementById('close-prov').addEventListener('click', () => document.getElementById('prov-drawer').classList.add('hidden'));
  document.getElementById('btn-theme').addEventListener('click', () => {
    const cur = document.body.getAttribute('data-theme') || 'modern_light';
    const nxt = THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length];
    document.body.setAttribute('data-theme', nxt);
  });
  document.getElementById('btn-full').addEventListener('click', () => {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen?.();
    else document.exitFullscreen?.();
  });
  document.getElementById('btn-overview').addEventListener('click', () => {
    const grid = document.getElementById('overview-grid');
    grid.textContent = '';
    DATA.pages.forEach((pg, i) => {
      grid.appendChild(el('div', {
        className: 'ov-card' + (i === curIdx ? ' active' : ''),
        onClick: () => { document.getElementById('overview-modal').classList.add('hidden'); goToSlide(i, false); }
      }, [
        el('div', { style: 'font-size:11.5px;color:var(--muted);', text: '第 ' + (i + 1) + ' 页 · ' + pg.page_type }),
        el('div', { style: 'font-weight:700;margin-top:4px;', text: pg.title })
      ]));
    });
    document.getElementById('overview-modal').classList.remove('hidden');
  });
  document.getElementById('close-overview').addEventListener('click', () => document.getElementById('overview-modal').classList.add('hidden'));
  document.getElementById('close-lightbox').addEventListener('click', () => document.getElementById('lightbox-modal').classList.add('hidden'));

  document.addEventListener('keydown', e => {
    if (e.target && ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
    if (e.key === 'ArrowRight' || e.key === ' ') { e.preventDefault(); if (e.shiftKey) goToSlide(curIdx + 1, false); else nextStep(); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); prevStep(); }
    else if (e.key.toLowerCase() === 's') document.getElementById('notes-drawer').classList.toggle('hidden');
    else if (e.key.toLowerCase() === 'p') document.getElementById('prov-drawer').classList.toggle('hidden');
    else if (e.key.toLowerCase() === 'o') document.getElementById('btn-overview').click();
    else if (e.key.toLowerCase() === 't') document.getElementById('btn-theme').click();
    else if (e.key.toLowerCase() === 'f') document.getElementById('btn-full').click();
    else if (e.key === 'Escape') {
      document.getElementById('overview-modal').classList.add('hidden');
      document.getElementById('lightbox-modal').classList.add('hidden');
    }
  });

  goToSlide(0, false);
})();
</script>
</body>
</html>
"""

_CDN_HEAD_SNIPPET = """<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js"></script>"""

_OFFLINE_CSP_META = (
    '<meta http-equiv="Content-Security-Policy" '
    'content="default-src \'none\'; img-src \'self\' data: blob:; media-src \'self\' data: blob:; '
    'style-src \'unsafe-inline\'; script-src \'unsafe-inline\';">'
)


def _display_answer_for_quiz(q: dict[str, Any]) -> str:
    if q.get("type") == "true_false":
        return "√ 正确" if q.get("answer") == "True" else "× 错误"
    return str(q.get("answer") or "")


def export_courseware_artifact(
    ws: Workspace,
    *,
    fmt: str,
    out_file: Path,
    artifact_id: str,
    project_title: str,
    blueprint: dict[str, Any],
    resolved_rows: list[tuple[dict[str, Any], str, list[Path]]],
    figure_report: dict[str, Any],
    html_mode_override: str | None = None,
    force_bundle: bool = False,
) -> dict[str, Any]:
    """Compile `courseware` into pure offline HTML5 (`html`), lightweight online CDN HTML5 (`html_cdn`), or `.md`."""
    linked_exam_id = blueprint.get("linked_exam_artifact_id")
    linked_quiz_map = _check_linked_exam_verified(ws, linked_exam_id) if linked_exam_id else {}
    all_assets = ws.all_assets()

    if fmt == "md":
        lines = [f"# {project_title}（富媒体互动课件讲义版）", ""]
        if figure_report.get("embedded_original", 0) > 0:
            lines.extend(["> 声明：仅供个人学习 / 内部教学使用。", ""])
        for idx, (it, _, imgs) in enumerate(resolved_rows, start=1):
            lines.append(f"## Page {idx}: {it['title']} (`{it['page_type']}`)")
            lines.append("")
            for b in it.get("bullets") or []:
                lines.append(f"- {b}")
            for st in it.get("steps") or []:
                if isinstance(st, dict):
                    lines.append(f"1. **{st.get('title', '')}**：{st.get('detail', '')}")
                else:
                    lines.append(f"1. {st}")
            for tb in it.get("tabs") or []:
                lines.append(f"- **[{tb['label']}]**：{tb['content']}")
            for col in it.get("columns") or []:
                if col.get("heading"):
                    lines.append(f"### {col['heading']}")
                for cb in col.get("bullets") or []:
                    lines.append(f"- {cb}")
            if it.get("quote"):
                lines.append(f"> {it['quote']}")
            if it.get("page_type") == "quiz_checkpoint":
                for qid in it.get("quiz_item_ids") or []:
                    q = linked_quiz_map.get(qid)
                    if q:
                        lines.append(f"- **互动练习 ({qid})**：{q['stem']} （答案：`{_display_answer_for_quiz(q)}`）")
            for p in imgs:
                lines.append(f"![配图]({ws.rel(p)})")
            if it.get("speaker_notes"):
                lines.append(f"\n*讲稿提词：{it['speaker_notes']}*")
            lines.append("")

        # Build provenance rows combining own refs + quiz checkpoint inherited refs
        prov_rows: list[tuple[dict[str, Any], str, list[Path]]] = []
        for it, bt, imgs in resolved_rows:
            if it.get("page_type") == "quiz_checkpoint" and not it.get("source_refs"):
                merged_refs = []
                for qid in it.get("quiz_item_ids") or []:
                    if qid in linked_quiz_map:
                        merged_refs.extend(linked_quiz_map[qid].get("source_refs") or [])
                prov_rows.append(({**it, "source_refs": merged_refs}, bt, imgs))
            else:
                prov_rows.append((it, bt, imgs))
        _append_provenance_md(ws, lines, prov_rows)
        jsonio.atomic_write_text(out_file, "\n".join(lines) + "\n")
        return {"delivery_mode": "markdown", "bundled_media": False}

    if fmt not in ("html", "html_cdn"):
        raise KBError("INVALID_INPUT", f"互动课件不支持导出格式 {fmt!r}（支持 'html'、'html_cdn'、'md'）")

    delivery_mode = "cdn" if (fmt == "html_cdn" or html_mode_override == "cdn") else "offline"
    media_dir_name = f"{out_file.stem}_media"
    media_bundle_dir = out_file.parent / media_dir_name
    media_rel_prefix = f"./{media_dir_name}"
    inline_state = {"used": 0}
    any_bundled = False

    pages_payload: list[dict[str, Any]] = []
    for it, _, imgs in resolved_rows:
        ptype = it["page_type"]
        img_uris: list[str] = []
        for img_p in imgs:
            if img_p.exists():
                uri, bundled = _resolve_media_uri(
                    img_p,
                    mode=delivery_mode,
                    media_bundle_dir=media_bundle_dir,
                    media_rel_prefix=media_rel_prefix,
                    inline_budget_state=inline_state,
                    force_bundle=(delivery_mode == "cdn" or force_bundle),
                )
                img_uris.append(uri)
                any_bundled = any_bundled or bundled

        # Resolve primary rich media (`media_asset_id` or `external_media_url`)
        media_uri: str | None = None
        offline_notice: str | None = None
        maid = str(it.get("media_asset_id") or "").strip()
        ext_url = str(it.get("external_media_url") or "").strip()
        if maid and maid in all_assets:
            mp = ws.root / all_assets[maid]["file_rel_path"]
            if mp.exists():
                media_uri, bundled = _resolve_media_uri(
                    mp,
                    mode=delivery_mode,
                    media_bundle_dir=media_bundle_dir,
                    media_rel_prefix=media_rel_prefix,
                    inline_budget_state=inline_state,
                    force_bundle=(delivery_mode == "cdn" or force_bundle),
                )
                any_bundled = any_bundled or bundled
        elif ext_url:
            if delivery_mode == "cdn":
                media_uri = ext_url
            else:
                offline_notice = f"当前为纯离线自包含模式，已阻断外网媒体请求（在线源：{ext_url}）。如需播放外链流媒体请导出 html_cdn 在线版。"

        # Resolve per-page narration audio (`audio_asset_id` takes precedence, then `tts_audio_rel_path`)
        narration_uri: str | None = None
        naid = str(it.get("audio_asset_id") or "").strip()
        tts_rel = str(it.get("tts_audio_rel_path") or "").strip()
        audio_path: Path | None = None
        if naid and naid in all_assets:
            audio_path = ws.root / all_assets[naid]["file_rel_path"]
        elif tts_rel:
            audio_path = ws.root / tts_rel
        if audio_path and audio_path.exists():
            narration_uri, bundled = _resolve_media_uri(
                audio_path,
                mode=delivery_mode,
                media_bundle_dir=media_bundle_dir,
                media_rel_prefix=media_rel_prefix,
                inline_budget_state=inline_state,
                force_bundle=(delivery_mode == "cdn" or force_bundle),
            )
            any_bundled = any_bundled or bundled

        # Resolve quiz checkpoint items & provenance
        quiz_items_out: list[dict[str, Any]] = []
        eff_item_for_prov = it
        if ptype == "quiz_checkpoint":
            inherited_refs: list[dict[str, Any]] = list(it.get("source_refs") or [])
            for qid in it.get("quiz_item_ids") or []:
                q = linked_quiz_map.get(qid)
                if not q:
                    continue
                if not it.get("source_refs"):
                    inherited_refs.extend(q.get("source_refs") or [])
                quiz_items_out.append(
                    {
                        "item_id": q["item_id"],
                        "type": q["type"],
                        "stem": q["stem"],
                        "options": q.get("options") or [],
                        "answer": q["answer"],
                        "display_answer": _display_answer_for_quiz(q),
                        "explanation": q.get("explanation") or "",
                    }
                )
            eff_item_for_prov = {**it, "source_refs": inherited_refs}

        docs_s, pages_s, quotes_s = _provenance_tuple(ws, eff_item_for_prov)
        page_obj: dict[str, Any] = {
            "item_id": it["item_id"],
            "section_id": it["section_id"],
            "page_type": ptype,
            "title": it["title"],
            "subtitle": it.get("subtitle") or "",
            "animation": it.get("animation") or "fade",
            "bullets": it.get("bullets") or [],
            "columns": it.get("columns") or [],
            "steps": it.get("steps") or [],
            "tabs": it.get("tabs") or [],
            "table": it.get("table"),
            "quote": it.get("quote") or "",
            "images": img_uris,
            "media_uri": media_uri,
            "offline_media_notice": offline_notice,
            "start_sec": it.get("start_sec"),
            "end_sec": it.get("end_sec"),
            "narration_uri": narration_uri,
            "quiz_items": quiz_items_out,
            "speaker_notes": it.get("speaker_notes") or "",
            "provenance_docs": docs_s,
            "provenance_pages": pages_s,
            "provenance_quotes": quotes_s,
        }
        pages_payload.append(page_obj)

    cw_data = {
        "artifact_id": artifact_id,
        "project_title": project_title,
        "audience": blueprint.get("audience") or "",
        "goal": blueprint.get("goal") or "",
        "delivery_mode": delivery_mode,
        "copyright_notice": "声明：仅供个人学习 / 内部教学使用" if figure_report.get("embedded_original", 0) > 0 else "",
        "sections": blueprint.get("sections") or [],
        "pages": pages_payload,
    }

    safe_title = (
        project_title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )
    theme = str(blueprint.get("theme") or "modern_light")
    if theme not in COURSEWARE_THEMES:
        theme = "modern_light"

    html_out = (
        _COURSEWARE_HTML_TEMPLATE.replace("__CSP_META__", _OFFLINE_CSP_META if delivery_mode == "offline" else "")
        .replace("__PAGE_TITLE__", safe_title)
        .replace("__CDN_HEAD__", _CDN_HEAD_SNIPPET if delivery_mode == "cdn" else "")
        .replace("__INITIAL_THEME__", theme)
        .replace("__COURSEWARE_JSON__", _safe_json_for_html_script(cw_data))
    )
    jsonio.atomic_write_text(out_file, html_out)
    out_info: dict[str, Any] = {"delivery_mode": delivery_mode, "bundled_media": any_bundled}
    if any_bundled:
        out_info["media_dir_rel_path"] = ws.rel(media_bundle_dir)
    return out_info
