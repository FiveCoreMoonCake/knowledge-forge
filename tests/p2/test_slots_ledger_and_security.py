"""Phase 2 deterministic checks: 4-slot router against local mock OpenAI service
(timeout, rate-limit 429, malformed JSON, quote-repair, CNY cost ledger, secrets isolation, outbound minimization)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from knowledge_forge.engine import KBEngine
from knowledge_forge.secrets_store import store_secret
from knowledge_forge.slots import SlotRouter
from knowledge_forge.workspace import Workspace
from tests.helpers.mock_openai_server import MockOpenAIServer

pytestmark = pytest.mark.p2


def _make_textbook_and_ppt_and_sample(raw_dir: Path) -> None:
    (raw_dir / "outline_slides.md").write_text(
        "# 第1章 传输可靠性机制\n\n## 1.1 差错检测与重传\n\n发送端采用循环冗余校验（CRC）检测帧差错，超时未收到确认帧则重传。\n\n"
        "# 第2章 拥塞控制阶段\n\n## 2.1 慢启动与拥塞避免\n\n慢启动每经过一个 RTT 将拥塞窗口翻倍，达到阈值 ssthresh 后改为线性增长。",
        encoding="utf-8",
    )
    (raw_dir / "textbook_detail.md").write_text(
        "# 第1章 传输可靠性机制\n\n## 1.1 差错检测与重传\n\n除奇偶校验外，CRC 生成多项式可检出突发比特错误；停止等待协议只需 1 比特序号区分重复帧。\n\n"
        "# 第2章 拥塞控制阶段\n\n## 2.1 慢启动与拥塞避免\n\n快重传在收到 3 个重复 ACK 时立即重发丢失报文段，并将 ssthresh 设为当前 cwnd 的一半。",
        encoding="utf-8",
    )
    (raw_dir / "past_exam_sample.md").write_text(
        "# 往年真题样卷\n\n1. 在慢启动阶段，若初始 cwnd=1 MSS，经过 3 个无丢包 RTT 后 cwnd 为多少？",
        encoding="utf-8",
    )


def test_slot_router_mode_a_faults_ledger_and_security(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KB_DISABLE_KEYRING", "1")
    pdir = tmp_path / "p2_slots_proj"
    raw = pdir / "raw_materials"
    raw.mkdir(parents=True)
    _make_textbook_and_ppt_and_sample(raw)

    ws = Workspace(pdir)
    eng = KBEngine(ws, studio_enabled=False)
    router = SlotRouter(ws, request_timeout_s=0.4, max_retries=2)
    eng.slot_router = router

    assert eng.dispatch("kb_init", {"title": "Slot Routing Test"})["ok"]

    # Store secret via secrets_store (must NOT enter .kb/)
    secret_val = "sk-local-mock-super-secret-998877"
    where = store_secret("kf_batch_extractor", secret_val)
    assert where in ("os_keyring", "credentials_file")

    with MockOpenAIServer() as mock_srv:
        mock_srv.expected_bearer = secret_val

        # Configure batch_extractor (Slot 2) with CNY pricing
        cfg_res = eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "batch_extractor",
                "mode": "openai_compatible",
                "base_url": mock_srv.base_url,
                "model": "mock-fast-extractor",
                "api_key_ref": "kf_batch_extractor",
                "concurrency": 4,
                "price_per_mtok_cny": {"input": 2.0, "output": 6.0},
            },
        )
        assert cfg_res["ok"], cfg_res

        # Spec 7 #7: kb_status MUST disclose external base_url and NEVER expose secret_val
        st = eng.dispatch("kb_status", {})
        assert st["ok"]
        assert mock_srv.base_url in st["data"].get("external_data_notice", "")
        assert secret_val not in json.dumps(st)

        # Ingest 3 heterogeneous docs (backbone + detail + style_sample)
        ing = eng.dispatch(
            "kb_ingest",
            {
                "files": [
                    {"path": "raw_materials/outline_slides.md", "role": "primary_backbone"},
                    {"path": "raw_materials/textbook_detail.md", "role": "detail_reference"},
                    {"path": "raw_materials/past_exam_sample.md", "role": "style_sample"},
                ]
            },
        )
        assert ing["ok"]
        docs = {d["file_name"]: d["doc_id"] for d in ing["data"]["documents"]}

        assert eng.dispatch(
            "kb_confirm_plan",
            {
                "user_intent_summary": "多源教材+课件提取并生成共现知识树",
                "scenario_mode": "teaching_exam",
                "target_audience": "本科生",
                "planned_artifacts": ["exam"],
                "plan": {
                    "doc_roles": {
                        docs["outline_slides.md"]: "primary_backbone",
                        docs["textbook_detail.md"]: "detail_reference",
                        docs["past_exam_sample.md"]: "style_sample",
                    },
                    "focus_atom_types": ["concept_rule", "contrast_conflict"],
                },
            },
        )["ok"]

        # Inject transient faults BEFORE running Mode A:
        # - 1 HTTP 429 rate-limit (recovered via Retry-After backoff)
        # - 1 malformed non-JSON reply (recovered via JSON repair retry)
        # - 1 non-substring quote (caught by Atom Linter & recovered via quote repair retry!)
        mock_srv.rate_limit_count = 1
        mock_srv.malformed_json_count = 1
        mock_srv.bad_quote_once = True

        ext = eng.dispatch("kb_run_extraction", {})
        assert ext["ok"], ext
        # Mode A automatically runs concurrent pool AND triggers kb_build_tree_draft -> stage is TREE_DRAFTED!
        assert ws.stage() == "TREE_DRAFTED"
        assert ext["data"]["batches_failed"] == 0
        assert ext["data"]["batches_done"] >= 3

        # Check multi-source co-occurrence badge (cross_source_count == 2) & style_profile from style_sample!
        tree = eng.dispatch("kb_get_tree", {"depth": 3})["data"]
        assert tree.get("style_profile", {}).get("question_tone") == "严谨案例情境式设问"
        assert any(n["cross_source_count"] >= 2 for n in tree["nodes"])

        # Spec 7 #7 Outbound Data Minimization: inspect EVERY request received by mock_srv!
        assert len(mock_srv.requests) >= 4
        username = os.environ.get("USERNAME") or ""
        for req in mock_srv.requests:
            raw_sent = json.dumps(req["body"], ensure_ascii=False)
            assert str(pdir) not in raw_sent
            assert "raw_materials" not in raw_sent
            if len(username) >= 3:
                assert username not in raw_sent

        # Verify ZERO plaintext secret anywhere inside .kb/ directory!
        for f in (pdir / ".kb").rglob("*"):
            if f.is_file():
                content = f.read_bytes().decode("utf-8", errors="ignore")
                assert secret_val not in content, f"Secret leaked into {f}"

        # Test permanent timeout & permanent 429 rate-limit error handling on Slot 3 (vision_reader) & Slot 4 (embedding)
        # Create a synthetic image asset on outline_slides.md
        from PIL import Image
        import io
        from knowledge_forge.core.ids import asset_id as compute_asset_id
        from knowledge_forge.core import jsonio

        d0 = docs["outline_slides.md"]
        im = Image.new("RGB", (160, 100), (200, 220, 240))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_b = buf.getvalue()
        aid = compute_asset_id(d0, png_b)
        fname = aid.split("#", 1)[1] + ".png"
        adir = ws.doc_dir(d0) / "assets"
        adir.mkdir(parents=True, exist_ok=True)
        (adir / fname).write_bytes(png_b)
        jsonio.write_json(
            adir / "assets_meta.json",
            {
                "schema_version": "2.2",
                "assets": [
                    {
                        "asset_id": aid,
                        "doc_id": d0,
                        "kind": "chart",
                        "file_rel_path": f".kb/sources/{d0}/assets/{fname}",
                        "caption_text": "图 2-1 cwnd 变化",
                        "context_excerpt": "",
                        "usable_for": ["exam_stem"],
                        "origin": "source",
                    }
                ],
            },
        )

        store_secret("kf_vision_reader", secret_val)
        eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "vision_reader",
                "mode": "openai_compatible",
                "base_url": mock_srv.base_url,
                "model": "mock-vlm",
                "api_key_ref": "kf_vision_reader",
                # Deliberately omit price_per_mtok_cny -> estimated_cost_cny must be None!
            },
        )

        # 1) Inject timeout > 0.4s -> must raise SLOT_UNAVAILABLE
        mock_srv.timeout_sleep_s = 0.7
        with pytest.raises(Exception) as exc_timeout:
            router.read_asset_with_vlm(aid)
        assert "SLOT_UNAVAILABLE" in str(exc_timeout.value)
        mock_srv.timeout_sleep_s = 0.0

        # 2) Inject permanent 429 (> max_retries) -> must raise SLOT_UNAVAILABLE
        mock_srv.rate_limit_count = 10
        with pytest.raises(Exception) as exc_429:
            router.read_asset_with_vlm(aid)
        assert "SLOT_UNAVAILABLE" in str(exc_429.value)
        mock_srv.rate_limit_count = 0

        # 3) Normal VLM read -> populates vlm_description & logs images_count=1 with estimated_cost_cny=None!
        desc = router.read_asset_with_vlm(aid)
        assert "cwnd" in desc
        assert ws.assets_meta(d0)[0]["vlm_description"] == desc

        # 4) Slot 4 external embedding -> logs embedding usage
        store_secret("kf_embedding", secret_val)
        eng.dispatch(
            "kb_configure_slot",
            {
                "slot_id": "embedding",
                "mode": "openai_compatible",
                "base_url": mock_srv.base_url,
                "model": "mock-embed",
                "api_key_ref": "kf_embedding",
                "price_per_mtok_cny": {"input": 0.5, "output": 0.0},
            },
        )
        efn = router.get_embed_fn()
        assert efn is not None
        vecs = efn(["慢启动", "拥塞避免"])
        assert vecs.shape == (2, 64)

        # Also record a host-delegated unmetered call & verify ledger summary rules (Iron Law 4)
        eng._record_host_usage("orchestrator", "tree_review")
        summary = router.summarize_ledger()
        # batch_extractor has CNY price: 200*2/1e6 + 100*6/1e6 = 0.001 CNY per call
        be_sum = summary["slots"]["batch_extractor"]
        assert be_sum["estimated_cost_cny"] is not None and be_sum["estimated_cost_cny"] > 0
        # vision_reader has NO price configured -> estimated_cost_cny MUST be None!
        vr_sum = summary["slots"]["vision_reader"]
        assert vr_sum["estimated_cost_cny"] is None and vr_sum["images_count"] == 1
        # orchestrator is host unmetered -> NEVER shown as ¥0; must say 宿主套餐内 & 无法计量!
        or_sum = summary["slots"]["orchestrator"]
        assert or_sum["estimated_cost_cny"] is None
        assert "宿主套餐内" in or_sum["display_text"] and "无法计量" in or_sum["display_text"]
        assert "¥0" not in or_sum["display_text"]
