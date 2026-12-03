"""Review correction groups within the procedure where their evidence occurred."""

from collections import Counter
import hashlib
import json
import logging
import os
import time
import uuid
from collections import defaultdict

from sqlalchemy import case, update
from sqlmodel import Session, func, select

from . import lineage
from .auth import actor
from .errors import Conflict
from .orm import CardFix, CardMember, Finding, Pattern, ProcedureCheck, SessionRecord, Theme, Verdict, Workspace
from .patterns import hidden, ttl_cutoff, window_days
from .review_cards import MAIN_MIN, QUIET_CALLS
from .verdicts import _now, _utc, effective, refresh_findings

log = logging.getLogger(__name__)


def digest(parts):
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def versions(patterns, memberships, verdicts):
    return {
        p.id: digest([memberships[p.id].fingerprint, p.clustered_at, verdicts[p.id][0].id if p.id in verdicts else None])
        for p in patterns
    }


def evidence(db, ws):
    seen = SessionRecord.started_at
    q = (
        select(
            Finding.pattern_id.label("pid"),
            SessionRecord.id.label("sid"),
            seen.label("seen"),
            Finding.suppressed.label("suppressed"),
        )
        .join(SessionRecord, SessionRecord.id == Finding.session_id)
        .where(Finding.workspace_id == ws, SessionRecord.workspace_id == ws, Finding.pattern_id.is_not(None))
    )
    cutoff = ttl_cutoff(window_days(db, ws))
    return (q.where(seen >= cutoff) if cutoff else q).subquery()


def page(store, ws, *, tab="review", procedure=None, theme=None, verdict=None, offset=0, limit=10, summary=False):
    start = time.monotonic()
    with Session(store.engine) as db:
        result = _page(db, store, ws, tab, procedure, theme, verdict, offset, limit, summary)
    log.info(
        "SOP review workspace=%s summary=%s pending=%d elapsed_ms=%d",
        ws,
        summary,
        result["pending"],
        (time.monotonic() - start) * 1000,
    )
    return result


