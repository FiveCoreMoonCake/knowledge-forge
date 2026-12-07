"""Phase 5 deterministic checks:
1) Media asset ingestion (.mp4 + sidecar .srt timestamps, .wav audio) into searchable chunks & usable_for='courseware_media'.
2) `courseware` polymorphic interactive artifact: blueprint validation, pass/fail cases for every page_type Linter rule,
   XSS sanitization, embedded Exameow-compatible quiz checkpoint linkage, and BOTH `offline` (single-file data URI +
   CSP zero-CDN + portable `_media/` bundle mode) and `cdn` (lightweight online KaTeX CDN + https external media) HTML5 compilers.
3) Multi-provider `tts_synthesizer` optional slot via `kb_synthesize_speech` against local mock server:
   - OpenAI-compatible `/v1/audio/speech` (Bearer auth + JSON)
   - Azure Cognitive Services Speech `/cognitiveservices/v1` (`Ocp-Apim-Subscription-Key` + W3C SSML XML + HTTP 429 retry)
   with CNY per-1k-chars ledger accounting and automatic binding into compiled HTML5 narration tracks."""

from __future__ import annotations

import asyncio
import io
import json
import re
import struct
import wave
from pathlib import Path

import docx
import httpx
import pytest
from PIL import Image, ImageDraw

from knowledge_forge.core import jsonio
from knowledge_forge.daemon import DaemonState, create_app
from knowledge_forge.secrets_store import store_secret
from knowledge_forge.workspace import Workspace
from tests.helpers.mock_openai_server import MockOpenAIServer

pytestmark = pytest.mark.p5


