"""Review: the queue of patterns that need a verdict, verdicts, overrides on findings, labels on any rule (corrections
and spot checks), the regression export, and calibrating check thresholds from those labels."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Query, Response

from .. import review_cards, sop_review
from ..schemas.verdicts import CardFixIn, CorrectionQueue, SopReviewPage, SopReviewSummary, SopTab, SopVerdictIn
from ..errors import Conflict, workspace_id
from ..jobs import Jobs
from ..pipeline.types import CalibrateRef, SuggestRef
from ..schemas.verdicts import SpotCheckWhy, VerdictFilter
from ..schemas import (
    CalibrateIn,
    CalibrateOut,
    OverrideIn,
    OverrideOut,
    ReviewResponse,
    ReviewState,
    RuleLabelIn,
    RuleLabelOut,
    SpotCheckDrawIn,
    SpotCheckResponse,
    SpotCheckSettings,
    SpotCheckSettingsIn,
    VerdictIn,
    VerdictSaved,
)
from ..store import Store
from ..verdicts import SUGGESTIBLE
from .deps import OPEN
from .pagination import PageRequest


def router(store: Store, jobs: Jobs) -> APIRouter:
    r = APIRouter()

    @r.get("/v1/workspaces/{workspace}/sop-review/summary", response_model=SopReviewSummary, dependencies=OPEN, tags=["review"])
    def sop_review_summary(workspace: str) -> dict:
        return sop_review.page(store, workspace_id(workspace), summary=True)

    @r.get("/v1/workspaces/{workspace}/sop-review", response_model=SopReviewPage, dependencies=OPEN, tags=["review"])
    def list_sop_review(workspace: str, response: Response, tab: SopTab = "review", procedure: str | None = None,
                        theme: str | None = None, verdict: VerdictFilter | None = None, offset: int = Query(0, ge=0),
                        limit: int = Query(10, ge=1, le=100)) -> dict:
        out = sop_review.page(store, workspace_id(workspace), tab=tab, procedure=procedure, theme=theme,
                              verdict=verdict, offset=offset, limit=limit)
        response.headers["X-Total-Count"] = str(out["total"])
        if out["next"] is not None:
            response.headers["X-Next-Offset"] = str(out["next"])
        return out

    @r.post("/v1/workspaces/{workspace}/sop-review/{procedure}/{card}/verdict", status_code=204, dependencies=OPEN, tags=["review"])
    def save_sop_verdict(workspace: str, procedure: str, card: str, req: SopVerdictIn) -> Response:
        sop_review.save(store, workspace_id(workspace), procedure, card, req)
        return Response(status_code=204)

    @r.get("/v1/workspaces/{workspace}/review-cards", response_model=CorrectionQueue, dependencies=OPEN, tags=["review"])
    def list_review_cards(workspace: str) -> dict:
        """Corrections across rules and procedures, with distinct affected calls and fix history."""
        return review_cards.queue(store.engine, workspace_id(workspace))

    @r.post("/v1/workspaces/{workspace}/review-cards/group", status_code=202, response_class=Response, dependencies=OPEN, tags=["review"])
    def group_review_cards(workspace: str, background: BackgroundTasks) -> Response:
        """Group pending source patterns without reclustering their evidence."""
        ws = workspace_id(workspace)
        store.analysis.require_running(ws)
        ai = jobs.ai or store.ai_keys.ai(ws)
        if not ai.model("reasoning"):
            raise Conflict("Configure a reasoning model to group patterns.")
        jobs.group_cards(ws, background)
        return Response(status_code=202)

    @r.post("/v1/workspaces/{workspace}/review-cards/{card_id}/fixes", status_code=204, dependencies=OPEN, tags=["review"])
    def record_card_fix(workspace: str, card_id: str, req: CardFixIn) -> Response:
        """Record one fix for the correction. A finding on a later call reopens the card."""
        review_cards.record_fix(store.engine, workspace_id(workspace), card_id, req)
        return Response(status_code=204)

    @r.get("/v1/workspaces/{workspace}/review", response_model=ReviewResponse, dependencies=OPEN, tags=["review"])
    def review_queue(response: Response, workspace: str, offset: int = Query(0, ge=0, le=2_147_483_647),
                     procedure: str | None = None, theme: str | None = None, verdict: VerdictFilter | None = None,
                     named_only: bool = Query(True, description="Show recurring named issues. Set false to inspect historical review states on unclustered rules."),
                     regressed_first: bool = Query(False, description="Prioritize regressions before sorting by session count."), limit: int = Query(50, ge=1, le=500),
                     state: list[ReviewState] | None = Query(None, description="Review states to list (repeatable); default needs_review and regressed.")) -> dict:
        """Recurring named issues by review state, most sessions first. The default states are `needs_review` and
        `regressed`. Use `state=open` for verdicts waiting for a fix. `counts` covers every state."""
        out = store.verdicts.queue(workspace_id(workspace), limit, state, offset, procedure, theme, verdict, regressed_first, named_only)
        response.headers["X-Total-Count"] = str(out["total"])
        if offset + limit < out["total"]:
            response.headers["X-Next-Offset"] = str(offset + limit)
        return out

    @r.post("/v1/workspaces/{workspace}/patterns/{pattern_id}/verdict", response_model=VerdictSaved, dependencies=OPEN, tags=["review"])
    def set_verdict(workspace: str, pattern_id: str, req: VerdictIn, background: BackgroundTasks) -> dict:
        """Give a pattern a verdict (the history is kept; the latest counts). `acceptable` and `checker_wrong` suppress
        its findings, now and later. With `suggest`, a verdict that calls for an edit queues a suggestion."""
        ws = workspace_id(workspace)
        out = store.verdicts.set(ws, pattern_id, req.verdict, req.note, req.reviewer)
        out["suggestion"] = None
        if req.suggest and req.verdict in SUGGESTIBLE:
            s = store.suggestions.create(ws, pattern_id, guidance=req.guidance)
            jobs.suggest(SuggestRef(workspace_id=ws, suggestion_id=s["suggestion_id"]), background)
            out["suggestion"] = s
        return out

    @r.post("/v1/workspaces/{workspace}/findings/{finding_id}/override", response_model=OverrideOut, dependencies=OPEN, tags=["review"])
    def override_finding(workspace: str, finding_id: str, req: OverrideIn) -> dict:
        """Say whether the checker got one finding right, and optionally what actually happened (`status`). A wrong one
        is suppressed and a negative calibration label; it's kept by session and rule, so it outlives a re-check."""
        return store.verdicts.override(workspace_id(workspace), finding_id, req.correct, req.note, req.reviewer, req.status)

    @r.post("/v1/workspaces/{workspace}/sessions/{session_id}/rules/{procedure_id}/{rule_id}/label", response_model=RuleLabelOut, dependencies=OPEN,
            tags=["review"])
    def label_rule(workspace: str, session_id: str, procedure_id: str, rule_id: str, req: RuleLabelIn) -> dict:
        """Give one rule of a checked session its right status, with or without a finding: a wrong status, or a
        mistake the checker missed. On a rule with a finding it's a call on the finding, like an override (a status
        that isn't a finding suppresses it). A missed mistake is stored, shown and used to calibrate; it doesn't add a
        finding, so Insights keeps counting what the checker found. Kept by session and rule; the latest call wins."""
        return store.labels.label(workspace_id(workspace), session_id, procedure_id, rule_id, req.status, req.note, req.reviewer, req.source)

    @r.get("/v1/workspaces/{workspace}/spot-checks", response_model=SpotCheckResponse, dependencies=OPEN, tags=["review"])
    def spot_checks(page: PageRequest, workspace: str, include_choices: bool = False, agent: str | None = None, procedure: str | None = None, rule: str | None = None,
                    since: datetime | None = Query(None, description="Sessions started at or after."), until: datetime | None = None,
                    why: SpotCheckWhy | None = Query(None, description="Why it was picked."), sort: Literal["value", "newest"] = "value") -> dict:
        """The current spot-check batch: rule results with no finding, spread across procedures and agents, close calls
        and changed decisions first. The workspace's first batch is drawn on the first visit; after that only
        `POST …/spot-checks/batches` draws one. Answer an item with its rule's `label` route (`source: spot_check`).
        Items left unanswered for 7 days expire quietly. Filters narrow `items`; the progress counts the whole batch."""
        batch = store.labels.spot_checks(workspace_id(workspace), agent=agent, procedure=procedure, rule=rule, since=since, until=until, why_=why, sort=sort)
        if include_choices:
            keys = ("agent_id", "procedure_id", "procedure_name", "rule_id", "kind", "index")
            options = dict.fromkeys(tuple(row[k] for k in keys) for row in batch["items"])
            batch["choices"] = [dict(zip(keys, option)) for option in options]
        return {**batch, "items": page.slice(batch["items"])}

    @r.post("/v1/workspaces/{workspace}/spot-checks/batches", response_model=SpotCheckResponse, dependencies=OPEN, tags=["review"])
    def draw_spot_checks(workspace: str, req: SpotCheckDrawIn | None = None) -> dict:
        """Draw a new batch ("give me more"): it replaces the current one. Nothing already drawn or labeled is drawn again."""
        return store.labels.draw(workspace_id(workspace), (req or SpotCheckDrawIn()).size)

    @r.get("/v1/workspaces/{workspace}/spot-checks/settings", response_model=SpotCheckSettings, dependencies=OPEN, tags=["review"])
    def get_spot_check_settings(workspace: str) -> dict:
        return store.labels.settings(workspace_id(workspace))

    @r.put("/v1/workspaces/{workspace}/spot-checks/settings", response_model=SpotCheckSettings, dependencies=OPEN, tags=["review"])
    def set_spot_check_settings(workspace: str, req: SpotCheckSettingsIn) -> dict:
        """How many rule results a batch draws (1 to 200; null for the default, 25)."""
        return store.labels.set_batch(workspace_id(workspace), req.batch)

    @r.get("/v1/workspaces/{workspace}/patterns/{pattern_id}/regression", dependencies=OPEN, tags=["review"], response_class=Response,
           responses={200: {"content": {"application/x-ndjson": {}}, "description": "One JSON object per line."}})
    def export_regression(workspace: str, pattern_id: str) -> Response:
        """The pattern's sessions as regression cases, as JSON Lines: per finding, the session, its transcript
        (`transcript_ref`), the rule, and what should happen once it's fixed. `expect: agent` (a `real` mistake):
        replay the conversation against the fixed instructions; the agent should pass the rule (`expected_status`).
        `expect: checker` (acceptable, sop_wrong, checker_wrong, or a finding overridden as wrong): re-check this
        transcript; the rule should come out `expected_status`. Needs a verdict."""
        rows = store.verdicts.regression(workspace_id(workspace), pattern_id)
        body = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        return Response(body, media_type="application/x-ndjson", headers={"Content-Disposition": f'attachment; filename="regression-{pattern_id}.jsonl"'})

    @r.post("/v1/workspaces/{workspace}/calibrate", response_model=CalibrateOut, dependencies=OPEN, tags=["review"])
    def calibrate(workspace: str, req: CalibrateIn | None = None) -> dict:
        """Fit each procedure's check thresholds to the workspace's labels (verdicts, overrides, corrections and spot
        checks), as a job, and
        return per rule the threshold before and after, and the labels used. A procedure below the minimums (5 labeled
        sessions, a rule with 3 labeled failures) is refused, with the reason. `dry_run` doesn't save. 409 while the
        workspace's analysis is paused."""
        req = req or CalibrateIn()
        store.analysis.require_running(workspace_id(workspace))
        return jobs.calibrate(CalibrateRef(workspace_id=workspace_id(workspace), procedure_id=req.procedure, dry_run=req.dry_run))

    return r
