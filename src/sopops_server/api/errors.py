"""Exceptions from the layers below, as HTTP responses.

Errors are written for whoever reads them next, often an agent deciding what to do: each says what to change, or that
nothing in the request needs to. A path no route answers is a 404 that lists the closest endpoints and where the API
is described; a known path with the wrong method is a 405 with the methods it takes; a request that doesn't match the
schema is a 422 naming each field; a limit is a 429 with Retry-After.
"""

from __future__ import annotations

import difflib
import os
import re

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import forms, urls
from ..auth import access
from ..errors import Ambiguous, Conflict, InvalidValue, NotFound
from ..github import GitHubError
from ..insights import BadFilter
from ..sessions import BadCursor
from ..sop import Invalid, SopUnavailable
from ..tokens import Forbidden, Unauthorized

DOCS_URL = "https://sopops.dev/docs/api/index.md"
NEAREST = 5
_PARAM = re.compile(r"\{[^}]+\}")
_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}

# Write routes that are safe to resend, and why: said in their errors, so a client retrying after one doesn't worry
# about duplicates.
IDEMPOTENT = {
    "ingest_session": "Resending is safe: ingest is an idempotent upsert on (platform, external_id).",
    "open_session": "Resending is safe: opening is idempotent on (platform, external_id).",
    "append_session_events": "Resending is safe: an event whose `seq` was already received is ignored.",
    "close_session": "Resending is safe: closing a session that isn't open leaves it as it is.",
    "otel_traces": "Resending is safe: OTLP span and event ids deduplicate the session events.",
    "otel_logs": "Resending is safe: OTLP trace, span and timestamps deduplicate the session events.",
}


def _route_path(request: Request) -> str:
    """The path routes match against: the request's, without the prefix a proxy or the layout put on it."""
    path, root = request.scope.get("path", ""), request.scope.get("root_path", "")
    return (path[len(root):] or "/") if root and urls.has_prefix(path, root) else path


def _api_routes(request: Request) -> dict[str, list[str]]:
    """The API's endpoints, from its OpenAPI spec (built once, then cached): each path template and its methods."""
    paths = request.app.openapi().get("paths", {})
    return {path: sorted(m.upper() for m in ops if m.upper() in _METHODS) for path, ops in paths.items()}


def _matches(template: str, path: str) -> bool:
    """Whether `path` is one of `template`'s. The spec drops a parameter's `:path` convertor, so a parameter that
    takes slashes is recognized by its usual name."""
    parts = re.split(r"(\{[^}]+\})", template)
    pattern = "".join((".+" if p in ("{path}", "{file_path}") else "[^/]+") if _PARAM.fullmatch(p) else re.escape(p) for p in parts)
    return re.fullmatch(pattern, path) is not None


def _similarity(path: str, template: str) -> float:
    """How close `path` is to a route's `template`, with the template's parameters filled in from `path` where it
    has a segment in the same place, so `/v1/workspaces/demo/sesions` is close to `/v1/workspaces/{workspace}/sessions`."""
    got, want = path.strip("/").split("/"), template.strip("/").split("/")
    filled = [got[i] if _PARAM.fullmatch(seg) and i < len(got) else seg for i, seg in enumerate(want)]
    return difflib.SequenceMatcher(None, "/".join(got), "/".join(filled)).ratio()


def _api_base(request: Request) -> str:
    """Where this caller reaches the API: SOPOPS_PUBLIC_API_URL (or SOPOPS_PUBLIC_URL), else this request's origin
    under the prefix it came in with (`/api` behind sopops.dev's router)."""
    if os.environ.get(urls.PUBLIC_API_URL_ENV, "").strip() or os.environ.get(urls.PUBLIC_URL_ENV, "").strip():
        return urls.public_api_url(request)
    return f"{request.url.scheme}://{request.url.netloc}{urls.root_prefix(request) or urls.layout(request).api}"


def _openapi_url(request: Request) -> str:
    return _api_base(request) + (request.app.openapi_url or "/openapi.json")


