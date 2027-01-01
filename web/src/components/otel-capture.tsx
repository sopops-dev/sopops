import { useQuery } from "@tanstack/react-query";
import { Activity, Copy } from "lucide-react";
import { toast } from "sonner";
import { call, sdk } from "@/lib/api";
import { useSessionStream } from "@/lib/live";
import { when } from "@/lib/kinds";
import { apiOrigin } from "@/lib/paths";
import { settingsHref, useWs, wsHref } from "@/lib/workspace";
import { ErrorBanner, Panel, Tag } from "./bits";
import { PlatformIcon } from "./brand-icon";
import { HrefLink } from "./href-link";
import { Button } from "./ui/button";

const OTEL_DOCS = "https://sopops.dev/docs/opentelemetry";
export const otelSettingsHref = (ws: string) => `${settingsHref(ws, "platforms")}#opentelemetry`;

export function OtelCapture({ primary = false }: { primary?: boolean }) {
  const { ws } = useWs();
  useSessionStream(ws);
  const latest = useQuery({
    queryKey: ["ws", ws, "sessions", "latest-otel"],
    queryFn: () => call(sdk.listSessions({ path: { workspace: ws }, query: { platform: "otel", limit: 1 } })),
  });
  const session = latest.data?.items[0];
  const endpoint = `${apiOrigin()}/v1/workspaces/${encodeURIComponent(ws)}/otel`;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(endpoint);
      toast.success("Exporter endpoint copied.");
    } catch {
      toast.error("Couldn't copy the endpoint. Select and copy it instead.");
    }
  };

  return (
    <div id="opentelemetry" className="scroll-mt-24">
      <Panel
        title={
          <span className="flex items-center gap-2">
            <Activity className="size-4" /> Other or custom stack (OpenTelemetry)
            {primary && <Tag className="bg-brand-soft text-primary border-transparent">Primary</Tag>}
          </span>
        }
      >
        <div className="grid gap-4 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-muted-foreground">
              Stream calls through OpenTelemetry or post the full transcript after hangup. Call capture only: instruction publishing, discovery and backfill are
              for native platforms.
            </p>
            {latest.isSuccess && <Tag>{session ? "Calls received" : "Waiting for first call"}</Tag>}
          </div>
          <ul className="text-muted-foreground grid list-disc gap-1 pl-5">
            <li>
              <b className="text-foreground">Direct OTLP export:</b>{" "}
              <span className="inline-flex items-center gap-1 align-middle"><PlatformIcon platform="livekit" size={13} /> LiveKit</span>,{" "}
              <span className="inline-flex items-center gap-1 align-middle"><PlatformIcon platform="pipecat" size={13} /> Pipecat</span>, or any agent with GenAI or OpenInference tracing.
            </li>
            <li>
              <b className="text-foreground">Webhook bridge or custom instrumentation:</b>{" "}
              <span className="inline-flex items-center gap-1 align-middle"><PlatformIcon platform="retell" size={13} /> Retell AI</span>, Twilio, Deepgram Voice Agent, or your own server.
            </li>
          </ul>
          <ol className="grid list-decimal gap-2 pl-5">
            <li><HrefLink href={settingsHref(ws, "access")}>Create a workspace token</HrefLink> with the <code>ingest</code> scope.</li>
            <li>
              <span>Set your exporter to OTLP/HTTP. Use this base endpoint and send <code>Authorization: Bearer &lt;token&gt;</code>.</span>
              <div className="mt-2 flex items-center gap-2 rounded-md border bg-muted/40 px-3 py-2">
                <code className="min-w-0 flex-1 break-all text-xs">{endpoint}</code>
                <Button size="icon-sm" variant="ghost" aria-label="Copy exporter endpoint" onClick={copy}><Copy /></Button>
              </div>
            </li>
            <li>Enable transcript export and make a test call. Turns can appear during the call. SOP checks start once it closes.</li>
          </ol>
          {latest.isError && <ErrorBanner error={latest.error} />}
          {session && (
            <p className="text-muted-foreground">
              Latest call: <HrefLink href={wsHref(ws, "sessions", session.id)}>{session.agent_id ?? session.agent_ref ?? "Unknown agent"}, {when(session.started_at)}</HrefLink>
            </p>
          )}
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            <HrefLink href={`${wsHref(ws, "sessions")}?platform=otel`}>View OpenTelemetry sessions</HrefLink>
            <a className="text-primary hover:underline" href={OTEL_DOCS}>Exporter setup and post-call fallback</a>
          </div>
        </div>
      </Panel>
    </div>
  );
}
