"""Maple Returns · Retell AI webhook bridge to SopOps (OTLP/HTTP logs + canonical final POST).

How it works:
- Verifies Retell's `x-retell-signature` (`v=<timestamp>,d=<hmac_sha256>`) in constant time.
- On `transcript_updated`: tracks the last emitted finalized entry per `call_id` so only *new*
  finalized turns and tool calls are emitted to `POST /v1/workspaces/{ws}/otel/v1/logs` with
  `sopops.session_id = call_id`, `sopops.platform = "retell"`, and `sopops.agent = agent_id`.
- On `call_ended` or `call_analyzed`: posts the complete canonical session to
  `POST /v1/workspaces/{ws}/sessions` with `platform = "otel"` and the exact same
  `external_id = call_id`. That reconciles any live gaps and also works as a post-call-only
  fallback when no `transcript_updated` events ever arrived.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request

RETELL_SIGNATURE_HEADER = "x-retell-signature"


class SignatureError(ValueError):
    """Raised when a Retell webhook signature is missing, malformed, or invalid."""


def sign_retell_payload(raw_body: bytes | str, secret: str, timestamp_ms: int | None = None) -> str:
    """Create a Retell `x-retell-signature` header value (`v=<ts>,d=<hex_hmac_sha256>`)."""
    body_text = raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body
    ts = int(time.time() * 1000) if timestamp_ms is None else int(timestamp_ms)
    digest = hmac.new(secret.encode("utf-8"), f"{body_text}{ts}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"v={ts},d={digest}"


def verify_retell_signature(
    raw_body: bytes | str,
    signature: str | None,
    secret: str,
    *,
    max_age_ms: int | None = None,
    now_ms: int | None = None,
) -> int:
    """Verify Retell's `x-retell-signature` header using constant-time HMAC comparison.

    Returns the verified timestamp in milliseconds, or raises `SignatureError`.
    """
    if not secret:
        raise SignatureError("Webhook secret is not configured.")
    if not signature:
        raise SignatureError("Missing x-retell-signature header.")

    parts: dict[str, str] = {}
    for piece in signature.split(","):
        key, sep, val = piece.strip().partition("=")
        if sep and key in ("v", "d") and val:
            parts[key] = val

    if "v" not in parts or "d" not in parts:
        raise SignatureError("Malformed x-retell-signature header.")

    try:
        timestamp_ms = int(parts["v"])
    except ValueError as exc:
        raise SignatureError("Invalid timestamp in x-retell-signature header.") from exc

    if max_age_ms is not None:
        current = int(time.time() * 1000) if now_ms is None else now_ms
        if abs(current - timestamp_ms) > max_age_ms:
            raise SignatureError("Expired x-retell-signature timestamp.")

    body_text = raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{body_text}{timestamp_ms}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, parts["d"]):
        raise SignatureError("Invalid x-retell-signature digest.")
    return timestamp_ms


def _av(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (dict, list)):
        return {"stringValue": json.dumps(value, separators=(",", ":"))}
    return {"stringValue": str(value)}


def _attrs(mapping: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": k, "value": _av(v)} for k, v in mapping.items() if v is not None]


def _parse_json(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _entry_offset_s(entry: dict[str, Any], index: int) -> float:
    if isinstance(entry.get("time_sec"), (int, float)):
        return float(entry["time_sec"])
    words = entry.get("words")
    if isinstance(words, list) and words:
        first = words[0]
        if isinstance(first, dict) and isinstance(first.get("start"), (int, float)):
            return float(first["start"])
    return float(index)


def _iso_from_ms(ms: int | float | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class BridgeResult:
    action: str  # "otel_logs" | "final_post" | "noop"
    call_id: str
    event: str
    emitted_count: int = 0
    status_code: int | None = None
    session_id: str | None = None
    created: bool | None = None
    updated: bool | None = None
    body: dict[str, Any] = field(default_factory=dict)


class RetellBridge:
    """Translates verified Retell webhooks into delta OTLP logs + final canonical session POST."""

    def __init__(
        self,
        *,
        workspace: str,
        ingest_token: str,
        webhook_secret: str,
        http: Any | None = None,
        base_url: str | None = None,
        agent_map: dict[str, str] | None = None,
        default_release: int | None = None,
        max_signature_age_ms: int | None = None,
    ) -> None:
        self.workspace = workspace
        self.ingest_token = ingest_token
        self.webhook_secret = webhook_secret
        self.agent_map = dict(agent_map or {})
        self.default_release = default_release
        self.max_signature_age_ms = max_signature_age_ms
        self._owns_http = http is None
        if http is not None:
            self.http = http
        else:
            if not base_url:
                raise ValueError("Provide either `http` or `base_url`.")
            self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=30.0)
        self._emitted_index: dict[str, int] = {}

    def close(self) -> None:
        if self._owns_http:
            self.http.close()

    def _agent_for(self, call: dict[str, Any]) -> str | None:
        raw = call.get("agent_id")
        if not raw:
            return None
        return self.agent_map.get(str(raw), str(raw))

    def _release_for(self, call: dict[str, Any]) -> int | None:
        meta = call.get("metadata") if isinstance(call.get("metadata"), dict) else {}
        val = meta.get("sopops_release", self.default_release)
        try:
            return int(val) if val is not None else None
        except (TypeError, ValueError):
            return None

    def _entries(self, call: dict[str, Any], payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        top = payload or {}
        raw = (
            top.get("transcript_with_tool_calls")
            or call.get("transcript_with_tool_calls")
            or top.get("transcript_object")
            or call.get("transcript_object")
            or []
        )
        return [e for e in raw if isinstance(e, dict)]

    def handle_webhook(self, raw_body: bytes | str, signature: str | None) -> BridgeResult:
        """Verify signature and forward a Retell webhook event to SopOps."""
        verify_retell_signature(
            raw_body,
            signature,
            self.webhook_secret,
            max_age_ms=self.max_signature_age_ms,
        )
        payload = json.loads(raw_body.decode("utf-8") if isinstance(raw_body, bytes) else raw_body)
        event = str(payload.get("event") or "")
        call = payload.get("call")
        if not isinstance(call, dict) or not call.get("call_id"):
            raise ValueError("Retell webhook payload must contain call.call_id.")

        call_id = str(call["call_id"])
        if event == "transcript_updated":
            return self._handle_transcript_updated(call_id, event, call, payload)
        if event in ("call_ended", "call_analyzed"):
            return self._handle_final_call(call_id, event, call, payload)
        return BridgeResult(action="noop", call_id=call_id, event=event)

    def _handle_transcript_updated(
        self,
        call_id: str,
        event: str,
        call: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> BridgeResult:
        entries = self._entries(call, payload)
        start_idx = self._emitted_index.get(call_id, 0)
        pending = entries[start_idx:]

        # Keep any trailing non-final turn buffered until Retell finalizes it.
        while pending and pending[-1].get("is_final") is False:
            pending.pop()

        if not pending:
            return BridgeResult(action="noop", call_id=call_id, event=event, emitted_count=0)

        start_ms = call.get("start_timestamp") or int(time.time() * 1000)
        start_ns = int(start_ms) * 1_000_000
        agent = self._agent_for(call)
        release = self._release_for(call)
        common_attrs: dict[str, Any] = {
            "sopops.session_id": call_id,
            "sopops.platform": "retell",
            "sopops.agent": agent,
            "sopops.release": release,
        }

        records: list[dict[str, Any]] = []
        for offset_idx, entry in enumerate(pending, start=start_idx):
            at_ns = start_ns + int(_entry_offset_s(entry, offset_idx) * 1_000_000_000)
            role = str(entry.get("role") or "").lower()
            if role in ("user", "agent", "assistant"):
                text = str(entry.get("content") or "").strip()
                if not text:
                    continue
                is_user = role == "user"
                records.append(
                    {
                        "eventName": "gen_ai.user.message" if is_user else "gen_ai.assistant.message",
                        "timeUnixNano": str(at_ns),
                        "body": _av(text),
                        "attributes": _attrs({**common_attrs, "sopops.role": "user" if is_user else "agent"}),
                    }
                )
            elif role == "tool_call_invocation":
                name = str(entry.get("name") or "")
                if not name:
                    continue
                tool_attrs = {
                    **common_attrs,
                    "sopops.role": "tool",
                    "gen_ai.tool.name": name,
                    "gen_ai.tool.call.id": entry.get("tool_call_id"),
                    "gen_ai.tool.call.arguments": entry.get("arguments"),
                }
                records.append(
                    {
                        "eventName": "gen_ai.tool.message",
                        "timeUnixNano": str(at_ns),
                        "attributes": _attrs(tool_attrs),
                    }
                )
            elif role == "tool_call_result":
                name = str(entry.get("name") or "")
                if not name:
                    continue
                tool_attrs = {
                    **common_attrs,
                    "sopops.role": "tool",
                    "gen_ai.tool.name": name,
                    "gen_ai.tool.call.id": entry.get("tool_call_id"),
                }
                records.append(
                    {
                        "eventName": "gen_ai.tool.message",
                        "timeUnixNano": str(at_ns),
                        "body": _av(entry.get("content") or ""),
                        "attributes": _attrs(tool_attrs),
                    }
                )

        self._emitted_index[call_id] = start_idx + len(pending)
        if not records:
            return BridgeResult(action="noop", call_id=call_id, event=event, emitted_count=0)

        otlp_body = {
            "resourceLogs": [
                {
                    "resource": {
                        "attributes": _attrs(
                            {
                                "service.name": "retell-sopops-bridge",
                                "service.namespace": "maple-returns",
                            }
                        )
                    },
                    "scopeLogs": [
                        {
                            "scope": {"name": "retell-bridge"},
                            "logRecords": records,
                        }
                    ],
                }
            ]
        }
        res = self.http.post(
            f"/v1/workspaces/{self.workspace}/otel/v1/logs",
            json=otlp_body,
            headers={"Authorization": f"Bearer {self.ingest_token}"},
        )
        return BridgeResult(
            action="otel_logs",
            call_id=call_id,
            event=event,
            emitted_count=len(records),
            status_code=res.status_code,
            body=res.json() if res.content else {},
        )

    def _handle_final_call(
        self,
        call_id: str,
        event: str,
        call: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> BridgeResult:
        entries = self._entries(call, payload)
        turns: list[dict[str, Any]] = []
        tool_calls_by_id: dict[str, dict[str, Any]] = {}
        tool_call_order: list[str] = []

        for idx, entry in enumerate(entries):
            role = str(entry.get("role") or "").lower()
            offset_s = _entry_offset_s(entry, idx)
            if role in ("user", "agent", "assistant"):
                text = str(entry.get("content") or "").strip()
                if text:
                    turns.append({"role": "user" if role == "user" else "agent", "text": text, "offset_s": offset_s})
            elif role == "tool_call_invocation":
                name = str(entry.get("name") or "")
                cid = str(entry.get("tool_call_id") or f"retell-tc-{idx}")
                if not name:
                    continue
                if cid not in tool_calls_by_id:
                    tool_call_order.append(cid)
                    tool_calls_by_id[cid] = {
                        "name": name,
                        "call_id": cid,
                        "arguments": _parse_json(entry.get("arguments")),
                        "offset_s": offset_s,
                    }
                    turns.append({"role": "tool", "text": name, "name": name, "call_id": cid, "offset_s": offset_s})
                else:
                    tool_calls_by_id[cid]["arguments"] = _parse_json(entry.get("arguments"))
            elif role == "tool_call_result":
                name = str(entry.get("name") or "")
                cid = str(entry.get("tool_call_id") or f"retell-tc-{idx}")
                result_val = _parse_json(entry.get("content"))
                if cid in tool_calls_by_id:
                    tool_calls_by_id[cid]["result"] = result_val
                elif name:
                    tool_call_order.append(cid)
                    tool_calls_by_id[cid] = {
                        "name": name,
                        "call_id": cid,
                        "result": result_val,
                        "offset_s": offset_s,
                    }
                    turns.append({"role": "tool", "text": name, "name": name, "call_id": cid, "offset_s": offset_s})

        session_payload: dict[str, Any] = {
            "platform": "otel",
            "external_id": call_id,
            "channel": "voice",
            "agent": self._agent_for(call),
            "started_at": _iso_from_ms(call.get("start_timestamp")),
            "ended_at": _iso_from_ms(call.get("end_timestamp")),
            "turns": turns,
            "tool_calls": [tool_calls_by_id[cid] for cid in tool_call_order],
            "metadata": {
                "source": "otel",
                "voice_platform": "retell",
                "retell_event": event,
                **({"disconnection_reason": call["disconnection_reason"]} if call.get("disconnection_reason") else {}),
            },
        }
        release = self._release_for(call)
        if release is not None:
            session_payload["release"] = release

        res = self.http.post(
            f"/v1/workspaces/{self.workspace}/sessions",
            json=session_payload,
            headers={"Authorization": f"Bearer {self.ingest_token}"},
        )
        self._emitted_index.pop(call_id, None)
        body = res.json() if res.content else {}
        return BridgeResult(
            action="final_post",
            call_id=call_id,
            event=event,
            emitted_count=len(turns),
            status_code=res.status_code,
            session_id=body.get("id"),
            created=body.get("created"),
            updated=body.get("updated"),
            body=body,
        )


def create_bridge_app(bridge: RetellBridge) -> FastAPI:
    """Optional standalone FastAPI receiver exposing `POST /webhooks/retell`."""
    app = FastAPI(title="Retell to SopOps Bridge")

    @app.post("/webhooks/retell")
    async def retell_webhook(request: Request) -> dict[str, Any]:
        raw = await request.body()
        sig = request.headers.get(RETELL_SIGNATURE_HEADER)
        try:
            result = bridge.handle_webhook(raw, sig)
        except SignatureError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "action": result.action,
            "call_id": result.call_id,
            "event": result.event,
            "emitted_count": result.emitted_count,
            "status_code": result.status_code,
            "session_id": result.session_id,
            "created": result.created,
            "updated": result.updated,
        }

    return app
