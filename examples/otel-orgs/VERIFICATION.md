# Voice platform OTEL verification runbook

Reusable blueprint for testing SopOps OpenTelemetry ingestion (real-time streaming + post-call fallback) across real voice stacks. Designed so each platform check can be wrapped into an OpenCode skill or scheduled automation.

## Verification matrix

| Platform | Transport path | Live check | Post-call fallback | Current status |
|---|---|---|---|---|
| **Pipecat** | Real `pipecat-ai` SDK -> `OTLPSpanExporter` -> `POST /otel/v1/traces` | Session opens on `stt` span, updates on `llm`/`tts`, closes on `conversation` span | Canonical `POST /sessions` with `platform: "otel"` and same `external_id` | **Verified end-to-end with real `pipecat-ai` 1.19 + real OpenAI (`gpt-4o-mini` + `lookup_order` tool call + `gpt-4o-mini-tts`) + `OTLPSpanExporter`** (`verify_pipecat_sdk.py --real-openai`) |
| **Retell AI** | Retell webhooks -> `retell_bridge.py` -> `POST /otel/v1/logs` + `POST /sessions` | `transcript_updated` delta turns open/update session | `call_ended` / `call_analyzed` replaces live session under same `call_id` (and works post-only) | **Verified end-to-end with a real live Retell web call** (`verify_retell_live.py` against `SOPOps Assistant`, HMAC-verified live `transcript_updated` -> `open` -> `call_ended`/`call_analyzed` reconciliation) |
| **LiveKit Agents** | `livekit-agents` `set_tracer_provider` + `OTLPSpanExporter` -> `POST /otel/v1/traces` | `user_turn` / `function_tool` / `llm_request` stream live; `agent_session` closes | Canonical `POST /sessions` or `attach()` | Verified with unit/integration OTLP Protobuf tests; ready for live check via `harbor-lane-host` once LiveKit + model keys are set |

## Secrets setup (AWS Secrets Manager, zero `.env` files)

All live verification scripts load secrets directly into process memory from AWS Secrets Manager (`sopops/dev/voice-tests` by default, controlled via `AWS_PROFILE`, `AWS_REGION`, `SOPOPS_VOICE_TEST_SECRET`, and optional `SOPOPS_AWS_ACCOUNT_ID`) via `examples/otel-orgs/aws_secrets.py`.

```sh
# Add or update keys interactively (hidden input, merges cleanly)
python3 examples/otel-orgs/set_aws_secret.py RETELL_API_KEY OPENAI_API_KEY

# List stored key names (never prints values)
python3 examples/otel-orgs/set_aws_secret.py --list
```

## 1. Pipecat real SDK verification (no keys required)

Runs a real Pipecat `Pipeline` with `enable_tracing=True`, `enable_turn_tracking=True`, and `opentelemetry-exporter-otlp-proto-http` exporting Protobuf spans to a live SopOps server.

```sh
# Against a running SopOps instance (auth off or with --token)
uv run --no-project --python 3.12 \
  --with "pipecat-ai>=1.0" \
  --with "opentelemetry-sdk" \
  --with "opentelemetry-exporter-otlp-proto-http" \
  python examples/otel-orgs/verify_pipecat_sdk.py \
  --base-url http://127.0.0.1:8496 \
  --workspace pipecat-sdk-verify
```

**What it asserts:**
1. After the first finalized `stt` span, `GET /sessions?platform=otel` shows an `open` session with `agent_ref` populated (from `Resource` attribute `sopops.agent`).
2. After the `llm` span, the open session transcript includes the agent reply while still `open`.
3. After `EndFrame`, Pipecat's `conversation` span (`scope=pipecat.turn`) closes the session automatically.
4. `metadata.voice_platform == "pipecat"`, `metadata.otel_conversation_id == <call_id>`, turns are deduplicated cleanly, and Pipecat's `NOT_GIVEN` / `unknown` placeholders are not stored in `config`.

