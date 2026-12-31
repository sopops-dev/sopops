"""LiveKit Agents adapter (`pip install "sopops[livekit]"`).

    from sopops.livekit import attach

    async def entrypoint(ctx: JobContext):
        await ctx.connect()
        session = AgentSession(...)
        ins = await attach(ctx, session, agent="tonys-pizza")
        await session.start(room=ctx.room, agent=Agent(instructions=ins.text))

`attach` fetches the instructions (honoring a release pinned in job or room metadata), keeps the release in
`session.userdata`, and at shutdown posts the session (`session.history` with timestamps and tool calls) to
sopops, with what it ran with: the session's LLM, STT and TTS models and voice (`agent_config`), so sopops can
compare an agent's versions with no extra setup. `test=` names an A/B test and `config=` adds settings. With `stream=True` it also sends each turn and tool call as it happens. Nothing here imports livekit at
import time; the objects are used through their documented attributes and events.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple

from .client import Instructions, SopOps, release_pin
from .stream import SessionStream

if TYPE_CHECKING:  # only for type checkers: the adapter needs no livekit import at runtime
    from livekit.agents import AgentSession, JobContext

log = logging.getLogger("sopops.livekit")

RELEASE_KEY = "sopops_release"
AGENT_KEY = "sopops_agent"


def from_livekit(history: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Map a LiveKit `ChatContext` (`session.history`), or its `to_dict(exclude_timestamp=False)`, to sopops
    `(turns, tool_calls)`. Times are Unix seconds (`at`). A message that repeats the one before it is dropped
    (LiveKit can add a user transcript twice)."""
    data = history.to_dict(exclude_timestamp=False) if hasattr(history, "to_dict") else history
    turns: list[dict[str, Any]] = []
    tools: dict[str, dict[str, Any]] = {}
    for item in data.get("items", []):
        kind, at = item.get("type"), item.get("created_at")
        if kind == "message":
            turn = _message_turn(item.get("role"), item.get("content", []), at, item.get("interrupted", False))
            if not _repeats(turns[-1] if turns else None, turn):
                turns.append(turn)
        elif kind == "function_call":
            name, call_id = item.get("name"), item.get("call_id")
            turns.append(_tool_turn(name, item.get("arguments"), at))
            tools[call_id] = {"name": name, "arguments": item.get("arguments"), "call_id": call_id, "at": at}
        elif kind == "function_call_output" and item.get("call_id") in tools:
            tools[item["call_id"]].update(result=item.get("output"), is_error=bool(item.get("is_error", False)))
    return turns, list(tools.values())


def _message_turn(role: Any, content: Any, at: Any, interrupted: Any) -> dict[str, Any]:
    text = " ".join(c for c in content or [] if isinstance(c, str)).strip()
    return {"role": role, "text": text, "at": at, "interrupted": bool(interrupted)}


def _tool_turn(name: Any, arguments: Any, at: Any) -> dict[str, Any]:
    return {"role": "tool", "text": f"{name}({arguments if arguments is not None else ''})", "name": name, "at": at}


def _repeats(prev: Mapping[str, Any] | None, turn: Mapping[str, Any]) -> bool:
    """LiveKit can add a user transcript twice."""
    return prev is not None and prev["role"] == turn["role"] and prev["text"] == turn["text"] and prev.get("name") is None


def pinned_release(ctx: JobContext) -> int | None:
    """A release pinned for this call in the job's dispatch metadata, else the room's metadata."""
    job = getattr(ctx, "job", None)
    room = getattr(ctx, "room", None)
    pin = release_pin(getattr(job, "metadata", None))
    return pin if pin is not None else release_pin(getattr(room, "metadata", None))


