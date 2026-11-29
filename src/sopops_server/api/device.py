"""Device sign-in (`/v1/auth/device`, RFC 8628): an agent gets a workspace token by having a person approve it on the
app's `/device` page. The flow is in `sopops_server.device`; this is its HTTP side.

The agent's two routes are open (it has nothing to sign in with yet) and take JSON only. The person's three need a
login session and, like every cookie-authenticated write, the CSRF header; the workspace comes in the body, so they
check it themselves with the rule `create_token` uses (`access.may_make_tokens`).
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import urls
from ..auth import access, mode
from ..auth.service import Accounts, TooManyTries
from ..device import SCOPES, TTL, DeviceAuth, DeviceError, show_code
from ..schemas.device import (DeviceApproveIn, DeviceCodeIn, DeviceDecided, DeviceError as DeviceErrorOut, DeviceInfo, DeviceStarted,
                              DeviceStartIn, DeviceTokenIn, DeviceTokenOut)
from ..store import Store
from ..tokens import Forbidden, Unauthorized
from .auth import client_ip, too_many_tries

log = logging.getLogger("sopops.auth")

DEVICE_PAGE = "/device"
POLL_ERRORS = {400: {"model": DeviceErrorOut, "description": "No token (yet): `error` says why and `detail` what to do. "
                                                              "`authorization_pending` and `slow_down` carry `interval`."}}


def router(store: Store, accounts: Accounts) -> APIRouter:
    r = APIRouter(tags=["auth"])
    flow = DeviceAuth(store)

    def person(request: Request):
        """Who's approving: the signed-in user (None with sign-in off, where anyone may)."""
        cur = access.signed_in(request)
        if cur is None and mode.required():
            raise Unauthorized("sign in first")
        return cur

    def choices(cur) -> list[dict]:
        if not mode.required():
            return [{"workspace": w["workspace"], "org_name": None} for w in store.workspaces()]
        orgs = {o.id: o.name for o in accounts.orgs(list(cur.memberships))}
        return [{"workspace": w["workspace"], "org_name": orgs.get(org)} for org in cur.memberships for w in store.workspaces(org)]

    @r.post("/v1/auth/device", response_model=DeviceStarted, responses={429: {"description": "Too many started from this client; see Retry-After."}})
    def device_start(request: Request, req: DeviceStartIn | None = None) -> dict:
        """Start a device sign-in: how an agent gets a workspace token without a browser of its own.

        Show the person `verification_uri_complete` (or `verification_uri` and `user_code`). They sign in to sopops
        there (making an account if they need one), check the code matches, pick a workspace and approve. Meanwhile
        poll `POST /v1/auth/device/token` with `device_code` every `interval` seconds; it answers with the token once
        they approve. The codes last 10 minutes. 10 starts per client in 15 minutes, then 429."""
        try:
            row, device_code = flow.start((req or DeviceStartIn()).client_name, client_ip(request))
        except TooManyTries as e:
            raise too_many_tries(e) from None
        page = urls.public_url(request) + DEVICE_PAGE
        code = show_code(row.user_code)
        return {"device_code": device_code, "user_code": code, "verification_uri": page, "verification_uri_complete": f"{page}?code={code}",
                "interval": row.interval, "expires_in": int(TTL.total_seconds())}

    @r.post("/v1/auth/device/token", response_model=DeviceTokenOut, responses=POLL_ERRORS)
    def device_token(req: DeviceTokenIn, request: Request) -> dict | JSONResponse:
        """Poll a device sign-in. Once the person approves: a new workspace token with the `ingest` scope, shown once,
        and the workspace's API address to send sessions to (`api_url`, the `SOPOPS_URL` that Settings › Access shows).
        The device code is used up then. Until then, 400 with `error`: `authorization_pending` (wait `interval`
        seconds and poll again), `slow_down` (polled too soon; the new `interval` is longer), `expired_token`,
        `access_denied` or `invalid_grant` (unknown or used already). The token is named after `client_name` and
        revoked in Settings › Access like any other."""
        try:
            row, made = flow.poll(req.device_code)
        except DeviceError as e:
            body = {"error": e.error, "detail": e.detail, "interval": e.interval}
            headers = {"Retry-After": str(e.interval)} if e.interval else None
            return JSONResponse(status_code=400, content=body, headers=headers)
        log.info("device sign-in %s got token %s for workspace %s", row.id, made["id"], made["workspace"])
        return {"token": made["token"], "scopes": made["scopes"], "workspace": made["workspace"],
                "api_url": f"{urls.public_api_url(request)}/v1/workspaces/{quote(made['workspace'], safe='')}"}

    @r.post("/v1/auth/device/lookup", response_model=DeviceInfo, responses={404: {"description": "No device sign-in is waiting with that code."}})
    def device_lookup(req: DeviceCodeIn, request: Request) -> dict:
        """The device sign-in waiting with this code, for the approval page: what the agent called itself, when the
        code expires, what the token could do, and the workspaces you can make tokens in."""
        cur = person(request)
        row = flow.pending(req.user_code)
        return {"user_code": show_code(row.user_code), "client_name": row.client_name, "expires_at": row.expires_at, "scopes": SCOPES,
                "workspaces": choices(cur)}

    @r.post("/v1/auth/device/approve", response_model=DeviceDecided, responses={403: {"description": "You can't make tokens in that workspace."},
                                                                               404: {"description": "No device sign-in is waiting with that code."}})
    def device_approve(req: DeviceApproveIn, request: Request) -> dict:
        """Approve a device sign-in for a workspace you can make tokens in. The agent's next poll gets the token, which
        is made in your name."""
        cur = person(request)
        if accounts.workspace_org(req.workspace) is None:
            raise HTTPException(404, f"no workspace '{req.workspace}'")
        if not access.may_make_tokens(accounts, cur, req.workspace):
            raise Forbidden(f"you can't make tokens in workspace '{req.workspace}'. Pick one of your team's")
        row = flow.decide(req.user_code, True, cur.user.id if cur else None, req.workspace)
        log.info("user %s approved device sign-in %s for workspace %s", cur.user.id if cur else "-", row.id, req.workspace)
        return {"status": "approved", "client_name": row.client_name, "workspace": row.workspace}

    @r.post("/v1/auth/device/deny", response_model=DeviceDecided, responses={404: {"description": "No device sign-in is waiting with that code."}})
    def device_deny(req: DeviceCodeIn, request: Request) -> dict:
        """Deny a device sign-in: the agent's next poll answers `access_denied`, and the code is done."""
        cur = person(request)
        row = flow.decide(req.user_code, False, cur.user.id if cur else None)
        log.info("user %s denied device sign-in %s", cur.user.id if cur else "-", row.id)
        return {"status": "denied", "client_name": row.client_name, "workspace": None}

    return r

