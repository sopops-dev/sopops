"""The LiveKit adapter, with stand-ins for JobContext and AgentSession (livekit isn't installed for these tests)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
import respx

from sopops import SessionStream, SopOps
from sopops.livekit import agent_config, attach, from_livekit

URL = "http://sopops.test/v1/workspaces/prod"
AGENT = {"agent": "tonys-pizza", "platform_ref": "livekit:tonys-pizza", "release": 3, "hash": "abc", "prompt": "You are Tony's.", "tools": [], "tool_sops": [], "components": []}

HISTORY = {
    "items": [
        {"type": "message", "role": "assistant", "content": ["Tony's Pizza, how can I help?"], "created_at": 100.0},
        {"type": "message", "role": "user", "content": ["Delivery please."], "created_at": 104.0},
        {"type": "message", "role": "user", "content": ["Delivery please."], "created_at": 104.1},
        {"type": "function_call", "call_id": "c1", "name": "check_zone", "arguments": '{"zip": "10001"}', "created_at": 106.0},
        {"type": "function_call_output", "call_id": "c1", "name": "check_zone", "output": '{"ok": true}', "is_error": False, "created_at": 106.5},
        {"type": "message", "role": "assistant", "content": ["You're in the zone.", {"audio": "..."}], "interrupted": True, "created_at": 108.0},
    ]
}


class History:
    def to_dict(self, exclude_timestamp=True):
        assert exclude_timestamp is False  # timestamps on
        return HISTORY


class Session:
    """Like AgentSession: reading userdata before it's set raises ValueError."""

    def __init__(self, userdata=None):
        self._userdata = userdata
        self.history = History()

    @property
    def userdata(self):
        if self._userdata is None:
            raise ValueError("VoiceSession userdata is not set")
        return self._userdata

    @userdata.setter
    def userdata(self, value):
        self._userdata = value


def ctx(job_metadata="", room_metadata=""):
    callbacks = []
    return SimpleNamespace(
        job=SimpleNamespace(id="AJ_1", agent_name="tonys-pizza", metadata=job_metadata),
        room=SimpleNamespace(name="room-1", metadata=room_metadata),
        add_shutdown_callback=callbacks.append,
        callbacks=callbacks,
    )


def test_from_livekit_maps_turns_and_tools():
    turns, tools = from_livekit(HISTORY)
    assert [t["role"] for t in turns] == ["assistant", "user", "tool", "assistant"]  # the repeat is dropped
    assert turns[1] == {"role": "user", "text": "Delivery please.", "at": 104.0, "interrupted": False}
    assert turns[2]["name"] == "check_zone" and turns[3]["interrupted"] and turns[3]["text"] == "You're in the zone."
    assert tools == [{"name": "check_zone", "arguments": '{"zip": "10001"}', "call_id": "c1", "at": 106.0, "result": '{"ok": true}', "is_error": False}]
    assert from_livekit(History()) == (turns, tools)


@respx.mock
def test_attach_fetches_remembers_the_release_and_posts_at_shutdown(tmp_path):
    get = respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(return_value=httpx.Response(200, json=AGENT))
    post = respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1"}))
    c, session = ctx(), Session()

    async def call():
        ins = await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path))
        assert ins.text == "You are Tony's." and session.userdata == {"sopops_release": 3, "sopops_agent": "tonys-pizza"}
        assert len(c.callbacks) == 1
        await c.callbacks[0]("user_left")

    asyncio.run(call())
    assert "release" not in get.calls.last.request.url.params
    body = json.loads(post.calls.last.request.content)
    assert body["platform"] == "livekit" and body["external_id"] == "AJ_1" and body["agent"] == "tonys-pizza" and body["release"] == 3
    assert body["metadata"] == {"room": "room-1", "shutdown_reason": "user_left"}
    assert body["test"] is None and body["config"] == {}  # this session's models don't say
    assert len(body["turns"]) == 4 and body["tool_calls"][0]["result"] == '{"ok": true}'
    assert post.calls.last.request.headers["Authorization"] == "Bearer tok"


class Model:
    def __init__(self, provider, model, **opts):
        self.provider, self.model, self._opts = provider, model, SimpleNamespace(**opts)


