"""OpenTelemetry sessions from OTLP traces and logs.

The receiver understands the GenAI conventions, OpenInference, LiveKit Agents and Pipecat. Explicit ``sopops_*``
attributes win. Telemetry becomes the same open, event and close writes as the other live captures. A full canonical
session post with the same external id remains the final authority.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterable

from ..pipeline.normalize import ROLES
from ..schemas import SessionClose, SessionEventIn, SessionOpen, ToolCallIn, TurnIn

log = logging.getLogger("sopops.otel")

if TYPE_CHECKING:
    from fastapi import BackgroundTasks

    from ..jobs import Jobs
    from ..store import Store

PLATFORM = "otel"
SOURCE = "otel"
MAX_EXTERNAL_ID = 256

_EXPLICIT_IDS = ("sopops.session_id", "sopops.session.id", "sopops_session_id")
_SESSION_KEYS = (*_EXPLICIT_IDS,
    "session.id", "gen_ai.conversation.id", "conversation.id",
    "conversation_id", "vapi.call.id", "elevenlabs.conversation_id", "call.id", "telephony.call_id",
    "lk.room_sid", "room_id", "room.sid", "job_id",
)
_AGENT_KEYS = (
    "sopops.agent", "sopops.agent_id", "sopops.agent.id", "sopops_agent", "gen_ai.agent.name", "gen_ai.agent.id",
    "lk.agent_name", "lk.agent_label", "agent.name", "agent.id", "service.name",
)
_VERSION_KEYS = ("sopops.version_ref", "sopops.version", "gen_ai.agent.version", "agent.version", "service.version")
_ROOT_SPANS = {"agent_session", "conversation", "voice_conversation", "voice_session", "session", "call", "phone_call"}
_END_EVENTS = {
    "session.end", "session.ended", "session_end", "conversation.end", "conversation.ended", "conversation_end",
    "call.end", "call.ended", "call_end", "end_of_call", "end_of_call_report", "agent_session.end",
}
_CONTENT_KEYS = (
    "sopops.text", "gen_ai.message.content", "message.content", "content", "text", "message", "transcript",
    "user_transcript", "agent_response", "response", "output", "value",
)
_USER_TEXT_KEYS = ("lk.pii.user_transcript", "lk.pii.user_input", "user_transcript", "user_input")
_AGENT_TEXT_KEYS = ("lk.pii.response.text", "agent_response", "response.text", "text_output")
_MESSAGE_EVENTS = {
    "gen_ai.user.message": "user", "gen_ai.assistant.message": "agent", "gen_ai.choice": "agent",
    "gen_ai.system.message": "system", "gen_ai.tool.message": "tool",
    "user_transcript": "user", "agent_response": "agent",
}
_ID_RE = re.compile(r"^[0-9a-fA-F]+$")
_INDEXED_MESSAGE_RE = re.compile(r"^(?P<prefix>[^:]+?)\.(?P<index>\d+)\.message\.(?P<field>.+)$")


@dataclass
class Update:
    """One conversation's changes from one OTLP request."""

    opening: SessionOpen
    events: list[SessionEventIn] = field(default_factory=list)
    close: SessionClose | None = None


@dataclass
class _Record:
    kind: str
    name: str
    attrs: dict[str, Any]
    resource: dict[str, Any]
    scope: str
    trace_id: str
    span_id: str
    parent_id: str = ""
    start_ns: int | None = None
    end_ns: int | None = None
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def at_ns(self) -> int | None:
        return self.end_ns or self.start_ns


@dataclass
class _Call:
    external_id: str
    started_ns: int | None = None
    ended_ns: int | None = None
    agent: str | None = None
    release: int | None = None
    version_ref: str | None = None
    channel: str = "voice"
    test: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=lambda: {"source": SOURCE})
    events: list[SessionEventIn] = field(default_factory=list)
    seen: set[int] = field(default_factory=set)
    relevant: bool = False
    partial: bool = False

    def note(self, record: _Record) -> None:
        if record.start_ns and (self.started_ns is None or record.start_ns < self.started_ns):
            self.started_ns = record.start_ns
        if record.trace_id:
            traces = self.metadata.setdefault("otel_trace_ids", [])
            if record.trace_id not in traces:
                traces.append(record.trace_id)
        if record.scope:
            scopes = self.metadata.setdefault("otel_scopes", [])
            if record.scope not in scopes:
                scopes.append(record.scope)
        resources = self.metadata.setdefault("otel_resources", [])
        safe = _safe_resource(record.resource)
        if safe and safe not in resources:
            resources.append(safe)
        platform = _platform(record)
        if platform:
            self.metadata.setdefault("voice_platform", platform)
        if sid := _session_id(record.attrs):
            self.metadata.setdefault("otel_conversation_id", sid[:256])


