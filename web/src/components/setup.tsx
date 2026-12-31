// Setting up, one question per screen: the frame every step shares ("Step 3 of 8", a progress bar, Back and one main
// button), the platform cards, a join link to copy, and the steps that happen inside a team (people, platforms,
// agents, publishing and connecting calls). The steps before the team exists (name, email and password, team name)
// are on /welcome; joining a team is on /join.
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Copy } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { toast } from "sonner";
import { type JoinLinkCreated, call, sdk } from "@/lib/api";
import { plural, when } from "@/lib/kinds";
import { type PrimaryPlatform, platformsOf, primaryPlatformLabel, usePlatforms } from "@/lib/platforms";
import { FLOWS, type Flow, STEP_TITLE, type StepKey, checklist, nextStep, prevStep, setupHref, setupProgress, stepNumber } from "@/lib/setup";
import { useAuth } from "@/lib/auth";
import { useCallsConnected } from "@/lib/connected";
import { cn } from "@/lib/utils";
import { settingsHref, useWs, wsHref } from "@/lib/workspace";
import { fmtDay } from "@/lib/format";
import { AIModelsForm, useAISettings } from "./ai-models";
import { Banner, Tag } from "./bits";
import { PlatformIcon } from "./brand-icon";
import { ConnectGuide } from "./connect-guide";
import { useGo } from "./href-link";
import { Logo } from "./logo";
import { BlocksExample } from "./onboarding/blocks-diagram";
import { otelSettingsHref } from "./otel-capture";
import { Button } from "./ui/button";
import { Label } from "./ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select";
import { TourPrompt } from "./tour";

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

// --- the frame ------------------------------------------------------------------------------------------

export type Primary = { label: string; disabled?: boolean; run: () => void | Promise<void> };

/** "Step 3 of 8" and a bar with one segment per step. */
export function StepProgress({ flow, step, total: count }: { flow: Flow; step: StepKey; total?: number }) {
  const n = stepNumber(flow, step);
  return <NumberedProgress n={n} total={count ?? FLOWS[flow].length} />;
}

function NumberedProgress({ n, total }: { n: number; total: number }) {
  return (
    <div className="mb-5">
      <div className="text-muted-foreground mb-2 text-sm font-medium">
        Step {n} of {total}
      </div>
      <div className="flex gap-1" role="progressbar" aria-label="Setup" aria-valuemin={1} aria-valuemax={total} aria-valuenow={n}>
        {Array.from({ length: total }, (_, i) => (
          <span key={i} className={cn("h-1.5 flex-1 rounded-full", i < n ? "bg-primary" : "bg-muted")} />
        ))}
      </div>
    </div>
  );
}

/**
 * One step: the question, what it's for, its answer, Back, and one main button. `aside` sits left of the main button
 * (a "Skip for now"). `exit` is a quiet link in the corner, to leave setup and come back to it later.
 */
type SetupPosition = { flow: Flow; step: StepKey; total?: number } | { title: string; position: number; total: number };

