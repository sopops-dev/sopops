---
layout: home
hero:
  name: sopops docs
  text: Self-improving voice agents
  tagline: >-
    Connect your voice agents and see which steps each call missed, with a
    suggested fix for each mistake.
  actions:
    - theme: brand
      text: Run the local demo
      link: /first-agent
---

Run a local demo that imports prompts, checks calls, and publishes a fix. It
uses known calls, so you can see each result before you connect your own agent.

Read [how sopops improves agents](what-is-sopops.md) to understand the loop.
Recording calls from your own agent takes no code on LiveKit, ElevenLabs and
Vapi; see [Connect your agent](connect.md).

## First request

Send one session with a workspace token that has the `ingest` scope.

**An agent** gets one with a [device sign-in](api/teams-and-access.md#device-sign-in):
it asks for a code, a person approves it in the app, and its poll gets the
token. On your own sopops, use its address instead of `https://sopops.dev/api`.

```sh
curl -s -X POST -H "Content-Type: application/json" \
  https://sopops.dev/api/v1/auth/device -d '{"client_name": "My agent"}'
# Give the person verification_uri_complete. They sign in (or sign up), check
# the code and approve. Then poll every `interval` seconds:
curl -s -X POST -H "Content-Type: application/json" \
  https://sopops.dev/api/v1/auth/device/token -d '{"device_code": "..."}'
# 400 authorization_pending until they approve; then
# {"token": ..., "api_url": ...}: SOPOPS_TOKEN and SOPOPS_URL below.
```

**A person** makes the token in Settings → Access → Tokens, in the
[hosted app](https://sopops.dev/app) or your own sopops
([quickstart](quickstart.md)). The page shows it once, with `SOPOPS_URL` and
`SOPOPS_TOKEN` to export.

```sh
curl -s -X POST -H "Content-Type: application/json" \
  -H "Authorization: Bearer $SOPOPS_TOKEN" \
  "$SOPOPS_URL/sessions" \
  -d '{"platform": "api", "external_id": "first-request-1", "turns": [{"role": "agent", "text": "Thanks for calling. Pickup or delivery?"}, {"role": "user", "text": "Delivery, please."}]}'
```

`201` returns the new session's `id`. `401` means a missing or wrong token;
`403`, a token without the `ingest` scope. The format is in
[Sessions](api/sessions.md).
