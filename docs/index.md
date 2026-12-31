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
If you already export telemetry, [capture calls with OpenTelemetry](opentelemetry.md).

## First request

Send one session with a workspace token that has the `ingest` scope. Make
the token in Settings, under Access and then Tokens, in the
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

## From the blog

- [Why voice agents skip steps](https://sopops.dev/blog/why-voice-agents-skip-steps)
- [SOP compliance tools compared](https://sopops.dev/blog/best-voice-agent-sop-compliance-tools)
- [sopops vs. Bluejay, Coval and Hamming](https://sopops.dev/blog/how-to-choose-a-qa-tool-for-your-voice-agent)
