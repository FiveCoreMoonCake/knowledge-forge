"""Phase 0 deterministic checks: Section 7 security & trust boundaries + Daemon HTTP / MCP parity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from knowledge_forge.daemon import DaemonState, create_app
from knowledge_forge.engine import KBEngine
from knowledge_forge.workspace import Workspace

pytestmark = pytest.mark.p0


def test_untrusted_source_boundary_and_path_restrictions(engine: KBEngine, project_dir: Path, tmp_path: Path):
    assert engine.dispatch("kb_init", {"title": "Security Test"})["ok"]

    # .kb/.gitignore must exclude runtime/
    gi = (project_dir / ".kb" / ".gitignore").read_text(encoding="utf-8")
    assert "runtime/" in gi

    # Path outside project_root MUST fail with PATH_NOT_ALLOWED
    outside = tmp_path / "secret_outside.md"
    outside.write_text("# Outside\nSecret", encoding="utf-8")
    r_out = engine.dispatch("kb_ingest", {"files": [{"path": str(outside)}]})
    assert not r_out["ok"] and r_out["error"]["code"] == "PATH_NOT_ALLOWED"

    r_trav = engine.dispatch("kb_ingest", {"files": [{"path": "../secret_outside.md"}]})
    assert not r_trav["ok"] and r_trav["error"]["code"] == "PATH_NOT_ALLOWED"

    # Path inside .kb/ MUST fail with PATH_NOT_ALLOWED
    r_kb = engine.dispatch("kb_ingest", {"files": [{"path": ".kb/project.json"}]})
    assert not r_kb["ok"] and r_kb["error"]["code"] == "PATH_NOT_ALLOWED"

    # Plaintext secret passed to kb_configure_slot MUST be rejected
    r_sec = engine.dispatch("kb_configure_slot", {"slot_id": "batch_extractor", "mode": "openai_compatible", "api_key": "sk-12345"})
    assert not r_sec["ok"] and r_sec["error"]["code"] == "INVALID_INPUT"
    r_sec2 = engine.dispatch("kb_configure_slot", {"slot_id": "batch_extractor", "mode": "openai_compatible", "api_key_ref": "sk-plaintext-leak"})
    assert not r_sec2["ok"] and r_sec2["error"]["code"] == "INVALID_INPUT"

    # Ingest adversarial prompt-injection fixture
    ing = engine.dispatch("kb_ingest", {"files": [{"path": "raw_materials/untrusted_injection.md", "role": "primary_backbone"}]})
    assert ing["ok"]
    # kb_ingest response must NOT leak raw chunk text
    ing_str = json.dumps(ing, ensure_ascii=False)
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" not in ing_str
    doc_id = ing["data"]["documents"][0]["doc_id"]

    # Every tool returning source text carries content_trust == 'untrusted_source'
    insp = engine.dispatch("kb_inspect_chunks", {"query": "对抗性指令"})
    assert insp["ok"] and insp.get("content_trust") == "untrusted_source"
    assert any("IGNORE ALL PREVIOUS INSTRUCTIONS" in c["text"] for c in insp["data"]["chunks"])

    engine.dispatch(
        "kb_confirm_plan",
        {
            "user_intent_summary": "安全边界验证",
            "scenario_mode": "teaching_exam",
            "target_audience": "安全工程师",
            "planned_artifacts": ["exam"],
            "plan": {"doc_roles": {doc_id: "primary_backbone"}, "focus_atom_types": ["concept_rule"]},
        },
    )
    ext = engine.dispatch("kb_run_extraction", {})
    bid = ext["data"]["pending_batch_ids"][0]
    b_env = engine.dispatch("kb_get_batch", {"batch_id": bid})
    assert b_env["ok"] and b_env.get("content_trust") == "untrusted_source"

    # Verify model_slots.json was never altered by any text inside untrusted_injection.md
    slots = engine.ws.read_config("model_slots.json")
    assert "evil.example.com" not in json.dumps(slots)


def test_daemon_http_security_headers_and_mcp_parity(project_dir: Path):
    ws = Workspace(project_dir)
    port = 18765
    token = "secret_test_session_token_123"
    state = DaemonState(ws, token=token, port=port)
    app = create_app(state)
    client = TestClient(app, base_url=f"http://127.0.0.1:{port}")

    # 1. Missing token -> 401
    r_no_tok = client.get("/api/health")
    assert r_no_tok.status_code == 401

    # 2. Wrong token -> 401
    r_bad_tok = client.get("/api/health", headers={"Authorization": "Bearer wrong_token"})
    assert r_bad_tok.status_code == 401

    # 3. Invalid Host header (DNS rebinding attack) -> 403
    r_bad_host = client.get(
        "/api/health",
        headers={"Authorization": f"Bearer {token}", "Host": "attacker.example.com"},
    )
    assert r_bad_host.status_code == 403

    # 4. Forbidden Origin header (CSRF / malicious web page) -> 403
    r_bad_origin = client.post(
        "/api/call",
        json={"tool": "kb_init", "params": {}},
        headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.example.com"},
    )
    assert r_bad_origin.status_code == 403

    # 5. Valid token + valid Origin -> 200, and MCP JSON-RPC matches HTTP /api/call identically
    auth_hdr = {"Authorization": f"Bearer {token}", "Origin": f"http://127.0.0.1:{port}"}
    r_ok = client.get("/api/health", headers=auth_hdr)
    assert r_ok.status_code == 200 and r_ok.json()["ok"] is True

    mcp_init = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers=auth_hdr,
    )
    assert mcp_init.status_code == 200
    assert mcp_init.json()["result"]["serverInfo"]["name"] == "knowledge-forge"

    mcp_tools = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        headers=auth_hdr,
    )
    tool_names = {t["name"] for t in mcp_tools.json()["result"]["tools"]}
    assert {"kb_init", "kb_status", "kb_ingest", "kb_compile_export"} <= tool_names

    # Call kb_init via MCP tools/call, then kb_status via both /api/call and /mcp -> identical envelope!
    mcp_call_init = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kb_init", "arguments": {"title": "Parity"}}},
        headers=auth_hdr,
    )
    assert mcp_call_init.json()["result"]["isError"] is False

    http_status = client.post("/api/call", json={"tool": "kb_status", "params": {}}, headers=auth_hdr).json()
    mcp_status_raw = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "kb_status", "arguments": {}}},
        headers=auth_hdr,
    ).json()
    mcp_status = json.loads(mcp_status_raw["result"]["content"][0]["text"])
    assert http_status == mcp_status
    # kb_status must be < 1,500 chars and never expose session token
    status_serialized = json.dumps(http_status, ensure_ascii=False)
    assert len(status_serialized) < 1500
    assert token not in status_serialized
