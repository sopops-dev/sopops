"""OTLP/HTTP receiver for voice-agent traces and logs, in JSON or Protobuf."""

from __future__ import annotations

import json
import zlib
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest, ExportLogsServiceResponse
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest, ExportTraceServiceResponse

from ..capture import otel
from ..jobs import Jobs
from ..runtime.service import BadRequest
from ..store import Store
from ..tokens import INGEST

MAX_BODY = 10 * 1024 * 1024
JSON = "application/json"
PROTOBUF = "application/x-protobuf"
PROTOBUF_TYPES = {PROTOBUF, "application/protobuf"}


def router(store: Store, jobs: Jobs) -> APIRouter:
    r = APIRouter()
    bearer = HTTPBearer(auto_error=False, description="A token with the ingest scope (Settings → Access).")
    responses = {
        200: {"description": "OTLP export response.", "content": {
            PROTOBUF: {"schema": {"type": "string", "format": "binary"}},
            JSON: {"schema": {"type": "object"}},
        }},
        400: {"description": "Invalid OTLP payload."},
        401: {"description": "Missing, unknown, expired or revoked token."},
        403: {"description": "The token lacks the ingest scope."},
        413: {"description": "The OTLP payload is over 10 MiB."},
        415: {"description": "Use application/json or application/x-protobuf, optionally gzip encoded."},
    }

    async def receive(workspace: str, request: Request, background: BackgroundTasks, signal: str,
                      credentials: HTTPAuthorizationCredentials | None) -> Response:
        await run_in_threadpool(store.tokens.check, workspace, f"Bearer {credentials.credentials}" if credentials else None, INGEST)
        raw = await _body(request)
        def ingest() -> bool:
            body, protobuf = _decode(raw, request.headers.get("content-type", ""), request.headers.get("content-encoding", ""), signal)
            convert = otel.trace_updates if signal == "traces" else otel.log_updates
            try:
                updates = convert(body)
            except (ValueError, RecursionError, OverflowError):
                raise BadRequest("invalid OTLP data") from None
            if updates:
                for ref in store.sessions.close_idle(workspace):
                    jobs.process_session(ref, background)
            otel.apply(store, jobs, workspace, updates, background)
            return protobuf

        protobuf = await run_in_threadpool(ingest)
        return _success(signal, protobuf)

    @r.post("/v1/workspaces/{workspace}/otel/v1/traces", tags=["otel"], responses=responses, response_class=Response,
            openapi_extra={"requestBody": {"required": True, "content": {
                PROTOBUF: {"schema": {"type": "string", "format": "binary", "description": "ExportTraceServiceRequest"}},
                JSON: {"schema": {"type": "object", "description": "ExportTraceServiceRequest in OTLP JSON"}},
            }}},)
    async def otel_traces(workspace: str, request: Request, background: BackgroundTasks,
                          credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Response:
        """Receive OTLP traces. Speech and tool spans update an open session as each export arrives. A conversation,
        agent_session or call span closes it. Content-Type: application/x-protobuf or application/json; gzip works."""
        return await receive(workspace, request, background, "traces", credentials)

    @r.post("/v1/workspaces/{workspace}/otel/v1/logs", tags=["otel"], responses=responses, response_class=Response,
            openapi_extra={"requestBody": {"required": True, "content": {
                PROTOBUF: {"schema": {"type": "string", "format": "binary", "description": "ExportLogsServiceRequest"}},
                JSON: {"schema": {"type": "object", "description": "ExportLogsServiceRequest in OTLP JSON"}},
            }}},)
    async def otel_logs(workspace: str, request: Request, background: BackgroundTasks,
                        credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Response:
        """Receive OTLP logs. Records with a conversation role and content update an open session. Session or
        conversation end events close it. Content-Type: application/x-protobuf or application/json; gzip works."""
        return await receive(workspace, request, background, "logs", credentials)

    return r


async def _body(request: Request) -> bytes:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY:
        raise HTTPException(413, "The OTLP request is over 10 MiB")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise HTTPException(413, "The OTLP request is over 10 MiB")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode(raw: bytes, content_type: str, content_encoding: str, signal: str) -> tuple[dict[str, Any], bool]:
    media = content_type.partition(";")[0].strip().lower()
    protobuf = media in PROTOBUF_TYPES
    if media != JSON and not protobuf:
        raise HTTPException(415, "Use application/json or application/x-protobuf for OTLP")
    encoding = content_encoding.strip().lower()
    if encoding in {"gzip", "x-gzip"}:
        try:
            # A bounded decompressor prevents a small gzip body expanding without limit.
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = decoder.decompress(raw, MAX_BODY + 1)
            if len(raw) > MAX_BODY or decoder.unconsumed_tail:
                raise HTTPException(413, "The decoded OTLP request is over 10 MiB")
            if not decoder.eof or decoder.unused_data:
                raise BadRequest("the gzip body isn't valid")
        except zlib.error:
            raise BadRequest("the gzip body isn't valid") from None
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "The decoded OTLP request is over 10 MiB")
    elif encoding not in {"", "identity"}:
        raise HTTPException(415, "OTLP supports identity or gzip content encoding")
    try:
        if protobuf:
            request = ExportTraceServiceRequest() if signal == "traces" else ExportLogsServiceRequest()
            request.ParseFromString(raw)
            return MessageToDict(request), True
        body = json.loads(raw)
    except (ValueError, RecursionError, DecodeError):
        raise BadRequest(f"the body isn't a valid OTLP {'Protobuf' if protobuf else 'JSON'} request") from None
    if not isinstance(body, dict):
        raise BadRequest("the OTLP body must be an object")
    root = "resourceSpans" if signal == "traces" else "resourceLogs"
    snake = "resource_spans" if signal == "traces" else "resource_logs"
    if body and not isinstance(body.get(root, body.get(snake)), list):
        raise BadRequest(f"the OTLP body must contain a {root} array")
    return body, False


def _success(signal: str, protobuf: bool) -> Response:
    if not protobuf:
        return Response(content=b"{}", media_type=JSON, headers={"Cache-Control": "no-store"})
    response = ExportTraceServiceResponse() if signal == "traces" else ExportLogsServiceResponse()
    return Response(content=response.SerializeToString(), media_type=PROTOBUF, headers={"Cache-Control": "no-store"})
