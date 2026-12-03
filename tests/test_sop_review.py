"""A source group can belong to two SOPs, but only local evidence decides which SOP needs review."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlmodel import Session

from sopops_server.orm import CardMember, Finding, Pattern, ReviewCard, RuleResult
from sopops_server.schemas import SessionIn


def test_threshold_union_pagination_scope_and_stale_membership(client):
    store = client.app.state.store
    ws, url = "demo", "/v1/workspaces/demo/sop-review"
    now = datetime.now(timezone.utc)

    def uid():
        return str(uuid4())

    calls = [
        store.sessions.ingest(ws, SessionIn(platform="api", external_id=str(i), started_at=now - timedelta(minutes=i))).id
        for i in range(6)
    ]

    def source(db, proc, cid):
        p = Pattern(
            id=uid(),
            workspace_id=ws,
            procedure_id=proc,
            rule_id=uid(),
            kind="sub",
            name="Observed behavior",
            session_count=3,
            created_at=now,
            updated_at=now,
        )
        db.add(p)
        db.flush()
        db.add(CardMember(pattern_id=p.id, card_id=cid, fingerprint="x"))
        return p

    def finding(db, p, sid):
        rr = RuleResult(
            id=uid(),
            workspace_id=ws,
            procedure_id=p.procedure_id,
            rule_id=p.rule_id,
            session_id=sid,
            kind="step",
            index=1,
            rule_text="rule",
            rule_text_hash="abc",
            status="skipped",
            evidence=[],
        )
        db.add(rr)
        db.flush()
        db.add(
            Finding(
                id=uid(),
                workspace_id=ws,
                procedure_id=p.procedure_id,
                rule_id=p.rule_id,
                session_id=sid,
                rule_result_id=rr.id,
                status="skipped",
                pattern_id=p.id,
                created_at=now,
            )
        )

    with Session(store.engine, expire_on_commit=False) as db, db.begin():
        c = ReviewCard(id=uid(), workspace_id=ws, title="One correction", conditions="When applicable", anchor={})
        db.add(c)
        db.flush()
        a, b, other = (source(db, proc, c.id) for proc in ["first", "first", "second"])
        for p, subset in [(a, calls[:3]), (b, calls[1:4]), (other, calls[2:])]:
            for sid in subset:
                finding(db, p, sid)
    assert client.get(url).json()["total"] == 0
    with Session(store.engine) as db, db.begin():
        finding(db, b, calls[4])
    page = client.get(url).json()
    assert page["total"] == page["counts"]["review"] == 1
    row = page["items"][0]
    assert (row["procedure"], row["calls"], row["behaviors"][0]["calls"]) == ("first", 5, 5)
    all_page = client.get(url, params={"tab": "all", "limit": 1}).json()
    assert all_page["total"] == 2 and all_page["next"] == 1
    assert client.get(url, params={"tab": "all", "offset": 1, "limit": 1}).json()["items"][0]["procedure"] == "second"
    assert client.get(url, params={"procedure": "second"}).json()["total"] == 0
    assert client.get(url + "/summary").json()["counts"]["review"] == 1
    group = row["behaviors"][0]
    body = dict(
        request_id=uid(),
        verdict="acceptable",
        scope_version=group["scope_version"],
        versions={s["id"]: s["version"] for s in group["sources"]},
    )
    with Session(store.engine) as db, db.begin():
        new = source(db, "first", c.id)
        finding(db, new, calls[0])
    post = url + "/first/" + c.id + "/verdict"
    assert client.post(post, json=body).status_code == 409
    assert client.post(post.replace("/demo/", "/other/"), json=body).status_code == 409


def test_pending_sources_and_rollback_flag(client, monkeypatch):
    store = client.app.state.store
    now = datetime.now(timezone.utc)
    url = "/v1/workspaces/demo/sop-review"
    assert client.get(url).json()["pending"] == 0
    with Session(store.engine) as db, db.begin():
        db.add(
            Pattern(
                id=str(uuid4()),
                workspace_id="demo",
                procedure_id="order",
                rule_id="rule",
                kind="sub",
                name="Unassigned behavior",
                session_count=2,
                created_at=now,
                updated_at=now,
            )
        )
    summary = client.get(url + "/summary").json()
    assert summary["enabled"] and summary["pending"] == 1 and summary["counts"]["review"] == 0
    monkeypatch.setenv("SOPOPS_SOP_FIRST", "0")
    assert client.get(url + "/summary").json()["enabled"] is False