class ModelSession(Session):
    def __init__(self, **parts):
        super().__init__()
        self.llm, self.stt, self.tts = parts.get("llm"), parts.get("stt"), parts.get("tts")


def test_agent_config_reads_the_sessions_models():
    s = ModelSession(llm=Model("livekit", "openai/gpt-4.1-mini"), stt=Model("deepgram", "nova-3"), tts=Model("cartesia", "sonic-2", voice="ava"))
    assert agent_config(s) == {"llm": "openai/gpt-4.1-mini", "stt": "deepgram/nova-3", "tts": "cartesia/sonic-2", "voice": "ava"}
    assert agent_config(ModelSession(llm=Model("unknown", "unknown"))) == {} and agent_config(Session()) == {}
    assert agent_config(ModelSession(llm=Model("api.anthropic.com", "claude-haiku-4-5"))) == {"llm": "anthropic/claude-haiku-4-5"}


@respx.mock
def test_attach_reports_the_models_test_and_config(tmp_path):
    respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(return_value=httpx.Response(200, json=AGENT))
    post = respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1"}))
    c, session = ctx(), ModelSession(llm=Model("anthropic", "claude-haiku-4-5"), tts=Model("cartesia", "sonic-2"))

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), test="haiku-vs-gpt", config={"version": "v2", "tts": "cartesia/sonic-3"})
        await c.callbacks[0]("user_left")

    asyncio.run(call())
    body = json.loads(post.calls.last.request.content)
    assert body["test"] == "haiku-vs-gpt" and body["config"] == {"llm": "anthropic/claude-haiku-4-5", "tts": "cartesia/sonic-3", "version": "v2"}


@respx.mock
def test_a_release_pinned_in_metadata_is_fetched(tmp_path):
    get = respx.get(f"{URL}/agents/tonys-pizza?release=2&platform=livekit").mock(return_value=httpx.Response(200, json={**AGENT, "release": 2}))
    room = respx.get(f"{URL}/agents/tonys-pizza?release=1&platform=livekit").mock(return_value=httpx.Response(200, json={**AGENT, "release": 1}))
    client = SopOps(URL, cache_dir=tmp_path)
    session = Session(userdata=SimpleNamespace(sopops_release=None, sopops_agent=None, order=[]))
    asyncio.run(attach(ctx(job_metadata='{"sopops_release": 2}'), session, "tonys-pizza", client=client))
    assert get.calls.last.request.url.params["release"] == "2" and session.userdata.sopops_release == 2

    asyncio.run(attach(ctx(room_metadata='{"sopops": {"release": 1}}'), Session(userdata={}), "tonys-pizza", client=client))
    assert room.calls.last.request.url.params["release"] == "1"


@respx.mock
def test_a_failed_post_never_breaks_shutdown(tmp_path):
    respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(side_effect=httpx.ConnectError("down"))
    respx.post(f"{URL}/sessions").mock(side_effect=httpx.ConnectError("down"))
    c = ctx()

    async def call():
        ins = await attach(c, Session(), "tonys-pizza", client=SopOps(URL, cache_dir=tmp_path), fallback="Be brief.")
        assert ins.source == "fallback"
        await c.callbacks[0]("done")  # logs, doesn't raise

    asyncio.run(call())


# --- streaming --------------------------------------------------------------------------------------


class StreamingSession(Session):
    """Also like AgentSession's event emitter: `on(event, callback)`, with `emit` for the test to drive it."""

    def __init__(self, userdata=None):
        super().__init__(userdata)
        self.handlers = {}

    def on(self, event, callback):
        self.handlers.setdefault(event, []).append(callback)
        return callback

    def emit(self, event, payload):
        for callback in self.handlers.get(event, []):
            callback(payload)


def said(role, text, at, interrupted=False):
    item = SimpleNamespace(type="message", role=role, content=[text], created_at=at, interrupted=interrupted)
    return SimpleNamespace(item=item)


def tools_ran(call_id, name, arguments, output, at):
    call = SimpleNamespace(name=name, arguments=arguments, call_id=call_id, created_at=at)
    return SimpleNamespace(function_calls=[call], function_call_outputs=[SimpleNamespace(output=output, is_error=False)])


