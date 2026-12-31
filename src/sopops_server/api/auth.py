"""Sign-in (`/v1/auth`), and the org you're working in with its members and invites (`/v1/org`).

The browser signs in at `/v1/auth/login/<provider>`, which sends it to GitHub or Google with `state` and a PKCE code
challenge, kept with the code verifier in a short-lived HttpOnly cookie. The provider sends it back to
`/v1/auth/callback/<provider>`, which checks `state`, trades the code for the profile and starts a login session. The
callback URL is the API's public address plus that path (`sopops_server.urls`: SOPOPS_PUBLIC_API_URL, else
SOPOPS_PUBLIC_URL, else this request's own address), and the pages it sends people back to are under the UI's.

Passwords (`sopops_server.auth.password`): `POST /v1/auth/password/login` signs in. On a fresh install,
`/v1/auth/password/first-account` makes the owner. With SOPOPS_OPEN_SIGNUP on, `/v1/auth/sign-up` makes an account and a
new team it owns. `/v1/auth/invites/join` accepts an invite by making an account with a
password. Links that set a password (`<sopops>/set-password#<token>`) come from an owner or admin
(`/v1/org/members/<id>/password-link`) or from `sopops reset-password`, and the page posts the token to
`/v1/auth/password/set`. These routes are open, like the rest of signing in, and take JSON only:
another site can't make a browser send JSON here without CORS, which sopops doesn't allow by default.

Invite links carry their token after `#`, so it never reaches the server's access log; the page posts it here.
sopops never sends email: whoever invites someone gets the link back to send them.

A team's join link (`<sopops>/join#<token>`, made at `/v1/org/join-link`) isn't tied to an email: the page looks it up
at `/v1/auth/join/lookup`, then makes an account and joins at `/v1/auth/join`, or, signed in, joins at
`/v1/auth/join/accept`.

Setting up: `/v1/org/setup` names the team and makes its first workspace, and `/v1/org/platforms` sets its primary call
platform (with sign-in off, the first org's).

**When a login provider owns the teams** and sopops can reach its API (`providers.LoginProvider.manages_teams`), the
same routes do the same jobs through it instead: `/v1/orgs` makes the team there and mirrors it back, and the invite
routes send, list and withdraw the provider's invites rather than sopops's, so the person gets the provider's email
and lands in the right team. Nothing about that reaches the screen: a sopops form names the team and a sopops list
shows who's waiting. Everything here is somebody else's server, so every call is wrapped: a refusal or a timeout is
one plain sentence and a 502, never a 500, and the detail goes to the log. A provider that doesn't own the teams, or
one with no API credentials set here, keeps sopops's own invites and join links exactly as they were.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from .. import urls
from ..auth import access, demo, mode, providers
from ..auth.service import (INVITE_DAYS, MANAGERS, SESSION_DAYS, Accounts, Current, LinkInvalid, Refused, TooManyTries, WrongPassword,
                             check_role, clean_email)
from ..orm import Org
from ..schemas.auth import (
    AddPeopleIn,
    AuthState,
    FirstAccountIn,
    InviteCreated,
    InviteIn,
    InviteInfo,
    InviteOut,
    InviteJoinIn,
    InviteTokenIn,
    JoinIn,
    JoinInfo,
    JoinLinkCreated,
    JoinLinkIn,
    JoinLinkOut,
    JoinTokenIn,
    MemberOut,
    OrgIn,
    OrgOut,
    PasswordChangeIn,
    PasswordLinkCreated,
    PasswordLinkInfo,
    PasswordLinkTokenIn,
    PasswordLoginIn,
    PasswordSetIn,
    PersonAdded,
    PlatformsIn,
    PlatformsOut,
    RoleIn,
    SetUpIn,
    SetUpOut,
    SignedIn,
    SignUpIn,
    TeamIn,
    SwitchOrgIn,
)
from ..tokens import Forbidden, Unauthorized
from .pagination import PageRequest

log = logging.getLogger("sopops.auth")

PUBLIC_URL_ENV = urls.PUBLIC_URL_ENV
OAUTH_COOKIE = "sopops_oauth"
OAUTH_COOKIE_PATH = "/v1/auth/callback"
OAUTH_TTL_S = 600
SESSION_MAX_AGE = SESSION_DAYS * 24 * 3600
SIGNED_UP_HEADER, SIGNED_UP_GOAL = "x-wake-goal", "main_thing_done"

public_url = urls.public_url  # where people reach the UI: the links sopops sends


def callback_url(request: Request, provider: str) -> str:
    return f"{urls.public_api_url(request)}/v1/auth/callback/{provider}"


def oauth_cookie_path(request: Request) -> str:
    """The callback's path as the browser sees it, so the flow's cookie goes there and nowhere else."""
    return urls.api_path(request, OAUTH_COOKIE_PATH)


def login_url(request: Request, provider: str) -> str:
    """Where to start signing in with this provider. A provider that owns the teams takes it as the address to send
    somebody back to once they've made one there, so the new team is mirrored on the way back in."""
    return f"{urls.public_api_url(request)}/v1/auth/login/{provider}"