# --- OTLP JSON to conversation updates ---------------------------------------------------------


def trace_updates(body: dict[str, Any]) -> list[Update]:
    """Convert an ExportTraceServiceRequest, decoded to its OTLP JSON shape."""
    records: list[_Record] = []
    for resource_span in _list(body, "resourceSpans", "resource_spans"):
        if not isinstance(resource_span, dict):
            continue
        resource = _resource(resource_span)
        for scope_span in _list(resource_span, "scopeSpans", "scope_spans"):
            if not isinstance(scope_span, dict):
                continue
            scope = _scope(scope_span)
            for span in _list(scope_span, "spans"):
                if isinstance(span, dict):
                    records.append(_span_record(span, resource, scope))
    return _updates(records)


def log_updates(body: dict[str, Any]) -> list[Update]:
    """Convert an ExportLogsServiceRequest, decoded to its OTLP JSON shape."""
    records: list[_Record] = []
    for resource_log in _list(body, "resourceLogs", "resource_logs"):
        if not isinstance(resource_log, dict):
            continue
        resource = _resource(resource_log)
        for scope_log in _list(resource_log, "scopeLogs", "scope_logs"):
            if not isinstance(scope_log, dict):
                continue
            scope = _scope(scope_log)
            for log in _list(scope_log, "logRecords", "log_records"):
                if isinstance(log, dict):
                    records.append(_log_record(log, resource, scope))
    return _updates(records)


def _span_record(span: dict[str, Any], resource: dict[str, Any], scope: str) -> _Record:
    return _Record(
        kind="span", name=str(span.get("name") or ""), attrs={**resource, **_attributes(span.get("attributes"))},
        resource=resource, scope=scope, trace_id=_identifier(span.get("traceId", span.get("trace_id"))),
        span_id=_identifier(span.get("spanId", span.get("span_id"))),
        parent_id=_identifier(span.get("parentSpanId", span.get("parent_span_id"))),
        start_ns=_nanos(span.get("startTimeUnixNano", span.get("start_time_unix_nano"))),
        end_ns=_nanos(span.get("endTimeUnixNano", span.get("end_time_unix_nano"))), data=span,
    )


def _log_record(log: dict[str, Any], resource: dict[str, Any], scope: str) -> _Record:
    attrs = {**resource, **_attributes(log.get("attributes"))}
    at = _nanos(log.get("timeUnixNano", log.get("time_unix_nano"))) or _nanos(log.get("observedTimeUnixNano", log.get("observed_time_unix_nano")))
    return _Record(
        kind="log", name=str(log.get("eventName", log.get("event_name")) or attrs.get("event.name") or ""), attrs=attrs,
        resource=resource, scope=scope, trace_id=_identifier(log.get("traceId", log.get("trace_id"))),
        span_id=_identifier(log.get("spanId", log.get("span_id"))), start_ns=at, end_ns=at, data=log,
    )


def _updates(records: list[_Record]) -> list[Update]:
    # Some instrumentations put the conversation id only on the root span. Use it for id-less children in the same
    # export, while retaining the trace id fallback for platforms that stamp no conversation id at all.
    by_trace: dict[str, set[str]] = {}
    for record in records:
        sid = _record_session_id(record)
        if sid and record.trace_id:
            by_trace.setdefault(record.trace_id, set()).add(sid)
    calls: dict[str, _Call] = {}
    for record in records:
        ids = by_trace.get(record.trace_id, set())
        sid = _record_session_id(record) or (next(iter(ids)) if len(ids) == 1 else record.trace_id if not ids else None)
        if not sid:
            continue
        call = calls.setdefault(sid, _Call(_bounded_id(sid)))
        call.note(record)
        if _relevant(record):
            call.relevant = True
        if record.kind == "span":
            _span(call, record)
        else:
            _log(call, record)
    out: list[Update] = []
    for call in calls.values():
        if not call.relevant:
            continue
        opening = SessionOpen(
            platform=PLATFORM, external_id=call.external_id, channel="text" if call.channel == "text" else "voice",
            agent=call.agent, release=call.release, version_ref=call.version_ref,
            started_at=_datetime(call.started_ns), metadata=call.metadata, test=call.test, config=call.config,
        )
        close = SessionClose(ended_at=_datetime(call.ended_ns), partial=call.partial) if call.ended_ns else None
        out.append(Update(opening=opening, events=sorted(call.events, key=lambda e: (_event_time(e), e.seq)), close=close))
    return out


