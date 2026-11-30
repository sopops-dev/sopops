import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { Start } from "@/lib/api";
import { requestPairing } from "@/lib/socket-pairing";
import { iq, kickoffFor } from "@/lib/onboarding";
import { apiOrigin } from "@/lib/paths";
import { useWs, wsHref } from "@/lib/workspace";
import { useAuth } from "@/lib/auth";
import { ListChecks, Zap } from "lucide-react";
import { CopyBlock, ErrorBanner } from "../bits";
import { PlatformIcon } from "../brand-icon";
import { HrefLink, useGo } from "../href-link";
import { StepShell } from "../setup";
import { Button } from "../ui/button";
import { GuidedReview, REVIEW_PLATFORM } from "./guided-review";
import { usePlatforms } from "@/lib/platforms";
import { useSavePlatforms } from "../setup";

export function LiveFirstReview({
  importId,
  guidedId,
}: {
  importId?: string;
  guidedId?: string;
}) {
  const { ws } = useWs();
  const go = useGo();
  const [hosting, setHosting] = useState(false);
  const [platform, setPlatform] = useState<Start["platform"] | "LiveKit" | "">(
    "",
  );
  const [error, setError] = useState("");
  const plats = usePlatforms();
  const savePlatforms = useSavePlatforms();
  const [mode, setMode] = useState<"step" | "auto" | null>(null);
  const [introduced, setIntroduced] = useState(false);
  const user = useAuth().data?.user;
  const first = (user?.name || "").trim().split(/\s+/)[0];
  if (guidedId) return <GuidedReview key={guidedId} id={guidedId} />;
  if (importId)
    return <Handoff id={importId} platformLabel="voice" total={3} />;
  async function next() {
    if (platform === "LiveKit") {
      setHosting(true);
      setPlatform("");
      return;
    }
    if (!platform) return;
    try {
      const k = await requestPairing(ws, { platform, mode: mode ?? "step" });
      // The platform picked here is the team's, so setup and home don't ask for it again.
      const pick = REVIEW_PLATFORM[platform];
      if (pick && !plats.selected?.includes(pick))
        await savePlatforms([...(plats.selected ?? []), pick]).catch(() => {});
      await go(
        wsHref(ws, "first-review") + "?guided=" + encodeURIComponent(k.id),
      );
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "Could not start setup. Try again.",
      );
    }
  }
  if (!introduced)
    return (
      <StepShell
        title={`Hi${first ? " " + first : ""}, let’s grade one of your agent’s real calls`}
        sub="A quick look at sopops: we grade one of your real calls against your agent’s instructions."
        position={1}
        total={3}
        primary={{
          label: "Next",
          disabled: !mode,
          run: () => setIntroduced(true),
        }}
        wide
      >
        <ol className="mb-8 grid list-decimal gap-1.5 pl-5 text-[15px] leading-relaxed">
          <li>
            Connect your coding agent in your agent’s project
            <p className="mt-0.5 text-sm italic text-muted-foreground">
              Ideally it has access to your agent’s instructions/prompts and
              sessions.
            </p>
          </li>
          <li>Pick the agent to review</li>
          <li>Pick a call you’re OK with us analyzing</li>
          <li>We grade it</li>
          <li>You review the grade</li>
        </ol>
        <p className="mb-3 text-sm font-semibold">
          How should your coding agent work?
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          {(
            [
              [
                "step",
                "Step-by-step",
                ListChecks,
                "Approve each step and our access as we go.",
              ],
              [
                "auto",
                "YOLO",
                Zap,
                "Claude / Codex picks the agent and call (steps 2–4). Come back when the grade is ready.",
              ],
            ] as const
          ).map(([value, label, Icon, detail]) => (
            <button
              type="button"
              key={value}
              aria-pressed={mode === value}
              onClick={() => setMode(value)}
              className={
                "grid content-start gap-2 border p-4 text-left text-sm leading-relaxed transition-colors " +
                (mode === value
                  ? "border-primary bg-primary/10"
                  : "border-border hover:border-primary/60")
              }
            >
              <span className="flex items-center gap-2 font-semibold">
                <Icon aria-hidden className="size-4 text-primary" />
                {label}
              </span>
              <span className="text-muted-foreground">{detail}</span>
            </button>
          ))}
        </div>
      </StepShell>
    );
  return (
    <StepShell
      title={
        hosting ? "How do you host LiveKit?" : "Where does your agent run?"
      }
      sub="Choose the platform for the first agent you want to review."
      position={hosting ? 3 : 2}
      total={3}
      back={
        hosting
          ? () => {
              setHosting(false);
              setPlatform("LiveKit");
            }
          : () => setIntroduced(false)
      }
      primary={{ label: "Next", disabled: !platform, run: next }}
      error={error}
    >
      <div className="grid gap-2">
        {(hosting
          ? (["LiveKit Cloud", "Self-hosted LiveKit"] as const)
          : (["LiveKit", "ElevenLabs", "Vapi"] as const)
        ).map((p) => (
          <Button
            type="button"
            key={p}
            aria-pressed={platform === p}
            variant={platform === p ? "default" : "outline"}
            onClick={() => setPlatform(p)}
          >
            <PlatformIcon
              platform={
                p.includes("LiveKit")
                  ? "livekit"
                  : (p.toLowerCase() as "elevenlabs" | "vapi")
              }
            />
            {p}
          </Button>
        ))}
      </div>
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
              Paste this in Claude / Codex on this Mac, with your agent’s
              repository open. This workspace token expires in two hours.
            </p>
            <CopyBlock
              label="Prompt for Claude / Codex"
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