async def attach(
    ctx: JobContext,
    session: AgentSession[Any],
    agent: str | None = None,
    *,
    client: SopOps | None = None,
    release: int | None = None,
    fallback: str | None = None,
    stream: bool = False,
    nudges: bool = False,
    test: str | None = None,
    config: Mapping[str, Any] | None = None,
    variables: Mapping[str, Any] | None = None,
    on_guidance: Callable[[Mapping[str, Any]], Any] | None = None,
) -> Instructions:
    """Fetch the agent's instructions, note the release in `session.userdata`, and post the session at shutdown.

    `agent`: the LiveKit agent identifier, such as its name or phone number; default: the job's agent name.
    `release` pins one; default: a pin in job or room metadata, else the live release. `fallback`: text to use if
    sopops is down and nothing is cached (see `SopOps.fetch_instructions`). Call it after `ctx.connect()` for room
    metadata.

    `stream=True` also sends each turn and tool call while the call runs (see `record_session`).
    `test`: an A/B test this call is part of. `config`: settings to report beyond the models `agent_config` reads
    (`{"version": "v2", "turn_detection": "eou"}`); they win over what's read.
    `variables`: values for `{{placeholders}}` only this call knows, like the time or the caller. They're filled
    here, in your process, so they never reach sopops. A placeholder you pass no value for is left as it is and
    listed in `ins.unfilled`, so you can log one that shouldn't be there.
    `nudges=True` streams the session and adds Hosted guidance privately to the agent's next reply.
    Supply `on_guidance` to handle nudges yourself instead (sync or async)."""
    client = client or SopOps()
    agent = agent or ctx.job.agent_name
    if not agent:
        raise ValueError("pass agent= when the LiveKit job has no agent name")
    pin = release if release is not None else pinned_release(ctx)
    ins = await client.fetch_platform_instructions("livekit", agent, pin, fallback=fallback, variables=variables)
    _remember(session, ins)
    record_session(ctx, session, client=client, agent=ins.agent, stream=stream or nudges, test=test, config=config,
                   nudges=nudges and ins.source != "fallback", on_guidance=on_guidance if ins.source != "fallback" else None)
    return ins


def record_session(
    ctx: JobContext,
    session: AgentSession[Any],
    *,
    client: SopOps | None = None,
    agent: str | None = None,
    release: int | None = None,
    stream: bool = False,
    nudges: bool = False,
    test: str | None = None,
    config: Mapping[str, Any] | None = None,
    on_guidance: Callable[[Mapping[str, Any]], Any] | None = None,
) -> None:
    """Post `session.history` to sopops when the job shuts down, keyed by the job id (rooms get reused), with
    `release`, else the release `attach` noted in `session.userdata`. Errors are logged, never raised into shutdown.

    `stream=True` also opens the session now and sends each turn and tool call as it happens, in batches from a
    background task (see `SessionStream`); it never blocks or raises into the agent. The full post at shutdown
    still happens and replaces what was streamed. See `attach` for `test`, `config`, `nudges` and `on_guidance`.
    Automatic nudges require a non-realtime agent using `llm_node`."""
    client = client or SopOps()
    started = datetime.now(timezone.utc)
    injector = _NextReply(session) if nudges and on_guidance is None else None
    callback = injector.queue if injector else on_guidance
    live = _stream(ctx, session, client, agent, release, started, callback, test, config) if stream or nudges else None
    if injector:
        injector.stream = live
        session.on("conversation_item_added", injector.on_item)

    async def send(reason: str = "") -> None:
        if injector:
            injector.clear()
        if live is not None:
            await live.aclose()
        try:
            turns, tool_calls = from_livekit(session.history)
            userdata = _userdata(session)
            body = {
                "platform": "livekit",
                "external_id": ctx.job.id,
                "agent": agent or _get(userdata, AGENT_KEY) or ctx.job.agent_name or None,
                "release": release if release is not None else _get(userdata, RELEASE_KEY),
                "started_at": started.isoformat(),
                "ended_at": datetime.now(timezone.utc).isoformat(),
                "turns": turns,
                "tool_calls": tool_calls,
                "metadata": {"room": ctx.room.name, "shutdown_reason": reason},
                "test": test,
                "config": {**agent_config(session), **dict(config or {})},
            }
            # stay inside the job's shutdown budget (LiveKit's graceful shutdown is 10s by default)
            await client.post_session(body, retries=1, timeout=3.0)
        except Exception as e:  # noqa: BLE001 - a failed post must not break shutdown
            log.error("sopops: couldn't send session %s: %s", getattr(ctx.job, "id", "?"), e)

    ctx.add_shutdown_callback(send)