def route_miss(request: Request) -> JSONResponse:
    """The answer for a request no API route took: 405 with the methods its path takes, if a route has that path;
    otherwise 404 with the nearest endpoints, the docs and the spec."""
    path, method = _route_path(request), request.method
    routes = _api_routes(request)
    allowed = sorted({m for template, methods in routes.items() if _matches(template, path) for m in methods})
    shown = request.url.path
    if allowed and method not in allowed:
        return JSONResponse(status_code=405, headers={"Allow": ", ".join(allowed)}, content={
            "error": "method_not_allowed",
            "detail": f"{shown} doesn't take {method}. Send it as {' or '.join(allowed)}.",
            "allowed_methods": allowed,
            "docs": DOCS_URL,
            "openapi": _openapi_url(request),
        })
    base = _api_base(request)
    ranked = sorted(routes, key=lambda t: _similarity(path, t), reverse=True)[:NEAREST]
    nearest = [{"methods": routes[t], "path": t, "url": base + t} for t in ranked]
    return JSONResponse(status_code=404, content={
        "error": "no_such_endpoint",
        "detail": f"No API endpoint at {method} {shown}. Use one of the nearest endpoints below, or look the operation "
                  f"up in the docs or the OpenAPI spec.",
        "nearest": nearest,
        "docs": DOCS_URL,
        "openapi": _openapi_url(request),
    })


def _field(loc) -> str:
    return ".".join(str(p) for p in loc) or "request"


def register(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Routing's own misses: no route at all (404 with no route picked), or a route with this path but not this
        # method (405; the UI's catch-all takes GET only, so a POST to an unknown path lands here too).
        unrouted = exc.status_code == 404 and exc.detail == "Not Found" and request.scope.get("route") is None
        if unrouted or exc.status_code == 405:
            return route_miss(request)
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = jsonable_encoder(exc.errors())
        fields = "; ".join(f"{_field(e.get('loc', ()))}: {e.get('msg', 'invalid')}" for e in errors[:10])
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        message = f"The request doesn't match what {request.method} {request.url.path} takes. Change these and resend: {fields}{more}."
        if note := IDEMPOTENT.get(getattr(request.scope.get("route"), "name", "")):
            message += " " + note
        return JSONResponse(status_code=422, content={
            "error": "invalid_request", "message": message, "detail": errors, "openapi": _openapi_url(request)})

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception) -> JSONResponse:
        # Logged by the server's error middleware as always; this only shapes the answer.
        detail = "sopops failed on its side; nothing in the request needs to change. Try again in a few seconds."
        if note := IDEMPOTENT.get(getattr(request.scope.get("route"), "name", "")):
            detail += " " + note
        return JSONResponse(status_code=500, content={"error": "internal_error", "detail": detail})

    @app.exception_handler(Invalid)
    def _invalid(_, exc: Invalid) -> JSONResponse:
        return JSONResponse(status_code=422, content={"valid": False, "issues": [forms.locate(i).to_dict() for i in exc.issues]})

    @app.exception_handler(NotFound)
    def _not_found(_, exc: NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc) or "not found"})

    @app.exception_handler(Conflict)
    def _conflict(_, exc: Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(InvalidValue)
    def _invalid_value(_, exc: InvalidValue) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(Ambiguous)
    def _ambiguous(_, exc: Ambiguous) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(SopUnavailable)
    def _sop_unavailable(_, exc: SopUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(Unauthorized)
    def _unauthorized(request: Request, exc: Unauthorized) -> JSONResponse:
        out = JSONResponse(status_code=401, content={"detail": str(exc)}, headers={"WWW-Authenticate": "Bearer"})
        if getattr(request.state, "stale_login", False) and access.SIGNED_IN_COOKIE in request.cookies:
            access.clear_signed_in_cookie(out, request)  # the session is gone, so the landing page shouldn't say "Open app"
        return out

    @app.exception_handler(Forbidden)
    def _forbidden(_, exc: Forbidden) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.exception_handler(BadCursor)
    def _bad_cursor(_, exc: BadCursor) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(BadFilter)
    def _bad_filter(_, exc: BadFilter) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(GitHubError)
    def _github(_, exc: GitHubError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.status == 429 and exc.retry_after else None
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)}, headers=headers)
