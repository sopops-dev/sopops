"""Patterns and themes: findings grouped so a person sees what keeps going wrong, not one session at a time.

- Every rule with findings has one **rule pattern** (`kind = rule`), named once when it's made by the reasoning model
  (`sopops_server.ai.programs.NamePattern`: what the agent did wrong, "Didn't read the order back"), or from the rule's text
  without one (`rule_phrase`). A pattern named without a model is named again by the next recluster (`name`).
- The inline pass starts at `SPLIT_AT` findings. The daily and on-demand passes can discover issues on smaller rules.
  A new **sub-pattern** needs the same evidenced mistake in at least two sessions. Ungrouped findings are internal.
- New findings on a split rule are **assigned** to one of its sub-patterns, or to `other`, by a decision (`sopops_server.ai.decide`).
- A rule is **reclustered** when `RECLUSTER_NEW` findings arrived since its last clustering, or when `other` holds
  more than `OTHER_SHARE` of its findings (and at least `OTHER_MIN_NEW` arrived since), plus by the daily cron
  (`recluster_due`) and on demand (`sopops recluster`, `POST .../patterns/recluster`).
- Reclustering keeps ids and names stable: the model can identify an existing mode directly. For a new proposal, a matching
  existing pattern with the same title and sampled membership Jaccard of at least `MATCH_JACCARD` also keeps its id, so
  verdicts on it keep applying. Old sub-patterns that match nothing are retired, not deleted; a retired one's verdict
  carries over to the cluster that took most of its findings (at least `MATCH_JACCARD`), unless that has its own. A
  sub-pattern's `clustered_at` is when a recluster last changed its members materially (made it, or matched it below
  `MATERIAL_JACCARD`): a verdict older than that needs review again.
- After every assignment and recluster, `sopops_server.verdicts` brings the rules' suppressed findings in line with the
  verdicts (findings moved between patterns can change).
- **Themes** group a procedure's rule patterns by the phase of the session where they happen; a model names and
  orders them, reusing existing theme names where they still fit (by key, else by member overlap).

- Findings have a **TTL** (`FINDING_TTL`, 30 days; `SOPOPS_FINDING_TTL_DAYS`, 0 for none): a finding on a session that
  started longer ago than that is left out of patterns. It isn't assigned (no model call), clustering doesn't see it,
  and counts leave it out. The daily pass refreshes counts so findings age out; the patterns API counts no further back.

- A pattern can be **ignored** (`ignore`, `restore`): it's left off the patterns page, the review queue and Insights
  callouts (an ignored rule pattern takes its failure modes with it), and listed under `ignored`. Clustering goes on as
  before, so a restored pattern is up to date; a retired failure mode's ignore carries over like its verdict.

A finding's `pattern_id` is its most specific pattern: its sub-pattern once the rule is split, else the rule pattern.
Each function takes an `AI` (tests pass a fake) and is plain, so it runs inline and as a Hatchet task.
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlmodel import Session, func, select

from . import lineage, review_cards
from .ai import decide, spend
from .ai import lm as ai_lm
from .ai.programs import NamePattern, rule_phrase
from .ai.signatures import (
    VERSIONS,
    ClusterFindings,
    FailureMode,
    FindingIn,
    GroupThemes,
    PatternIn,
    ThemeGroup,
    ThemeIn,
)
from .orm import Finding, Pattern, ProcedureCheck, RuleResult, SessionRecord, Suggestion, Theme, Verdict, Workspace
from .auth import actor
from .errors import NotFound
from .labels import latest_calls
from .pipeline.rollup import first_turn
from .verdicts import carry_over, procedure_step_turns, refresh_findings

if TYPE_CHECKING:
    from .ai.lm import AI
    from .store import Store

log = logging.getLogger("sopops.patterns")

SPLIT_AT = 8  # findings that trigger the first inline clustering pass
MIN_PATTERN_SESSIONS = 2
MAX_MODES = 5
RECLUSTER_NEW = 25  # findings since the last clustering
OTHER_SHARE = 0.25
OTHER_MIN_NEW = 5  # the "other" trigger needs at least this many new findings since the last clustering
MATCH_JACCARD = 0.3
MATERIAL_JACCARD = 0.5  # a matched failure mode sharing less than this with its old members changed materially
CLUSTER_SAMPLE = 150  # recent findings mixed with a sample of each older assignment
ASSIGN_BATCH = 25
MAX_THEMES = 6
FINDING_TTL = timedelta(days=int(os.environ.get("SOPOPS_FINDING_TTL_DAYS", "30") or 0))  # 0: findings never age out

KIND_LABEL = {"step": "Step", "option": "Step", "never": "Never", "warning": "Warning sign"}  # an OR option is part of its step
INDEX_NAME = re.compile(r"^(Step \d+ missed|Never rule \d+ broken|Warning sign \d+ not acted on|Rule \d+)$")  # before names came from the rule


def _now() -> datetime:
    return datetime.now(timezone.utc)


def ttl_cutoff(days: int | None = None) -> datetime | None:
    """Sessions that started before this are too old for patterns (None: no TTL)."""
    window = FINDING_TTL if days is None else timedelta(days=days)
    return _now() - window if window else None


def window_days(db, ws):
    return db.exec(select(Workspace.pattern_window_days).where(Workspace.workspace == ws)).first()


def _fresh(q, db, ws=None):
    if ws is not None:
        cut = ttl_cutoff(window_days(db, ws))
        return q if cut is None else q.where(SessionRecord.started_at >= cut)
    overrides = dict(db.exec(select(Workspace.workspace, Workspace.pattern_window_days)
                             .where(Workspace.pattern_window_days.is_not(None))).all())
    cut = ttl_cutoff()
    eligible = SessionRecord.workspace_id.not_in(overrides)
    if cut is not None:
        eligible &= SessionRecord.started_at >= cut
    for key, days in overrides.items():
        eligible |= (SessionRecord.workspace_id == key) & (SessionRecord.started_at >= ttl_cutoff(days))
    return q.where(eligible)


def _id() -> str:
    return str(uuid.uuid4())


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 0.0


# --- the facts a model sees about a finding ------------------------------------------------------------------


@dataclass
class FindingView:
    id: str
    session_id: str
    procedure_id: str
    rule_id: str
    kind: str
    index: int
    rule_text: str
    status: str
    reason: str
    quotes: list[str]
    turns: list[str]
    sequence: list[str]

    def model_input(self, key: str) -> FindingIn:
        return FindingIn(key=key, rule=self.rule_text, status=self.status, reason=self.reason,
                         quotes=[q[:300] for q in self.quotes[:3]], turns=self.turns, sequence=self.sequence)

    def has_evidence(self) -> bool:
        return bool(self.turns or self.quotes) and (self.status != "out_of_order" or bool(self.sequence))


def _finding_context(r: RuleResult, turns: list[dict[str, Any]], steps: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    evidence = r.evidence or []
    anchors = [e["turn"] for e in evidence if isinstance(e.get("turn"), int) and 0 <= e["turn"] < len(turns)][:3]
    sequence = []
    if r.status == "out_of_order":
        turn = first_turn([e for e in evidence if not e.get("approximate")])
        if turn is not None and 0 <= turn < len(turns):
            for step in sorted(steps, key=lambda step: abs(step["index"] - r.index)):
                at = step["turn"]
                if (step["status"] in ("done", "out_of_order") and at is not None and 0 <= at < len(turns)
                        and (step["index"] - r.index) * (at - turn) < 0):
                    sequence.append(f"Step {step['index']} at turn {at}: {step['text']}")
                    anchors.append(at)
                    if len(sequence) == 2:
                        break
            if sequence:
                sequence.insert(0, f"Flagged step {r.index} at turn {turn}: {r.rule_text}")
    if not anchors:
        anchors = [0, len(turns) - 1]
    nearby = list(range(len(turns))) if len(turns) <= 8 else list(dict.fromkeys(
        i for offset in (0, -1, 1) for at in anchors if 0 <= (i := at + offset) < len(turns)
    ))[:8]
    excerpts = []
    for i in sorted(nearby):
        text = turns[i].get("text") or ""
        if text:
            excerpt = text if len(text) <= 240 else text[:240] + "…"
            excerpts.append(f"[{i}] {turns[i].get('role', '')}: {excerpt}")
    return excerpts, sequence


def _views(db: Session, findings: list[Finding]) -> list[FindingView]:
    if not findings:
        return []
    rr = {r.id: r for r in db.exec(select(RuleResult).where(RuleResult.id.in_([f.rule_result_id for f in findings])))}
    sessions = {f.session_id for f in findings}
    turns = dict(db.exec(select(SessionRecord.id, SessionRecord.turns).where(SessionRecord.id.in_(sessions))).all())
    calls = latest_calls(db, sessions)
    steps = procedure_step_turns(db, {(r.session_id, r.procedure_id) for r in rr.values() if r.status == "out_of_order"}, verified_only=True)
    out = []
    for f in findings:
        r = rr.get(f.rule_result_id)
        if r is None:
            continue
        quotes = [str(e["quote"]) for e in (r.evidence or []) if e.get("quote") and not e.get("approximate")]
        excerpts, sequence = _finding_context(r, turns.get(f.session_id, []), steps.get((f.session_id, r.procedure_id), []))
        call = calls.get((f.session_id, f.procedure_id, f.rule_id))
        if call and not call.correct:
            quotes, excerpts, sequence = [], [], []  # A corrected false positive cannot support an issue.
        out.append(FindingView(f.id, f.session_id, f.procedure_id, f.rule_id, r.kind, r.index, r.rule_text,
                               r.status, r.reason or "", quotes, excerpts, sequence))
    return out


@dataclass
class Cluster:
    name: str
    description: str
    members: set[str]
    existing_id: str | None


def clusters_of(modes: list[FailureMode], keys: dict[str, FindingView], existing: dict[str, Pattern]) -> list[Cluster]:
    """Resolve known modes first. Omitted findings and unsubstantiated new modes stay ungrouped."""
    seen: set[str] = set()
    by_id: dict[str, Cluster] = {}
    out = []
    for m in sorted(modes, key=lambda mode: mode.existing_mode is None):
        prior = existing.get(m.existing_mode) if m.existing_mode else None
        if m.existing_mode and prior is None:
            continue
        valid = [keys[k] for k in dict.fromkeys(m.findings) if k in keys and k not in seen and keys[k].has_evidence()]
        if not valid:
            continue
        name = m.name.strip()[:200]
        if prior is None and (len({v.session_id for v in valid}) < MIN_PATTERN_SESSIONS
                              or name.casefold() in ("", "other", "miscellaneous", "unknown", "ungrouped", "uncategorized")
                              or not m.description.strip()):
            continue
        members = {v.id for v in valid}
        if prior is not None and prior.id in by_id:
            by_id[prior.id].members.update(members)
        elif len(out) < MAX_MODES:
            cluster = Cluster(prior.name if prior else name, m.description.strip(), members, prior.id if prior else None)
            out.append(cluster)
            if prior is not None:
                by_id[prior.id] = cluster
        else:
            continue
        seen.update(k for k in m.findings if k in keys)
    return out


def _cluster_sample(findings: list[Finding], limit: int) -> list[Finding]:
    """Mix recent calls with examples spread across older assignments, including the ungrouped backlog."""
    if len(findings) <= limit:
        return findings
    recent = findings[:limit // 2]
    buckets: dict[str | None, list[Finding]] = defaultdict(list)
    for finding in findings[len(recent):]:
        buckets[finding.pattern_id].append(finding)
    remaining = limit - len(recent)
    quota: dict[str | None, int] = defaultdict(int)
    while remaining:
        for pid, bucket in buckets.items():
            if quota[pid] < len(bucket):
                quota[pid] += 1
                remaining -= 1
                if not remaining:
                    break
    for pid, count in quota.items():
        bucket = buckets[pid]
        recent.extend(bucket[(2 * i + 1) * len(bucket) // (2 * count)] for i in range(count))
    return recent


def themes_of(themes: list[ThemeGroup], pkeys: dict[str, Pattern], tkeys: dict[str, Theme]) -> list[tuple[str, str, str, list[str]]]:
    """The model's themes as (key, name, description, pattern ids): every pattern in exactly one theme (any it left
    out go in the last), existing keys used once, at most MAX_THEMES (extra themes merge into the last)."""
    placed: set[str] = set()
    used: set[str] = set()
    out: list[tuple[str, str, str, list[str]]] = []
    for t in themes:
        pats = [k for k in dict.fromkeys(t.patterns) if k in pkeys and k not in placed]
        placed |= set(pats)
        key = t.key if t.key in tkeys and t.key not in used else "new"
        used.add(key)
        if len(out) < MAX_THEMES:
            out.append((key, t.name.strip()[:200], t.description.strip(), [pkeys[k].id for k in pats]))
        elif out:
            out[-1][3].extend(pkeys[k].id for k in pats)
    rest = [pkeys[k].id for k in pkeys if k not in placed]
    if rest:
        if out:
            out[-1][3].extend(rest)
        else:
            out.append(("new", "Other", "Patterns not grouped yet.", rest))
    return [g for g in out if g[3]]


def _rule_line(kind: str, index: int, text: str) -> str:
    return f"{KIND_LABEL.get(kind, kind)} {index}: {text}"


# --- the store side ------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    """What a run changed, for logs, tests and the CLI."""

    assigned: int = 0
    reclustered: list[str] = field(default_factory=list)  # rule ids
    themed: list[str] = field(default_factory=list)  # procedure ids
    due: list[tuple[str, str]] = field(default_factory=list)  # (procedure_id, rule_id) left for a background run


class Patterns:
    def __init__(self, store: Store):
        self.store = store

    def _db(self) -> Session:
        return Session(self.store.engine, expire_on_commit=False)

    # --- assign ----------------------------------------------------------------------------------------------

    def assign_session(self, workspace: str, session_id: str, ai: AI | None = None, recluster: bool = True) -> Outcome:
        """Put a checked session's unassigned findings into patterns, then recluster and regroup what's due
        (`recluster=False`: only report what's due, for a background job to pick up)."""
        with self._db() as db:
            q = _fresh(select(Finding).join(SessionRecord, SessionRecord.id == Finding.session_id), db, workspace)
            findings = list(db.exec(q.where(Finding.workspace_id == workspace, Finding.session_id == session_id, Finding.pattern_id.is_(None))))
        return self._assign_and_follow_up(workspace, findings, ai, recluster)

    def assign_pending(self, workspace: str | None = None, ai: AI | None = None, recluster: bool = True) -> Outcome:
        """Every finding without a pattern (a backfill, or after a model outage)."""
        out = Outcome()
        with self._db() as db:
            q = _fresh(select(Finding).join(SessionRecord, SessionRecord.id == Finding.session_id), db, workspace).where(Finding.pattern_id.is_(None))
            if workspace:
                q = q.where(Finding.workspace_id == workspace)
            findings = list(db.exec(q))
        by_ws: dict[str, list[Finding]] = defaultdict(list)
        for f in findings:
            by_ws[f.workspace_id].append(f)
        for ws, fs in by_ws.items():
            o = self._assign_and_follow_up(ws, fs, ai, recluster)
            out.assigned += o.assigned
            out.reclustered += o.reclustered
            out.themed += o.themed
            out.due += o.due
        return out

    def _assign_and_follow_up(self, ws: str, findings: list[Finding], ai: AI | None, recluster: bool) -> Outcome:
        out = Outcome()
        if not findings:
            return out
        ai = ai or self.store.ai_keys.ai(ws)
        out.assigned = self._assign(ws, findings, ai)
        with self._db() as db:
            lins = lineage.lineages(db, ws)
        rules = sorted({(f.procedure_id, lins.get((f.procedure_id, f.rule_id), f.rule_id)) for f in findings})
        for pid, rid in rules:
            if self.due(ws, pid, rid):
                if recluster:
                    if self.recluster(ws, pid, rid, ai):
                        out.reclustered.append(rid)
                else:
                    out.due.append((pid, rid))
        if recluster:
            for pid in sorted({p for p, _ in rules}):
                if self.themes_due(ws, pid) and self.regroup_themes(ws, pid, ai):
                    out.themed.append(pid)
        return out

    def _assign(self, ws: str, findings: list[Finding], ai: AI) -> int:
        """Rule pattern for every finding (created, then named, if new); the fast model picks a sub-pattern on split rules."""
        with spend.scope(self.store.engine, ws, "cluster", _only({f.session_id for f in findings})):
            return sum(self._assign_in_scope(ws, findings[i:i + CLUSTER_SAMPLE], ai) for i in range(0, len(findings), CLUSTER_SAMPLE))

    def _assign_in_scope(self, ws: str, findings: list[Finding], ai: AI) -> int:
        now = _now()
        created: list[str] = []
        with self._db() as db, db.begin():
            ids = [f.id for f in findings]
            findings = list(db.exec(select(Finding).where(Finding.id.in_(ids), Finding.pattern_id.is_(None)).order_by(Finding.id).with_for_update()))
            if not findings:
                return 0
            lins = lineage.lineages(db, ws)
            key = {f.id: (f.procedure_id, lins.get((f.procedure_id, f.rule_id), f.rule_id)) for f in findings}  # a rule's pattern is its lineage's
            rule_pats: dict[tuple[str, str], Pattern] = {}
            for f in findings:
                if key[f.id] not in rule_pats:
                    rule_pats[key[f.id]] = _rule_pattern(db, ws, *key[f.id], f.rule_result_id, now, created)
            subs = self._subs_by_rule(db, ws, list(rule_pats.values()))
            simple = [f for f in findings if not subs.get(rule_pats[key[f.id]].id)]
            for f in simple:
                f.pattern_id = rule_pats[key[f.id]].id
                db.add(f)
            split = [f for f in findings if subs.get(rule_pats[key[f.id]].id)]
            views = {v.id: v for v in _views(db, split)}
            split = [f for f in split if f.id in views]
            for i in range(0, len(split), ASSIGN_BATCH):
                batch = split[i : i + ASSIGN_BATCH]
                choice = self._choose(ai, [views[f.id] for f in batch], {f.id: subs[rule_pats[key[f.id]].id] for f in batch})
                for f in batch:
                    f.pattern_id = choice[f.id]
                    db.add(f)
            for f in findings:  # no rule result to describe it (shouldn't happen): the rule pattern
                if f.pattern_id is None:
                    f.pattern_id = rule_pats[key[f.id]].id
                    db.add(f)
            db.flush()
            for p in rule_pats.values():
                refresh_counts(db, p)
        if created:
            self.name(ws, created, ai)
        self.store.verdicts.refresh(ws, rules=list(rule_pats))
        return len(findings)

    # --- names -------------------------------------------------------------------------------------------------

    def name(self, ws: str, pattern_ids: list[str] | None = None, ai: AI | None = None, force: bool = False) -> int:
        """Name rule patterns from their rule as it reads now (its lineage's current wording): with the reasoning model
        when it's configured, else the rule's text trimmed. Only patterns no model has named yet (`named_by_model`),
        unless `force` (`pattern_ids`: just those; else every rule pattern of the workspace). A model error leaves the
        trimmed text. Returns how many names changed."""
        with spend.scope(self.store.engine, ws, "cluster"):
            return self._name(ws, pattern_ids, ai, force)

    def _name(self, ws: str, pattern_ids: list[str] | None = None, ai: AI | None = None, force: bool = False) -> int:
        ai = ai or self.store.ai_keys.ai(ws)
        with self._db() as db:
            q = select(Pattern).where(Pattern.workspace_id == ws, Pattern.kind == "rule")
            if pattern_ids is not None:
                q = q.where(Pattern.id.in_(pattern_ids))
            pats = list(db.exec(q))
            if not pats:
                return 0
            groups = lineage.wordings(db, ws)
            procs = dict(db.exec(select(ProcedureCheck.procedure_id, ProcedureCheck.procedure_name).where(ProcedureCheck.workspace_id == ws).distinct()).all())
        program = NamePattern(ai) if ai_lm.configured(ai, "reasoning") else None
        names: dict[str, str] = {}
        for p in pats:
            group = groups.get((p.procedure_id, p.rule_id), [])
            if not force and named_by_model(p, [w.text for w in group]):
                continue
            w = lineage.current(group) if group else None
            name = rule_phrase(w.text if w else (p.description or ""))
            if program is not None and w is not None:
                try:
                    name = program(kind=w.kind, rule=w.text, procedure=procs.get(p.procedure_id) or p.procedure_id).name
                except Exception:  # a pattern still needs a name: the rule's text will do until the next try
                    log.exception("naming rule pattern %s failed; it keeps the rule's text", p.id)
            names[p.id] = name[:256]
        changed = 0
        with self._db() as db, db.begin():
            for p in db.exec(select(Pattern).where(Pattern.id.in_(list(names)))):
                if p.name != names[p.id]:
                    changed += 1
                    p.name, p.updated_at = names[p.id], _now()
                    db.add(p)
        return changed

    def _choose(self, ai: AI, views: list[FindingView], options: dict[str, list[Pattern]]) -> dict[str, str]:
        """{finding id: pattern id}: a decision picks among each finding's rule's sub-patterns (other included)."""
        keys = {v.id: f"f{i + 1}" for i, v in enumerate(views)}
        mode_key: dict[str, str] = {}
        rules: dict[tuple[str, str], list[FindingView]] = defaultdict(list)
        for v in views:
            if v.has_evidence():
                rules[v.procedure_id, v.rule_id].append(v)
        groups = []
        for vs in rules.values():
            modes = {}
            for pat in options[vs[0].id]:
                if pat.kind != "other":
                    key = mode_key.setdefault(pat.id, f"m{len(mode_key) + 1}")
                    modes[key] = f"{pat.name}. {pat.description or ''}".strip()
            groups.append(decide.AssignGroup(
                rule=_rule_line(vs[0].kind, vs[0].index, vs[0].rule_text), modes=modes,
                findings={keys[v.id]: v.model_input(keys[v.id]).model_dump(exclude={"key"}) for v in vs},
            ))
        picked = decide.assign(ai, groups)
        return self._picked(views, options, keys, mode_key, picked)

    def _picked(self, views: list[FindingView], options: dict[str, list[Pattern]], keys: dict[str, str], mode_key: dict[str, str], picked: dict[str, str]) -> dict[str, str]:
        out = {}
        for v in views:
            opts = options[v.id]
            by_key = {mode_key[p.id]: p.id for p in opts if p.id in mode_key}
            other = next(p.id for p in opts if p.kind == "other")
            out[v.id] = by_key.get(picked.get(keys[v.id], "other"), other)  # a mode of another rule counts as other
        return out

    def _subs_by_rule(self, db: Session, ws: str, rule_pats: list[Pattern]) -> dict[str, list[Pattern]]:
        """Active sub-patterns (other last) per rule pattern id; only rules that have been split."""
        if not rule_pats:
            return {}
        rows = db.exec(select(Pattern).where(Pattern.parent_id.in_([p.id for p in rule_pats]), Pattern.status == "active"))
        out: dict[str, list[Pattern]] = defaultdict(list)
        for p in rows:
            out[p.parent_id].append(p)  # type: ignore[index]
        return {k: sorted(v, key=lambda p: (p.kind == "other", p.created_at, p.name)) for k, v in out.items() if any(p.kind == "sub" for p in v)}

    # --- recluster -----------------------------------------------------------------------------------------------

    def due(self, ws: str, procedure_id: str, rule_id: str) -> bool:
        with self._db() as db:
            rule_id = lineage.lineage_of(db, ws, procedure_id, rule_id)
            rp = db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.rule_id == rule_id, Pattern.kind == "rule")).first()
            if rp is None:
                return False
            subs = list(db.exec(select(Pattern).where(Pattern.parent_id == rp.id, Pattern.status == "active")))
            return reason_due(rp, subs) is not None

    def recluster_due(self, workspace: str | None = None, ai: AI | None = None) -> Outcome:
        """Retry assignments and revisit rules with at least two sessions when their evidence or clustering prompt changed.
        Skip paused workspaces and regroup themes for changed procedures."""
        out = Outcome()
        if workspace is None:
            with self._db() as db:
                pending = _fresh(select(Finding.workspace_id).join(SessionRecord, SessionRecord.id == Finding.session_id), db).where(Finding.pattern_id.is_(None))
                workspaces = set(db.exec(select(Pattern.workspace_id).distinct())) | set(db.exec(pending.distinct()))
            failures = []
            for ws in sorted(workspaces):
                try:
                    done = self.recluster_due(ws, ai)
                except Exception as exc:
                    log.exception("daily clustering failed for workspace %s", ws)
                    failures.append(exc)
                    continue
                out.assigned += done.assigned
                out.reclustered.extend(done.reclustered)
                out.themed.extend(done.themed)
            if failures:
                raise ExceptionGroup("Daily clustering failed in some workspaces", failures)
            return out

        if self.store.analysis.paused(workspace):
            return out
        out.assigned = self.assign_pending(workspace, ai, recluster=False).assigned
        with self._db() as db, db.begin():
            rule_pats = list(db.exec(select(Pattern).where(Pattern.workspace_id == workspace, Pattern.kind == "rule")))
            for rp in rule_pats:
                refresh_counts(db, rp)
        if not rule_pats:
            return out
        ai = ai or self.store.ai_keys.ai(workspace)
        self.name(workspace, ai=ai)
        touched = set()
        for rp in rule_pats:
            changed = rp.finding_count != rp.clustered_count or rp.prompt_version != VERSIONS["cluster"]
            if rp.session_count >= MIN_PATTERN_SESSIONS and changed and self.recluster(workspace, rp.procedure_id, rp.rule_id, ai, force=True, group_cards=False):
                out.reclustered.append(rp.rule_id)
                touched.add(rp.procedure_id)
        for pid in sorted({p.procedure_id for p in rule_pats}):
            if (pid in touched or self.themes_due(workspace, pid)) and self.regroup_themes(workspace, pid, ai, force=pid in touched):
                out.themed.append(pid)
        review_cards.try_reconcile(self.store.engine, workspace, ai)
        return out

    def recluster_all(self, workspace: str, procedure_id: str | None = None, ai: AI | None = None) -> Outcome:
        """Recluster every rule with enough findings (on demand), then regroup the themes of what changed."""
        ai = ai or self.store.ai_keys.ai(workspace)
        out = Outcome()
        with self._db() as db:
            q = select(Pattern).where(Pattern.workspace_id == workspace, Pattern.kind == "rule")
            if procedure_id:
                q = q.where(Pattern.procedure_id == procedure_id)
            rule_pats = list(db.exec(q))
        self.name(workspace, [rp.id for rp in rule_pats], ai)  # those named without a model get the model's name
        for rp in rule_pats:
            if self.recluster(workspace, rp.procedure_id, rp.rule_id, ai, force=True, group_cards=False):
                out.reclustered.append(rp.rule_id)
        for pid in sorted({p.procedure_id for p in rule_pats}):
            if self.regroup_themes(workspace, pid, ai, force=True):
                out.themed.append(pid)
        review_cards.try_reconcile(self.store.engine, workspace, ai)
        return out

    def recluster(self, ws: str, procedure_id: str, rule_id: str, ai: AI | None = None, force: bool = False, *, group_cards: bool = True) -> bool:
        """Reconcile findings across all wordings of a rule with its existing modes. Return whether it ran.
        A forced pass still requires at least two distinct sessions."""
        with spend.scope(self.store.engine, ws, "cluster"):
            return self._recluster(ws, procedure_id, rule_id, ai, force, group_cards)

    def _recluster(self, ws: str, procedure_id: str, rule_id: str, ai: AI | None, force: bool, group_cards: bool) -> bool:
        ai = ai or self.store.ai_keys.ai(ws)
        with self._db() as db:
            rule_id = lineage.lineage_of(db, ws, procedure_id, rule_id)
            rp = db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.rule_id == rule_id, Pattern.kind == "rule")).first()
            if rp is None:
                return False
            subs = list(db.exec(select(Pattern).where(Pattern.parent_id == rp.id, Pattern.status == "active")))
            if rp.session_count < MIN_PATTERN_SESSIONS or (not force and reason_due(rp, subs) is None):
                return False
            findings = list(
                db.exec(
                    _fresh(select(Finding).join(SessionRecord, SessionRecord.id == Finding.session_id), db, ws)
                    .where(Finding.workspace_id == ws, Finding.procedure_id == procedure_id, lineage.in_lineage(Finding.rule_id, ws, procedure_id, rule_id))
                    .order_by(SessionRecord.started_at.desc(), Finding.id)
                )
            )
            sample = _cluster_sample(findings, CLUSTER_SAMPLE)
            views = _views(db, sample)
        if len({f.session_id for f in findings}) < MIN_PATTERN_SESSIONS:
            return False
        keys = {f"f{i + 1}": v for i, v in enumerate(views) if v.has_evidence()}
        existing = {f"m{i + 1}": p for i, p in enumerate(sorted((p for p in subs if p.kind == "sub"), key=lambda p: p.id))}
        modes = []
        if keys and (existing or len({v.session_id for v in keys.values()}) >= MIN_PATTERN_SESSIONS):
            v0 = next(iter(keys.values()))
            reply = ai.predict(
                "reasoning", ClusterFindings, rule=_rule_line(v0.kind, v0.index, v0.rule_text),
                existing_modes={key: f"{p.name}. {p.description or ''}".strip() for key, p in existing.items()},
                findings=[v.model_input(key) for key, v in keys.items()],
            )
            modes = reply.modes
        seen = {f.id for f in sample}
        moved = self._apply_clusters(ws, rp, clusters_of(modes, keys, existing), seen, [f.id for f in findings if f.id not in seen],
                                     ai.model("reasoning"), VERSIONS["cluster"])
        if moved is None:
            return False  # Another run already reconciled this snapshot.
        if moved:
            self._assign(ws, moved, ai)
        self.store.verdicts.refresh(ws, rules=[(procedure_id, rule_id)])
        if group_cards:
            review_cards.try_reconcile(self.store.engine, ws, ai, (procedure_id, rule_id))
        return True

    def _apply_clusters(self, ws: str, snapshot: Pattern, clusters: list[Cluster], seen: set[str],
                        rest: list[str], model: str | None, version: str) -> list[Finding] | None:
        now = _now()
        with self._db() as db, db.begin():
            rp = db.exec(select(Pattern).where(Pattern.id == snapshot.id).with_for_update()).first()
            if rp is None or rp.clustered_at != snapshot.clustered_at:
                return None
            old = list(db.exec(select(Pattern).where(Pattern.parent_id == rp.id)))
            old_subs = [p for p in old if p.kind == "sub"]
            members: dict[str, set[str]] = defaultdict(set)
            for fid, pid in db.exec(select(Finding.id, Finding.pattern_id).where(Finding.pattern_id.in_([p.id for p in old_subs]), Finding.id.in_(seen))):
                members[pid].add(fid)
            # An existing key identifies the issue. Overlap alone cannot give a new diagnosis an old name or verdict.
            pairs = sorted(
                ((jaccard(c.members, members[p.id]), i, p.id) for i, c in enumerate(clusters) for p in old_subs
                 if c.existing_id is None and c.name.casefold() == p.name.casefold()),
                key=lambda x: (-x[0], x[1], x[2]),
            )
            match: dict[int, Pattern] = {}
            score_of: dict[int, float] = {}
            used: set[str] = set()
            by_id = {p.id: p for p in old_subs}
            for i, cluster in enumerate(clusters):
                if cluster.existing_id in by_id:
                    pid = cluster.existing_id
                    match[i] = by_id[pid]
                    score_of[i] = jaccard(cluster.members, members[pid])
                    used.add(pid)
            for score, i, pid in pairs:
                if score < MATCH_JACCARD or i in match or pid in used:
                    continue
                match[i], score_of[i] = by_id[pid], score
                used.add(pid)
            target: dict[str, str] = {}
            successor: dict[int, str] = {}
            for i, cluster in enumerate(clusters):
                p = match.get(i)
                if p is None:
                    p = Pattern(id=_id(), workspace_id=ws, procedure_id=rp.procedure_id, rule_id=rp.rule_id, parent_id=rp.id, kind="sub", name=cluster.name,
                                description=cluster.description, theme_id=rp.theme_id, created_at=now, updated_at=now)
                if cluster.description:
                    p.description = cluster.description
                p.status, p.model, p.prompt_version, p.updated_at = "active", model, version, now  # a matched pattern keeps its id and name
                if score_of.get(i, 0.0) < MATERIAL_JACCARD:
                    p.clustered_at = now
                db.add(p)
                successor[i] = p.id
                for fid in cluster.members:
                    target[fid] = p.id
            carried = []
            for p in old_subs:
                if p.id not in used:
                    p.status, p.updated_at = "retired", now
                    db.add(p)
                    best = max(((jaccard(c.members, members[p.id]), i) for i, c in enumerate(clusters) if i in match), default=(0.0, -1))
                    if best[0] >= MATCH_JACCARD:
                        carried.append((p.id, successor[best[1]]))
            carry_over(db, ws, carried, now)
            for old_id, new_id in carried:  # an ignored failure mode stays ignored under its successor
                was, nxt = by_id[old_id], db.get(Pattern, new_id)
                if was.ignored_at is not None and nxt is not None and nxt.ignored_at is None:
                    nxt.ignored_at, nxt.ignored_by = now, was.ignored_by
                    db.add(nxt)
            other = next((p for p in old if p.kind == "other"), None)
            if other is None:
                other = Pattern(id=_id(), workspace_id=ws, procedure_id=rp.procedure_id, rule_id=rp.rule_id, parent_id=rp.id, kind="other",
                                name="Other", description="Findings on this rule that fit none of its failure modes.", theme_id=rp.theme_id, created_at=now, updated_at=now)
            other.status = "active"
            db.add(other)
            db.flush()
            for f in db.exec(select(Finding).where(Finding.id.in_(seen))):
                f.pattern_id = target.get(f.id, other.id)
                db.add(f)
            # Make unsampled findings pending in the same transaction as the new modes. A failed
            # batch can then be retried without marking its findings as genuine mismatches.
            moved = []
            active_ids = set(successor.values())
            for i in range(0, len(rest), 500):
                for f in db.exec(select(Finding).where(Finding.id.in_(rest[i:i + 500])).with_for_update()):
                    if rp.prompt_version != version or f.pattern_id not in active_ids:
                        f.pattern_id = None
                        db.add(f)
                        moved.append(f)
            db.flush()
            refresh_counts(db, rp)
            rp.clustered_count, rp.clustered_at, rp.model, rp.prompt_version = len(seen) + len(rest), now, model, version
            db.add(rp)
        return moved

    # --- ignoring --------------------------------------------------------------------------------------------------

    def ignore(self, ws: str, pattern_id: str, by: str | None = None) -> Pattern:
        """Hide a pattern (already ignored: unchanged). `by` is who, unless someone is signed in."""
        a = actor.get()
        with self._db() as db, db.begin():
            p = _owned(db, ws, pattern_id)
            if p.ignored_at is None:
                p.ignored_at, p.ignored_by = _now(), ((a.name or a.email) if a else by) or None
                db.add(p)
        return p

    def restore(self, ws: str, pattern_id: str) -> Pattern:
        with self._db() as db, db.begin():
            p = _owned(db, ws, pattern_id)
            p.ignored_at = p.ignored_by = None
            db.add(p)
        return p

    def ignored(self, ws: str) -> list[Pattern]:
        """Ignored patterns, most recently ignored first."""
        with self._db() as db:
            return list(db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.ignored_at.is_not(None)).order_by(Pattern.ignored_at.desc(), Pattern.id)))

    # --- themes ----------------------------------------------------------------------------------------------------

    def _theme_rules(self, db, ws, procedure_id):
        q = select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.kind == "rule")
        days = window_days(db, ws)
        return q if days is None else q.where(Pattern.last_seen >= ttl_cutoff(days))

    def themes_due(self, ws: str, procedure_id: str) -> bool:
        """Some eligible rule pattern of the procedure has no theme yet."""
        with self._db() as db:
            return db.exec(self._theme_rules(db, ws, procedure_id).where(Pattern.theme_id.is_(None)).limit(1)).first() is not None

    def regroup_themes(self, ws: str, procedure_id: str, ai: AI | None = None, force: bool = False) -> bool:
        with spend.scope(self.store.engine, ws, "theme"):
            return self._regroup_themes(ws, procedure_id, ai, force)

    def _regroup_themes(self, ws: str, procedure_id: str, ai: AI | None = None, force: bool = False) -> bool:
        ai = ai or self.store.ai_keys.ai(ws)
        if not force and not self.themes_due(ws, procedure_id):
            return False
        with self._db() as db:
            rule_pats = list(db.exec(self._theme_rules(db, ws, procedure_id)))
            if not rule_pats:
                return False
            subs: dict[str, list[Pattern]] = defaultdict(list)
            for p in db.exec(select(Pattern).where(Pattern.parent_id.in_([p.id for p in rule_pats]), Pattern.kind == "sub", Pattern.status == "active")):
                subs[p.parent_id].append(p)  # type: ignore[index]
            themes = list(db.exec(select(Theme).where(Theme.workspace_id == ws, Theme.procedure_id == procedure_id).order_by(Theme.position)))
            name = db.exec(select(ProcedureCheck.procedure_name).where(ProcedureCheck.workspace_id == ws, ProcedureCheck.procedure_id == procedure_id).limit(1)).first()
            now = {lin: lineage.current(w) for (_pid, lin), w in lineage.wordings(db, ws, procedure_id).items()}  # each lineage's current wording
            kinds = {p.rule_id: (now[p.rule_id].kind, now[p.rule_id].index) for p in rule_pats if p.rule_id in now}
            texts = {p.rule_id: now[p.rule_id].text for p in rule_pats if p.rule_id in now}
        order = {"step": 0, "never": 1, "warning": 2}
        rule_pats.sort(key=lambda p: (order.get(kinds.get(p.rule_id, ("", 0))[0], 3), kinds.get(p.rule_id, ("", 0))[1]))
        pkeys = {f"r{i + 1}": p for i, p in enumerate(rule_pats)}
        tkeys = {f"t{i + 1}": t for i, t in enumerate(themes)}
        patterns = [
            PatternIn(key=k, rule=_rule_line(*kinds.get(p.rule_id, ("", 0)), texts.get(p.rule_id) or p.description or ""), findings=p.finding_count, failure_modes=[x.name for x in subs.get(p.id, [])])
            for k, p in pkeys.items()
        ]
        existing = [ThemeIn(key=k, name=t.name, description=t.description or "", patterns=[pk for pk, p in pkeys.items() if p.theme_id == t.id]) for k, t in tkeys.items()]
        reply = ai.predict("reasoning", GroupThemes, procedure=name or procedure_id, patterns=patterns, existing_themes=existing)
        self._apply_themes(ws, procedure_id, themes_of(reply.themes, pkeys, tkeys), tkeys)
        return True

    def _apply_themes(self, ws: str, procedure_id: str, groups: list[tuple[str, str, str, list[str]]], tkeys: dict[str, Theme]) -> None:
        now = _now()
        with self._db() as db, db.begin():
            old = {t.id: t for t in db.exec(select(Theme).where(Theme.workspace_id == ws, Theme.procedure_id == procedure_id))}
            old_members: dict[str, set[str]] = defaultdict(set)
            for p in db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.kind == "rule")):
                if p.theme_id:
                    old_members[p.theme_id].add(p.id)
            used: set[str] = set()
            assigned: dict[str, str] = {}
            for position, (key, name, desc, members) in enumerate(groups):
                theme = old.get(tkeys[key].id) if key in tkeys else None
                if theme is not None and old_members.get(theme.id) and not set(members) & old_members[theme.id]:
                    theme = None  # an existing key given to patterns that share nothing with it: not the same theme
                if theme is None:  # "new": still reuse an unused old theme with most of the same patterns
                    best = max(((jaccard(set(members), m), tid) for tid, m in old_members.items() if tid not in used), default=(0.0, None))
                    if best[0] >= 0.5:
                        theme = old[best[1]]
                if theme is None or theme.id in used:
                    theme = Theme(id=_id(), workspace_id=ws, procedure_id=procedure_id, name=name.strip()[:200], description=desc.strip(), created_at=now, updated_at=now)
                theme.position, theme.updated_at = position, now  # an existing theme keeps its name
                if not theme.description:
                    theme.description = desc.strip()
                db.add(theme)
                used.add(theme.id)
                for pid in members:
                    assigned[pid] = theme.id
            db.flush()
            for p in db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id)):
                tid = assigned.get(p.id if p.kind == "rule" else (p.parent_id or ""))
                if tid and p.theme_id != tid:
                    p.theme_id = tid
                    db.add(p)
            for tid, t in old.items():
                if tid not in used:
                    db.delete(t)


