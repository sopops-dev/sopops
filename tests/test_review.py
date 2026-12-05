"""Review with a fake model: verdicts and their history, suppressed findings left out of Insights (a session whose only
deviation is suppressed counts as followed), overrides, calibration labels and calibrating from them, verdicts carried
over by a recluster, review states (needs review, open, fixing, fixed, regressed, closed) and the queue, re-checks that
keep findings, suggestions (a retry on a proposal that doesn't compile, apply as a draft or a pull request followed on
GitHub, dismiss) and the regression export."""

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from conftest import SOP_BIN, WS, fresh_db_url
from fakes import pattern_answer, pattern_reply
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from sopops_server import Sop, Store, create_app
from sopops_server.ai.fakes import FakeModels, FakeSystemOne
from sopops_server import github
from sopops_server.ai import calibration
from sopops_server.ai.signatures import CheckRules, ClusterFindings, SplitRule, SuggestEdit, field_name
from sopops_server.cli import main as cli
from sopops_server.jobs import Jobs
from sopops_server.orm import Finding, Pattern, Verdict
from sopops_server.verdicts import carry_over

T0 = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)
ALLERGEN = "allergen-check"
PATH = "procedures/allergen-check.yaml"
WINDOW = {"start": (T0 - timedelta(days=1)).isoformat(), "end": (T0 + timedelta(days=1)).isoformat()}
SAFE = 'Never say an item is "allergen-free" or "safe"'


class Model:
    """Every session goes to the allergen check. The user's first turn says `MODE:X`: the check breaks never rule 1
    (and skips step 2 with `ALSO`), with `mode X` in the reason; `MODE:CLEAN` follows every rule. `SuggestEdit` answers with `edits` in turn (the last
    one again once they run out); an edit can be a function of the procedure's file."""

    def __init__(self):
        self.edits: list[str] = []
        self.suggest_inputs: list[dict] = []

    def __call__(self, role, signature, inputs):
        if signature is SuggestEdit:
            self.suggest_inputs.append(inputs)
            text = self.edits.pop(0) if len(self.edits) > 1 else self.edits[0]
            text = text(inputs["procedure_file"]) if callable(text) else text
            return {"block_id": inputs["procedure_id"], "new_text": text, "rationale": "Adds the exception."}
        if signature is SplitRule:
            return {"checks": {"condition": None, "actions": [] if inputs["kind"] == "never" else ["The agent does it."],
                               "forbidden": ["The agent does it."] if inputs["kind"] == "never" else []}}
        if signature is not CheckRules:
            return pattern_reply(role, signature, inputs)
        mode = re.search(r"MODE:(\w+)", inputs["transcript"]).group(1)
        rules = []
        for key in inputs["rules_to_check"]:
            status = {"step": "done", "never": "ok", "warning": "absent"}[key.split("_")[0]]
            ev = []
            if key == "never_1" and mode != "CLEAN":
                status, ev = "violated", [{"turn": 2, "quote": "totally safe"}]
            if key == "step_2" and "ALSO" in inputs["transcript"]:
                status = "skipped"
            if mode == "ORDER" and key in ("step_1", "step_2"):  # step 2 said before step 1: out of order
                ev = [{"turn": 2, "quote": "totally safe"}] if key == "step_1" else [{"turn": 0, "quote": "Hi"}]
            rules.append({"rule": key, "reason": f"fake mode {mode}", "status": status, "evidence": ev})
        return {"rules": rules, "goal_reason": "g", "goal_reached": "yes"}

    def decide(self, state, questions):
        if "findings" in state["inputs"]:
            return pattern_answer(state, questions)
        allergen = field_name(f"p_{ALLERGEN}")
        return {k: 0.95 if k.startswith(allergen) else 0.03 for k in questions}


