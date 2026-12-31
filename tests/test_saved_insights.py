"""Saved Insights results: shown at once, refreshed behind the response, one refresh at a time."""

from datetime import datetime, timedelta, timezone

import pytest
from conftest import WS
from sqlmodel import Session, select

from sopops_server import saved_insights
from sopops_server.insights import Filters, Insights
from sopops_server.orm import InsightResult

URL = f"{WS}/insights/overview"


@pytest.fixture
def runs(client, files, monkeypatch):
    client.put(f"{WS}/files", json={"files": files})
    calls, real = [], Insights.overview

    def overview(self, f):
        calls.append(f)
        return real(self, f)

    monkeypatch.setattr(Insights, "overview", overview)
    return calls


def age(client, by):
    """Make every saved result (and claim) `by` older."""
    with Session(client.app.state.store.engine) as db:
        for r in db.exec(select(InsightResult)).all():
            r.computed_at -= by
            if r.refreshing_since:
                r.refreshing_since -= by
            db.add(r)
        db.commit()


def test_the_saved_result_is_shown_while_a_new_one_is_worked_out(client, runs):
    first = client.get(URL, params={"saved": True}).json()
    assert len(runs) == 1 and first["computed_at"] and not first["refreshing"]
    again = client.get(URL, params={"saved": True}).json()
    assert again == first and len(runs) == 1  # just worked out: shown as it is

    age(client, timedelta(minutes=5))
    old = client.get(URL, params={"saved": True}).json()
    assert old["refreshing"] and old["computed_at"] < first["computed_at"] and old["tiles"] == first["tiles"]
    assert old["filters"] == first["filters"] and len(runs) == 2  # after the response
    new = client.get(URL, params={"saved": True}).json()
    assert not new["refreshing"] and new["computed_at"] > first["computed_at"] and len(runs) == 2


def test_without_saved_the_numbers_are_always_new(client, runs):
    for _ in range(2):
        out = client.get(URL).json()
        assert out["computed_at"] is None and out["refreshing"] is False
    assert len(runs) == 2


def test_each_view_has_its_own_result(client, runs):
    for params in ({}, {"window": "30d"}, {"agent": "tonys-pizza"}, {"release": [1]}, {"start": "2026-10-01T00:00:00Z", "end": "2026-10-02T00:00:00Z"}):
        client.get(URL, params={"saved": True, **params})
    assert len(runs) == 5
    client.get(URL, params={"saved": True, "window": "7d"})  # the default
    assert len(runs) == 5
    client.get("/v1/workspaces/other/insights/overview", params={"saved": True})
    assert len(runs) == 6


def test_one_refresh_at_a_time_and_a_failed_one_waits(client, runs, monkeypatch):
    store, f = client.app.state.store, Filters.make("demo")
    k = saved_insights.key(f, False, False)
    client.get(URL, params={"saved": True})
    age(client, timedelta(minutes=5))
    assert saved_insights.load(store, f, k)[1] is True
    out, claimed = saved_insights.load(store, f, k)
    assert out["refreshing"] and claimed is False  # someone else has it

    monkeypatch.setattr(Insights, "overview", lambda self, f: 1 / 0)
    saved_insights.refresh_behind(store, f, k)  # logged, not raised
    assert saved_insights.load(store, f, k)[1] is False
    age(client, saved_insights.LEASE)
    assert saved_insights.load(store, f, k)[1] is True


def test_old_results_are_not_shown_or_kept(client, runs):
    client.get(URL, params={"saved": True})
    client.get(URL, params={"saved": True, "window": "30d"})
    age(client, saved_insights.KEEP)
    assert not client.get(URL, params={"saved": True}).json()["refreshing"] and len(runs) == 3
    with Session(client.app.state.store.engine) as db:
        assert len(db.exec(select(InsightResult)).all()) == 1


def test_the_common_views_are_saved_before_anyone_asks(client, runs):
    store = client.app.state.store
    assert saved_insights.warm(store) == 0  # no sessions yet
    ingest(client, WS)
    assert saved_insights.warm(store) == 2 and len(runs) == 2
    for params in ({}, {"window": "7d"}, {"window": "30d"}):
        out = client.get(URL, params={"saved": True, **params}).json()
        assert not out["refreshing"] and out["tiles"]
    assert len(runs) == 2

    assert saved_insights.warm(store) == 0  # still new enough
    age(client, saved_insights.WARM_EVERY)
    assert saved_insights.load(store, *view("7d"))[1] is True  # a page is refreshing this one
    assert saved_insights.warm(store) == 1 and runs[-1].end - runs[-1].start == timedelta(days=30)


