"""Insights: every number from `sopops_server.insights`, with one definition of eligible sessions and rates."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request

from .. import saved_insights
from ..errors import workspace_id
from ..insights import Filters
from ..schemas import (
    Channel,
    CompareResponse,
    OverviewResponse,
    ProcedureInsights,
    ReportResponse,
    RuleInsights,
    VersionsResponse,
)
from ..schemas.insights import GradeSummary
from ..store import Store
from .deps import OPEN

Show = Callable[..., dict[str, Any]]


def router(store: Store) -> APIRouter:
    r = APIRouter()

    def insight_filters(
        workspace: str,
        window: str | None = Query(None, description="24h, 7d, 30d, 90d or 365d, ending now (default 7d). Ignored when `start` is given."),
        start: datetime | None = Query(None, description="Window start (inclusive), on session start time."),
        end: datetime | None = Query(None, description="Window end (inclusive; default now)."),
        agent: str | None = None,
        procedure: str | None = None,
        release: list[int] | None = Query(None, description="Only sessions that ran these releases."),
        channel: Channel | None = None,
        test: str | None = Query(None, description="Only sessions that reported this A/B test."),
    ) -> Filters:
        return Filters.make(workspace_id(workspace), window, start, end, agent, procedure, release, channel, test=test)

    def show(request: Request, background: BackgroundTasks, f: Filters = Depends(insight_filters),
             saved: bool = Query(False, description="Answer at once with the last result for these filters, if there is one, and work out a new one behind it unless it is under a minute old."),
             refresh: bool = Query(False, description="With `saved`: work out a new one even if the last is under a minute old.")) -> Show:
        """`show("overview")`: that page's results, new ones or, with `saved`, the last ones."""

        def run(name: str, *args: Any) -> dict[str, Any]:
            if not saved:
                return getattr(store.insights, name)(f, *args)
            view = saved_insights.View(name, args)
            key = saved_insights.key(f, "start" in request.query_params, "end" in request.query_params, view)
            out, claimed = saved_insights.load(store, f, key, view, newer=refresh)
            if claimed:
                background.add_task(saved_insights.refresh_behind, store, f, key, view)
            return out

        return run

    @r.get("/v1/workspaces/{workspace}/insights/grading", response_model=GradeSummary, dependencies=OPEN, tags=["insights"])
    def insights_grading(f: Filters = Depends(insight_filters)) -> dict:
        with store.insights._db() as db:
            return store.insights.grade_summary(db, f)

    @r.get("/v1/workspaces/{workspace}/insights/overview", response_model=OverviewResponse, dependencies=OPEN, tags=["insights"])
    def insights_overview(show: Show = Depends(show)) -> dict:
        """Tiles (current and prior window), the outcome trend with release markers, and the procedure scoreboard."""
        return show("overview")

    @r.get("/v1/workspaces/{workspace}/insights/procedures/{procedure_id}", response_model=ProcedureInsights, dependencies=OPEN, tags=["insights"])
    def insights_procedure(procedure_id: str, show: Show = Depends(show)) -> dict:
        """One procedure: tiles, the rule ladder, the release split, warning-sign impact, and patterns by theme."""
        return show("procedure", procedure_id)

    @r.get("/v1/workspaces/{workspace}/insights/procedures/{procedure_id}/rules/{rule_id}", response_model=RuleInsights, dependencies=OPEN, tags=["insights"])
    def insights_rule(procedure_id: str, rule_id: str, show: Show = Depends(show)) -> dict:
        """One rule: its wordings, pass rate per release and per agent, its patterns, and recent findings."""
        return show("rule", procedure_id, rule_id)

    @r.get("/v1/workspaces/{workspace}/insights/releases/compare", response_model=CompareResponse, dependencies=OPEN, tags=["insights"])
    def insights_compare(a: int | None = Query(None, description="Baseline release (default: the one before b)."),
                         b: int | None = Query(None, description="Candidate release (default: the latest with sessions in the window)."),
                         show: Show = Depends(show)) -> dict:
        """Per-rule and per-procedure pass rates of release B against release A, with n, 95% intervals and flags."""
        return show("compare", a, b)

    @r.get("/v1/workspaces/{workspace}/insights/versions", response_model=VersionsResponse, dependencies=OPEN, tags=["insights"])
    def insights_versions(v: list[str] | None = Query(None, description="Version ids to compare, the baseline first (default: the most-run, oldest first; at most 5)."),
                          list_only: bool = Query(False, description="List versions and tests without calculating a comparison."),
                          show: Show = Depends(show)) -> dict:
        """A/B tests: an agent's versions (same agent, release and config) side by side on procedures, rules and
        warning signs, each against the baseline, with n, 95% intervals and flags."""
        return show("versions", () if list_only else tuple(dict.fromkeys(v or ())), list_only)

    @r.get("/v1/workspaces/{workspace}/insights/report", response_model=ReportResponse, dependencies=OPEN, tags=["insights"])
    def insights_report(show: Show = Depends(show)) -> dict:
        """The review report: headline numbers, then themes and their patterns, each with the rule quoted, example
        phrasings and the sessions."""
        return show("report")

    return r
