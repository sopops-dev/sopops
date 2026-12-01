"""Workspace-wide corrections. Rule clustering owns the evidence. Cards own the review history."""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from dspy.utils.exceptions import AdapterParseError
from sqlalchemy import case, update
from sqlmodel import Session, func, select

from . import lineage
from .ai import spend
from .ai.lm import AIError
from .ai.signatures import CorrectionGroup, GroupCorrections, VerifyCorrections, VERSIONS
from .auth import actor
from .errors import Conflict, NotFound
from .orm import CardFix, CardMember, Finding, Pattern, ProcedureCheck, ReviewCard, SessionRecord, Suggestion, Workspace

log = logging.getLogger(__name__)
MAIN_MIN = 5
QUIET_CALLS = 10
BATCH_SIZE = 12


def _id():
    return str(uuid.uuid4())


def _utc(t):
    return t.replace(tzinfo=timezone.utc) if t and t.tzinfo is None else t


def _catalog(db, ws):
    return {c.id: {"correction": c.title, "conditions": c.conditions, "anchor": c.anchor}
            for c in db.exec(select(ReviewCard).where(ReviewCard.workspace_id == ws).order_by(ReviewCard.id))}


def _inputs(db, ws, rule, keys=None):
    from .patterns import hidden
    q = select(Pattern).where(Pattern.workspace_id == ws)
    if rule:
        q = q.where(Pattern.procedure_id == rule[0], Pattern.rule_id == rule[1])
    if keys:
        parents = select(Pattern.parent_id).where(Pattern.workspace_id == ws, Pattern.id.in_(keys))
        q = q.where(Pattern.id.in_(keys) | Pattern.id.in_(parents))
    pats = db.exec(q.order_by(Pattern.id)).all()
    ignored = hidden(pats)
    members = dict(db.exec(select(CardMember.pattern_id, CardMember.fingerprint).join(Pattern)
                           .where(Pattern.workspace_id == ws)).all())
    pending, wordings = {}, {}
    for p in pats:
        if p.kind != "sub" or p.status != "active" or p.id in ignored or p.session_count == 0:
            continue
        key = (p.procedure_id, p.rule_id)
        if key not in wordings:
            latest = lineage.latest(db, ws, *key)
            wordings[key] = latest[2] if latest else ""
        evidence = {"pattern": p.name, "description": p.description or "", "procedure": p.procedure_id, "rule": wordings[key]}
        fingerprint = hashlib.sha256(json.dumps([VERSIONS["corrections"], evidence], sort_keys=True).encode()).hexdigest()
        if members.get(p.id) != fingerprint:
            pending[p.id] = (fingerprint, evidence)
    return pending


def propose(ai, cards, evidence):
    """Model-facing aliases are local to this batch. Only known, validated ids reach storage."""
    pattern_ids = {f"p{i}": pid for i, pid in enumerate(evidence)}
    card_ids = {f"c{i}": cid for i, cid in enumerate(cards)}
    patterns = {key: evidence[pid] for key, pid in pattern_ids.items()}
    options = {key: {"correction": cards[cid]["correction"], "conditions": cards[cid]["conditions"],
                     "anchor": cards[cid]["anchor"]["description"] or cards[cid]["anchor"]["pattern"]}
               for key, cid in card_ids.items()}
    try:
        groups = ai.predict("reasoning", GroupCorrections, cards=options, patterns=patterns).groups
    except AIError as exc:
        if not isinstance(exc.__cause__, AdapterParseError):
            raise
        groups = []  # A truncated response cannot establish a match.
    counts = Counter(k for g in groups for k in g.patterns)
    # Keep only unambiguous proposals. A malformed or omitted assignment becomes a separate card.
    groups = [g for g in groups if g.patterns and all(k in patterns and counts[k] == 1 for k in g.patterns)
              and (g.existing_card in card_ids or (g.existing_card is None and g.correction.strip() and g.conditions.strip()))]
    unassigned = set(patterns) - {k for g in groups for k in g.patterns}
    anchors, matches = {}, {}
    for i, g in enumerate(groups):
        key = f"a{i}"
        if g.existing_card:
            anchors[key] = cards[card_ids[g.existing_card]]["anchor"]
            candidates = g.patterns
        else:
            anchors[key] = patterns[g.patterns[0]]
            candidates = g.patterns[1:]
        matches.update({pid: {**patterns[pid], "anchor": key} for pid in candidates})
    try:
        separate = set(ai.predict("reasoning", VerifyCorrections, anchors=anchors, candidates=matches).separate) if matches else set()
    except AIError as exc:
        if not isinstance(exc.__cause__, AdapterParseError):
            raise
        separate = set(matches)
    if not separate.issubset(matches):
        separate = set(matches)  # An invalid verification cannot authorize any merge.
    accepted = []
    for g in groups:
        kept = [pattern_ids[k] for k in g.patterns if k not in separate]
        if not kept:
            continue
        title, conditions = g.correction, g.conditions
        if g.existing_card is None and len(kept) < len(g.patterns):
            # The proposed wording may cover the rejected behavior. Anchor the surviving card to its first source.
            anchor = evidence[kept[0]]
            title, conditions = anchor["pattern"], anchor["description"] or anchor["rule"] or anchor["pattern"]
        accepted.append(CorrectionGroup(patterns=kept, existing_card=card_ids.get(g.existing_card),
                                        correction=title, conditions=conditions))
    for k in sorted(separate | unassigned):
        p = patterns[k]
        accepted.append(CorrectionGroup(patterns=[pattern_ids[k]], existing_card=None,
                                        correction=p["pattern"], conditions=p["description"] or p["rule"] or p["pattern"]))
    return accepted


