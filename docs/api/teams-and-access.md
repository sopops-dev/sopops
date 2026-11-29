# Teams and access

Signing in, teams and their members, workspace tokens, and each team's AI keys and models.

## Sign-in and access

Sign-in is on once a login provider is set up, and `SOPOPS_AUTH_REQUIRED=true|false` forces it either way.

| Provider | Set up with |
|---|---|
| GitHub | `SOPOPS_GITHUB_OAUTH_CLIENT_ID` and `_SECRET` |
| Google | `SOPOPS_GOOGLE_CLIENT_ID` and `_SECRET` |
| Password | Always offered once sign-in is on |

See [Sign-in](../sign-in.md). `SOPOPS_AUTH_REQUIRED=true` with nothing else set up means passwords only. sopops sends no email: every link below comes back in the response, for you to send.

With sign-in on, each endpoint is one of these kinds. The table is `ROUTES` in `src/sopops_server/auth/access.py`, and a test checks every route is in it.

| Kind | Needs | Endpoints |
|---|---|---|
| open | nothing | `/v1/auth/session`, `/v1/auth/login/{provider}`, `/v1/auth/callback/{provider}`, `POST /v1/auth/invites/lookup`, `POST /v1/auth/invites/join`, `POST /v1/auth/password/{login,first-account,link,set}`, `POST /v1/auth/sign-up`, `POST /v1/auth/join/lookup`, `POST /v1/auth/join`, `POST /v1/auth/device`, `POST /v1/auth/device/token`, `/healthz`, `/docs`, `/openapi.json`, the web UI's files |
| token | the endpoint's own token, no login | `POST /v1/workspaces/{ws}/sessions` (and `/v1/workspaces/{ws}/sessions/open`, `/v1/workspaces/{ws}/sessions/{platform}/{external_id}/events`, `/v1/workspaces/{ws}/sessions/{platform}/{external_id}/close`): `ingest`. `POST /v1/workspaces/{ws}/runtime/served`: `runtime`. `/v1/onboarding/{session,kickoff,guide,extraction,project,progress,proposal,pull-request,pull-request/open,fidelity}`: `onboarding:write` |
| webhook | the sender's signature or secret, no login | `POST /v1/github/webhook`, `/v1/workspaces/{ws}/capture/livekit/webhook`, `/v1/workspaces/{ws}/capture/elevenlabs/post-call`, `/v1/workspaces/{ws}/runtime/elevenlabs/conversation-init`, `/v1/workspaces/{ws}/runtime/vapi/assistant-request` |
| token or session | a `runtime` token, or a login session | `GET /v1/workspaces/{ws}/agents/{agent}`, `/v1/workspaces/{ws}/agents/{agent}/prompt`, `/v1/workspaces/{ws}/agents/{agent}/sops/{id}`. With sign-in on these always need one, even before the workspace has a runtime token |
| signed in | a login session, with or without an org | `POST /v1/auth/logout`, `PUT /v1/auth/org`, `POST /v1/auth/invites/accept`, `POST /v1/auth/join/accept`, `POST /v1/auth/password/change`, `POST /v1/auth/device/{lookup,approve,deny}` |
| admin | a login session as an owner or admin | `PATCH /v1/org`, `POST /v1/org/members`, `PATCH/DELETE /v1/org/members/{user_id}`, `POST /v1/org/members/{user_id}/password-link`, `GET/POST /v1/org/invites`, `POST /v1/org/invites/{id}/resend`, `DELETE /v1/org/invites/{id}`, `POST /v1/org/setup`, `GET/POST/DELETE /v1/org/join-link`, `POST /v1/github/app/manifest` and its callback, `/v1/workspaces/{ws}/capture/{platform}/backfill` and its preview |
| session | a login session as a member of the workspace's org | everything else, including `POST /v1/orgs` and `PATCH /v1/org/platforms` |

| Refusal | When |
|---|---|
| `401 {"detail": "sign in first"}` | No session. |
| `403` | Signed in, but in no org. |
| `404` | A workspace in an org you're not in. |

A new workspace goes into the org you're working in.

