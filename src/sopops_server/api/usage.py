"""Model spend: what model calls cost, by purpose, model and day, and the price table it's estimated with. And how
many calls a workspace sent in a period. And what the server's extensions add: features, notices, settings pages and
where a new team goes first."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone

from fastapi import APIRouter, Query, Request

from .. import extensions
from ..errors import workspace_id
from ..insights import MAX_WINDOW, BadFilter, Filters
from ..schemas import CallsResponse, FeaturesOut, IntentIn, IntentOut, NoticesOut, PricesResponse, SettingsSectionsOut, UsageResponse
from ..store import Store
from ..urls import public_url
from ..usage import price_table
from .deps import OPEN
from .pagination import PageRequest


def _utc(at: datetime) -> datetime:
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _month_start(at: datetime) -> datetime:
    return at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _next_month(at: datetime) -> datetime:
    """The start of the UTC month after the one `at` is in."""
    m = _month_start(at)
    return m.replace(year=m.year + 1, month=1) if m.month == 12 else m.replace(month=m.month + 1)


def router(store: Store) -> APIRouter:
    r = APIRouter()

    @r.get("/v1/workspaces/{workspace}/usage", response_model=UsageResponse, dependencies=OPEN, tags=["usage"])
    def model_usage(workspace: str, window: str | None = Query(None, description="24h, 7d, 30d, 90d or 365d, ending now (default 7d). Ignored when `start` is given."),
                    start: datetime | None = None, end: datetime | None = None) -> dict:
        """Model calls in the window, by when they were made: totals, by purpose and by model, the cost per session, and a
        series per UTC day. Costs are estimates from the price table (`GET /v1/model-prices`); prompts aren't stored."""
        return store.usage.window(Filters.make(workspace_id(workspace), window, start, end))

    @r.get("/v1/workspaces/{workspace}/usage/calls", response_model=CallsResponse, dependencies=OPEN, tags=["usage"])
    def call_usage(workspace: str, start: datetime | None = Query(None, description="Default: the start of this UTC month."),
                   end: datetime | None = Query(None, description="Exclusive. Default: the start of the UTC month after `start`'s.")) -> dict:
        """Calls in a period: sessions received in full (posted whole, or streamed and closed) that started in
        [start, end), in total and per UTC day. At most 366 days."""
        s = _utc(start) if start else _month_start(datetime.now(timezone.utc))
        e = _utc(end) if end else _next_month(s)
        if e <= s:
            raise BadFilter("end must be after start")
        if e - s > MAX_WINDOW:
            raise BadFilter("the period can be at most 366 days")
        return store.usage.calls(workspace_id(workspace), s, e)

    @r.get("/v1/model-prices", response_model=PricesResponse, dependencies=OPEN, tags=["usage"])
    def model_prices(page: PageRequest, workspace: str | None = Query(None, description="The team, whose own models apply over the deployment's.")) -> dict:
        """The price table in use (defaults, and SOPOPS_MODEL_PRICES), and the price each configured model gets."""
        result = price_table(store.ai_keys.ai(workspace_id(workspace)) if workspace else None)
        return {**result, "prices": page.slice(result["prices"])}

    @r.get("/v1/features", response_model=FeaturesOut, tags=["usage"])
    def server_features(request: Request) -> dict:
        """Features this server adds beyond open-source sopops, from its extensions (`fine_tune` on hosted sopops)."""
        return {"features": sorted(getattr(request.app.state, "sopops_features", set()))}

    @r.get("/v1/workspaces/{workspace}/notices", response_model=NoticesOut, tags=["usage"])
    def list_notices(workspace: str) -> dict:
        """What this server's extensions want the workspace's members to see: banners (`info`, `warning`) and dialogs
        (`blocking`). None on open-source sopops."""
        return {"notices": [asdict(n) for n in extensions.notices(workspace_id(workspace))]}

    @r.get("/v1/workspaces/{workspace}/settings/sections", response_model=SettingsSectionsOut, tags=["usage"])
    def list_settings_sections(workspace: str) -> dict:
        """Pages this server's extensions add to the workspace's Settings. None on open-source sopops."""
        return {"sections": [asdict(s) for s in extensions.settings_sections(workspace_id(workspace))]}

    @r.post("/v1/workspaces/{workspace}/intent", response_model=IntentOut, tags=["usage"])
    def follow_intent(workspace: str, req: IntentIn, request: Request) -> dict:
        """Where to send a new team's owner first, for the `?intent=` they signed up with: a URL from this server's
        extensions, or none to go on with setup (always none on open-source sopops)."""
        return {"url": extensions.follow_intent(workspace_id(workspace), req.intent, public_url(request) + req.next)}

    return r