**Important Pipecat wire behaviors discovered during verification:**
- `PipelineTask(additional_span_attributes=...)` only stamps the root `conversation` span (exported at hangup). Stamp `sopops.agent` (and any static metadata) on the OTel `Resource` so it is present on Turn 1 while the call is live.
- Pipecat emits `stt`, `llm`, and `tts` spans that repeat the same utterance across stages; SopOps normalization collapses adjacent identical turns cleanly.
- Pipecat's `OpenAILLMService` records executed function tool calls and tool outputs inside the follow-up `llm` span's `input` message list rather than emitting separate `llm_tool_call` spans. SopOps's OTLP receiver extracts both tool calls and tool results from `input` history keyed by `tool_call_id`.
- Unset Pipecat settings serialize as `"NOT_GIVEN"` / `"unknown"`, and unconfigured Python OTel SDKs default `service.name` to `"unknown_service:python"`. SopOps filters these placeholders out of `config` and `agent_ref`.

**Adding real audio/LLM providers to Pipecat:**
- Provide `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY`), `DEEPGRAM_API_KEY`, `CARTESIA_API_KEY`, and optionally `DAILY_API_KEY` (or local WebRTC transport) to swap `_TracedSTT`/`_TracedLLM`/`_TracedTTS` for Pipecat's provider services and run a live spoken call.

## 2. Retell AI live call verification

Uses `RETELL_API_KEY` from `sopops/dev/voice-tests`, `espeak-ng` + `ffmpeg` for spoken caller audio, a temporary `cloudflared` HTTPS quick tunnel, and Playwright Chromium (`retell-client-js-sdk`). Uses a per-call `agent_override.agent.webhook_url` on `POST /v3/create-web-call`, so your saved Retell agent is never modified.

```sh
SOP_BIN=/path/to/sop uv run python examples/otel-orgs/verify_retell_live.py \
  --base-url http://127.0.0.1:8496 \
  --workspace retell-live-verify \
  --agent-id <retell_agent_id>
```

**Important Retell wire behaviors discovered during live verification:**
- `transcript_updated` puts `transcript_with_tool_calls` at the **top level** of the webhook JSON payload (not inside `call`), while `call_ended` and `call_analyzed` put it inside `call`. `retell_bridge.py` checks both.
- `call_analyzed` can arrive slightly before `call_ended` (out of order). Because canonical `POST /sessions` is an idempotent upsert keyed by `(platform, external_id)`, both orders reconcile cleanly into one session.
- `X-Retell-Signature` signs `raw_body + timestamp_ms` with `HMAC-SHA256(RETELL_API_KEY, ...)` (no dot separator).

## 3. LiveKit Agents OTLP verification

Requires `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, and `ANTHROPIC_API_KEY` (for `harbor-lane-host`).
1. Configure `OTLPSpanExporter(endpoint="$SOPOPS_URL/otel/v1/traces", headers={"Authorization": "Bearer $SOPOPS_TOKEN"})` on a `TracerProvider` and call `livekit.agents.telemetry.set_tracer_provider(provider)`.
2. Run one call against `harbor-lane-host` and verify `user_turn`, `function_tool`, `llm_request`, and `agent_session` open, stream, merge tool results, and close cleanly.

## 4. Reusable skill / automation assertions

Every platform verification run (manual skill or CI/scheduled automation) should check the same invariants and save a JSON report:
- `live_open`: session is `open` before hangup with Turn 1 visible.
- `tool_merge`: tool arguments and result attach to one `tool_calls` entry.
- `retry_dedup`: re-sending an export batch does not increase `turn_count` or `tool_call_count`.
- `close_and_check`: end marker closes the session and starts SOP checks.
- `post_call_fallback`: canonical `POST /sessions` with `platform: "otel"` and the same `external_id` replaces the live copy cleanly (and creates the session if live streaming was off).
- `workspace_isolation`: a token from workspace A receives `401` on workspace B's `/otel/v1/{traces,logs}` and `/sessions` endpoints.
