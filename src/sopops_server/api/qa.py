"""Simplified QA mode endpoints: workspace UI mode switching and 1-screen Connect."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter

from ..errors import workspace_id
from ..schemas.qa import ConnectOtelIn, ConnectOtelOut, UiModeIn, UiModeOut
from ..store import Store
from ..tokens import INGEST
from .deps import OPEN


def router(store: Store) -> APIRouter:
    r = APIRouter()

    @r.patch("/v1/workspaces/{workspace}/ui-mode", response_model=UiModeOut, dependencies=OPEN, tags=["config"])
    def set_ui_mode(workspace: str, req: UiModeIn) -> dict:
        """Switch a workspace between `qa`, `studio` and `classic` modes. Reversible, with no data migration."""
        return store.set_ui_mode(workspace, req.ui_mode)

    @r.post("/v1/workspaces/{workspace}/connect/otel", response_model=ConnectOtelOut, dependencies=OPEN, tags=["capture"])
    def connect_otel(workspace: str, req: ConnectOtelIn | None = None) -> dict:
        """Set up OpenTelemetry ingest for a workspace: record `prompt_source = 'otel_span'` and return an active
        `ingest` token (minting one if none is active, or when `create_new_token` is true)."""
        ws = workspace_id(workspace)
        body = req or ConnectOtelIn()
        store.set_prompt_source(ws, "otel_span", primary_platform=body.platform)

        now = datetime.now(timezone.utc)
        active = [
            t for t in store.tokens.list(ws)
            if t.get("revoked_at") is None
            and (t.get("expires_at") is None or t["expires_at"] > now)
            and INGEST in (t.get("scopes") or [])
        ]

        endpoint_path = f"/v1/workspaces/{ws}/otel"
        if active and not body.create_new_token:
            return {
                "workspace": ws,
                "endpoint_path": endpoint_path,
                "prompt_source": "otel_span",
                "token_prefix": active[0]["prefix"],
                "token": None,
                "has_existing_token": True,
            }

        created = store.tokens.create(ws, [INGEST], name="OpenTelemetry ingest")
        return {
            "workspace": ws,
            "endpoint_path": endpoint_path,
            "prompt_source": "otel_span",
            "token_prefix": created["prefix"],
            "token": created["token"],
            "has_existing_token": False,
        }

    return r