def test_one_workspace_failing_does_not_stop_the_others(client, runs, monkeypatch):
    client.put("/v1/workspaces/other/files", json={"files": {}})
    ingest(client, WS)
    ingest(client, "/v1/workspaces/other")
    real = Insights.overview
    monkeypatch.setattr(Insights, "overview", lambda self, f: 1 / 0 if f.workspace == "demo" else real(self, f))
    assert saved_insights.warm(client.app.state.store) == 2 and {f.workspace for f in runs} == {"other"}


def view(window):
    f = Filters.make("demo", window)
    return f, saved_insights.key(f, False, False)


def ingest(client, ws):
    at = datetime.now(timezone.utc) - timedelta(days=1)
    r = client.post(f"{ws}/sessions", json={"platform": "livekit", "external_id": "s1", "agent": "tonys-pizza", "started_at": at.isoformat(),
                                            "turns": [{"role": "user", "text": "Hello"}]},
                    headers={"Authorization": f"Bearer {client.post(f'{ws}/tokens').json()['token']}"})
    assert r.status_code < 300, r.text


PAGES = {"procedure": "procedures/allergen-check", "rule": "procedures/allergen-check/rules/abc", "compare": "releases/compare", "report": "report"}


@pytest.mark.parametrize("name", PAGES)
def test_the_other_pages_are_saved_too(client, files, monkeypatch, name):
    client.put(f"{WS}/files", json={"files": files})
    ingest(client, WS)
    now = datetime.now(timezone.utc)
    window = {"start": (now - timedelta(days=7)).isoformat(), "end": now.isoformat()}
    url, calls, real = f"{WS}/insights/{PAGES[name]}", [], getattr(Insights, name)
    monkeypatch.setattr(Insights, name, lambda self, f, *args: (calls.append(args), real(self, f, *args))[1])
    fresh = client.get(url, params=window).json()
    assert fresh["computed_at"] is None and len(calls) == 1
    first = client.get(url, params={"saved": True, **window}).json()
    assert first["computed_at"] and not first["refreshing"]
    assert {**first, "computed_at": None} == fresh
    assert client.get(url, params={"saved": True, **window}).json() == first and len(calls) == 2
    age(client, timedelta(minutes=5))
    assert client.get(url, params={"saved": True, **window}).json()["refreshing"] and len(calls) == 3
    assert not client.get(url, params={"saved": True, **window}).json()["refreshing"]


def test_pages_do_not_share_results(client, runs):
    for path in ("overview", *PAGES.values(), "procedures/other", "procedures/allergen-check/rules/def", "procedures/other/rules/abc"):
        assert client.get(f"{WS}/insights/{path}", params={"saved": True}).status_code == 200
    for a, b in ((1, 2), (2, 1), (1, None), (None, 1)):
        client.get(f"{WS}/insights/releases/compare", params={"saved": True} | {k: v for k, v in (("a", a), ("b", b)) if v})
    with Session(client.app.state.store.engine) as db:
        assert len(db.exec(select(InsightResult)).all()) == 12


def test_a_result_under_a_minute_old_is_reused_unless_asked(client, runs):
    client.get(URL, params={"saved": True})
    age(client, timedelta(seconds=50))
    assert not client.get(URL, params={"saved": True}).json()["refreshing"] and len(runs) == 1
    old = client.get(URL, params={"saved": True, "refresh": True}).json()
    assert old["refreshing"] and len(runs) == 2
    new = client.get(URL, params={"saved": True}).json()
    assert not new["refreshing"] and new["computed_at"] > old["computed_at"] and len(runs) == 2


def test_a_page_keeps_waiting_for_a_refresh_someone_asked_for(client, runs):
    store, (f, k) = client.app.state.store, view("7d")
    client.get(URL, params={"saved": True})
    assert saved_insights.load(store, f, k, newer=True)[1] is True
    out, claimed = saved_insights.load(store, f, k)  # still under a minute old
    assert out["refreshing"] and claimed is False
    assert saved_insights.load(store, f, k, newer=True)[1] is False