def _bounded_id(value: str) -> str:
    value = value.strip()
    if len(value) <= MAX_EXTERNAL_ID:
        return value
    return f"otel-{hashlib.sha256(value.encode()).hexdigest()}"


# --- Spans, events and logs -------------------------------------------------------------------


def _span(call: _Call, record: _Record) -> None:
    attrs, name = record.attrs, _normal_name(record.name)
    operation = _normal_name(str(attrs.get("gen_ai.operation.name") or attrs.get("service.operation") or ""))
    oi_kind = _normal_name(str(attrs.get("openinference.span.kind") or ""))
    started, ended = record.start_ns, record.end_ns

    if ended and name in _ROOT_SPANS and (not record.parent_id or name in {"agent_session", "conversation", "voice_conversation"}):
        _end(call, ended, attrs)
    if _truthy(attrs.get("sopops.session_end")) or _truthy(attrs.get("sopops.session.end")):
        _end(call, ended or started, attrs)

    for index, event in enumerate(_list(record.data, "events")):
        if not isinstance(event, dict):
            continue
        event_attrs = {**attrs, **_attributes(event.get("attributes"))}
        event_name = str(event.get("name") or event_attrs.get("event.name") or "")
        at = _nanos(event.get("timeUnixNano", event.get("time_unix_nano"))) or ended or started
        _message(call, event_name, event_attrs, None, at, f"{record.trace_id}:{record.span_id}:event:{index}:{event_name}")
        if _normal_name(event_name) in _END_EVENTS:
            _end(call, at, event_attrs)

    if _tool_span(name, operation, oi_kind, attrs):
        status = record.data.get("status")
        if isinstance(status, dict) and status.get("code") in (2, "STATUS_CODE_ERROR"):
            attrs = {**attrs, "tool.is_error": True}
        _tool(call, attrs, started or ended, f"tool-span:{record.trace_id}:{record.span_id}")
        # Tool spans also carry model and session attributes, but their input/output fields are payloads, not turns.
        _config(call, attrs, operation or "tool")
        return

    user = _first(attrs, _USER_TEXT_KEYS)
    if user is not None:
        _turn(call, "user", user, f"user-span:{record.trace_id}:{record.span_id}", started or ended, attrs)

    input_messages = _first(attrs, ("gen_ai.input.messages", "llm.input_messages")) or _indexed_messages(attrs, "llm.input_messages")
    output_messages = _first(attrs, ("gen_ai.output.messages", "llm.output_messages")) or _indexed_messages(attrs, "llm.output_messages")
    if input_messages is not None and user is None:
        _input_messages(call, input_messages, record)
    if output_messages is not None:
        _output_messages(call, output_messages, record)

    # LiveKit's node and Pipecat's response spans carry plain text instead of structured messages.
    response = _first(attrs, _AGENT_TEXT_KEYS)
    if response is not None and output_messages is None:
        _turn(call, "agent", response, f"agent-span:{record.trace_id}:{record.span_id}", ended or started, attrs)

    is_model = operation in {"chat", "generate_content", "text_completion", "llm", "llm_response"} or oi_kind in {"llm", "chain"} or "llm" in name
    if is_model:
        raw_input = _first(attrs, ("input.value", "input"))
        raw_output = _first(attrs, ("output.value", "output"))
        if input_messages is None and raw_input is not None and user is None:
            _input_messages(call, raw_input, record)
        if output_messages is None and response is None and raw_output is not None:
            _output_messages(call, raw_output, record)

    transcript = attrs.get("transcript")
    if transcript is not None and user is None and input_messages is None:
        final = attrs.get("is_final", attrs.get("isFinal"))
        if final is not False and str(final).lower() != "false":
            role = _transcript_role(name, operation, attrs)
            if role:
                _turn(call, role, transcript, f"transcript:{record.trace_id}:{record.span_id}", ended or started, attrs)

    if operation == "tts" and _platform(record) == "pipecat" and attrs.get("text"):
        _turn(call, "agent", attrs["text"], f"tts:{record.trace_id}:{record.span_id}", started or ended, attrs)
    if "sopops.role" in attrs:
        _message(call, name, attrs, None, ended or started, f"span:{record.trace_id}:{record.span_id}")
    _config(call, attrs, operation or name)


