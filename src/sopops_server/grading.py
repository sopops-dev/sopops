"""Deterministic grades from the effective judgments in the transaction."""
from collections import defaultdict
from statistics import fmean
from typing import TYPE_CHECKING

from sqlalchemy import text

from sqlmodel import Session, select

from .labels import latest_calls
from .orm import Finding, ProcedureCheck, RuleResult, SessionRecord
from .pipeline.procedures import _procedure, _release_export
from .sop import Invalid, Sop
from .pipeline.rollup import Judged, combine_options
from .schemas.grading import CapReason, Grade

if TYPE_CHECKING:
    from .store import Store


SCALE = ((100, "A+"), (93, "A"), (90, "A−"), (87, "B+"), (83, "B"), (80, "B−"),
         (77, "C+"), (73, "C"), (70, "C−"), (67, "D+"), (63, "D"), (60, "D−"), (0, "F"))


def scored(raw: float, reasons: list[CapReason], **parts) -> Grade:
    final = min(raw, 79) if reasons else raw
    return Grade(score=final, before_cap=raw, letter=next(letter for floor, letter in SCALE if final >= floor),
                 capped=final < raw, cap_reasons=reasons, **parts)


def procedure_grade(pc: ProcedureCheck, rules: list[RuleResult], statuses: dict[str, str]) -> Grade:
    if pc.missing_rules:
        return Grade(ungraded_reason="Missing judgments for " + ", ".join(pc.missing_rules))
    if pc.goal_reached is None:
        return Grade(ungraded_reason="Unknown goal outcome")
    reasons = []
    credit = []
    options = defaultdict(list)
    for r in sorted(rules, key=lambda r: r.option or 0):
        if r.option_of:
            options[r.option_of].append(r)
    for r in rules:
        if r.kind not in ("step", "never"):
            continue
        status = statuses.get(r.id, r.status)
        required = r.required
        evidence = r.evidence
        reviewed = r.id in statuses
        children = options[r.rule_id]
        if children and not reviewed:
            judged = [Judged(c.rule_id, "option", c.index, statuses.get(c.id, c.status), c.evidence, "", bool(c.required)) for c in children]
            combined = combine_options(r.rule_id, judged)
            if any(c.id in statuses for c in children):
                status, evidence = combined.status, combined.evidence
                if status == "done" and r.status == "out_of_order" and evidence == r.evidence:
                    status = "out_of_order"
                reviewed = any(c.id in statuses and statuses[c.id] == combined.status for c in children)
            if status == "skipped":
                missed = [c.required for c, j in zip(children, judged) if j.status == "skipped"]
                required = None if None in missed and not any(missed) else any(missed)
        if status in ("done", "out_of_order", "violated") and not any(e.get("quote") for e in evidence) and not reviewed:
            return Grade(ungraded_reason=f"Missing evidence for {r.rule_id}")
        reason = None
        if r.kind == "never":
            if status == "violated":
                reason = "Never rule violated"
            elif status != "ok":
                return Grade(ungraded_reason=f"Missing judgment for {r.rule_id}")
        elif status in ("done", "out_of_order"):
            if status == "out_of_order" and required is None and not pc.order_matters:
                return Grade(ungraded_reason=f"Unknown release sequence for {r.rule_id}")
            credit.append(0.75 if pc.order_matters and status == "out_of_order" else 1)
        elif status == "skipped":
            credit.append(0)
            if required is None:
                return Grade(ungraded_reason=f"Unknown required flag for {r.rule_id}")
            if required:
                reason = "Required step skipped"
        elif status not in ("not_reached", "not_applicable"):
            return Grade(ungraded_reason=f"Missing judgment for {r.rule_id}")
        if reason:
            reasons.append(CapReason(procedure_id=pc.procedure_id, rule_id=r.rule_id, reason=reason))
    if not credit:
        return Grade(ungraded_reason="No scorable steps")
    goal = 60 * pc.goal_reached
    return scored(goal + 40 * sum(credit) / len(credit), reasons, goal_points=goal, step_credit=sum(credit), steps=len(credit))