def set_password_url(public: str, token: str) -> str:
    return f"{public}/set-password#{token}"


def team_maker() -> providers.LoginProvider | None:
    """The provider new teams are made at, if one owns them here and sopops can reach its API. None otherwise, and
    then a new team is sopops's own, as it has always been."""
    return next((p for p in providers.configured() if p.owns_teams and p.manages_teams()), None)


def team_provider(org: Org) -> tuple[providers.LoginProvider, str] | None:
    """The provider that owns this team and the team's id there, from `orgs.external_id` (`<provider>:<their id>`).

    None for a team made in sopops, for one mirrored from a provider this deployment no longer offers, and for one
    whose provider has no API credentials here: in all three sopops's own invites are still the way, so nothing
    breaks by taking the key out again."""
    provider, _, id = (org.external_id or "").partition(":")
    p = providers.get(provider) if provider and id else None
    return (p, id) if p is not None and p.owns_teams and p.manages_teams() else None


def too_many_tries(e: TooManyTries) -> HTTPException:
    """429 with Retry-After: the seconds until every try that counted is out of the window."""
    return HTTPException(429, str(e), headers={"Retry-After": str(e.retry_after)})


def refused(e: providers.ProviderError) -> HTTPException:
    """A provider's refusal as an answer worth showing: its message, already written for the person, and 502,
    because what went wrong is upstream of sopops. The provider logged what actually happened."""
    return HTTPException(502, str(e))


def their_invite(i: providers.ProviderInvite) -> dict:
    """One of the provider's pending invites as sopops's, for the same list. Its address is its id: that's what
    withdraws it there. Timestamps the provider doesn't give fall back to sopops's own answer for "about now"."""
    now = datetime.now(timezone.utc)
    return {"id": i.email, "email": i.email, "role": i.role, "created_at": i.created_at or now,
            "expires_at": i.expires_at or now + timedelta(days=INVITE_DAYS)}


def join_url(public: str, token: str) -> str:
    return f"{public}/join#{token}"


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def browser_sign_up(request: Request) -> str:
    """Where a person makes an account, for a sopops whose sign-up happens at a provider's page (an agent can't fill it
    in): the start of that flow and what comes after. Empty when no provider signs people in that way."""
    p = next((p for p in providers.configured() if p.redirects), None)
    if p is None:
        return ""
    return (f". Accounts here are made in a browser: a person opens {login_url(request, p.id)} to sign up (the provider "
            "verifies their email), then makes an API token for the workspace in Settings › Access")


def mark_signed_up(response: Response) -> None:
    """Say on this response that it made an account, as `x-wake-goal: main_thing_done`. An analytics proxy in front
    of the server (sopops.dev's edge Worker) counts it as a sign-up and strips it; nothing in sopops reads it. Only
    called once the account exists, so an error never carries it."""
    response.headers[SIGNED_UP_HEADER] = SIGNED_UP_GOAL


def safe_next(next: str | None) -> str:
    """A path on this site to go back to after signing in; anything else (another site) is home."""
    if not next or not next.startswith("/") or next.startswith("//") or "\\" in next:
        return "/"
    return next