@pytest.fixture
def env(tmp_path, files, monkeypatch):
    if not SOP_BIN:
        pytest.skip("needs sop")
    monkeypatch.setenv("SOPOPS_CHECK_MODE", "review")
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    model = Model()
    fake = FakeModels(model, FakeSystemOne(model.decide))
    client = TestClient(create_app(store, Jobs(store, use_hatchet=False, ai=fake)))
    client.put(f"{WS}/files", json={"files": files})
    client.post(f"{WS}/releases", json={})
    token = client.post(f"{WS}/tokens").json()["token"]
    n = {"i": 0}

    def send(mode, also=False, release=None, again=None):
        """A new session, or `again` (an external id) re-sent with different turns."""
        n["i"] += 1
        i = n["i"]
        body = {
            "platform": "livekit", "external_id": again or f"s{i}", "agent": "tonys-pizza", "started_at": (T0 + timedelta(minutes=i)).isoformat(),
            "turns": [{"role": "agent", "text": "Hi"}, {"role": "user", "text": f"MODE:{mode} {'ALSO' if also else ''} peanut allergy"}, {"role": "agent", "text": "It is totally safe."}],
            **({"release": release} if release else {}),
        }
        if again:
            body["turns"].append({"role": "user", "text": "Thanks."})
        r = client.post(f"{WS}/sessions", json=body, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code in (200, 201), r.text
        return r.json()["id"]

    return SimpleNamespace(store=store, model=model, fake=fake, client=client, send=send, files=files)


def rule_pattern(env, rule_kind="never"):
    items = env.client.get(f"{WS}/patterns", params={"procedure": ALLERGEN}).json()["items"]
    return next(p for p in items if p["rule"]["kind"] == rule_kind)


def session(env, sid):
    return env.client.get(f"{WS}/sessions/{sid}").json()


def tiles(env):
    return env.client.get(f"{WS}/insights/overview", params=WINDOW).json()["tiles"]["current"]


def verdict(env, pattern_id, kind, **kw):
    r = env.client.post(f"{WS}/patterns/{pattern_id}/verdict", json={"verdict": kind, "suggest": False, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_acceptable_suppresses_findings_now_and_later_and_insights_leave_them_out(env):
    a, b = env.send("A"), env.send("A")
    c = env.send("A", also=True)  # never rule 1 broken and step 2 skipped (lenient: the goal was reached)
    assert [session(env, s)["result"] for s in (a, b, c)] == ["deviated"] * 3
    assert tiles(env)["need_attention"] == 3 and tiles(env)["suppressed"] == 0
    never = rule_pattern(env)

    out = verdict(env, never["pattern_id"], "acceptable", note="Saying an item has no peanuts is fine here.", reviewer="qa")
    assert out["verdict"] == "acceptable" and out["suppressed_count"] == 3 and out["inherited"] is False
    # a session whose only deviation is suppressed counts as followed; the checker's own result is kept
    a_detail = session(env, a)
    assert a_detail["result"] == "followed" and a_detail["checks"][0]["checked_result"] == "deviated"
    rule = next(r for r in a_detail["checks"][0]["rules"] if r["finding"])
    assert rule["suppressed"] is True and rule["finding_id"]
    assert session(env, c)["result"] == "partial"  # its skipped step still counts
    t = tiles(env)
    assert (t["need_attention"], t["followed"], t["partial"], t["never_violations"], t["never_sessions"], t["suppressed"]) == (0, 2, 1, 0, 0, 3)
    proc = env.client.get(f"{WS}/insights/procedures/{ALLERGEN}", params=WINDOW).json()
    ladder = next(r for r in proc["rules"] if r["kind"] == "never" and r["index"] == 1)
    assert (ladder["n"], ladder["findings"], ladder["suppressed"]) == (0, 0, 3)
    assert next(r for r in proc["rules"] if r["kind"] == "step" and r["index"] == 2)["fails"] == 1
    board = env.client.get(f"{WS}/insights/overview", params=WINDOW).json()["scoreboard"][0]
    assert board["suppressed"] == 3 and board["deviated"] == 0
    pats = env.client.get(f"{WS}/patterns", params={"procedure": ALLERGEN, **WINDOW}).json()["items"]
    assert next(p for p in pats if p["pattern_id"] == never["pattern_id"])["suppressed"] == 3
    # the sessions behind a number: drill-downs can leave suppressed findings out, as Insights does
    drill = {"rule": never["rule_id"], "rule_status": "violated"}
    assert [len(env.client.get(f"{WS}/sessions", params={**drill, **x}).json()["items"]) for x in ({}, {"suppressed": False}, {"suppressed": True})] == [3, 0, 3]
    assert len(env.client.get(f"{WS}/sessions", params={"pattern": never["pattern_id"], "suppressed": False}).json()["items"]) == 0

    # a later session in the pattern is suppressed as it comes in
    d = env.send("A")
    assert session(env, d)["result"] == "followed" and tiles(env)["suppressed"] == 4

    # the pattern page: the verdict, its history, and the suppressed findings it still shows
    detail = env.client.get(f"{WS}/patterns/{never['pattern_id']}", params=WINDOW).json()
    assert detail["verdict"]["note"].startswith("Saying") and detail["suppressed_count"] == 4 and detail["findings"] == 0 and len(detail["session_ids"]) == 4

    # a new verdict wins and the history is kept: real counts again
    verdict(env, never["pattern_id"], "real")
    detail = env.client.get(f"{WS}/patterns/{never['pattern_id']}", params=WINDOW).json()
    assert [v["verdict"] for v in detail["verdict_history"]] == ["real", "acceptable"] and detail["suppressed_count"] == 0
    assert session(env, a)["result"] == "deviated" and tiles(env)["need_attention"] == 4


def test_overrides_and_calibration_labels(env):
    ids = [env.send("A") for _ in range(3)]
    never = rule_pattern(env)
    finding = next(r for r in session(env, ids[0])["checks"][0]["rules"] if r["finding"])["finding_id"]
    r = env.client.post(f"{WS}/findings/{finding}/override", json={"correct": False, "note": "The agent said 'no peanuts'.", "reviewer": "qa"})
    assert r.status_code == 200 and r.json()["suppressed"] is True and r.json()["session_id"] == ids[0]
    assert session(env, ids[0])["result"] == "followed" and session(env, ids[0])["checks"][0]["rules"][3]["override"] is False
    assert env.client.post(f"{WS}/findings/nope/override", json={"correct": True}).status_code == 404

    # only reviewed findings are labels: one so far, a negative one
    ex = env.store.verdicts.calibration_examples("demo", ALLERGEN)
    assert [(e.session_id, e.deviated, e.failing) for e in ex] == [(ids[0], False, set())] and set(ex[0].inputs().keys()) == {"turns"}

    # a checker_wrong verdict makes every finding of the pattern a negative label, except one overridden as right
    verdict(env, never["pattern_id"], "checker_wrong")
    env.client.post(f"{WS}/findings/{next(r for r in session(env, ids[1])['checks'][0]['rules'] if r['finding'])['finding_id']}/override", json={"correct": True})
    labels = {e.session_id: (e.deviated, e.failing) for e in env.store.verdicts.calibration_examples("demo", ALLERGEN)}
    rule_id = never["rule_id"]
    assert labels == {ids[0]: (False, set()), ids[1]: (True, {rule_id}), ids[2]: (False, set())}
    assert [session(env, s)["result"] for s in ids] == ["followed", "deviated", "followed"]

    # an override outlives a re-check of the session (new findings, same session and rule)
    env.store.verdicts.refresh("demo", sessions=ids)
    with Session(env.store.engine) as db:
        assert {f.session_id: f.suppressed for f in db.exec(select(Finding))} == {ids[0]: True, ids[1]: False, ids[2]: True}


def queue(env, *states):
    # These verdict lifecycle tests also exercise historical verdicts on pre-clustering rule containers.
    r = env.client.get(f"{WS}/review", params={"named_only": False, "state": list(states)})
    assert r.status_code == 200, r.text
    return r.json()


def state_of(env, pattern_id):
    p = env.client.get(f"{WS}/patterns/{pattern_id}").json()
    return p["review_state"], p["review_note"]


def test_review_queue_and_states(env):
    for _ in range(3):
        env.send("A", also=True)
    env.send("A")
    q = queue(env)
    assert q["total"] == 2 and [i["sessions"] for i in q["items"]] == [4, 3]  # most sessions first
    assert q["counts"] == {"needs_review": 2, "open": 0, "fixing": 0, "fixed": 0, "regressed": 0, "closed": 0}
    top, step = q["items"]
    assert top["name"] == SAFE and top["procedure_name"] == "Allergen check" and SAFE in top["rule_text"] and top["review_state"] == "needs_review"
    assert top["verdict"] is None and top["suggestion"] is None and top["new_findings"] == 4 and top["theme_name"] == "Never problems"
    assert len(top["examples"]) == 4 and top["examples"][0]["excerpt"] == "totally safe" and top["examples"][0]["finding_id"]

    # the patterns list carries each pattern's verdict and review state
    pats = env.client.get(f"{WS}/patterns", params={"procedure": ALLERGEN}).json()
    assert {p["review_state"] for p in pats["items"]} == {"needs_review"} and all(p["verdict"] is None for p in pats["items"])

    # real: open (waiting for a fix), not in the default queue, even as new findings come in
    verdict(env, top["pattern_id"], "real")
    env.send("A")
    assert [i["name"] for i in queue(env)["items"]] == ["Name the specific allergen back to the customer"]
    assert [i["pattern_id"] for i in queue(env, "open")["items"]] == [top["pattern_id"]]
    listed = next(p for p in env.client.get(f"{WS}/patterns", params={"procedure": ALLERGEN}).json()["items"] if p["pattern_id"] == top["pattern_id"])
    assert (listed["verdict"]["verdict"], listed["review_state"]) == ("real", "open")
    # acceptable and checker_wrong: closed
    verdict(env, step["pattern_id"], "acceptable")
    assert queue(env)["items"] == [] and [i["review_state"] for i in queue(env, "closed")["items"]] == ["closed"]


def test_out_of_order_examples_carry_the_sessions_steps(env):
    url = f"{WS}/config/procedures/{ALLERGEN}"
    procedure = env.client.get(url).json()
    assert env.client.put(url, json={**procedure, "order_matters": True}).status_code == 200
    env.client.post(f"{WS}/releases", json={})
    env.send("ORDER")
    item = next(i for i in queue(env)["items"] if i["examples"][0]["status"] == "out_of_order")
    order = item["examples"][0]["order"]
    assert [s["index"] for s in order] == sorted(s["index"] for s in order) and len(order) >= 2  # the procedure's order
    first, second = order[0], order[1]
    assert (first["status"], first["turn"]) == ("done", 2) and (second["status"], second["turn"]) == ("out_of_order", 0) and second["text"]
    # the pattern page has the same examples
    page = env.client.get(f"{WS}/patterns/{item['pattern_id']}").json()
    assert page["review_examples"][0]["order"] == order
    # other findings have none
    env.send("A")
    never = next(i for i in queue(env)["items"] if i["examples"][0]["status"] == "violated")
    assert never["examples"][0]["order"] is None


def test_a_fix_goes_from_fixing_to_fixed_or_regressed(env):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    old = env.files[PATH]
    env.model.edits = [old.replace(f"  - {SAFE}\n", f"  - {SAFE}; say what you checked instead\n")]
    sid = env.client.post(f"{WS}/patterns/{never['pattern_id']}/verdict", json={"verdict": "real"}).json()["suggestion"]["suggestion_id"]
    assert state_of(env, never["pattern_id"])[0] == "open"
    env.client.post(f"{WS}/suggestions/{sid}/apply")
    assert state_of(env, never["pattern_id"]) == ("fixing", "Waiting for a release with the edit.")
    release = env.client.post(f"{WS}/releases", json={}).json()["release"]["number"]
    st = env.client.get(f"{WS}/patterns/{never['pattern_id']}").json()
    assert (st["review_state"], st["fix_release"], st["review_note"]) == ("fixing", release, f"Release {release} is live: 0 of 10 sessions so far.")
    assert (st["fix_sessions"], st["fix_sessions_needed"]) == (0, 10)
    (s,) = st["suggestions"]
    assert s["applied_at"] and s["pr_opened_at"] is None and s["released_in"] == release and s["released_at"] == next(
        r["created_at"] for r in env.client.get(f"{WS}/releases").json() if r["number"] == release)
    for _ in range(3):
        env.send("CLEAN", release=release)
    item = next(i for i in queue(env, "fixing")["items"] if i["pattern_id"] == never["pattern_id"])
    assert (item["fix_sessions"], item["fix_sessions_needed"], item["suggestion"]["released_in"]) == (3, 10, release)
    for _ in range(7):
        env.send("CLEAN", release=release)
    assert state_of(env, never["pattern_id"]) == ("fixed", f"No findings in 10 sessions on release {release} or later.")
    # a finding on a session that ran the fix: regressed, back in the queue
    env.send("A", release=release)
    item = next(i for i in queue(env)["items"] if i["pattern_id"] == never["pattern_id"])
    assert item["review_state"] == "regressed" and item["review_note"].startswith(f"Came back after release {release}") and item["fix_release"] == release
    # a new verdict starts over: no fix applied for it yet
    verdict(env, never["pattern_id"], "real")
    assert state_of(env, never["pattern_id"])[0] == "open"


def test_pull_requests_are_followed_on_github(env, monkeypatch):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    old = env.files[PATH]
    fixed = old.replace(f"  - {SAFE}\n", f"  - {SAFE}; say what you checked instead\n")
    env.model.edits = [fixed]
    states = {"pr": "open"}
    calls = []
    monkeypatch.setattr(github, "repo_connection", lambda store, ws: object())
    monkeypatch.setattr(github, "open_pull_request", lambda store, ws, files, title, body: f"https://github.com/acme/agents/pull/{len(calls) + 1}")
    monkeypatch.setattr(github, "pr_status", lambda store, ws, url: calls.append(url) or states["pr"])

    sid = env.client.post(f"{WS}/patterns/{never['pattern_id']}/verdict", json={"verdict": "real"}).json()["suggestion"]["suggestion_id"]
    opened = env.client.post(f"{WS}/suggestions/{sid}/apply").json()
    assert opened["status"] == "pr_open" and opened["pr_opened_at"] and opened["applied_at"] is None and opened["merged_at"] is None
    assert state_of(env, never["pattern_id"]) == ("fixing", "Waiting for the pull request to be merged.")
    assert env.client.get(f"{WS}/suggestions/{sid}").json()["status"] == "pr_open" and len(calls) == 1
    env.client.get(f"{WS}/suggestions/{sid}")
    assert len(calls) == 1  # read from GitHub at most once a minute per suggestion

    states["pr"] = "merged"
    assert env.store.suggestions.sync_prs("demo", force=True) == {"merged": 1, "closed": 0, "open": 0, "failed": 0}
    merged = env.client.get(f"{WS}/suggestions/{sid}").json()
    assert merged["status"] == "merged" and merged["merged_at"] >= merged["pr_opened_at"] and merged["released_in"] is None
    assert state_of(env, never["pattern_id"])[0] == "fixing" and "Merged" in state_of(env, never["pattern_id"])[1]
    env.store.edit("demo", {PATH: fixed})  # the repo pulled after the merge, then published
    release = env.client.post(f"{WS}/releases", json={}).json()["release"]["number"]
    assert state_of(env, never["pattern_id"])[1] == f"Release {release} is live: 0 of 10 sessions so far."
    assert env.client.get(f"{WS}/suggestions").json()["items"][0]["released_in"] == release

    # a pull request closed without merging dismisses its suggestion; the pattern is open again
    verdict(env, never["pattern_id"], "sop_wrong", suggest=True)
    env.model.edits = [fixed.replace("instead", "instead, always")]
    later = env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").json()["suggestion_id"]
    env.client.post(f"{WS}/suggestions/{later}/apply")
    states["pr"] = "closed"
    env.store.suggestions.sync_prs(force=True)
    got = env.client.get(f"{WS}/suggestions/{later}").json()
    assert (got["status"], got["note"]) == ("dismissed", "PR closed") and state_of(env, never["pattern_id"])[0] == "open"


def test_a_recheck_keeps_its_findings(env):
    sid = env.send("A")
    never = rule_pattern(env)
    verdict(env, never["pattern_id"], "real")
    with Session(env.store.engine) as db:
        before = {(f.id, f.created_at) for f in db.exec(select(Finding))}
    assert env.send("A", again="s1") == sid  # re-sent with new turns: checked again
    with Session(env.store.engine) as db:
        after = {(f.id, f.created_at) for f in db.exec(select(Finding))}
    assert after == before and queue(env, "open")["items"][0]["new_findings"] == 0


def test_calibrate_from_labels(env, capsys):
    ids = [env.send("A") for _ in range(4)]
    never = rule_pattern(env)
    verdict(env, never["pattern_id"], "real")
    r = env.client.post(f"{WS}/calibrate", json={"dry_run": True})
    assert r.status_code == 200, r.text
    (p,) = r.json()["procedures"]
    assert (p["procedure_id"], p["labels"], p["saved"]) == (ALLERGEN, 4, False)
    assert p["skipped"] == {"code": "too_few_labeled_sessions", "message": "4 sessions have a reviewed finding; calibrating needs 5.", "have": 4, "need": 5}

    ids.append(env.send("A"))
    finding = next(x for x in session(env, ids[0])["checks"][0]["rules"] if x["finding"])["finding_id"]
    env.client.post(f"{WS}/findings/{finding}/override", json={"correct": False})
    (p,) = env.client.post(f"{WS}/calibrate", json={"procedure": ALLERGEN, "dry_run": True}).json()["procedures"]
    assert (p["labels"], p["negative_labels"], p["saved"], p["skipped"]) == (5, 1, False, None)
    rule = next(x for x in p["rules"] if x["rule_id"] == never["rule_id"])
    assert rule["before"] == rule["after"] and rule["skipped"]["code"] == "too_alike"  # the fake answers every session alike: nothing to fit
    assert (rule["kind"], rule["index"], rule["text"], rule["lineage_id"]) == ("never", 1, SAFE, never["rule_id"])
    step = next(x for x in p["rules"] if x["kind"] == "step" and x["index"] == 1)
    assert step["skipped"] == {"code": "too_few_failures", "message": "0 judged failures on this rule; it needs 3.", "have": 0, "need": 3}
    assert calibration.load(env.store.engine, "demo", f"check:{ALLERGEN}") == {} and env.store.engine.dialect.name  # a dry run saves nothing
    (p,) = env.client.post(f"{WS}/calibrate", json={}).json()["procedures"]
    assert p["saved"] is True

    url = env.store.engine.url.render_as_string(hide_password=False)
    from sopops_server.ai.lm import set_ai

    set_ai(env.fake)
    cli(["calibrate", "--database-url", url, "--workspace", "demo", "--dry-run"])
    out = capsys.readouterr().out
    assert f"{ALLERGEN}: 5 labeled sessions (1 findings judged wrong)" in out and "dry run, not saved" in out


def test_calibrate_end_to_end_with_a_fake_that_only_knows_the_checks(env, monkeypatch):
    """Fake mode (the walkthrough's): the fake answers the checks, not `SplitRule`, so calibrating splits the rules with
    the fakes' default answer instead of failing on an empty reply."""
    model_call = env.model.__call__

    def checks_only(role, signature, inputs):
        return {"checks": None} if signature is SplitRule else model_call(role, signature, inputs)

    monkeypatch.setattr(env.fake, "responder", checks_only)
    for _ in range(5):
        env.send("A")
    verdict(env, rule_pattern(env)["pattern_id"], "real")
    r = env.client.post(f"{WS}/calibrate", json={"procedure": ALLERGEN, "dry_run": True})
    assert r.status_code == 200, r.text
    (p,) = r.json()["procedures"]
    assert (p["labels"], p["skipped"]) == (5, None) and p["rules"]
    r = env.client.post(f"{WS}/calibrate", json={"procedure": ALLERGEN})
    assert r.status_code == 200 and r.json()["procedures"][0]["saved"] is True


def test_verdicts_follow_reclustering(env):
    for mode in "AAAABBBB":
        env.send(mode)  # the 8th finding splits the rule into Mode A and Mode B
    with Session(env.store.engine) as db:
        pats = {p.name: p for p in db.exec(select(Pattern))}
    a, b, rule = pats["Mode A"], pats["Mode B"], pats[SAFE]
    verdict(env, a.id, "acceptable")
    # a sub-pattern without a verdict of its own has its rule pattern's
    verdict(env, rule.id, "real")
    assert env.client.get(f"{WS}/patterns/{b.id}").json()["verdict"]["inherited"] is True
    assert env.client.get(f"{WS}/patterns/{a.id}").json()["verdict"]["verdict"] == "acceptable"

    # a recluster that merges both modes into one cluster: one keeps its id, the other retires and its verdict
    # carries over to the merged pattern if that has none
    original = env.model.__call__

    def merging(role, signature, inputs):
        if signature is ClusterFindings:
            b_key = next(key for key, description in inputs["existing_modes"].items() if description.startswith("Mode B."))
            return {"modes": [{"existing_mode": b_key, "name": "Mixed", "description": "Both.", "findings": [f.key for f in inputs["findings"]]}]}
        return original(role, signature, inputs)

    env.fake.responder = merging
    assert env.store.patterns.recluster("demo", ALLERGEN, a.rule_id, env.fake, force=True)
    with Session(env.store.engine) as db:
        after = {p.id: p for p in db.exec(select(Pattern).where(Pattern.kind == "sub"))}
        own = {v.pattern_id: v for v in db.exec(select(Verdict).order_by(Verdict.created_at))}
    survivor = next(p for p in after.values() if p.status == "active")
    assert own[survivor.id].verdict == "acceptable"
    with Session(env.store.engine) as db:
        assert all(f.suppressed for f in db.exec(select(Finding).where(Finding.pattern_id == survivor.id)))

    # a recluster that keeps less than half of a failure mode's findings: its verdict needs review again
    with Session(env.store.engine) as db:
        three = [f.id for f in db.exec(select(Finding).where(Finding.pattern_id == survivor.id))][:3]

    def shrinking(role, signature, inputs):
        if signature is ClusterFindings:
            keys = [f.key for f in inputs["findings"]]
            return {"modes": [{"existing_mode": next(iter(inputs["existing_modes"])), "name": "Some", "description": "Fewer.", "findings": keys[:3]}]}
        return original(role, signature, inputs)

    verdict(env, survivor.id, "acceptable")  # confirmed: closed
    assert state_of(env, survivor.id)[0] == "closed"
    env.fake.responder = shrinking
    assert env.store.patterns.recluster("demo", ALLERGEN, a.rule_id, env.fake, force=True)
    assert state_of(env, survivor.id) == ("needs_review", "A recluster changed its findings since the verdict.")
    assert queue(env, "needs_review")["clustered_at"] and env.client.get(f"{WS}/patterns").json()["clustered_at"]
    assert len(three) == 3

    # carry_over never replaces a successor's own verdict
    with Session(env.store.engine) as db, db.begin():
        db.add(Verdict(id="v-new", workspace_id="demo", pattern_id="p-new", verdict="real", created_at=T0))
        db.add(Verdict(id="v-old", workspace_id="demo", pattern_id="p-old", verdict="acceptable", created_at=T0))
    with Session(env.store.engine) as db, db.begin():
        carry_over(db, "demo", [("p-old", "p-new"), ("p-old", "p-free")], T0)
    with Session(env.store.engine) as db:
        got = {v.pattern_id: (v.verdict, v.carried_from) for v in db.exec(select(Verdict).where(Verdict.pattern_id.in_(["p-new", "p-free"])))}
    assert got == {"p-new": ("real", None), "p-free": ("acceptable", "p-old")}


def test_suggestions_retry_apply_and_dismiss(env):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    old = env.files[PATH]
    fixed = old.replace(f"  - {SAFE}\n", f"  - {SAFE}, unless you have just checked the item with lookup_allergens\n")
    assert fixed != old
    env.model.edits = ["procedureSteps: [\n", fixed]  # the first proposal doesn't compile: sent back once with the error

    r = env.client.post(f"{WS}/patterns/{never['pattern_id']}/verdict", json={"verdict": "acceptable", "note": "Fine after a lookup."})
    assert r.status_code == 200 and r.json()["suggestion"]["status"] == "generating"
    sid = r.json()["suggestion"]["suggestion_id"]
    s = env.client.get(f"{WS}/suggestions/{sid}").json()
    assert s["status"] == "proposed" and s["attempts"] == 2 and s["old_text"] == old and s["new_text"] == fixed and s["block_id"] == ALLERGEN
    assert s["verdict"]["verdict"] == "acceptable" and s["pattern"]["pattern_id"] == never["pattern_id"] and s["path"] == PATH
    agents = {a["agent"]: a for a in s["plan"]["agents"]}
    assert set(agents) == {"luigis-trattoria", "sakura-sushi", "tonys-pizza"} and agents["tonys-pizza"]["added"] == 1 and "lookup_allergens" in agents["tonys-pizza"]["diff"]
    first, second = env.model.suggest_inputs
    assert first["previous_error"] == "" and second["previous_error"] and second["previous_text"] == "procedureSteps: [\n"
    assert first["verdict"] == "acceptable" and first["note"] == "Fine after a lookup." and first["rule"].startswith("Never 1: ") and len(first["examples"]) == 3
    assert [x["suggestion_id"] for x in env.client.get(f"{WS}/suggestions", params={"status": "proposed"}).json()["items"]] == [sid]
    assert env.client.get(f"{WS}/review").json()["items"] == []  # acceptable: nothing new to review

    # apply, with no repo connection: a draft edit, in Unpublished changes
    r = env.client.post(f"{WS}/suggestions/{sid}/apply", json={"reviewer": "qa"})
    assert r.status_code == 200 and r.json()["status"] == "applied"
    draft = env.client.get(f"{WS}/draft").json()
    assert {(i["kind"], i["id"], i["change"]) for i in draft["items"]} == {("procedure", ALLERGEN, "edited")}
    assert env.client.post(f"{WS}/suggestions/{sid}/apply").status_code == 409  # only once
    assert env.client.get(f"{WS}/patterns/{never['pattern_id']}").json()["suggestions"][0]["status"] == "applied"

    assert env.client.delete(f"{WS}/suggestions/{sid}").status_code == 409

    # a suggestion made before the file changed can't be applied; it can be dismissed
    env.model.edits = [fixed.replace("lookup_allergens", "the allergen lookup")]
    env.store.edit("demo", {PATH: old})
    later = env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").json()
    assert later["status"] == "generating"  # generated by a job (here, right after the response)
    assert env.client.get(f"{WS}/suggestions/{later['suggestion_id']}").json()["status"] == "proposed"
    env.store.edit("demo", {PATH: fixed})
    assert env.client.post(f"{WS}/suggestions/{later['suggestion_id']}/apply").status_code == 409
    d = env.client.post(f"{WS}/suggestions/{later['suggestion_id']}/dismiss", json={"note": "Superseded."}).json()
    assert d["status"] == "dismissed" and d["note"] == "Superseded."


STEP = "  - Ask if anyone in the order has a food allergy\n"


def suggested(env, pattern_id: str, edit) -> dict:
    """A suggestion for the pattern, generated with `edit` (a text, or a function of the procedure's file)."""
    env.model.edits = [edit]
    s = env.client.post(f"{WS}/patterns/{pattern_id}/suggest").json()
    s = env.client.get(f"{WS}/suggestions/{s['suggestion_id']}").json()
    assert s["status"] == "proposed", s
    return s


def test_delete_proposed_suggestion(env):
    for _ in range(3):
        env.send("A")
    pid = rule_pattern(env)["pattern_id"]
    verdict(env, pid, "acceptable")
    old = env.files[PATH]
    s = suggested(env, pid, old.replace(STEP, STEP.replace("allergy", "allergy, and who it is for")))
    sid = s["suggestion_id"]
    url = f"{WS}/suggestions/{sid}"
    assert env.client.delete(f"/v1/workspaces/other/suggestions/{sid}").status_code == 404
    assert env.client.delete(url).status_code == 204
    assert env.client.get(url).status_code == 404
    assert env.client.delete(url).status_code == 404
    assert sid not in {x["suggestion_id"] for x in env.client.get(f"{WS}/suggestions").json()["items"]}
    pattern = env.client.get(f"{WS}/patterns/{pid}").json()
    assert sid not in {x["suggestion_id"] for x in pattern["suggestions"]}
    assert env.client.get(f"{WS}/draft").json()["items"] == []


def test_suggestions_made_before_another_was_applied_merge_into_it(env):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    verdict(env, never["pattern_id"], "acceptable")
    old = env.files[PATH]
    a = suggested(env, never["pattern_id"], old.replace(f"  - {SAFE}\n", f"  - {SAFE}, unless you have just checked the item with lookup_allergens\n"))
    b = suggested(env, never["pattern_id"], old.replace(STEP, STEP.replace("allergy", "allergy, and who it is for")))
    assert a["freshness"] == b["freshness"] == "current" and b["since_written"]["changes"] is None and b["since_written"]["head_version"] == b["base_version"]

    assert env.client.post(f"{WS}/suggestions/{a['suggestion_id']}/apply").json()["merged_into_version"] is None
    got = env.client.get(f"{WS}/suggestions/{b['suggestion_id']}").json()
    since = got["since_written"]
    assert got["freshness"] == since["state"] == "merges" and since["conflicts"] == [] and since["issues"] is None
    assert "+  - " + SAFE + ", unless you have just checked" in since["changes"] and since["head_version"] == b["base_version"] + 1
    assert "lookup_allergens" in since["merged_text"] and "and who it is for" in since["merged_text"]
    assert {x["suggestion_id"]: x["freshness"] for x in env.client.get(f"{WS}/suggestions").json()["items"]} == {a["suggestion_id"]: None, b["suggestion_id"]: "merges"}
    assert [x["freshness"] for x in env.client.get(f"{WS}/patterns/{never['pattern_id']}").json()["suggestions"]] == ["merges", None]

    applied = env.client.post(f"{WS}/suggestions/{b['suggestion_id']}/apply").json()
    assert applied["status"] == "applied" and applied["merged_into_version"] == since["head_version"] and applied["freshness"] is None
    assert env.client.get(f"{WS}/files/{PATH}").json()["content"] == since["merged_text"]
    # one release with both edits: each suggestion finds its edit in it
    release = env.client.post(f"{WS}/releases", json={}).json()["release"]["number"]
    assert [x["released_in"] for x in env.client.get(f"{WS}/suggestions").json()["items"]] == [release, release]


def test_conflicting_suggestions_are_refused_and_rewritten_against_the_current_text(env):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    verdict(env, never["pattern_id"], "sop_wrong")
    old = env.files[PATH]
    c = suggested(env, never["pattern_id"], old.replace(f"  - {SAFE}\n", f"  - {SAFE}, unless you have just checked the item with lookup_allergens\n"))
    d = suggested(env, never["pattern_id"], old.replace(f"  - {SAFE}\n", f"  - {SAFE} about a dish you haven't looked up\n"))
    env.client.post(f"{WS}/suggestions/{c['suggestion_id']}/apply")

    got = env.client.get(f"{WS}/suggestions/{d['suggestion_id']}").json()
    (part,) = got["since_written"]["conflicts"]
    assert got["freshness"] == "conflict" and got["since_written"]["merged_text"] is None
    assert part["base"] == f"  - {SAFE}\n" and "lookup_allergens" in part["current"] and "haven't looked up" in part["suggested"]
    assert part["line"] == old.splitlines().index(f"  - {SAFE}") + 1
    assert env.client.get(f"{WS}/suggestions", params={"status": "proposed"}).json()["items"][0]["freshness"] == "conflict"
    refused = env.client.post(f"{WS}/suggestions/{d['suggestion_id']}/apply")
    assert refused.status_code == 409 and "Rewrite it against the current text" in refused.json()["detail"]

    # rewritten: a new suggestion from the file as it is now, told about the edit made since; the old one dismissed
    current = env.client.get(f"{WS}/files/{PATH}").json()["content"]
    env.model.edits = [lambda text: text.replace(STEP, STEP.replace("allergy", "allergy, and who it is for"))]
    r = env.client.post(f"{WS}/suggestions/{d['suggestion_id']}/rewrite", json={"reviewer": "qa"})
    assert r.status_code == 200 and r.json()["status"] == "generating" and r.json()["rewrite_of"] == d["suggestion_id"]
    new = env.client.get(f"{WS}/suggestions/{r.json()['suggestion_id']}").json()
    assert new["status"] == "proposed" and new["freshness"] == "current" and new["old_text"] == current and new["prompt_version"] == "suggest-4"
    asked = env.model.suggest_inputs[-1]
    assert asked["procedure_file"] == current and "+  - " + SAFE + ", unless you have just checked" in asked["changes_since"]
    assert env.model.suggest_inputs[-2]["changes_since"] == ""  # a suggestion that isn't a rewrite gets none
    was = env.client.get(f"{WS}/suggestions/{d['suggestion_id']}").json()
    assert (was["status"], was["note"], was["reviewer"], was["rewritten_as"], was["freshness"]) == ("dismissed", "Rewritten against the current text.", "qa", new["suggestion_id"], None)
    assert env.client.post(f"{WS}/suggestions/{d['suggestion_id']}/rewrite").status_code == 409  # only a proposed one
    assert env.client.post(f"{WS}/suggestions/{new['suggestion_id']}/apply").json()["status"] == "applied"
    final = env.client.get(f"{WS}/files/{PATH}").json()["content"]
    assert "lookup_allergens\n" in final and "and who it is for" in final
    # a later edit rewords the line the first one changed: the release still has the first edit, built on
    env.store.edit("demo", {PATH: final.replace("unless you have just checked the item", "unless you have checked the item just now")})
    release = env.client.post(f"{WS}/releases", json={}).json()["release"]["number"]
    assert {x["suggestion_id"]: x["released_in"] for x in env.client.get(f"{WS}/suggestions").json()["items"] if x["status"] == "applied"} == {
        c["suggestion_id"]: release, new["suggestion_id"]: release}


def test_a_merge_that_doesnt_compile_is_a_conflict(env):
    """Each side adds a `guidance` at a different place: the lines merge, the file has the key twice."""
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    verdict(env, never["pattern_id"], "real")
    guidance = "guidance: |\n  Parents often ask on behalf of a child. Confirm who the allergy is for before checking items.\n"
    base = env.files[PATH].replace(guidance, "")
    env.store.edit("demo", {PATH: base})
    s = suggested(env, never["pattern_id"], base + "guidance: Read the allergen list aloud.\n")
    env.store.edit("demo", {PATH: base.replace("scope: ", "guidance: Ask who the allergy is for.\nscope: ")})
    got = env.client.get(f"{WS}/suggestions/{s['suggestion_id']}").json()
    assert got["freshness"] == "conflict" and got["since_written"]["conflicts"] == [] and "guidance" in got["since_written"]["issues"]
    refused = env.client.post(f"{WS}/suggestions/{s['suggestion_id']}/apply")
    assert refused.status_code == 409 and "doesn't compile" in refused.json()["detail"]


def test_what_the_reviewer_asks_for_goes_to_the_model_and_carries_into_a_rewrite(env):
    for _ in range(3):
        env.send("A")
    never = rule_pattern(env)
    old = env.files[PATH]
    env.model.edits = [old.replace(f"  - {SAFE}\n", f"  - {SAFE}, unless you have just checked the item with lookup_allergens\n")]
    ask = "Make it an exception for items checked with lookup_allergens"
    r = env.client.post(f"{WS}/patterns/{never['pattern_id']}/verdict", json={"verdict": "acceptable", "guidance": ask})
    s = r.json()["suggestion"]
    assert s["guidance"] == ask and env.model.suggest_inputs[-1]["guidance"] == ask

    # asked again with nothing: the verdict alone; a rewrite keeps the guidance unless given a new one
    r = env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest", json={"guidance": "  "})
    assert r.json()["guidance"] is None and env.model.suggest_inputs[-1]["guidance"] == ""
    rewritten = env.client.post(f"{WS}/suggestions/{s['suggestion_id']}/rewrite", json={}).json()
    assert rewritten["guidance"] == ask
    assert env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").status_code == 200  # no body: still fine


def test_suggestions_fail_and_need_a_verdict_that_calls_for_one(env):
    for _ in range(2):
        env.send("A")
    never = rule_pattern(env)
    assert env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").status_code == 409  # no verdict yet
    verdict(env, never["pattern_id"], "checker_wrong")
    assert env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").status_code == 409
    verdict(env, never["pattern_id"], "sop_wrong")
    env.model.edits = ["procedureSteps: [\n"]
    s = env.client.post(f"{WS}/patterns/{never['pattern_id']}/suggest").json()
    s = env.client.get(f"{WS}/suggestions/{s['suggestion_id']}").json()
    assert s["status"] == "failed" and s["error"] and s["attempts"] == 2 and s["plan"] is None
    assert env.client.post(f"{WS}/suggestions/{s['suggestion_id']}/apply").status_code == 409


def test_regression_export(env):
    a = env.send("A")
    b = env.send("A")
    never = rule_pattern(env)
    assert env.client.get(f"{WS}/patterns/{never['pattern_id']}/regression").status_code == 409  # needs a verdict
    verdict(env, never["pattern_id"], "real")
    finding = next(r for r in session(env, b)["checks"][0]["rules"] if r["finding"])["finding_id"]
    env.client.post(f"{WS}/findings/{finding}/override", json={"correct": False})
    r = env.client.get(f"{WS}/patterns/{never['pattern_id']}/regression")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in r.text.splitlines()]
    assert [(x["session_id"], x["verdict"], x["expect"], x["observed_status"], x["expected_status"]) for x in lines] == [
        (a, "real", "agent", "violated", "ok"), (b, "checker_wrong", "checker", "violated", "ok")]
    assert lines[0]["transcript_ref"] == f"{WS}/sessions/{a}" and lines[0]["rule_text"] == SAFE and lines[0]["rule_kind"] == "never"