def call_grade(grades: list[tuple[str, Grade]]) -> Grade:
    if not grades:
        return Grade(ungraded_reason="No applicable procedures")
    for pid, grade in grades:
        if grade.score is None:
            return Grade(ungraded_reason=f"{pid}: {grade.ungraded_reason}", procedures=len(grades))
    reasons = [r for _, g in grades for r in g.cap_reasons]
    grade = scored(fmean(g.score for _, g in grades), reasons, procedures=len(grades), all_goals=all(g.goal_points == 60 for _, g in grades))
    grade.capped |= any(g.capped for _, g in grades)
    return grade


def recover_inputs(db: Session, sop: Sop, pc: ProcedureCheck, row: SessionRecord, rules: list[RuleResult]) -> None:
    release = pc.release_id or row.release_id
    try:
        exported = _release_export(sop, db, row.workspace_id, release) if release is not None else None
    except Invalid:
        exported = None
    definition = next((s for s in exported["export"].get("sops", []) if s["id"] == pc.procedure_id), None) if exported else None
    if definition is None:
        return
    procedure = _procedure(definition, exported["versions"], release)
    pc.order_matters = procedure.order_matters
    expected = {r.id: r for r in procedure.rules if r.kind != "warning"}
    for r in rules:
        if r.rule_id in expected:
            r.required = expected[r.rule_id].required
    pc.missing_rules = sorted(expected.keys() - {r.rule_id for r in rules}) or None


def refresh_grade(db: Session, sid: str, sop: Sop | None = None):
    row = db.exec(select(SessionRecord).where(SessionRecord.id == sid).with_for_update()).one()
    checks = db.exec(select(ProcedureCheck).where(ProcedureCheck.session_id == sid, ProcedureCheck.revision == row.payload_hash)).all()
    rules = defaultdict(list)
    suppressed = set(db.exec(select(Finding.rule_result_id).where(Finding.session_id == sid, Finding.suppressed.is_(True))))
    calls = latest_calls(db, [sid])
    statuses = {}
    for rule in db.exec(select(RuleResult).where(RuleResult.session_id == sid)):
        rules[rule.procedure_id].append(rule)
        review = calls.get((sid, rule.procedure_id, rule.rule_id))
        if review and review.status:
            statuses[rule.id] = review.status
        elif rule.id in suppressed:
            statuses[rule.id] = "ok" if rule.kind == "never" else "done"
    grades = []
    for pc in checks:
        if pc.applicable and pc.excluded_reason is None:
            if pc.checked_result is None:
                grades.append((pc.procedure_id, Grade(ungraded_reason="Procedure check incomplete")))
                continue
            if any(r.required is None and r.kind != "warning" for r in rules[pc.procedure_id]):
                recover_inputs(db, sop or Sop(), pc, row, rules[pc.procedure_id])
            grade = procedure_grade(pc, rules[pc.procedure_id], statuses)
            breach = {r.rule_id for r in grade.cap_reasons}
            for r in rules[pc.procedure_id]:
                r.grade_breach = r.rule_id in breach
            pc.grade = grade.model_dump()
            grades.append((pc.procedure_id, grade))
    if row.status in ("excluded", "failed"):
        row.grade = Grade(ungraded_reason=row.status_reason or row.status).model_dump()
    elif row.status in ("checked", "incomplete") and row.processed_at:
        row.grade = call_grade(grades).model_dump()
    else:
        row.grade = None


def backfill_batch(store: "Store", size: int) -> int:
    """Claim newest pending rows under the same session lock used by processing."""
    S = SessionRecord
    with Session(store.engine) as db, db.begin():
        if store.engine.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        pending = select(S).where(S.grade["version"].as_integer().is_(None), S.processed_at.is_not(None),
                                  S.status.in_(("checked", "incomplete", "excluded", "failed")))
        rows = db.exec(pending.order_by(S.started_at.desc(), S.id.desc()).limit(size).with_for_update(skip_locked=True)).all()
        for row in rows:
            refresh_grade(db, row.id, store.sop)
        return len(rows)