def _log(call: _Call, record: _Record) -> None:
    raw = _value(record.data.get("body"))
    parsed = _json_value(raw)
    body = parsed if isinstance(parsed, (dict, list)) else raw
    key = f"log:{record.trace_id}:{record.span_id}:{record.at_ns}:{record.name}"
    _message(call, record.name, record.attrs, body, record.at_ns, key)
    if record.name == "gen_ai.client.inference.operation.details":
        attrs = {**(body if isinstance(body, dict) else {}), **record.attrs}
        if attrs.get("gen_ai.input.messages") is not None:
            _input_messages(call, attrs["gen_ai.input.messages"], record)
        if attrs.get("gen_ai.output.messages") is not None:
            _output_messages(call, attrs["gen_ai.output.messages"], record)
    if _normal_name(record.name) in _END_EVENTS or _truthy(record.attrs.get("sopops.session_end")):
        _end(call, record.at_ns, record.attrs)
    _config(call, record.attrs, _normal_name(record.name))


def _message(call: _Call, name: str, attrs: dict[str, Any], body: Any, at_ns: int | None, key: str) -> None:
    """One structured GenAI event or an explicitly roled OTLP log. Arbitrary application logs stay out of transcripts."""
    normal = _normal_name(name)
    data = body if isinstance(body, dict) else {}
    role = _role(_first(attrs, ("sopops.role", "gen_ai.role", "message.role", "role", "speaker")) or data.get("role") or normal)
    content = body if not isinstance(body, (dict, list)) else _message_content(data)
    if content is None:
        content = _first(attrs, _CONTENT_KEYS)
    if role == "tool" and _first(attrs, ("gen_ai.tool.name", "tool.name", "lk.function_tool.name")):
        _tool(call, {**attrs, "gen_ai.tool.call.result": data or content}, at_ns, key)
    elif role:
        if isinstance(content, (dict, list)):
            content = _message_content(content)
        if content is not None:
            _turn(call, role, content, key, at_ns, attrs)


def _input_messages(call: _Call, raw: Any, record: _Record) -> None:
    messages = _messages(raw)
    if not messages:
        if isinstance(raw, str):
            _turn(call, "user", raw, f"input:{record.trace_id}:{record.span_id}", record.start_ns or record.end_ns, record.attrs)
        return
    # Capture live system/developer prompts when gen_ai.system_instructions wasn't explicitly set on the span.
    if "prompt" not in call.config:
        sys_parts = [
            text
            for m in messages
            if str(m.get("role") or "").strip().lower() in {"system", "developer"}
            and (text := _message_content(m)) is not None
            and text.strip()
        ]
        if sys_parts:
            call.config.setdefault("prompt", "\n\n".join(sys_parts))
    # Extract tool calls and their results from LLM history (e.g. Pipecat OpenAILLMService carries them in `input`).
    # Deduplicated by `tool_call_id` so cumulative history across later turns stays idempotent.
    tool_names: dict[str, str] = {}
    for mi, message in enumerate(messages):
        for pi, part in enumerate(_tool_parts(message)):
            cid = _first(part, ("id", "call_id", "tool_call_id"))
            name = _first(part, ("name", "tool_name"))
            if cid and name:
                tool_names[str(cid)] = str(name)
            if cid:
                _tool_part(call, part, record, f"in:{mi}:{pi}")
        if _role(message.get("role")) == "tool":
            cid = _first(message, ("tool_call_id", "call_id", "id"))
            name = _first(message, ("name", "tool_name")) or (tool_names.get(str(cid)) if cid else None)
            if cid and name:
                _tool(
                    call,
                    {
                        "gen_ai.tool.name": name,
                        "gen_ai.tool.call.id": cid,
                        "gen_ai.tool.call.result": _first(message, ("content", "output", "result", "response")),
                    },
                    record.start_ns or record.end_ns,
                    f"tool-in:{record.trace_id}:{cid}",
                )
    # LLM history is cumulative. Only the user messages after the last assistant response are new on this request.
    last_agent = max((i for i, m in enumerate(messages) if _role(m.get("role")) == "agent"), default=-1)
    for index, message in enumerate(messages[last_agent + 1:], start=last_agent + 1):
        if _role(message.get("role")) != "user":
            continue
        text = _message_content(message)
        if text is not None:
            key = f"history:{record.trace_id}:user:{index}:{_text(text)}"
            _turn(call, "user", text, key, record.start_ns or record.end_ns, record.attrs)


