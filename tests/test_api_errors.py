"""Errors an agent can act on: an unknown endpoint names the nearest real ones, a wrong method says which it takes, a
request that doesn't match the schema says which fields to change, and an endpoint that's safe to resend says so."""

import pytest
from conftest import SOP_BIN, fresh_db_url
from fastapi.testclient import TestClient

from sopops_server import Sop, Store, create_app

DOCS = "https://sopops.dev/docs/api/index.md"


def edge() -> dict:
    """What sopops.dev's router adds to a request it forwards with /api taken off."""
    return {"X-Forwarded-Prefix": "/api", "X-Forwarded-Host": "sopops.dev", "X-Forwarded-Proto": "https"}


@pytest.fixture
def app(tmp_path):
    return create_app(Store(fresh_db_url(tmp_path), Sop(SOP_BIN)))


def test_an_unknown_endpoint_lists_the_nearest_ones(client):
    res = client.get("/v1/workspace/demo/sesions")
    assert res.status_code == 404
    body = res.json()
    assert body["error"] == "no_such_endpoint" and "GET /v1/workspace/demo/sesions" in body["detail"]
    assert body["nearest"][0] == {"methods": ["GET", "POST"], "path": "/v1/workspaces/{workspace}/sessions",
                                  "url": "http://testserver/v1/workspaces/{workspace}/sessions"}
    assert len(body["nearest"]) == 5
    assert body["docs"] == DOCS and body["openapi"] == "http://testserver/openapi.json"
    # Every method, not just the GETs the UI's catch-all takes.
    for method in ("POST", "PUT", "DELETE"):
        res = client.request(method, "/v1/nope")
        assert res.status_code == 404 and res.json()["error"] == "no_such_endpoint", method


def test_behind_the_edge_links_are_public(app, monkeypatch):
    c = TestClient(app, base_url="https://sopops.dev")
    res = c.get("/nope", headers=edge())
    assert res.status_code == 404
    body = res.json()
    assert "GET /api/nope" in body["detail"] and body["openapi"] == "https://sopops.dev/api/openapi.json"
    assert all(n["url"] == "https://sopops.dev/api" + n["path"] for n in body["nearest"])
    monkeypatch.setenv("SOPOPS_PUBLIC_API_URL", "https://sopops.dev/api")
    res = TestClient(app).get("/v1/nope", headers=edge())
    assert res.json()["openapi"] == "https://sopops.dev/api/openapi.json"


def test_a_known_path_with_the_wrong_method_says_which_it_takes(client):
    res = client.delete("/v1/workspaces")
    assert res.status_code == 405 and res.headers["allow"] == "GET"
    assert res.json()["error"] == "method_not_allowed" and res.json()["allowed_methods"] == ["GET"]
    # A POST-only path asked for with GET: the UI's catch-all takes it first, and still answers 405.
    res = client.get("/v1/workspaces/demo/sessions/open")
    assert res.status_code in (404, 405)  # GET …/sessions/{id} has this shape: its own 404 for a missing session
    res = client.get("/v1/render")
    assert res.status_code == 405 and res.headers["allow"] == "POST" and "Send it as POST" in res.json()["detail"]


def test_a_handlers_own_404_is_kept(client):
    res = client.get("/v1/workspaces/nope!/agents")
    assert res.status_code == 404 and res.json() == {"detail": "invalid workspace id 'nope!'"}


def test_a_validation_error_names_the_fields_and_says_resending_is_safe(client):
    res = client.post("/v1/workspaces/demo/sessions", json={"x": 1})
    assert res.status_code == 422
    body = res.json()
    assert body["error"] == "invalid_request"
    assert "body.platform: Field required" in body["message"] and "body.external_id: Field required" in body["message"]
    assert "idempotent upsert on (platform, external_id)" in body["message"]
    assert [e["loc"] for e in body["detail"]] == [["body", "platform"], ["body", "external_id"]]  # FastAPI's list, as before
    # A route that isn't safe to resend doesn't say it is.
    res = client.post("/v1/render", json={})
    assert res.status_code == 422 and "Resending is safe" not in res.json()["message"]


def test_an_internal_error_is_json_and_says_nothing_needs_to_change(app, monkeypatch):
    store = app.state.store

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(store.tokens, "check", lambda *a, **k: None)
    monkeypatch.setattr(store.sessions, "ingest", boom)
    c = TestClient(app, raise_server_exceptions=False)
    res = c.post("/v1/workspaces/demo/sessions", json={"platform": "livekit", "external_id": "c1", "turns": []})
    assert res.status_code == 500, res.text
    body = res.json()
    assert body["error"] == "internal_error" and "nothing in the request needs to change" in body["detail"]
    assert "boom" not in body["detail"] and "Resending is safe" in body["detail"]
