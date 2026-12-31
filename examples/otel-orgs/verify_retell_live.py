"""Run a real live Retell AI web voice call through the Retell -> SopOps OTEL bridge.

Steps:
1. Pulls `RETELL_API_KEY` from AWS Secrets Manager (`sopops/dev/voice-tests`) into memory.
2. Starts a local Retell webhook bridge (`retell_bridge.py`) + temporary `cloudflared` HTTPS quick tunnel.
3. Synthesizes a spoken English caller WAV with `espeak-ng` + `ffmpeg`.
4. Calls Retell `POST /v3/create-web-call` against an existing Retell voice agent with a per-call
   `agent_override.agent.webhook_url` (leaving the saved Retell agent unchanged).
5. Joins the live web call from headless Chromium (`retell-client-js-sdk`) feeding the caller WAV,
   verifies live `transcript_updated` -> OTLP `/otel/v1/logs` (`status == "open"`), ends the call,
   and verifies Retell's signed `call_ended` / `call_analyzed` webhook reconciles the same session
   via canonical `POST /sessions`.

Usage:
    SOP_BIN=/path/to/sop uv run python examples/otel-orgs/verify_retell_live.py \
      --base-url http://127.0.0.1:8496 --workspace retell-live-verify \
      --agent-id <retell_agent_id>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aws_secrets import load_voice_test_secrets  # noqa: E402
from retell_bridge import RETELL_SIGNATURE_HEADER, RetellBridge, SignatureError  # noqa: E402

CLOUDFLARED_BIN = os.environ.get("CLOUDFLARED_BIN", "cloudflared")
PLAYWRIGHT_MODULE = os.environ.get("PLAYWRIGHT_MODULE", "playwright")

CALLER_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Retell Live Call Verifier</title></head>
<body>
<pre id="log">booting</pre>
<script type="module">
import { RetellWebClient } from "https://esm.sh/retell-client-js-sdk@3.0.6";
const logEl = document.getElementById("log");
const events = [];
function log(msg) {
  events.push({ at: Date.now(), msg });
  logEl.textContent = JSON.stringify(events, null, 2);
  console.log("[retell-caller]", msg);
}
window.__retellEvents = events;
window.__retellStatus = "init";
const client = new RetellWebClient();
window.__retellClient = client;
client.on("call_started", () => { window.__retellStatus = "live"; log("call_started"); });
client.on("call_ended", () => { window.__retellStatus = "ended"; log("call_ended"); });
client.on("agent_start_talking", () => log("agent_start_talking"));
client.on("agent_stop_talking", () => log("agent_stop_talking"));
client.on("update", (u) => log("update:" + JSON.stringify(u).slice(0, 200)));
client.on("error", (e) => { window.__retellStatus = "error"; log("error:" + String(e)); });
window.__startRetellCall = async (cfg) => {
  log("starting call " + cfg.call_id);
  await client.startCall({
    callId: cfg.call_id,
    accessToken: cfg.access_token,
    transport: cfg.transport,
    iceServers: cfg.ice_servers,
  });
  log("startCall resolved");
};
window.__stopRetellCall = () => {
  log("stopping call");
  client.stopCall();
};
window.__retellReady = true;
log("ready");
</script>
</body>
</html>
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_caller_wav(out_path: Path, spoken_text: str) -> None:
    raw = out_path.with_suffix(".raw.wav")
    subprocess.run(["espeak-ng", "-s", "145", "-w", str(raw), spoken_text], check=True)
    # 4s silence (let agent greet) -> spoken prompt -> 12s silence (let agent reply)
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-t", "4", "-i", "anullsrc=r=16000:cl=mono",
            "-i", str(raw),
            "-f", "lavfi", "-t", "12", "-i", "anullsrc=r=16000:cl=mono",
            "-filter_complex", "[1:a]aresample=16000,aformat=sample_fmts=s16:channel_layouts=mono[s];[0:a][s][2:a]concat=n=3:v=0:a=1[out]",
            "-map", "[out]", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(out_path),
        ],
        check=True,
    )
    raw.unlink(missing_ok=True)


def _start_tunnel(local_port: int, log_path: Path) -> tuple[subprocess.Popen[str], str]:
    log_file = open(log_path, "w+")
    proc = subprocess.Popen(
        [CLOUDFLARED_BIN, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{local_port}"],
        stdout=log_file,
        stderr=log_file,
        text=True,
    )
    pattern = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    url = None
    for _ in range(80):
        time.sleep(0.25)
        log_file.seek(0)
        text = log_file.read()
        match = pattern.search(text)
        if match:
            url = match.group(0)
            break
        if proc.poll() is not None:
            raise RuntimeError(f"cloudflared exited early:\n{text}")
    if not url:
        proc.terminate()
        raise RuntimeError("timed out waiting for trycloudflare URL")
    # Wait for DNS propagation & HTTPS readiness
    for _ in range(40):
        try:
            r = httpx.get(f"{url}/healthz", timeout=3.0)
            if r.status_code == 200:
                return proc, url
        except Exception:
            time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"tunnel {url} never became reachable")


def _api(base: str, method: str, path: str, body: dict | None = None, token: str | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base.rstrip('/')}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def run_live_retell_call(base_url: str, workspace: str, agent_id: str, token: str | None, spoken_text: str) -> dict[str, Any]:
    retell_key = os.environ.get("RETELL_API_KEY") or load_voice_test_secrets(required=("RETELL_API_KEY",))["RETELL_API_KEY"]
    if not token:
        token = _api(base_url, "POST", f"/v1/workspaces/{workspace}/tokens", {"name": "retell-live-verify", "scopes": ["ingest"]})["token"]

    bridge = RetellBridge(
        workspace=workspace,
        ingest_token=token,
        webhook_secret=retell_key,
        base_url=base_url,
        max_signature_age_ms=5 * 60 * 1000,
    )
    webhook_log: list[dict[str, Any]] = []
    app = FastAPI(title="Retell Live Verification Bridge")

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/caller", response_class=HTMLResponse)
    def caller_page() -> str:
        return CALLER_HTML

    @app.post("/retell/webhook")
    async def retell_webhook(request: Request) -> dict[str, Any]:
        raw = await request.body()
        sig = request.headers.get(RETELL_SIGNATURE_HEADER)
        try:
            res = bridge.handle_webhook(raw, sig)
        except SignatureError as exc:
            webhook_log.append({"event": "signature_error", "error": str(exc)})
            raise HTTPException(status_code=401, detail=str(exc)) from None
        entry = {
            "at": round(time.time(), 3),
            "event": res.event,
            "action": res.action,
            "call_id": res.call_id,
            "emitted_count": res.emitted_count,
            "status_code": res.status_code,
            "session_id": res.session_id,
            "created": res.created,
            "updated": res.updated,
        }
        webhook_log.append(entry)
        print(f"[webhook] {json.dumps(entry)}", flush=True)
        return {"ok": True, "action": res.action}

    bridge_port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=bridge_port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(40):
        try:
            if httpx.get(f"http://127.0.0.1:{bridge_port}/healthz", timeout=1.0).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    with tempfile.TemporaryDirectory(dir="/tmp/opencode", prefix="retell-live-") as tmp:
        tmp_path = Path(tmp)
        wav_path = tmp_path / "caller.wav"
        _make_caller_wav(wav_path, spoken_text)
        tunnel_proc, tunnel_url = _start_tunnel(bridge_port, tmp_path / "cloudflared.log")
        try:
            webhook_url = f"{tunnel_url}/retell/webhook"
            print(f"[retell] tunnel ready: {webhook_url}", flush=True)

            # Create a real Retell web call with per-call webhook override (agent stays untouched)
            create_res = httpx.post(
                "https://api.retellai.com/v3/create-web-call",
                headers={"Authorization": f"Bearer {retell_key}", "Content-Type": "application/json"},
                json={
                    "agent_id": agent_id,
                    "agent_override": {
                        "agent": {
                            "webhook_url": webhook_url,
                            "webhook_events": ["call_started", "transcript_updated", "call_ended", "call_analyzed"],
                        }
                    },
                    "metadata": {"sopops_verification": "live-retell-otel"},
                },
                timeout=20.0,
            )
            if create_res.status_code not in (200, 201):
                raise RuntimeError(f"Retell create-web-call failed ({create_res.status_code}): {create_res.text}")
            call_data = create_res.json()
            call_id = call_data["call_id"]
            print(f"[retell] created web call: {call_id}", flush=True)

            # Run headless Chromium caller feeding the spoken WAV file
            runner_js = tmp_path / "caller.cjs"
            runner_js.write_text(
                f"""