export function StepShell({
  sub,
  children,
  back,
  primary,
  aside,
  exit,
  error,
  wide,
  ...position
}: SetupPosition & {
  sub?: ReactNode;
  children?: ReactNode;
  back?: () => void;
  primary: Primary;
  aside?: ReactNode;
  exit?: ReactNode;
  error?: string | null;
  wide?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy || primary.disabled) return;
    setBusy(true);
    try {
      await primary.run();
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="flex min-h-screen flex-col items-center px-4 pt-[8vh] pb-10">
      <div className={cn("bg-card w-full rounded-xl border px-5 py-6 shadow-sm sm:px-7 sm:py-7", wide ? "max-w-[800px] lg:max-w-[1040px] xl:max-w-[1240px]" : "max-w-[520px]")}>
        <div className="mb-6 flex items-center gap-2 text-lg font-semibold">
          <Logo /> sopops
          <span className="flex-1" />
          {exit}
        </div>
        {"flow" in position ? (
          position.flow !== "review" && <StepProgress flow={position.flow} step={position.step} total={position.total} />
        ) : (
          <NumberedProgress n={position.position} total={position.total} />
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <h1 className="mb-2 text-2xl font-semibold">{"flow" in position ? STEP_TITLE[position.step] : position.title}</h1>
          {sub && <p className="text-muted-foreground mb-5 text-sm leading-relaxed">{sub}</p>}
          {children}
          {error && (
            <Banner tone="err" className="mt-4 mb-0">
              {error}
            </Banner>
          )}
          <div className="mt-6 flex flex-wrap items-center gap-2">
            {back && (
              <Button type="button" variant="ghost" className="-ml-2" onClick={back}>
                <ArrowLeft /> Back
              </Button>
            )}
            <span className="flex-1" />
            {aside}
            <Button type="submit" className="ml-auto h-10 min-w-28 text-sm" disabled={busy || primary.disabled}>
              {primary.label}
            </Button>
          </div>
        </form>
      </div>
      <p className="text-muted-foreground mt-4 text-center text-sm">
        <TourPrompt />
      </p>
    </main>
  );
}

// --- primary call platform -------------------------------------------------------------------------------

const PICKS: { value: PrimaryPlatform; label: string; badge: string; text: string }[] = [
  {
    value: "livekit",
    label: "LiveKit",
    badge: "Native",
    text: "SDK attachment or Cloud webhook capture, plus instruction delivery.",
  },
  {
    value: "elevenlabs",
    label: "ElevenLabs",
    badge: "Native",
    text: "Instruction delivery, post-call capture, backfill, and live monitoring.",
  },
  {
    value: "vapi",
    label: "Vapi",
    badge: "Native",
    text: "Server URL, instruction delivery, end-of-call reports, and live updates.",
  },
  {
    value: "otel",
    label: "Other or custom stack",
    badge: "OpenTelemetry",
    text: "Using Pipecat, Retell AI, or your own voice stack? Send calls through OpenTelemetry or post the full transcript after hangup. Some platforms need a small bridge.",
  },
];

/** Four single-choice cards: three native integrations and OpenTelemetry for other stacks. */
export function PlatformPicker({
  value,
  onChange,
  compact,
}: {
  value: PrimaryPlatform | null;
  onChange: (v: PrimaryPlatform) => void;
  compact?: boolean;
}) {
  return (
    <div role="radiogroup" aria-label="Primary call platform" className={cn("grid gap-2", compact ? "sm:grid-cols-2 lg:grid-cols-4" : "sm:grid-cols-2")}>
      {PICKS.map((p) => {
        const on = value === p.value;
        return (
          <button
            key={p.value}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(p.value)}
            className={cn(
              "bg-card flex cursor-pointer items-start gap-3 rounded-xl border text-left hover:bg-muted",
              compact ? "px-3 py-2.5" : "px-4 py-4",
              on && "border-primary bg-brand-soft hover:bg-brand-soft",
            )}
          >
            <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center">
              <PlatformIcon platform={p.value} size={compact ? 18 : 20} />
            </span>
            <span className="min-w-0 flex-1">
              <span className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">{p.label}</span>
                <Tag className={cn("text-xs", p.value !== "otel" && "bg-brand-soft text-primary border-transparent")}>{p.badge}</Tag>
              </span>
              {!compact && <span className="text-muted-foreground mt-1 block text-sm leading-relaxed">{p.text}</span>}
            </span>
            <span className={cn("mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border", on && "border-primary bg-primary text-primary-foreground")}>
              {on && <Check className="size-3.5" />}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** Save the team's primary call platform, and refresh auth state. */
export function useSavePlatforms() {
  const qc = useQueryClient();
  return async (primary: PrimaryPlatform) => {
    await call(sdk.setOrgPlatforms({ body: { primary } }));
    await qc.invalidateQueries({ queryKey: ["auth"] });
  };
}

/** Settings → Platforms: choose the org's single primary call platform. All integrations stay visible. */
export function PrimaryCallPlatform() {
  const auth = useAuth().data;
  const plats = platformsOf(auth?.platforms);
  const save = useSavePlatforms();
  const role = auth?.org?.role;
  const canChange = !auth?.required || role === "owner" || role === "admin" || plats.selected === null;
  const [value, setValue] = useState<PrimaryPlatform | null>(plats.primary);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setValue(plats.primary);
  }, [plats.primary]);
  const changed = value !== plats.primary;
  const submit = async () => {
    if (!value) return;
    setBusy(true);
    try {
      await save(value);
      toast.success(`Saved. ${primaryPlatformLabel(value)} is your primary call platform.`);
    } catch (e) {
      toast.error(message(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="bg-card mb-4 rounded-xl border px-4 py-4">
      <h2 className="mb-1 text-base font-semibold">Primary call platform</h2>
      <p className="text-muted-foreground mb-3 text-sm leading-relaxed">
        Sets the recommended setup during onboarding. Every integration below stays available and changing this keeps existing keys, agents and sessions.
      </p>
      {plats.legacyUnresolved && (
        <Banner className="mb-3">
          Your team previously picked more than one platform. Choose one primary platform below. All integrations remain active.
        </Banner>
      )}
      {canChange ? (
        <>
          <PlatformPicker value={value} onChange={setValue} compact />
          <div className="mt-3 flex items-center gap-2">
            <Button size="sm" disabled={busy || !changed || !value} onClick={() => void submit()}>
              Save primary platform
            </Button>
            {!value && <span className="text-muted-foreground text-sm">Choose one primary platform.</span>}
          </div>
        </>
      ) : (
        <p className="text-sm">
          {plats.primary ? primaryPlatformLabel(plats.primary) : "Not set yet"}.{" "}
          <span className="text-muted-foreground">Owners and admins change this.</span>
        </p>
      )}
    </section>
  );
}

export const PlatformsYouUse = PrimaryCallPlatform;

// --- a link to copy ----------------------------------------------------------------------------------------

export function CopyLink({ link, label }: { link: string; label: string }) {
  const copy = () => navigator.clipboard.writeText(link).then(() => toast.success("Copied."), (e) => toast.error(message(e)));
  return (
    <div className="bg-card flex items-center gap-2 rounded-md border px-2 py-2">
      <code className="flex-1 font-mono text-sm break-all">{link}</code>
      <Button type="button" size="sm" variant="outline" aria-label={label} onClick={() => void copy()}>
        <Copy /> Copy
      </Button>
    </div>
  );
}

const ROLE_LABEL = { member: "Member", admin: "Admin" } as const;
type JoinRole = keyof typeof ROLE_LABEL;

export function RoleSelect({ value, onChange, id }: { value: JoinRole; onChange: (r: JoinRole) => void; id: string }) {
  return (
    <Select value={value} onValueChange={(v) => onChange(v as JoinRole)}>
      <SelectTrigger id={id} size="sm" className="w-32">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {(Object.keys(ROLE_LABEL) as JoinRole[]).map((r) => (
          <SelectItem key={r} value={r}>
            {ROLE_LABEL[r]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

// --- the steps inside a team ---------------------------------------------------------------------------------

/** Where each step's main button goes, and the bar that leads back here. */
function useSteps(flow: Flow, step: StepKey) {
  const { ws } = useWs();
  const go = useGo();
  const qc = useQueryClient();
  const to = (s: StepKey) => {
    setupProgress.set(ws, flow, s);
    if (s === "team") return void go(`/welcome?step=team`);
    void go(setupHref(ws, s, flow));
  };
  const finish = async () => {
    setupProgress.clear(ws);
    await qc.invalidateQueries({ queryKey: ["auth"] });
    void go(wsHref(ws));
  };
  const next = nextStep(flow, step);
  const prev = prevStep(flow, step);
  return {
    ws,
    go,
    next: () => (next ? to(next) : finish()),
    /** Back, except to a step that made the account: that can't be undone here. */
    back: prev && prev !== "account" && prev !== "name" ? () => to(prev) : undefined,
    /** Leave setup for another page, and keep the step to come back to. */
    leave: (href: string) => {
      setupProgress.set(ws, flow, step);
      void go(href);
    },
    exit:
      flow === "join" ? undefined : (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="text-muted-foreground font-normal"
          onClick={() => {
            setupProgress.set(ws, flow, step);
            void go(wsHref(ws));
          }}
        >
          Finish later
        </Button>
      ),
    skip: (label = "Skip for now") => (
      <Button type="button" variant="ghost" className="text-muted-foreground" onClick={() => (next ? to(next) : void finish())}>
        {label}
      </Button>
    ),
  };
}

export function TeamSetup({ flow, step }: { flow: Flow; step: StepKey }) {
  switch (step) {
    case "people":
      return <PeopleStep flow={flow} />;
    case "models":
      return <ModelsStep flow={flow} />;
    case "platforms":
      return <PlatformsStep flow={flow} />;
    case "blocks":
      return <BlocksStep flow={flow} />;
    case "agents":
      return <AgentsStep flow={flow} />;
    case "publish":
      return <PublishStep flow={flow} />;
    default:
      return <ConnectStep flow={flow} />;
  }
}

function PeopleStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "people");
  const auth = useAuth().data;
  const team = auth?.org?.name ?? "your team";
  const [role, setRole] = useState<JoinRole>("member");
  const [made, setMade] = useState<JoinLinkCreated | null>(null);
  const [error, setError] = useState<string | null>(null);
  const make = async (r: JoinRole) => {
    setError(null);
    try {
      setMade(await call(sdk.createJoinLink({ body: { role: r, days: 7 } })));
    } catch (e) {
      setError(message(e));
    }
  };
  return (
    <StepShell
      flow={flow}
      step="people"
      sub={<>Share a link. Anyone who opens it can make an account and join {team}.</>}
      back={s.back}
      exit={s.exit}
      error={error}
      aside={!made && s.skip()}
      primary={made ? { label: "Continue", run: s.next } : { label: "Get a join link", run: () => make(role) }}
    >
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Label htmlFor="join-role" className="text-sm">
          People join as
        </Label>
        <RoleSelect
          id="join-role"
          value={role}
          onChange={(r) => {
            setRole(r);
            if (made) void make(r); // a new link with the new role; the old one stops working
          }}
        />
      </div>
      {made && (
        <div className="grid gap-2">
          <CopyLink link={made.link} label="Copy the join link" />
          <p className="text-muted-foreground text-sm leading-relaxed">
            It works until {fmtDay(made.expires_at)}. Turn it off or make a new one in Settings,
            under Members.
          </p>
        </div>
      )}
    </StepShell>
  );
}

function ModelsStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "models");
  const ai = useAISettings().data;
  // A hosted sopops asks sopops models or your own in the form itself; elsewhere, say when the deployment's defaults are ready.
  const hosted = ai?.providers.some((p) => p.id === "sopops");
  const defaults = !hosted && ai?.ready && ai.typesafe.source === "default" && ai.fast.source === "default" && ai.reasoning.source === "default";
  return (
    <StepShell
      flow={flow}
      step="models"
      wide
      sub={
        <>
          sopops uses these models to check every call. Keys you paste are stored encrypted and never shown again. You can change this later in Settings, under Checks.
        </>
      }
      back={s.back}
      exit={s.exit}
      aside={!ai?.ready && s.skip()}
      primary={{ label: "Continue", disabled: !ai?.ready, run: s.next }}
    >
      {defaults && (
        <Banner tone="ok">
          <Check className="mr-2 inline size-4" />
          This sopops already has keys and models set up. Continue, or use your own below.
        </Banner>
      )}
      <AIModelsForm />
      {!ai?.ready && <p className="text-muted-foreground mt-4 text-sm">Until then, calls are saved but not checked.</p>}
    </StepShell>
  );
}

function PlatformsStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "platforms");
  const plats = usePlatforms();
  const save = useSavePlatforms();
  const [value, setValue] = useState<PrimaryPlatform | null>(plats.primary);
  const [error, setError] = useState<string | null>(null);
  return (
    <StepShell
      flow={flow}
      step="platforms"
      wide
      sub="Choose your primary call platform to highlight the recommended setup. All integrations stay available in Settings."
      back={s.back}
      exit={plats.selected !== null ? s.exit : undefined} // home asks again until someone picks
      error={error}
      primary={{
        label: "Continue",
        disabled: !value,
        run: async () => {
          if (!value) return;
          setError(null);
          try {
            await save(value);
            s.next();
          } catch (e) {
            setError(message(e));
          }
        },
      }}
    >
      <PlatformPicker value={value} onChange={setValue} />
    </StepShell>
  );
}

function BlocksStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "blocks");
  return (
    <StepShell
      flow={flow}
      step="blocks"
      wide
      sub={
        <>
          Most teams run several agents that are alike in some ways and different in others: one for each restaurant, customer or task. sopops splits their instructions
          into blocks. Write a block once and every agent that uses it gets it. Change it once and all of those agents change together, so nobody edits each agent by
          hand. Whatever is unique to one agent stays with that agent.
          <span className="mt-2 block text-sm">Instructions are what your platform may call the prompt or system prompt.</span>
        </>
      }
      back={s.back}
      exit={s.exit}
      primary={{
        label: "Continue",
        run: () => {
          checklist.seeBlocks(s.ws);
          s.next();
        },
      }}
    >
      <BlocksExample />
    </StepShell>
  );
}

function AgentsStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "agents");
  const { cfg } = useWs();
  const n = cfg.agents.length;
  return (
    <StepShell
      flow={flow}
      step="agents"
      sub="Import each agent's full instructions as they run today. sopops splits them into shared instructions and procedures. You review everything before it's saved."
      back={s.back}
      exit={s.exit}
      aside={!n && s.skip()}
      primary={n ? { label: "Continue", run: s.next } : { label: "Import agents", run: () => s.leave(settingsHref(s.ws, "import")) }}
    >
      {n > 0 && (
        <Banner tone="ok" className="mb-0">
          <Check className="mr-2 inline size-4" />
          {plural(n, "agent is", "agents are")} in. <button type="button" className="font-semibold underline underline-offset-2" onClick={() => s.leave(settingsHref(s.ws, "import"))}>Import more</button>
        </Banner>
      )}
    </StepShell>
  );
}

function PublishStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "publish");
  const { releases, draft, cfg } = useWs();
  const done = releases.length > 0;
  const nothing = !done && draft.items.length === 0;
  return (
    <StepShell
      flow={flow}
      step="publish"
      sub="Agents get their instructions from a release. Look over the drafts, then publish them."
      back={s.back}
      exit={s.exit}
      aside={!done && !nothing && s.skip()}
      primary={done || nothing ? { label: "Continue", run: s.next } : { label: "Review and publish", run: () => s.leave(wsHref(s.ws, "changes")) }}
    >
      {done && (
        <Banner tone="ok" className="mb-0">
          <Check className="mr-2 inline size-4" />
          {plural(releases.length, "release is", "releases are")} published, the last {when(releases.reduce((a, b) => (a.number > b.number ? a : b)).created_at)}.
        </Banner>
      )}
      {nothing && (
        <Banner className="mb-0">
          {cfg.agents.length ? "Nothing new to publish." : "There's nothing to publish until your agents are in. You can come back to this from your team's home page."}
        </Banner>
      )}
    </StepShell>
  );
}

function ConnectStep({ flow }: { flow: Flow }) {
  const s = useSteps(flow, "connect");
  const plats = usePlatforms();
  const done = useCallsConnected(s.ws);
  const setupUrl = plats.primary === "otel" ? `${otelSettingsHref(s.ws)}` : `${settingsHref(s.ws, "platforms")}?from=qa`;
  const primaryLabel = plats.primary === "otel" ? "Set up OpenTelemetry" : "Set up call capture";
  return (
    <StepShell
      flow={flow}
      step="connect"
      wide
      sub={
        plats.primary === "otel" ? (
          <>
            Send calls through OpenTelemetry or post finished transcripts after hangup. Native integrations for LiveKit, ElevenLabs and Vapi remain available
            below too.
          </>
        ) : plats.primary ? (
          <>
            Recommended next step: connect calls from <b>{primaryPlatformLabel(plats.primary)}</b>. Every other integration, including OpenTelemetry for custom
            stacks, stays available in Settings.
          </>
        ) : (
          <>Connect calls to start checking them. Your agents can keep their existing instructions while you set up native capture or OpenTelemetry.</>
        )
      }
      back={s.back}
      exit={s.exit}
      aside={!done && s.skip("Finish for now")}
      primary={done ? { label: "Finish", run: s.next } : { label: primaryLabel, run: () => s.leave(setupUrl) }}
    >
      {done && (
        <Banner tone="ok">
          <Check className="mr-2 inline size-4" />
          Calls are connected.
        </Banner>
      )}
      <ConnectGuide />
    </StepShell>
  );
}
