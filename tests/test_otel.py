"""The OTLP/HTTP receiver: live sessions, platform adapters, retries, Protobuf and the full-post fallback."""

import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest, ExportTraceServiceResponse
from opentelemetry.proto.common.v1.common_pb2 import AnyValue

from conftest import WS
from sopops_server.capture import otel

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
NS = int(T0.timestamp() * 1_000_000_000)
TRACE = "00112233445566778899aabbccddeeff"
URL = f"{WS}/otel/v1"


def av(value):
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (dict, list)):
        return {"stringValue": json.dumps(value)}
    return {"stringValue": str(value)}


def attrs(**values):
    return [{"key": key, "value": av(value)} for key, value in values.items()]


def span(name, span_id, start, end, attributes=None, events=None, parent=None, trace=TRACE):
    return {
        "traceId": trace, "spanId": span_id, **({"parentSpanId": parent} if parent else {}), "name": name,
        "startTimeUnixNano": str(NS + int(start * 1_000_000_000)), "endTimeUnixNano": str(NS + int(end * 1_000_000_000)),
        "attributes": attrs(**(attributes or {})), "events": events or [],
    }


def traces(*spans, scope="livekit-agents", resource=None):
    return {"resourceSpans": [{"resource": {"attributes": attrs(**(resource or {}))},
                               "scopeSpans": [{"scope": {"name": scope}, "spans": list(spans)}]}]}


def logs(*records, scope="test"):
    return {"resourceLogs": [{"resource": {"attributes": attrs(**{"service.name": "logger"})},
                              "scopeLogs": [{"scope": {"name": scope}, "logRecords": list(records)}]}]}


def log(name, body, at, attributes=None):
    return {"eventName": name, "timeUnixNano": str(NS + int(at * 1_000_000_000)), "traceId": TRACE, "spanId": "0102030405060708",
            "body": av(body), "attributes": attrs(**(attributes or {}))}


@pytest.fixture
def token(client):
    return client.post(f"{WS}/tokens", json={"scopes": ["ingest"]}).json()["token"]


def send(client, token, signal, body, **kwargs):
    return client.post(f"{URL}/{signal}", json=body, headers={"Authorization": f"Bearer {token}"}, **kwargs)


def only_session(client):
    items = client.get(f"{WS}/sessions").json()["items"]
    assert len(items) == 1
    return client.get(f"{WS}/sessions/{items[0]['id']}").json()