def _output_messages(call: _Call, raw: Any, record: _Record) -> None:
    messages = _messages(raw)
    if not messages:
        if raw is not None and not isinstance(raw, (dict, list)):
            _turn(call, "agent", raw, f"output:{record.trace_id}:{record.span_id}", record.end_ns or record.start_ns, record.attrs)
        elif isinstance(raw, dict):
            text = _message_content(raw)
            if text is not None:
                _turn(call, "agent", text, f"output:{record.trace_id}:{record.span_id}", record.end_ns or record.start_ns, record.attrs)
        return
    for mi, message in enumerate(messages):
        role = _role(message.get("role")) or "agent"
        text = _message_content(message)
        if text is not None:
            _turn(call, role, text, f"output:{record.trace_id}:{record.span_id}:{mi}", record.end_ns or record.start_ns, record.attrs)
        for pi, part in enumerate(_tool_parts(message)):
            _tool_part(call, part, record, f"{mi}:{pi}")


def _tool_part(call: _Call, part: dict[str, Any], record: _Record, suffix: str) -> None:
    kind = _normal_name(str(part.get("type") or ""))
    cid = _first(part, ("id", "call_id", "tool_call_id"))
    attrs = {
        "gen_ai.tool.name": _first(part, ("name", "tool_name")) or "tool",
        "gen_ai.tool.call.id": cid,
        "gen_ai.tool.call.arguments": _first(part, ("arguments", "parameters", "input")),
    }
    if kind in {"tool_call_response", "function_call_output", "tool_result"}:
        attrs["gen_ai.tool.call.result"] = _first(part, ("response", "result", "output", "content"))
    key = f"tool:{record.trace_id}:{cid or f'{record.span_id}:{suffix}'}"
    _tool(call, attrs, record.start_ns or record.end_ns, key)


def _tool(call: _Call, attrs: dict[str, Any], at_ns: int | None, key: str) -> None:
    name = _first(attrs, ("gen_ai.tool.name", "tool.name", "lk.function_tool.name", "function_name"))
    if name is None:
        return
    cid = _first(attrs, ("gen_ai.tool.call.id", "tool.call.id", "lk.function_tool.id", "tool_call_id"))
    arguments = _first(attrs, ("gen_ai.tool.call.arguments", "tool.parameters", "lk.pii.function_tool.arguments", "arguments"))
    result = _first(attrs, ("gen_ai.tool.call.result", "lk.pii.function_tool.output", "output.value", "result"))
    error = _truthy(attrs.get("lk.function_tool.is_error")) or _truthy(attrs.get("tool.is_error")) or attrs.get("error.type") == "tool_error"
    call_id = str(cid) if cid is not None else None
    payload = ToolCallIn(name=str(name), call_id=call_id, arguments=_json_value(arguments), result=_json_value(result), is_error=error, at=_datetime(at_ns))
    call.events.append(SessionEventIn(seq=_seq(f"tool-call:{call_id or key}"), type="tool_call", tool_call=payload))
    _add(call, SessionEventIn(seq=_seq(f"tool-turn:{call_id or key}"), type="turn", turn=TurnIn(role="tool", text=str(name), name=str(name), call_id=call_id, at=_datetime(at_ns))))
    call.relevant = True


def _turn(call: _Call, role: str, text: Any, key: str, at_ns: int | None, attrs: dict[str, Any]) -> None:
    value = _text(text).strip()
    if not value:
        return
    extra: dict[str, Any] = {}
    for target, keys in {
        "interrupted": ("lk.interrupted", "llm.interrupted", "turn.was_interrupted", "interrupted"),
        "confidence": ("lk.transcript_confidence", "confidence"),
    }.items():
        found = _first(attrs, keys)
        if found is not None:
            extra[target] = found
    _add(call, SessionEventIn(seq=_seq(f"turn:{key}:{role}:{value}"), type="turn", turn=TurnIn(role=role, text=value, at=_datetime(at_ns), **extra)))
    call.relevant = True


def _add(call: _Call, event: SessionEventIn) -> None:
    if event.seq not in call.seen:
        call.seen.add(event.seq)
        call.events.append(event)


# --- Session fields ---------------------------------------------------------------------------


def _end(call: _Call, at_ns: int | None, attrs: dict[str, Any]) -> None:
    if at_ns:
        call.ended_ns = max(call.ended_ns or 0, at_ns)
    call.relevant = True
    if _truthy(attrs.get("sopops.partial")) or _truthy(attrs.get("session.incomplete")):
        call.partial = True


