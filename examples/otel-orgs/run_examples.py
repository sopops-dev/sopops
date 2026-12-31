"""Run and verify all three repeatable local example orgs against a disposable SopOps instance.

Examples:
    python examples/otel-orgs/run_examples.py                   # run full verification and exit
    python examples/otel-orgs/run_examples.py --serve           # verify and keep UI running on :8586
    python examples/otel-orgs/run_examples.py --port 8590 --dir /tmp/opencode/otel-orgs-out
    python examples/otel-orgs/run_examples.py --clean           # delete examples/otel-orgs/out
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from fake_models import OtelExamplesModels
from pipecat_pickup import build_span, run_pipecat_pickup_scenario, send_otlp_traces
from retell_bridge import RetellBridge, SignatureError, sign_retell_payload
from sopops_server import Sop, Store, create_app
from sopops_server.ai.lm import set_ai
from sopops_server.auth import access
from sopops_server.jobs import Jobs

DEFAULT_PORT = 8586
DEFAULT_OUT = HERE / "out"
OWNER_ACCOUNT = {
    "email": "demo@example.com",
    "name": "Example Owner",
    "password": "password123",
}
WEBHOOK_SECRET = "example-retell-webhook-secret-local-only"
SOPS_DIR = HERE / "sops"
HARBOR_LANE_SOPS = REPO / "examples" / "walkthrough" / "onboarding" / "sops"
FIXTURES_PATH = HERE / "fixtures" / "maple_returns_webhooks.json"


def read_sop_files(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def _sync_csrf(http: Any) -> None:
    csrf = http.cookies.get(access.CSRF_COOKIE)
    if csrf:
        http.headers[access.CSRF_HEADER] = csrf


def _assert_ok(res: Any, label: str) -> Any:
    if res.status_code >= 400:
        raise RuntimeError(f"{label} failed ({res.status_code}): {res.text[:500]}")
    return res.json() if res.content else None


def _set_primary_platform(admin: Any, choice: str) -> dict[str, Any]:
    """Set the org's primary platform, compatible with both `{primary}` and legacy `{platforms}`."""
    res = admin.patch("/v1/org/platforms", json={"primary": choice})
    if res.status_code == 422:
        legacy = "other" if choice == "otel" else choice
        res = admin.patch("/v1/org/platforms", json={"platforms": [legacy]})
    return _assert_ok(res, f"PATCH /v1/org/platforms ({choice})")


def _seed_and_publish(admin: Any, workspace: str, sops_root: Path, note: str) -> int:
    files = read_sop_files(sops_root)
    _assert_ok(
        admin.put(
            f"/v1/workspaces/{workspace}/files",
            json={"files": files, "author": "examples", "note": note},
        ),
        f"PUT files ({workspace})",
    )
    rel = _assert_ok(
        admin.post(
            f"/v1/workspaces/{workspace}/releases",
            json={"author": "examples", "note": note},
        ),
        f"POST release ({workspace})",
    )
    return int(rel["release"]["number"])


def _create_ingest_token(admin: Any, workspace: str, name: str) -> str:
    got = _assert_ok(
        admin.post(f"/v1/workspaces/{workspace}/tokens", json={"name": name, "scopes": ["ingest"]}),
        f"POST ingest token ({workspace})",
    )
    return str(got["token"])


def _wait_checked(admin: Any, workspace: str, external_ids: list[str], timeout_s: float = 15.0) -> dict[str, dict[str, Any]]:
    deadline = time.monotonic() + timeout_s
    while True:
        items = _assert_ok(admin.get(f"/v1/workspaces/{workspace}/sessions"), f"GET sessions ({workspace})")["items"]
        by_ext = {s["external_id"]: s for s in items}
        if all(ext in by_ext and by_ext[ext]["status"] == "checked" for ext in external_ids):
            return {
                ext: _assert_ok(admin.get(f"/v1/workspaces/{workspace}/sessions/{by_ext[ext]['id']}"), f"GET session {ext}")
                for ext in external_ids
            }
        if time.monotonic() > deadline:
            snapshot = {ext: by_ext.get(ext, {}).get("status") for ext in external_ids}
            raise TimeoutError(f"Sessions did not reach 'checked' in {workspace}: {snapshot}")
        time.sleep(0.1)