def router(accounts: Accounts) -> APIRouter:
    r = APIRouter(tags=["auth"])

    def login(request: Request) -> Current:
        cur = access.signed_in(request)
        if cur is None:
            if not mode.required():
                raise HTTPException(409, "sign-in is off on this sopops: there are no members to manage")
            raise Unauthorized("sign in first")
        return cur

    def org_of(request: Request) -> tuple[Current, str, str]:
        """The signed-in user, the org they're working in, and their role there."""
        cur = login(request)
        if cur.org_id is None:
            raise Forbidden(access.NO_MEMBERSHIP)
        return cur, cur.org_id, cur.memberships[cur.org_id]

    def passwords() -> bool:
        p = providers.get("password")
        return p is not None and p.configured()

    def need_passwords() -> None:
        if not passwords():
            raise HTTPException(404, "sign-in with a password isn't on for this sopops")

    def state(cur: Current | None, request: Request) -> dict:
        # `new_team_url` is the fallback, so it's offered only when there's nothing better: a provider that owns the
        # teams and whose API sopops can reach is given a sopops form instead, and says so by sending no URL.
        found = [{"id": p.id, "label": p.label, "redirects": p.redirects, "owns_teams": p.owns_teams,
                  "new_team_url": p.new_team_url(login_url(request, p.id)) if p.owns_teams and not p.manages_teams() else None}
                 for p in providers.configured()]
        pw = passwords()
        extra = {"first_account": pw and not accounts.has_users(), "open_signup": pw and mode.open_signup(), "demo_workspace": demo.workspace()}
        if cur is None:
            plats = None if mode.required() else accounts.platforms(None)
            return {"required": mode.required(), "providers": found, "user": None, "org": None, "orgs": [], **extra, "platforms": plats}
        teams = accounts.team_workspaces(list(cur.memberships))
        orgs = [{"id": o.id, "name": o.name, "slug": o.slug, "role": cur.memberships[o.id], "workspace": teams.get(o.id)}
                for o in accounts.orgs(list(cur.memberships))]
        u = cur.user
        return {"required": True, "providers": found, "user": {"id": u.id, "email": u.email, "name": u.name, "avatar_url": u.avatar_url,
                                                               "has_password": accounts.has_password(u.id), "created_at": u.created_at},
                "org": next((o for o in orgs if o["id"] == cur.org_id), None), "orgs": orgs, **extra,
                "platforms": accounts.platforms(cur.org_id) if cur.org_id else None}

    def signed_in(request: Request, response: Response, user_id: str, token: str, how: str, next: str | None = "/") -> dict:
        log.info("user %s signed in with %s", user_id, how)
        access.set_session_cookies(response, request, token, SESSION_MAX_AGE)
        return {**state(accounts.current(token), request), "next": safe_next(next)}

    # --- signing in -----------------------------------------------------------------

    @r.get("/v1/auth/session", response_model=AuthState)
    def auth_session(request: Request, response: Response) -> dict:
        """Whether sign-in is on, how to sign in, and who's signed in. Signed in, it also renews the cookies for
        another 30 days (sessions slide)."""
        if not mode.required():
            return state(None, request)
        token = request.cookies.get(access.SESSION_COOKIE)
        cur = accounts.current(token)
        if cur is not None and token:
            access.set_session_cookies(response, request, token, SESSION_MAX_AGE)
        elif access.SIGNED_IN_COOKIE in request.cookies:
            access.clear_signed_in_cookie(response, request)  # signed out or expired: drop the landing page's hint
        return state(cur, request)

    @r.get("/v1/auth/login/{provider}", response_class=RedirectResponse, status_code=302, responses={404: {"description": "No such provider here."}})
    def sign_in(provider: str, request: Request, next: str | None = None) -> Response:
        """Start signing in: redirects to the provider."""
        p = providers.get(provider)
        if p is None or not p.configured() or not p.redirects:
            raise HTTPException(404, f"sign-in with '{provider}' isn't set up on this sopops")
        st, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        out = RedirectResponse(p.authorize_url(callback_url(request, provider), st, verifier), status_code=302)
        flow = json.dumps({"p": provider, "s": st, "v": verifier, "n": safe_next(next)}).encode()
        out.set_cookie(OAUTH_COOKIE, base64.urlsafe_b64encode(flow).decode(), max_age=OAUTH_TTL_S, path=oauth_cookie_path(request), httponly=True,
                       samesite="lax", secure=access.secure(request))
        return out

    @r.get("/v1/auth/callback/{provider}", include_in_schema=False)
    def auth_callback(provider: str, request: Request, code: str | None = None, state: str | None = None, error: str | None = None) -> Response:
        """The provider sends the browser back here. On success: a login session, then the page it started from."""

        def fail(message: str) -> Response:
            out = RedirectResponse(urls.ui_path(request, f"/sign-in?error={quote(message)}"), status_code=303)
            out.delete_cookie(OAUTH_COOKIE, path=oauth_cookie_path(request))
            return out

        flow = _read_flow(request.cookies.get(OAUTH_COOKIE))
        p = providers.get(provider)
        if p is None or not p.configured() or not p.redirects:
            return fail(f"sign-in with '{provider}' isn't set up on this sopops")
        if error:
            return fail("you cancelled signing in" if error == "access_denied" else f"{p.label} didn't sign you in ({error[:64]})")
        if flow is None or flow.get("p") != provider or not state or not hmac.compare_digest(str(flow.get("s", "")), state) or not code:
            return fail("that sign-in link expired or didn't start here. Try again")
        try:
            profile = p.profile(code, callback_url(request, provider), str(flow.get("v", "")))
            user, token, made = accounts.sign_in_or_up(profile)
        except providers.ProviderError as e:
            return fail(str(e))
        except Refused as e:
            return fail(str(e))
        log.info("user %s signed in with %s", user.id, provider)
        out = RedirectResponse(urls.ui_path(request, safe_next(flow.get("n"))), status_code=303)
        out.delete_cookie(OAUTH_COOKIE, path=oauth_cookie_path(request))
        access.set_session_cookies(out, request, token, SESSION_MAX_AGE)
        if made:
            mark_signed_up(out)
        return out

    # --- passwords --------------------------------------------------------------------

    @r.post("/v1/auth/password/login", response_model=SignedIn, responses={401: {"description": "Wrong email or password."},
                                                                             429: {"description": "Too many tries."}})
    def password_login(req: PasswordLoginIn, request: Request, response: Response) -> dict:
        """Sign in with an email and password. The answer is the same for an unknown address and a wrong password. 10
        failed tries per address and 30 per client in 15 minutes, then 429."""
        need_passwords()
        try:
            user, token = accounts.password_login(req.email, req.password, client_ip(request))
        except WrongPassword as e:
            raise HTTPException(401, str(e)) from None
        except TooManyTries as e:
            raise too_many_tries(e) from None
        return signed_in(request, response, user.id, token, "a password", req.next)

    @r.post("/v1/auth/password/first-account", response_model=SignedIn, responses={409: {"description": "Someone has an account already."}})
    def first_account(req: FirstAccountIn, request: Request, response: Response) -> dict:
        """On a fresh install, with nobody signed up yet: make the first account, which owns the org, and sign in."""
        need_passwords()
        try:
            user, token = accounts.first_account(req.email, req.name, req.password)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Refused as e:
            raise HTTPException(403, str(e)) from None
        out = signed_in(request, response, user.id, token, "a new password (the first account)")
        mark_signed_up(response)
        return out

    @r.post("/v1/auth/sign-up", response_model=SignedIn, responses={404: {"description": "Open sign-up is off. The detail says where accounts are made instead."},
                                                                     409: {"description": "The email has an account (sign in instead), or nobody has one yet."},
                                                                     429: {"description": "Too many tries."}})
    def sign_up(req: SignUpIn, request: Request, response: Response) -> dict:
        """With SOPOPS_OPEN_SIGNUP on: make an account with a name, email and password, and a new team, which it owns,
        with its one workspace. This browser signs in, working in that team. Counts as a try against the password
        limits (10 per address and 30 per client in 15 minutes)."""
        if not passwords():
            raise HTTPException(404, "sign-up with a password isn't on for this sopops" + browser_sign_up(request))
        if not mode.open_signup():
            raise HTTPException(404, "this sopops doesn't take sign-ups. Ask a team owner or admin for the team's join link" + browser_sign_up(request))
        try:
            user, token, org, _ = accounts.sign_up(req.email, req.name, req.password, req.team, client_ip(request))
        except TooManyTries as e:
            raise too_many_tries(e) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Refused as e:
            raise HTTPException(403, str(e)) from None
        log.info("user %s signed up and made org %s", user.id, org.id)
        out = signed_in(request, response, user.id, token, "a new password (sign-up)")
        mark_signed_up(response)
        return out

    @r.post("/v1/auth/invites/join", response_model=SignedIn, responses={404: {"description": "Unknown, used, withdrawn or expired."},
                                                                         409: {"description": "The email has an account: sign in instead."}})
    def join_with_password(req: InviteJoinIn, request: Request, response: Response) -> dict:
        """Accept an invite by making an account with a name and password, for an email that has no account yet."""
        need_passwords()
        try:
            user, token = accounts.join_with_password(req.token, req.name, req.password)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Refused as e:
            raise HTTPException(403, str(e)) from None
        return signed_in(request, response, user.id, token, "a new password (an invite)")

    @r.post("/v1/auth/password/link", response_model=PasswordLinkInfo, responses={404: {"description": "Unknown, used or expired."}})
    def lookup_password_link(req: PasswordLinkTokenIn) -> dict:
        """What a password link is for: the email, and whether using it makes the account."""
        need_passwords()
        try:
            return accounts.password_link_info(req.token)
        except LinkInvalid as e:
            raise HTTPException(404, f"{e}. Ask for a new one") from None

    @r.post("/v1/auth/password/set", response_model=SignedIn, responses={404: {"description": "Unknown, used or expired."}})
    def set_password(req: PasswordSetIn, request: Request, response: Response) -> dict:
        """Set the password with a link (used up here). Every login session the user had ends, and this browser signs
        in."""
        need_passwords()
        try:
            user, token = accounts.use_password_link(req.token, req.password)
        except LinkInvalid as e:
            raise HTTPException(404, f"{e}. Ask for a new one") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Refused as e:
            raise HTTPException(403, str(e)) from None
        return signed_in(request, response, user.id, token, "a password link")

    @r.post("/v1/auth/password/change", status_code=204, responses={401: {"description": "The current password is wrong."}})
    def change_password(req: PasswordChangeIn, request: Request) -> Response:
        """Change your password. The current one must match. Your other login sessions end; this one stays."""
        cur = login(request)
        try:
            accounts.change_password(cur, req.current_password, req.password)
        except WrongPassword as e:
            raise HTTPException(401, str(e)) from None
        except TooManyTries as e:
            raise too_many_tries(e) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        log.info("user %s changed their password", cur.user.id)
        return Response(status_code=204)

    @r.post("/v1/auth/logout", status_code=204)
    def sign_out(request: Request) -> Response:
        """Sign out: the login session ends at once."""
        accounts.sign_out(request.cookies.get(access.SESSION_COOKIE))
        out = Response(status_code=204)
        access.clear_session_cookies(out, request)
        return out

    @r.put("/v1/auth/org", response_model=AuthState)
    def switch_org(req: SwitchOrgIn, request: Request) -> dict:
        """Work in another org you're in."""
        cur = login(request)
        accounts.switch_org(cur, req.org_id)
        return state(accounts.current(request.cookies.get(access.SESSION_COOKIE)), request)

    @r.post("/v1/auth/invites/lookup", response_model=InviteInfo, responses={404: {"description": "Unknown, used, withdrawn or expired."}})
    def lookup_invite(req: InviteTokenIn, request: Request) -> dict:
        """What an invite link is for: the org, and the email it's for. Once used, it answers only whoever used it."""
        cur = accounts.current(request.cookies.get(access.SESSION_COOKIE)) if mode.required() else None
        return accounts.invite_info(req.token, cur.user.id if cur else None)

    @r.post("/v1/auth/invites/accept", response_model=AuthState, responses={403: {"description": "Signed in with another email."}})
    def accept_invite(req: InviteTokenIn, request: Request) -> dict:
        """Join the invite's org. You must be signed in with the email it's for."""
        cur = login(request)
        accounts.accept(req.token, cur)
        return state(accounts.current(request.cookies.get(access.SESSION_COOKIE)), request)

    @r.post("/v1/auth/join/lookup", response_model=JoinInfo, responses={404: {"description": "Unknown, expired or turned off."}})
    def lookup_join_link(req: JoinTokenIn, request: Request) -> dict:
        """What a join link is for: the team, and the role people join with."""
        cur = accounts.current(request.cookies.get(access.SESSION_COOKIE)) if mode.required() else None
        try:
            return accounts.join_link_info(req.token, cur.user.id if cur else None)
        except LinkInvalid as e:
            raise HTTPException(404, f"{e}. Ask for a new one") from None

    @r.post("/v1/auth/join", response_model=SignedIn, responses={404: {"description": "Unknown, expired or turned off."},
                                                                  409: {"description": "The email has an account: sign in, then join."},
                                                                  429: {"description": "Too many tries."}})
    def join_with_link(req: JoinIn, request: Request, response: Response) -> dict:
        """Join a team with its join link by making an account with a name, email and password. This browser signs in,
        working in that team."""
        need_passwords()
        try:
            user, token = accounts.join_with_link(req.token, req.email, req.name, req.password, client_ip(request))
        except LinkInvalid as e:
            raise HTTPException(404, f"{e}. Ask for a new one") from None
        except TooManyTries as e:
            raise too_many_tries(e) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Refused as e:
            raise HTTPException(403, str(e)) from None
        return signed_in(request, response, user.id, token, "a new password (a join link)")

    @r.post("/v1/auth/join/accept", response_model=AuthState, responses={404: {"description": "Unknown, expired or turned off."}})
    def accept_join_link(req: JoinTokenIn, request: Request) -> dict:
        """Join a team with its join link, signed in, and work in it. Your other teams stay as they are."""
        cur = login(request)
        try:
            accounts.join_by_link(req.token, cur)
        except LinkInvalid as e:
            raise HTTPException(404, f"{e}. Ask for a new one") from None
        log.info("user %s joined an org with a join link", cur.user.id)
        return state(accounts.current(request.cookies.get(access.SESSION_COOKIE)), request)

    # --- the org --------------------------------------------------------------------

    @r.get("/v1/org", response_model=OrgOut)
    def get_org(request: Request) -> dict:
        """The org you're working in."""
        _, org_id, role = org_of(request)
        return org_out(accounts.org(org_id), role)

    @r.patch("/v1/org", response_model=OrgOut)
    def update_org(req: OrgIn, request: Request) -> dict:
        """Rename the org, or set the email domains whose people join as members when they sign in. Owners and admins."""
        _, org_id, role = org_of(request)
        try:
            o = accounts.update_org(org_id, req.name, req.allowed_domains)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return org_out(o, role)

    @r.post("/v1/org/setup", response_model=SetUpOut)
    def set_up_org(req: SetUpIn, request: Request) -> dict:
        """Set up the team: the org takes its name, and gets its first workspace, named after it, unless it has one.
        Owners and admins."""
        _, org_id, role = org_of(request)
        try:
            o, ws = accounts.set_up(org_id, req.team)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"org": org_out(o, role), "workspace": ws}

    @r.post("/v1/orgs", response_model=SetUpOut, status_code=201,
            responses={502: {"description": "The provider that owns the teams wouldn't make it."}})
    def create_team(req: TeamIn, request: Request) -> dict:
        """Make a new team, which you own, with its workspace, and work in it now. Your other teams stay as they are.

        Where a login provider owns the teams, the team is made there and mirrored back here, so it's the same team
        at the next sign-in. Either way this answers with the team and the workspace it works in."""
        cur = login(request)
        maker = team_maker()
        try:
            if maker is None:
                o, ws = accounts.create_team(cur, req.name)
            else:
                who = accounts.provider_user_id(cur.user.id, maker.id)
                if who is None:  # they signed in some other way, so the team's owner would be a stranger there
                    raise HTTPException(409, "sign in again before making a team")
                team = maker.create_team(who, req.name)
                o, ws = accounts.adopt_team(cur, maker.id, team)
        except providers.ProviderError as e:
            raise refused(e) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        log.info("user %s made org %s%s", cur.user.id, o.id, f" at {maker.id}" if maker else "")
        return {"org": org_out(o, "owner"), "workspace": ws}

    @r.patch("/v1/org/platforms", response_model=PlatformsOut, responses={403: {"description": "Only owners and admins change the primary platform, once picked."}})
    def set_org_platforms(req: PlatformsIn, request: Request) -> dict:
        """Set the team's primary call platform (`livekit`, `elevenlabs`, `vapi`, or `otel`). Compatibility `platforms`
        also accepts a single-element list (including legacy `other`, which maps to `otel`). All integrations stay
        visible regardless of the choice. Owners and admins change a saved choice or resolve a legacy unset org; anyone
        in the team makes the first pick. With sign-in off, updates the first org."""
        cur = access.signed_in(request)
        org_id = cur.org_id if cur else None
        if cur is not None and cur.role not in MANAGERS and accounts.platforms(org_id)["selected"] is not None:
            raise Forbidden("only the org's owners and admins can change its primary platform")
        try:
            return accounts.set_primary_platform(org_id, req.chosen)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @r.get("/v1/org/join-link", response_model=JoinLinkOut | None)
    def get_join_link(request: Request) -> dict | None:
        """The team's join link that works, if there's one. Its address was shown once, when it was made."""
        _, org_id, _ = org_of(request)
        return accounts.join_link(org_id)

    @r.post("/v1/org/join-link", response_model=JoinLinkCreated, status_code=201)
    def create_join_link(req: JoinLinkIn, request: Request) -> dict:
        """A new join link for the team: anyone who opens it can join with its role. The old one stops working."""
        cur, org_id, _ = org_of(request)
        try:
            out, token = accounts.new_join_link(org_id, cur.user.id, req.role, req.days)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        log.info("user %s made a join link for org %s", cur.user.id, org_id)
        return {**out, "link": join_url(public_url(request), token)}

    @r.delete("/v1/org/join-link", status_code=204)
    def delete_join_link(request: Request) -> Response:
        """Turn the team's join link off."""
        _, org_id, _ = org_of(request)
        accounts.end_join_link(org_id)
        return Response(status_code=204)

    def with_link(request: Request, inv: dict, token: str) -> dict:
        """The invite with its link, for whoever invited them to send. sopops sends no email."""
        return {**inv, "link": f"{public_url(request)}/invite#{token}", "emailed": False}

    @r.get("/v1/org/members", response_model=list[MemberOut])
    def list_members(page: PageRequest, request: Request) -> list[dict]:
        _, org_id, _ = org_of(request)
        return page.finish(accounts.members(org_id, limit=page.lookahead, total=page.total, offset=page.offset))

    @r.post("/v1/org/members", response_model=list[PersonAdded])
    def add_members(req: AddPeopleIn, request: Request) -> list[dict]:
        """Add people by email, as admins or members (owners can add owners). Someone with an account joins now; anyone
        else gets an invite, whose link comes back to send them, and joins when they sign in with that email, any way.
        Where a provider owns the team, it sends its own invite emails."""
        cur, org_id, role = org_of(request)
        owner = team_provider(accounts.org(org_id))
        if owner is not None:  # the provider holds the team, so it holds the invites, and it does the emailing
            return [{"email": e, "status": "invited"} for e in invite_all(owner, role, req.emails, req.role)]
        try:
            added = accounts.add_people(org_id, cur.user.id, role, req.emails, req.role)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        out = []
        for a in added:
            if a["status"] == "invited":
                out.append({"email": a["email"], "status": "invited", "invite": with_link(request, a["invite"], a["token"])})
            else:
                out.append({"email": a["email"], "status": a["status"], "user_id": a.get("user_id")})
        return out

    @r.patch("/v1/org/members/{user_id}", response_model=MemberOut)
    def set_member_role(user_id: str, req: RoleIn, request: Request) -> dict:
        """Change someone's role. Only an owner makes or changes an owner, and the org keeps at least one.

        Where a provider owns the team, its roles are mirrored over sopops's at every sign-in, so the change is made
        there too; sopops's rules are checked first, and a provider that refuses leaves a change that the next
        sign-in undoes, which is the right way round."""
        _, org_id, role = org_of(request)
        owner = team_provider(accounts.org(org_id))
        out = accounts.set_role(org_id, role, user_id, req.role)
        if owner is not None:
            p, team = owner
            who = accounts.provider_user_id(user_id, p.id)
            if who is None:
                raise HTTPException(409, "they haven't signed in here yet, so their role can't change until they do")
            try:
                p.set_team_role(team, who, req.role)
            except providers.ProviderError as e:
                raise refused(e) from None
        return out

    @r.delete("/v1/org/members/{user_id}", status_code=204)
    def remove_member(user_id: str, request: Request) -> Response:
        """Remove someone from the org. They can still sign in, but see nothing of it."""
        _, org_id, role = org_of(request)
        accounts.remove_member(org_id, role, user_id)
        return Response(status_code=204)

    @r.post("/v1/org/members/{user_id}/password-link", response_model=PasswordLinkCreated, status_code=201)
    def create_password_link(user_id: str, request: Request) -> dict:
        """A link that sets a member's password, to send them yourself. It works once, for an hour, and ends their
        login sessions. Only an owner makes one for an owner."""
        cur, org_id, role = org_of(request)
        info, token = accounts.password_link(org_id, cur.user.id, role, user_id)
        log.info("user %s made a password link for user %s", cur.user.id, user_id)
        return {**info, "link": set_password_url(public_url(request), token)}

    def invite_all(owner: tuple[providers.LoginProvider, str], by_role: str, emails: list[str], role: str) -> list[str]:
        """Invite each address at the provider that owns the team. The first refusal stops it: the ones already sent
        have gone, and saying so beats carrying on and reporting something muddled."""
        p, team = owner
        check_role(by_role, role)
        done = []
        for raw in emails:
            try:
                email = clean_email(raw)
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
            if email in done:
                continue
            try:
                p.invite_to_team(team, email, role)
            except providers.ProviderError as e:
                raise refused(e) from None
            done.append(email)
        return done

    @r.get("/v1/org/invites", response_model=list[InviteOut],
           responses={502: {"description": "The provider that owns the team wouldn't say."}})
    def list_invites(page: PageRequest, request: Request) -> list[dict]:
        """Invites not yet used, withdrawn or expired. Where a provider owns the team, its invites, whose `id` is
        the address they were sent to."""
        _, org_id, _ = org_of(request)
        owner = team_provider(accounts.org(org_id))
        if owner is None:
            return page.finish(accounts.invites(org_id, limit=page.lookahead, total=page.total, offset=page.offset))
        p, team = owner
        try:
            return page.slice([their_invite(i) for i in p.team_invites(team)])
        except providers.ProviderError as e:
            raise refused(e) from None

    @r.post("/v1/org/invites", response_model=InviteCreated, status_code=201)
    def create_invite(req: InviteIn, request: Request) -> dict:
        """Invite someone by email: the link comes back for you to send them (sopops sends no email). It works for 7
        days, once, and replaces their open invite. Where a provider owns the team, the provider emails its own invite
        and `link` is empty."""
        cur, org_id, role = org_of(request)
        owner = team_provider(accounts.org(org_id))
        if owner is not None:
            email = invite_all(owner, role, [req.email], req.role)[0]
            log.info("user %s invited %s to org %s at %s", cur.user.id, email, org_id, owner[0].id)
            return {**their_invite(providers.ProviderInvite(email=email, role=req.role)), "link": "", "emailed": True}
        try:
            inv, token = accounts.invite(org_id, cur.user.id, role, req.email, req.role)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return with_link(request, inv, token)

    @r.post("/v1/org/invites/{id}/resend", response_model=InviteCreated)
    def resend_invite(id: str, request: Request) -> dict:
        """A new link for an open invite, good for 7 more days, to send them yourself. The old link stops working."""
        _, org_id, _ = org_of(request)
        if team_provider(accounts.org(org_id)) is not None:  # their invite, their link, and no way to ask for another
            raise HTTPException(409, "that invite can't be sent again from here. Cancel it and invite them again")
        inv, token = accounts.resend_invite(org_id, id)
        return with_link(request, inv, token)

    @r.delete("/v1/org/invites/{id}", status_code=204, responses={502: {"description": "The provider wouldn't withdraw it."}})
    def revoke_invite(id: str, request: Request) -> Response:
        """Withdraw an invite: its link stops working. Where a provider owns the team, `id` is the address it was
        sent to, which is what names it there."""
        _, org_id, _ = org_of(request)
        owner = team_provider(accounts.org(org_id))
        if owner is None:
            accounts.revoke_invite(org_id, id)
            return Response(status_code=204)
        p, team = owner
        try:
            p.revoke_team_invite(team, id)
        except providers.ProviderError as e:
            raise refused(e) from None
        return Response(status_code=204)

    return r


def org_out(o: Org, role: str) -> dict:
    return {"id": o.id, "name": o.name, "slug": o.slug, "allowed_domains": list(o.allowed_domains or []), "role": role}


def _read_flow(cookie: str | None) -> dict | None:
    if not cookie:
        return None
    try:
        got = json.loads(base64.urlsafe_b64decode(cookie.encode()))
    except (ValueError, binascii.Error):
        return None
    return got if isinstance(got, dict) else None