| | |
|---|---|
| **Login sessions** | The `sopops_session` cookie: HttpOnly, SameSite=Lax, Secure on https, a random token stored hashed. It lasts 30 days from its last use (`GET /v1/auth/session` renews the cookie) and ends at sign-out. |
| **CSRF** | With the session cookie, `POST`, `PUT`, `PATCH` and `DELETE` must send `X-CSRF-Token` with the `sopops_csrf` cookie's value, or get `403`. That value is an HMAC of the session token, readable by the page and not by other sites. Token and webhook endpoints take no cookie and need none. The open endpoints that sign in take JSON only, which another site can't make a browser send without passing CORS. |
| **Authors** | Signed in, the user is recorded wherever an author is (file versions, releases, verdicts, overrides, suggestions, imports, tokens): their name in the text field (`author`, `reviewer`, `created_by`), whatever the request sent, and their id in `author_id`. |

## Sign in

| Endpoint | What it does |
|---|---|
| `GET /v1/auth/session` | Whether sign-in is on, how to sign in, who's signed in and their org. Fields below. |
| `GET /v1/auth/login/{provider}?next=/path` | Redirects to GitHub or Google with `state` and a PKCE challenge (kept in a 10-minute HttpOnly cookie). `404` for a provider that isn't set up, or `password` (it doesn't redirect). |
| `GET /v1/auth/callback/{provider}` | Where the provider sends the browser back. Checks `state`, signs in and redirects to `next`; on failure, to `/sign-in?error=…`. Refused: no verified email, or a domain outside `SOPOPS_ALLOWED_EMAIL_DOMAINS`. |
| `POST /v1/auth/password/login` | `{email, password, next?}` → `{...session, next}`, with the session cookies set. `401 "That email and password don't match."` for a wrong password or an unknown address alike. `429` past 10 failed tries per address or 30 per client IP in 15 minutes. |
| `POST /v1/auth/password/first-account` | `{email, name?, password}` → `{...session, next}`: only while nobody has an account (else `409`). The account owns the org. Passwords: 10 to 256 characters, not the email address (`400`). |
| `POST /v1/auth/password/link` | `{token}` → `{email, expires_at}`: what a password link is for (from `POST /v1/org/members/{user_id}/password-link` or `sopops reset-password`). `404` if it's unknown, used or expired. |
| `POST /v1/auth/password/set` | `{token, password}` → `{...session, next}`: sets the password, uses up the link and the address's other open ones, ends the user's other login sessions, and signs in. Links work once, for an hour. |
| `POST /v1/auth/password/change` | `{current_password, password}` → `204`. `401` if the current password is wrong; `400` for an account with no password. The user's other login sessions end. |
| `POST /v1/auth/logout` | Ends the session (`204`) and clears the cookies. |
| `PUT /v1/auth/org` | `{org_id}`: work in another org you're in. |
| `POST /v1/auth/sign-up` | `{name?, email, password, team}` → `{...session, next}`. Works only with `SOPOPS_OPEN_SIGNUP` on (else `404`). It makes the account and a new team it owns, with its one workspace, and works in it. `409` for an email that has an account (sign in instead), for one an open invite or a team's email domains are waiting for, and on a fresh install (use `first-account`). It counts against the password rate limits (`429`). Where sign-up happens at a provider's page instead (sopops.dev), the `404` detail points an agent to the [device sign-in](#device-sign-in) and gives that page's URL: a person signs up in a browser, then approves the agent's token or makes one in Settings › Access. |

```sh
curl -s "$SOPOPS_URL/v1/auth/session"
```

```json
{
  "required": false,
  "providers": [],
  "user": null,
  "org": null,
  "orgs": [],
  "first_account": false,
  "open_signup": false,
  "platforms": {"selected": ["livekit"], "shown": ["livekit"]}
}
```

| Field | |
|---|---|
| `required` | Whether sign-in is on. |
| `providers` | `[{id, label, redirects}]`: how to sign in. `password` whenever sign-in is on. `redirects: false` means post to the endpoint instead of following `/v1/auth/login/<id>`. |
| `user` | Who's signed in, with `user.has_password`. |
| `org`, `orgs` | The org they're working in (`org` is null with no membership), and all of theirs. Each has `workspace`: the team's workspace (the one changed most recently, if it has several; null until it has one). |
| `first_account` | Nobody has an account yet. |
| `open_signup` | `SOPOPS_OPEN_SIGNUP` is on, so anyone can sign up at `POST /v1/auth/sign-up`. |
| `platforms` | `{selected, shown}` for the org you're working in (with sign-in off, the first org's). `selected` is what the team picked (`livekit`, `elevenlabs`, `vapi`, `other`), null until someone picks. `shown` is the platforms the UI shows: all three when none was picked. |