class _Request(NamedTuple):
    """An LLM request that carried nudges."""

    chat_ctx: Any  # LiveKit adds the reply to this context when it's spoken, and the results of the tools it called
    seen: set[int]  # ids of the items that were already there
    nudges: list[Mapping[str, Any]]
    at: str


class _NextReply:
    """Use a private copy at inference time. Updating the agent's stored context can miss
    the in-flight reply and persist stale guidance into subsequent turns.

    A request is not a reply: LiveKit drafts replies before the caller has finished and discards them, and a
    reply that calls a tool takes several requests. So a nudge goes into every request until a reply that had
    it is spoken (or it goes stale), and only then counts as applied.
    """

    def __init__(self, session: AgentSession[Any]) -> None:
        self.session = session
        self.stream: SessionStream | None = None
        self._agent: Any = None
        self._restore: Callable[[], None] | None = None
        self._queued: dict[str, Mapping[str, Any]] = {}
        self._timers: dict[str, asyncio.TimerHandle] = {}
        self._requests: deque[_Request] = deque(maxlen=8)
        self._spoken: set[str] = set()

    def clear(self) -> None:
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()
        self._queued.clear()
        if self._restore:
            restore, self._restore = self._restore, None
            try:
                restore()
            except Exception:
                log.warning("sopops: unable to restore LiveKit LLM node")

    def on_item(self, event: Any) -> None:
        """Report the nudges once a reply generated with them is spoken, in full or until interrupted."""
        try:
            message = event.item
            if getattr(message, "role", None) != "assistant" or self.stream is None:
                return
            for request in self._requests:
                if any(i is message for i in request.chat_ctx.items):
                    for item in request.nudges:
                        if item["id"] not in self._spoken:
                            self._spoken.add(item["id"])
                            self.stream.guidance_applied(item, request.at)
        except Exception:
            log.warning("sopops: unable to confirm LiveKit guidance")

    def _continued(self, chat_ctx: Any) -> set[str]:
        """The nudges of the reply whose tool this request answers."""
        # Later turns keep the tool's result in their history, so only what follows the last thing said counts.
        items: set[int] = set()
        for i in reversed(chat_ctx.items):
            if getattr(i, "role", None) in ("user", "assistant"):
                break
            items.add(id(i))
        return {
            item["id"]
            for request in self._requests
            if any(
                getattr(i, "type", None) == "function_call_output" and id(i) not in request.seen and id(i) in items
                for i in request.chat_ctx.items
            )
            for item in request.nudges
        }

    def _drop(self, uid: str) -> None:
        item = self._queued.pop(uid, None)
        if timer := self._timers.pop(uid, None):
            timer.cancel()
        if item and uid not in self._spoken and self.stream:
            self.stream.guidance_dropped(item)

    def _expire(self, uid: str) -> None:
        # A reply being spoken may already have it. The next request settles that one.
        if not any(item["id"] == uid for request in self._requests for item in request.nudges):
            self._drop(uid)

    def _take(self, chat_ctx: Any) -> list[Mapping[str, Any]]:
        """The queued nudges this request gets. The rest are done or stale, and leave the queue."""
        stream = self.stream
        if stream is None or stream.on_guidance is None or self.session.current_agent is not self._agent:
            return []  # handed off: they wait for this agent to return, or expire
        # The reply's own tool results are newer than its nudges, but don't replace them.
        continued = self._continued(chat_ctx)
        for uid, item in list(self._queued.items()):
            if uid not in continued and (uid in self._spoken or not stream.valid_guidance(item)):
                self._drop(uid)
        if not self._queued:
            self.clear()
        return list(self._queued.values())

    def queue(self, item: Mapping[str, Any]) -> None:
        agent = self.session.current_agent
        if agent is not self._agent:
            for uid in list(self._queued):
                self._drop(uid)
            self.clear()
        self._queued[item["id"]] = item
        left = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")) - datetime.now(timezone.utc)
        # The event loop can't hold a timer for years.
        self._timers[item["id"]] = asyncio.get_running_loop().call_later(min(left.total_seconds(), 3600), self._expire, item["id"])
        if self._restore is None:
            self._install(agent)
        log.debug("sopops: queued LiveKit guidance")

    def _install(self, agent: Any) -> None:
        original = agent.llm_node
        overridden = "llm_node" in getattr(agent, "__dict__", {})

        def restore() -> None:
            if agent.llm_node is guided:
                if overridden:
                    agent.llm_node = original
                else:
                    delattr(agent, "llm_node")  # restore the original descriptor

        def guided(chat_ctx: Any, tools: Any, model_settings: Any) -> Any:
            try:
                nudges = self._take(chat_ctx) if self._restore is restore else []
                if nudges:
                    private = chat_ctx.copy()
                    private.add_message(role="system", content=_guidance(nudges))
                    seen = {id(i) for i in chat_ctx.items}
                    self._requests.append(_Request(chat_ctx, seen, nudges, datetime.now(timezone.utc).isoformat()))
                    chat_ctx = private
                    log.debug("sopops: added guidance to a LiveKit LLM request")
            except Exception:
                log.warning("sopops: unable to apply LiveKit guidance")
            return original(chat_ctx, tools, model_settings)

        agent.llm_node = guided
        self._agent, self._restore = agent, restore


