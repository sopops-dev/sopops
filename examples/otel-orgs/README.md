# OpenTelemetry and custom-stack example orgs

Repeatable local examples for verifying native LiveKit capture alongside OpenTelemetry (Pipecat) and webhook-bridge (Retell AI) capture on a disposable SopOps instance.

Every run uses offline deterministic fake models, normal auth and ingest endpoints, and workspace-scoped ingest tokens. No external API keys or customer data are required.

## Example orgs

| Org | Primary platform | Stack | Expected sessions and SOP outcomes |
|---|---|---|---|
| **Harbor Lane** | `livekit` | Native LiveKit | `lk-harbor-lane-001`: `followed` (`allergen-check`) |
| **Northwind Retail** | `otel` | Pipecat OTLP/HTTP Protobuf (gzip) | `nw-pipecat-call-001`: `followed` (`pickup-order-lookup`)<br>`nw-pipecat-call-002`: `deviated` (skipped `lookup_order`) |
| **Maple Returns** | `otel` | Retell AI webhook bridge | `retell_call_live_001`: `followed` (`return-authorization`)<br>`retell_call_postonly_002`: `deviated` (promised instant refund before inspection) |

## What the verification suite proves

- Live `open` status appears before hangup for both Pipecat traces and Retell OTLP logs.
- Late tool results merge into the existing `lookup_order` call without creating duplicates.
- Retrying an identical OTLP span batch leaves turn and tool call counts unchanged.
- Concurrent calls (`nw-pipecat-call-001` and `nw-pipecat-call-002`) stay completely separate.
- Retell webhook verification rejects missing or invalid `x-retell-signature` headers in constant time.
- Repeated `transcript_updated` payloads emit only new finalized turns to OTLP.
- `call_ended` posts the canonical finished session under the same `external_id` and replaces the live copy.
- `call_analyzed` alone works as a post-call-only fallback when no live events arrived.
- Workspace ingest tokens are isolated (`401` when used against another workspace).

## Run the examples

1. Run the disposable verification script from the repository root:
   ```bash
   uv run python examples/otel-orgs/run_examples.py
   ```
2. Keep the local UI running after verification so you can inspect all three orgs in a browser:
   ```bash
   uv run python examples/otel-orgs/run_examples.py --serve
   ```
   Sign in at `http://127.0.0.1:8586` with `demo@example.com` and `password123`.
3. Run the pytest suite:
   ```bash
   uv run pytest -q tests/test_otel_examples.py
   ```

If `sop` is not on your `PATH`, pass `SOP_BIN=/path/to/sop` before the commands above.

## Cleanup

Delete the disposable database and summary output:

```bash
uv run python examples/otel-orgs/run_examples.py --clean
```