def test_livekit_spans_stream_deduplicate_close_and_accept_a_final_post(client, token):
    user = span("user_turn", "1000000000000001", 0, 1, {
        "gen_ai.conversation.id": "room-1", "lk.agent_name": "tonys-pizza", "lk.pii.user_transcript": "A large pepperoni.",
    })
    res = send(client, token, "traces", traces(user))
    assert res.status_code == 200 and res.json() == {}
    live = only_session(client)
    assert (live["platform"], live["external_id"], live["status"]) == ("otel", "room-1", "open")
    assert live["agent_ref"] == "tonys-pizza" and live["metadata"]["voice_platform"] == "livekit"
    assert [(t["role"], t["text"]) for t in live["turns"]] == [("user", "A large pepperoni.")]

    tool = span("function_tool", "1000000000000002", 2, 3, {
        "gen_ai.conversation.id": "room-1", "lk.function_tool.id": "call-1", "lk.function_tool.name": "check_delivery_zone",
        "lk.pii.function_tool.arguments": {"zip": "10001"}, "lk.pii.function_tool.output": {"ok": True},
    })
    answer = span("llm_request", "1000000000000003", 3, 4, {
        "gen_ai.conversation.id": "room-1", "gen_ai.operation.name": "chat", "gen_ai.provider.name": "openai",
        "gen_ai.request.model": "gpt-test", "gen_ai.output.messages": [{"role": "assistant", "parts": [{"type": "text", "content": "Delivery or pickup?"}]}],
    })
    batch = traces(tool, answer)
    assert send(client, token, "traces", batch).status_code == 200
    live = only_session(client)
    assert live["status"] == "open" and live["turn_count"] == 3 and live["tool_call_count"] == 1
    assert {k: v for k, v in live["tool_calls"][0].items() if k != "seq"} == {
        "name": "check_delivery_zone", "arguments": {"zip": "10001"}, "result": {"ok": True}, "is_error": False,
        "call_id": "call-1", "offset_s": 2.0,
    }

    # The exporter's retry has the same span ids. Nothing is appended twice.
    assert send(client, token, "traces", batch).status_code == 200
    assert only_session(client)["turn_count"] == 3 and only_session(client)["tool_call_count"] == 1

    end = span("agent_session", "1000000000000004", 0, 8, {"gen_ai.conversation.id": "room-1", "lk.agent_name": "tonys-pizza"})
    assert send(client, token, "traces", traces(end)).status_code == 200
    done = only_session(client)
    assert done["status"] == "received" and done["duration_s"] == 8 and done["config"]["llm"] == "openai/gpt-test"
    assert [t["role"] for t in done["turns"]] == ["user", "tool", "agent"]

    # A complete canonical post is the fallback and replaces the streamed copy, under the same key.
    final = {
        "platform": "otel", "external_id": "room-1", "agent": "tonys-pizza", "started_at": T0.isoformat(),
        "ended_at": "2026-11-01T12:00:09Z", "turns": [{"role": "user", "text": "A large pepperoni.", "offset_s": 0},
                                                      {"role": "agent", "text": "The final transcript wins.", "offset_s": 4}],
    }
    posted = client.post(f"{WS}/sessions", json=final, headers={"Authorization": f"Bearer {token}"})
    assert posted.status_code == 200 and posted.json()["updated"]
    final_session = only_session(client)
    assert final_session["turn_count"] == 2 and final_session["turns"][-1]["text"] == "The final transcript wins."


def test_a_later_tool_result_merges_into_its_call(client, token):
    started = span("execute_tool", "2000000000000001", 0, 1, {
        "session.id": "call-tools", "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup",
        "gen_ai.tool.call.id": "tool-1", "gen_ai.tool.call.arguments": {"order": 42},
    })
    send(client, token, "traces", traces(started, scope="other"))
    result = {
        "name": "gen_ai.tool.message", "timeUnixNano": str(NS + 2_000_000_000),
        "attributes": attrs(**{"gen_ai.tool.name": "lookup", "gen_ai.tool.call.id": "tool-1", "content": {"found": True}}),
    }
    same_span = span("llm_request", "2000000000000002", 1, 2, {"session.id": "call-tools"}, [result])
    send(client, token, "traces", traces(same_span, scope="other"))
    session = only_session(client)
    assert session["tool_call_count"] == 1
    assert session["tool_calls"][0]["arguments"] == {"order": 42} and session["tool_calls"][0]["result"] == {"found": True}


def test_genai_events_logs_and_an_end_event(client, token):
    first = log("gen_ai.user.message", "Where is my order?", 0, {"session.id": "log-call", "role": "user"})
    assert send(client, token, "logs", logs(first)).status_code == 200
    assert only_session(client)["status"] == "open"
    second = log("gen_ai.assistant.message", {"role": "assistant", "parts": [{"type": "text", "content": "It ships today."}]}, 1,
                 {"session.id": "log-call"})
    end = log("session.ended", "", 2, {"session.id": "log-call"})
    send(client, token, "logs", logs(second, end))
    session = only_session(client)
    assert [(t["role"], t["text"]) for t in session["turns"]] == [("user", "Where is my order?"), ("agent", "It ships today.")]
    assert session["status"] == "received" and session["duration_s"] == 2