def _make_sample_course_files(raw_dir: Path) -> None:
    # 1. Textbook DOCX with figure
    doc = docx.Document()
    doc.add_heading("第1章 TCP 三次握手与状态变迁", level=1)
    doc.add_paragraph(
        "客户端发送 SYN=1, seq=x 进入 SYN-SENT 状态；服务端回复 SYN=1, ACK=1, ack=x+1 进入 SYN-RCVD；客户端再回 ACK=1, ack=y+1 后双方进入 ESTABLISHED。"
    )
    im = Image.new("RGB", (300, 180), (238, 242, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([15, 15, 285, 165], outline=(79, 70, 229), width=3)
    d.text((55, 80), "TCP 3-Way Handshake", fill=(30, 27, 75))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    buf.seek(0)
    doc.add_picture(buf, width=docx.shared.Inches(2.8))
    doc.add_paragraph("图 1-1 TCP 三次握手报文交互时序图")
    doc.save(str(raw_dir / "tcp_handshake.docx"))

    # 2. Official lab video (.mp4 minimal valid ftyp box) + sidecar .srt subtitle
    mp4_stub = (
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        b"\x00\x00\x00\x08free"
    )
    (raw_dir / "wireshark_lab.mp4").write_bytes(mp4_stub)
    (raw_dir / "wireshark_lab.srt").write_text(
        "1\n00:00:05,000 --> 00:00:18,000\n抓包演示可见第 1 个报文标志位 SYN 置 1 且未携带应用层载荷。\n\n"
        "2\n00:00:19,000 --> 00:00:32,000\n第 2 个报文同时置位 SYN 与 ACK 将确认号加一返回客户端。\n",
        encoding="utf-8",
    )

    # 3. Official pre-recorded narration audio (.wav)
    wbuf = io.BytesIO()
    with wave.open(wbuf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"".join(struct.pack("<h", 500) for _ in range(200)))
    (raw_dir / "teacher_intro.wav").write_bytes(wbuf.getvalue())


def _extract_embedded_courseware_json(html_text: str) -> dict:
    m = re.search(
        r'<script id="kf-courseware-data" type="application/json">([\s\S]*?)</script>',
        html_text,
    )
    assert m is not None, "Missing embedded kf-courseware-data JSON script block"
    return json.loads(m.group(1))


def test_courseware_media_ingestion_linter_rules_and_dual_mode_html_export(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KB_USER_HOME", str(tmp_path / "kf_home_p5"))
    pdir = tmp_path / "p5_courseware_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    _make_sample_course_files(raw)

    ws = Workspace(pdir)
    state = DaemonState(ws, token="p5_tok", port=18951)
    state.engine.studio_enabled = True
    eng = state.engine

    assert eng.dispatch("kb_init", {"title": "计算机网络富媒体互动微课"})["ok"]
    ing = eng.dispatch(
        "kb_ingest",
        {
            "files": [
                {"path": "raw_materials/tcp_handshake.docx", "role": "primary_backbone"},
                {"path": "raw_materials/wireshark_lab.mp4", "role": "detail_reference"},
                {"path": "raw_materials/teacher_intro.wav", "role": "detail_reference"},
            ]
        },
    )
    assert ing["ok"]
    docs = {d["file_name"]: d["doc_id"] for d in ing["data"]["documents"]}
    docx_id = docs["tcp_handshake.docx"]
    mp4_id = docs["wireshark_lab.mp4"]
    wav_id = docs["teacher_intro.wav"]

    # Verify video + sidecar SRT timestamps were parsed into searchable chunks & media asset metadata
    fig_asset = ws.assets_meta(docx_id)[0]
    vid_asset = ws.assets_meta(mp4_id)[0]
    aud_asset = ws.assets_meta(wav_id)[0]
    assert fig_asset["kind"] == "figure" and "courseware_visual" in fig_asset["usable_for"]
    assert vid_asset["kind"] == "video" and vid_asset["usable_for"] == ["courseware_media"]
    assert aud_asset["kind"] == "audio" and aud_asset["usable_for"] == ["courseware_media"]
    vid_chunk = ws.chunks(mp4_id)[0]
    assert "[5s-18s]" in vid_chunk["text"] and "抓包演示可见第 1 个报文标志位 SYN 置 1" in vid_chunk["text"]

    # Confirm plan including both exam & courseware
    assert eng.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "构建带视频抓包、音频导学、动态分步动画与页内互动练习的 HTML5 课件",
            "scenario_mode": "hybrid",
            "target_audience": "本科生",
            "planned_artifacts": ["exam", "courseware"],
            "plan": {
                "doc_roles": {docx_id: "primary_backbone", mp4_id: "detail_reference", wav_id: "detail_reference"},
                "focus_atom_types": ["mechanism_process", "concept_rule"],
            },
        },
    )["ok"]

    ext = eng.dispatch("kb_run_extraction", {})
    for bid in ext["data"]["pending_batch_ids"]:
        bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
        ch0 = bd["chunks"][0]
        assert eng.dispatch(
            "kb_save_atoms",
            {
                "batch_id": bid,
                "atoms": [
                    {
                        "type": "mechanism_process",
                        "title": f"握手要点_{ch0['chunk_id'][-5:]}",
                        "content": ch0["text"],
                        "source_refs": [
                            {
                                "doc_id": bd["doc_id"],
                                "chunk_ids": [ch0["chunk_id"]],
                                "quotes": [{"chunk_id": ch0["chunk_id"], "text": ch0["text"][:26]}],
                            }
                        ],
                    }
                ],
            },
        )["ok"]

    assert eng.dispatch("kb_build_tree_draft", {})["ok"]
    nid = eng.dispatch("kb_get_tree", {"depth": 2})["data"]["nodes"][0]["node_id"]
    rv_t = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})["data"]["review_id"]
    assert eng.dispatch("kb_collect_feedback", {"review_id": rv_t, "force_confirm": True})["ok"]
    assert eng.dispatch("kb_set_figure_policy", {"policy": "original"})["ok"]

    c_doc = ws.chunks(docx_id)[0]
    ref_doc = [
        {
            "doc_id": docx_id,
            "doc_title": "tcp_handshake.docx",
            "chunk_ids": [c_doc["chunk_id"]],
            "quotes": [{"chunk_id": c_doc["chunk_id"], "text": c_doc["text"][:30]}],
        }
    ]
    ref_vid = [
        {
            "doc_id": mp4_id,
            "doc_title": "wireshark_lab.mp4",
            "chunk_ids": [vid_chunk["chunk_id"]],
            "quotes": [{"chunk_id": vid_chunk["chunk_id"], "text": "抓包演示可见第 1 个报文标志位 SYN 置 1"}],
        }
    ]

    # Build & verify a 3-question Exam artifact for in-slide interactive practice
    bp_ex = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "exam",
            "blueprint": {
                "total_items": 3,
                "cells": [
                    {"node_id": nid, "item_type": "single_choice", "difficulty": "easy", "count": 1},
                    {"node_id": nid, "item_type": "true_false", "difficulty": "easy", "count": 1},
                    {"node_id": nid, "item_type": "fill_blank", "difficulty": "medium", "count": 1},
                ],
                "cross_chapter": {"count": 0, "node_pairs": []},
            },
        },
    )
    exam_id = bp_ex["data"]["artifact_id"]
    rv_ex = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": exam_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_ex, "force_confirm": True})
    st_ex = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": exam_id,
            "mode": "replace",
            "final": True,
            "items": [
                {
                    "item_id": "q_cw_1",
                    "type": "single_choice",
                    "stem": "客户端发出首枚 SYN 报文后进入哪个状态？",
                    "options": [{"key": "A", "text": "SYN-SENT"}, {"key": "B", "text": "SYN-RCVD"}],
                    "answer": "A",
                    "explanation": "发送 SYN=1 后进入 SYN-SENT。",
                    "difficulty": "easy",
                    "node_ids": [nid],
                    "source_refs": ref_doc,
                },
                {
                    "item_id": "q_cw_2",
                    "type": "true_false",
                    "stem": "抓包中第 1 个握手报文 SYN 置 1 且不携带应用层载荷。",
                    "answer": "True",
                    "explanation": "首个 SYN 报文未携带应用层载荷。",
                    "difficulty": "easy",
                    "node_ids": [nid],
                    "source_refs": ref_vid,
                },
                {
                    "item_id": "q_cw_3",
                    "type": "fill_blank",
                    "stem": "三次握手全部完成后通信双方进入 ______ 状态。",
                    "answer": "ESTABLISHED",
                    "explanation": "第三次 ACK 确认后进入 ESTABLISHED。",
                    "difficulty": "medium",
                    "node_ids": [nid],
                    "source_refs": ref_doc,
                },
            ],
        },
    )
    eng.dispatch(
        "kb_mark_verified",
        {
            "artifact_id": exam_id,
            "draft_version": st_ex["data"]["draft_version"],
            "reviewed_item_ids": [s["item_id"] for s in st_ex["data"]["review_samples"]],
        },
    )

    # Save courseware blueprint (9 pages across 2 modules, linked to exam_01)
    bp_cw = eng.dispatch(
        "kb_save_blueprint",
        {
            "kind": "courseware",
            "blueprint": {
                "audience": "计算机本科生",
                "goal": "通过动态图示、抓包录像与互动练习掌握三次握手",
                "theme": "academic_slate",
                "delivery_preference": "both",
                "linked_exam_artifact_id": exam_id,
                "budget": {"unit": "pages", "total": 9},
                "sections": [
                    {"section_id": "m_core", "title": "原理与动态推演", "role": "courseware_module", "node_ids": [nid], "budget": 5},
                    {"section_id": "m_lab", "title": "抓包实操与随堂闯关", "role": "courseware_module", "node_ids": [nid], "budget": 4},
                ],
            },
        },
    )
    assert bp_cw["ok"]
    cw_id = bp_cw["data"]["artifact_id"]
    rv_cw = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": cw_id, "headless": True})["data"]["review_id"]
    eng.dispatch("kb_collect_feedback", {"review_id": rv_cw, "force_confirm": True})

    # -------------------------------------------------------------------------
    # Deterministic Linter FAIL checks across all invalid courseware shapes
    # -------------------------------------------------------------------------
    st_bad = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {
            "artifact_id": cw_id,
            "mode": "replace",
            "final": True,
            "items": [
                # 1. Cover smuggling ungrounded statistic -> STRUCTURE_INVALID
                {"item_id": "bad_cov", "section_id": "m_core", "page_type": "cover", "title": "考试通过率提升 98.6% 的握手课", "node_ids": [], "source_refs": []},
                # 2. Content page without source_refs -> SOURCE_REF_MISSING
                {"item_id": "bad_ref", "section_id": "m_core", "page_type": "reveal_bullets", "title": "无出处页", "bullets": ["无引文"], "node_ids": [nid], "source_refs": []},
                # 3. Stepper with only 1 step -> STRUCTURE_INVALID
                {"item_id": "bad_step", "section_id": "m_core", "page_type": "stepper_process", "title": "步骤不足", "steps": ["只有一步"], "node_ids": [nid], "source_refs": ref_doc},
                # 4. Tabs with only 1 tab -> STRUCTURE_INVALID
                {"item_id": "bad_tab", "section_id": "m_core", "page_type": "interactive_tabs", "title": "标签不足", "tabs": [{"label": "单标签", "content": "内容"}], "node_ids": [nid], "source_refs": ref_doc},
                # 5. Video page with XSS javascript: URL -> STRUCTURE_INVALID
                {"item_id": "bad_xss_url", "section_id": "m_lab", "page_type": "video_lesson", "title": "恶意链接", "external_media_url": "javascript:alert(1)", "node_ids": [nid], "source_refs": ref_vid},
                # 6. Video page binding an audio asset instead of video -> STRUCTURE_INVALID
                {"item_id": "bad_media_kind", "section_id": "m_lab", "page_type": "video_lesson", "title": "错绑音频", "media_asset_id": aud_asset["asset_id"], "node_ids": [nid], "source_refs": ref_vid},
                # 7. Video page with end_sec <= start_sec -> STRUCTURE_INVALID
                {"item_id": "bad_range", "section_id": "m_lab", "page_type": "video_lesson", "title": "时间倒置", "media_asset_id": vid_asset["asset_id"], "start_sec": 20, "end_sec": 10, "node_ids": [nid], "source_refs": ref_vid},
                # 8. Quiz checkpoint referencing non-existent question -> STRUCTURE_INVALID
                {"item_id": "bad_quiz", "section_id": "m_lab", "page_type": "quiz_checkpoint", "title": "错题号", "quiz_item_ids": ["q_missing_404"], "node_ids": [], "source_refs": []},
                # 9. Valid non-cover page alone -> triggers whole-draft STRUCTURE_INVALID ("第 1 页必须为 'cover'")
                {"item_id": "ok_non_cover", "section_id": "m_core", "page_type": "reveal_bullets", "title": "非封面首页", "bullets": ["SYN 握手探路"], "node_ids": [nid], "source_refs": ref_doc},
            ],
        },
    )
    assert st_bad["ok"]
    # All 8 invalid pages were rejected before persistence; only ok_non_cover persisted, AND whole-draft hard_error blocks verification!
    persisted_bad = jsonio.read_json(ws.artifact_dir(cw_id) / "draft.json")["items"]
    assert [x["item_id"] for x in persisted_bad] == ["ok_non_cover"]
    assert not eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": cw_id, "draft_version": st_bad["data"]["draft_version"], "reviewed_item_ids": ["ok_non_cover"]},
    )["ok"]

    # -------------------------------------------------------------------------
    # Stage complete 9-page rich-media interactive courseware (including XSS text probe)
    # -------------------------------------------------------------------------
    valid_pages = [
        {
            "item_id": "cw_p1",
            "section_id": "m_core",
            "page_type": "cover",
            "title": "TCP 三次握手动态互动课件",
            "subtitle": "富媒体动画 · 抓包视频 · 语音导学 · 随堂即练",
            "bullets": ["计算机网络核心微课"],
            "audio_asset_id": aud_asset["asset_id"],
            "speaker_notes": "同学们好，欢迎进入三次握手互动微课。",
            "node_ids": [],
            "source_refs": [],
        },
        {
            "item_id": "cw_p2",
            "section_id": "m_core",
            "page_type": "agenda",
            "title": "课程模块导航",
            "speaker_notes": "本课分为动态原理推演与抓包实操闯关两大模块。",
            "node_ids": [],
            "source_refs": [],
        },
        {
            "item_id": "cw_p3",
            "section_id": "m_core",
            "page_type": "reveal_bullets",
            "animation": "step_click",
            "title": "三次握手核心字段解析",
            "bullets": [
                "第一次握手：客户端发送 SYN=1, seq=x",
                "第二次握手：服务端回复 SYN=1, ACK=1, ack=x+1",
                "第三次握手：客户端回复 ACK=1, ack=y+1 <script>alert('xss')</script>",
            ],
            "speaker_notes": "按空格键逐条展示三次握手的序号确认关系。",
            "node_ids": [nid],
            "source_refs": ref_doc,
        },
        {
            "item_id": "cw_p4",
            "section_id": "m_core",
            "page_type": "stepper_process",
            "animation": "step_click",
            "title": "客户端与服务端状态机分步演进",
            "steps": [
                {"title": "SYN-SENT", "detail": "客户端发出 SYN=1, seq=x 后等待服务端确认"},
                {"title": "SYN-RCVD", "detail": "服务端收到 SYN 并回发 SYN+ACK 后进入同步已接收"},
                {"title": "ESTABLISHED", "detail": "第三次 ACK 抵达后双方正式建立全双工连接"},
            ],
            "speaker_notes": "点击上方步骤胶囊可来回切换查看每个状态触发时机。",
            "node_ids": [nid],
            "source_refs": ref_doc,
        },
        {
            "item_id": "cw_p5",
            "section_id": "m_core",
            "page_type": "figure_spotlight",
            "title": "握手报文时序图聚焦导读",
            "asset_ids": [fig_asset["asset_id"]],
            "bullets": ["点击左侧配图可全屏灯箱放大查看细节"],
            "speaker_notes": "结合图 1-1 观察三次报文往返。",
            "node_ids": [nid],
            "source_refs": ref_doc,
        },
        {
            "item_id": "cw_p6",
            "section_id": "m_lab",
            "page_type": "interactive_tabs",
            "title": "抓包字段与常见问题交互探究",
            "tabs": [
                {"label": "首包特征", "content": "第 1 个报文标志位 SYN 置 1 且未携带应用层载荷。"},
                {"label": "次包确认", "content": "第 2 个报文同时置位 SYN 与 ACK 将确认号加一返回客户端。"},
            ],
            "speaker_notes": "点击两个选项卡对比首包与次包差异。",
            "node_ids": [nid],
            "source_refs": ref_vid,
        },
        {
            "item_id": "cw_p7",
            "section_id": "m_lab",
            "page_type": "video_lesson",
            "title": "Wireshark 真实抓包录像片段精讲",
            "media_asset_id": vid_asset["asset_id"],
            "start_sec": 5,
            "end_sec": 18,
            "bullets": ["重点观察 5s~18s 区间内首枚 SYN 报文的标志位"],
            "speaker_notes": "点击片段按钮直接跳到第 5 秒，播放到 18 秒自动暂停。",
            "node_ids": [nid],
            "source_refs": ref_vid,
        },
        {
            "item_id": "cw_p8",
            "section_id": "m_lab",
            "page_type": "video_lesson",
            "title": "在线拓展公开课视频（测试离线/CDN双模式兼容）",
            "external_media_url": "https://example.org/courses/tcp_ext_demo.mp4",
            "bullets": ["在线 CDN 版可直接流式播放，纯离线版自动安全降级提示"],
            "speaker_notes": "对比离线自包含模式与轻量在线模式的行为差异。",
            "node_ids": [nid],
            "source_refs": ref_doc,
        },
        {
            "item_id": "cw_p9",
            "section_id": "m_lab",
            "page_type": "quiz_checkpoint",
            "title": "随堂互动闯关测验（当场判分）",
            "quiz_item_ids": ["q_cw_1", "q_cw_2", "q_cw_3"],
            "speaker_notes": "请同学们在页面上直接点选和填空完成三道随堂检测。",
            "node_ids": [],
            "source_refs": [],
        },
    ]

    st_ok = eng.dispatch(
        "kb_lint_and_stage_artifact",
        {"artifact_id": cw_id, "mode": "replace", "final": True, "items": valid_pages},
    )
    assert st_ok["ok"]
    assert st_ok["data"]["findings"] == []
    assert st_ok["data"]["passed_count"] == 9
    samples = [s["item_id"] for s in st_ok["data"]["review_samples"]]
    assert eng.dispatch(
        "kb_mark_verified",
        {"artifact_id": cw_id, "draft_version": st_ok["data"]["draft_version"], "reviewed_item_ids": samples},
    )["ok"]

    # 1) Compile BOTH pure offline self-contained `html`, lightweight online `html_cdn`, and handout `md`!
    exp_both = eng.dispatch(
        "kb_compile_export",
        {"artifact_id": cw_id, "formats": ["html", "html_cdn", "md"]},
    )
    assert exp_both["ok"]
    by_fmt = {e["format"]: e for e in exp_both["data"]["exports"]}

    # Verify OFFLINE single-file self-contained HTML
    offline_html_path = ws.root / by_fmt["html"]["file_rel_path"]
    offline_txt = offline_html_path.read_text(encoding="utf-8")
    assert by_fmt["html"]["delivery_mode"] == "offline"
    assert by_fmt["html"]["bundled_media"] is False  # Small assets inlined as data: URIs into single .html!
    assert "Content-Security-Policy" in offline_txt
    assert "https://cdn.jsdelivr.net" not in offline_txt
    assert "<script>alert('xss')</script>" not in offline_txt  # XSS payload safely escaped as \u003cscript\u003e!

    offline_data = _extract_embedded_courseware_json(offline_txt)
    assert len(offline_data["pages"]) == 9
    assert offline_data["pages"][0]["narration_uri"].startswith("data:audio/wav;base64,")
    assert offline_data["pages"][4]["images"][0].startswith("data:image/png;base64,")
    assert offline_data["pages"][6]["media_uri"].startswith("data:video/mp4;base64,")
    assert offline_data["pages"][6]["start_sec"] == 5 and offline_data["pages"][6]["end_sec"] == 18
    # External URL blocked cleanly in strict offline mode
    assert offline_data["pages"][7]["media_uri"] is None
    assert "纯离线自包含模式" in offline_data["pages"][7]["offline_media_notice"]
    # Embedded interactive quiz items + inherited verbatim textbook provenance
    assert len(offline_data["pages"][8]["quiz_items"]) == 3
    assert "SYN=1" in offline_data["pages"][8]["provenance_quotes"]

    # Verify CDN lightweight online HTML
    cdn_html_path = ws.root / by_fmt["html_cdn"]["file_rel_path"]
    cdn_txt = cdn_html_path.read_text(encoding="utf-8")
    assert by_fmt["html_cdn"]["delivery_mode"] == "cdn"
    assert by_fmt["html_cdn"]["bundled_media"] is True
    assert "https://cdn.jsdelivr.net/npm/katex" in cdn_txt
    cdn_data = _extract_embedded_courseware_json(cdn_txt)
    assert cdn_data["pages"][6]["media_uri"].startswith("./cw_01.cdn_media/")
    assert cdn_data["pages"][7]["media_uri"] == "https://example.org/courses/tcp_ext_demo.mp4"

    # Verify forced portable bundle mode for offline (`bundle_media=True`)
    exp_bundled = eng.dispatch(
        "kb_compile_export",
        {"artifact_id": cw_id, "formats": ["html"], "bundle_media": True},
    )
    assert exp_bundled["ok"] and exp_bundled["data"]["exports"][0]["bundled_media"] is True
    assert (ws.root / exp_bundled["data"]["exports"][0]["media_dir_rel_path"]).is_dir()

    # Verify Studio preview endpoint & traversal protection
    async def _check_studio_preview():
        app = create_app(state)
        auth_hdr = {"Authorization": f"Bearer {state.token}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:18951",
            headers=auth_hdr,
        ) as client:
            boot = (await client.get("/api/studio/bootstrap")).json()["data"]
            cw_art = next(a for a in boot["artifacts"] if a["meta"]["artifact_id"] == cw_id)
            assert "cw_01.html" in cw_art["exported_html_files"]
            assert "cw_01.cdn.html" in cw_art["exported_html_files"]
            r_ok = await client.get(f"/api/studio/export-file/{cw_id}/cw_01.html")
            assert r_ok.status_code == 200 and "kf-courseware-data" in r_ok.text
            r_escape = await client.get(f"/api/studio/export-file/{cw_id}/%2e%2e/artifact.json")
            assert r_escape.status_code == 403

    asyncio.run(_check_studio_preview())