def _relevant(record: _Record) -> bool:
    if record.kind == "log":
        return False  # Only recognized messages and lifecycle events create sessions from logs.
    if _session_id(record.attrs) or _normal_name(record.name) in _ROOT_SPANS | _END_EVENTS:
        return True
    if any(key.startswith(("sopops.", "gen_ai.", "lk.", "llm.", "openinference.")) for key in record.attrs):
        return True
    name = _normal_name(record.name)
    if any(word in name for word in ("stt", "tts", "llm", "speech", "transcript", "user_turn", "agent_turn", "function_tool")):
        return True
    return bool(_role(record.name) and (_first(record.attrs, _CONTENT_KEYS) is not None or record.data.get("body") is not None))


def _real_setting(value: Any) -> bool:
    return value is not None and str(value).strip().lower() not in {"", "unknown", "not_given", "none", "null"}


def _config(call: _Call, attrs: dict[str, Any], operation: str) -> None:
    agent = _first(attrs, _AGENT_KEYS)
    if isinstance(agent, str) and agent.strip().lower().startswith("unknown_service"):
        agent = None
    explicit_agent = _first(attrs, _AGENT_KEYS[:4])
    if explicit_agent:
        call.metadata["otel_explicit_agent"] = True
    if agent is not None and (call.agent is None or explicit_agent):
        call.agent = str(agent)[:256]
    release = _first(attrs, ("sopops.release", "sopops_release"))
    if release is not None:
        try:
            call.release = int(release)
        except (TypeError, ValueError):
            pass
    version = _first(attrs, _VERSION_KEYS)
    if version is not None:
        call.version_ref = str(version)[:256]
    channel = _first(attrs, ("sopops.channel", "conversation.type"))
    if str(channel).lower() == "text":
        call.channel = "text"
    test = _first(attrs, ("sopops.test", "sopops_test"))
    if test is not None:
        call.test = str(test)[:128]
    model = _first(attrs, ("gen_ai.response.model", "gen_ai.request.model", "llm.model", "stt.model", "tts.model"))
    target = "stt" if "stt" in operation else "tts" if "tts" in operation else "llm" if operation in {"chat", "generate_content", "text_completion", "llm", "llm_response"} or "llm" in operation else None
    if _real_setting(model) and target:
        provider = _first(attrs, ("gen_ai.provider.name", f"{target}.provider"))
        call.config.setdefault(target, f"{provider}/{model}" if _real_setting(provider) and "/" not in str(model) else str(model))
    voice = _first(attrs, ("sopops.voice", "tts.voice", "tts.voice_id", "voice_id", "lk.tts.voice"))
    if _real_setting(voice):
        call.config.setdefault("voice", voice)
    instructions = attrs.get("gen_ai.system_instructions")
    if instructions is not None:
        call.config.setdefault("prompt", _instructions(instructions))
    explicit = _json_value(_first(attrs, ("sopops.config", "sopops_config")))
    if isinstance(explicit, dict):
        call.config.update(explicit)
    for key, value in attrs.items():
        if key.startswith("sopops.config."):
            call.config[key.removeprefix("sopops.config.")] = value


def _platform(record: _Record) -> str | None:
    explicit = _first(record.attrs, ("sopops.platform", "voice.platform"))
    if explicit:
        return str(explicit)
    keys = record.attrs.keys()
    scope = record.scope.lower()
    if "livekit" in scope or any(key.startswith(("lk.", "livekit.")) for key in keys):
        return "livekit"
    if "pipecat" in scope:
        return "pipecat"
    if "openinference" in scope or any(key.startswith("openinference.") for key in keys):
        return "openinference"
    return None


# --- Applying updates -------------------------------------------------------------------------


def apply(store: Store, jobs: Jobs, workspace: str, updates: Iterable[Update], background: BackgroundTasks) -> None:
    """Apply OTLP updates in order. Retry-safe event ids make an exporter retry a no-op."""
    for update in updates:
        opening = update.opening
        opened = store.sessions.open(workspace, opening)
        if opened.status == "open":
            ref, accepted = store.sessions.merge_otel(workspace, opening, update.events)
            if accepted:
                jobs.session_event(ref, [e.model_dump(mode="json", exclude_none=True) for e in accepted])
        if update.close is not None:
            done = store.sessions.close(
                workspace, PLATFORM, opening.external_id, update.close.ended_at, update.close.partial,
            )
            if done.changed:
                _sync_otel_prompt(store, jobs, workspace, opening, done.id)
                jobs.process_session(done.ref, background)


