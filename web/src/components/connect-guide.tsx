// What each platform needs to get instructions from sopops and send sessions back, and which of it takes code in the agent.
// Shown in Settings and once an import is applied. A cell marked `next` describes a path that isn't built yet, with
// what works until then.

import type { ReactNode } from "react";

import { apiOrigin } from "@/lib/paths";
import { usePlatforms } from "@/lib/platforms";
import { cn } from "@/lib/utils";
import { settingsHref, useWs } from "@/lib/workspace";
import { PlatformLabel } from "./brand-icon";
import { Tag } from "./bits";
import { HrefLink } from "./href-link";
import { otelSettingsHref } from "./otel-capture";

type Need = "none" | "sdk" | "enterprise";

const NEED: Record<Need, { label: string; className: string }> = {
  none: { label: "No code", className: "bg-brand-soft text-primary border-transparent" },
  sdk: { label: "Code in your agent", className: "bg-muted text-foreground" },
  enterprise: { label: "No code on ElevenLabs Enterprise", className: "bg-brand-soft text-primary border-transparent" },
};

type Cell = { need: Need; how: ReactNode; next?: ReactNode };

const ROWS: { platform: string; prompt: Cell; after: Cell; live: Cell }[] = [
  {
    platform: "livekit",
    prompt: {
      need: "sdk",
      how: (
        <>
          Add <code>attach()</code> where your agent starts a call, and it loads its instructions from sopops and sends the call back. It needs two
          settings where the agent runs (below).
        </>
      ),
    },
    after: {
      need: "none",
      how: (
        <>
          With <code>attach()</code>, nothing more: it sends each call. Without code: add your LiveKit project key and a webhook in LiveKit Cloud, and sopops
          joins each call and records it.
        </>
      ),
    },
    live: {
      need: "none",
      how: <>sopops hears each turn as it happens. Tool calls still need <code>attach()</code>.</>,
    },
  },
  {
    platform: "elevenlabs",
    prompt: {
      need: "none",
      how: <>Add an API key, and sopops updates the agent when you publish. For phone calls, you can also add a webhook so every call gets the newest instructions.</>,
    },
    after: {
      need: "none",
      how: <>Add a post-call webhook in ElevenLabs, and sopops gets each call when it ends.</>,
    },
    live: {
      need: "enterprise",
      how: (
        <>
          On an ElevenLabs Enterprise plan, sopops listens to each phone call that the call-start webhook serves, as it happens. On other ElevenLabs
          plans, the TypeScript SDK streams calls your app starts, and phone calls arrive when they end.
        </>
      ),
    },
  },
  {
    platform: "vapi",
    prompt: { need: "none", how: <>Add an API key, and sopops updates the assistant when you publish. You can also point a phone number's Server URL at sopops.</> },
    after: {
      need: "none",
      how: <>Vapi sends each call to that same Server URL when it ends.</>,
    },
    live: {
      need: "none",
      how: <>Turn on live updates in the assistant's settings on Vapi.</>,
    },
  },
];

function NeedTag({ need }: { need: Need }) {
  return <span className={cn("inline-block text-sm font-medium", NEED[need].className)}>{NEED[need].label}</span>;
}

function CellView({ cell }: { cell: Cell }) {
  return (
    <td className="border-b px-2 py-2 align-top">
      <span className="flex flex-wrap items-center gap-2">
        <NeedTag need={cell.need} />
        {cell.next && <span className="text-muted-foreground text-sm">Coming next</span>}
      </span>
      <div className="text-muted-foreground mt-1 text-sm leading-relaxed">{cell.how}</div>
      {cell.next && <div className="text-muted-foreground mt-1 text-xs italic">{cell.next}</div>}
    </td>
  );
}

/** Every supported integration: native platforms first, plus OpenTelemetry for other or custom stacks. */
export function ConnectGuide({ className, showOtel = true }: { className?: string; showOtel?: boolean }) {
  const plats = usePlatforms();
  const { ws } = useWs();
  const url = `${apiOrigin()}/v1/workspaces/${encodeURIComponent(ws)}`;
  const otelCard = showOtel && (
    <div
      className={cn(
        "grid gap-1.5 rounded-md border px-3 py-2.5 text-sm",
        plats.primary === "otel" ? "border-primary bg-brand-soft" : "bg-muted/40",
      )}
    >
      <div className="flex flex-wrap items-center gap-2">
        <b>Other or custom stack (OpenTelemetry)</b>
        {plats.primary === "otel" && <Tag className="bg-card text-primary border-transparent">Primary</Tag>}
      </div>
      <p className="text-muted-foreground leading-relaxed">
        Using Pipecat, Retell AI, Twilio, Deepgram Voice Agent, or your own stack? Stream turns and tool calls through OpenTelemetry, or post the full
        transcript after hangup. Pipecat exports directly; webhook-based stacks need a small bridge.
      </p>
      <HrefLink href={otelSettingsHref(ws)}>Set up OpenTelemetry</HrefLink>
    </div>
  );
  return (
    <div className={cn("overflow-x-auto", className)}>
      {plats.primary === "otel" && <div className="mb-3">{otelCard}</div>}
      <table className="w-full min-w-[720px] border-collapse text-left">
        <thead>
          <tr className="text-muted-foreground text-xs">
            <th className="border-b px-2 py-2 font-medium">Native platform</th>
            <th className="border-b px-2 py-2 font-medium">Instructions</th>
            <th className="border-b px-2 py-2 font-medium">Sessions, after a call</th>
            <th className="border-b px-2 py-2 font-medium">Real-time, during a call</th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map((r) => (
            <tr key={r.platform} className={cn(plats.primary === r.platform && "bg-brand-soft/40")}>
              <td className="border-b px-2 py-2 align-top text-sm font-semibold">
                <div className="flex flex-wrap items-center gap-1.5">
                  <PlatformLabel platform={r.platform} />
                  {plats.primary === r.platform && <Tag className="bg-brand-soft text-primary border-transparent text-xs">Primary</Tag>}
                </div>
              </td>
              <CellView cell={r.prompt} />
              <CellView cell={r.after} />
              <CellView cell={r.live} />
            </tr>
          ))}
        </tbody>
      </table>
      {plats.primary !== "otel" && otelCard && <div className="mt-3">{otelCard}</div>}
      <div className="bg-muted/40 mt-3 grid gap-2 rounded-md border px-3 py-2 text-sm">
        <div className="font-medium">
          Settings for LiveKit <code>attach()</code>
        </div>
        <p className="text-muted-foreground leading-relaxed">
          Set these where your agent runs. On LiveKit Cloud, add them as the agent's secrets (Agents, then your agent, then Secrets) and deploy again;
          running it yourself, put them in its environment. The token comes from{" "}
          <HrefLink href={settingsHref(ws, "access")}>Settings, then Access</HrefLink>, with the <b>runtime</b> and <b>ingest</b> scopes.
        </p>
        <pre className="bg-card overflow-x-auto rounded-md border px-2 py-1 text-xs">{`SOPOPS_URL=${url}\nSOPOPS_TOKEN=<your token>`}</pre>
        <p className="text-muted-foreground text-xs">With these, you don't need the LiveKit webhook: that's only for recording calls without code.</p>
      </div>
      <p className="text-muted-foreground mt-2 text-xs">
        Code samples are in the README, under <HrefLink href="https://github.com/sopops-dev/sopops#connect-your-agent">Connect your agent</HrefLink>.
      </p>
    </div>
  );
}
