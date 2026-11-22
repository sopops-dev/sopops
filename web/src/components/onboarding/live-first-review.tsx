import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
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
  livekit: "LiveKit",
  elevenlabs: "ElevenLabs",
  vapi: "Vapi",
} as const;
type Platform = keyof typeof platforms;

export function LiveFirstReview({ importId }: { importId?: string }) {
  const { ws } = useWs();
  const go = useGo();
  const [platform, setPlatform] = useState<Platform>("livekit");
  const [stage, step] = useState<"platform" | "hosting" | "source">("platform");
  const [hosting, setHosting] = useState<"cloud" | "self">("cloud");
  const [source, chooseSource] = useState<"credentials" | "agent" | "paste">(
    "credentials",
  );
  const [credential, setCredential] = useState("");
  const projectInput = useRef<HTMLInputElement>(null);
  const credentialInput = useRef<HTMLInputElement>(null);
  const [available, setAvailable] = useState<
    { id: string; name: string }[] | null
  >(null);
  const [picked, pick] = useState("");
  const selfHosted = platform === "livekit" && hosting === "self";
  const platformLabel =
    platform === "livekit"
      ? selfHosted
        ? "self-hosted LiveKit"
        : "LiveKit Cloud"
      : platforms[platform];
  const [name, setName] = useState("");
  const [instructions, setInstructions] = useState("");
  const [error, setError] = useState<unknown>(null);
  const enterPlatform = (next: Platform) => {
    setPlatform(next);
    setHosting("cloud");
    chooseSource("credentials");
    setCredential("");
    setAvailable(null);
    pick("");
    setError(null);
    step(next === "livekit" ? "hosting" : "source");
  };
  const start = async () => {
    setError(null);
    try {
      let id: string;
      if (source === "credentials" && available === null) {
        const key = credentialInput.current?.value.trim() ?? "";
        if (!key) throw new Error(platform === "livekit" ? "Enter your LiveKit Cloud session token." : "Enter your API key.");
        if (platform === "livekit") {
          const input = projectInput.current?.value.trim() ?? "";
          const projectId = input.match(/^https:\/\/cloud\.livekit\.io\/projects\/(p_[a-zA-Z0-9]+)(?:[/?#].*)?$/)?.[1] ?? input;
          if (!/^p_[a-zA-Z0-9]+$/.test(projectId)) {
            projectInput.current?.focus();
            throw new Error("Enter the project ID beginning with p_, or paste its LiveKit Cloud dashboard URL.");
          }
          const rooms = await call(
            sdk.previewLivekitCloud({
              path: { workspace: ws },
              body: {
                project_id: projectId,
                session_token: key,
              },
            }),
          );
          setAvailable(rooms.map((room, i) => ({ id: String(i), name: room })));
          setCredential("");
        } else {
          const agents = await call(
            sdk.listPlatformAgents({
              body: { platform, api_key: key },
            }),
          );
          setCredential(key);
          setAvailable(agents);
          pick(agents[0]?.id || "");
        }
        return;
      }
      if (source === "credentials" && platform === "livekit") {
        chooseSource("paste");
        return;
      }
      if (source === "credentials" && platform !== "livekit") {
        const created = await call(
          sdk.createImport({
            path: { workspace: ws },
            body: {
              platform: {
                platform,
                api_key: credential.trim(),
                agent_ids: [picked],
              },
            },
          }),
        );
        setCredential("");
        id = created.id;
      } else if (source === "paste") {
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
  const total = platform === "livekit" ? 4 : 3;
  if (importId)
    return (
      <Handoff
        key={importId}
        id={importId}
        platformLabel={platformLabel}
        total={total}
      />
    );
  const labels = {
    credentials:
      available === null
        ? "Check credentials"
        : platform === "livekit"
          ? "Continue to instructions"
          : "Import selected agent",
    agent: "Create my prompt",
    paste: "Send instructions",
  };
  return (
    <StepShell
      title={
        stage === "platform"
          ? "Where does your agent run?"
          : stage === "hosting"
            ? "How do you host LiveKit?"
            : source === "credentials"
              ? "Connect " + platformLabel
              : "Bring in your agent’s instructions"
      }
      position={stage === "platform" ? 1 : stage === "hosting" ? 2 : total - 1}
      total={total}
      back={
        stage === "platform"
          ? undefined
          : () => {
              setError(null);
              setCredential("");
              setAvailable(null);
              step(
                stage === "source" && platform === "livekit"
                  ? "hosting"
                  : "platform",
              );
            }
      }
      primary={{
        label: stage === "source" ? labels[source] : "Next",
        disabled:
          stage === "source" &&
          (source === "paste"
            ? !instructions.trim() || !name.trim()
            : source === "credentials" &&
              available !== null && platform !== "livekit" && !picked),
        run:
          stage === "source"
            ? start
            : stage === "hosting"
              ? () => {
                  chooseSource(selfHosted ? "agent" : "credentials");
                  step("source");
                }
              : () => enterPlatform(platform),
      }}
    >
      {stage === "hosting" ? (
        <div className="grid gap-2">
          {(["cloud", "self"] as const).map((h) => (
            <Button
              type="button"
              key={h}
              aria-pressed={hosting === h}
              variant={hosting === h ? "default" : "outline"}
              onClick={() => {
                setHosting(h);
                chooseSource(h === "self" ? "agent" : "credentials");
                step("source");
              }}
            >
              {h === "cloud" ? "LiveKit Cloud" : "Self-hosted LiveKit"}
            </Button>
          ))}
        </div>
      ) : stage === "platform" ? (
        <div className="grid gap-2">
          {(Object.keys(platforms) as Platform[]).map((p) => (
            <Button
              type="button"
              key={p}
              aria-pressed={platform === p}
              variant={platform === p ? "default" : "outline"}
              onClick={() => enterPlatform(p)}
            >
              <PlatformIcon platform={p} />
              {platforms[p]}
            </Button>
          ))}
        </div>
      ) : (
        <div className="grid gap-4">
          {!selfHosted && (
            <div className="flex flex-wrap gap-2">
              {(["credentials", "agent", "paste"] as const).map((type) => (
                <Button
                  key={type}
                  type="button"
                  variant={source === type ? "default" : "outline"}
                  onClick={() => {
                    if (type !== source) {
                      setCredential("");
                      setAvailable(null);
                      pick("");
                    }
                    chooseSource(type);
                    setError(null);
                  }}
                >
                  {type === "credentials"
                    ? "Connect platform"
                    : type === "agent"
                      ? "Claude Code or Codex"
                      : "Paste instructions"}
                </Button>
              ))}
            </div>
          )}
          {source === "credentials" ? (
            <div className="grid gap-3">
              {available === null ? (
                <>
                  {platform === "livekit" && (
                    <>
                      <label>
                        Project ID
                        <Input
                          placeholder="Project ID or dashboard URL"
                          required
                          ref={projectInput}
                        />
                      </label>
                      <p className="text-sm">
                        Use a LiveKit project admin account for transcript
                        access. Sign in locally with{" "}
                        <code>lk cloud auth --user-auth</code> and use its
                        session token.{" "}
                        <a
                          className="underline"
                          href="https://docs.livekit.io/reference/api/#use-a-token-in-a-script"
                          target="_blank"
                          rel="noreferrer"
                        >
                          Find your session token
                        </a>
                      </p>
                    </>
                  )}
                  <label>
                    {platform === "livekit"
                      ? "LiveKit Cloud session token"
                      : platform === "elevenlabs"
                        ? "ElevenLabs API key"
                        : "Vapi private API key"}
                    <Input
                      type="password"
                      required
                      ref={credentialInput}
                      autoComplete="off"
                      value={credential}
                      onChange={(e) => setCredential(e.target.value)}
                    />
                  </label>
                  <p className="text-sm text-muted-foreground">
                    {platform === "livekit"
                      ? "Preview up to 50 recent rooms in this project."
                      : "Use a key with permission to read agents and their instructions."}{" "}
                    Your credential is used for this import only.
                  </p>
                </>
              ) : platform === "livekit" ? (
                <>
                  <b>Project access verified</b>
                  <p>
                    {available.length} recent rooms returned from the past seven
                    days.
                  </p>
                  {available.length > 0 && (
                    <details>
                      <summary>View rooms</summary>
                      <ul>
                        {available.map((a) => (
                          <li key={a.id}>{a.name}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </>
              ) : available.length ? (
                <label>
                  Choose an agent
                  <select
                    className="block w-full border bg-card p-2"
                    value={picked}
                    onChange={(e) => pick(e.target.value)}
                  >
                    {available.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </select>
                </label>
              ) : (
                <p>This key can’t see any agents.</p>
              )}
              {available !== null && (
                <Button
                  type="button"
                  variant="link"
                  onClick={() => {
                    setAvailable(null);
                    setCredential("");
                    pick("");
                  }}
                >
                  Use different credentials
                </Button>
              )}
            </div>
          ) : source === "agent" ? (
            <p className="text-sm">
              Copy a prompt into your coding agent to find your {platformLabel}{" "}
              instructions and send them to this workspace.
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

function Handoff({
  id,
  platformLabel,
  total,
}: {
  id: string;
  platformLabel: string;
  total: number;
}) {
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
    `Help me review one ${platformLabel} agent from this repository in my sopops workspace "${ws}". Use the local sopops API at ${apiOrigin()}/v1/onboarding with this header on each request:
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
      position={total}
      total={total}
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
