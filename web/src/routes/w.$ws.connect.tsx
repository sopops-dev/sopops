import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { ArrowRight, Check, Copy, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { CopyBlock, ErrorBanner, Panel, Tag } from "@/components/bits";
import { PlatformIcon } from "@/components/brand-icon";
import { HrefLink, useGo } from "@/components/href-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { call, q, sdk, type ConnectOtelOut } from "@/lib/api";
import { useSessionStream } from "@/lib/live";
import { apiOrigin } from "@/lib/paths";
import { cn } from "@/lib/utils";
import { useSetUiMode, useWs, wsHref } from "@/lib/workspace";

export const Route = createFileRoute("/w/$ws/connect")({ component: ConnectPage });

type Door = "platform" | "livekit";
type ApiPlatform = "elevenlabs" | "vapi" | "retell";
type LiveKitMode = "otel" | "paste";

const API_PLATFORMS: { id: ApiPlatform; label: string }[] = [
  { id: "elevenlabs", label: "ElevenLabs" },
  { id: "vapi", label: "Vapi" },
  { id: "retell", label: "Retell" },
];

function ConnectPage() {
  const { ws } = useWs();
  const go = useGo();
  const qc = useQueryClient();
  const switchMode = useSetUiMode(ws);
  const [door, setDoor] = useState<Door>("platform");
  const [apiPlatform, setApiPlatform] = useState<ApiPlatform>("elevenlabs");
  const [apiKey, setApiKey] = useState("");
  const [lkMode, setLkMode] = useState<LiveKitMode>("otel");
  const [agentName, setAgentName] = useState("");
  const [rawPrompt, setRawPrompt] = useState("");
  const [otelInfo, setOtelInfo] = useState<ConnectOtelOut | null>(null);
  const [copiedEnv, setCopiedEnv] = useState(false);

  useSessionStream(ws);
  const latestOtel = useQuery({
    queryKey: ["ws", ws, "sessions", "latest-otel-connect"],
    enabled: door === "livekit" && lkMode === "otel",
    queryFn: () => call(sdk.listSessions({ path: { workspace: ws }, query: { platform: "otel", limit: 1 } })),
  });
  const hasOtelSession = (latestOtel.data?.items.length ?? 0) > 0;

  const refreshWorkspace = async () => {
    await Promise.all([
      qc.invalidateQueries({ queryKey: q.config(ws).queryKey }),
      qc.invalidateQueries({ queryKey: q.draft(ws).queryKey }),
      qc.invalidateQueries({ queryKey: q.releases(ws).queryKey }),
    ]);
  };

  const connectOtel = useMutation({
    mutationFn: (createNewToken: boolean) =>
      call(sdk.connectOtel({ path: { workspace: ws }, body: { platform: "livekit", create_new_token: createNewToken } })),
    onSuccess: async (data) => {
      setOtelInfo(data);
      await qc.invalidateQueries({ queryKey: q.config(ws).queryKey });
      toast.success(data.token ? "OpenTelemetry ingest token created." : "Using your existing OpenTelemetry ingest token.");
    },
  });

  const connectPlatform = useMutation({
    mutationFn: () =>
      call(sdk.connectPlatform({ path: { workspace: ws }, body: { platform: apiPlatform, api_key: apiKey.trim() } })),
    onSuccess: async (data) => {
      await refreshWorkspace();
      toast.success(`Connected ${data.agents.length} agent${data.agents.length === 1 ? "" : "s"}.`);
      go(wsHref(ws, "inbox"));
    },
  });

  const connectPrompt = useMutation({
    mutationFn: () =>
      call(
        sdk.connectPrompt({
          path: { workspace: ws },
          body: {
            agent_name: agentName.trim(),
            raw_prompt: rawPrompt.trim(),
            platform: "livekit",
            prompt_source: "pasted",
          },
        }),
      ),
    onSuccess: async (data) => {
      await refreshWorkspace();
      toast.success(`Saved prompts/instructions for ${data.agent_id}.`);
      go(wsHref(ws, "inbox"));
    },
  });

  const endpoint = `${apiOrigin()}${otelInfo?.endpoint_path ?? `/v1/workspaces/${encodeURIComponent(ws)}/otel`}`;
  const tokenPlaceholder = otelInfo?.token ?? (otelInfo?.token_prefix ? `<your token starting with ${otelInfo.token_prefix}>` : "<generating token...>");
  const envSnippet = `OTEL_EXPORTER_OTLP_ENDPOINT=${endpoint}\nOTEL_EXPORTER_OTLP_HEADERS="Authorization=Bearer ${tokenPlaceholder}"`;

  const copyEnv = async () => {
    try {
      await navigator.clipboard.writeText(envSnippet);
      setCopiedEnv(true);
      toast.success("Copied OpenTelemetry env vars.");
      setTimeout(() => setCopiedEnv(false), 1800);
    } catch {
      toast.error("Could not copy automatically. Select and copy the block instead.");
    }
  };

  return (
    <main className="mx-auto max-w-3xl px-4 py-10 md:px-8">
      <div className="mb-6">
        <h1 className="text-2xl font-semibold tracking-tight">Connect your agent</h1>
        <p className="text-muted-foreground mt-1 text-sm">
          We check your sessions against your prompts/instructions and surface what went wrong.
        </p>
      </div>

      {/* Two minimal doors with platform logos */}
      <div className="grid grid-cols-1 border border-input sm:grid-cols-2">
        <button
          type="button"
          onClick={() => setDoor("platform")}
          className={cn(
            "border-b p-4 text-left transition-colors sm:border-r sm:border-b-0",
            door === "platform" ? "bg-brand-soft shadow-[inset_0_-2px_0_var(--brand)]" : "bg-card hover:bg-muted",
          )}
        >
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-sm font-semibold">
            <span className="inline-flex items-center gap-1.5"><PlatformIcon platform="vapi" size={14} /> Vapi</span>
            <span className="text-muted-foreground">·</span>
            <span className="inline-flex items-center gap-1.5"><PlatformIcon platform="elevenlabs" size={14} /> ElevenLabs</span>
            <span className="text-muted-foreground">·</span>
            <span className="inline-flex items-center gap-1.5"><PlatformIcon platform="retell" size={14} /> Retell</span>
          </div>
          <div className="text-muted-foreground mt-1 text-xs">Paste an API key to check recent sessions now.</div>
        </button>
        <button
          type="button"
          onClick={() => {
            setDoor("livekit");
            if (!otelInfo && !connectOtel.isPending) connectOtel.mutate(false);
          }}
          className={cn(
            "p-4 text-left transition-colors",
            door === "livekit" ? "bg-brand-soft shadow-[inset_0_-2px_0_var(--brand)]" : "bg-card hover:bg-muted",
          )}
        >
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-sm font-semibold">
            <span className="inline-flex items-center gap-1.5"><PlatformIcon platform="livekit" size={14} /> LiveKit</span>
            <span className="text-muted-foreground">·</span>
            <span className="inline-flex items-center gap-1.5"><PlatformIcon platform="pipecat" size={14} /> Pipecat</span>
            <span className="text-muted-foreground">·</span>
            <span>Custom</span>
          </div>
          <div className="text-muted-foreground mt-1 text-xs">Connect via OpenTelemetry or paste your prompts/instructions.</div>
        </button>
      </div>

      {door === "platform" ? (
        <Panel className="mt-4">
          <div className="grid gap-4">
            <div className="flex flex-wrap gap-2">
              {API_PLATFORMS.map(({ id, label }) => (
                <Button
                  key={id}
                  size="sm"
                  variant={apiPlatform === id ? "default" : "outline"}
                  onClick={() => {
                    setApiPlatform(id);
                    connectPlatform.reset();
                  }}
                  className="gap-1.5"
                >
                  <PlatformIcon platform={id} size={14} />
                  {label}
                </Button>
              ))}
            </div>

            {connectPlatform.isError && <ErrorBanner error={connectPlatform.error} />}

            <div className="grid gap-2">
              <label htmlFor="connect-api-key" className="text-muted-foreground text-xs font-semibold uppercase tracking-wide">
                API Key
              </label>
              <div className="flex flex-col gap-2 sm:flex-row">
                <Input
                  id="connect-api-key"
                  type="password"
                  placeholder={`Paste your ${API_PLATFORMS.find((p) => p.id === apiPlatform)?.label} API key`}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                />
                <Button disabled={!apiKey.trim() || connectPlatform.isPending} onClick={() => connectPlatform.mutate()}>
                  {connectPlatform.isPending ? "Connecting…" : "Connect"} <ArrowRight className="ml-1 size-4" />
                </Button>
              </div>
              <p className="text-muted-foreground text-xs">
                Read-only key is enough. We pull your agents and last 7 days of sessions automatically.
              </p>
            </div>
          </div>
        </Panel>
      ) : (
        <Panel
          className="mt-4"
          title={
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="inline-flex items-center gap-2">
                <PlatformIcon platform="livekit" size={14} />
                <PlatformIcon platform="pipecat" size={14} />
                <span>LiveKit, Pipecat &amp; Custom</span>
              </span>
              <div className="inline-flex border border-input font-normal">
                <button
                  type="button"
                  onClick={() => {
                    setLkMode("otel");
                    if (!otelInfo && !connectOtel.isPending) connectOtel.mutate(false);
                  }}
                  className={cn(
                    "px-2.5 py-1 text-xs font-medium",
                    lkMode === "otel" ? "bg-foreground text-background" : "bg-card text-foreground hover:bg-muted",
                  )}
                >
                  OpenTelemetry
                </button>
                <button
                  type="button"
                  onClick={() => setLkMode("paste")}
                  className={cn(
                    "border-l px-2.5 py-1 text-xs font-medium",
                    lkMode === "paste" ? "bg-foreground text-background" : "bg-card text-foreground hover:bg-muted",
                  )}
                >
                  Paste prompts/instructions
                </button>
              </div>
            </div>
          }
        >
          {lkMode === "otel" ? (
            <div className="grid gap-4 text-sm">
              <p className="text-muted-foreground">
                Add these environment variables to your{" "}
                <span className="text-foreground inline-flex items-center gap-1 align-middle font-medium">
                  <PlatformIcon platform="livekit" size={13} /> LiveKit
                </span>{" "}
                or{" "}
                <span className="text-foreground inline-flex items-center gap-1 align-middle font-medium">
                  <PlatformIcon platform="pipecat" size={13} /> Pipecat
                </span>{" "}
                agent to send sessions and prompts/instructions automatically.
              </p>
              {connectOtel.isError && <ErrorBanner error={connectOtel.error} />}
              <CopyBlock label="Environment variables" text={envSnippet} />
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Tag className={hasOtelSession ? "bg-brand-soft text-primary border-primary" : ""}>
                    {hasOtelSession ? "Connected" : "Waiting for first session"}
                  </Tag>
                  <Button size="sm" variant="outline" onClick={copyEnv}>
                    {copiedEnv ? <Check className="mr-1 size-3.5" /> : <Copy className="mr-1 size-3.5" />}
                    {copiedEnv ? "Copied" : "Copy env vars"}
                  </Button>
                  {otelInfo?.has_existing_token && (
                    <Button size="sm" variant="ghost" disabled={connectOtel.isPending} onClick={() => connectOtel.mutate(true)}>
                      <RefreshCw className="mr-1 size-3.5" /> Mint new token
                    </Button>
                  )}
                </div>
                <Button onClick={() => go(wsHref(ws, "inbox"))}>
                  Go to Inbox <ArrowRight className="ml-1 size-4" />
                </Button>
              </div>
            </div>
          ) : (
            <div className="grid gap-4 text-sm">
              <p className="text-muted-foreground">
                Paste your agent&apos;s current prompts/instructions, or extract them from your repo.
              </p>
              {connectPrompt.isError && <ErrorBanner error={connectPrompt.error} />}
              <div className="grid gap-2">
                <label htmlFor="connect-agent-name" className="text-muted-foreground text-xs font-semibold uppercase tracking-wide">
                  Agent name
                </label>
                <Input
                  id="connect-agent-name"
                  placeholder="e.g. harbor-lane-host"
                  value={agentName}
                  onChange={(e) => setAgentName(e.target.value)}
                />
              </div>
              <div className="grid gap-2">
                <label htmlFor="connect-raw-prompt" className="text-muted-foreground text-xs font-semibold uppercase tracking-wide">
                  Prompts/instructions
                </label>
                <Textarea
                  id="connect-raw-prompt"
                  rows={6}
                  placeholder="Paste your agent's current system prompts/instructions here..."
                  value={rawPrompt}
                  onChange={(e) => setRawPrompt(e.target.value)}
                />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <HrefLink href={wsHref(ws, "import")} className="text-xs">
                  Extract from your repo instead →
                </HrefLink>
                <Button
                  disabled={!agentName.trim() || !rawPrompt.trim() || connectPrompt.isPending}
                  onClick={() => connectPrompt.mutate()}
                >
                  {connectPrompt.isPending ? "Saving…" : "Save & continue"} <ArrowRight className="ml-1 size-4" />
                </Button>
              </div>
            </div>
          )}
        </Panel>
      )}

      <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t pt-4 text-xs">
        <span className="text-muted-foreground">Already manage modular prompts/instructions or want Git releases right away?</span>
        <Button
          size="sm"
          variant="ghost"
          disabled={switchMode.isPending}
          onClick={() =>
            switchMode.mutate("studio", {
              onSuccess: () => go(wsHref(ws, "overview")),
              onError: () => toast.error("Could not open SOP Studio."),
            })
          }
        >
          Open SOP Studio <ArrowRight className="ml-1 size-3.5" />
        </Button>
      </div>
    </main>
  );
}
