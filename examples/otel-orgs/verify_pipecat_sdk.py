"""Verify SopOps OTLP ingestion using the real `pipecat-ai` SDK and `OTLPSpanExporter`.

Supports two modes:
- Default (offline): local traced STT/LLM/TTS services verifying Pipecat 1.19's wire spans with no API keys.
- `--real-openai`: pulls `OPENAI_API_KEY` into memory from AWS Secrets Manager (`sopops/dev/voice-tests`)
  and runs Pipecat's real `OpenAILLMService` (with a real `lookup_order` function tool call) and
  `OpenAITTSService`, exporting real OTLP/HTTP Protobuf spans to a live SopOps server.

Example:
    uv run --no-project --python 3.12 \
      --with "pipecat-ai[openai]>=1.0" \
      --with "opentelemetry-sdk" \
      --with "opentelemetry-exporter-otlp-proto-http" \
      python examples/otel-orgs/verify_pipecat_sdk.py \
      --base-url http://127.0.0.1:8496 --workspace pipecat-sdk-verify --real-openai
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import AsyncGenerator

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    EndFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.utils.tracing.service_decorators import traced_llm, traced_stt, traced_tts

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aws_secrets import load_voice_test_secrets  # noqa: E402


class _SpyExporter(SpanExporter):
    def __init__(self, inner: SpanExporter) -> None:
        self.inner = inner
        self.spans: list[dict] = []

    def export(self, spans: list[ReadableSpan]) -> SpanExportResult:
        for s in spans:
            self.spans.append({
                "name": s.name,
                "scope": s.instrumentation_scope.name if s.instrumentation_scope else "",
                "trace_id": format(s.context.trace_id, "032x"),
                "attributes": dict(s.attributes or {}),
            })
        return self.inner.export(spans)

    def shutdown(self) -> None:
        self.inner.shutdown()


class _TracedSTT(STTService):
    @traced_stt
    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        yield TranscriptionFrame(text="", user_id="caller", timestamp="")


class _TracedLLM(LLMService):
    def __init__(self, reply: str, **kwargs):
        super().__init__(**kwargs)
        self._model_name = "claude-haiku-4-5"
        self._reply = reply

    @traced_llm
    async def _process_context(self, context: LLMContext) -> None:
        await self.push_frame(LLMFullResponseStartFrame())
        await self.push_frame(LLMTextFrame(text=self._reply))
        await self.push_frame(LLMFullResponseEndFrame())

    async def process_frame(self, frame: Frame, direction) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            await self._process_context(frame.context)
        else:
            await self.push_frame(frame, direction)


class _TracedTTS(TTSService):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._model_name = "sonic-2"
        self._voice_id = "ava"

    @traced_tts
    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame, None]:
        yield TTSStartedFrame(context_id=context_id)
        yield TTSStoppedFrame(context_id=context_id)


def _api(base: str, method: str, path: str, body: dict | None = None, token: str | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base.rstrip('/')}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


async def run_check(
    base_url: str,
    workspace: str,
    token: str | None,
    agent: str,
    call_id: str,
    *,
    real_openai: bool = False,
    model: str = "gpt-4o-mini",
) -> dict:
    if not token:
        token = _api(base_url, "POST", f"/v1/workspaces/{workspace}/tokens", {"name": "pipecat-sdk-verify", "scopes": ["ingest"]})["token"]

    endpoint = f"{base_url.rstrip('/')}/v1/workspaces/{workspace}/otel/v1/traces"
    exporter = _SpyExporter(OTLPSpanExporter(endpoint=endpoint, headers={"Authorization": f"Bearer {token}"}))
    # Stamp sopops.agent on the Resource so it appears on Turn 1 while the call is still open.
    provider = TracerProvider(resource=Resource.create({"service.name": "northwind-pipecat", "sopops.agent": agent}))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    user_line = "Hi, can you check pickup order NW-408 for me?"
    tool_invoked: list[dict] = []
    live_states: list[dict] = []

    if real_openai:
        from pipecat.services.openai.llm import OpenAILLMService
        from pipecat.services.openai.tts import OpenAITTSService

        openai_key = os.environ.get("OPENAI_API_KEY") or load_voice_test_secrets(required=("OPENAI_API_KEY",))["OPENAI_API_KEY"]
        llm: LLMService = OpenAILLMService(api_key=openai_key, model=model)
        tts: TTSService = OpenAITTSService(api_key=openai_key, voice="alloy", model="gpt-4o-mini-tts")

        async def handle_lookup(params: FunctionCallParams) -> None:
            tool_invoked.append(dict(params.arguments))
            await params.result_callback({"order_id": params.arguments.get("order_id"), "status": "ready_for_pickup", "desk": "front desk"})

        lookup_fn = FunctionSchema(
            name="lookup_order",
            description="Look up a Northwind Retail pickup order by order ID.",
            properties={"order_id": {"type": "string", "description": "Order ID such as NW-408"}},
            required=["order_id"],
        )
        llm.register_function("lookup_order", handle_lookup)
        tools = ToolsSchema(standard_tools=[lookup_fn])
        context = LLMContext(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are the Northwind Retail pickup desk voice host. "
                        "Always call lookup_order before answering an order status question. "
                        "Keep your reply to one short spoken sentence."
                    ),
                }
            ],
            tools=tools,
        )
        aggregators = LLMContextAggregatorPair(context)
        pipeline = Pipeline([_TracedSTT(), aggregators.user(), llm, tts, aggregators.assistant()])
    else:
        agent_line = "Your pickup order NW-408 is ready at the front desk."
        llm = _TracedLLM(agent_line)
        tts = _TracedTTS()
        context = LLMContext(messages=[
            {"role": "system", "content": "You are the Northwind Retail pickup desk."},
            {"role": "user", "content": user_line},
        ])
        pipeline = Pipeline([_TracedSTT(), llm, tts])

    task = PipelineTask(
        pipeline,
        params=PipelineParams(enable_metrics=True),
        enable_tracing=True,
        enable_turn_tracking=True,
        conversation_id=call_id,
        additional_span_attributes={"sopops.agent": agent},
    )
    runner = PipelineRunner(handle_sigint=False)

    async def drive() -> None:
        try:
            await asyncio.sleep(0.25)
            await task.queue_frames([
                VADUserStartedSpeakingFrame(),
                TranscriptionFrame(text=user_line, user_id="caller", timestamp="", finalized=True),
                VADUserStoppedSpeakingFrame(),
            ])
            # Wait for the STT span to open the live session
            match = None
            for _ in range(30):
                await asyncio.sleep(0.2)
                items = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions?platform=otel")["items"]
                match = next((i for i in items if i["status"] == "open"), None)
                if match is not None:
                    break
            assert match is not None, "expected open session mid-call after STT"
            live_states.append({"stage": "after_stt", "id": match["id"], "status": match["status"], "agent_ref": match["agent_ref"]})

            if real_openai:
                # Wait up to 20s for real OpenAI tool call + final spoken reply + TTS span
                detail_mid = None
                for _ in range(40):
                    await asyncio.sleep(0.5)
                    detail_mid = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions/{match['id']}")
                    if any(t["role"] == "agent" and t["text"] for t in detail_mid["turns"]):
                        break
                assert detail_mid is not None
                assert detail_mid["status"] == "open", detail_mid
                assert any(t["role"] == "agent" and t["text"] for t in detail_mid["turns"]), detail_mid["turns"]
                live_states.append({
                    "stage": "after_openai_llm_tts",
                    "id": match["id"],
                    "status": detail_mid["status"],
                    "turns": len(detail_mid["turns"]),
                    "tool_calls": len(detail_mid["tool_calls"]),
                })
            else:
                await task.queue_frames([LLMContextFrame(context=context)])
                await asyncio.sleep(0.45)
                detail_mid = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions/{match['id']}")
                assert detail_mid["status"] == "open", detail_mid
                assert any(t["role"] == "agent" and t["text"] for t in detail_mid["turns"]), detail_mid["turns"]
                live_states.append({"stage": "after_llm", "id": match["id"], "status": detail_mid["status"], "turns": len(detail_mid["turns"])})

            await task.queue_frames([EndFrame()])
        except Exception:
            await task.cancel()
            raise

    await asyncio.gather(runner.run(task), drive())
    provider.force_flush()

    session_id = live_states[0]["id"]
    final = _api(base_url, "GET", f"/v1/workspaces/{workspace}/sessions/{session_id}")
    assert final["status"] != "open", f"expected conversation span to close session, got {final['status']}"
    assert final["agent_ref"] == agent, final["agent_ref"]
    assert final["metadata"].get("voice_platform") == "pipecat", final["metadata"]
    assert final["metadata"].get("otel_conversation_id") == call_id, final["metadata"]
    assert any(t["role"] == "user" and "NW-408" in t["text"] for t in final["turns"]), final["turns"]
    assert any(t["role"] == "agent" and t["text"] for t in final["turns"]), final["turns"]
    if real_openai:
        assert any(tc["name"] == "lookup_order" and tc.get("arguments") and tc.get("result") for tc in final["tool_calls"]), final["tool_calls"]
    assert "NOT_GIVEN" not in json.dumps(final.get("config") or {}), final.get("config")

    return {
        "mode": "real-openai" if real_openai else "offline-sdk",
        "endpoint": endpoint,
        "call_id": call_id,
        "spans_exported": [s["name"] for s in exporter.spans],
        "span_details": [{"name": s["name"], "scope": s["scope"], "keys": sorted(s["attributes"].keys())} for s in exporter.spans],
        "tool_invoked_in_pipecat": tool_invoked,
        "live_states": live_states,
        "final": {
            "id": final["id"],
            "external_id": final["external_id"],
            "agent_ref": final["agent_ref"],
            "status": final["status"],
            "voice_platform": final["metadata"].get("voice_platform"),
            "otel_conversation_id": final["metadata"].get("otel_conversation_id"),
            "config": final["config"],
            "turns": [(t["role"], t["text"]) for t in final["turns"]],
            "tool_calls": final["tool_calls"],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("SOPOPS_BASE", "http://127.0.0.1:8496"))
    parser.add_argument("--workspace", default=os.environ.get("SOPOPS_WORKSPACE", "pipecat-sdk-verify"))
    parser.add_argument("--token", default=os.environ.get("SOPOPS_TOKEN"))
    parser.add_argument("--agent", default="pickup-desk")
    parser.add_argument("--call-id", default=f"pipecat-sdk-{int(time.time())}")
    parser.add_argument("--real-openai", action="store_true", help="Use real OpenAILLMService + OpenAITTSService via AWS Secrets Manager")
    parser.add_argument("--model", default="gpt-4o-mini")
    args = parser.parse_args()
    result = asyncio.run(
        run_check(args.base_url, args.workspace, args.token, args.agent, args.call_id, real_openai=args.real_openai, model=args.model)
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