def _page(db, store, ws, tab, procedure, theme, verdict, offset, limit, summary):
    pats = db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.status == "active")).all()
    gone = hidden(pats)
    pats = [p for p in pats if p.kind == "sub" and p.id not in gone]
    members = {m.pattern_id: m for m in db.exec(select(CardMember).join(Pattern).where(Pattern.workspace_id == ws))}
    pending = sum(p.id not in members and p.session_count > 0 for p in pats)
    pats = [p for p in pats if p.id in members]
    vs = effective(db, ws, pats)
    ver = versions(pats, members, vs)
    theme_names = (
        dict(db.exec(select(Theme.id, Theme.name).where(Theme.workspace_id == ws)).all()) if not summary or theme else {}
    )
    names = (
        dict(
            db.exec(
                select(ProcedureCheck.procedure_id, func.max(ProcedureCheck.procedure_name))
                .where(ProcedureCheck.workspace_id == ws)
                .group_by(ProcedureCheck.procedure_id)
            ).all()
        )
        if not summary
        else {}
    )
    ev = evidence(db, ws)
    # Only unsuppressed sessions count towards attention. Keep reviewed sources available in All.
    visible = ev.c.suppressed.is_(False)
    last = dict(db.exec(select(ev.c.pid, func.max(case((visible, ev.c.seen)))).group_by(ev.c.pid)).all())
    ranked = (
        select(
            ProcedureCheck.procedure_id.label("proc"),
            SessionRecord.started_at.label("seen"),
            func.row_number()
            .over(partition_by=ProcedureCheck.procedure_id, order_by=SessionRecord.started_at.desc())
            .label("n"),
        )
        .join(SessionRecord, SessionRecord.id == ProcedureCheck.session_id)
        .where(
            ProcedureCheck.workspace_id == ws,
            ProcedureCheck.applicable.is_(True),
            ProcedureCheck.result.in_(("followed", "partial", "deviated")),
        )
        .subquery()
    )
    tenth = {p: _utc(t) for p, t in db.exec(select(ranked.c.proc, ranked.c.seen).where(ranked.c.n == QUIET_CALLS))}
    fixes = {}
    for f in db.exec(
        select(CardFix)
        .join(CardMember, CardMember.card_id == CardFix.card_id)
        .join(Pattern, Pattern.id == CardMember.pattern_id)
        .where(Pattern.workspace_id == ws)
        .distinct()
        .order_by(CardFix.at)
    ):
        for source in f.sources:
            fixes[f.card_id, source["id"]] = f
    scope = defaultdict(dict)
    candidates = defaultdict(list)
    states = {}
    for p in pats:
        cid = members[p.id].card_id
        key = (p.procedure_id, cid)
        scope[key][p.id] = ver[p.id]
        if p.id not in last or procedure and procedure != p.procedure_id or theme and theme != theme_names.get(p.theme_id):
            continue
        v = vs.get(p.id)
        if verdict not in (None, "any") and not (verdict == "none" and not v or v and verdict in ("has", v[0].verdict)):
            continue
        state = store.verdicts.state(db, ws, p, v)["review_state"]
        fix = fixes.get((cid, p.id))
        if fix and (not v or _utc(v[0].created_at) <= _utc(fix.at)):
            state = "regressed" if last[p.id] and _utc(last[p.id]) > _utc(fix.observed_through) else "fixed"
        states[p.id] = state
        candidates[key].append(p)
    # Thresholds use the union of calls on the unresolved sources in this SOP and group.
    unresolved = [pid for pid, s in states.items() if s in ("regressed", "needs_review")]

    def aggregates(ids, by_sop=False):
        cols = [Pattern.procedure_id] if by_sop else [Pattern.procedure_id, CardMember.card_id]
        query = (
            select(*cols, func.count(func.distinct(ev.c.sid)), func.max(ev.c.seen))
            .select_from(ev)
            .join(Pattern, Pattern.id == ev.c.pid)
            .join(CardMember, CardMember.pattern_id == ev.c.pid)
            .where(visible, ev.c.pid.in_(ids))
            .group_by(*cols)
        )
        return {tuple(r[:-2]): (r[-2], _utc(r[-1])) for r in db.exec(query)} if ids else {}

    hits = aggregates(unresolved)
    buckets = {t: defaultdict(list) for t in ("review", "all", "open", "fixing", "fixed")}
    recurrent = set()
    for key, sources in candidates.items():
        n, seen = hits.get(key, (0, None))
        quiet = seen and tenth.get(key[0]) and tenth[key[0]] > seen
        for p in sources:
            state = states[p.id]
            buckets["all"][key].append(p)
            if state in ("regressed", "needs_review"):
                if seen and not quiet and (n >= MAIN_MIN or state == "regressed"):
                    buckets["review"][key].append(p)
                    if state == "regressed":
                        recurrent.add(key)
            elif state in ("open", "fixing", "fixed"):
                buckets[state][key].append(p)
    counts = {t: len({proc for proc, _ in bucket}) for t, bucket in buckets.items()}
    base = dict(
        enabled=os.getenv("SOPOPS_SOP_FIRST", "1").lower() not in ("0", "false", "off"), counts=counts, pending=pending
    )
    if summary:
        return base
    groups = buckets[tab]
    ids = [p.id for sources in groups.values() for p in sources]
    totals = aggregates(ids, True)
    procs = {proc for proc, _ in groups}
    reopened = {proc for proc, _ in recurrent}
    ordered = sorted(procs, key=lambda p: (p not in reopened, -totals.get((p,), (0, None))[0], p))
    items = []
    proc_names = {p.procedure_id: names.get(p.procedure_id) or p.procedure_id for p in pats}
    duplicate_names = {name for name, n in Counter(proc_names.values()).items() if n > 1}
    for proc in ordered[offset : offset + limit]:
        selected = {k: v for k, v in groups.items() if k[0] == proc}
        ids = [p.id for v in selected.values() for p in v]
        stats = aggregates(ids)
        behaviors = []
        for key, sources in selected.items():
            sources.sort(key=lambda p: (-p.session_count, p.id))
            rep = sources[0]
            n, seen = stats.get(key, (0, None))
            r = lineage.latest(db, ws, proc, rep.rule_id)
            sample = db.exec(
                select(ev.c.sid)
                .where(visible, ev.c.pid.in_([p.id for p in sources]))
                .order_by(ev.c.seen.desc(), ev.c.sid)
                .limit(1)
            ).first()
            state = "regressed" if key in recurrent else states[rep.id]
            if state == "needs_review" and key not in buckets["review"]:
                state = "quiet" if seen and tenth.get(proc) and tenth[proc] > seen else "low_volume"
            behaviors.append(
                dict(
                    id=key[1],
                    name=rep.name,
                    description=rep.description,
                    state=state,
                    calls=n,
                    last_seen=seen,
                    example=sample,
                    rule_text=r[2] if r else None,
                    scope_version=digest(sorted(scope[key].items())),
                    sources=[dict(id=p.id, name=p.name, rule=p.rule_id, version=ver[p.id]) for p in sources],
                )
            )
        n, seen = totals.get((proc,), (0, None))
        behaviors.sort(key=lambda b: (b["state"] != "regressed", -b["calls"], b["id"]))
        name = proc_names[proc]
        items.append(
            dict(
                procedure=proc,
                name=name if name not in duplicate_names else f"{name} · {proc}",
                calls=n,
                last_seen=seen,
                behaviors=behaviors,
            )
        )
    return dict(
        **base,
        items=items,
        total=len(ordered),
        next=offset + limit if offset + limit < len(ordered) else None,
        procedures=proc_names,
        themes=sorted(set(theme_names.values())),
    )


