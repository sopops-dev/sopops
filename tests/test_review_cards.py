"""One workspace-wide correction keeps its evidence, scope and review history across grouping runs."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlmodel import Session

from sopops_server import review_cards
from sopops_server.ai.fakes import FakeModels
from sopops_server.orm import Finding, Pattern, ProcedureCheck, RuleResult
from sopops_server.schemas import SessionIn


def uid():
    return str(uuid4())


def test_grouped_queue_lifecycle(client):
    store = client.app.state.store
    ws, url = "demo", "/v1/workspaces/demo/review-cards"
    now = datetime.now(timezone.utc)

    def session(i, start):
        return store.sessions.ingest(ws, SessionIn(platform="api", external_id=str(i), started_at=start)).id

    def source(db, procedure, correction):
        p = Pattern(id=uid(), workspace_id=ws, procedure_id=procedure, rule_id=uid(), kind="sub", name="Order read-back",
                    description=correction, session_count=3, created_at=now, updated_at=now)
        db.add(p)
        db.flush()
        return p

    def finding(db, p, sid):
        rid = uid()
        db.add(RuleResult(id=rid, workspace_id=ws, procedure_id=p.procedure_id, rule_id=p.rule_id, session_id=sid,
                          kind="step", index=1, rule_text=p.description, rule_text_hash="abc", status="skipped", evidence=[]))
        db.flush()
        db.add(Finding(id=uid(), workspace_id=ws, procedure_id=p.procedure_id, rule_id=p.rule_id, session_id=sid,
                       rule_result_id=rid, status="skipped", pattern_id=p.id, created_at=now))

    calls = [session(i, now - timedelta(days=1)) for i in range(5)]
    skip = "Skip the full read-back on simple orders."
    confirm = "Read back changed orders before placing them."
    with Session(store.engine, expire_on_commit=False) as db, db.begin():
        a, b, opposite = source(db, "upsell", skip), source(db, "basic", skip), source(db, "basic", confirm)
        for sid in calls[:3]:
            finding(db, a, sid)
        for sid in calls[2:]:
            finding(db, b, sid)
        for sid in calls[:2]:
            finding(db, opposite, sid)
    ai = FakeModels()
    assert client.get(url).json()["pending"] == 3
    client.app.state.jobs.ai = ai
    assert client.post(url + "/group").status_code == 202
    assert client.post(url + "/group").status_code == 202
    assert len(ai.calls) == 2
    def items():
        r = client.get(url)
        assert r.status_code == 200, r.text
        return {c["conditions"]: c for c in r.json()["items"]}
    cards = items()
    assert set(cards) == {skip, confirm}
    card = cards[skip]
    assert (card["sessions"], card["state"]) == (5, "review")
    assert {p["procedure"] for p in card["patterns"]} == {"basic", "upsell"}
    assert (cards[confirm]["sessions"], cards[confirm]["state"]) == (2, "low_volume")

    endpoint = f"{url}/{card['id']}/fixes"
    fix = dict(id=uid(), previous_fix=None, note="Updated both order flows.", pattern_ids=[a.id, b.id])
    assert client.post(endpoint, json={**fix, "pattern_ids": [a.id]}).status_code == 409
    assert client.post(endpoint.replace("/demo/", "/other/"), json=fix).status_code == 404
    for _ in range(2):
        assert client.post(endpoint, json=fix).status_code == 204
    saved = items()[skip]
    assert saved["state"] == "addressed" and len(saved["fixes"]) == 1
    assert {s["id"] for s in saved["fixes"][0]["sources"]} == {a.id, b.id}

    # A replacement source joins the same card and a later call reopens the reviewed issue.
    later = session("recur", now + timedelta(hours=1))
    with Session(store.engine) as db, db.begin():
        new = source(db, "upsell", skip)
        finding(db, new, later)
    review_cards.reconcile(store.engine, ws, ai)
    assert items()[skip]["id"] == card["id"] and items()[skip]["state"] == "reopened"

    sop = "/v1/workspaces/demo/sop-review"
    assert client.get(sop).json()["total"] == 0  # a new source alone is not a confirmed recurrence
    with Session(store.engine) as db, db.begin():
        finding(db, a, later)
    result = client.get(sop).json()
    assert result["counts"]["review"] == 1  # the later call reopened only the upsell SOP
    assert result["items"][0]["procedure"] == "upsell"
    assert client.get(sop + "/summary").json()["counts"] == result["counts"]
    assert client.get(sop, params={"procedure":"basic"}).json()["total"] == 0

    # Ten measured calls in only one affected flow cannot retire a shared correction.
    clean = [session(i + 20, now + timedelta(days=1)) for i in range(10)]
    for proc in ("basic", "upsell"):
        with Session(store.engine) as db, db.begin():
            for sid in clean:
                db.add(ProcedureCheck(id=uid(), workspace_id=ws, procedure_id=proc, session_id=sid, applicable=True,
                                      result="followed", revision="rev", checked_at=now))
        assert items()[skip]["state"] == ("quiet" if proc == "upsell" else "reopened")

    assert client.get(sop).json()["total"] == 0
    all_rows = client.get(sop, params={"tab":"all"}).json()["items"]
    row = next(x for x in all_rows if x["procedure"] == "upsell")
    selected = row["behaviors"][0]
    endpoint = sop + "/upsell/" + selected["id"] + "/verdict"
    payload = dict(request_id=uid(), versions={s["id"]:s["version"] for s in selected["sources"]},
                   scope_version=selected["scope_version"], verdict="checker_wrong")
    assert client.post(endpoint.replace("upsell","basic"),json=payload).status_code == 409
    assert client.post(endpoint,json={**payload,"scope_version":"stale"}).status_code == 409
    assert client.post(endpoint,json=payload).status_code == 204
    assert client.post(endpoint,json=payload).status_code == 204
    assert client.post(endpoint,json={**payload,"request_id":uid()}).status_code == 409
    from sqlmodel import select
    from sopops_server.orm import Verdict
    with Session(store.engine) as db:
        assert {v.pattern_id for v in db.exec(select(Verdict))} == set(payload["versions"])
        assert all(f.suppressed == (f.pattern_id in payload["versions"]) for f in db.exec(select(Finding)))



def test_verification_can_split_a_proposed_merge_and_unknown_keys_fail_closed():
    from sopops_server.ai.signatures import GroupCorrections, VerifyCorrections

    evidence = {
        "skip": dict(pattern="Confirmed short orders unnecessarily", description="Place simple orders immediately.",
                     rule="Skip optional read-back on a short order.", procedure="upsell"),
        "confirm": dict(pattern="Skipped confirmation on a changed order", description="Read changed orders back.",
                        rule="Read back and confirm a changed order.", procedure="basic"),
    }
    def responder(role, signature, inputs):
        if signature is GroupCorrections:
            return {"groups": [dict(patterns=list(inputs["patterns"]), existing_card=None,
                                    correction="Handle order confirmation", conditions="Before placing an order")]}
        assert signature is VerifyCorrections
        return {"separate": list(inputs["candidates"])}

    groups = review_cards.propose(FakeModels(responder), {}, evidence)
    assert [g.patterns for g in groups] == [["skip"], ["confirm"]]

    def missing_pattern(role, signature, inputs):
        return {"groups": []}

    recovered = review_cards.propose(FakeModels(missing_pattern), {}, evidence)
    assert sorted(g.patterns for g in recovered) == [["confirm"], ["skip"]]


def test_ambiguous_assignments_do_not_discard_other_verified_groups():
    from sopops_server.ai.signatures import GroupCorrections, VerifyCorrections

    def responder(role, signature, inputs):
        if signature is GroupCorrections:
            return {"groups": [
                dict(patterns=keys, correction="Collect the name", conditions="When missing", existing_card=None)
                for keys in (["p0", "p1"], ["p2", "p3"], ["p3"], ["unknown"])
            ]}
        assert signature is VerifyCorrections
        assert set(inputs["candidates"]) == {"p1"}
        return {"separate": []}

    evidence = {str(i): dict(pattern=f"Pattern {i}", description="An observed behavior", procedure="orders", rule="")
                for i in range(5)}
    groups = review_cards.propose(FakeModels(responder), {}, evidence)
    assert [g.patterns for g in groups] == [["0", "1"], ["2"], ["3"], ["4"]]


def test_truncated_model_output_keeps_sources_separate():
    from dspy.utils.exceptions import AdapterParseError
    from sopops_server.ai.lm import AIError

    def truncated(role, signature, inputs):
        raise AIError("Incomplete output") from AdapterParseError("JSON", signature, "[]")

    evidence = {key: dict(pattern=key, description=key, procedure="flow", rule="") for key in ("first", "second")}
    groups = review_cards.propose(FakeModels(truncated), {}, evidence)
    assert [g.patterns for g in groups] == [["first"], ["second"]]


def test_nearby_card_requires_explicit_match_and_keeps_opposite_separate():
    from sopops_server.ai.signatures import GroupCorrections, MatchNearbyCorrections

    def pattern(name, description):
        return dict(pattern=name, description=description, procedure="orders", rule=description)
    anchor = pattern("Confirmed short orders with a full read-back", "Place simple orders without confirming them.")
    new = pattern("Confirmed short simple orders instead of placing them", "Place simple orders without confirmation.")
    opposite = pattern("Skipped confirmation on a changed order", "Confirm a changed order before placing it.")
    def respond(role, sig, inputs):
        if sig is GroupCorrections:
            return {"groups": [dict(patterns=[p], correction="Review order", conditions="Before submission")
                               for p in inputs["patterns"]]}
        assert sig is MatchNearbyCorrections and inputs["choices"]["p0"] == ["c0"]
        return {"matches": {"p0": "c0", "p1": "unknown"}}

    cards = {"simple": dict(correction="Skip the read-back", conditions="Simple orders", anchor=anchor)}
    groups = review_cards.propose(FakeModels(respond), cards, {"short": new, "changed": opposite})
    assert {g.patterns[0]: g.existing_card for g in groups} == {"short": "simple", "changed": None}
