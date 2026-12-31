# Capture calls with OpenTelemetry

LiveKit, ElevenLabs, and Vapi are SopOps's native integrations for instruction delivery, agent discovery, webhooks, and backfill. For **Other or custom stack**, use OpenTelemetry (OTEL) for call capture, or post the full transcript after hangup as a fallback.

If your agent or bridge exports during the call, the conversation appears in **Sessions** as batches arrive. If it exports after hangup, SopOps still checks the finished call.

## Choose a connection

| Stack | Connection type | How to connect |
|---|---|---|
| LiveKit, ElevenLabs, or Vapi | Native integration | Use the [native integration](connect.md) for instruction delivery, agent discovery, webhooks, and backfill. Use OTEL only if you want to reuse an existing exporter or capture an agent the native setup cannot reach. |
| **Pipecat** (or LiveKit Agents with OTEL) | Direct export | Export speech, LLM, and tool spans directly over OTLP/HTTP or through an OpenTelemetry Collector. Check that your instrumentation exports transcript content and tool data. |
| Other GenAI or OpenInference stacks | Direct export | Export directly over OTLP/HTTP or a Collector and verify a complete call. Add the [session and turn attributes](#instrument-a-custom-agent) below if needed. |
| **Retell AI** | Requires a bridge | Retell is not a native integration yet. Run a small webhook bridge that sends finalized transcript updates to OTLP and posts the final call report to the canonical sessions endpoint with the Retell call ID as `external_id`. |
| **Twilio, Deepgram Voice Agent, or a custom stack** | Requires instrumentation or a bridge | Instrument the app or server that receives transcript and tool events to emit OTLP or post completed calls. Audio streams alone do not carry transcripts. |
| Closed platform with post-call webhook only | Post-call fallback | Convert the final call report to a [finished session](#post-the-finished-transcript) after hangup. |

### Call capture vs. native integrations

OpenTelemetry handles **call capture** only. Unlike native integrations (LiveKit, ElevenLabs, and Vapi), OpenTelemetry does not:

- Fetch or publish agent instructions
- Discover agents from your voice platform
- Backfill past calls from a vendor
- Run SOP checks while a call is in progress

Checks run after a call closes. Live visibility depends on when your source exports, what content it captures, and whether events arrive before the end marker. Avoid sending the same calls through both OTEL and a native integration unless you want two copies. Native integrations use their own platform keys.

## Connect an exporter

1. Use a SopOps server that includes the OTLP receiver.
2. In **Settings > Platforms > OpenTelemetry**, copy the exporter endpoint. Create a token with the `ingest` scope in **Settings > Access > Tokens**. Set `SOPOPS_URL` and `SOPOPS_TOKEN` from the values shown there.
3. Point your exporter to the workspace. Use HTTPS for a remote server. A local exporter endpoint looks like `http://127.0.0.1:8484/v1/workspaces/<id>/otel`.
4. Enable traces or structured logs and turn on message-content capture in your instrumentation. Some integrations send only timing or model names by default. Filter or redact sensitive content before export. SopOps stores the transcript and tool inputs and results it receives for review.

### Direct from the agent

For an SDK that reads standard OpenTelemetry environment variables:

```sh
export OTEL_EXPORTER_OTLP_ENDPOINT="${SOPOPS_URL%/}/otel"
export OTEL_EXPORTER_OTLP_PROTOCOL="http/protobuf"
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20${SOPOPS_TOKEN}"
export OTEL_BSP_SCHEDULE_DELAY=1000
export OTEL_BLRP_SCHEDULE_DELAY=1000
```

- `OTEL_BSP_SCHEDULE_DELAY` and `OTEL_BLRP_SCHEDULE_DELAY` set the trace and log batch delays in milliseconds in SDKs that support them. Start at one second for live capture and tune for request volume.
- If the exporter asks for separate URLs, set the full trace URL to `$SOPOPS_URL/otel/v1/traces` and the full logs URL to `$SOPOPS_URL/otel/v1/logs`. Use the plain `Authorization: Bearer <token>` value when setting headers in code or in a form.
- If the agent already exports to another destination, add SopOps through a Collector or a separate exporter. Changing the global OTLP variables can redirect signals that you already send elsewhere.
- The receiver supports OTLP/HTTP in Protobuf or JSON, with optional gzip. Send metrics to a separate destination.

### Through an OpenTelemetry Collector

Use this if your agent exports OTLP/gRPC or if you already route telemetry through a Collector. Set `SOPOPS_URL` without a trailing slash and `SOPOPS_TOKEN` in the Collector's environment.

```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 127.0.0.1:4317
      http:
        endpoint: 127.0.0.1:4318

processors:
  batch:
    timeout: 1s

exporters:
  otlphttp/sopops:
    endpoint: ${env:SOPOPS_URL}/otel
    headers:
      Authorization: "Bearer ${env:SOPOPS_TOKEN}"
    compression: gzip

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [batch]
      exporters: [otlphttp/sopops]
    logs:
      receivers: [otlp]
      processors: [batch]
      exporters: [otlphttp/sopops]
```

This example assumes the agent and Collector share a host. If they run separately, bind the receiver to an interface the agent can reach. For an existing Collector, add `otlphttp/sopops` to the trace and log pipelines you want to forward. For production, filter the data to the relevant agents and send each workspace's traffic through its own exporter and token.

## Instrument a custom agent

1. Put `sopops.session_id` on every record for a call, including the end marker. Use a unique ID per call, even when an agent reuses a room or serves multiple simultaneous calls. Set it on the record itself unless the resource belongs to just that call.
2. Emit a structured log with `sopops.role` and a text body whenever a turn is final. Use `user`, `agent`, `tool`, or `system`. Add a timestamp in Unix nanoseconds. You can also emit a completed span with `sopops.role` and `sopops.text`.
3. For a tool span, set `gen_ai.operation.name` to `execute_tool`. Send `gen_ai.tool.name` and a stable `gen_ai.tool.call.id`. Include `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result` when available. The receiver can merge a later result with the original tool call while the session is open.
4. After the last turn and tool result have been exported, emit a `session.ended` log with the same ID and an end timestamp. A completed conversation span is another way to close the call. Keep the last turns and end marker in the same batch if you cannot guarantee delivery order.

| Optional attribute | What it sets |
|---|---|
| `sopops.agent` | The SOP agent ID or qualified platform ref, for example `livekit:front-desk`. |
| `sopops.release` | The SopOps release number you recorded when the call started. |
| `sopops.version_ref` | The agent version on its platform. |
| `sopops.channel` | `voice` by default, or `text`. |
| `sopops.test` | The A/B test label. |
| `sopops.config.<key>` | A setting such as `sopops.config.llm` or `sopops.config.voice`. |
| `sopops.partial` | Set to `true` on the end marker if the transcript is known to be incomplete. |

See the [receiver reference](api/sessions.md#opentelemetry) for built-in ID and lifecycle mappings. A trace ID can work as a fallback if the whole call shares one trace. In a multi-service or multi-trace call, use `sopops.session_id` consistently so every part reaches one session.

## Check your first call

1. Start a call and say something recognizable. Open **Settings > Platforms > OpenTelemetry** to see whether any calls have arrived. If you expect live capture, open **Sessions**, filter the source to **OpenTelemetry**, and look for **In progress** before hanging up.
2. Trigger one known tool. Check that its name, arguments and result appear if your instrumentation exports them.
3. Hang up and flush the exporter. Check that the session closes and that SopOps starts its checks. Review the transcript against the call and confirm that the agent and release are correct when you send them.
4. If you plan to use the post-call fallback, post a complete test transcript with the same `external_id`. Confirm it updates the existing session.

To check just the receiver, run this with the workspace URL and token set. It sends a synthetic turn and then an end marker as two separate OTLP JSON exports. Open **Sessions** between the last two commands to see the open call.

```sh
now=$(date +%s)
call="otel-smoke-$now"

emit() {
  curl -fsS -X POST "${SOPOPS_URL%/}/otel/v1/logs" \
    -H "Authorization: Bearer $SOPOPS_TOKEN" \
    -H 'Content-Type: application/json' \
    --data-binary @- <<JSON
{
  "resourceLogs": [{
    "scopeLogs": [{
      "logRecords": [{
        "eventName": "$1",
        "timeUnixNano": "${2}000000000",
        "body": {"stringValue": "$3"},
        "attributes": [
          {"key": "sopops.session_id", "value": {"stringValue": "$call"}},
          {"key": "sopops.role", "value": {"stringValue": "user"}}
        ]
      }]
    }]
  }]
}
JSON
}

emit sopops.turn "$now" 'Is my order ready?'
emit session.ended "$((now + 1))" ''
```

Each request should return `{}`. If you have not configured a model for SOP checks, the call can stay `received` after it closes.

## Post the finished transcript

If you only receive the transcript after the call, post it directly. You can also use this to fill gaps in live capture. A complete post replaces the OTEL session with the same `external_id` even if it already closed. Use `platform: "otel"` to match an OTEL session. Use the ID you sent as `sopops.session_id` or the actual `external_id` shown by the [sessions API](api/sessions.md#send-and-read-sessions) if you relied on a default.

```sh
curl -fsS -X POST "${SOPOPS_URL%/}/sessions" \
  -H "Authorization: Bearer $SOPOPS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "platform": "otel",
    "external_id": "order-call-42",
    "agent": "front-desk",
    "turns": [
      {"role": "user", "text": "Is my order ready?", "offset_s": 0.5},
      {"role": "agent", "text": "Yes, you can pick it up now.", "offset_s": 2}
    ]
  }'
```

Treat this as a replacement, not a patch. Include any timestamps, release, settings and tool calls you want to keep. A changed transcript can trigger a new check. The [canonical session reference](api/sessions.md#the-canonical-format) describes every field.

## Local example orgs

The repo includes repeatable local examples in [`examples/otel-orgs`](../examples/otel-orgs). Each example runs against a disposable local SopOps instance with synthetic calls, workspace-scoped ingest tokens, and normal auth and ingest endpoints:

- **Northwind Retail** (Other or custom stack): A Pipecat pickup desk exporting live OTLP/HTTP turns, a tool call and result, and a session close.
- **Maple Returns** (Other or custom stack): A Retell returns line replaying sanitized webhook fixtures through a small webhook bridge, with the final call report updating the session.
- **Harbor Lane** (LiveKit): The native LiveKit restaurant walkthrough, showing native instruction delivery and capture alongside all visible integration cards.

## Troubleshooting

| What you see | What to check |
|---|---|
| `401` or `403` | Check the workspace ID and bearer token. `401` means the token is missing, invalid, or for another workspace. `403` means it lacks `ingest`. |
| `404` or `415` | Use the workspace's `/otel/v1/traces` or `/otel/v1/logs` endpoint. Send OTLP/HTTP, not gRPC, with `application/x-protobuf` or `application/json`. A `404` can also mean the server does not include the receiver. |
| `400` or `413` | Check the OTLP encoding and signal. Keep each export under 10 MiB before and after decompression. Split large batches and exclude unrelated telemetry. |
| `200` but no transcript | Check that you're exporting speech or message content. An acknowledgement can mean the batch had only unrelated telemetry. If transcript content was redacted, SopOps cannot recover it. |
| The transcript only appears after hangup | Check exporter delays, sampling and when your instrumentation ends its spans. The receiver only sees spans once they're exported. Emit per-turn spans or logs for live capture. |
| One call splits into several sessions | Stamp the same `sopops.session_id` on every relevant record and match it in the final post. Check that you are not also capturing the same call through a native integration. |
| The session never closes or loses its last turn | Export the end marker with or after the last turns. If there is no marker, the [session idle timeout](api/sessions.md#streaming-optional) can close the session as incomplete. Use a full post to repair an already closed transcript. |
