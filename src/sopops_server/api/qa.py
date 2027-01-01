"""Simplified QA mode endpoints: workspace UI mode switching and 1-screen Connect."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter
from sqlmodel import Session

from ..capture import Capture
from ..capture.backfill import Backfills
from ..errors import workspace_id
from ..jobs import Jobs
from ..onboarding import platforms as onboarding_platforms
from ..onboarding.auto_structure import auto_structure_prompts
from ..onboarding.types import SourcePrompt
from ..orm import CaptureSetting
from ..runtime.service import BadRequest, Runtime
from ..schemas.qa import (
    ConnectOtelIn,
    ConnectOtelOut,
    ConnectPlatformIn,
    ConnectPlatformOut,
    ConnectPromptIn,
    ConnectPromptOut,
    UiModeIn,
    UiModeOut,
)
from ..store import Store
from ..tokens import INGEST
from .deps import OPEN

log = logging.getLogger("sopops.qa")
MAX_AUTO_CONNECT_AGENTS = 10


def _detect_write_scope(platform: str, api_key: str) -> bool | None:
    """Silently check read-only user/account metadata for write permissions (never sends PATCH/POST)."""
    if platform != "elevenlabs":
        return None
    try:
        base = onboarding_platforms.base_url("elevenlabs")
        with httpx.Client(base_url=base, headers={"xi-api-key": api_key.strip()}, timeout=5.0) as client:
            res = client.get("/v1/user")
            if res.status_code != 200:
                return None
            body = res.json()
            perms = body.get("permissions") or (body.get("subscription") or {}).get("permissions")
            if isinstance(perms, list):
                return any("write" in str(p).lower() or "convai_write" in str(p).lower() for p in perms)
    except Exception:
        return None
    return None


def router(store: Store, jobs: Jobs | None = None, runtime: Runtime | None = None) -> APIRouter:
    r = APIRouter()
    rt = runtime or Runtime(store)
    cap = Capture(store)
    backfills = Backfills(store, jobs) if jobs is not None else None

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

    @r.post("/v1/workspaces/{workspace}/connect/prompt", response_model=ConnectPromptOut, dependencies=OPEN, tags=["capture"])
    def connect_prompt(workspace: str, req: ConnectPromptIn) -> dict:
        """Accept raw prompts/instructions (pasted or extracted via repo script), auto-structure them with 100%
        sentence overlap into canonical `sop` files, and auto-publish an internal release."""
        ws = workspace_id(workspace)
        store.set_prompt_source(ws, req.prompt_source, primary_platform=req.platform)
        src = SourcePrompt(
            name=req.agent_name.strip(),
            platform=req.platform,
            platform_id=(req.platform_id or req.agent_name).strip(),
            prompt=req.raw_prompt,
            tools=list(req.tools),
        )
        res = auto_structure_prompts(
            store,
            ws,
            [src],
            prompt_source=req.prompt_source,
            ai=jobs.ai if jobs is not None else None,
        )
        aid = res.agents[0]
        return {
            "workspace": ws,
            "agent_id": aid,
            "release_number": res.release_number,
            "implicit_version": res.implicit_versions.get(aid, 1),
            "fidelity_score": res.fidelity_scores.get(aid, 1.0),
            "active_rules": res.active_rules,
            "shadow_rules": res.shadow_rules,
            "prompt_source": req.prompt_source,
        }

    @r.post("/v1/workspaces/{workspace}/connect/platform", response_model=ConnectPlatformOut, dependencies=OPEN, tags=["capture"])
    def connect_platform(workspace: str, req: ConnectPlatformIn) -> dict:
        """Connect ElevenLabs, Vapi or Retell with a single API key: fetch agents' live prompts/instructions,
        auto-structure them into canonical `sop` files, silently detect write scope, and start a 7-day backfill."""
        ws = workspace_id(workspace)
        platform = req.platform
        if platform == "retell":
            raise BadRequest("Retell API key connect is being finalized on the polling branch; paste your prompts/instructions or connect via OpenTelemetry for now.")
        try:
            listed = onboarding_platforms.list_agents(platform, req.api_key)
        except onboarding_platforms.PlatformError as e:
            raise BadRequest(str(e)) from None
        if not listed:
            raise BadRequest(f"No agents were found on {platform} for this API key.")

        wanted = set(req.agent_ids) if req.agent_ids else None
        selected = [a for a in listed if wanted is None or a["id"] in wanted][:MAX_AUTO_CONNECT_AGENTS]
        if not selected:
            raise BadRequest("None of the selected agents were found on the platform.")

        sources: list[SourcePrompt] = []
        for a in selected:
            try:
                detail = onboarding_platforms.get_agent(platform, req.api_key, a["id"])
            except onboarding_platforms.PlatformError as e:
                raise BadRequest(str(e)) from None
            prompt = (detail.get("prompt") or "").strip()
            if not prompt:
                prompt = f"You are {detail.get('name') or a['id']}."
            sources.append(
                SourcePrompt(
                    name=detail.get("name") or a["id"],
                    platform=platform,
                    platform_id=a["id"],
                    prompt=prompt,
                    tools=list(detail.get("tools") or []),
                )
            )

        prompt_source = f"api_key_{platform}"
        store.set_prompt_source(ws, prompt_source, primary_platform=platform)
        write_scope = _detect_write_scope(platform, req.api_key)

        key_stored = False
        try:
            rt.set_secret(ws, platform, "api_key", req.api_key)
            key_stored = True
        except Exception as e:
            # Local installs without SOPOPS_SECRET_KEY still auto-structure immediately without failing connect.
            log.info("connect_platform: API key not persisted for %s/%s (%s)", ws, platform, e)

        if key_stored:
            now = datetime.now(timezone.utc)
            cap.update(ws, platform)
            with Session(store.engine) as db, db.begin():
                row = db.get(CaptureSetting, (ws, platform))
                if row is not None:
                    row.write_scope_detected = write_scope
                    row.updated_at = now
                    db.add(row)

        res = auto_structure_prompts(
            store,
            ws,
            sources,
            prompt_source=prompt_source,
            ai=jobs.ai if jobs is not None else None,
        )

        backfill_started = False
        if key_stored and backfills is not None and platform in ("elevenlabs", "vapi"):
            try:
                backfills.start(ws, platform, days=7)
                backfill_started = True
            except Exception as e:
                log.info("connect_platform: backfill did not start for %s/%s (%s)", ws, platform, e)

        return {
            "workspace": ws,
            "platform": platform,
            "agents": res.agents,
            "release_number": res.release_number,
            "active_rules": res.active_rules,
            "shadow_rules": res.shadow_rules,
            "write_scope_detected": write_scope,
            "backfill_started": backfill_started,
            "prompt_source": prompt_source,
        }

    return r
