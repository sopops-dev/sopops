import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, sdk } from "@/lib/api";
import { iq, kickoffFor, rememberKickoff } from "@/lib/onboarding";
import { apiOrigin } from "@/lib/paths";
import { useWs, wsHref } from "@/lib/workspace";
import { CopyBlock, ErrorBanner } from "../bits";
import { PlatformIcon } from "../brand-icon";
import { HrefLink, useGo } from "../href-link";
import { StepShell } from "../setup";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Textarea } from "../ui/textarea";

const platforms = {
  livekit: "LiveKit Cloud",
  elevenlabs: "ElevenLabs",
  vapi: "Vapi",
} as const;
type Platform = keyof typeof platforms;

export function LiveFirstReview({ importId }: { importId?: string }) {
  const { ws } = useWs();
  const go = useGo();
  const [platform, setPlatform] = useState<Platform>("livekit");
  const [source, chooseSource] = useState<"agent" | "paste" | null>(null);
  const [name, setName] = useState("");
  const [instructions, setInstructions] = useState("");
  const [error, setError] = useState<unknown>(null);
  const start = async () => {
    setError(null);
    try {
      let id: string;
      if (source === "paste") {
        const created = await call(
          sdk.createImport({
            path: { workspace: ws },
            body: {
              sources: [
                {
                  name: name.trim(),
                  platform,
                  prompt: instructions.trim(),
                  tools: [],
                },
              ],
            },
          }),
        );
        id = created.id;
      } else {
        const k = await call(
          sdk.startAgentImport({
            path: { workspace: ws },
            body: { mode: "hosted", server_url: apiOrigin() },
          }),
        );
        rememberKickoff(k);
        id = k.import.id;
      }
      await go(
        wsHref(ws, "first-review") + "?import=" + encodeURIComponent(id),
      );
    } catch (e) {
      setError(e);
    }
  };
  if (importId) return <Handoff key={importId} id={importId} platform={platform} />;
  return (
    <StepShell
      title={
        source
          ? "Bring in your agent’s instructions"
          : "Where does your agent run?"
      }
      position={source ? 2 : 1}
      total={3}
      sub={
        source
          ? "Use your current instructions to prepare the first review."
          : "Start with one agent from your own workspace."
      }
      back={
        source
          ? () => {
              chooseSource(null);
              setError(null);
            }
          : undefined
      }
      primary={{
        label: !source
          ? "Next"
          : source === "agent"
            ? "Create my prompt"
            : "Send instructions",
        disabled: source === "paste" && (!instructions.trim() || !name.trim()),
        run: source ? start : () => chooseSource("agent"),
      }}
    >
      {!source ? (
        <div className="grid gap-2">
          {(Object.keys(platforms) as Platform[]).map((p) => (
            <Button
              type="button"
              key={p}
              aria-pressed={platform === p}
              variant={platform === p ? "default" : "outline"}
              onClick={() => setPlatform(p)}
            >
              <PlatformIcon platform={p} />
              {platforms[p]}
            </Button>
          ))}
        </div>
      ) : (
        <div className="grid gap-4">
          <div className="flex flex-wrap gap-2">
            {(["agent", "paste"] as const).map((type) => (
              <Button
                key={type}
                type="button"
                variant={source === type ? "default" : "outline"}
                onClick={() => {
                  chooseSource(type);
                  setError(null);
                }}
              >
                {type === "agent"
                  ? "Claude Code or Codex"
                  : "Paste instructions"}
              </Button>
            ))}
          </div>
          {source === "agent" ? (
            <p className="text-sm">
              Copy a prompt into your coding agent to find your{" "}
              {platforms[platform]} instructions and send them to this
              workspace.
            </p>
          ) : (
            <>
              <label>
                Agent name
                <Input value={name} onChange={(e) => setName(e.target.value)} />
              </label>
              <label>
                Current instructions
                <Textarea
                  value={instructions}
                  onChange={(e) => setInstructions(e.target.value)}
                />
              </label>
              <p className="text-sm text-muted-foreground">
                Pasted instructions use the workspace’s configured AI model.
                Claude Code or Codex can run the extraction with your own agent.
              </p>
            </>
          )}
          {error != null && <ErrorBanner error={error} />}
        </div>
      )}
    </StepShell>
  );
}

function Handoff({ id, platform }: { id: string; platform: Platform }) {
  const { ws } = useWs();
  const go = useGo();
  const imp = useQuery(iq.one(ws, id));
  const waiting =
    imp.data?.status === "waiting" || imp.data?.status === "running";
  const events = useQuery(iq.events(ws, id, waiting));
  const k = kickoffFor(id);
  const back = () => {
    void go(wsHref(ws, "first-review"));
  };
  const prompt =
    k &&
    `Help me review one ${platforms[platform]} agent from this repository in my sopops workspace "${ws}". Use the local sopops API at ${apiOrigin()}/v1/onboarding with this header on each request:
Authorization: Bearer ${k.token}
Keep that credential local and out of files and logs.

GET /session to verify the destination. Find the agent’s current instructions and show me the agent, source and destination before transferring them. If there are several agents, ask me which one. After I confirm, POST /extraction with {"prompts":[{"name":"…","platform":"…","platform_id":"…","prompt":"…","tools":[]}]}. Follow its returned guide and proposal schema, preserving the original wording. POST /progress with step and message as you work. PUT /proposal with proposal and originals. Leave my production prompt and repository unchanged.`;
  return (
    <StepShell
      title={
        imp.data?.status === "ready"
          ? "Your instructions are ready to review"
          : "Send instructions to your workspace"
      }
      position={3}
      total={3}
      back={back}
      primary={{
        label: "Review instructions",
        disabled: imp.data?.status !== "ready",
        run: async () => {
          await go(wsHref(ws, "settings", "import", id));
        },
      }}
    >
      {imp.isError && <ErrorBanner error={imp.error} />}
      {imp.data?.source === "agent" &&
        waiting &&
        (prompt ? (
          <>
            <p className="mb-3 text-sm">
              Paste this in Claude Code or Codex on this Mac, with your agent’s
              repository open. This workspace token expires in two hours.
            </p>
            <CopyBlock
              label="Prompt for Claude Code or Codex"
              text={prompt}
              rows={6}
            />
          </>
        ) : (
          <p className="text-sm">
            The prompt was shown when this import started.{" "}
            <HrefLink href={wsHref(ws, "first-review")}>
              Start a fresh handoff
            </HrefLink>{" "}
            if you need another.
          </p>
        ))}
      <div aria-live="polite" className="mt-4 border-t pt-4 text-sm">
        {imp.data?.error ||
          events.data?.at(-1)?.message ||
          (waiting ? "Waiting for your instructions…" : imp.data?.status)}
      </div>
    </StepShell>
  );
}