def routes():
    return (
        respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(return_value=httpx.Response(200, json=AGENT)),
        respx.post(f"{URL}/sessions/open").mock(return_value=httpx.Response(201, json={"id": "s1", "created": True})),
        respx.post(f"{URL}/sessions/livekit/AJ_1/events").mock(return_value=httpx.Response(200, json={"accepted": 1, "duplicates": 0})),
        respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1"})),
    )


def sent_events(route):
    return [e for call in route.calls for e in json.loads(call.request.content)["events"]]


@respx.mock
def test_without_stream_nothing_is_sent_until_shutdown(tmp_path):
    _, opened, events, post = routes()
    c, session = ctx(), StreamingSession()

    async def call():
        await attach(c, session, "tonys-pizza", client=SopOps(URL, "tok", cache_dir=tmp_path))
        assert session.handlers == {}
        await c.callbacks[0]("done")

    asyncio.run(call())
    assert not opened.called and not events.called and post.call_count == 1


@respx.mock
def test_stream_sends_turns_and_tool_calls_in_batches_then_the_full_session(tmp_path):
    _, opened, events, post = routes()
    c, session = ctx(), StreamingSession()
    guidance = []

    async def call():
        await attach(c, session, "tonys-pizza", client=SopOps(URL, "tok", cache_dir=tmp_path), stream=True, on_guidance=guidance.append)
        session.emit("conversation_item_added", said("assistant", "Tony's Pizza, how can I help?", 100.0))
        session.emit("conversation_item_added", said("user", "Delivery please.", 104.0))
        session.emit("conversation_item_added", said("user", "Delivery please.", 104.1))  # a repeat: dropped
        session.emit("function_tools_executed", tools_ran("c1", "check_delivery_zone", '{"address": "221 Mercer St"}', '{"in_zone": true}', 106.0))
        await asyncio.sleep(0.7)  # one flush interval
        assert events.call_count == 1  # everything so far went in one batch
        session.emit("conversation_item_added", said("assistant", "You're in the zone.", 108.0, interrupted=True))
        await c.callbacks[0]("user_left")  # sends what's queued, then posts the full session

    asyncio.run(call())
    assert opened.call_count == 1
    body = json.loads(opened.calls.last.request.content)
    assert body["platform"] == "livekit" and body["external_id"] == "AJ_1" and body["agent"] == "tonys-pizza" and body["release"] == 3
    assert body["channel"] == "voice" and body["metadata"] == {"room": "room-1"} and "started_at" in body
    assert opened.calls.last.request.headers["Authorization"] == "Bearer tok"

    sent = sent_events(events)
    assert [e["seq"] for e in sent] == [0, 1, 2, 3, 4] and events.call_count == 2
    assert [e["type"] for e in sent] == ["turn", "turn", "turn", "tool_call", "turn"]
    assert sent[1]["turn"] == {"role": "user", "text": "Delivery please.", "at": 104.0, "interrupted": False}
    assert sent[2]["turn"]["role"] == "tool" and sent[2]["turn"]["name"] == "check_delivery_zone"
    assert sent[3]["tool_call"] == {"name": "check_delivery_zone", "arguments": '{"address": "221 Mercer St"}', "call_id": "c1", "at": 106.0, "result": '{"in_zone": true}', "is_error": False}
    assert sent[4]["turn"]["interrupted"] is True

    full = json.loads(post.calls.last.request.content)  # the full history, as without streaming
    assert full["external_id"] == "AJ_1" and len(full["turns"]) == 4 and full["metadata"]["shutdown_reason"] == "user_left"
    assert guidance == []  # legacy servers omit guidance


@respx.mock
def test_stream_failures_never_reach_the_agent(tmp_path):
    respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(return_value=httpx.Response(200, json=AGENT))
    opened = respx.post(f"{URL}/sessions/open").mock(side_effect=[httpx.Response(503), httpx.Response(201, json={"id": "s1", "created": True})])
    events = respx.post(f"{URL}/sessions/livekit/AJ_1/events").mock(side_effect=httpx.ConnectError("down"))
    post = respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1"}))
    c, session = ctx(), StreamingSession()

    async def call():
        await attach(c, session, "tonys-pizza", client=SopOps(URL, cache_dir=tmp_path), stream=True)
        session.emit("conversation_item_added", said("user", "Hi", 1.0))
        session.emit("conversation_item_added", SimpleNamespace(item=None))  # malformed: logged
        await asyncio.sleep(0.7)  # the open fails: this batch is dropped
        session.emit("conversation_item_added", said("assistant", "Hello!", 2.0))
        await c.callbacks[0]("done")  # opens, the events fail, the full post still goes

    asyncio.run(call())
    assert opened.call_count == 2 and events.call_count == 1 and post.call_count == 1
    assert [e["seq"] for e in sent_events(events)] == [1]