const {{ chromium }} = require({json.dumps(PLAYWRIGHT_MODULE)});
const callData = {json.dumps({k: call_data[k] for k in ("call_id", "access_token", "transport", "ice_servers") if k in call_data})};
(async () => {{
  const browser = await chromium.launch({{
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--use-file-for-fake-audio-capture=" + {json.dumps(str(wav_path))},
      "--autoplay-policy=no-user-gesture-required",
    ],
  }});
  const context = await browser.newContext({{ permissions: ["microphone"] }});
  const page = await context.newPage();
  page.on("console", (m) => console.log("[browser]", m.text()));
  page.on("pageerror", (e) => console.error("[pageerror]", e));
  await page.goto("http://127.0.0.1:{bridge_port}/caller");
  await page.waitForFunction(() => window.__retellReady === true, null, {{ timeout: 15000 }});
  await page.evaluate((cfg) => window.__startRetellCall(cfg), callData);
  await page.waitForFunction(() => window.__retellStatus === "live" || window.__retellStatus === "error", null, {{ timeout: 20000 }});
  const status = await page.evaluate(() => window.__retellStatus);
  console.log("[caller] status after connect:", status);
  if (status === "live") {{
    // Let the greeting + caller speech + agent reply play out
    await page.waitForTimeout(18000);
    await page.evaluate(() => window.__stopRetellCall());
    await page.waitForTimeout(2500);
  }}
  const evs = await page.evaluate(() => window.__retellEvents);
  console.log("[caller] total browser events:", evs.length);
  await browser.close();
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            )
            # Launch Chromium caller in background so we can poll SopOps mid-call for `open` status!
            browser_proc = subprocess.Popen(["node", str(runner_js)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            mid_call_open: dict[str, Any] | None = None
            deadline = time.time() + 35
            while browser_proc.poll() is None and time.time() < deadline:
                items = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions?platform=otel")["items"]
                for it in items:
                    if it["external_id"] == call_id and it["status"] == "open":
                        mid_call_open = {"id": it["id"], "status": it["status"], "turn_count": it["turn_count"]}
                time.sleep(1.0)
            browser_out, _ = browser_proc.communicate(timeout=20)
            print(browser_out, flush=True)
            if browser_proc.returncode != 0:
                raise RuntimeError(f"headless caller failed (rc={browser_proc.returncode})")

            # Wait up to 25s after hangup for Retell's real `call_ended` / `call_analyzed` webhooks
            for _ in range(50):
                if any(w["event"] in ("call_ended", "call_analyzed") and w["call_id"] == call_id for w in webhook_log):
                    time.sleep(2.0)  # give call_analyzed a moment if call_ended arrived first
                    break
                time.sleep(0.5)

            items = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions?platform=otel")["items"]
            found = next((i for i in items if i["external_id"] == call_id), None)
            detail = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions/{found['id']}") if found else None

            assert webhook_log, "No real Retell webhooks arrived at the bridge!"
            assert not any(w["event"] == "signature_error" for w in webhook_log), f"Signature check failed: {webhook_log}"
            assert any(w["event"] == "transcript_updated" and w["action"] == "otel_logs" for w in webhook_log), f"Expected live OTLP logs from transcript_updated: {webhook_log}"
            assert mid_call_open is not None, f"Expected live open session mid-call; webhooks: {webhook_log}"
            assert found is not None and detail is not None, f"No SopOps session created for {call_id}. Webhooks: {webhook_log}"
            assert detail["status"] != "open", f"Expected call_ended/call_analyzed to close session: {detail['status']}"
            assert detail["metadata"].get("voice_platform") == "retell", detail["metadata"]

            return {
                "call_id": call_id,
                "agent_id": agent_id,
                "webhooks_received": webhook_log,
                "mid_call_open_observed": mid_call_open,
                "final_session": {
                    "id": detail["id"],
                    "external_id": detail["external_id"],
                    "agent_ref": detail["agent_ref"],
                    "status": detail["status"],
                    "voice_platform": detail["metadata"].get("voice_platform"),
                    "retell_event": detail["metadata"].get("retell_event"),
                    "duration_s": detail["duration_s"],
                    "turns": [(t["role"], t["text"]) for t in detail["turns"]],
                    "tool_calls": detail["tool_calls"],
                },
            }
        finally:
            tunnel_proc.terminate()
            try:
                tunnel_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                tunnel_proc.kill()
            server.should_exit = True
            bridge.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("SOPOPS_BASE", "http://127.0.0.1:8496"))
    parser.add_argument("--workspace", default=os.environ.get("SOPOPS_WORKSPACE", "retell-live-verify"))
    parser.add_argument("--agent-id", default=os.environ.get("RETELL_AGENT_ID"), required=not os.environ.get("RETELL_AGENT_ID"))
    parser.add_argument("--token", default=os.environ.get("SOPOPS_TOKEN"))
    parser.add_argument(
        "--say",
        default="Hi, I am testing the SopOps voice assistant. Can you confirm you can hear me clearly?",
        help="Spoken caller utterance synthesized via espeak-ng",
    )
    args = parser.parse_args()
    result = run_live_retell_call(args.base_url, args.workspace, args.agent_id, args.token, args.say)
    print("\n=== LIVE RETELL VERIFICATION RESULT ===")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
