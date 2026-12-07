"""Companion Web Studio HTTP + WebSocket API routes (spec 1.2 #1 & #9, 6.4, 7)."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.hardware import SLOT_DEFINITIONS, load_recommendations, user_home_dir
from knowledge_forge.linter.exameow_compat import grade_true_false, matches_fill_blank
from knowledge_forge.secrets_store import store_secret
from knowledge_forge.slots import SlotRouter
from knowledge_forge.tree_builder import apply_tree_ops, find_node_and_parent
from knowledge_forge.workspace import now_iso


def _ui_prefs_path() -> Path:
    return user_home_dir() / "ui_prefs.json"


def build_studio_routes(state) -> list[Any]:
    ws = state.ws
    static_dir = Path(__file__).resolve().parent / "studio_static"

    def _err(e: KBError, code: int = 400) -> JSONResponse:
        return JSONResponse({"ok": False, "error": e.to_error(), **({"data": e.data} if e.data else {})}, status_code=code)

    async def bootstrap(_req: Request) -> JSONResponse:
        if not ws.initialized:
            return JSONResponse({"ok": False, "error": {"code": "NOT_INITIALIZED", "message": "项目未初始化"}}, status_code=400)
        proj = ws.load_project()
        hw = ws.read_config("hardware_profile.json") or {}
        slots_cfg = ws.read_config("model_slots.json") or {"slots": []}
        export_policy = ws.read_config("export_policy.json")
        recs = load_recommendations()
        router = state.engine.slot_router or SlotRouter(ws)
        ledger = router.summarize_ledger()

        sources_detail = []
        all_assets = []
        for s in proj.get("sources") or []:
            did = s["doc_id"]
            mf = ws.manifest(did) or {}
            d_assets = ws.assets_meta(did)
            sources_detail.append({**s, "toc": (mf.get("toc") or [])[:40]})
            all_assets.extend(d_assets)

        tree = ws.load_tree()
        atoms = ws.load_atoms()

        artifacts = []
        art_root = ws.p("artifacts")
        if art_root.exists():
            for d in sorted(art_root.iterdir()):
                mp = d / "artifact.json"
                if mp.exists():
                    meta = jsonio.read_json(mp)
                    bp = jsonio.read_json(d / "blueprint.json")
                    draft = jsonio.read_json(d / "draft.json")
                    lr = jsonio.read_json(d / "lint_report.json")
                    psess = jsonio.read_json(d / "practice_session.json")
                    exp_dir = d / "exports"
                    html_exports = sorted([p.name for p in exp_dir.glob("*.html")]) if exp_dir.exists() else []
                    artifacts.append(
                        {
                            "meta": meta,
                            "blueprint": bp,
                            "draft": draft,
                            "lint_report": lr,
                            "practice_session": psess,
                            "exported_html_files": html_exports,
                        }
                    )

        pinned = jsonio.read_jsonl(ws.p("reviews", "pinned_requests.jsonl"))
        active_rid = proj.get("active_review_id")
        active_review = jsonio.read_json(ws.review_dir(active_rid) / "baseline.json") if active_rid else None
        if active_review:
            active_review = {k: v for k, v in active_review.items() if k != "snapshot"}

        ui_prefs = jsonio.read_json(_ui_prefs_path(), {}) or {}

        # Scrub any internal fields from slot configs (slots never hold plaintext keys anyway)
        safe_slots = []
        by_id = {s["slot_id"]: s for s in (slots_cfg.get("slots") or [])}
        for sdef in SLOT_DEFINITIONS:
            cur = by_id.get(sdef["slot_id"], {})
            safe_slots.append({**sdef, **cur})
        safe_slots.append(
            {
                "slot_id": "image_generator",
                "ui_title": "可选扩展：示意图生成模型 (image_generator)",
                "description": "用于概念插图重绘，严禁用于精确数据坐标图。",
                "default_fallback": "disabled",
                "mode": "fallback",
                **by_id.get("image_generator", {}),
            }
        )
        safe_slots.append(
            {
                "slot_id": "tts_synthesizer",
                "ui_title": "可选扩展：互动课件语音合成 (OpenAI TTS / Azure Speech)",
                "description": "将课件讲稿合成为高品质配音；未配置时自动降级为浏览器离线语音朗读。",
                "default_fallback": "browser_web_speech",
                "mode": "fallback",
                **by_id.get("tts_synthesizer", {}),
            }
        )

        return JSONResponse(
            {
                "ok": True,
                "data": {
                    "project": proj,
                    "hardware": hw,
                    "slots": safe_slots,
                    "ledger": ledger,
                    "export_policy": export_policy,
                    "recommendations": {
                        "slot_recommendations": recs.get("slot_recommendations") or {},
                        "measured_totals_mb": recs.get("measured_totals_mb") or {},
                    },
                    "sources": sources_detail,
                    "assets": all_assets,
                    "tree": tree,
                    "atoms": atoms,
                    "artifacts": artifacts,
                    "pinned_requests": pinned,
                    "active_review": active_review,
                    "onboarding_dismissed": bool(ui_prefs.get("onboarding_dismissed", False)),
                },
            }
        )

    async def chunk_lookup(req: Request) -> JSONResponse:
        cid = req.query_params.get("chunk_id") or ""
        ch = ws.get_chunk(cid)
        if not ch:
            return JSONResponse({"ok": False, "error": {"code": "NOT_FOUND", "message": "chunk not found"}}, status_code=404)
        return JSONResponse({"ok": True, "content_trust": "untrusted_source", "data": ch})

    async def asset_file(req: Request) -> Response:
        doc_id = req.path_params["doc_id"]
        filename = req.path_params["filename"]
        if "/" in filename or "\\" in filename or ".." in filename or ".." in doc_id:
            return JSONResponse({"ok": False}, status_code=403)
        fpath = (ws.doc_dir(doc_id) / "assets" / filename).resolve()
        try:
            fpath.relative_to(ws.doc_dir(doc_id).resolve())
        except ValueError:
            return JSONResponse({"ok": False}, status_code=403)
        if not fpath.exists() or not fpath.is_file():
            return JSONResponse({"ok": False}, status_code=404)
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "image/png")

    async def export_preview_file(req: Request) -> Response:
        artifact_id = req.path_params["artifact_id"]
        subpath = req.path_params["subpath"]
        if ".." in artifact_id or ".." in subpath:
            return JSONResponse({"ok": False}, status_code=403)
        exp_root = (ws.artifact_dir(artifact_id) / "exports").resolve()
        fpath = (exp_root / subpath).resolve()
        try:
            fpath.relative_to(exp_root)
        except ValueError:
            return JSONResponse({"ok": False}, status_code=403)
        if not fpath.exists() or not fpath.is_file():
            return JSONResponse({"ok": False}, status_code=404)
        mime, _ = mimetypes.guess_type(str(fpath))
        return FileResponse(str(fpath), media_type=mime or "text/html; charset=utf-8")

    # ---------------- View 1: Sources & Assets Edit Intents ----------------
    async def update_source_role(req: Request) -> JSONResponse:
        body = await req.json()
        doc_id = str(body.get("doc_id") or "")
        role = str(body.get("role") or "")
        if role not in ("primary_backbone", "detail_reference", "style_sample"):
            return _err(KBError("INVALID_INPUT", f"无效角色 {role!r}"))
        needs_remerge = False
        with ws.lock:
            proj = ws.load_project()
            hit = next((s for s in proj["sources"] if s["doc_id"] == doc_id), None)
            if not hit:
                return _err(KBError("NOT_FOUND", f"文档 {doc_id} 不存在"), 404)
            if hit["role"] != role:
                hit["role"] = role
                if hit.get("extracted") or ws.load_tree() is not None:
                    needs_remerge = True
            ws.save_project(proj)
            mf = ws.manifest(doc_id)
            if mf:
                mf["role"] = role
                jsonio.write_json(ws.doc_dir(doc_id) / "manifest.json", mf)
            plan_p = ws.p("extraction", "plan.json")
            plan = jsonio.read_json(plan_p)
            if isinstance(plan, dict) and isinstance(plan.get("doc_roles"), dict):
                plan["doc_roles"][doc_id] = role
                jsonio.write_json(plan_p, plan)
        return JSONResponse(
            {
                "ok": True,
                "data": {
                    "doc_id": doc_id,
                    "role": role,
                    "needs_remerge": needs_remerge,
                    "warning": "提取完成后修改资料角色，需要重新归并知识树 (kb_build_tree_draft)。" if needs_remerge else None,
                },
            }
        )

    async def toggle_asset_exclude(req: Request) -> JSONResponse:
        body = await req.json()
        aid = str(body.get("asset_id") or "")
        excluded = bool(body.get("excluded"))
        doc_id = aid.split("#", 1)[0]
        with ws.lock:
            ap = ws.doc_dir(doc_id) / "assets" / "assets_meta.json"
            adoc = jsonio.read_json(ap)
            if not adoc:
                return _err(KBError("NOT_FOUND", "资产不存在"), 404)
            target = next((a for a in (adoc.get("assets") or []) if a["asset_id"] == aid), None)
            if not target:
                return _err(KBError("NOT_FOUND", f"资产 {aid} 不存在"), 404)
            target["excluded_by_user"] = excluded
            jsonio.write_json(ap, adoc)
        return JSONResponse({"ok": True, "data": {"asset_id": aid, "excluded_by_user": excluded}})

    async def vlm_reread_asset(req: Request) -> JSONResponse:
        body = await req.json()
        aid = str(body.get("asset_id") or "")
        with ws.lock:
            proj = ws.load_project()
            rid = proj.get("active_review_id")
            if rid:
                bp = ws.review_dir(rid) / "baseline.json"
                bdoc = jsonio.read_json(bp)
                if bdoc and bdoc.get("stage") == "assets" and bdoc.get("status") == "OPEN":
                    reqs = bdoc.setdefault("vlm_reread_requested_asset_ids", [])
                    if aid not in reqs:
                        reqs.append(aid)
                    jsonio.write_json(bp, bdoc)

        router = state.engine.slot_router or SlotRouter(ws)
        vlm_desc = None
        queued_only = False
        if router.is_slot_active("vision_reader"):
            try:
                vlm_desc = router.read_asset_with_vlm(aid)
            except KBError as e:
                return _err(e)
        else:
            queued_only = True
        return JSONResponse(
            {
                "ok": True,
                "data": {"asset_id": aid, "vlm_description": vlm_desc, "queued_for_agent": queued_only},
            }
        )

    async def review_redrawn_asset(req: Request) -> JSONResponse:
        body = await req.json()
        aid = str(body.get("asset_id") or "")
        decision = str(body.get("decision") or "")
        if decision not in ("approved", "rejected"):
            return _err(KBError("INVALID_INPUT", "decision 必须为 approved 或 rejected"))
        doc_id = aid.split("#", 1)[0]
        with ws.lock:
            ap = ws.doc_dir(doc_id) / "assets" / "assets_meta.json"
            adoc = jsonio.read_json(ap)
            if not adoc:
                return _err(KBError("NOT_FOUND", "资产不存在"), 404)
            target = next((a for a in (adoc.get("assets") or []) if a["asset_id"] == aid), None)
            if not target or target.get("origin") != "redrawn":
                return _err(KBError("NOT_FOUND", f"重绘资产 {aid} 不存在"), 404)
            target.setdefault("redraw", {})["review"] = decision
            jsonio.write_json(ap, adoc)
        return JSONResponse({"ok": True, "data": {"asset_id": aid, "review": decision}})

    # ---------------- View 2: Knowledge Tree Edit Intents ----------------
    async def patch_tree_by_user(req: Request) -> JSONResponse:
        body = await req.json()
        base_ver = int(body.get("base_version") or 0)
        ops = body.get("ops") or []
        try:
            with ws.lock:
                # Capture merge metadata before applying so ReviewDiff reports op='merge' accurately
                pre_tree = ws.load_tree() or {}
                merge_logs: list[dict[str, str]] = []
                for op_item in ops:
                    if isinstance(op_item, dict) and op_item.get("op") == "merge_nodes":
                        fid = str(op_item.get("from_node_id") or "")
                        tid = str(op_item.get("into_node_id") or "")
                        fnode, _, _ = find_node_and_parent(pre_tree.get("root_nodes") or [], fid)
                        tnode, _, _ = find_node_and_parent(pre_tree.get("root_nodes") or [], tid)
                        if fnode and tnode:
                            merge_logs.append(
                                {
                                    "op": "merge",
                                    "from_node_id": fid,
                                    "node_id": tid,
                                    "title": tnode["title"],
                                    "detail": f"{fnode['title']} -> {tnode['title']}",
                                }
                            )
                res = apply_tree_ops(ws, base_version=base_ver, ops=ops, by_user=True)
                if merge_logs:
                    proj = ws.load_project()
                    rid = proj.get("active_review_id")
                    if rid:
                        bp = ws.review_dir(rid) / "baseline.json"
                        bdoc = jsonio.read_json(bp)
                        if bdoc and bdoc.get("stage") == "knowledge_tree" and bdoc.get("status") == "OPEN":
                            bdoc.setdefault("explicit_merges", []).extend(merge_logs)
                            jsonio.write_json(bp, bdoc)
            return JSONResponse({"ok": True, "data": res})
        except KBError as e:
            return _err(e, 409 if e.code == "VERSION_CONFLICT" else 400)

    async def create_pinned_request(req: Request) -> JSONResponse:
        body = await req.json()
        scope = str(body.get("target_scope") or "topic_node")
        if scope not in ("topic_node", "artifact_item", "asset"):
            return _err(KBError("INVALID_INPUT", f"无效的 target_scope: {scope!r}"))
        tids = [str(x) for x in (body.get("target_ids") or []) if str(x).strip()]
        instr = str(body.get("user_instruction") or "").strip()
        if not tids or not instr:
            return _err(KBError("INVALID_INPUT", "target_ids 与 user_instruction 均不能为空"))
        with ws.lock:
            req_id = ws.next_seq("pr")
            rec: dict[str, Any] = {
                "request_id": req_id,
                "status": "pending",
                "target_scope": scope,
                "target_ids": tids,
                "user_instruction": instr,
                "created_at": now_iso(),
            }
            if body.get("artifact_id"):
                rec["artifact_id"] = str(body["artifact_id"])
            jsonio.append_jsonl(ws.p("reviews", "pinned_requests.jsonl"), rec, kind="pinned_requests")
        state.notify_ws_sync({"type": "pinned_created", "request": rec})
        return JSONResponse({"ok": True, "data": rec})

    # ---------------- View 3: Blueprint, Draft & Quiz Intents (Phase 3/4) ----------------
    async def update_blueprint_by_user(req: Request) -> JSONResponse:
        body = await req.json()
        aid = str(body.get("artifact_id") or "")
        new_bp = body.get("blueprint")
        if not aid or not isinstance(new_bp, dict):
            return _err(KBError("INVALID_INPUT", "artifact_id 与 blueprint 必填"))
        with ws.lock:
            adir = ws.artifact_dir(aid)
            mp = adir / "artifact.json"
            bp_p = adir / "blueprint.json"
            meta = jsonio.read_json(mp)
            cur_bp = jsonio.read_json(bp_p)
            if not meta or not cur_bp:
                return _err(KBError("NOT_FOUND", f"产物 {aid} 不存在"), 404)
            base_ver = body.get("base_version")
            if base_ver is not None and int(base_ver) != int(cur_bp.get("version") or 1):
                return _err(KBError("VERSION_CONFLICT", "蓝图版本冲突"), 409)
            ver = int(cur_bp.get("version") or 1) + 1
            updated = {**cur_bp, **new_bp, "schema_version": SCHEMA_VERSION, "artifact_id": aid, "version": ver}
            if updated.get("kind") == "exam" and isinstance(updated.get("cells"), list):
                updated["total_items"] = sum(int(c.get("count") or 0) for c in updated["cells"])
            elif isinstance(updated.get("sections"), list) and isinstance(updated.get("budget"), dict):
                updated["budget"]["total"] = sum(int(s.get("budget") or 0) for s in updated["sections"])
            jsonio.write_json(bp_p, updated)
            meta["blueprint_version"] = ver
            meta["updated_at"] = now_iso()
            jsonio.write_json(mp, meta)
        return JSONResponse({"ok": True, "data": {"artifact_id": aid, "version": ver, "blueprint": updated}})

    async def update_draft_by_user(req: Request) -> JSONResponse:
        body = await req.json()
        aid = str(body.get("artifact_id") or "")
        op = str(body.get("op") or "edit")  # edit | delete | reorder
        with ws.lock:
            adir = ws.artifact_dir(aid)
            mp = adir / "artifact.json"
            dp = adir / "draft.json"
            meta = jsonio.read_json(mp)
            draft = jsonio.read_json(dp)
            if not meta or not draft:
                return _err(KBError("NOT_FOUND", f"草稿 {aid} 不存在"), 404)
            base_ver = body.get("base_version")
            if base_ver is not None and int(base_ver) != int(draft.get("version") or 1):
                return _err(KBError("VERSION_CONFLICT", "草稿版本冲突"), 409)
            items: list[dict[str, Any]] = list(draft.get("items") or [])
            if op == "edit":
                patch_it = body.get("item") or {}
                iid = str(patch_it.get("item_id") or "")
                idx = next((i for i, x in enumerate(items) if x["item_id"] == iid), -1)
                if idx < 0:
                    return _err(KBError("NOT_FOUND", f"条目 {iid} 不存在"), 404)
                items[idx] = {**items[idx], **patch_it, "item_id": iid, "origin": "user_edited"}
            elif op == "delete":
                iid = str(body.get("item_id") or "")
                items = [x for x in items if x["item_id"] != iid]
            elif op == "reorder":
                order = [str(x) for x in (body.get("item_ids") or [])]
                by_id = {x["item_id"]: x for x in items}
                reordered = [by_id[k] for k in order if k in by_id]
                for x in items:
                    if x["item_id"] not in set(order):
                        reordered.append(x)
                items = reordered
            else:
                return _err(KBError("INVALID_INPUT", f"未知草稿操作 {op!r}"))

            ver = int(draft.get("version") or 1) + 1
            draft["items"] = items
            draft["version"] = ver
            jsonio.write_json(dp, draft)
            meta["draft_version"] = ver
            meta["updated_at"] = now_iso()
            jsonio.write_json(mp, meta)
        return JSONResponse({"ok": True, "data": {"artifact_id": aid, "version": ver}})

    async def submit_practice_answer(req: Request) -> JSONResponse:
        """Daemon-persisted interactive quiz grading (Iron Law 1: zero localStorage state)."""
        body = await req.json()
        aid = str(body.get("artifact_id") or "")
        action = str(body.get("action") or "answer")  # answer | reset | self_check
        with ws.lock:
            adir = ws.artifact_dir(aid)
            draft = jsonio.read_json(adir / "draft.json")
            if not draft:
                return _err(KBError("NOT_FOUND", f"题库 {aid} 不存在"), 404)
            sp = adir / "practice_session.json"
            if action == "reset":
                sess = {"schema_version": SCHEMA_VERSION, "artifact_id": aid, "answers": {}, "updated_at": now_iso()}
                jsonio.write_json(sp, sess)
                return JSONResponse({"ok": True, "data": sess})

            sess = jsonio.read_json(sp) or {"schema_version": SCHEMA_VERSION, "artifact_id": aid, "answers": {}}
            iid = str(body.get("item_id") or "")
            item = next((x for x in (draft.get("items") or []) if x["item_id"] == iid), None)
            if not item:
                return _err(KBError("NOT_FOUND", f"题目 {iid} 不存在"), 404)

            user_ans = str(body.get("user_answer") or "").strip()
            itype = item["type"]
            correct_ans = str(item.get("answer") or "")
            is_correct: bool | None = None
            if action == "self_check":
                is_correct = bool(body.get("is_correct"))
            elif itype == "true_false":
                is_correct = grade_true_false(user_ans, correct_ans)
            elif itype in ("single_choice", "multiple_choice"):
                norm_u = "".join(sorted(set(ch for ch in user_ans.upper() if "A" <= ch <= "H")))
                is_correct = bool(norm_u) and norm_u == correct_ans
            elif itype == "fill_blank":
                is_correct = matches_fill_blank(user_ans, correct_ans)

            sess.setdefault("answers", {})[iid] = {
                "user_answer": user_ans,
                "is_correct": is_correct,
                "submitted": True,
                "updated_at": now_iso(),
            }
            sess["updated_at"] = now_iso()
            jsonio.write_json(sp, sess)
        return JSONResponse({"ok": True, "data": sess})

    # ---------------- Review Confirmation & Settings ----------------
    async def confirm_review(req: Request) -> JSONResponse:
        body = await req.json()
        rid = body.get("review_id")
        if not rid:
            proj = ws.load_project()
            rid = proj.get("active_review_id")
        if not rid:
            return _err(KBError("NOT_FOUND", "当前没有待确认的审阅会话"), 404)
        try:
            diff = state.engine.confirm_review_from_studio_or_force(str(rid))
            return JSONResponse(
                {
                    "ok": True,
                    "data": {
                        "diff": diff,
                        "continue_prompt": "已保存，请回到对话输入'继续'",
                    },
                }
            )
        except KBError as e:
            return _err(e)

    async def save_slot_from_studio(req: Request) -> JSONResponse:
        body = await req.json()
        slot_id = str(body.get("slot_id") or "")
        api_key_plain = body.pop("api_key_input", None)
        if api_key_plain and str(api_key_plain).strip():
            ref_name = f"kf_{slot_id}"
            store_secret(ref_name, str(api_key_plain).strip())
            body["api_key_ref"] = ref_name
        env = state.engine.dispatch("kb_configure_slot", body)
        return JSONResponse(env, status_code=200 if env.get("ok") else 400)

    async def dismiss_onboarding(_req: Request) -> JSONResponse:
        p = _ui_prefs_path()
        prefs = jsonio.read_json(p, {}) or {}
        prefs["onboarding_dismissed"] = True
        jsonio.write_json(p, prefs, add_schema=False)
        return JSONResponse({"ok": True, "data": {"onboarding_dismissed": True}})

    async def studio_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        state.ws_clients.add(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            state.ws_clients.discard(websocket)

    async def serve_studio_spa(req: Request) -> Response:
        sub = req.path_params.get("path") or ""
        if sub:
            cand = (static_dir / sub).resolve()
            try:
                cand.relative_to(static_dir.resolve())
                if cand.exists() and cand.is_file():
                    mime, _ = mimetypes.guess_type(str(cand))
                    return FileResponse(str(cand), media_type=mime or "application/octet-stream")
            except ValueError:
                return JSONResponse({"ok": False}, status_code=403)
        index_p = static_dir / "index.html"
        if index_p.exists():
            return FileResponse(str(index_p), media_type="text/html; charset=utf-8")
        return HTMLResponse("<h1>KnowledgeForge Studio</h1><p>Static bundle not built.</p>", status_code=200)

    return [
        Route("/api/studio/bootstrap", bootstrap, methods=["GET"]),
        Route("/api/studio/chunk", chunk_lookup, methods=["GET"]),
        Route("/api/studio/asset-file/{doc_id}/{filename}", asset_file, methods=["GET"]),
        Route("/api/studio/export-file/{artifact_id}/{subpath:path}", export_preview_file, methods=["GET"]),
        Route("/api/studio/sources/role", update_source_role, methods=["POST"]),
        Route("/api/studio/assets/toggle-exclude", toggle_asset_exclude, methods=["POST"]),
        Route("/api/studio/assets/vlm-reread", vlm_reread_asset, methods=["POST"]),
        Route("/api/studio/assets/review-redraw", review_redrawn_asset, methods=["POST"]),
        Route("/api/studio/tree/patch", patch_tree_by_user, methods=["POST"]),
        Route("/api/studio/pinned", create_pinned_request, methods=["POST"]),
        Route("/api/studio/artifact/blueprint", update_blueprint_by_user, methods=["POST"]),
        Route("/api/studio/artifact/draft", update_draft_by_user, methods=["POST"]),
        Route("/api/studio/practice", submit_practice_answer, methods=["POST"]),
        Route("/api/studio/review/confirm", confirm_review, methods=["POST"]),
        Route("/api/studio/slots", save_slot_from_studio, methods=["POST"]),
        Route("/api/studio/onboarding-dismiss", dismiss_onboarding, methods=["POST"]),
        WebSocketRoute("/ws", studio_ws),
        Route("/studio", serve_studio_spa, methods=["GET"]),
        Route("/studio/", serve_studio_spa, methods=["GET"]),
        Route("/studio/{path:path}", serve_studio_spa, methods=["GET"]),
    ]