def reconcile(engine, ws, ai, rule=None):
    """Group new or changed modes. Keep model calls outside the transaction; retry stale batches on the next pass."""
    if not ai.model("reasoning"):
        return
    with Session(engine) as db:
        pending = _inputs(db, ws, rule)
    ids = list(pending)
    for start in range(0, len(ids), BATCH_SIZE):
        keys = ids[start:start + BATCH_SIZE]
        with Session(engine) as db:
            cards = _catalog(db, ws)
        with spend.scope(engine, ws, "cluster"):
            groups = propose(ai, cards, {k: pending[k][1] for k in keys})
        with Session(engine) as db, db.begin():
            # Serialize the short commit on both PostgreSQL and SQLite, including the first card in a workspace.
            db.execute(update(Workspace).where(Workspace.workspace == ws).values(workspace=ws))
            current = _inputs(db, ws, rule, keys)
            if cards != _catalog(db, ws) or any(current.get(k) != pending[k] for k in keys):
                return
            for group in groups:
                card_id = group.existing_card
                if card_id is None:
                    card_id = _id()
                    db.add(ReviewCard(id=card_id, workspace_id=ws, anchor=pending[group.patterns[0]][1],
                                      title=group.correction.strip()[:256], conditions=group.conditions.strip()))
                    db.flush()
                for k in group.patterns:
                    db.merge(CardMember(pattern_id=k, card_id=card_id, fingerprint=pending[k][0]))


def try_reconcile(engine, ws, ai, rule=None):
    try:
        reconcile(engine, ws, ai, rule)
    except Exception:
        log.exception("Correction grouping failed for %s; the daily pass will retry pending patterns", ws)


def record_fix(engine, ws, card_id, req):
    with Session(engine) as db, db.begin():
        db.execute(update(Workspace).where(Workspace.workspace == ws).values(workspace=ws))
        card = db.get(ReviewCard, card_id)
        if card is None or card.workspace_id != ws:
            raise NotFound("Unknown review card")
        latest = db.exec(select(CardFix).where(CardFix.card_id == card.id).order_by(CardFix.at.desc())).first()
        if (latest.id if latest else None) != req.previous_fix:
            if latest and latest.id == req.id and latest.note == req.note.strip():
                return
            raise Conflict("This card has been reviewed since it was opened. Refresh to see the fix.")
        if db.get(CardFix, req.id):
            raise Conflict("This fix has already been recorded.")
        from .patterns import hidden
        pats = db.exec(select(Pattern).where(Pattern.workspace_id == ws)).all()
        excluded = hidden(pats)
        member_ids = set(db.exec(select(CardMember.pattern_id).where(CardMember.card_id == card.id))) - excluded
        if not member_ids or member_ids != set(req.pattern_ids):
            raise Conflict("The sources on this card changed. Refresh and review its scope.")
        sources = [dict(id=p.id, procedure=p.procedure_id, rule=p.rule_id) for p in pats if p.id in member_ids]
        now = datetime.now(timezone.utc)
        seen = db.exec(select(func.max(SessionRecord.started_at)).select_from(Finding)
                       .join(SessionRecord, SessionRecord.id == Finding.session_id)
                       .where(Finding.workspace_id == ws, Finding.pattern_id.in_(member_ids), Finding.suppressed.is_(False))).one()
        reviewer = actor.get()
        db.add(CardFix(id=req.id, card_id=card.id, note=req.note.strip(), at=now, sources=sources,
                       reviewer=reviewer.name if reviewer else None, observed_through=max(now, _utc(seen) or now)))