def _guidance(nudges: list[Mapping[str, Any]]) -> str:
    # The caller may have settled it after the nudge was decided.
    return (
        "Private guidance for your next reply. Apply it naturally without mentioning this note. "
        "Skip anything the conversation or a tool result already settles. "
        + "\n".join(item["text"] for item in nudges)
    )


def _stream(
    ctx: JobContext, session: AgentSession[Any], client: SopOps, agent: str | None, release: int | None, started: datetime, on_guidance: Callable[[Mapping[str, Any]], Any] | None,
    test: str | None = None, config: Mapping[str, Any] | None = None,
) -> SessionStream:
    """Open a SessionStream for the job and feed it from the session's `conversation_item_added` and
    `function_tools_executed` events."""
    userdata = _userdata(session)
    live = SessionStream(
        client,
        {
            "platform": "livekit",
            "external_id": ctx.job.id,
            "channel": "voice",
            "agent": agent or _get(userdata, AGENT_KEY) or ctx.job.agent_name or None,
            "release": release if release is not None else _get(userdata, RELEASE_KEY),
            "started_at": started.isoformat(),
            "metadata": {"room": ctx.room.name},
            "test": test,
            "config": {**agent_config(session), **dict(config or {})},
        },
        on_guidance=on_guidance,
        flush_interval=0 if on_guidance is not None else 0.5,
    )
    home: list[str] = []  # the id of the agent the job started streaming under, known from the first handoff
    last: list[dict[str, Any]] = []  # the last turn sent, to drop repeats like from_livekit does

    def on_item(event: Any) -> None:
        try:
            item = event.item
            if getattr(item, "type", None) == "agent_handoff" and getattr(item, "old_agent_id", None):
                # The job still streams under the original agent's controls, so they wait until it's back.
                if not home:
                    home.append(item.old_agent_id)
                live.on_guidance = on_guidance if getattr(item, "new_agent_id", None) == home[0] else None
                return
            if getattr(item, "type", "message") != "message":
                return
            turn = _message_turn(item.role, item.content, getattr(item, "created_at", None), getattr(item, "interrupted", False))
            if not _repeats(last[0] if last else None, turn):
                last[:] = [turn]
                live.turn(turn)
        except Exception as e:  # noqa: BLE001 - never raise into the agent
            log.warning("sopops: couldn't stream a conversation item: %s", e)

    def on_tools(event: Any) -> None:
        try:
            outputs = list(getattr(event, "function_call_outputs", None) or [])
            by_id = {out.call_id: out for out in outputs if getattr(out, "call_id", None)}
            for i, call in enumerate(event.function_calls):
                out = by_id.get(call.call_id) if by_id else (outputs[i] if i < len(outputs) else None)
                at = getattr(call, "created_at", None)
                turn = _tool_turn(call.name, call.arguments, at)
                last[:] = [turn]
                live.turn(turn)
                tool_call = {"name": call.name, "arguments": call.arguments, "call_id": call.call_id, "at": at}
                if out is not None:
                    tool_call.update(result=out.output, is_error=bool(getattr(out, "is_error", False)))
                live.tool_call(tool_call)
        except Exception as e:  # noqa: BLE001 - never raise into the agent
            log.warning("sopops: couldn't stream a tool call: %s", e)

    session.on("conversation_item_added", on_item)
    session.on("function_tools_executed", on_tools)
    live.start()
    return live