def verify_all_orgs(admin: Any, ingest: Any) -> dict[str, Any]:
    """Seed Harbor Lane, Northwind Retail, and Maple Returns and verify every capture path."""
    # 1. Create the owner account (auth enabled) and sync CSRF.
    signed_in = _assert_ok(
        admin.post("/v1/auth/password/first-account", json=OWNER_ACCOUNT),
        "POST /v1/auth/password/first-account",
    )
    _sync_csrf(admin)

    orgs: dict[str, dict[str, Any]] = {}

    # 2. Harbor Lane · LiveKit
    hl = _assert_ok(admin.post("/v1/org/setup", json={"team": "Harbor Lane"}), "POST /v1/org/setup (Harbor Lane)")
    hl_ws = hl["workspace"]
    hl_org_id = hl["org"]["id"]
    _set_primary_platform(admin, "livekit")
    hl_release = _seed_and_publish(admin, hl_ws, HARBOR_LANE_SOPS, "Seed Harbor Lane LiveKit example")
    hl_token = _create_ingest_token(admin, hl_ws, "Harbor Lane LiveKit ingest")
    orgs["harbor_lane"] = {"org_id": hl_org_id, "workspace": hl_ws, "release": hl_release, "token": hl_token}

    # Verify native LiveKit session ingest & SOP check on Harbor Lane.
    lk_payload = {
        "platform": "livekit",
        "external_id": "lk-harbor-lane-001",
        "agent": "bayleaf-bistro",
        "release": hl_release,
        "channel": "voice",
        "started_at": "2026-11-15T15:00:00Z",
        "ended_at": "2026-11-15T15:00:25Z",
        "turns": [
            {"role": "user", "text": "Hi, my daughter has a peanut allergy. What does the allergen list say about the pasta?", "offset_s": 0.5},
            {"role": "agent", "text": "Thanks for letting me know it is a peanut allergy for your daughter. Let me check the allergen list.", "offset_s": 4.0},
            {"role": "tool", "text": "lookup_allergens", "name": "lookup_allergens", "call_id": "hl_tc_1", "offset_s": 7.0},
            {"role": "agent", "text": "The allergen list shows no peanuts listed for the pasta, though all dishes are prepared in a shared kitchen.", "offset_s": 10.0},
        ],
        "tool_calls": [
            {
                "name": "lookup_allergens",
                "call_id": "hl_tc_1",
                "arguments": {"item": "pasta", "allergen": "peanut"},
                "result": {"contains_peanut": False, "shared_kitchen": True},
                "offset_s": 7.0,
            }
        ],
    }
    res = ingest.post(
        f"/v1/workspaces/{hl_ws}/sessions",
        json=lk_payload,
        headers={"Authorization": f"Bearer {hl_token}"},
    )
    assert res.status_code == 201, f"Harbor Lane LiveKit ingest failed: {res.status_code} {res.text}"
    hl_sessions = _wait_checked(admin, hl_ws, ["lk-harbor-lane-001"])
    assert hl_sessions["lk-harbor-lane-001"]["result"] == "followed"

    # 3. Northwind Retail · Pipecat (OTLP/HTTP Protobuf + gzip)
    nw = _assert_ok(admin.post("/v1/orgs", json={"name": "Northwind Retail"}), "POST /v1/orgs (Northwind Retail)")
    nw_ws = nw["workspace"]
    nw_org_id = nw["org"]["id"]
    _set_primary_platform(admin, "otel")
    nw_release = _seed_and_publish(admin, nw_ws, SOPS_DIR / "northwind-retail", "Seed Northwind Retail SOPs")
    nw_token = _create_ingest_token(admin, nw_ws, "Northwind Pipecat OTLP ingest")
    orgs["northwind_retail"] = {"org_id": nw_org_id, "workspace": nw_ws, "release": nw_release, "token": nw_token}

    pipecat_report = run_pipecat_pickup_scenario(
        ingest,
        nw_ws,
        nw_token,
        reader_http=admin,
        release=nw_release,
    )
    assert pipecat_report.open_status_seen == "open"
    assert pipecat_report.tool_merged_arguments == {"order_number": "NW-4821"}
    assert pipecat_report.tool_merged_result["status"] == "ready"
    assert pipecat_report.retry_turn_count_before == pipecat_report.retry_turn_count_after
    assert pipecat_report.retry_tool_count_before == pipecat_report.retry_tool_count_after == 1

    nw_sessions = _wait_checked(admin, nw_ws, ["nw-pipecat-call-001", "nw-pipecat-call-002"])
    nw_call_1 = nw_sessions["nw-pipecat-call-001"]
    nw_call_2 = nw_sessions["nw-pipecat-call-002"]
    assert nw_call_1["result"] == "followed"
    assert nw_call_2["result"] == "deviated"
    assert nw_call_1["metadata"]["voice_platform"] == "pipecat"
    assert nw_call_1["tool_call_count"] == 1
    assert nw_call_2["tool_call_count"] == 0
    assert all("NW-9902" not in t["text"] for t in nw_call_1["turns"])
    assert all("NW-4821" not in t["text"] for t in nw_call_2["turns"])

    # 4. Maple Returns · Retell AI (webhook bridge -> OTLP logs + final canonical POST)
    mr = _assert_ok(admin.post("/v1/orgs", json={"name": "Maple Returns"}), "POST /v1/orgs (Maple Returns)")
    mr_ws = mr["workspace"]
    mr_org_id = mr["org"]["id"]
    _set_primary_platform(admin, "otel")
    mr_release = _seed_and_publish(admin, mr_ws, SOPS_DIR / "maple-returns", "Seed Maple Returns SOPs")
    mr_token = _create_ingest_token(admin, mr_ws, "Maple Retell bridge ingest")
    orgs["maple_returns"] = {"org_id": mr_org_id, "workspace": mr_ws, "release": mr_release, "token": mr_token}

    fixtures = json.loads(FIXTURES_PATH.read_text())
    bridge = RetellBridge(
        workspace=mr_ws,
        ingest_token=mr_token,
        webhook_secret=WEBHOOK_SECRET,
        http=ingest,
        default_release=mr_release,
    )

    # Verify HMAC signature check rejects tampered signatures before any data flows.
    sample_raw = json.dumps(fixtures["calls"]["live_followed"]["events"][0]).encode("utf-8")
    try:
        bridge.handle_webhook(sample_raw, "v=1763222400000,d=deadbeef")
    except SignatureError:
        pass
    else:
        raise AssertionError("RetellBridge accepted an invalid HMAC signature!")

    # Call A: live transcript_updated (with repeat turns) -> call_ended canonical replacement.
    live_events = fixtures["calls"]["live_followed"]["events"]
    r1 = bridge.handle_webhook(
        json.dumps(live_events[0]).encode("utf-8"),
        sign_retell_payload(json.dumps(live_events[0]), WEBHOOK_SECRET, 1763222405000),
    )
    assert r1.action == "otel_logs" and r1.status_code == 200 and r1.emitted_count == 3

    live_list = _assert_ok(admin.get(f"/v1/workspaces/{mr_ws}/sessions"), "GET live Maple session")["items"]
    assert len(live_list) == 1 and live_list[0]["status"] == "open"

    r2 = bridge.handle_webhook(
        json.dumps(live_events[1]).encode("utf-8"),
        sign_retell_payload(json.dumps(live_events[1]), WEBHOOK_SECRET, 1763222415000),
    )
    assert r2.action == "otel_logs" and r2.status_code == 200 and r2.emitted_count == 2  # delta only!

    r3 = bridge.handle_webhook(
        json.dumps(live_events[2]).encode("utf-8"),
        sign_retell_payload(json.dumps(live_events[2]), WEBHOOK_SECRET, 1763222425000),
    )
    assert r3.action == "final_post" and r3.status_code == 200 and r3.updated is True

    # Call B: call_analyzed only (no live events ever arrived) -> post-call-only fallback.
    postonly_ev = fixtures["calls"]["postonly_deviated"]["events"][0]
    r4 = bridge.handle_webhook(
        json.dumps(postonly_ev).encode("utf-8"),
        sign_retell_payload(json.dumps(postonly_ev), WEBHOOK_SECRET, 1763222520000),
    )
    assert r4.action == "final_post" and r4.status_code == 201 and r4.created is True

    mr_sessions = _wait_checked(admin, mr_ws, ["retell_call_live_001", "retell_call_postonly_002"])
    mr_live = mr_sessions["retell_call_live_001"]
    mr_post = mr_sessions["retell_call_postonly_002"]
    assert mr_live["result"] == "followed"
    assert mr_live["metadata"]["voice_platform"] == "retell"
    assert any("return label" in t["text"] for t in mr_live["turns"])
    assert mr_post["result"] == "deviated"

    # 5. Workspace token isolation: Northwind's token must be refused (401) on Maple's endpoints.
    dummy_span = build_span(
        name="stt",
        trace_id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        span_id="aaaaaaaaaaaaaaaa",
        start_s=0,
        end_s=1,
        base_ns=1763222600_000_000_000,
        attributes={"sopops.session_id": "cross-ws-test", "transcript": "hello", "is_final": True},
    )
    cross_trace = send_otlp_traces(ingest, mr_ws, nw_token, [dummy_span])
    cross_logs = ingest.post(
        f"/v1/workspaces/{mr_ws}/otel/v1/logs",
        json={"resourceLogs": []},
        headers={"Authorization": f"Bearer {nw_token}"},
    )
    cross_sess = ingest.post(
        f"/v1/workspaces/{mr_ws}/sessions",
        json={"platform": "otel", "external_id": "cross-ws-test", "turns": [{"role": "user", "text": "hi"}]},
        headers={"Authorization": f"Bearer {nw_token}"},
    )
    assert cross_trace.status_code == 401, f"Expected 401 on cross-workspace traces, got {cross_trace.status_code}"
    assert cross_logs.status_code == 401, f"Expected 401 on cross-workspace logs, got {cross_logs.status_code}"
    assert cross_sess.status_code == 401, f"Expected 401 on cross-workspace sessions, got {cross_sess.status_code}"

    # Switch back to Northwind Retail so a human opening the UI lands on an OTel org first.
    _assert_ok(admin.put("/v1/auth/org", json={"org_id": nw_org_id}), "PUT /v1/auth/org")

    return {
        "owner": signed_in["user"]["email"],
        "orgs": {k: {fk: fv for fk, fv in v.items() if fk != "token"} for k, v in orgs.items()},
        "results": {
            "harbor_lane": {"lk-harbor-lane-001": hl_sessions["lk-harbor-lane-001"]["result"]},
            "northwind_retail": {
                "nw-pipecat-call-001": nw_call_1["result"],
                "nw-pipecat-call-002": nw_call_2["result"],
            },
            "maple_returns": {
                "retell_call_live_001": mr_live["result"],
                "retell_call_postonly_002": mr_post["result"],
            },
        },
        "checks_verified": [
            "live_open_status",
            "late_tool_result_merge",
            "retry_deduplication",
            "concurrent_call_separation",
            "retell_hmac_verification",
            "retell_delta_otlp_logs",
            "retell_final_post_replacement",
            "retell_postonly_fallback",
            "workspace_token_isolation",
            "harbor_lane_livekit_compatibility",
        ],
    }