def _rule_pattern(db: Session, ws: str, procedure_id: str, lineage_id: str, rule_result_id: str, now: datetime, created: list[str] | None = None) -> Pattern:
    """The rule pattern of a lineage (created if new, named from the finding's rule's text; its id is added to
    `created`, for `Patterns.name`)."""
    p = db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.rule_id == lineage_id, Pattern.kind == "rule")).first()
    if p is None:
        result = db.get(RuleResult, rule_result_id)
        text = result.rule_text if result else ""
        p = Pattern(id=_id(), workspace_id=ws, procedure_id=procedure_id, rule_id=lineage_id, kind="rule", name=rule_phrase(text)[:256],
                    description=text, created_at=now, updated_at=now)
        db.add(p)
        db.flush()
        if created is not None:
            created.append(p.id)
    return p


def _owned(db: Session, ws: str, pattern_id: str) -> Pattern:
    p = db.get(Pattern, pattern_id)
    if p is None or p.workspace_id != ws:
        raise NotFound(f"no pattern '{pattern_id}'")
    return p


def is_recurring_issue(p: Pattern) -> bool:
    """A named mode backed by independent sessions, eligible for the customer-facing lists."""
    return p.kind == "sub" and p.status == "active" and p.session_count >= MIN_PATTERN_SESSIONS