def _sync_otel_prompt(store: Store, jobs: Jobs, workspace: str, opening: SessionOpen, session_id: str) -> None:
    """When a closed OTel session carried a live system prompt, auto-structure / version it before checking."""
    from sqlmodel import Session as DbSession

    from ..orm import PromptText, SessionRecord
    from . import prompt_sync

    raw_prompt: str | None = None
    cfg_prompt = (opening.config or {}).get("prompt")
    if isinstance(cfg_prompt, str) and cfg_prompt.strip():
        raw_prompt = cfg_prompt
    agent_id = opening.agent
    platform = str((opening.metadata or {}).get("voice_platform") or "livekit")

    if raw_prompt is None or not agent_id:
        with DbSession(store.engine) as db:
            rec = db.get(SessionRecord, session_id)
            if rec is not None:
                agent_id = agent_id or rec.agent_id or rec.agent_ref or "default-agent"
                ph = (rec.config or {}).get("prompt")
                if raw_prompt is None and isinstance(ph, str):
                    pt = db.get(PromptText, (workspace, ph))
                    if pt is not None:
                        raw_prompt = pt.text
    if not raw_prompt:
        return
    try:
        prompt_sync.on_otel_session_prompt(
            store,
            workspace,
            agent_id or "default-agent",
            raw_prompt,
            platform=platform,
            ai=jobs.ai,
        )
    except Exception:
        log.exception("otel: prompt auto-structure failed for %s/%s", workspace, agent_id)


# --- Message and attribute helpers -------------------------------------------------------------


