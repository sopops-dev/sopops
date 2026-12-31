"""Northwind Retail · Pipecat pickup desk OTLP/HTTP Protobuf example.

Builds real gzipped OTLP/HTTP Protobuf (`ExportTraceServiceRequest`) spans matching Pipecat's
span layout (`stt`, `llm_tool_call`, `llm_response`, `conversation`, `scope="pipecat"`) and
streams them in stages to demonstrate:

1. Live session opening on the first `stt` turn (`status == "open"`).
2. Late tool result merging (`llm_tool_call` arguments + later `gen_ai.tool.message` event).
3. Exporter retry deduplication (re-sending the exact same span batch changes nothing).
4. Concurrent call separation (a compliant call and a deviated call interleaved cleanly).
5. Session close via the `conversation` span triggering SOP checks.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span

PROTOBUF_CONTENT_TYPE = "application/x-protobuf"
DEFAULT_BASE_TIME = datetime(2026, 11, 15, 16, 0, 0, tzinfo=timezone.utc)


def _set_any_value(target: AnyValue, value: Any) -> None:
    if isinstance(value, bool):
        target.bool_value = value
    elif isinstance(value, int):
        target.int_value = value
    elif isinstance(value, float):
        target.double_value = value
    elif isinstance(value, (dict, list)):
        target.string_value = json.dumps(value, separators=(",", ":"))
    else:
        target.string_value = str(value)


def _add_attributes(container: Any, attrs: dict[str, Any]) -> None:
    for key, value in attrs.items():
        if value is None:
            continue
        kv = container.add(key=key)
        _set_any_value(kv.value, value)


def build_span(
    *,
    name: str,
    trace_id: str,
    span_id: str,
    start_s: float,
    end_s: float,
    base_ns: int,
    attributes: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    parent_span_id: str | None = None,
) -> Span:
    span = Span()
    span.trace_id = bytes.fromhex(trace_id)
    span.span_id = bytes.fromhex(span_id)
    if parent_span_id:
        span.parent_span_id = bytes.fromhex(parent_span_id)
    span.name = name
    span.start_time_unix_nano = base_ns + int(start_s * 1_000_000_000)
    span.end_time_unix_nano = base_ns + int(end_s * 1_000_000_000)
    _add_attributes(span.attributes, attributes or {})
    for ev in events or []:
        pb_ev = span.events.add()
        pb_ev.name = ev["name"]
        pb_ev.time_unix_nano = base_ns + int(ev["at_s"] * 1_000_000_000)
        _add_attributes(pb_ev.attributes, ev.get("attributes") or {})
    return span


def encode_trace_batch(
    spans: list[Span],
    *,
    scope: str = "pipecat",
    service_name: str = "northwind-pipecat-agent",
    gzipped: bool = True,
) -> bytes:
    """Serialize spans as OTLP/HTTP Protobuf (`ExportTraceServiceRequest`), optionally gzipped."""
    req = ExportTraceServiceRequest()
    rs = req.resource_spans.add()
    _add_attributes(
        rs.resource.attributes,
        {
            "service.name": service_name,
            "service.namespace": "northwind-retail",
            "deployment.environment.name": "local-example",
        },
    )
    ss = rs.scope_spans.add()
    ss.scope.name = scope
    for s in spans:
        ss.spans.add().CopyFrom(s)
    payload = req.SerializeToString()
    return gzip.compress(payload) if gzipped else payload


def send_otlp_traces(
    http: Any,
    workspace: str,
    ingest_token: str,
    spans: list[Span],
    *,
    scope: str = "pipecat",
    gzipped: bool = True,
) -> Any:
    """POST a Protobuf OTLP trace batch to `/v1/workspaces/{workspace}/otel/v1/traces`."""
    raw = encode_trace_batch(spans, scope=scope, gzipped=gzipped)
    headers = {
        "Authorization": f"Bearer {ingest_token}",
        "Content-Type": PROTOBUF_CONTENT_TYPE,
    }
    if gzipped:
        headers["Content-Encoding"] = "gzip"
    res = http.post(f"/v1/workspaces/{workspace}/otel/v1/traces", content=raw, headers=headers)
    if res.status_code == 200 and res.headers.get("content-type", "").startswith(PROTOBUF_CONTENT_TYPE):
        ExportTraceServiceResponse.FromString(res.content)
    return res


@dataclass
class PipecatRunReport:
    primary_session_id: str
    concurrent_session_id: str
    open_status_seen: str
    tool_merged_arguments: Any
    tool_merged_result: Any
    retry_turn_count_before: int
    retry_turn_count_after: int
    retry_tool_count_before: int
    retry_tool_count_after: int


def _fetch_by_external_id(http: Any, workspace: str, external_id: str) -> dict[str, Any]:
    items = http.get(f"/v1/workspaces/{workspace}/sessions").json()["items"]
    match = next(s for s in items if s["external_id"] == external_id)
    return http.get(f"/v1/workspaces/{workspace}/sessions/{match['id']}").json()


def run_pipecat_pickup_scenario(
    http: Any,
    workspace: str,
    ingest_token: str,
    *,
    reader_http: Any | None = None,
    release: int = 1,
    agent: str = "pickup-desk",
    base_time: datetime = DEFAULT_BASE_TIME,
) -> PipecatRunReport:
    """Execute the full Northwind Retail Pipecat OTLP/HTTP Protobuf scenario in stages.

    Runs two concurrent calls:
    - `nw-pipecat-call-001`: follows `pickup-order-lookup` (calls `lookup_order`, late tool result
      merges cleanly, duplicate batch retry is ignored, closes -> `followed`).
    - `nw-pipecat-call-002`: interleaved while call 1 is still open; skips `lookup_order` -> `deviated`.
    """
    reader = reader_http or http
    base_ns = int(base_time.timestamp() * 1_000_000_000)

    # Call 1 (compliant)
    trace_1 = "11223344556677889900aabbccddeeff"
    conv_1 = "pipecat-conv-nw-001"
    sid_1 = "nw-pipecat-call-001"
    root_1 = "1000000000000000"
    common_1 = {
        "conversation.id": conv_1,
        "conversation.type": "voice",
        "sopops.session_id": sid_1,
        "sopops.agent": agent,
        "sopops.release": release,
    }

    # Call 2 (concurrent, deviates by skipping lookup_order)
    trace_2 = "ffeeddccbbaa00998877665544332211"
    conv_2 = "pipecat-conv-nw-002"
    sid_2 = "nw-pipecat-call-002"
    root_2 = "2000000000000000"
    common_2 = {
        "conversation.id": conv_2,
        "conversation.type": "voice",
        "sopops.session_id": sid_2,
        "sopops.agent": agent,
        "sopops.release": release,
    }

    # Stage 1: First turn (`stt`) on Call 1 opens the session live (`status == "open"`).
    stt_1 = build_span(
        name="stt",
        trace_id=trace_1,
        span_id="1000000000000001",
        parent_span_id=root_1,
        start_s=0.5,
        end_s=2.0,
        base_ns=base_ns,
        attributes={
            **common_1,
            "gen_ai.operation.name": "stt",
            "stt.provider": "deepgram",
            "stt.model": "nova-3",
            "transcript": "Hi, I'm calling to check if my pickup order NW-4821 is ready.",
            "is_final": True,
        },
    )
    res = send_otlp_traces(http, workspace, ingest_token, [stt_1])
    assert res.status_code == 200, f"stage 1 failed: {res.status_code} {res.text}"
    live_1 = _fetch_by_external_id(reader, workspace, sid_1)
    open_status_seen = live_1["status"]

    # Interleave Call 2 opening while Call 1 is still live.
    stt_2 = build_span(
        name="stt",
        trace_id=trace_2,
        span_id="2000000000000001",
        parent_span_id=root_2,
        start_s=1.0,
        end_s=2.5,
        base_ns=base_ns,
        attributes={
            **common_2,
            "gen_ai.operation.name": "stt",
            "transcript": "Hey, is my curbside pickup order NW-9902 ready yet?",
            "is_final": True,
        },
    )
    res = send_otlp_traces(http, workspace, ingest_token, [stt_2])
    assert res.status_code == 200, f"call 2 stage 1 failed: {res.status_code} {res.text}"

    # Stage 2a: Call 1 invokes `llm_tool_call` with arguments only (no result yet).
    tool_1 = build_span(
        name="llm_tool_call",
        trace_id=trace_1,
        span_id="1000000000000002",
        parent_span_id=root_1,
        start_s=2.5,
        end_s=3.2,
        base_ns=base_ns,
        attributes={
            **common_1,
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "lookup_order",
            "gen_ai.tool.call.id": "call_nw_4821",
            "gen_ai.tool.call.arguments": {"order_number": "NW-4821"},
        },
    )
    res = send_otlp_traces(http, workspace, ingest_token, [tool_1])
    assert res.status_code == 200, f"stage 2a failed: {res.status_code} {res.text}"

    # Stage 2b: Late tool result arrives via `gen_ai.tool.message` event on the LLM span.
    llm_with_tool_result_1 = build_span(
        name="llm_response",
        trace_id=trace_1,
        span_id="1000000000000003",
        parent_span_id=root_1,
        start_s=3.3,
        end_s=5.0,
        base_ns=base_ns,
        attributes={
            **common_1,
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.request.model": "gpt-4o-mini",
            "output": "Thanks for waiting. Your order NW-4821 is ready for pickup at the North Entrance Counter, Bay 3.",
        },
        events=[
            {
                "name": "gen_ai.tool.message",
                "at_s": 3.4,
                "attributes": {
                    "gen_ai.tool.name": "lookup_order",
                    "gen_ai.tool.call.id": "call_nw_4821",
                    "content": {
                        "order_number": "NW-4821",
                        "status": "ready",
                        "pickup_location": "North Entrance Counter, Bay 3",
                    },
                },
            }
        ],
    )
    res = send_otlp_traces(http, workspace, ingest_token, [llm_with_tool_result_1])
    assert res.status_code == 200, f"stage 2b failed: {res.status_code} {res.text}"

    before_retry = _fetch_by_external_id(reader, workspace, sid_1)
    assert before_retry["tool_call_count"] == 1
    tool_merged_arguments = before_retry["tool_calls"][0]["arguments"]
    tool_merged_result = before_retry["tool_calls"][0]["result"]

    # Stage 3: Retry the exact same span batch (tool + llm_response) -> deduplicated.
    res = send_otlp_traces(http, workspace, ingest_token, [tool_1, llm_with_tool_result_1])
    assert res.status_code == 200, f"stage 3 retry failed: {res.status_code} {res.text}"
    after_retry = _fetch_by_external_id(reader, workspace, sid_1)

    # Call 2 responds WITHOUT calling `lookup_order` and closes via `conversation` span.
    llm_2 = build_span(
        name="llm_response",
        trace_id=trace_2,
        span_id="2000000000000002",
        parent_span_id=root_2,
        start_s=2.8,
        end_s=4.5,
        base_ns=base_ns,
        attributes={
            **common_2,
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.request.model": "gpt-4o-mini",
            "output": "Order NW-9902 should be ready at the north entrance counter whenever you get here.",
        },
    )
    conv_span_2 = build_span(
        name="conversation",
        trace_id=trace_2,
        span_id=root_2,
        start_s=0.8,
        end_s=6.0,
        base_ns=base_ns,
        attributes=common_2,
    )
    res = send_otlp_traces(http, workspace, ingest_token, [llm_2, conv_span_2])
    assert res.status_code == 200, f"call 2 close failed: {res.status_code} {res.text}"

    # Stage 4: Close Call 1 with its root `conversation` span -> triggers SOP checks.
    conv_span_1 = build_span(
        name="conversation",
        trace_id=trace_1,
        span_id=root_1,
        start_s=0.0,
        end_s=7.0,
        base_ns=base_ns,
        attributes=common_1,
    )
    res = send_otlp_traces(http, workspace, ingest_token, [conv_span_1])
    assert res.status_code == 200, f"stage 4 close failed: {res.status_code} {res.text}"

    done_1 = _fetch_by_external_id(reader, workspace, sid_1)
    done_2 = _fetch_by_external_id(reader, workspace, sid_2)

    return PipecatRunReport(
        primary_session_id=done_1["id"],
        concurrent_session_id=done_2["id"],
        open_status_seen=open_status_seen,
        tool_merged_arguments=tool_merged_arguments,
        tool_merged_result=tool_merged_result,
        retry_turn_count_before=before_retry["turn_count"],
        retry_turn_count_after=after_retry["turn_count"],
        retry_tool_count_before=before_retry["tool_call_count"],
        retry_tool_count_after=after_retry["tool_call_count"],
    )