def test_a_full_queue_drops_events_and_batches_stay_bounded(tmp_path):
    async def call():
        with respx.mock:
            respx.post(f"{URL}/sessions/open").mock(return_value=httpx.Response(201, json={"id": "s1", "created": True}))
            events = respx.post(f"{URL}/sessions/api/web%20chat%2F1/events").mock(return_value=httpx.Response(200, json={"accepted": 2, "duplicates": 0}))
            stream = SessionStream(SopOps(URL, cache_dir=tmp_path), {"platform": "api", "external_id": "web chat/1", "agent": None}, max_batch=2, max_queue=5)
            assert stream.session == {"platform": "api", "external_id": "web chat/1"}
            for i in range(7):
                stream.turn({"role": "user", "text": str(i)})
            stream.start()
            await stream.aclose()
            stream.turn({"role": "user", "text": "after close"})  # ignored
            return stream, events

    stream, events = asyncio.run(call())
    assert stream.sent == 5 and stream.dropped == 2
    assert [len(json.loads(c.request.content)["events"]) for c in events.calls] == [2, 2, 1]
    assert [e["seq"] for e in sent_events(events)] == [0, 1, 2, 3, 4]


@respx.mock
def test_attach_fills_per_call_values(tmp_path):
    """The caller's name is filled here and never reaches sopops."""
    respx.get(f"{URL}/agents/tonys-pizza?platform=livekit").mock(return_value=httpx.Response(200, json={
        **AGENT, "prompt": "You are Tony's. It's {{now}}. Greet {{caller}}. Ask about {{special}}."}))
    posted = respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1", "created": True}))
    c, session = ctx(), Session()

    async def call():
        ins = await attach(c, session, "tonys-pizza", client=SopOps(URL, "tok", cache_dir=tmp_path),
                           variables={"now": "7:15pm", "caller": "Sam"})
        assert ins.text == "You are Tony's. It's 7:15pm. Greet Sam. Ask about {{special}}."
        assert ins.unfilled == ("special",)
        await c.callbacks[0]("user_left")

    asyncio.run(call())
    assert "Sam" not in posted.calls.last.request.content.decode()


@respx.mock
def test_record_session_takes_a_release_and_a_zero_pin_counts(tmp_path):
    from sopops.livekit import pinned_release, record_session

    post = respx.post(f"{URL}/sessions").mock(return_value=httpx.Response(201, json={"id": "s1"}))
    c = ctx()

    async def call():
        record_session(c, Session(), client=SopOps(URL, cache_dir=tmp_path), agent="tonys-pizza", release=5)
        await c.callbacks[0]("done")

    asyncio.run(call())
    assert json.loads(post.calls.last.request.content)["release"] == 5
    assert pinned_release(ctx(job_metadata='{"sopops_release": 0}', room_metadata='{"sopops_release": 4}')) == 0


NUDGE = {
    "id": "n1", "session_id": "s1", "control_id": "control", "source_seq": 0,
    "text": "Offer pickup.", "expires_at": "2099-01-01T00:00:00Z",
}


class Chat:
    """Like LiveKit's ChatContext: copies share their items."""

    def __init__(self, items=()):
        self.items = list(items)

    def copy(self):
        return Chat(self.items)

    def add_message(self, **kwargs):
        self.items.append(kwargs)


def nudged(request):
    return any(isinstance(i, dict) and i["role"] == "system" and NUDGE["text"] in i["content"] for i in request.items)


def speak(session, chat, text, interrupted=False):
    """LiveKit adds a spoken reply to the context its LLM request was given, then emits it."""
    event = said("assistant", text, 102.0, interrupted)
    chat.items.append(event.item)
    session.emit("conversation_item_added", event)


