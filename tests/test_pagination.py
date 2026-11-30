"""Collection pages keep totals, apply filters before slicing, and stop exactly on the final row."""
from datetime import datetime, timezone

import pytest
from sqlmodel import Session

from conftest import WS
from sopops_server.orm import ImportRecord, Pattern


@pytest.mark.parametrize("endpoint", ["review", "patterns"])
def test_pattern_pages(client, endpoint, monkeypatch):
    now = datetime.now(timezone.utc)
    with Session(client.app.state.store.engine) as db:
        for i in range(7):
            procedure = "a" if i % 2 else "b"
            db.add(Pattern(id=f"rule-{i}", workspace_id="demo", procedure_id=procedure, rule_id=str(i),
                           kind="rule", name="Same rule", finding_count=2, session_count=2, created_at=now, updated_at=now))
            db.add(Pattern(id=str(i), parent_id=f"rule-{i}", workspace_id="demo", procedure_id=procedure, rule_id=str(i),
                           kind="sub", name="Same name", finding_count=2, session_count=2, created_at=now, updated_at=now))
        db.commit()
    # These patterns have no call transcripts. Supply the window counts that make them visible.
    monkeypatch.setattr(client.app.state.store.insights, "_pattern_window_counts",
                        lambda db, f, procedure_id=None, suppressed=False: {} if suppressed else {str(i): (1, 1) for i in range(7)})
    url = f"{WS}/{endpoint}"
    expected = client.get(url, params={"procedure": "b"}).json()["items"]
    assert len(expected) == 4
    first = client.get(url, params={"procedure": "b", "limit": 2})
    second = client.get(url, params={"procedure": "b", "limit": 2, "offset": first.headers["X-Next-Offset"]})
    assert first.json()["items"] + second.json()["items"] == expected
    assert "X-Next-Offset" not in second.headers
    if endpoint == "review":
        assert second.json()["counts"]["needs_review"] == 7
        assert second.json()["total"] == 4
    assert client.get(url, params={"offset": 100, "limit": 2}).json()["items"] == []
    assert client.get(url, params={"offset": -1}).status_code == 422


def test_pattern_page_splits_a_rule_across_pages(client, monkeypatch):
    ids = ["parent"] + [f"child-{i:02}" for i in range(12)]
    now = datetime.now(timezone.utc)
    with Session(client.app.state.store.engine) as db:
        for pid in ids:
            db.add(Pattern(id=pid, workspace_id="demo", procedure_id="a", rule_id="rule",
                           parent_id=None if pid == "parent" else "parent",
                           kind="rule" if pid == "parent" else "sub", name=pid, session_count=2, finding_count=2, created_at=now, updated_at=now))
        db.commit()
    monkeypatch.setattr(client.app.state.store.insights, "_pattern_window_counts",
                        lambda db, f, procedure_id=None, suppressed=False: {} if suppressed else {pid: (1, 1) for pid in ids})
    url = f"{WS}/patterns"
    params = {"visible_rows": True, "limit": 10}
    first = client.get(url, params=params)
    last = client.get(url, params={**params, "offset": first.headers["X-Next-Offset"]})
    first_ids = first.json()["page_pattern_ids"]
    last_ids = last.json()["page_pattern_ids"]
    assert first.headers["X-Total-Count"] == "12"
    assert len(first_ids) == 10 and len(last_ids) == 2
    assert set(first_ids + last_ids) == set(ids[1:])
    group, = last.json()["items"]
    assert group["pattern_id"] == "parent"
    assert [p["pattern_id"] for p in group["sub_patterns"]] == last_ids
    assert "X-Next-Offset" not in last.headers


def test_array_pages(client):
    for name in ("first", "second", "third"):
        assert client.post(f"{WS}/tokens", json={"name": name}).is_success
    url = f"{WS}/tokens"
    expected = client.get(url).json()
    first = client.get(url, params={"limit": 2})
    last = client.get(url, params={"offset": first.headers["X-Next-Offset"], "limit": 2})
    assert first.json() + last.json() == expected
    assert "X-Next-Offset" not in last.headers
    assert client.get(url, params={"limit": 0}).status_code == 422


def test_collection_routes_expose_pagination(client):
    """The OpenAPI inventory includes generated config lists and their history routes."""
    for path, route in client.app.openapi()["paths"].items():
        op = route.get("get")
        if not op:
            continue
        content = op["responses"].get("200", {}).get("content", {}).get("application/json", {})
        schema = content.get("schema", {})
        wrapped = {"list_patterns", "list_ignored_patterns", "spot_checks", "list_sessions", "list_files", "list_agents", "list_suggestions", "review_queue", "model_prices", "list_ai_models", "get_org_support"}
        if schema.get("type") == "array" or op["operationId"] in wrapped:
            params = {p["name"] for p in op.get("parameters", [])}
            assert {"limit", "offset"} <= params, path


def test_import_page_beyond_legacy_limit(client):
    now = datetime.now(timezone.utc)
    with Session(client.app.state.store.engine) as db:
        for i in range(55):
            db.add(ImportRecord(id=f"import-{i:02}", workspace="demo", source="agent", status="discarded" if i < 3 else "waiting",
                                created_at=now, updated_at=now))
        db.commit()
    first = client.get(f"{WS}/imports", params={"limit": 50, "open_only": True})
    assert len(first.json()) == 50
    last = client.get(f"{WS}/imports", params={"limit": 50, "offset": first.headers["X-Next-Offset"], "open_only": True})
    assert [i["id"] for i in last.json()] == ["import-53", "import-54"]
    assert "X-Next-Offset" not in last.headers
