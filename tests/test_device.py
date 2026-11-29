"""Device sign-in (RFC 8628): an agent starts one, a person signed in approves or denies it by its short code, and the
agent's poll gets an ingest token once, or says why not (pending, slow_down, expired, denied, used)."""

import logging
import re
from datetime import datetime, timedelta, timezone

from conftest import WS
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlmodel import select
from test_auth import app, db, owner, providers_env, sign_in  # noqa: F401  (fixtures and helpers)

from sopops_server import device
from sopops_server.auth import access
from sopops_server.orm import DeviceAuthorization, Token

CODE = re.compile(r"^[BCDFGHJKLMNPQRSTVWXZ]{4}-[BCDFGHJKLMNPQRSTVWXZ]{4}$")
SESSION = {"platform": "api", "external_id": "device-1", "turns": [{"role": "agent", "text": "Pickup or delivery?"}, {"role": "user", "text": "Delivery."}]}


def start(c: TestClient, name: str = "Claude Code") -> dict:
    res = c.post("/v1/auth/device", json={"client_name": name})
    assert res.status_code == 200, res.text
    return res.json()


def poll(c: TestClient, started: dict):
    return c.post("/v1/auth/device/token", json={"device_code": started["device_code"]})


def let_time_pass(c: TestClient, **fields) -> None:
    """Move every device sign-in's times back: the last poll (so the next one isn't too soon), or anything else."""
    now = datetime.now(timezone.utc)
    values = {"last_polled_at": now - timedelta(minutes=1)} | {k: now + v for k, v in fields.items()}
    with db(c) as d:
        d.execute(update(DeviceAuthorization).values(**values))
        d.commit()


def test_an_agent_gets_an_ingest_token_once_a_person_approves(owner, app):
    agent = TestClient(app)  # no cookie, no CSRF token
    started = start(agent, "Claude Code <on ana's laptop>\n")
    base = str(agent.base_url).rstrip("/")
    assert CODE.match(started["user_code"]) and len(started["device_code"]) >= 40
    assert started["verification_uri"] == f"{base}/device"
    assert started["verification_uri_complete"] == f"{base}/device?code={started['user_code']}"
    assert (started["interval"], started["expires_in"]) == (5, 600)

    pending = poll(agent, started)
    assert pending.status_code == 400 and pending.json()["error"] == "authorization_pending" and pending.json()["interval"] == 5
    assert pending.headers["Retry-After"] == "5" and "poll again" in pending.json()["detail"]

    # the person: the code in any case, with or without its dash
    info = owner.post("/v1/auth/device/lookup", json={"user_code": started["user_code"].lower().replace("-", " ")})
    assert info.status_code == 200, info.text
    assert info.json()["client_name"] == "Claude Code on anas laptop"  # only letters, digits, spaces and a little punctuation
    assert info.json()["user_code"] == started["user_code"] and info.json()["scopes"] == ["ingest"]
    assert [w["workspace"] for w in info.json()["workspaces"]] == ["demo"]
    approved = owner.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"})
    assert approved.status_code == 200 and approved.json() == {"status": "approved", "client_name": "Claude Code on anas laptop", "workspace": "demo"}

    let_time_pass(agent)
    got = poll(agent, started)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["scopes"] == ["ingest"] and body["workspace"] == "demo" and body["api_url"] == f"{base}{WS}"
    assert body["token"].startswith("sopops_")
    assert agent.post(f"{WS}/sessions", json=SESSION, headers={"Authorization": f"Bearer {body['token']}"}).status_code == 201

    # a normal token: listed in Settings › Access, named after the agent, made by whoever approved, revocable
    listed = [t for t in owner.get(f"{WS}/tokens").json() if t["name"] == "Claude Code on anas laptop"]
    assert len(listed) == 1 and listed[0]["scopes"] == ["ingest"] and listed[0]["created_by"] == "Ana"
    with db(agent) as d:
        row = d.exec(select(DeviceAuthorization)).one()
        assert row.status == "consumed" and row.token_id == listed[0]["id"]
        assert d.get(Token, listed[0]["id"]).author_id is not None

    # once only
    again = poll(agent, started)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant" and "used already" in again.json()["detail"]
    assert owner.post("/v1/auth/device/lookup", json={"user_code": started["user_code"]}).status_code == 404

    assert owner.delete(f"{WS}/tokens/{listed[0]['id']}").status_code == 200
    assert agent.post(f"{WS}/sessions", json={**SESSION, "external_id": "device-2"},
                      headers={"Authorization": f"Bearer {body['token']}"}).status_code == 401


def test_a_denied_sign_in_tells_the_agent_to_stop(owner, app):
    agent = TestClient(app)
    started = start(agent)
    assert owner.post("/v1/auth/device/deny", json={"user_code": started["user_code"]}).json()["status"] == "denied"
    res = poll(agent, started)
    assert res.status_code == 400 and res.json()["error"] == "access_denied" and "Retry-After" not in res.headers
    assert owner.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"}).status_code == 404
    with db(agent) as d:
        assert d.exec(select(Token)).all() == []


def test_codes_expire_after_ten_minutes(owner, app):
    agent = TestClient(app)
    started = start(agent)
    let_time_pass(agent, expires_at=timedelta(seconds=-1))
    assert owner.post("/v1/auth/device/lookup", json={"user_code": started["user_code"]}).status_code == 404
    assert owner.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"}).status_code == 404
    res = poll(agent, started)
    assert res.status_code == 400 and res.json()["error"] == "expired_token" and "Start again" in res.json()["detail"]