def hidden(pats: list[Pattern], parents: dict[str, Pattern] | None = None) -> set[str]:
    """Ids of the patterns an ignore hides: ignored ones, and the failure modes of an ignored rule pattern (`parents`:
    rule patterns not in `pats`, by id)."""
    by_id = {**(parents or {}), **{p.id: p for p in pats}}
    return {p.id for p in pats if p.ignored_at is not None or (p.parent_id and (q := by_id.get(p.parent_id)) is not None and q.ignored_at is not None)}


def named_by_model(p: Pattern, texts: list[str]) -> bool:
    """Whether a rule pattern's name came from a model: not an index name, and not one of its rule's texts trimmed
    (what it gets without a model)."""
    return not INDEX_NAME.match(p.name) and p.name not in {rule_phrase(t) for t in [*texts, p.description or ""]}


def refresh_counts(db: Session, rule_pat: Pattern) -> None:
    """Counts and first/last seen for a rule pattern (every finding on its lineage) and its sub-patterns, inside the TTL."""
    family = [rule_pat, *db.exec(select(Pattern).where(Pattern.parent_id == rule_pat.id))]
    ids = [p.id for p in family]
    rows = db.exec(
        _fresh(select(Finding.pattern_id, func.count(Finding.id), func.count(func.distinct(Finding.session_id)), func.min(SessionRecord.started_at), func.max(SessionRecord.started_at))
        .join(SessionRecord, SessionRecord.id == Finding.session_id), db, rule_pat.workspace_id)
        .where(Finding.pattern_id.in_(ids))
        .group_by(Finding.pattern_id)
    ).all()
    stats = {r[0]: r[1:] for r in rows}
    total = db.exec(
        _fresh(select(func.count(Finding.id), func.count(func.distinct(Finding.session_id)), func.min(SessionRecord.started_at), func.max(SessionRecord.started_at))
        .join(SessionRecord, SessionRecord.id == Finding.session_id), db, rule_pat.workspace_id)
        .where(Finding.workspace_id == rule_pat.workspace_id, Finding.procedure_id == rule_pat.procedure_id,
               lineage.in_lineage(Finding.rule_id, rule_pat.workspace_id, rule_pat.procedure_id, rule_pat.rule_id))
    ).one()
    now = _now()
    for p in family:
        n, s, first, last = total if p.kind == "rule" else stats.get(p.id, (0, 0, None, None))
        p.finding_count, p.session_count, p.first_seen, p.last_seen, p.updated_at = n or 0, s or 0, first, last, now
        db.add(p)


