import pytest
from starlette.websockets import WebSocketDisconnect

from sopops_server.onboarding.guided import Action, change, note_progress, reply


def test_restart_supersedes_pending_transfer():
    state = {
        "stage": "share",
        "paired": True,
        "revision": 12,
        "logs": [],
        "selection": [],
        "call_ids": [],
    }
    change(state, Action(action="restart", revision=12))
    assert state["stage"] == "discover" and state["paired"]
    with pytest.raises(ValueError, match="superseded"):
        reply(
            state,
            {"revision": 12, "payload": {"instructions": "original", "calls": []}},
        )
    assert "packet" not in state


def test_share_requires_the_approved_calls():
    state = {"stage": "share", "revision": 4, "selection": [], "logs": []}
    with pytest.raises(ValueError, match="approved selection"):
        reply(
            state,
            {
                "revision": 4,
                "payload": {
                    "instructions": "original",
                    "calls": [{"id": "unapproved", "transcript": "hello"}],
                },
            },
        )
    assert "packet" not in state


def test_socket_requires_import_token(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/v1/onboarding/guided/socket"):
            pass


def test_socket_pair_rotation_resume_and_deadlines(client, monkeypatch):
    from datetime import timedelta
    from sopops_server import tokens

    now = tokens._now()
    monkeypatch.setattr(tokens, "_now", lambda: now)
    path = "/v1/workspaces/demo"
    created = client.post(path + "/guided", json={"platform": "Vapi"}).json()
    guided = path + "/imports/" + created["id"] + "/guided"
    socket = "/v1/onboarding/guided/socket"

    def connect(key):
        return client.websocket_connect(
            socket, headers={"Authorization": "Bearer " + key}
        )

    now += timedelta(minutes=4)
    with pytest.raises(WebSocketDisconnect), connect(created["token"]):
        pass
    fresh = client.post(guided + "/pair").json()["token"]
    with connect(fresh) as ws:
        issued = ws.receive_json()
        assert issued["event"] == "session.issued"
        key = issued["session_token"]
        first = ws.receive_json()
        assert first["command"] == "discover"
        assert first["local_prefetch"]["delegate_if_available"]
        assert first["local_prefetch"]["agent_id"] is None
        assert client.post(guided + "/pair").status_code == 409
        with pytest.raises(WebSocketDisconnect), connect(fresh):
            pass
        ws.send_json(
            {
                "revision": first["revision"],
                "payload": {
                    "agents": [
                        {
                            "id": str(i),
                            "name": f"Agent {i}",
                            "instructions_path": "instructions.md",
                        }
                        for i in range(68)
                    ]
                },
            }
        )
        assert "sopops onboarding tab" in ws.receive_json()["user_message"]
        assert client.post(
            guided,
            json={
                "action": "restart",
                "revision": client.get(guided).json()["revision"],
            },
        ).is_success
        assert ws.receive_json()["command"] == "wait"
    now += timedelta(minutes=89)
    with connect(key) as ws:
        assert ws.receive_json()["command"] == "wait"
    now += timedelta(minutes=1)
    with pytest.raises(WebSocketDisconnect), connect(key):
        pass
    assert key not in client.get(guided).text


def test_preview_preserves_choice_and_rejects_late_instructions():
    agents = [
        {"id": n, "name": n, "instructions_path": "prompts.py"} for n in ("a", "b")
    ]
    s = {"stage": "choose", "revision": 0, "logs": [], "agents": agents}
    change(s, Action(action="inspect", revision=0, value="b"))
    change(s, Action(action="dismiss", revision=1))
    with pytest.raises(ValueError, match="superseded"):
        reply(s, {"revision": 1, "payload": {"instructions": "Late reply"}})
    assert s["stage"] == "choose" and "agent" not in s
    change(s, Action(action="select", revision=2, value="a"))
    reply(s, {"revision": 3, "payload": {"source": "Local transcripts"}})
    with pytest.raises(ValueError, match="available agent"):
        change(s, Action(action="inspect", revision=4, value="b"))
    change(s, Action(action="inspect", revision=4, value="a"))
    reply(s, {"revision": 5, "payload": {"instructions": "Confirm the address."}})
    assert s["inspection"]["instructions"] == "Confirm the address."
    change(s, Action(action="dismiss", revision=6))
    assert s["stage"] == "permission" and "inspection" not in s
    assert "Confirm the address." not in str(s["logs"])


def test_session_cache_reuses_data_and_requests_only_missing_calls():
    from sopops_server.onboarding.guided import public
    s = {"stage":"discover","revision":0,"logs":[],"paired":True,"client_name":"Junie"}
    def answer(payload):
        reply(s, {"revision":s["revision"], "payload":payload})
    def choose(action, value=None):
        change(s, Action(action=action, value=value, revision=s["revision"]))
    answer({"agents":[{"id": "a","name":"A","instructions_path":"a.md"}]})
    answer({"source":"Local exports"})
    choose("inspect","a")
    answer({"instructions":"Confirm the order."})
    choose("dismiss")
    choose("inspect","a")
    assert s["stage"] == "inspected" and s["inspection"]["instructions"] == "Confirm the order."
    choose("dismiss")
    choose("read")
    answer({"call_ids":["a1","a2"]})
    choose("first")
    assert not public(s)["needs_instructions"]
    answer({"calls":[{"id":"a1","transcript":"hello"}]})
    choose("restart")
    assert s["stage"] == "permission"
    choose("read")
    assert s["stage"] == "approval"
    choose("all")
    assert public(s)["requested_call_ids"] == ["a2"]
    answer({"calls":[{"id":"a2","transcript":"bye"}]})
    choose("restart")
    choose("read")
    choose("all")
    assert s["stage"] == "review" and [c["id"] for c in s["packet"]["calls"]] == ["a1","a2"]
    assert "retrieved" not in public(s)
    choose("finish")
    assert s["stage"] == "finished" and "retrieved" not in s


def test_auto_mode_takes_the_agents_first_picks_through_to_review():
    state = {"stage": "new", "revision": 0, "logs": []}
    change(state, Action(action="start", platform="LiveKit Cloud", mode="auto", revision=0))
    state.update(paired=True, stage="discover")
    agents = [{"id": f"a{i}", "name": f"A{i}", "instructions_path": "p.py"} for i in (1, 2)]
    reply(state, {"revision": state["revision"], "payload": {"agents": agents}})
    assert state["stage"] == "locate" and state["agent"]["id"] == "a1"
    reply(state, {"revision": state["revision"], "payload": {"source": "calls/"}})
    assert state["stage"] == "preview"
    reply(state, {"revision": state["revision"], "payload": {"call_ids": ["c2", "c1"]}})
    assert state["stage"] == "share" and state["selection"] == ["c2"]
    reply(state, {"revision": state["revision"], "payload": {
        "instructions": "Confirm the callback number.", "calls": [{"id": "c2", "transcript": "hi"}]}})
    assert state["stage"] == "review"


def test_progress_shows_until_the_step_finishes():
    state = {"stage": "preview", "revision": 3, "logs": [], "agent": {"id": "a1"}, "retrieved": {}}
    note_progress(state, "Reading 23 transcripts…")
    assert state["progress"]["text"] == "Reading 23 transcripts…" and state["revision"] == 3
    with pytest.raises(ValueError):
        note_progress(state, "x" * 201)
    reply(state, {"revision": 3, "payload": {"call_ids": ["c1"]}})
    assert "progress" not in state


def test_first_real_verdict_adds_the_agent_and_its_sop(client):
    import time
    from conftest import WS
    from sopops_server.onboarding.rules import RulesModels
    from test_onboarding import sources

    client.app.state.onboarding.ai = RulesModels()
    source = sources()[0]
    created = client.post("/v1/workspaces/demo/guided", json={"platform": "LiveKit Cloud", "mode": "auto"}).json()
    guided = "/v1/workspaces/demo/imports/" + created["id"] + "/guided"
    with client.websocket_connect("/v1/onboarding/guided/socket", headers={"Authorization": "Bearer " + created["token"]}) as ws:
        assert ws.receive_json()["event"] == "session.issued"
        agent = {"id": source.platform_id, "name": source.name + " Review", "instructions_path": "prompts.py"}
        answers = {
            "discover": {"agents": [agent]},
            "locate": {"source": "calls/"},
            "preview": {"call_ids": ["c1"]},
            "share": {"instructions": source.prompt, "calls": [{"id": "c1", "transcript": "Agent: Hello."}]},
        }
        while True:
            msg = ws.receive_json()
            if msg["command"] == "wait":
                break
            ws.send_json({"revision": msg["revision"], "payload": answers[msg["command"]]})
    s = client.get(guided).json()
    assert s["stage"] == "review"
    assert client.get("/v1/workspaces/demo/guided").json() == {"first_review_done": False}
    s = client.post(guided, json={"action": "verdict", "value": "Followed", "revision": s["revision"]}).json()
    assert s["adopted"]["status"] == "running"
    assert client.get("/v1/workspaces/demo/guided").json() == {"first_review_done": True}
    end = time.time() + 60
    while s["adopted"]["status"] == "running" and time.time() < end:
        time.sleep(0.1)
        s = client.get(guided).json()
    assert s["adopted"]["status"] == "done", s["adopted"]
    cfg = client.get(f"{WS}/config").json()
    assert len(cfg["agents"]) == 1 and cfg["procedures"], cfg.keys()
    # a second verdict doesn't add it again
    again = client.post(guided, json={"action": "verdict", "value": "Missed step", "revision": s["revision"]}).json()
    assert again["adopted"]["import_id"] == s["adopted"]["import_id"]
    # Bringing in every agent later shares language across all of them; the review's own blocks don't linger.
    from test_onboarding import IMPORTS, payload, wait_ready

    body = wait_ready(client, client.post(IMPORTS, json=payload()).json()["id"])
    assert body["status"] == "ready", body["error"]
    assert client.post(f"{IMPORTS}/{body['id']}/apply", json={}).status_code == 200
    cfg = client.get(f"{WS}/config").json()
    assert len(cfg["agents"]) == len(payload()["sources"])
    groups = {g["id"]: g["blocks"] for g in cfg["groups"]}
    used, todo = set(), [b for a in cfg["agents"] for b in a["blocks"]]
    while todo:
        b = todo.pop()
        if b not in used:
            used.add(b)
            todo += groups.get(b, [])
    blocks = {i["id"] for i in cfg["instructions"]} | {p["id"] for p in cfg["procedures"]}
    assert blocks <= used, blocks - used
