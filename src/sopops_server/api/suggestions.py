"""Suggestions: procedure edits proposed from a pattern's verdict, checked with sop; apply as a draft or a pull request."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Query, Response

from ..errors import workspace_id
from ..jobs import Jobs
from ..pipeline.types import SuggestRef
from ..schemas import ApplyIn, DismissIn, RewriteIn, SuggestIn, SuggestionDetail, SuggestionsResponse, SuggestionStatus
from ..store import Store
from .deps import OPEN
from .pagination import PageRequest


def router(store: Store, jobs: Jobs) -> APIRouter:
    r = APIRouter()

    @r.get("/v1/workspaces/{workspace}/suggestions", response_model=SuggestionsResponse, dependencies=OPEN, tags=["suggestions"])
    def list_suggestions(page: PageRequest, workspace: str, status: list[SuggestionStatus] | None = Query(None)) -> dict:
        """Newest first."""
        ws = workspace_id(workspace)
        rows = store.suggestions.list(ws, status, offset=page.offset, limit=page.lookahead)
        total = len(rows) if not page.offset and page.limit is None else store.suggestions.count(ws, status)
        if page.total is not None:
            page.total.value = total
        return {"items": page.finish(rows), "total": total}

    @r.get("/v1/workspaces/{workspace}/suggestions/{suggestion_id}", response_model=SuggestionDetail, dependencies=OPEN, tags=["suggestions"])
    def get_suggestion(workspace: str, suggestion_id: str) -> dict:
        """The file before and after, the rationale, and the plan: each agent whose instructions change, with a diff."""
        return store.suggestions.get(workspace_id(workspace), suggestion_id)

    @r.post("/v1/workspaces/{workspace}/patterns/{pattern_id}/suggest", response_model=SuggestionDetail, dependencies=OPEN, tags=["suggestions"])
    def suggest_edit(workspace: str, pattern_id: str, background: BackgroundTasks, req: SuggestIn | None = None) -> dict:
        """(Re)generate a suggestion for the pattern's current verdict (real, acceptable or sop_wrong), with what the
        reviewer asked it to do (`guidance`). It comes back `generating`; the model and sop run as a job. 409 while the
        workspace's analysis is paused."""
        ws = workspace_id(workspace)
        store.analysis.require_running(ws)
        s = store.suggestions.create(ws, pattern_id, guidance=(req or SuggestIn()).guidance)
        if jobs.suggest(SuggestRef(workspace_id=ws, suggestion_id=s["suggestion_id"]), background) == "inline":
            return store.suggestions.get(ws, s["suggestion_id"])
        return s

    @r.post("/v1/workspaces/{workspace}/suggestions/{suggestion_id}/apply", response_model=SuggestionDetail, dependencies=OPEN, tags=["suggestions"])
    def apply_suggestion(workspace: str, suggestion_id: str, req: ApplyIn | None = None) -> dict:
        """A pull request when the workspace has a repo connection (`pr_open`), else a draft edit of the procedure
        (`applied`; it shows in Unpublished changes). When the procedure changed since the suggestion was written, the
        edit is merged into it (`merged_into_version`). 409 unless it's proposed and not in conflict (`freshness`)."""
        return store.suggestions.apply(workspace_id(workspace), suggestion_id, (req or ApplyIn()).reviewer)

    @r.post("/v1/workspaces/{workspace}/suggestions/{suggestion_id}/rewrite", response_model=SuggestionDetail, dependencies=OPEN, tags=["suggestions"])
    def rewrite_suggestion(workspace: str, suggestion_id: str, background: BackgroundTasks, req: RewriteIn | None = None) -> dict:
        """Write a proposed suggestion again against the procedure as it is now, keeping the edits made since it was
        written. Returns the new suggestion (`generating`, `rewrite_of` this one; the model and sop run as a job);
        this one is dismissed. 409 unless it's proposed, and while the workspace's analysis is paused."""
        ws = workspace_id(workspace)
        store.analysis.require_running(ws)
        req = req or RewriteIn()
        s = store.suggestions.rewrite(ws, suggestion_id, req.reviewer, req.guidance)
        if jobs.suggest(SuggestRef(workspace_id=ws, suggestion_id=s["suggestion_id"]), background) == "inline":
            return store.suggestions.get(ws, s["suggestion_id"])
        return s

    @r.post("/v1/workspaces/{workspace}/suggestions/{suggestion_id}/dismiss", response_model=SuggestionDetail, dependencies=OPEN, tags=["suggestions"])
    def dismiss_suggestion(workspace: str, suggestion_id: str, req: DismissIn | None = None) -> dict:
        req = req or DismissIn()
        return store.suggestions.dismiss(workspace_id(workspace), suggestion_id, req.note, req.reviewer)

    @r.delete("/v1/workspaces/{workspace}/suggestions/{suggestion_id}", status_code=204, dependencies=OPEN, tags=["suggestions"])
    def delete_suggestion(workspace: str, suggestion_id: str) -> Response:
        """Permanently delete a proposed fix. Other statuses return 409."""
        store.suggestions.delete(workspace_id(workspace), suggestion_id)
        return Response(status_code=204)

    return r
