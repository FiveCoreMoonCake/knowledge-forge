"""Deterministic KnowledgeAtom Linter (spec 1.2 #6 & #8, 3.0, 3.3, 5.2)."""

from __future__ import annotations

from typing import Any

from knowledge_forge.core.ids import atom_id as compute_atom_id, doc_id_of_chunk
from knowledge_forge.core.normalize import is_normalized_substring, normalize_text
from knowledge_forge.workspace import Workspace

ATOM_TYPES = {
    "concept_rule",
    "mechanism_process",
    "evidence_case",
    "contrast_conflict",
    "media_formula",
}
BLOOM_LEVELS = {"remember", "understand", "apply", "analyze"}
MAX_QUOTE_CHARS = 200


def validate_source_refs(
    ws: Workspace,
    source_refs: Any,
    *,
    require_quotes: bool = True,
    allowed_chunk_ids: set[str] | None = None,
    item_id: str = "",
) -> list[dict[str, Any]]:
    """Validate ``SourcePointer[]`` and return ``LintFinding`` dicts (empty when valid)."""
    findings: list[dict[str, Any]] = []
    if not isinstance(source_refs, list) or len(source_refs) == 0:
        findings.append(
            {
                "item_id": item_id,
                "code": "SOURCE_REF_MISSING",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "source_refs 不能为空",
            }
        )
        return findings

    all_assets = ws.all_assets()
    total_quotes = 0
    has_any_target = False

    for ref in source_refs:
        if not isinstance(ref, dict):
            findings.append(
                {
                    "item_id": item_id,
                    "code": "SOURCE_REF_MISSING",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "source_refs 元素必须是对象",
                }
            )
            continue
        doc_id = str(ref.get("doc_id") or "").strip()
        if not doc_id or ws.manifest(doc_id) is None:
            findings.append(
                {
                    "item_id": item_id,
                    "code": "SOURCE_REF_MISSING",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"source_refs.doc_id {doc_id!r} 不存在",
                }
            )
            continue
        if not ref.get("doc_title"):
            ref["doc_title"] = ws.doc_title(doc_id)

        chunk_ids = ref.get("chunk_ids") or []
        asset_ids = ref.get("asset_ids") or []
        if not isinstance(chunk_ids, list):
            chunk_ids = []
        if not isinstance(asset_ids, list):
            asset_ids = []
        if not chunk_ids and not asset_ids:
            findings.append(
                {
                    "item_id": item_id,
                    "code": "SOURCE_REF_MISSING",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"source_refs ({doc_id}) 必须至少指向一个 chunk_id 或 asset_id",
                }
            )
            continue

        retired = ws.retired_chunk_ids(doc_id)
        cmap = ws.chunk_map(doc_id)
        for cid in chunk_ids:
            has_any_target = True
            if cid in retired:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_STALE",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"chunk_id {cid} 已退役（文档重新摄入后消失）",
                    }
                )
            elif doc_id_of_chunk(cid) != doc_id or cid not in cmap:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_MISSING",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"chunk_id {cid} 在文档 {doc_id} 中不存在",
                    }
                )
            elif allowed_chunk_ids is not None and cid not in allowed_chunk_ids:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_MISSING",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"chunk_id {cid} 不属于当前提取批次",
                    }
                )

        for aid in asset_ids:
            has_any_target = True
            meta = all_assets.get(aid)
            if meta is None or meta.get("excluded_by_user"):
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "ASSET_EXCLUDED" if meta else "SOURCE_REF_MISSING",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"asset_id {aid} 不存在或已被用户排除",
                    }
                )

        quotes = ref.get("quotes") or []
        if not isinstance(quotes, list):
            quotes = []
        for q in quotes:
            if not isinstance(q, dict):
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "QUOTE_NOT_FOUND",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": "quote 格式无效",
                    }
                )
                continue
            qcid = str(q.get("chunk_id") or "").strip()
            qtxt = str(q.get("text") or "").strip()
            if not qcid or not qtxt:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "QUOTE_NOT_FOUND",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": "quote 的 chunk_id 与 text 均不能为空",
                    }
                )
                continue
            if len(qtxt) > MAX_QUOTE_CHARS:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "QUOTE_NOT_FOUND",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"quote 超过 {MAX_QUOTE_CHARS} 字符上限（当前 {len(qtxt)}）",
                    }
                )
                continue
            if qcid not in chunk_ids:
                chunk_ids.append(qcid)
                ref["chunk_ids"] = chunk_ids
            if qcid in retired:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_STALE",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"quote 指向已退役的 chunk_id {qcid}",
                    }
                )
                continue
            chunk_obj = ws.get_chunk(qcid)
            if chunk_obj is None:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_MISSING",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"quote 指向不存在的 chunk_id {qcid}",
                    }
                )
                continue
            if allowed_chunk_ids is not None and qcid not in allowed_chunk_ids:
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "SOURCE_REF_MISSING",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"quote 的 chunk_id {qcid} 不属于当前批次",
                    }
                )
                continue
            if not is_normalized_substring(qtxt, chunk_obj["text"]):
                findings.append(
                    {
                        "item_id": item_id,
                        "code": "QUOTE_NOT_FOUND",
                        "severity": "hard_error",
                        "auto_fixed": False,
                        "message": f"引文 {qtxt[:40]!r} 不是切片 {qcid} 的归一化子串",
                    }
                )
                continue
            total_quotes += 1

    if not has_any_target and not findings:
        findings.append(
            {
                "item_id": item_id,
                "code": "SOURCE_REF_MISSING",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "source_refs 未包含任何有效指针",
            }
        )
    if require_quotes and total_quotes == 0 and not findings:
        findings.append(
            {
                "item_id": item_id,
                "code": "QUOTE_NOT_FOUND",
                "severity": "hard_error",
                "auto_fixed": False,
                "message": "文本类原子或产物条目必须携带至少 1 条逐字引文 quotes",
            }
        )
    return findings