def agent_config(session: Any) -> dict[str, Any]:
    """What an `AgentSession` runs with: `llm`, `stt`, `tts` as `<provider>/<model>` (LiveKit Inference models are
    already written that way), and `voice` when the TTS keeps one. Whatever a plugin doesn't say is left out."""
    out: dict[str, Any] = {}
    for role in ("llm", "stt", "tts"):
        try:
            part = getattr(session, role, None)
        except Exception:  # noqa: BLE001 - a property that can't answer leaves the setting out
            part = None
        if part is None:
            continue
        name = _model_name(getattr(part, "provider", None), getattr(part, "model", None))
        if name:
            out[role] = name
        if role == "tts":
            opts = getattr(part, "_opts", None)
            voice = getattr(part, "voice", None) or getattr(opts, "voice", None) or getattr(opts, "voice_id", None)
            if isinstance(voice, str) and voice:
                out["voice"] = voice
    return out


def _model_name(provider: Any, model: Any) -> str | None:
    model = model if isinstance(model, str) and model.lower() not in ("", "unknown") else None
    provider = provider if isinstance(provider, str) and provider.lower() not in ("", "unknown", "livekit") else None
    if not model:
        return None
    return model if "/" in model or not provider else f"{_provider_name(provider)}/{model}"


def _provider_name(provider: str) -> str:
    """Some plugins report their API host as the provider (`api.anthropic.com`): keep the company's name."""
    host = provider.lower().split("://")[-1].split("/")[0]
    labels = [p for p in host.split(".") if p]
    return labels[-2] if len(labels) >= 2 else host


def _userdata(session: Any) -> Any:
    try:
        return session.userdata
    except (ValueError, AttributeError):  # LiveKit raises ValueError when no userdata was set
        return None


def _get(userdata: Any, key: str) -> Any:
    return userdata.get(key) if isinstance(userdata, Mapping) else getattr(userdata, key, None)


def _remember(session: Any, ins: Instructions) -> None:
    userdata = _userdata(session)
    if userdata is None:
        session.userdata = {RELEASE_KEY: ins.release, AGENT_KEY: ins.agent}
    elif isinstance(userdata, dict):
        userdata[RELEASE_KEY], userdata[AGENT_KEY] = ins.release, ins.agent
    else:
        try:
            setattr(userdata, RELEASE_KEY, ins.release)
            setattr(userdata, AGENT_KEY, ins.agent)
        except AttributeError:
            log.warning("sopops: can't note the release on %s; add a %s field to it", type(userdata).__name__, RELEASE_KEY)


__all__ = ["agent_config", "attach", "from_livekit", "pinned_release", "record_session"]