def test_multi_provider_tts_openai_and_azure_speech_ssml_synthesis(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KB_USER_HOME", str(tmp_path / "kf_home_tts"))
    pdir = tmp_path / "p5_tts_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    _make_sample_course_files(raw)

    with MockOpenAIServer() as mock_srv:
        mock_srv.expected_bearer = "tts-secret-key-888"
        store_secret("kf_tts_synthesizer", "tts-secret-key-888")

        ws = Workspace(pdir)
        state = DaemonState(ws, token="p5_tts_tok", port=18952)
        eng = state.engine

        assert eng.dispatch("kb_init", {"title": "有声互动微课 TTS 联调"})["ok"]
        ing = eng.dispatch("kb_ingest", {"files": [{"path": "raw_materials/tcp_handshake.docx", "role": "primary_backbone"}]})
        docx_id = ing["data"]["documents"][0]["doc_id"]
        c1 = ws.chunks(docx_id)[0]

        eng.dispatch(
            "kb_confirm_plan",
            {
                "user_intent_summary": "生成配音互动课件",
                "scenario_mode": "hybrid",
                "target_audience": "本科生",
                "planned_artifacts": ["courseware"],
                "plan": {"doc_roles": {docx_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
            },
        )
        ext = eng.dispatch("kb_run_extraction", {})
        for bid in ext["data"]["pending_batch_ids"]:
            bd = eng.dispatch("kb_get_batch", {"batch_id": bid})["data"]
            ch0 = bd["chunks"][0]
            eng.dispatch(
                "kb_save_atoms",
                {
                    "batch_id": bid,
                    "atoms": [
                        {
                            "type": "concept_rule",
                            "title": "三次握手定义",
                            "content": ch0["text"],
                            "source_refs": [{"doc_id": docx_id, "chunk_ids": [ch0["chunk_id"]], "quotes": [{"chunk_id": ch0["chunk_id"], "text": ch0["text"][:25]}]}],
                        }
                    ],
                },
            )
        eng.dispatch("kb_build_tree_draft", {})
        nid = eng.dispatch("kb_get_tree", {"depth": 2})["data"]["nodes"][0]["node_id"]
        rv_t = eng.dispatch("kb_open_review", {"stage": "knowledge_tree", "headless": True})["data"]["review_id"]
        eng.dispatch("kb_collect_feedback", {"review_id": rv_t, "force_confirm": True})

        bp = eng.dispatch(
            "kb_save_blueprint",
            {
                "kind": "courseware",
                "blueprint": {
                    "audience": "本科生",
                    "goal": "掌握三次握手",
                    "budget": {"unit": "pages", "total": 2},
                    "sections": [{"section_id": "s1", "title": "核心", "role": "courseware_module", "node_ids": [nid], "budget": 2}],
                },
            },
        )
        cw_id = bp["data"]["artifact_id"]
        rv_bp = eng.dispatch("kb_open_review", {"stage": "artifact_blueprint", "artifact_id": cw_id, "headless": True})["data"]["review_id"]
        eng.dispatch("kb_collect_feedback", {"review_id": rv_bp, "force_confirm": True})

        st = eng.dispatch(
            "kb_lint_and_stage_artifact",
            {
                "artifact_id": cw_id,
                "mode": "replace",
                "final": True,
                "items": [
                    {
                        "item_id": "p_cov",
                        "section_id": "s1",
                        "page_type": "cover",
                        "title": "TCP 有声互动课",
                        "speaker_notes": "第一页封面由 OpenAI 兼容 TTS 接口合成语音。",
                        "node_ids": [],
                        "source_refs": [],
                    },
                    {
                        "item_id": "p_body",
                        "section_id": "s1",
                        "page_type": "reveal_bullets",
                        "title": "握手报文确认规律",
                        "bullets": ["客户端发 SYN=1 进入 SYN-SENT", "服务端回 SYN=1 & ACK=1"],
                        "speaker_notes": "第二页正文含特殊符号 <SYN & ACK> 由 Azure Speech 神经语音合成。",
                        "node_ids": [nid],
                        "source_refs": [{"doc_id": docx_id, "chunk_ids": [c1["chunk_id"]], "quotes": [{"chunk_id": c1["chunk_id"], "text": c1["text"][:25]}]}],
                    },
                ],
            },
        )
        assert st["ok"]

        # 1. Configure OpenAI-compatible TTS and synthesize page 1 (`p_cov`)
        assert eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "tts_synthesizer",
                "mode": "openai_compatible",
                "base_url": mock_srv.base_url,
                "model": "tts-1-hd",
                "voice": "nova",
                "api_key_ref": "kf_tts_synthesizer",
                "price_per_1k_chars_cny": 0.10,
            },
        )["ok"]
        syn_oai = eng.dispatch(
            "kb_synthesize_speech",
            {"artifact_id": cw_id, "item_ids": ["p_cov"]},
        )
        assert syn_oai["ok"] and syn_oai["data"]["synthesized_count"] == 1
        oai_req = next(r for r in mock_srv.requests if r["path"].endswith("/audio/speech"))
        assert oai_req["body"]["voice"] == "nova"
        assert "OpenAI 兼容 TTS" in oai_req["body"]["input"]

        # 2. Switch `tts_synthesizer` to Azure Cognitive Services Speech (`azure_speech`) + inject 1 HTTP 429 retry
        azure_base = mock_srv.base_url.rsplit("/v1", 1)[0]
        assert eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "tts_synthesizer",
                "mode": "azure_speech",
                "base_url": azure_base,
                "azure_region": "eastasia",
                "voice": "zh-CN-XiaoxiaoNeural",
                "api_key_ref": "kf_tts_synthesizer",
                "price_per_1k_chars_cny": 0.20,
            },
        )["ok"]
        mock_srv.rate_limit_count = 1
        # Omit item_ids -> automatically synthesizes ONLY `p_body` (since `p_cov` already has `tts_audio_rel_path`!)
        syn_az = eng.dispatch(
            "kb_synthesize_speech",
            {"artifact_id": cw_id, "rate": 1.15},
        )
        assert syn_az["ok"] and syn_az["data"]["synthesized_count"] == 1
        assert syn_az["data"]["items"][0]["item_id"] == "p_body"

        az_reqs = [r for r in mock_srv.requests if r["path"].endswith("/cognitiveservices/v1")]
        assert len(az_reqs) == 2  # 1 HTTP 429 retry + 1 HTTP 200 success!
        assert az_reqs[-1]["azure_key"] == "tts-secret-key-888"
        assert "application/ssml+xml" in az_reqs[-1]["content_type"]
        ssml_sent = az_reqs[-1]["body"]["ssml"]
        assert "zh-CN-XiaoxiaoNeural" in ssml_sent
        assert "rate='+15%'" in ssml_sent
        assert "&lt;SYN &amp; ACK&gt;" in ssml_sent  # XML entities safely escaped inside SSML!

        # Verify CNY ledger recorded both TTS calls accurately
        usage = [u for u in jsonio.read_jsonl(ws.p("ledger", "usage.jsonl")) if u["slot_id"] == "tts_synthesizer"]
        assert len(usage) == 2
        assert {u["provider"] for u in usage} == {"openai_compatible", "azure_speech"}
        assert all(u["chars_count"] > 0 and u["estimated_cost_cny"] > 0 for u in usage)

        # Verify compiled offline HTML embeds both synthesized audio tracks ready for Auto-Play Micro-Lecture
        eng.dispatch(
            "kb_mark_verified",
            {"artifact_id": cw_id, "draft_version": st["data"]["draft_version"], "reviewed_item_ids": [s["item_id"] for s in st["data"]["review_samples"]]},
        )
        exp = eng.dispatch("kb_compile_export", {"artifact_id": cw_id, "formats": ["html"]})
        assert exp["ok"]
        cw_json = _extract_embedded_courseware_json((ws.root / exp["data"]["exports"][0]["file_rel_path"]).read_text(encoding="utf-8"))
        assert cw_json["pages"][0]["narration_uri"].startswith("data:audio/")
        assert cw_json["pages"][1]["narration_uri"].startswith("data:audio/")