def _wait_healthz(base_url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base_url}/healthz", timeout=1.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    raise TimeoutError(f"Disposable SopOps server did not become ready at {base_url}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Local port (default {DEFAULT_PORT}).")
    parser.add_argument("--dir", type=Path, default=DEFAULT_OUT, help=f"Output/DB directory (default {DEFAULT_OUT}).")
    parser.add_argument("--serve", action="store_true", help="Keep the local server running after verification.")
    parser.add_argument("--clean", action="store_true", help="Remove the output directory and exit.")
    args = parser.parse_args()

    out_dir: Path = args.dir.resolve()
    if args.clean:
        if out_dir.exists():
            shutil.rmtree(out_dir)
            print(f"Removed {out_dir}")
        else:
            print(f"Nothing to clean at {out_dir}")
        return

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "otel-orgs.db"

    os.environ["SOPOPS_AUTH_REQUIRED"] = "1"
    os.environ["SOPOPS_LOGIN_PROVIDERS"] = "password"
    os.environ["SOPOPS_OPEN_SIGNUP"] = "1"
    os.environ["SOPOPS_CHECK_MODE"] = "review"

    sop = Sop()
    if not sop.binary:
        sys.exit("sop binary not found: install sop or set SOP_BIN")

    store = Store(f"sqlite:///{db_path}", sop)
    ai = OtelExamplesModels()
    set_ai(ai)
    app = create_app(store, Jobs(store, use_hatchet=False, ai=ai))

    config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{args.port}"
    try:
        _wait_healthz(base_url)
        with (
            httpx.Client(base_url=base_url, timeout=30.0) as admin,
            httpx.Client(base_url=base_url, timeout=30.0) as ingest,
        ):
            summary = verify_all_orgs(admin, ingest)
        (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(json.dumps(summary, indent=2))
        print(f"\nVerified all 3 orgs cleanly against {base_url} (DB: {db_path}).")
        if args.serve:
            print(f"UI ready at {base_url} — sign in as {OWNER_ACCOUNT['email']} / {OWNER_ACCOUNT['password']}")
            print("Press Ctrl+C to stop.")
            while thread.is_alive():
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
