"""Grade the preview call through processing, review, backfill, Insights and its drilldown."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from sqlmodel import Session, select
from conftest import WS
from test_checks import DELIVERY, T0, TURNS, Scenario, env, session

from sopops_server.grading import backfill_batch, call_grade, procedure_grade, scored
from sopops_server.orm import ProcedureCheck, RuleResult, SessionRecord


def rule(key, status="done", **kw):
    fields = dict(id=key, rule_id=key, kind="step", required=False, evidence=[{"turn": 0, "quote": "confirmed"}], option=None, option_of=None, index=1)
    return SimpleNamespace(**{**fields, **kw}, status=status)


def assess(rules, ordered=False, goal=True, statuses=None):
    pc = SimpleNamespace(procedure_id="p", order_matters=ordered, goal_reached=goal, missing_rules=None)
    return procedure_grade(pc, rules, statuses or {})


def test_credit_and_caps():
    five = [rule(str(i)) for i in range(4)] + [rule("skip", "skipped")]
    assert assess(five).score == 92
    five[-1].required = True
    grade = assess(five)
    assert (grade.score, grade.letter, grade.capped, grade.before_cap) == (79, "C+", True, 92)
    assert assess(five, statuses={"skip": "done"}).score == 100
    low = assess([rule("a")] + [rule(str(i), "skipped", required=True) for i in range(4)])
    assert low.before_cap == low.score == 68 and low.cap_reasons and not low.capped
    assert not call_grade([("p", low)]).capped
    high = assess([rule("a")] * 55)
    multi = call_grade([("p", low), ("q", high)])
    assert multi.score == 79 and multi.before_cap == 84 and multi.capped
    assert assess([rule("s", "out_of_order")], ordered=True).score == 90
    assert assess([rule("s", "out_of_order")]).score == 100
    assert assess([rule("x", "not_reached"), rule("y", "not_applicable"), rule("s")]).steps == 1
    assert assess([rule("x", "not_reached")]).score is None
    assert assess([rule("s", evidence=[])]).score is None
    assert assess([rule("n", "violated", kind="never"), rule("s")]).score == 79
    assert assess([rule("w", "unheeded", kind="warning"), rule("s")]).score == 100
    assert assess([rule("s", "skipped", required=None)]).score is None
    assert call_grade([("graded", high), ("unknown", assess([rule("s")], goal=None))]).score is None
    assert scored(99.9999999, []).letter == "A" and scored(92.9999999, []).letter == "A−"


def test_or_options_count_once_after_a_review():
    rules = [rule("s", "skipped", required=True), rule("a", "skipped", kind="option", option=1, option_of="s", required=True),
             rule("b", "not_applicable", kind="option", option=2, option_of="s")]
    grade = assess(rules, statuses={"a": "done"})
    assert grade.steps == 1 and grade.score == 100 and not grade.cap_reasons


def test_preview_processing_review_and_backfill(env):
    config = f"{WS}/config/procedures/{DELIVERY}"
    p = env.client.get(config).json()
    p["steps"] += [{"text": "Confirm delivery time"}, {"text": "Record the order", "tool": "record_order", "required": True}]
    res = env.client.put(config, json=p)
    assert res.status_code == 200, res.text
    assert env.client.post(f"{WS}/releases", json={}).json()["release"]["number"] == 2
    spec = {f"step_{i+1}": ("done", [(i, TURNS[i][1])]) for i in range(4)}
    env.fake.responder = Scenario({DELIVERY: "applied"}, {DELIVERY: {**spec, "step_5": ("skipped", [])}})
    call = env.send(session("preview", release=2))
    sid = call["id"]
    check = next(pc for pc in call["checks"] if pc["procedure_id"] == DELIVERY)
    grade = check["grade"]
    assert (grade["goal_points"], grade["step_credit"], grade["steps"], grade["before_cap"], grade["score"]) == (60, 4, 5, 92, 79)
    assert call["grade"]["capped"] and call["grade"]["letter"] == "C+"
    rid = grade["cap_reasons"][0]["rule_id"]
    filters = dict(start=T0.isoformat(), end="2026-10-02T00:00:00Z", agent="tonys-pizza", release=2)

    def totals():
        tiles = env.client.get(f"{WS}/insights/overview", params=filters).json()["tiles"]
        return tiles["current"]["grading"]

    summary = totals()
    assert (summary["total"], summary["all_goals"], summary["graded"], summary["capped"], summary["average"]) == (1, 1, 1, 1, 79)
    assert summary["cap_reasons"][0]["calls"] == 1
    drill = dict(grade="capped", procedure=DELIVERY, rule=summary["cap_reasons"][0]["rule_id"], since=filters["start"],
                 through=filters["end"], agent=filters["agent"], release=2, offset=0)
    page = env.client.get(f"{WS}/sessions", params=drill)
    assert page.headers["X-Total-Count"] == "1" and page.json()["items"][0]["id"] == sid

    # The live SOP drops the requirement. Historical recovery must use release 2.
    p["steps"][-1]["required"] = False
    assert env.client.put(config, json=p).status_code == 200
    env.client.post(f"{WS}/releases", json={})
    with Session(env.store.engine) as db, db.begin():
        db.get(SessionRecord, sid).grade = None
        for r in db.exec(select(RuleResult).where(RuleResult.session_id == sid)):
            r.required = None
        for pc in db.exec(select(ProcedureCheck).where(ProcedureCheck.session_id == sid)):
            pc.grade = None
    assert totals()["pending"] == 1
    with ThreadPoolExecutor(2) as pool:
        counts = list(pool.map(lambda _: backfill_batch(env.store, 1), range(2)))
    assert sorted(counts) == [0, 1] and totals()["average"] == 79

    correction = env.client.post(f"{WS}/sessions/{sid}/rules/{DELIVERY}/{rid}/label", json={"status": "done"})
    assert correction.status_code == 200, correction.text
    call = env.client.get(f"{WS}/sessions/{sid}").json()
    assert call["grade"]["score"] == 100 and call["grade"]["letter"] == "A+"
    assert not call["grade"]["cap_reasons"] and totals()["capped"] == 0
    assert env.client.get(f"{WS}/sessions", params=drill).json()["items"] == []
    assert backfill_batch(env.store, 1) == 0
    assert env.client.get(f"{WS}/insights/procedures/{DELIVERY}", params=filters).json()["tiles"]["current"]["grading"]["procedure_average"] == 100
    # A fresh check writes the original model judgment again. The latest review still wins.
    from sopops_server.pipeline.process import process_session
    from sopops_server.pipeline.types import SessionRef

    saved = env.store.sessions.load("demo", sid)
    process_session(env.store, SessionRef(workspace_id="demo", session_id=sid, revision=saved.payload_hash), env.fake)
    assert totals()["average"] == 100 and totals()["total"] == 1

    # A backfill racing review must commit the same effective grade in either lock order.
    with Session(env.store.engine) as db, db.begin():
        db.get(SessionRecord, sid).grade = None
    with ThreadPoolExecutor(2) as pool:
        restore = pool.submit(backfill_batch, env.store, 1)
        correct = pool.submit(env.client.post, f"{WS}/sessions/{sid}/rules/{DELIVERY}/{rid}/label", json={"status": "skipped"})
        assert correct.result().status_code == 200
        assert restore.result() in (0, 1)
    assert totals()["average"] == 79 and totals()["capped"] == 1