def save(store, ws, procedure, card, req):
    with Session(store.engine) as db, db.begin():
        db.execute(update(Workspace).where(Workspace.workspace == ws).values(workspace=ws))
        ids = sorted(req.versions)
        # One deterministic receipt per source. A replay remains safe after subsequent review.
        keys = {
            pid: str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([ws, procedure, card, req.request_id, pid]))) for pid in ids
        }
        existing = db.exec(select(Verdict).where(Verdict.id.in_(keys.values()))).all()
        if existing:
            if len(existing) == len(ids) and all(
                v.verdict == req.verdict and v.note == (req.note or None) for v in existing
            ):
                return
            raise Conflict("This decision has already been submitted. Refresh the queue.")
        pats = db.exec(
            select(Pattern)
            .where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure, Pattern.status == "active")
            .with_for_update()
        ).all()
        gone = hidden(pats)
        members = {
            m.pattern_id: m
            for m in db.exec(
                select(CardMember)
                .join(Pattern)
                .where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure, CardMember.card_id == card)
            )
        }
        pats = [p for p in pats if p.id in members and p.id not in gone]
        ver = versions(pats, members, effective(db, ws, pats))
        if digest(sorted(ver.items())) != req.scope_version or any(ver.get(pid) != req.versions[pid] for pid in ids):
            raise Conflict("The sources or their verdicts changed. Refresh and review the updated group.")
        reviewer = actor.get()
        stamp = _now()
        for pid in ids:
            db.add(
                Verdict(
                    id=keys[pid],
                    workspace_id=ws,
                    pattern_id=pid,
                    verdict=req.verdict,
                    note=req.note or None,
                    reviewer=reviewer.name if reviewer else req.reviewer,
                    created_at=stamp,
                )
            )
        db.flush()
        refresh_findings(db, ws, rules={(procedure, p.rule_id) for p in pats if p.id in keys}, sop=store.sop)
