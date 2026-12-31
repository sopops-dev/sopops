"""Tests for the repeatable OpenTelemetry example orgs (Northwind Retail · Pipecat, Maple Returns · Retell AI)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import SOP_BIN, fresh_db_url
from sopops_server import Sop, Store, create_app
from sopops_server.ai.lm import set_ai
from sopops_server.jobs import Jobs

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples" / "otel-orgs"
if str(EXAMPLES_DIR) not in sys.path:
    sys.path.insert(0, str(EXAMPLES_DIR))

from fake_models import OtelExamplesModels
from pipecat_pickup import build_span, run_pipecat_pickup_scenario, send_otlp_traces
from retell_bridge import (
    RETELL_SIGNATURE_HEADER,
    RetellBridge,
    SignatureError,
    create_bridge_app,
    sign_retell_payload,
)
from run_examples import FIXTURES_PATH, SOPS_DIR, read_sop_files, verify_all_orgs

SECRET = "test-retell-secret-local"


@pytest.fixture
def example_app(tmp_path, monkeypatch):
    monkeypatch.setenv("SOPOPS_CHECK_MODE", "review")
    ai = OtelExamplesModels()
    set_ai(ai)
    store = Store(fresh_db_url(tmp_path, "otel_examples.db"), Sop(SOP_BIN))
    app = create_app(store, Jobs(store, use_hatchet=False, ai=ai))
    return app


@pytest.fixture
def example_client(example_app):
    with TestClient(example_app) as client:
        yield client


def _seed_workspace(client: TestClient, workspace: str, sops_dir: Path) -> str:
    files = read_sop_files(sops_dir)
    res = client.put(f"/v1/workspaces/{workspace}/files", json={"files": files, "author": "test"})
    assert res.status_code == 200, res.text
    rel = client.post(f"/v1/workspaces/{workspace}/releases", json={"author": "test", "note": "release 1"})
    assert rel.status_code == 200 and rel.json()["release"]["number"] == 1
    tok = client.post(f"/v1/workspaces/{workspace}/tokens", json={"name": f"{workspace}-ingest", "scopes": ["ingest"]})
    assert tok.status_code == 201
    return tok.json()["token"]


def _session_by_external_id(client: TestClient, workspace: str, external_id: str) -> dict:
    items = client.get(f"/v1/workspaces/{workspace}/sessions").json()["items"]
    match = next(s for s in items if s["external_id"] == external_id)
    return client.get(f"/v1/workspaces/{workspace}/sessions/{match['id']}").json()


@pytest.mark.parametrize("project", ["northwind-retail", "maple-returns"])
def test_example_sop_projects_validate_cleanly(project: str):
    project_dir = SOPS_DIR / project
    proc = subprocess.run(
        [SOP_BIN, "validate", "--json", "-C", str(project_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"sop validate failed for {project}: {proc.stdout} {proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["valid"] is True
    assert payload["issues"] == []

    compiled = Sop(SOP_BIN).compile(read_sop_files(project_dir))
    assert compiled.valid is True


def test_northwind_pipecat_otlp_live_merge_dedup_concurrent_and_checks(example_client: TestClient):
    ws = "northwind-retail"
    token = _seed_workspace(example_client, ws, SOPS_DIR / "northwind-retail")

    report = run_pipecat_pickup_scenario(example_client, ws, token, release=1)

    # 1. Live open status before close
    assert report.open_status_seen == "open"

    # 2. Late tool result merged cleanly into the same lookup_order tool call
    assert report.tool_merged_arguments == {"order_number": "NW-4821"}
    assert report.tool_merged_result == {
        "order_number": "NW-4821",
        "status": "ready",
        "pickup_location": "North Entrance Counter, Bay 3",
    }

    # 3. Retry deduplication left turn & tool call counts unchanged
    assert report.retry_turn_count_before == report.retry_turn_count_after
    assert report.retry_tool_count_before == report.retry_tool_count_after == 1

    # 4. Concurrent calls stayed separate and triggered SOP checks on close
    call_1 = _session_by_external_id(example_client, ws, "nw-pipecat-call-001")
    call_2 = _session_by_external_id(example_client, ws, "nw-pipecat-call-002")

    assert call_1["status"] == "checked"
    assert call_1["result"] == "followed"
    assert call_1["agent_id"] == "pickup-desk"
    assert call_1["metadata"]["voice_platform"] == "pipecat"
    assert call_1["tool_call_count"] == 1
    assert call_1["tool_calls"][0]["name"] == "lookup_order"
    assert call_1["tool_calls"][0]["arguments"] == {"order_number": "NW-4821"}
    assert call_1["tool_calls"][0]["result"]["status"] == "ready"
    assert all("NW-9902" not in t["text"] for t in call_1["turns"])

    assert call_2["status"] == "checked"
    assert call_2["result"] == "deviated"
    assert call_2["agent_id"] == "pickup-desk"
    assert call_2["tool_call_count"] == 0
    assert all("NW-4821" not in t["text"] for t in call_2["turns"])
    check_2 = next(c for c in call_2["checks"] if c["procedure_id"] == "pickup-order-lookup")
    assert check_2["result"] == "deviated"
    assert any(r["status"] == "skipped" and "lookup_order" in r["reason"].lower() for r in check_2["rules"])


def test_maple_retell_bridge_signature_delta_replacement_and_postonly(example_client: TestClient):
    ws = "maple-returns"
    token = _seed_workspace(example_client, ws, SOPS_DIR / "maple-returns")
    fixtures = json.loads(FIXTURES_PATH.read_text())

    bridge = RetellBridge(
        workspace=ws,
        ingest_token=token,
        webhook_secret=SECRET,
        http=example_client,
        default_release=1,
    )

    live_events = fixtures["calls"]["live_followed"]["events"]
    ev1_bytes = json.dumps(live_events[0]).encode("utf-8")

    # 1. HMAC signature verification rejects missing, malformed, bad digest, and wrong secret
    with pytest.raises(SignatureError):
        bridge.handle_webhook(ev1_bytes, None)
    with pytest.raises(SignatureError):
        bridge.handle_webhook(ev1_bytes, "not-a-valid-header")
    with pytest.raises(SignatureError):
        bridge.handle_webhook(ev1_bytes, "v=1763222405000,d=" + ("0" * 64))
    with pytest.raises(SignatureError):
        bridge.handle_webhook(ev1_bytes, sign_retell_payload(ev1_bytes, "wrong-secret", 1763222405000))

    # Also verify the optional FastAPI webhook wrapper returns 401 on invalid signature
    with TestClient(create_bridge_app(bridge)) as bridge_http:
        bad = bridge_http.post("/webhooks/retell", content=ev1_bytes, headers={RETELL_SIGNATURE_HEADER: "v=1,d=bad"})
        assert bad.status_code == 401
        missing = bridge_http.post("/webhooks/retell", content=ev1_bytes)
        assert missing.status_code == 401

    # 2. First transcript_updated opens live session via OTLP logs
    r1 = bridge.handle_webhook(ev1_bytes, sign_retell_payload(ev1_bytes, SECRET, 1763222405000))
    assert r1.action == "otel_logs" and r1.status_code == 200 and r1.emitted_count == 3
    live_session = _session_by_external_id(example_client, ws, "retell_call_live_001")
    assert live_session["status"] == "open"
    assert live_session["platform"] == "otel"
    assert live_session["metadata"]["voice_platform"] == "retell"
    assert live_session["tool_call_count"] == 1
    assert live_session["tool_calls"][0]["arguments"] == {"order_id": "MR-7104", "item": "jacket"}
    assert live_session["tool_calls"][0].get("result") is None

    # Re-sending identical transcript_updated emits nothing (delta = 0)
    r1_dup = bridge.handle_webhook(ev1_bytes, sign_retell_payload(ev1_bytes, SECRET, 1763222406000))
    assert r1_dup.action == "noop" and r1_dup.emitted_count == 0

    # 3. Second transcript_updated resends prior 3 entries + 2 new -> only 2 new records emitted
    ev2_bytes = json.dumps(live_events[1]).encode("utf-8")
    r2 = bridge.handle_webhook(ev2_bytes, sign_retell_payload(ev2_bytes, SECRET, 1763222415000))
    assert r2.action == "otel_logs" and r2.status_code == 200 and r2.emitted_count == 2
    live_after_ev2 = _session_by_external_id(example_client, ws, "retell_call_live_001")
    assert live_after_ev2["status"] == "open"
    assert live_after_ev2["tool_call_count"] == 1
    assert live_after_ev2["tool_calls"][0]["result"]["eligible"] is True

    # 4. call_ended posts canonical finished session under same external_id, replacing the live copy
    ev3_bytes = json.dumps(live_events[2]).encode("utf-8")
    r3 = bridge.handle_webhook(ev3_bytes, sign_retell_payload(ev3_bytes, SECRET, 1763222425000))
    assert r3.action == "final_post" and r3.status_code == 200 and r3.updated is True
    assert r3.session_id == live_session["id"]

    final_live = _session_by_external_id(example_client, ws, "retell_call_live_001")
    assert final_live["status"] == "checked"
    assert final_live["result"] == "followed"
    assert final_live["agent_id"] == "returns-line"
    assert any("return label" in t["text"] for t in final_live["turns"])

    # 5. call_analyzed-only fallback (no prior transcript_updated) creates & checks session -> deviated
    postonly_ev = fixtures["calls"]["postonly_deviated"]["events"][0]
    ev4_bytes = json.dumps(postonly_ev).encode("utf-8")
    r4 = bridge.handle_webhook(ev4_bytes, sign_retell_payload(ev4_bytes, SECRET, 1763222520000))
    assert r4.action == "final_post" and r4.status_code == 201 and r4.created is True

    postonly = _session_by_external_id(example_client, ws, "retell_call_postonly_002")
    assert postonly["status"] == "checked"
    assert postonly["platform"] == "otel"
    assert postonly["agent_id"] == "returns-line"
    assert postonly["result"] == "deviated"
    check_post = next(c for c in postonly["checks"] if c["procedure_id"] == "return-authorization")
    assert check_post["result"] == "deviated"
    assert any(r["kind"] == "never" and r["status"] == "violated" for r in check_post["rules"])

    # 6. Retell's live `transcript_updated` delivers `transcript_with_tool_calls` at the top level of the payload
    top_level_ev = {
        "event": "transcript_updated",
        "call": {"call_id": "retell_call_toplevel_003", "agent_id": "agent_maple_returns_01", "start_timestamp": 1763222600000},
        "transcript_with_tool_calls": [
            {"role": "agent", "content": "Hi, welcome to Maple Returns.", "words": [{"start": 0.2}]},
            {"role": "user", "content": "I want to return order MR-900.", "words": [{"start": 2.1}]},
        ],
    }
    ev5_bytes = json.dumps(top_level_ev).encode("utf-8")
    r5 = bridge.handle_webhook(ev5_bytes, sign_retell_payload(ev5_bytes, SECRET, 1763222603000))
    assert r5.action == "otel_logs" and r5.status_code == 200 and r5.emitted_count == 2
    live_top = _session_by_external_id(example_client, ws, "retell_call_toplevel_003")
    assert live_top["status"] == "open" and live_top["turn_count"] == 2


def test_workspace_token_isolation(example_client: TestClient):
    nw_token = _seed_workspace(example_client, "northwind-retail", SOPS_DIR / "northwind-retail")
    mr_token = _seed_workspace(example_client, "maple-returns", SOPS_DIR / "maple-returns")

    span = build_span(
        name="stt",
        trace_id="0123456789abcdef0123456789abcdef",
        span_id="0123456789abcdef",
        start_s=0.0,
        end_s=1.0,
        base_ns=1763222400_000_000_000,
        attributes={"sopops.session_id": "cross-ws-check", "transcript": "Hello", "is_final": True},
    )

    # Northwind token rejected on Maple OTLP traces, OTLP logs, and sessions endpoints
    assert send_otlp_traces(example_client, "maple-returns", nw_token, [span]).status_code == 401
    assert (
        example_client.post(
            "/v1/workspaces/maple-returns/otel/v1/logs",
            json={"resourceLogs": []},
            headers={"Authorization": f"Bearer {nw_token}"},
        ).status_code
        == 401
    )
    assert (
        example_client.post(
            "/v1/workspaces/maple-returns/sessions",
            json={"platform": "otel", "external_id": "cross-ws-check", "turns": [{"role": "user", "text": "Hi"}]},
            headers={"Authorization": f"Bearer {nw_token}"},
        ).status_code
        == 401
    )

    # Maple token rejected on Northwind OTLP traces endpoint
    assert send_otlp_traces(example_client, "northwind-retail", mr_token, [span]).status_code == 401


def test_end_to_end_multi_org_verification_with_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("SOPOPS_AUTH_REQUIRED", "1")
    monkeypatch.setenv("SOPOPS_LOGIN_PROVIDERS", "password")
    monkeypatch.setenv("SOPOPS_OPEN_SIGNUP", "1")
    monkeypatch.setenv("SOPOPS_CHECK_MODE", "review")

    ai = OtelExamplesModels()
    set_ai(ai)
    store = Store(fresh_db_url(tmp_path, "multi_org.db"), Sop(SOP_BIN))
    app = create_app(store, Jobs(store, use_hatchet=False, ai=ai))

    with TestClient(app) as admin, TestClient(app) as ingest:
        summary = verify_all_orgs(admin, ingest)

    assert summary["results"] == {
        "harbor_lane": {"lk-harbor-lane-001": "followed"},
        "northwind_retail": {
            "nw-pipecat-call-001": "followed",
            "nw-pipecat-call-002": "deviated",
        },
        "maple_returns": {
            "retell_call_live_001": "followed",
            "retell_call_postonly_002": "deviated",
        },
    }
    assert "workspace_token_isolation" in summary["checks_verified"]