def test_pipecat_conversation_stt_llm_response_and_tool(client, token):
    common = {"conversation.id": "pipecat-1", "conversation.type": "voice"}
    stt = span("stt", "3000000000000001", 1, 2, {"gen_ai.operation.name": "stt", "transcript": "Hello", "is_final": True})
    llm = span("llm_response", "3000000000000002", 2, 4, {"gen_ai.operation.name": "chat", "input": "Hello", "output": "Hi there"})
    tool = span("llm_tool_call", "3000000000000003", 2, 3, {
        **common, "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "greet", "gen_ai.tool.call.id": "p1",
        "gen_ai.tool.call.arguments": "{}",
    })
    root = span("conversation", "3000000000000004", 0, 5, common)
    send(client, token, "traces", traces(stt, scope="pipecat"))
    assert only_session(client)["status"] == "open"
    send(client, token, "traces", traces(llm, tool, root, scope="pipecat"))
    session = only_session(client)
    assert session["metadata"]["voice_platform"] == "pipecat" and session["status"] == "received"
    # The STT and LLM input can report the same speech. Normalization removes the adjacent repeat.
    assert session["external_id"] == TRACE and session["metadata"]["otel_conversation_id"] == "pipecat-1"
    assert [(t["role"], t["text"]) for t in session["turns"]] == [("user", "Hello"), ("tool", "greet"), ("agent", "Hi there")]
    assert session["tool_calls"][0]["call_id"] == "p1"


def test_genai_history_takes_only_the_new_user_message_and_tool_parts():
    llm = span("chat", "4000000000000001", 0, 1, {
        "session.id": "history",
        "gen_ai.input.messages": [
            {"role": "user", "parts": [{"type": "text", "content": "first"}]},
            {"role": "assistant", "parts": [{"type": "text", "content": "old answer"}]},
            {"role": "user", "parts": [{"type": "text", "content": "new question"}]},
        ],
        "gen_ai.output.messages": [{"role": "assistant", "parts": [
            {"type": "text", "content": "checking"}, {"type": "tool_call", "id": "t1", "name": "lookup", "arguments": {"id": 7}},
        ]}],
    })
    [update] = otel.trace_updates(traces(llm, scope="genai"))
    assert [e.turn.text for e in update.events if e.type == "turn" and e.turn.role == "user"] == ["new question"]
    assert any(e.type == "turn" and e.turn.text == "checking" for e in update.events)
    tool = next(e.tool_call for e in update.events if e.type == "tool_call")
    assert (tool.name, tool.call_id, tool.arguments) == ("lookup", "t1", {"id": 7})


def test_openinference_flat_messages_and_explicit_sopops_fields(client, token):
    root = span("chain", "5000000000000001", 0, 1, {
        "session.id": "oi-call", "openinference.span.kind": "CHAIN", "sopops.agent": "front-desk", "sopops.release": 3,
        "sopops.channel": "text", "sopops.test": "pilot", "sopops.config.voice": "ava",
        "llm.input_messages.0.message.role": "user", "llm.input_messages.0.message.content": "Hi",
        "llm.output_messages.0.message.role": "assistant", "llm.output_messages.0.message.content": "Hello",
    })
    send(client, token, "traces", traces(root, scope="openinference"))
    session = only_session(client)
    assert session["agent_ref"] == "front-desk" and session["channel"] == "text" and session["test"] == "pilot"
    assert session["config"]["voice"] == "ava" and [(t["role"], t["text"]) for t in session["turns"]] == [("user", "Hi"), ("agent", "Hello")]


def test_protobuf_and_gzip(client, token):
    request = ExportTraceServiceRequest()
    span_pb = request.resource_spans.add().scope_spans.add().spans.add()
    span_pb.trace_id = bytes.fromhex(TRACE)
    span_pb.span_id = bytes.fromhex("6000000000000001")
    span_pb.name = "user_turn"
    span_pb.start_time_unix_nano = NS
    span_pb.end_time_unix_nano = NS + 1_000_000_000
    span_pb.attributes.add(key="session.id", value=AnyValue(string_value="proto-call"))
    span_pb.attributes.add(key="lk.pii.user_transcript", value=AnyValue(string_value="From Protobuf"))
    raw = gzip.compress(request.SerializeToString())
    res = client.post(f"{URL}/traces", content=raw, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/x-protobuf", "Content-Encoding": "gzip",
    })
    assert res.status_code == 200 and res.headers["content-type"].startswith("application/x-protobuf")
    ExportTraceServiceResponse.FromString(res.content)
    assert only_session(client)["turns"][0]["text"] == "From Protobuf"


