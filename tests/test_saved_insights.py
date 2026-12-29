"""The saved Insights overview: shown at once, refreshed behind the response, one refresh at a time."""

from datetime import timedelta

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
    assert saved_insights.overview(store, f, k)[1] is True
    out, claimed = saved_insights.overview(store, f, k)
    assert out["refreshing"] and claimed is False  # someone else has it

    monkeypatch.setattr(Insights, "overview", lambda self, f: 1 / 0)
    saved_insights.refresh_behind(store, f, k)  # logged, not raised
    assert saved_insights.overview(store, f, k)[1] is False
    age(client, saved_insights.LEASE)
    assert saved_insights.overview(store, f, k)[1] is True


def test_old_results_are_not_shown_or_kept(client, runs):
    client.get(URL, params={"saved": True})
    client.get(URL, params={"saved": True, "window": "30d"})
    age(client, saved_insights.KEEP)
    assert not client.get(URL, params={"saved": True}).json()["refreshing"] and len(runs) == 3
    with Session(client.app.state.store.engine) as db:
        assert len(db.exec(select(InsightResult)).all()) == 1