def queue(engine, ws):
    from .patterns import hidden, ttl_cutoff
    with Session(engine) as db:
        catalog = _catalog(db, ws)
        pats = db.exec(select(Pattern).where(Pattern.workspace_id == ws)).all()
        gone = hidden(pats)
        membership = dict(db.exec(select(CardMember.pattern_id, CardMember.card_id).join(Pattern).where(Pattern.workspace_id == ws)).all())
        sources = defaultdict(list)
        for p in pats:
            if p.id in membership and p.id not in gone:
                sources[membership[p.id]].append(p)
        pending = sum(p.kind == "sub" and p.status == "active" and p.session_count > 0
                      and p.id not in gone and p.id not in membership for p in pats)
        fixes = defaultdict(list)
        for fix in db.exec(select(CardFix).join(ReviewCard).where(ReviewCard.workspace_id == ws).order_by(CardFix.at.desc())):
            fixes[fix.card_id].append(fix)
        # A session may occur under several rules on the same card. Count the union inside the database.
        seen = SessionRecord.started_at
        recent = SessionRecord.id
        cutoff = ttl_cutoff()
        if cutoff:
            recent = case((seen >= cutoff, SessionRecord.id))
        counts = {cid: (n, lifetime, _utc(last)) for cid, n, lifetime, last in db.exec(
            select(CardMember.card_id, func.count(func.distinct(recent)), func.count(func.distinct(SessionRecord.id)), func.max(seen))
            .select_from(Finding).join(CardMember, CardMember.pattern_id == Finding.pattern_id)
            .join(SessionRecord, SessionRecord.id == Finding.session_id)
            .join(Pattern, Pattern.id == Finding.pattern_id)
            .where(Finding.workspace_id == ws, SessionRecord.workspace_id == ws, Pattern.workspace_id == ws,
                   Finding.suppressed.is_(False), Finding.pattern_id.not_in(gone))
            .group_by(CardMember.card_id))}
        # The tenth latest measurable call in each source flow gives an exposure threshold shared by its cards.
        rank = func.row_number().over(partition_by=ProcedureCheck.procedure_id, order_by=seen.desc())
        ranked = (select(ProcedureCheck.procedure_id, seen.label("started"), rank.label("rank"))
                  .join(SessionRecord, SessionRecord.id == ProcedureCheck.session_id)
                  .where(ProcedureCheck.workspace_id == ws, ProcedureCheck.applicable.is_(True), ProcedureCheck.result.in_(("followed", "partial", "deviated"))).subquery())
        tenth = {pid: _utc(t) for pid, t in db.exec(select(ranked.c.procedure_id, ranked.c.started).where(ranked.c.rank == QUIET_CALLS))}
        suggestions = defaultdict(list)
        for pid, sid, status in db.exec(select(Suggestion.pattern_id, Suggestion.id, Suggestion.status)
                                        .where(Suggestion.workspace_id == ws).order_by(Suggestion.created_at.desc())):
            suggestions[pid].append({"id": sid, "status": status})
        items = []
        for cid, card in catalog.items():
            members = sources[cid]
            history = fixes[cid]
            if not members and not history:
                continue
            n, lifetime, last = counts.get(cid, (0, 0, None))
            if not lifetime and not history:
                continue
            reviewed = _utc(history[0].observed_through) if history else None
            if reviewed and (last is None or last <= reviewed):
                state = "addressed"
            elif (last and members and all(tenth.get(p.procedure_id) and tenth[p.procedure_id] > last for p in members)):
                state = "quiet"
            elif reviewed:
                state = "reopened"
            else:
                state = "review" if lifetime >= MAIN_MIN else "low_volume"
            items.append(dict(id=cid, correction=card["correction"], conditions=card["conditions"], state=state, sessions=n, last_seen=last, fixes=history,
                              patterns=[dict(id=p.id, name=p.name, procedure=p.procedure_id, rule=p.rule_id, status=p.status, suggestions=suggestions[p.id])
                                        for p in sorted(members, key=lambda p: (p.procedure_id, p.name, p.id))]))
        items.sort(key=lambda c: (c["state"] != "reopened", -c["sessions"], c["correction"], c["id"]))
        return {"items": items, "pending": pending}