def _attributes(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return {str(k): _value(v) for k, v in raw.items()}
    out: dict[str, Any] = {}
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("key") is not None:
            out[str(item["key"])] = _value(item.get("value"))
    return out


def _value(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    for key in ("stringValue", "string_value", "boolValue", "bool_value", "intValue", "int_value", "doubleValue", "double_value"):
        if key in raw:
            value = raw[key]
            if key in {"intValue", "int_value"}:
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return value
            return value
    for key in ("arrayValue", "array_value"):
        if key in raw:
            values = raw[key] or {}
            return [_value(v) for v in _list(values, "values")]
    for key in ("kvlistValue", "kvlist_value"):
        if key in raw:
            return _attributes(_list(raw[key] or {}, "values"))
    for key in ("bytesValue", "bytes_value"):
        if key in raw:
            return raw[key]
    return raw


def _resource(raw: dict[str, Any]) -> dict[str, Any]:
    resource = raw.get("resource") or {}
    return _attributes(resource.get("attributes")) if isinstance(resource, dict) else {}


def _scope(raw: dict[str, Any]) -> str:
    scope = raw.get("scope") or raw.get("instrumentationScope") or raw.get("instrumentation_scope") or {}
    return str(scope.get("name") or "") if isinstance(scope, dict) else ""


def _list(raw: dict[str, Any], *keys: str) -> list[Any]:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, list):
            return value
    return []


def _first(attrs: dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        value = attrs.get(key)
        if value is not None and value != "":
            return value
    return None


def _session_id(attrs: dict[str, Any]) -> str | None:
    value = _first(attrs, _SESSION_KEYS)
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def _record_session_id(record: _Record) -> str | None:
    # Pipecat puts the conversation id on the parent and turn spans, but not on STT/TTS/LLM children.
    if _platform(record) == "pipecat" and record.trace_id and not _first(record.attrs, _EXPLICIT_IDS):
        return record.trace_id
    return _session_id(record.attrs)


def _identifier(raw: Any) -> str:
    if raw is None:
        return ""
    value = str(raw).strip()
    if len(value) in (16, 32) and _ID_RE.fullmatch(value):
        return value.lower()
    try:
        decoded = base64.b64decode(value, validate=True)
        return decoded.hex() if len(decoded) in (8, 16) else value
    except (ValueError, TypeError):
        return value


def _nanos(raw: Any) -> int | None:
    try:
        value = int(raw)
        return value if 0 < value < 1 << 64 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _datetime(ns: int | None) -> datetime | None:
    return datetime.fromtimestamp(ns / 1_000_000_000, timezone.utc) if ns else None


def _event_time(event: SessionEventIn) -> float:
    item = event.turn or event.tool_call
    if item is None or item.at is None:
        return 0
    if isinstance(item.at, datetime):
        return item.at.timestamp()
    return float(item.at)


def _seq(key: str) -> int:
    # Stable across exporter retries and independent receiver processes. The high bit stays clear for JSON and SQLite.
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") & ((1 << 53) - 1)


def _messages(raw: Any) -> list[dict[str, Any]]:
    raw = _json_value(raw)
    if isinstance(raw, dict) and isinstance(raw.get("messages"), list):
        raw = raw["messages"]
    if isinstance(raw, dict):
        raw = [raw]
    return [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []


def _message_content(message: Any) -> Any:
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return None
    if message.get("type") in ("blob", "audio", "uri"):
        return message.get("transcript")
    for key in ("content", "text", "message", "response", "output", "value", "transcript"):
        value = message.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            texts = [_message_content(part) for part in value if not _is_tool_part(part)]
            return "\n".join(_text(text) for text in texts if text is not None and _text(text)) or None
        if isinstance(value, dict):
            text = _message_content(value)
            if text is not None:
                return text
    parts = message.get("parts")
    if isinstance(parts, list):
        texts = [_message_content(part) for part in parts if not _is_tool_part(part)]
        return "\n".join(_text(text) for text in texts if text is not None and _text(text)) or None
    return None


def _tool_parts(message: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("tool_calls", "toolCalls", "function_calls"):
        parts = message.get(key)
        if isinstance(parts, list):
            return [{**p, **(p["function"] if isinstance(p.get("function"), dict) else {})} for p in parts if isinstance(p, dict)]
    for key in ("parts", "content"):
        parts = message.get(key)
        if isinstance(parts, list):
            return [p for p in parts if _is_tool_part(p)]
    return []


def _is_tool_part(part: Any) -> bool:
    return isinstance(part, dict) and _normal_name(str(part.get("type") or "")) in {
        "tool_call", "function_call", "tool_use", "tool_call_response", "function_call_output", "tool_result",
    }


def _indexed_messages(attrs: dict[str, Any], prefix: str) -> list[dict[str, Any]] | None:
    found: dict[int, dict[str, Any]] = {}
    for key, value in attrs.items():
        match = _INDEXED_MESSAGE_RE.match(key)
        if not match or match.group("prefix") != prefix:
            continue
        index, field_name = int(match.group("index")), match.group("field")
        target = found.setdefault(index, {})
        if field_name == "role":
            target["role"] = value
        elif field_name in {"content", "content.text", "content.value"}:
            target["content"] = value
    return [found[i] for i in sorted(found)] or None


def _tool_span(name: str, operation: str, oi_kind: str, attrs: dict[str, Any]) -> bool:
    return operation == "execute_tool" or oi_kind == "tool" or name in {"function_tool", "llm_tool_call", "execute_tool", "tool_call"} or (
        _first(attrs, ("gen_ai.tool.name", "tool.name", "lk.function_tool.name")) is not None and
        _first(attrs, ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result", "lk.pii.function_tool.arguments", "lk.pii.function_tool.output", "tool.parameters")) is not None
    )


def _transcript_role(name: str, operation: str, attrs: dict[str, Any]) -> str | None:
    explicit = attrs.get("transcript.is_input")
    if explicit is not None:
        return "user" if _truthy(explicit) else "agent"
    if "stt" in name or "stt" in operation or "user" in name:
        return "user"
    if "tts" in name or "tts" in operation or "agent" in name:
        return "agent"
    return _role(_first(attrs, ("role", "speaker", "message.role")))


def _role(raw: Any) -> str | None:
    value = _normal_name(str(raw or ""))
    return ROLES.get(value) or _MESSAGE_EVENTS.get(value)


def _instructions(raw: Any) -> str:
    raw = _json_value(raw)
    if isinstance(raw, str):
        return raw
    messages = _messages(raw)
    texts = [_message_content(m) for m in (messages or ([raw] if isinstance(raw, dict) else []))]
    return "\n".join(_text(t) for t in texts if t is not None)


def _safe_resource(resource: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in resource.items()
        if key in {"service.name", "service.namespace", "service.version", "deployment.environment.name"} and isinstance(value, str)
    }


def _normal_name(raw: str) -> str:
    return raw.strip().lower().replace("-", "_").replace(" ", "_")


def _truthy(raw: Any) -> bool:
    return raw is True or (isinstance(raw, (int, float)) and raw != 0) or (isinstance(raw, str) and raw.lower() in {"1", "true", "yes", "on"})


def _json_value(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return raw


def _text(raw: Any) -> str:
    return raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