def applied(events, stamp="applied_at"):
    sent = [r for call in events.calls for r in json.loads(call.request.content).get("receipts", [])]
    return [r["id"] for r in sent if stamp in r]


async def with_nudge(tmp_path, events, scenario):
    c, session = ctx(), StreamingSession()
    agent = session.current_agent = SimpleNamespace(llm_node=lambda chat_ctx, tools, model_settings: chat_ctx)
    await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True)
    session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
    await wait_for_call(events, 2)  # event batch and receipt
    await scenario(session, lambda chat: agent.llm_node(chat, [], None))
    await c.callbacks[0]("done")


async def wait_for_call(route, count=1):
    async def wait():
        while route.call_count < count:
            await asyncio.sleep(0.001)
    await asyncio.wait_for(wait(), timeout=2)
    await asyncio.sleep(0)


@respx.mock
def test_nudges_inject_once_into_next_inference_without_changing_history(tmp_path):
    _, _, events, post = routes()
    events.mock(return_value=httpx.Response(200, json={"guidance": [NUDGE]}))
    c, session = ctx(), StreamingSession()
    session.current_agent = SimpleNamespace(llm_node=lambda chat_ctx, tools, model_settings: chat_ctx)
    chat = Chat()

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True)
        session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
        await wait_for_call(events, 2)  # event batch and receipt
        agent = session.current_agent
        result = agent.llm_node(chat, [], None)
        assert result.items[-1]["role"] == "system"
        assert result.items[-1]["content"].endswith(NUDGE["text"])
        assert not chat.items
        speak(session, chat, "Would pickup work?")
        await wait_for_call(events, 4)  # applied receipt and second batch
        assert agent.llm_node(chat, [], None) is chat
        await c.callbacks[0]("done")

    asyncio.run(call())
    receipts = []
    for call in events.calls:
        assert call.request.headers["X-Sopops-Guidance"] == "1"
        payload = json.loads(call.request.content)
        if "receipts" in payload:
            assert payload["events"] == []
            receipts.extend(payload["receipts"])
    received, applied = receipts
    assert set(received) == {"id", "received_at"} and received["id"] == "n1"
    assert applied == {**received, "applied_at": applied["applied_at"]}
    assert datetime.fromisoformat(received["received_at"]) <= datetime.fromisoformat(applied["applied_at"])
    assert NUDGE["text"] not in post.calls[0].request.content.decode()


@respx.mock
def test_a_discarded_draft_reply_does_not_use_up_the_nudge(tmp_path):
    _, _, events, _ = routes()
    events.mock(return_value=httpx.Response(200, json={"guidance": [NUDGE]}))

    async def scenario(session, llm):
        assert nudged(llm(Chat()))  # drafted before the caller finished, then discarded
        await asyncio.sleep(0.02)
        assert applied(events) == []
        real = Chat()
        assert nudged(llm(real))
        speak(session, real, "Would pickup", interrupted=True)
        await wait_for_call(events, 4)
        assert not nudged(llm(Chat()))

    asyncio.run(with_nudge(tmp_path, events, scenario))
    assert applied(events) == ["n1"]


@respx.mock
def test_a_reply_generated_before_the_nudge_does_not_count_as_applied(tmp_path):
    _, _, events, _ = routes()
    events.mock(return_value=httpx.Response(200, json={"guidance": [NUDGE]}))

    async def scenario(session, llm):
        speak(session, Chat(), "One moment.")
        await wait_for_call(events, 3)
        assert nudged(llm(Chat()))  # drafted, never spoken

    asyncio.run(with_nudge(tmp_path, events, scenario))
    assert applied(events) == []


@respx.mock
@pytest.mark.parametrize("preamble", [True, False])
def test_a_reply_that_calls_a_tool_keeps_the_nudge_until_it_answers(tmp_path, preamble):
    _, _, events, _ = routes()
    events.mock(return_value=httpx.Response(200, json={"guidance": [NUDGE]}))

    async def scenario(session, llm):
        first = Chat()
        assert nudged(llm(first))
        if preamble:
            speak(session, first, "Let me check.")
        session.emit("function_tools_executed", tools_ran("c1", "find_stores", "{}", "[]", 101.0))
        first.items.append(SimpleNamespace(type="function_call_output", call_id="c1"))
        second = first.copy()
        assert nudged(llm(second))  # though the tool result is newer than the nudge
        speak(session, second, "Would pickup work?")
        assert not nudged(llm(second.copy()))

    asyncio.run(with_nudge(tmp_path, events, scenario))
    assert set(applied(events)) == {"n1"}


