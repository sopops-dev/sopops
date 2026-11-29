"""Patterns and themes: findings grouped by rule and failure mode, counted in a window; reclustering on demand."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from ..errors import NotFound, workspace_id
from ..insights import Filters
from ..jobs import Jobs
from ..patterns import ttl_cutoff
from ..schemas import (
    Channel,
    IgnoredPatternsResponse,
    IgnoreIn,
    PatternDetail,
    PatternsResponse,
    ReclusterRequest,
    ReclusterResponse,
)
from ..store import Store
from .deps import OPEN


def router(store: Store, jobs: Jobs) -> APIRouter:
    r = APIRouter()

    def pattern_filters(workspace: str, window: str | None = Query(None, description="Default 365d."), start: datetime | None = None, end: datetime | None = None,
                        agent: str | None = None, release: list[int] | None = Query(None), channel: Channel | None = None,
                        tag: list[str] | None = Query(None, description="Only sessions with this tag. Repeat for every one.")) -> Filters:
        f = Filters.make(workspace_id(workspace), window or "365d", start, end, agent, None, release, channel, tags=tag)
        cut = ttl_cutoff()  # findings past the TTL aren't part of patterns
        return f.with_(start=cut) if cut is not None and f.start < cut else f

    @r.get("/v1/workspaces/{workspace}/patterns", response_model=PatternsResponse, dependencies=OPEN, tags=["patterns"])
    def list_patterns(workspace: str, procedure: str | None = None, rule: str | None = None, f: Filters = Depends(pattern_filters)) -> dict:
        """Rule patterns (every finding on a rule) with their named failure modes, counted in the window, each with
        its verdict and review state; `clustered_at`: the workspace's last clustering."""
        out = store.insights.patterns(f, procedure, rule)
        store.verdicts.annotate(f.workspace, [x for p in out["items"] for x in (p, *p["sub_patterns"])])
        return {**out, "clustered_at": store.verdicts.clustered_at(f.workspace)}

    @r.get("/v1/workspaces/{workspace}/patterns/ignored", response_model=IgnoredPatternsResponse, dependencies=OPEN, tags=["patterns"])
    def list_ignored_patterns(workspace: str) -> dict:
        """Ignored patterns, most recently ignored first, to bring one back."""
        return {"items": store.insights.ignored_patterns(workspace_id(workspace))}

    @r.post("/v1/workspaces/{workspace}/patterns/{pattern_id}/ignore", response_model=PatternDetail, dependencies=OPEN, tags=["patterns"])
    def ignore_pattern(workspace: str, pattern_id: str, req: IgnoreIn | None = None, f: Filters = Depends(pattern_filters)) -> dict:
        """Hide a pattern from the patterns list, the review queue and Insights callouts (a rule pattern hides its
        failure modes too). Its findings still come in and count toward rates; restore it to see it again."""
        store.patterns.ignore(f.workspace, pattern_id, (req or IgnoreIn()).by)
        return get_pattern(workspace, pattern_id, f)

    @r.delete("/v1/workspaces/{workspace}/patterns/{pattern_id}/ignore", response_model=PatternDetail, dependencies=OPEN, tags=["patterns"])
    def restore_pattern(workspace: str, pattern_id: str, f: Filters = Depends(pattern_filters)) -> dict:
        """Bring an ignored pattern back."""
        store.patterns.restore(f.workspace, pattern_id)
        return get_pattern(workspace, pattern_id, f)

    @r.get("/v1/workspaces/{workspace}/patterns/{pattern_id}", response_model=PatternDetail, dependencies=OPEN, tags=["patterns"])
    def get_pattern(workspace: str, pattern_id: str, f: Filters = Depends(pattern_filters)) -> dict:
        """One pattern: the rule it's about, example phrasings and its sessions in the window, its verdict (with its
        history), suppressed findings and suggestions."""
        out = store.insights.pattern(f, pattern_id)
        if out is None:
            raise NotFound(f"no pattern '{pattern_id}'")
        return {**out, **store.verdicts.for_pattern(f.workspace, pattern_id)}

    @r.post("/v1/workspaces/{workspace}/patterns/recluster", response_model=ReclusterResponse, dependencies=OPEN, tags=["patterns"])
    def recluster_patterns(workspace: str, req: ReclusterRequest | None = None) -> dict:
        """Assign any unassigned findings, then recluster rules (those due, or all with `force`) and regroup themes.
        Runs here and now (it calls the models); the daily cron does the same for every workspace. 409 while the
        workspace's analysis is paused."""
        req = req or ReclusterRequest()
        ws = workspace_id(workspace)
        store.analysis.require_running(ws)
        pats = store.patterns
        out = pats.assign_pending(ws, jobs.ai)
        if req.rule and req.procedure:
            done = pats.recluster(ws, req.procedure, req.rule, jobs.ai, force=req.force)
            out.reclustered += [req.rule] if done else []
            if pats.regroup_themes(ws, req.procedure, jobs.ai, force=done):
                out.themed.append(req.procedure)
        else:
            more = pats.recluster_due(ws, jobs.ai) if not req.force else pats.recluster_all(ws, req.procedure, jobs.ai)
            out.reclustered += more.reclustered
            out.themed += more.themed
        return {"assigned": out.assigned, "reclustered": sorted(set(out.reclustered)), "themed": sorted(set(out.themed))}

    return r