# --- following rule lineage ------------------------------------------------------------------------------------------


def rekey(db: Session, ws: str, procedure_id: str) -> None:
    """Rule patterns follow rule lineage (`sopops_server.lineage`), in the caller's transaction (a publish, a link or unlink,
    a rebuild). A rule pattern's `rule_id` is its lineage id, so a reworded rule's findings join the pattern its earlier
    wordings made, with its failure modes, verdicts, suggestions and review state. Rule patterns that turn out to be
    one lineage are merged into the one keyed by the lineage id (else the oldest): its failure modes, verdicts and
    suggestions move over, and its findings go to the merged pattern (its `other` when it's split; the next recluster
    sorts them). Findings on a rule that left a lineage (unlinked) move to their own lineage's pattern."""
    lins = lineage.lineages(db, ws, procedure_id)

    def lin(rule_id: str) -> str:
        return lins.get((procedure_id, rule_id), rule_id)

    now = _now()
    groups: dict[str, list[Pattern]] = defaultdict(list)
    for p in db.exec(select(Pattern).where(Pattern.workspace_id == ws, Pattern.procedure_id == procedure_id, Pattern.kind == "rule")):
        groups[lin(p.rule_id)].append(p)
    keep: dict[str, Pattern] = {}
    touched: set[str] = set()
    for lid, rps in groups.items():
        rps.sort(key=lambda p: (p.rule_id != lid, _utc(p.created_at), p.id))
        keeper = keep[lid] = rps[0]
        if keeper.rule_id != lid:
            for p in (keeper, *db.exec(select(Pattern).where(Pattern.parent_id == keeper.id))):
                p.rule_id = lid
                db.add(p)
            touched.add(lid)
        for src in rps[1:]:
            _merge(db, ws, src, keeper, now)
            touched.add(lid)
    db.flush()
    family = {rp.id: lid for lid, rp in keep.items()}
    family |= {c.id: family[c.parent_id] for c in db.exec(select(Pattern).where(Pattern.parent_id.in_(list(family))))}  # type: ignore[index]
    stray = [f for f in db.exec(select(Finding).where(Finding.workspace_id == ws, Finding.procedure_id == procedure_id, Finding.pattern_id.in_(list(family))))
             if family[f.pattern_id] != lin(f.rule_id)]  # type: ignore[index]
    for f in stray:
        lid = lin(f.rule_id)
        if lid not in keep:
            keep[lid] = _rule_pattern(db, ws, procedure_id, lid, f.rule_result_id, now)
        touched |= {lid, family[f.pattern_id]}  # type: ignore[index]
        f.pattern_id = _landing(db, ws, keep[lid], now).id
        db.add(f)
    db.flush()
    for lid in sorted(touched):
        refresh_counts(db, keep[lid])
    refresh_findings(db, ws, rules=[(procedure_id, lid) for lid in touched])