@respx.mock
def test_waiting_nudges_share_the_next_reply(tmp_path):
    _, _, events, _ = routes()
    both = [NUDGE, {**NUDGE, "id": "n2", "control_id": "other", "text": "Repeat the total."}]
    events.mock(return_value=httpx.Response(200, json={"guidance": both}))

    async def scenario(session, llm):
        chat = Chat()
        result = llm(chat)
        note = result.items[-1]["content"]
        assert len(result.items) == 1 and note.endswith("Offer pickup.\nRepeat the total.")
        assert "already settles" in note
        speak(session, chat, "Would pickup work? It's $20.")
        assert not nudged(llm(Chat()))

    asyncio.run(with_nudge(tmp_path, events, scenario))
    assert sorted(set(applied(events))) == ["n1", "n2"]
    assert applied(events, "dropped_at") == []


@respx.mock
@pytest.mark.parametrize("drafted", [False, True])
def test_an_expired_nudge_is_reported_as_dropped(tmp_path, drafted):
    _, _, events, _ = routes()
    expires = (datetime.now(timezone.utc) + timedelta(seconds=0.4)).isoformat()
    events.mock(return_value=httpx.Response(200, json={"guidance": [{**NUDGE, "expires_at": expires}]}))

    async def scenario(session, llm):
        if drafted:
            assert nudged(llm(Chat()))
        await asyncio.sleep(0.5)
        # The drafted reply might still be the one being spoken, so only the next request settles it.
        assert applied(events, "dropped_at") == ([] if drafted else ["n1"])
        assert not nudged(llm(Chat()))

    asyncio.run(with_nudge(tmp_path, events, scenario))
    assert set(applied(events, "dropped_at")) == {"n1"}
    assert applied(events) == []


@respx.mock
def test_nudges_resume_when_the_original_agent_is_back(tmp_path):
    _, _, events, _ = routes()

    def answer(request):
        sent = json.loads(request.content)["events"]
        seq = sent[-1]["seq"] if sent else None
        return httpx.Response(200, json={"guidance": [{**NUDGE, "id": f"n{seq}", "source_seq": seq}] if sent else []})

    events.mock(side_effect=answer)
    c, session = ctx(), StreamingSession()
    first, second = (SimpleNamespace(llm_node=lambda chat_ctx, tools, settings: chat_ctx) for _ in range(2))
    session.current_agent = first

    def handoff(old, new, agent):
        session.current_agent = agent
        session.emit("conversation_item_added", SimpleNamespace(item=SimpleNamespace(type="agent_handoff", old_agent_id=old, new_agent_id=new)))

    async def say(text, at):
        calls = len(events.calls)
        session.emit("conversation_item_added", said("user", text, at))
        await wait_for_call(events, calls + 1)
        await asyncio.sleep(0.05)

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True)
        handoff(None, "host", first)  # LiveKit announces the first agent too
        await say("Delivery please.", 100.0)
        handoff("host", "billing", second)
        await say("What's my balance?", 101.0)
        assert not nudged(second.llm_node(Chat(), [], None))
        handoff("billing", "host", first)
        await say("Back to my order.", 102.0)
        assert len(first.llm_node(Chat(), [], None).items) == 1
        await c.callbacks[0]("done")

    asyncio.run(call())
    received = set(applied(events, "received_at"))
    assert received == {"n0", "n2"}  # the one decided while billing was talking stays unreceived, so it can match again


