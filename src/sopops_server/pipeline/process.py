"""`process_session`: what runs after a session is ingested.

1. normalize: canonical turns and tool calls; status received (or incomplete, or failed).
2. route (decisions, see `sopops_server.ai.decide`); not while the workspace's analysis is paused or an extension's gate
   holds the session, nor for a session with one of its skip tags (`sopops_server.analysis`): which procedures applied, and which are excluded because the session
   ended before the procedure started or finished. Status routed, or excluded when there's nothing to check.
3. check (per applicable procedure): every rule's status from decisions, the reasoning model's review of what they
   flag, the goal, and the rollup.
4. finish: status checked (an incomplete session stays incomplete), with the worst procedure result.
5. patterns: each new finding joins its rule's pattern (a decision picks a failure mode on split rules), then
   rules and themes that are due are reclustered and regrouped (see `sopops_server.patterns`). A failure here never fails the
   session; the findings stay unassigned until the next run or the daily recluster.

Each step is a plain function, so it runs the same inline and as a Hatchet task (`sopops_server.jobs.hatchet`). With no
model configured the session stays `received`, with the reason, instead of failing.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING

from .. import extensions
from ..ai import decide, spend, tracing
from ..analysis import PAUSED, skipped
from ..ai import lm as ai_lm
from ..ai.signatures import VERSIONS
from ..errors import NotFound
from .normalize import normalize_tool_calls, normalize_turns
from .procedures import Procedure, candidates
from .rollup import Judged, apply_tool_calls, combine_options, mark_out_of_order, rollup
from .types import (
    INCOMPLETE_REASONS,
    CheckRef,
    CheckResult,
    ProcessResult,
    RouteResult,
    SessionRef,
)

if TYPE_CHECKING:
    from ..ai.lm import AI
    from ..orm import SessionRecord
    from ..patterns import Outcome
    from ..store import Store

log = logging.getLogger("sopops.pipeline")
NO_MODEL = "No model configured: set SOPOPS_MODEL_FAST and SOPOPS_MODEL_REASONING to check sessions against procedures."


def process_session(store: Store, ref: SessionRef, ai: AI | None = None) -> ProcessResult:
    """Every step, in this process."""
    n = normalize_session(store, ref)
    if n.skipped or n.status == "failed" or n.turn_count == 0:
        return n
    r = route_session(store, ref, ai)
    if not r.go:
        return ProcessResult(session_id=ref.session_id, status=r.status, turn_count=n.turn_count, skipped=r.status == "stale", reason=r.reason)
    for pid in r.to_check:
        c = check_procedure(store, CheckRef(**ref.model_dump(), procedure_id=pid), ai)
        if not c.stored:
            return ProcessResult(session_id=ref.session_id, status=n.status, turn_count=n.turn_count, skipped=True)
    done = finish_session(store, ref, n.turn_count)
    if not done.skipped:
        assign_patterns(store, ref, ai)
    return done


def session_event(store: Store, ref: SessionRef, events: list[dict]) -> None:
    """Runs for each batch of events appended to an open session (`…/events`). Reserved for checking rules while a
    session is still going, and sending guidance back, in a later version; does nothing yet."""


def normalize_session(store: Store, ref: SessionRef) -> ProcessResult:
    try:
        session = store.sessions.load(ref.workspace_id, ref.session_id)
    except NotFound:  # deleted since: nothing to do, and nothing to retry
        return ProcessResult(session_id=ref.session_id, status="failed", turn_count=0, skipped=True)
    if session.payload_hash != ref.revision:
        return ProcessResult(session_id=ref.session_id, status=session.status, turn_count=len(session.turns), skipped=True)
    try:
        turns = normalize_turns(session.turns, session.started_at)
        tool_calls = normalize_tool_calls(session.tool_calls, session.started_at)
    except Exception as e:  # a payload we can't make sense of: keep it, and say why
        store.sessions.finish(ref, session.turns, session.tool_calls, "failed", f"normalize: {e}")
        raise
    if session.status_reason in INCOMPLETE_REASONS:  # set at ingest (the sender said so) or when an idle open session closed
        status, reason = "incomplete", session.status_reason
    elif not turns:
        status, reason = "incomplete", "No turns."
    else:
        status, reason = "received", None
    applied = store.sessions.finish(ref, turns, tool_calls, status, reason)
    return ProcessResult(session_id=ref.session_id, status=status, turn_count=len(turns), skipped=not applied)


def _load(store: Store, ref: SessionRef) -> SessionRecord | None:
    try:
        s = store.sessions.load(ref.workspace_id, ref.session_id)
    except NotFound:
        return None
    return s if s.payload_hash == ref.revision else None


def _incomplete(s: SessionRecord) -> bool:
    """The sender said the transcript is incomplete: the session is still checked, but its status stays incomplete."""
    return s.status_reason in INCOMPLETE_REASONS


def route_session(store: Store, ref: SessionRef, ai: AI | None = None) -> RouteResult:
    ai = ai or store.ai_keys.ai(ref.workspace_id)
    s = _load(store, ref)
    if s is None:
        return RouteResult(session_id=ref.session_id, go=False, status="stale")
    if not s.turns:
        return RouteResult(session_id=ref.session_id, go=False, status=s.status, reason=s.status_reason)
    incomplete = _incomplete(s)
    base = "incomplete" if incomplete else "received"
    if store.analysis.paused(ref.workspace_id):  # held until it's resumed, which queues it again
        store.checks.reset(ref, base, s.status_reason if incomplete else PAUSED)
        return RouteResult(session_id=ref.session_id, go=False, status=base, reason=PAUSED)
    if (tag := store.analysis.skip_for(ref.workspace_id, ref.session_id)) is not None:
        status, why = ("incomplete", s.status_reason) if incomplete else ("excluded", skipped(tag))
        store.checks.reset(ref, status, why)
        return RouteResult(session_id=ref.session_id, go=False, status=status, reason=skipped(tag))
    # an extension's gate, after the skip tags so a session that's never checked isn't counted against it
    if (why := extensions.held(ref.workspace_id, ref.session_id)) is not None:  # held like a pause, until release_held
        store.checks.reset(ref, base, why)
        return RouteResult(session_id=ref.session_id, go=False, status=base, reason=why)
    if not ai_lm.configured(ai):
        store.checks.reset(ref, base, s.status_reason if incomplete else NO_MODEL)
        return RouteResult(session_id=ref.session_id, go=False, status=base, reason=NO_MODEL)
    cand = candidates(store, s)
    if cand.release is None or not cand.procedures:
        why = "No release to check against." if cand.release is None else f"Release {cand.release} has no procedures for this agent."
        status = "incomplete" if incomplete else (base if cand.release is None else "excluded")
        store.checks.reset(ref, status, s.status_reason if incomplete else why)
        return RouteResult(session_id=ref.session_id, go=False, status=status, release_id=cand.release, reason=why)
    cfg = decide.DecisionConfig.from_env()
    try:
        with spend.scope(store.engine, ref.workspace_id, "route", ref.session_id), tracing.context(check_run_id=tracing.run_id(ref.session_id, ref.revision)):
            routing = decide.route(ai, cand.procedures, cand.variables, s.turns, cfg, decide.route_params(store.engine, ref.workspace_id, cand.procedures, cfg))
    except Exception as e:
        store.checks.fail(ref, f"route: {e}")
        raise
    decisions = routing.decisions
    to_check = [d.procedure_id for d in decisions if d.status == "applied"]
    if to_check:
        status, reason = "routed", None
    else:
        excluded = [d for d in decisions if d.excluded_reason]
        status, reason = "excluded", (excluded[0].excluded_reason if excluded else "No procedure applied.")
    if incomplete:
        status, reason = "incomplete", s.status_reason
    stored = store.checks.routed(ref, cand.procedures, decisions, status, reason, routing.model, VERSIONS["route"])
    if not stored:
        return RouteResult(session_id=ref.session_id, go=False, status="stale")
    return RouteResult(session_id=ref.session_id, go=bool(to_check), status=status, release_id=cand.release, to_check=to_check, reason=reason)


def check_procedure(store: Store, ref: CheckRef, ai: AI | None = None) -> CheckResult:
    ai = ai or store.ai_keys.ai(ref.workspace_id)
    s = _load(store, ref)
    if s is None:
        return CheckResult(session_id=ref.session_id, procedure_id=ref.procedure_id, result=None, stored=False)
    cand = candidates(store, s)
    p: Procedure | None = next((x for x in cand.procedures if x.id == ref.procedure_id), None)
    if p is None:
        return CheckResult(session_id=ref.session_id, procedure_id=ref.procedure_id, result=None, stored=False)
    try:
        with spend.scope(store.engine, ref.workspace_id, "check", ref.session_id), tracing.context(check_run_id=tracing.run_id(ref.session_id, ref.revision)):
            got = decide.check(ai, store.engine, ref.workspace_id, p.judged(), cand.variables, s.turns, s.tool_calls, decide.DecisionConfig.from_env())
    except Exception as e:
        store.checks.fail(ref, f"check {p.id}: {e}")
        raise
    checked = got.checked
    tools = {r.id: r.tool for r in p.rules if r.kind in ("step", "option") and r.tool and r.required}
    others = {r.id: r.tool for r in p.rules if r.kind == "option" and r.tool and not r.required}  # a wrong option shows by its call
    apply_tool_calls([r for r in checked.rules if r.kind == "step"], tools, s.tool_calls, s.turns, others)  # options are judged as steps
    rules = with_options(p, checked.rules)
    if p.order_matters:
        mark_out_of_order([r for r in rules if r.kind == "step"])
    agent_spoke = any(t.get("role") == "agent" and t.get("text") for t in s.turns)
    roll = rollup(rules, checked.goal_reached, agent_spoke)
    stored = store.checks.save(ref, p, rules, checked.goal_reached, checked.goal_reason, roll, got.model, got.prompt_version)
    return CheckResult(session_id=ref.session_id, procedure_id=p.id, result=roll.result, stored=stored)


def with_options(p: Procedure, judged: list[Judged]) -> list[Judged]:
    """The judged rules in the procedure's order, options marked as options and each step with OR options combined
    from them (`pipeline.rollup.combine_options`)."""
    by_id = {j.rule_id: j for j in judged}
    out = []
    for r in p.rules:
        if r.kind == "option":
            by_id[r.id].kind = "option"
            out.append(by_id[r.id])
        elif r.kind == "step" and p.has_options(r.id):
            out.append(combine_options(r.id, [by_id[o.id] for o in p.rules if o.of == r.id]))
        else:
            out.append(by_id[r.id])
    return out


def finish_session(store: Store, ref: SessionRef, turn_count: int | None = None) -> ProcessResult:
    s = _load(store, ref)
    if s is None:
        return ProcessResult(session_id=ref.session_id, status="failed", turn_count=0, skipped=True)
    done = store.checks.finish(ref, keep_incomplete=_incomplete(s))
    if done is None:
        return ProcessResult(session_id=ref.session_id, status=s.status, turn_count=len(s.turns), skipped=True)
    status, result = done
    return ProcessResult(session_id=ref.session_id, status=status, turn_count=turn_count if turn_count is not None else len(s.turns), result=result)


_ws_locks: dict[str, threading.Lock] = {}
_ws_locks_guard = threading.Lock()


def _ws_lock(workspace: str) -> threading.Lock:
    with _ws_locks_guard:
        return _ws_locks.setdefault(workspace, threading.Lock())


def assign_patterns(store: Store, ref: SessionRef, ai: AI | None = None, recluster: bool = True) -> Outcome | None:
    """Step 5, in this process: one workspace's pattern writes at a time (Hatchet runs them with concurrency 1 per
    workspace instead). Returns None if it failed (logged)."""
    try:
        with _ws_lock(ref.workspace_id):
            return store.patterns.assign_session(ref.workspace_id, ref.session_id, ai, recluster=recluster)
    except Exception:
        log.exception("assigning patterns failed for session %s", ref.session_id)
        return None