def test_polling_too_soon_slows_the_agent_down(app):
    agent = TestClient(app)
    started = start(agent)
    assert poll(agent, started).json()["error"] == "authorization_pending"
    fast = poll(agent, started)
    assert fast.status_code == 400 and fast.json()["error"] == "slow_down" and fast.json()["interval"] == 10 and fast.headers["Retry-After"] == "10"
    assert poll(agent, started).json()["interval"] == 15  # still too soon: slower again
    let_time_pass(agent)
    assert poll(agent, started).json() | {"detail": ""} == {"error": "authorization_pending", "interval": 15, "detail": ""}


def test_unknown_device_codes_and_bad_requests(app):
    agent = TestClient(app)
    res = agent.post("/v1/auth/device/token", json={"device_code": "nope"})
    assert res.status_code == 400 and res.json()["error"] == "invalid_grant"
    assert agent.post("/v1/auth/device/token", json={}).status_code == 422
    assert start(agent, "") and agent.post("/v1/auth/device").status_code == 200  # the name is optional, and so is the body


def test_only_someone_who_can_make_tokens_there_approves(owner, app):
    agent = TestClient(app)
    started = start(agent)
    code = started["user_code"]
    # not signed in: the person's side needs a login
    assert agent.post("/v1/auth/device/lookup", json={"user_code": code}).status_code == 401
    assert agent.post("/v1/auth/device/approve", json={"user_code": code, "workspace": "demo"}).status_code == 401
    # signed in, without the CSRF header: refused like any cookie write
    no_csrf = owner.post("/v1/auth/device/approve", json={"user_code": code, "workspace": "demo"}, headers={access.CSRF_HEADER: ""})
    assert no_csrf.status_code == 403 and "CSRF" in no_csrf.json()["detail"]

    # someone in another team (Bo's own, with its own workspace) sees only theirs, and can't approve into demo
    bo = TestClient(app)
    sign_in(bo, "github", "2", "bo@example.com", name="Bo")
    assert bo.post("/v1/orgs", json={"name": "Night Shift"}).status_code == 201
    info = bo.post("/v1/auth/device/lookup", json={"user_code": code}).json()
    assert [(w["workspace"], w["org_name"]) for w in info["workspaces"]] == [("night-shift", "Night Shift")]
    refused = bo.post("/v1/auth/device/approve", json={"user_code": code, "workspace": "demo"})
    assert refused.status_code == 403 and "can't make tokens" in refused.json()["detail"]
    assert bo.post("/v1/auth/device/approve", json={"user_code": code, "workspace": "nowhere"}).status_code == 404
    assert bo.post(f"{WS}/tokens", json={"scopes": ["ingest"]}).status_code == 404  # the same rule as making one in Settings
    assert poll(agent, started).json()["error"] == "authorization_pending"  # still waiting
    assert bo.post("/v1/auth/device/approve", json={"user_code": code, "workspace": "night-shift"}).status_code == 200
    let_time_pass(agent)
    assert poll(agent, started).json()["workspace"] == "night-shift"


def test_someone_in_no_team_yet_has_no_workspace_to_pick(owner, app):
    started = start(TestClient(app))
    new = TestClient(app)
    sign_in(new, "github", "3", "cy@example.com", name="Cy")
    info = new.post("/v1/auth/device/lookup", json={"user_code": started["user_code"]})
    assert info.status_code == 200 and info.json()["workspaces"] == []
    assert new.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"}).status_code == 403


def test_starting_is_rate_limited_per_client(app):
    agent = TestClient(app)
    for _ in range(device.STARTS_PER_CLIENT):
        start(agent)
    res = agent.post("/v1/auth/device", json={"client_name": "again"})
    assert res.status_code == 429 and res.headers["Retry-After"] == "900" and "Wait 15 minutes" in res.json()["detail"]
    with db(agent) as d:
        rows = d.exec(select(DeviceAuthorization)).all()
        assert len(rows) == device.STARTS_PER_CLIENT and all(r.client_key and "testclient" not in r.client_key for r in rows)  # hashed


def test_nothing_secret_is_logged_or_stored(owner, app, caplog):
    caplog.set_level(logging.DEBUG)
    agent = TestClient(app)
    started = start(agent)
    owner.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"})
    let_time_pass(agent)
    token = poll(agent, started).json()["token"]
    for secret in (started["device_code"], started["user_code"], started["user_code"].replace("-", ""), token, "testclient"):
        assert secret not in caplog.text
    with db(agent) as d:
        row = d.exec(select(DeviceAuthorization)).one()
        assert started["device_code"] not in row.device_code_hash


def test_with_sign_in_off_anyone_approves(client, files):
    client.put(f"{WS}/files", json={"files": files})
    started = start(client)
    info = client.post("/v1/auth/device/lookup", json={"user_code": started["user_code"]}).json()
    assert info["workspaces"] == [{"workspace": "demo", "org_name": None}]
    assert client.post("/v1/auth/device/approve", json={"user_code": started["user_code"], "workspace": "demo"}).status_code == 200
    let_time_pass(client)
    token = poll(client, started).json()["token"]
    assert client.post(f"{WS}/sessions", json=SESSION, headers={"Authorization": f"Bearer {token}"}).status_code == 201


def test_the_sign_up_hint_offers_the_device_sign_in(app, monkeypatch):
    monkeypatch.setenv("SOPOPS_LOGIN_PROVIDERS", "github")
    c = TestClient(app)
    detail = c.post("/v1/auth/sign-up", json={"name": "Bo", "email": "bo@example.com", "password": "correct horse battery", "team": "x"}).json()["detail"]
    assert f"POST {str(c.base_url).rstrip('/')}/v1/auth/device" in detail and "verification_uri_complete" in detail