def test_unrelated_telemetry_is_acknowledged_without_a_session(client, token):
    http = span("GET /health", "7000000000000001", 0, 1, {"http.route": "/health"})
    res = send(client, token, "traces", traces(http, scope="http"))
    assert res.status_code == 200
    assert client.get(f"{WS}/sessions").json()["items"] == []


def test_receiver_auth_and_bad_payloads(client, token):
    assert client.post(f"{URL}/traces", json={}).status_code == 401
    runtime = client.post(f"{WS}/tokens", json={"scopes": ["runtime"]}).json()["token"]
    assert send(client, runtime, "traces", {}).status_code == 403
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post(f"{URL}/traces", content=b"not-json", headers={**headers, "Content-Type": "application/json"}).status_code == 400
    assert client.post(f"{URL}/traces", content=b"{}", headers={**headers, "Content-Type": "text/plain"}).status_code == 415
    assert client.post(f"{URL}/traces", content=b"bad-gzip", headers={**headers, "Content-Type": "application/json", "Content-Encoding": "gzip"}).status_code == 400


def test_concurrent_exports_merge_into_one_session(client, token):
    one = span("user_turn", "8000000000000001", 0, 1, {
        "sopops.session_id": "concurrent", "sopops.role": "user", "sopops.text": "First",
    })
    two = span("agent_turn", "8000000000000002", 1, 2, {
        "sopops.session_id": "concurrent", "sopops.role": "agent", "sopops.text": "Second",
    })
    with ThreadPoolExecutor(max_workers=2) as threads:
        requests = [threads.submit(send, client, token, "traces", traces(item)) for item in (two, one)]
        assert [item.result().status_code for item in requests] == [200, 200]
    session = only_session(client)
    assert [turn["text"] for turn in session["turns"]] == ["First", "Second"]
    assert session["started_at"] == T0.isoformat().replace("+00:00", "Z")


def test_first_export_can_contain_multiple_finished_calls(client, token):
    calls = [
        span("conversation", f"{index:016x}", 0, 2, {
            "sopops.session_id": f"call-{index}", "sopops.role": "user", "sopops.text": f"Transcript {index}",
        })
        for index in (1, 2)
    ]
    assert send(client, token, "traces", traces(*calls)).status_code == 200
    sessions = client.get(f"{WS}/sessions").json()["items"]
    assert {(s["external_id"], s["status"], s["turn_count"]) for s in sessions} == {
        ("call-1", "received", 1), ("call-2", "received", 1),
    }


def test_pipecat_placeholder_attributes_are_ignored(client, token):
    tts = span("tts", "9000000000000001", 0, 1, {
        "gen_ai.operation.name": "tts", "gen_ai.provider.name": "cartesia", "gen_ai.request.model": "unknown",
        "voice_id": "NOT_GIVEN", "text": "Your order is ready.",
    })
    res = send(client, token, "traces", traces(tts, scope="pipecat", resource={"service.name": "unknown_service:python"}))
    assert res.status_code == 200
    session = only_session(client)
    assert session["agent_ref"] is None
    assert session["config"] is None


def test_pipecat_openai_input_history_extracts_tool_calls_and_results(client, token):
    history = [
        {"role": "system", "content": "You are a pickup host."},
        {"role": "user", "content": "Is order NW-408 ready?"},
        {"role": "assistant", "tool_calls": [{"id": "call_abc", "type": "function", "function": {"name": "lookup_order", "arguments": '{"order_id":"NW-408"}'}}]},
        {"role": "tool", "tool_call_id": "call_abc", "content": '{"status":"ready_for_pickup"}'},
    ]
    llm = span("llm", "9100000000000001", 1, 2, {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": "openai", "gen_ai.request.model": "gpt-4o-mini",
        "input": history, "output": "Order NW-408 is ready for pickup.",
    })
    assert send(client, token, "traces", traces(llm, scope="pipecat")).status_code == 200
    session = only_session(client)
    assert session["tool_call_count"] == 1
    tc = session["tool_calls"][0]
    assert tc["name"] == "lookup_order" and tc["call_id"] == "call_abc"
    assert tc["arguments"] == {"order_id": "NW-408"} and tc["result"] == {"status": "ready_for_pickup"}