A response that made an account (`/v1/auth/sign-up`, `/v1/auth/password/first-account`, or a provider's callback that made a new user rather than finding or linking one) carries `x-wake-goal: main_thing_done`. sopops.dev's edge reports it as a sign-up and strips it; nothing in sopops reads it, and no error carries it.

## Device sign-in

How an agent gets a workspace token without driving a browser itself ([RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)'s device flow). The agent asks for a code, a person approves it in the app, and the agent's poll gets a token.

1. The agent calls `POST /v1/auth/device` and shows the person `verification_uri_complete` (or `verification_uri` and `user_code`).
2. The person opens it (the app's `/device` page), signs in the usual way, which on sopops.dev makes their account if they have none (the sign-in provider verifies the email), checks the code matches the agent's, picks a workspace and approves or denies.
3. The agent polls `POST /v1/auth/device/token` every `interval` seconds until it gets the token or an error that isn't `authorization_pending` or `slow_down`.

| Endpoint | What it does |
|---|---|
| `POST /v1/auth/device` | Open. `{client_name?}` → `{device_code, user_code, verification_uri, verification_uri_complete, interval, expires_in}`. `user_code` is `XXXX-XXXX` (consonants only, no 0/O or 1/I); `device_code` is secret, stored as a hash. Both expire in 10 minutes (`expires_in: 600`); `interval` is 5. `client_name` is shown to the person and names the token: letters, digits, spaces and `.-_:/()@+`, up to 64 characters (anything else is dropped). `429` with `Retry-After` past 10 starts per client in 15 minutes. |
| `POST /v1/auth/device/token` | Open. `{device_code}` → `{token, scopes: ["ingest"], workspace, api_url}` once approved, and only once: the code is used up. `api_url` is the workspace's API address, the `SOPOPS_URL` that Settings › Access shows. Otherwise `400 {error, detail, interval?}`, below. |
| `POST /v1/auth/device/lookup` | Signed in. `{user_code}` → `{user_code, client_name, expires_at, scopes, workspaces: [{workspace, org_name}]}`: the workspaces you can make tokens in (empty until your team has one). `404` once it's expired, decided or used. |
| `POST /v1/auth/device/approve` | Signed in. `{user_code, workspace}` → `{status: "approved", client_name, workspace}`. You must be able to make tokens in that workspace, the same rule as `POST /v1/workspaces/{ws}/tokens` (a member of its team): else `403`. |
| `POST /v1/auth/device/deny` | Signed in. `{user_code}` → `{status: "denied", ...}`. |

The approve and deny endpoints need the CSRF header like every cookie write. With sign-in off, anyone can approve, as anyone can make a token.

| `error` (`400`) | Do |
|---|---|
| `authorization_pending` | Wait `interval` seconds (also in `Retry-After`) and poll again. |
| `slow_down` | Polled sooner than `interval`. The interval is now 5 seconds longer; wait that long between polls. |
| `expired_token` | Nobody approved it in 10 minutes. Start again. |
| `access_denied` | The person denied it. Stop. |
| `invalid_grant` | An unknown device code, or one whose token was already given out. Start again. |

The token is a normal workspace token with the `ingest` scope, named after `client_name`, made by the person who approved it. It's listed and revoked in Settings › Access like any other.

```sh
curl -s -X POST -H "Content-Type: application/json" \
  https://sopops.dev/api/v1/auth/device -d '{"client_name": "Claude Code"}'
```

```json
{
  "device_code": "kz1Q...",
  "user_code": "BDFH-KLMN",
  "verification_uri": "https://sopops.dev/app/device",
  "verification_uri_complete": "https://sopops.dev/app/device?code=BDFH-KLMN",
  "interval": 5,
  "expires_in": 600
}
```

```sh
curl -s -X POST -H "Content-Type: application/json" \
  https://sopops.dev/api/v1/auth/device/token -d '{"device_code": "kz1Q..."}'
```

```json
{
  "token": "sopops_...",
  "scopes": ["ingest"],
  "workspace": "harbor-lane",
  "api_url": "https://sopops.dev/api/v1/workspaces/harbor-lane"
}
```

## Join a team

| Endpoint | What it does |
|---|---|
| `POST /v1/auth/invites/lookup` | `{token}` → `{org_id, org_name, email, role, expires_at, accepted, has_account}`. `404` once it's expired, withdrawn or used by someone else. |
| `POST /v1/auth/invites/join` | `{token, name?, password}` → `{...session, next}`: makes the account with a password and joins. Only for an email with no account yet (else `409`: sign in instead). |
| `POST /v1/auth/invites/accept` | `{token}`: join, when you're signed in with the invite's email (else `403`). |
| `POST /v1/auth/join/lookup` | `{token}` (from a join link, `<SOPOPS_PUBLIC_URL>/join#<token>`) → `{org_id, org_name, role, expires_at, member, needs_platforms}`. `404` once it's expired or turned off. |
| `POST /v1/auth/join` | `{token, name?, email, password}` → `{...session, next}`: makes the account with a password, joins the link's team with its role, and works in it. Only for an email with no account (else `409`: sign in, then join). Counts against the password rate limits (`429`). |
| `POST /v1/auth/join/accept` | `{token}` → the session: join the link's team, signed in, and work in it. Your other teams stay as they are; joining one you're in changes nothing. |

```sh
curl -s -X POST -H "Content-Type: application/json" \
  "$SOPOPS_URL/v1/auth/invites/lookup" -d '{"token": "..."}'
```

```json
{
  "org_id": "01JC3...",
  "org_name": "Harbor Lane",
  "email": "ada@example.com",
  "role": "member",
  "expires_at": "2026-10-28T09:00:00Z",
  "accepted": false,
  "has_account": false
}
```

## Manage a team

| Endpoint | What it does |
|---|---|
| `POST /v1/orgs` | `{name}` → `201 {org, workspace}`: a new team you own, with its one workspace (named after it: `northwind`, or `northwind-2` when taken), and you work in it now. |
| `POST /v1/org/setup` | `{team}` → `{org, workspace}`: names the org after the team (and its slug, when free), and makes its workspace unless it has one. The first run calls it right after `first-account`. |
| `PATCH /v1/org/platforms` | `{platforms: [...]}` (`livekit`, `elevenlabs`, `vapi`, `other`) → `{selected, shown}`. Anyone in the team makes the first pick; after that, only owners and admins (`403`). With sign-in off, the first org's. |
| `GET /v1/org` | The org you're working in: `{id, name, slug, allowed_domains, role}`. |
| `PATCH /v1/org` | `{name?, allowed_domains?}`. People with a verified email at an allowed domain join as members when they sign in. |
| `GET /v1/org/join-link` | The team's working join link, `{id, role, joined, created_at, expires_at}`, or null. Its address was shown once. |
| `POST /v1/org/join-link` | `{role?: member or admin, days?: 1 to 90, default 7}` → `201` with `link`, shown once. Anyone who opens it can make an account, or sign in, and join with its role until it expires. The team's old link stops working. Stored as a hash. |
| `DELETE /v1/org/join-link` | Turn it off (`204`). |
| `GET /v1/org/members` | `[{user_id, email, name, avatar_url, role, joined_at, last_login_at}]`. |
| `POST /v1/org/members` | `{emails: [...], role?}` (up to 100) → `[{email, status, user_id?, invite?}]`. Only an owner adds owners (`403`). |
| `PATCH /v1/org/members/{user_id}` | `{role}`: `owner`, `admin` or `member`. Only an owner makes or changes an owner (`403`); the last owner can't be demoted (`409`). |
| `DELETE /v1/org/members/{user_id}` | Remove them. They can still sign in, but see nothing of the org. Only an owner removes an owner, and never the last one (`409`). |
| `POST /v1/org/members/{user_id}/password-link` | `201 {email, link, expires_at}`: a link, `<SOPOPS_PUBLIC_URL>/set-password#<token>`, shown once, that sets their password. Only an owner makes one for an owner (`403`). Someone also in an org where you're not an owner or admin gets `403`. `sopops reset-password <email>` prints the same kind of link. |
| `GET /v1/org/invites` | Open invites: `[{id, email, role, created_at, expires_at}]`. |
| `POST /v1/org/invites` | `{email, role?}` → `201` with `link`, to send them, and `emailed`. `emailed` is `true` only where a sign-in provider that owns the team (a plugin) sent its own invite, and then `link` is empty. |
| `POST /v1/org/invites/{id}/resend` | A new link for an open invite, good for 7 more days, to send them. The old link stops working. Same shape as above. |
| `DELETE /v1/org/invites/{id}` | Cancel it: its link stops working. |

```sh
curl -s -X POST -H "Content-Type: application/json" -H "X-CSRF-Token: $CSRF" \
  --cookie "sopops_session=$SESSION" \
  "$SOPOPS_URL/v1/org/members" -d '{"emails": ["ada@example.com"], "role": "member"}'
```

```json
[
  {
    "email": "ada@example.com",
    "status": "invited",
    "user_id": null,
    "invite": {
      "id": "01JC4...",
      "email": "ada@example.com",
      "role": "member",
      "created_at": "2026-10-21T09:00:00Z",
      "expires_at": "2026-10-28T09:00:00Z",
      "link": "https://sopops.example/invite#...",
      "emailed": false
    }
  }
]
```

| `status` | Means |
|---|---|
| `added` | They have an account and joined now. |
| `invited` | `invite` is the new invite with its `link`, to send them. They join when they sign in with that email, any way. |
| `already` | A member. |

An invite link is `<SOPOPS_PUBLIC_URL>/invite#<token>`, shown once. It works once, for 7 days, for whoever signs in with that email (signing in accepts it), and replaces the address's open invite.

The first person to sign in on a fresh install owns the existing org; after that, invites and allowed domains decide. With sign-in off, `/v1/org/*` answers `409`, since there are no members.

## Tokens

There's one kind of workspace token, with scopes. Tokens are stored as a sha256 hash and shown once, when made. Send them as `Authorization: Bearer <token>`. A missing, unknown, expired or revoked token (or one for another workspace) gets `401`; a valid token without the scope gets `403`.

| Scope | What it allows | Made |
|---|---|---|
| `ingest` | `POST /v1/workspaces/{ws}/sessions`. | Settings → Tokens, or `POST /v1/workspaces/{ws}/tokens`. |
| `runtime` | Fetching instructions (`/v1/workspaces/{ws}/agents/{agent}` and its `/prompt` and `/sops/{id}`), `POST /v1/workspaces/{ws}/runtime/served`, and the call-start webhooks as a bearer. | Settings → Tokens, or `POST /v1/workspaces/{ws}/tokens`. |
| `config` | Reading and editing the forms (`/v1/workspaces/{ws}/config/*`): agents, shared instructions, procedures, groups and settings. Saves are drafts; it can't publish a release. For a coding agent that keeps SOPs up to date from a repo. | Settings → Tokens, or `POST /v1/workspaces/{ws}/tokens`. |
| `onboarding:write` | The coding agent's `/v1/onboarding/*` endpoints, for one import, for 2 hours. | By `POST /v1/workspaces/{ws}/imports/agent` only. |

| Endpoint | What it does |
|---|---|
| `GET /v1/workspaces/{ws}/tokens` | `[{id, workspace, name, prefix, scopes, import_id, created_by, created_at, expires_at, revoked_at, active}]`, newest first, revoked ones included. Onboarding tokens only with `?imports=true`. |
| `POST /v1/workspaces/{ws}/tokens` | `{name?, scopes?: ["ingest", "runtime", "config"], expires_in_days?}` (default: `ingest` and `runtime`, never expires). `201` with the token, shown once. |
| `DELETE /v1/workspaces/{ws}/tokens/{id}` | Revoke it: it stops working at once, and the row is kept with `revoked_at`. |

```sh
curl -s -X POST -H "Content-Type: application/json" \
  "$SOPOPS_URL/v1/workspaces/harbor-qa/tokens" \
  -d '{"name": "LiveKit agents", "scopes": ["ingest", "runtime"], "expires_in_days": 90}'
```

```json
{
  "id": "a268b13b-cc42-49af-b90c-d1fadf6dadf8",
  "workspace": "harbor-qa",
  "name": "LiveKit agents",
  "prefix": "sopops__JK9Xv",
  "scopes": ["ingest", "runtime"],
  "import_id": null,
  "created_by": "Ada",
  "created_at": "2026-10-19T01:47:35Z",
  "expires_at": "2027-01-17T01:47:35Z",
  "revoked_at": null,
  "active": true,
  "token": "sopops__JK9Xv..."
}
```

Fetching instructions stays open while the workspace has no unrevoked `runtime` token, for local use, unless sign-in is on. An expired one still closes them. A database from before tokens had scopes keeps each workspace's ingest token, with scopes `ingest` and `runtime`.

## AI keys and models

Each team's own TypeSafe key, provider key and models, over the deployment's defaults (the environment variables). Each value reports its `source`: `team`, `default`, or null when neither has one.

Keys are tried before they're saved, encrypted with `SOPOPS_SECRET_KEY` (`503` without it) and never returned. A key or model that doesn't work is a `422` that says why. Changing them needs an owner or admin.

| Endpoint | What it does |
|---|---|
| `GET /v1/workspaces/{ws}/ai` | What applies: `typesafe`, `provider`, `fast`, `reasoning` and `decision`, each with its `source`; `ready`; and the `providers` to pick from. |
| `PUT /v1/workspaces/{ws}/ai/typesafe` | `{key}`. Tried with one small Jev decision. |
| `PUT /v1/workspaces/{ws}/ai/provider` | `{provider, key?, api_base?}`: `anthropic`, `openai`, `gemini`, `other`, or `sopops` where offered. Without `key`, the deployment's key for that provider. Returns the `models` the key can use and a `suggested` pair (none for `other`). Switching providers clears the team's models; picking `sopops` sets them to `sopops/sopops-fast` and `sopops/sopops-reasoning`. |
| `GET /v1/workspaces/{ws}/ai/models` | `{models, suggested}`: the models the team's provider key can use, and the suggested pair. |
| `PUT /v1/workspaces/{ws}/ai/models` | `{fast, reasoning}`, LiteLLM model strings. Each gets one short call first. |
| `GET /v1/workspaces/{ws}/ai/estimate?fast=&reasoning=&calls=` | What checking calls would cost with these models. Fields below. |
| `DELETE /v1/workspaces/{ws}/ai/{what}` | Back to the default: `typesafe`, `provider` (its key, base URL and the models) or `models`. |

```sh
curl -s "$SOPOPS_URL/v1/workspaces/harbor-qa/ai"
```

```json
{
  "typesafe": {"source": "team", "hint": "...9f2c"},
  "provider": {"id": "anthropic", "source": "team", "hint": "...a1b2", "api_base": null},
  "fast": {"model": "anthropic/claude-haiku-4-5", "source": "team"},
  "reasoning": {"model": "anthropic/claude-sonnet-5-5", "source": "team"},
  "decision": {"model": null, "source": null},
  "ready": true,
  "providers": [{"id": "anthropic", "label": "Anthropic", "lists_models": true, "key_url": "https://console.anthropic.com/settings/keys", "has_default_key": false}],
  "typesafe_key_url": "https://docs.typesafe.ai"
}
```

- `decision` is the deployment's decision model (`SOPOPS_MODEL_DECISION`; `sopops/sopops-decision` on a hosted sopops), which answers decisions when there's no TypeSafe key. It's null when the team uses its own provider.
- `ready` means calls get checked: decisions (a TypeSafe key or the decision model) and both models are set.
- `providers` includes `sopops` only on a deployment with a model gateway (`SOPOPS_LM_URL`). Its models are `sopops/sopops-decision`, `sopops/sopops-fast` and `sopops/sopops-reasoning`.

### What `GET /ai/estimate` returns

It takes `fast` and `reasoning` (model strings, required) and `calls` (calls a month, default 25,000, 0 to 100,000,000). Decisions are priced as Jev when the team has a TypeSafe key or the deployment turns Jev on, else as the fast model.

| Field | |
|---|---|
| `basis`, `basis_calls` | `yours`: the team's average over its last 30 days, once it has 30 checked calls, with how many it covers. `typical`: a typical call. |
| `calls_per_month` | As asked. |
| `per_call`, `per_month` | `{low, high}` in USD, at list prices, before caching or batch discounts. Unpriced models are left out. |
| `roles` | Per role (`decision`, `fast`, `reasoning`): `model`, `input_tokens` and `output_tokens` per call, `input_price` and `output_price` per million tokens (null when no price is on file), and `low` and `high` per call. |
| `unpriced` | Models with no price on file, left out of the totals. |

Prices come from sopops's table and `SOPOPS_MODEL_PRICES` ([Model spend](insights.md#model-spend)), then LiteLLM's bundled price list.

## Notices

`GET /v1/workspaces/{ws}/notices`, for any member of the workspace, returns what the server's extensions want its members to see. Open-source sopops has none, so the list is empty unless an extension adds a provider (`sopops_server.extensions.add_notices`). The app asks on load, every minute and when its tab gets focus.

```json
{"notices": [{"id": "maintenance-1", "level": "warning", "title": "Checks are delayed", "body": "New calls are saved and checked within the hour.",
              "action_label": "Status page", "action_url": "https://status.example.com"}]}
```

| Field | |
|---|---|
| `id` | Stable: the app remembers a dismissal by it, for the browser session. |
| `level` | `info` or `warning`: a banner at the top of the workspace. `blocking`: a dialog; closed with "Not now", it stays as a warning banner for the browser session. |
| `title`, `body` | Plain text. |
| `action_label`, `action_url` | Optional: a button that opens the URL in a new tab. |

An extension can also hold sessions unchecked (`add_analysis_gate`): they come in as usual and stay `received` with the extension's reason as `status_reason`, like sessions held while analysis is paused, until it releases them (`release_held`) and they're checked.

## Settings sections

`GET /v1/workspaces/{ws}/settings/sections`, for any member of the workspace, returns pages the server's extensions add to the workspace's Settings (`sopops_server.extensions.add_settings_sections`). Open-source sopops has none, so the list is empty and Settings shows only its own pages. Each section is a page at `/settings/<id>`, listed under Workspace; a built-in page with the same id wins.

```json
{"sections": [{"id": "storage", "title": "Storage", "description": "Recordings kept for this workspace.", "icon": "gauge",
               "rows": [{"label": "Recordings", "value": "40 of 100 GB", "used": 40, "limit": 100, "note": "Counted nightly."}],
               "actions": [{"label": "Add space", "url": "https://example.com/storage", "kind": "primary"}],
               "note": null}]}
```

| Field | |
|---|---|
| `id`, `title` | The page's path under Settings, and its name in the menu and heading. |
| `description`, `note` | Optional plain text: under the heading, and under the rows. |
| `icon` | Optional: `card`, `gauge`, `info` or `shield` for the menu; a generic icon otherwise. |
| `rows` | Label and value. With `used` and `limit`, a progress bar; `note` is a line of small print under the value. |
| `actions` | Buttons that open `url` in a new tab; `kind` `primary` or `secondary`. With `title`, a card: `title`, `value` with `badge` beside it, `detail`, then the button. With `group`, one group shows at a time under a switch of the group names. |

The request's actor is set while a provider runs, so it can leave out rows or buttons that a member shouldn't see.

## Sign-up intents

A link into the app can carry `?intent=<word>` (lowercase letters, digits and `-`, up to 40), such as `/app/?intent=trial`. The UI keeps it in the browser through signing in, for a day, and once the person has made their team it asks where to send them first:

```http
POST /v1/workspaces/{ws}/intent
{"intent": "trial", "next": "/w/acme/setup?step=people&flow=first"}
```

```json
{"url": "https://example.com/start?team=acme"}
```

Owners and admins can call it. The server's extensions answer (`sopops_server.extensions.add_signup_intents`) with a URL, given the workspace, the word and `return_url`, the full address of `next` for a page elsewhere to send the person back to. `url` null means go on with setup, and on open-source sopops it's always null. `next` must be a path in the app.