@respx.mock
def test_pending_guidance_polls_without_new_turn_and_isolates_custom_callback(tmp_path):
    _, _, events, post = routes()
    events.mock(side_effect=[
        httpx.Response(200, json={"guidance_pending": True}),
        httpx.Response(200, json={"guidance": [
            {**NUDGE, "session_id": "wrong"}, {**NUDGE, "source_seq": 5},
            {**NUDGE, "expires_at": "2020-01-01T00:00:00Z"}, {**NUDGE, "expires_at": "bad"},
            NUDGE, NUDGE,
        ]}),
        httpx.Response(200, json={"guidance": [{**NUDGE, "id": "ignore-on-receipt"}]}),
        httpx.Response(200, json={"guidance": [NUDGE]}),
    ])
    c, session = ctx(), StreamingSession()
    received = []

    async def override(item):
        received.append(item)
        raise RuntimeError("callback failed")

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True, on_guidance=override)
        session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
        await wait_for_call(events, 3)
        session.emit("conversation_item_added", said("user", "Is anyone there?", 101.0))
        await wait_for_call(events, 4)
        await c.callbacks[0]("done")

    asyncio.run(call())
    assert json.loads(events.calls[1].request.content)["events"] == []
    receipt, = json.loads(events.calls[2].request.content)["receipts"]
    assert set(receipt) == {"id", "received_at"} and receipt["id"] == "n1"
    assert received == [NUDGE] and post.called


@respx.mock
def test_newer_tool_result_and_handoff_cancel_queued_guidance(tmp_path):
    _, _, events, _ = routes()
    by_seq = {0: [NUDGE], 2: [{**NUDGE, "id": "n2", "source_seq": 2}]}

    def answer(request):
        sent = json.loads(request.content)["events"]
        return httpx.Response(200, json={"guidance": by_seq.get(sent[-1]["seq"], []) if sent else []})

    events.mock(side_effect=answer)
    c, session = ctx(), StreamingSession()
    original = lambda chat_ctx, tools, model_settings: chat_ctx
    agent = session.current_agent = SimpleNamespace(llm_node=original)
    chat = Chat()

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True)
        session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
        await wait_for_call(events)
        assert agent.llm_node is not original
        session.emit("function_tools_executed", tools_ran("c1", "check_delivery_zone", "{}", '{"in_zone": true}', 101.0))
        assert agent.llm_node(chat, [], None) is chat
        await wait_for_call(events, 5)  # each batch, each receipt, and the dropped nudge
        assert agent.llm_node is not original
        session.emit("conversation_item_added", SimpleNamespace(item=SimpleNamespace(type="agent_handoff", old_agent_id="a1")))
        assert agent.llm_node(chat, [], None) is chat
        await c.callbacks[0]("done")
        assert agent.llm_node is original

    asyncio.run(call())
    assert applied(events, "dropped_at") == ["n1"]


@respx.mock
def test_receipt_outage_does_not_block_injection_and_retries_before_final_upload(tmp_path):
    _, _, events, post = routes()
    events.mock(side_effect=[
        httpx.Response(200, json={"guidance": [NUDGE]}),
        httpx.Response(500),
        httpx.Response(500),
        httpx.Response(200, json={}),
        httpx.Response(200, json={}),
    ])
    c, session = ctx(), StreamingSession()
    session.current_agent = SimpleNamespace(llm_node=lambda chat_ctx, tools, model_settings: chat_ctx)

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), nudges=True)
        session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
        await wait_for_call(events, 2)
        chat = Chat()
        assert nudged(session.current_agent.llm_node(chat, [], None))
        speak(session, chat, "Would pickup work?")
        await c.callbacks[0]("done")

    asyncio.run(call())
    assert events.call_count == 5
    receipts = [json.loads(e.request.content).get("receipts") for e in events.calls]
    assert receipts[-1] and "applied_at" in receipts[-1][0]
    assert respx.calls.last.request.url == post.calls.last.request.url


@respx.mock
def test_stream_without_guidance_ignores_unrequested_nudges(tmp_path):
    _, _, events, post = routes()
    events.mock(return_value=httpx.Response(200, json={"guidance": [NUDGE]}))
    c, session = ctx(), StreamingSession()

    async def call():
        await attach(c, session, client=SopOps(URL, "tok", cache_dir=tmp_path), stream=True)
        session.emit("conversation_item_added", said("user", "Delivery please.", 100.0))
        await wait_for_call(events)
        await c.callbacks[0]("done")

    asyncio.run(call())
    assert events.call_count == 1 and post.called
    assert "X-Sopops-Guidance" not in events.calls[0].request.headers
    assert "receipts" not in json.loads(events.calls[0].request.content)