def lint_atoms_batch(
    ws: Workspace,
    raw_atoms: list[dict[str, Any]],
    *,
    allowed_chunk_ids: set[str] | None = None,
    origin: str = "extracted",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and canonicalize a batch of atoms.

    Returns ``(clean_atoms, findings)``. If ``findings`` contains any ``hard_error``,
    callers reject the whole batch per spec 5.2 ``kb_save_atoms``.
    """
    findings: list[dict[str, Any]] = []
    clean: list[dict[str, Any]] = []
    seen_dedup: set[tuple[str, str]] = set()

    for idx, raw in enumerate(raw_atoms):
        tag = str(raw.get("atom_id") or f"atom[{idx}]")
        if not isinstance(raw, dict):
            findings.append(
                {
                    "item_id": tag,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "atom 必须是对象",
                }
            )
            continue
        atype = str(raw.get("type") or "").strip()
        title = str(raw.get("title") or "").strip()
        content = str(raw.get("content") or "").strip()
        if atype not in ATOM_TYPES:
            findings.append(
                {
                    "item_id": tag,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"无效的原子类型 {atype!r}",
                }
            )
            continue
        if not title or not content:
            findings.append(
                {
                    "item_id": tag,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": "原子的 title 与 content 均不能为空",
                }
            )
            continue
        bloom = raw.get("bloom_level")
        if bloom is not None and bloom not in BLOOM_LEVELS:
            findings.append(
                {
                    "item_id": tag,
                    "code": "STRUCTURE_INVALID",
                    "severity": "hard_error",
                    "auto_fixed": False,
                    "message": f"无效的 bloom_level {bloom!r}",
                }
            )
            continue

        refs = raw.get("source_refs")
        # media_formula pointing solely to assets may omit quotes (spec 3.3)
        asset_only_media = (
            atype == "media_formula"
            and isinstance(refs, list)
            and len(refs) > 0
            and all(isinstance(r, dict) and not r.get("chunk_ids") and r.get("asset_ids") for r in refs)
        )
        ref_findings = validate_source_refs(
            ws,
            refs,
            require_quotes=not asset_only_media,
            allowed_chunk_ids=allowed_chunk_ids,
            item_id=tag,
        )
        if ref_findings:
            findings.extend(ref_findings)
            continue

        # Intra-batch deduplication
        dedup_key = (atype, normalize_text(title))
        if dedup_key in seen_dedup:
            continue
        seen_dedup.add(dedup_key)

        first_ptr = ""
        for r in refs:
            if r.get("chunk_ids"):
                first_ptr = r["chunk_ids"][0]
                break
            if r.get("asset_ids"):
                first_ptr = r["asset_ids"][0]
                break
        aid = str(raw.get("atom_id") or "").strip() or compute_atom_id(atype, title, first_ptr)
        atom_obj: dict[str, Any] = {
            "atom_id": aid,
            "type": atype,
            "title": title,
            "content": content,
            "source_refs": refs,
            "origin": origin,
        }
        if bloom:
            atom_obj["bloom_level"] = bloom
        if raw.get("distractor_hints"):
            atom_obj["distractor_hints"] = [str(x).strip() for x in raw["distractor_hints"] if str(x).strip()]
        clean.append(atom_obj)

    return clean, findings