def _landing(db: Session, ws: str, rule_pat: Pattern, now: datetime) -> Pattern:
    """Where a finding goes without a model's choice: the rule pattern, or its `other` once it's split."""
    kids = list(db.exec(select(Pattern).where(Pattern.parent_id == rule_pat.id)))
    if not any(k.kind == "sub" and k.status == "active" for k in kids):
        return rule_pat
    others = sorted((k for k in kids if k.kind == "other"), key=lambda k: (k.status != "active", _utc(k.created_at), k.id))
    other = others[0] if others else Pattern(id=_id(), workspace_id=ws, procedure_id=rule_pat.procedure_id, rule_id=rule_pat.rule_id, parent_id=rule_pat.id, kind="other",
                                             name="Other", description="Findings on this rule that fit none of its failure modes.", theme_id=rule_pat.theme_id, created_at=now, updated_at=now)
    other.status = "active"
    db.add(other)
    for extra in others[1:]:  # two split rule patterns merged: one `other`
        for f in db.exec(select(Finding).where(Finding.pattern_id == extra.id)):
            f.pattern_id = other.id
            db.add(f)
        extra.status, extra.updated_at = "retired", now
        db.add(extra)
    db.flush()
    return other


def _merge(db: Session, ws: str, src: Pattern, keeper: Pattern, now: datetime) -> None:
    """Fold one rule pattern into another of the same lineage, then delete it (nothing refers to it any more)."""
    for c in db.exec(select(Pattern).where(Pattern.parent_id == src.id)):
        c.parent_id, c.rule_id, c.theme_id = keeper.id, keeper.rule_id, keeper.theme_id or c.theme_id
        db.add(c)
    db.flush()
    landing = _landing(db, ws, keeper, now)
    for f in db.exec(select(Finding).where(Finding.pattern_id.in_({src.id, keeper.id} - {landing.id}))):
        f.pattern_id = landing.id
        db.add(f)
    for v in db.exec(select(Verdict).where(Verdict.pattern_id == src.id)):  # its verdict history joins the merged pattern's; the latest counts
        v.pattern_id = keeper.id
        db.add(v)
    for s in db.exec(select(Suggestion).where(Suggestion.pattern_id == src.id)):
        s.pattern_id = keeper.id
        db.add(s)
    keeper.theme_id = keeper.theme_id or src.theme_id
    keeper.updated_at = now
    db.add(keeper)
    db.flush()
    db.delete(src)
    db.flush()


def _only(ids: set[str]) -> str | None:
    """The one session a batch of findings is about, or None."""
    return next(iter(ids)) if len(ids) == 1 else None


def _utc(at: datetime | None) -> datetime:
    if at is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)


def reason_due(rule_pat: Pattern, subs: list[Pattern]) -> str | None:
    """Why a rule should be (re)clustered now, or None."""
    n = rule_pat.finding_count
    split = any(p.kind == "sub" for p in subs)
    if not split:  # never split, or the last clustering found no failure mode with two findings
        if rule_pat.clustered_count == 0:
            return "split" if n >= SPLIT_AT else None
        return "split" if n - rule_pat.clustered_count >= SPLIT_AT else None
    new = n - rule_pat.clustered_count
    if new >= RECLUSTER_NEW:
        return "new_findings"
    other = next((p.finding_count for p in subs if p.kind == "other"), 0)
    if n and other / n > OTHER_SHARE and new >= OTHER_MIN_NEW:
        return "other_share"
    return None
