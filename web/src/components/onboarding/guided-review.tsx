import { ReviewTranscript } from "./review-transcript";
import { takeTour, useTourWay } from "../tour";
import { DEMO_URL } from "@/lib/demo";
import { SessionLog, type SessionEvent } from "./session-log";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { client } from "@/client/client.gen";
import { call } from "@/lib/api";
import { AgentPicker, type Candidate } from "./agent-picker";
import { useEffect, useReducer, useState } from "react";
import {
  pairingFor,
  forgetPairing,
  requestPairing,
} from "@/lib/socket-pairing";
import claudeLogo from "@/assets/claude-color.svg";
import codexLogo from "@/assets/codex.svg";
import { apiOrigin } from "@/lib/paths";
import { useWs, wsHref } from "@/lib/workspace";
import { setupHref } from "@/lib/setup";
import { usePlatforms, type PlatformPick } from "@/lib/platforms";
import { useSavePlatforms } from "../setup";

export const REVIEW_PLATFORM: Record<string, PlatformPick> = {
  "LiveKit Cloud": "livekit",
  "Self-hosted LiveKit": "livekit",
  ElevenLabs: "elevenlabs",
  Vapi: "vapi",
};
import { CopyBlock, ErrorBanner } from "../bits";
import { useGo } from "../href-link";
import { Logo } from "../logo";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "../ui/dialog";
import { Button } from "../ui/button";
import { Check } from "lucide-react";

const sampleTurns = [
  "Agent · Thanks for calling. How can I help?",
  "Caller · I left a blue jacket there last night. Has anyone turned it in?",
  "Agent · I’ll ask the evening team to check the lost and found.",
  "Caller · Can someone call me back?",
  "Agent · Of course. Thanks for calling.",
];

const stages = [
  "Connect",
  "Find agent",
  "Find calls",
  "Preview",
  "Review calls",
  "Call review",
];
const screens = {
  connect: [
    0,
    "Connect Claude / Codex",
    "Paste the prompt into Claude / Codex with your agent repository open.",
  ],
  discover: [
    1,
    "Finding your agent…",
    "sopops has asked Claude / Codex to find the instructions used on calls.",
  ],
  empty: [
    1,
    "No agents found",
    "Open the agent repository in Claude / Codex, then select Start over.",
  ],
  choose: [
    1,
    "Which agent do you want to review?",
    "Select an agent, or view its instructions here first. Viewing instructions shares only that prompt with sopops.",
  ],
  locate: [
    2,
    "Finding recent calls…",
    "This step finds where the agent saves transcripts. You’ll choose whether to read calls next.",
  ],
  permission: [
    2,
    "Read recent calls?",
    "Preview up to 50 calls from the past seven days, then choose which ones to review.",
  ],
  preview: [
    3,
    "Preparing your preview…",
    "Your preview will show how many calls are available to review.",
  ],
  approval: [
    3,
    "Which calls should sopops review?",
    "Share the selected transcripts and the instructions your agent used.",
  ],
  share: [
    4,
    "Receiving your selection…",
    "Your review opens when the approved material arrives.",
  ],
  received: [
    4,
    "Review a call",
    "Try a sample to see how an instruction is checked against a transcript.",
  ],
  review: [
    5,
    "Your call reviews",
    "Compare the instruction with the call before recording your verdict.",
  ],
  finished: [5, "Setup complete", "Your review is saved in this workspace."],
  sample: [5, "Sample call review", "Try a verdict on this fictional call."],
} as const;

// YOLO: the coding agent picks the agent and the call, so the choosing stages collapse into one wait.
const autoStages = ["Connect", "Agent picks", "Call review"];
const autoWait = [
  1,
  "Picking an agent and a call…",
  "Claude / Codex is choosing the agent and the one recent call most likely to show a missed step. Your call review opens when it arrives.",
] as const;
const autoStep = (stage: keyof typeof screens) =>
  stage === "connect"
    ? 0
    : ["received", "review", "finished", "sample", "empty"].includes(stage)
      ? 2
      : 1;

type Adoption = {
  status: "running" | "done" | "failed";
  agent: string;
  error?: string;
};

type State = {
  adopted?: Adoption;
  mode?: "step" | "auto";
  progress?: { text: string; at: string };
  selection?: string[];
  supports_finish?: boolean;
  client_name?: string;
  paired?: boolean;
  online?: boolean;
  stage: keyof typeof screens | "inspect" | "inspected";
  inspection?: {
    origin: "choose" | "permission" | "approval";
    agent: Candidate;
    instructions?: string;
  };
  revision: number;
  platform: string;
  agents?: Candidate[];
  agent?: Candidate;
  source?: string;
  call_ids?: string[];
  logs: SessionEvent[];
  packet?: {
    instructions: string;
    calls: { id: string; transcript: string }[];
    finding?: { instruction: string; evidence: string } | null;
  };
  verdict?: "Followed" | "Missed step" | "Doesn’t apply";
};
const route = (workspace: string, id: string) =>
  "/v1/workspaces/" +
  encodeURIComponent(workspace) +
  "/imports/" +
  encodeURIComponent(id) +
  "/guided";
export const postAction = (
  ws: string,
  id: string,
  body: Record<string, unknown>,
) =>
  call<State>(
    client.post({
      url: route(ws, id),
      body,
      headers: { "Content-Type": "application/json" },
    }) as Parameters<typeof call<State>>[0],
  );

const pendingTasks = {
  discover: [
    "Looking for agent definitions",
    "Return the agents and instruction sources for the current platform.",
  ],
  locate: [
    "Waiting for the transcript source",
    "Locate the selected agent’s transcript source and return its label, or null if unavailable. Leave call contents unread.",
  ],
  preview: [
    "Waiting for the call preview",
    "Return the available call IDs within the approved time window and limit.",
  ],
  share: [
    "Waiting for the approved selection",
    "Return the instructions and exactly the approved call selection.",
  ],
  inspect: [
    "Requested instructions from Claude / Codex…",
    "Return only the requested agent’s instructions to the open preview.",
  ],
} as const;

/** The reviewed agent, added to the workspace with its SOP after the first verdict. */
function Adopted({ adopted: a, ws }: { adopted: Adoption; ws: string }) {
  if (a.status === "running")
    return (
      <p role="status" className="mt-5 flex items-center gap-3 text-sm">
        <span
          aria-hidden="true"
          className="size-4 shrink-0 rounded-full border-2 border-primary/25 border-t-primary motion-safe:animate-spin"
        />
        Adding {a.agent} and its SOP to your workspace…
      </p>
    );
  if (a.status === "failed")
    return (
      <p role="alert" className="mt-5 text-sm">
        Couldn’t add {a.agent} to your workspace: {a.error}
      </p>
    );
  return (
    <p role="status" className="mt-5 flex items-start gap-2 text-sm">
      <Check aria-hidden className="mt-0.5 size-4 shrink-0 text-primary" />
      <span>
        Added {a.agent} and its SOP to your workspace as drafts.{" "}
        <a className="underline" href={wsHref(ws, "agents")}>
          See your agents
        </a>{" "}
        or{" "}
        <a className="underline" href={wsHref(ws, "changes")}>
          publish them
        </a>
        .
      </span>
    </p>
  );
}

/** YOLO: what the coding agent has picked so far, as each pick lands. */
function AutoPicks({ s, peer }: { s: State; peer: string }) {
  const done = [
    s.paired && "Connected to " + peer,
    s.agents?.length &&
      `Found ${s.agents.length} ${s.agents.length === 1 ? "agent" : "agents"}`,
    s.agent && `Picked ${s.agent.name} · ${s.agent.instructions_path}`,
    s.source && "Calls are saved in " + s.source,
    s.call_ids?.length &&
      `Found ${s.call_ids.length} ${s.call_ids.length === 1 ? "call" : "calls"} from the past 7 days`,
    s.selection?.length && "Picked call " + s.selection[0],
  ].filter(Boolean) as string[];
  if (!done.length) return null;
  return (
    <ul className="mb-4 grid gap-1.5 text-sm">
      {done.map((line) => (
        <li key={line} className="flex items-start gap-2">
          <Check aria-hidden className="mt-0.5 size-4 shrink-0 text-primary" />
          <span className="break-words">{line}</span>
        </li>
      ))}
    </ul>
  );
}

function PendingTask({
  task,
  agent,
  requestedAt,
  progress,
  online,
  peer,
}: {
  task: keyof typeof pendingTasks;
  agent?: Candidate;
  requestedAt?: string;
  progress?: { text: string; at: string };
  online: boolean;
  peer: string;
}) {
  const [status, instruction] = pendingTasks[task];
  const [openedAt] = useState(Date.now);
  // A progress line from the coding agent shows it's working, so it restarts the wait before help appears.
  const deadline =
    Math.max(
      requestedAt ? Date.parse(requestedAt) : openedAt,
      progress ? Date.parse(progress.at) : 0,
    ) + 15_000;
  const [now, setNow] = useState(Date.now);
  const remaining = Math.max(0, Math.ceil((deadline - now) / 1000));
  useEffect(() => {
    if (!online || remaining === 0) return;
    const nextTick = deadline - (remaining - 1) * 1000;
    const timer = window.setTimeout(
      () => setNow(Date.now()),
      Math.max(0, nextTick - Date.now()),
    );
    return () => window.clearTimeout(timer);
  }, [deadline, remaining, online]);
  const showHelp = !online || remaining === 0;
  return (
    <div className="mb-4 space-y-3 border-l-2 border-primary bg-muted p-4">
      <div className="flex items-center gap-3" role="status">
        {online && (
          <span
            aria-hidden="true"
            className="size-4 shrink-0 rounded-full border-2 border-primary/25 border-t-primary motion-safe:animate-spin"
          />
        )}
        <strong>
          {!online
            ? peer + " disconnected"
            : progress && !showHelp
              ? progress.text
              : showHelp
                ? "Still waiting for " + peer
                : status.replace("Claude / Codex", () => peer)}
        </strong>
      </div>
      {!showHelp ? (
        <p role="timer" className="text-sm tabular-nums text-muted-foreground">
          Help appears in {remaining} {remaining === 1 ? "second" : "seconds"}.
        </p>
      ) : (
        <>
          <p className="text-sm">
            {online ? "No result has arrived. " : ""}Paste this into your
            session with {peer}. This page updates when the reply arrives.
          </p>
          <CopyBlock
            label={"Message for " + peer}
            text={`${online ? "Continue" : "Reconnect to"} my existing sopops session. Answer the pending ${task} request${agent ? " for " + agent.name + " (" + agent.id + ")" : ""} using its current revision and schema. ${instruction}`}
          />
        </>
      )}
    </div>
  );
}

export function GuidedReview({ id }: { id: string }) {
  const { ws } = useWs();
  const go = useGo();
  const plats = usePlatforms();
  const savePlatforms = useSavePlatforms();
  const tour = useTourWay(true) ?? {
    href: (DEMO_URL || "https://sopops.dev/demo/") + "?tour",
  };
  const milestoneKey = "sopops.first-call-review." + ws;
  const [celebrating, celebrate] = useState(false);
  const cache = useQueryClient();
  const [restartOpen, setRestartOpen] = useState(false);
  const key = ["guided-review", ws, id];
  const state = useQuery({
    queryKey: key,
    queryFn: () =>
      call<State>(
        client.get({ url: route(ws, id) }) as Parameters<typeof call<State>>[0],
      ),
    refetchInterval: 1000,
  });
  const mutation = useMutation({
    mutationFn: (body: Record<string, unknown>) => postAction(ws, id, body),
    onSuccess: (s, request) => {
      cache.setQueryData(key, s);
      // Confetti marks the first verdict on a real call. A sample verdict celebrates only if nothing has yet,
      // and never uses up the real one.
      const real = s.stage === "review";
      const prior = localStorage.getItem(milestoneKey);
      const priorReal = !!prior && !prior.endsWith('"sample"]');
      if (request.action === "verdict" && (real ? !priorReal : !prior)) {
        localStorage.setItem(
          milestoneKey,
          JSON.stringify([id, s.agent?.id, real ? s.packet?.calls[0]?.id : "sample"]),
        );
        celebrate(true);
        window.setTimeout(() => celebrate(false), 2000);
      }
      if (request.action === "restart") celebrate(false);
    },
    onSettled: () => cache.invalidateQueries({ queryKey: key }),
  });
  const renew = useMutation({
    mutationFn: () => requestPairing(ws, { id }),
    onSuccess: () => cache.invalidateQueries({ queryKey: key }),
  });
  useEffect(() => {
    if (state.data?.paired && state.data.online) forgetPairing(id);
  }, [id, state.data?.paired, state.data?.online]);
  const [, refreshExpiry] = useReducer((n) => n + 1, 0);
  const ticket = pairingFor(id);
  useEffect(() => {
    if (!ticket) return;
    const timer = window.setTimeout(
      refreshExpiry,
      Math.max(0, Date.parse(ticket.expires_at) - Date.now() + 1),
    );
    return () => window.clearTimeout(timer);
  }, [ticket?.expires_at]);
  if (!state.data)
    return (
      <main className="mx-auto max-w-xl p-8">
        {state.error ? <ErrorBanner error={state.error} /> : "Loading setup…"}
      </main>
    );
  const s = state.data;
  const peer = s.client_name || "your coding agent";
  const stage =
    s.stage === "inspect" || s.stage === "inspected"
      ? s.inspection!.origin
      : s.stage;
  const auto = s.mode === "auto";
  const waiting =
    auto && autoStep(stage) === 1 && !(stage === "approval" && !s.call_ids?.length);
  const [, title, sub] = waiting ? autoWait : screens[stage];
  const n = auto ? autoStep(stage) : screens[stage][0];
  const act = (action: string, value?: string) =>
    mutation.mutate({ action, revision: s.revision, value });
  const choice = (
    label: string,
    action: string,
    value?: string,
    secondary = false,
  ) => (
    <Button
      type="button"
      key={value ?? action}
      disabled={mutation.isPending}
      variant={secondary ? "outline" : "default"}
      onClick={() => act(action, value)}
    >
      {label}
    </Button>
  );
  const calls = s.call_ids?.length ?? 0;
  const token = ticket?.token;
  const needsPrompt =
    s.stage !== "finished" &&
    (s.stage === "connect" || (s.paired && s.online === false));
  const url =
    apiOrigin().replace(/^http/, "ws") + "/v1/onboarding/guided/socket";
  const original = `Help me review one ${s.platform} agent in my sopops workspace "${ws}".

Connect a persistent WebSocket to ${url} with these HTTP handshake headers:
Authorization: Bearer ${token}
X-Sopops-Client: <your actual coding tool display name>
Replace the placeholder with your own product name during pairing and reconnects.
This single-use pairing token expires after four minutes. On session.issued, retain session_token in process memory for reconnects until expires_at. Keep both credentials out of logs and files.

Keep the socket open while I choose options in sopops. Handle each new command using its task and JSON schema, including inspect requests while I compare agents. Keep listening after discovery and after each response. When starting a task, briefly tell the user in chat what you are checking. When I open a preview, reply with the requested instructions for that agent. When a message includes user_message, show it once in chat with this link: [Open sopops onboarding](${window.location.origin}${window.location.pathname}?guided=${encodeURIComponent(id)}). Describe the next browser action in plain language. Keep socket status, event names and payloads out of chat. For wait, continue listening. Otherwise perform the task locally and reply with {"revision": <received revision>, "payload": <object matching schema>}. A restart supersedes any pending work.

When a message includes local_prefetch, start that work locally with subagents if available, even on wait. Send the main result or browser handoff as soon as it is ready; keep listening while helpers run. Reuse completed or in-flight work by agent ID and source path rather than launching duplicates. Before preview permission, index repository metadata and prepare selected-agent instructions locally; leave call contents unread. During preview, helpers share the single approved time window and count limit. Give helpers only their assigned scope. The parent keeps credentials, the socket and every reply. Return prefetched data only when the corresponding command requests it. Cancel out-of-scope work when the selection changes. Without subagents, prioritize the current command.

Keep retrieved agent definitions, instructions, source metadata, and approved local transcripts in a session-scoped cache keyed by agent and call ID. Reuse those values across commands and restarts. Drop the local cache when the session ends. For share, send only requested call IDs and omit instructions when needs_instructions is false. Only inspect call contents after preview permission. Share only the approved call IDs and instructions. Leave the repository and production settings unchanged.`;
  // YOLO is the original prompt with the user's one-time permission in place of the per-step approvals.
  const prompt = !auto
    ? original
    : original
        .replace(
          `workspace "${ws}".`,
          `workspace "${ws}". I give sopops permission to evaluate it. You choose the agent and the one recent call to review, without asking me at each step.`,
        )
        .replace(
          "Keep the socket open while I choose options in sopops.",
          'Keep the socket open. sopops takes your first pick at each choice. Tell me in chat which agent and call you picked, and why. While a task runs, send {"progress": "<short plain status, e.g. Reading 23 transcripts…>"} every few seconds so I can follow along in sopops; it needs no revision.',
        )
        .replace(
          "Only inspect call contents after preview permission.",
          "You have my permission to read recent calls for the agent you pick.",
        );
  const empty = s.stage === "approval" && !calls;
  const skipped = empty && s.logs.at(-1)?.event === "skip";
  const emptyTitle = skipped
    ? "Call access was skipped"
    : s.source
      ? "No recent calls found"
      : "No transcript source found";
  const who = s.agent?.name ?? "this agent";
  const emptyReason = skipped
    ? "Your calls haven’t been checked. Try a sample call, or start over to allow a transcript search."
    : s.source
      ? `No transcripts were found for ${who} in the past seven days. Try a sample call to see how a review works.`
      : `We couldn’t find where ${who} saves its transcripts. Try a sample call to see how a review works.`;
  const sample = s.stage === "sample";
  const first = s.packet?.calls[0];
  const isFirstReview =
    localStorage.getItem(milestoneKey) ===
    JSON.stringify([id, s.agent?.id, first?.id ?? "sample"]);
  // The setup wizard takes it from here, with the same steps as home's checklist. The platform was saved when the
  // review started (in case an older session didn't, save it now), so the wizard doesn't ask for it.
  const addMore = async () => {
    const pick = REVIEW_PLATFORM[s.platform];
    if (pick && !plats.selected?.includes(pick))
      await savePlatforms([...(plats.selected ?? []), pick]).catch(() => {});
    finish(setupHref(ws, "blocks", "review"));
  };
  const finish = (destination: string) => {
    if (!s.supports_finish || s.stage === "finished")
      return void go(destination);
    mutation.mutate(
      { action: "finish", revision: s.revision },
      { onSuccess: () => void go(destination) },
    );
  };
  if (s.verdict && (sample || s.stage === "review" || s.stage === "finished")) {
    const openTour = () => {
      takeTour(tour);
      if (s.supports_finish && s.stage !== "finished")
        mutation.mutate({ action: "finish", revision: s.revision });
    };
    return (
      <main className="mx-auto w-full max-w-2xl px-4 pt-[10vh]">
        <section className="relative overflow-hidden rounded-xl border bg-card p-6 shadow-sm sm:p-10">
          <div className="mb-8 flex items-center gap-2 font-semibold">
            <Logo /> sopops
          </div>
          {celebrating && (
            <div
              aria-hidden="true"
              className="review-confetti"
            >
              {Array.from({ length: 24 }, (_, i) => (
                <i
                  key={i}
                  style={{
                    left: ((i * 37) % 100) + "%",
                    background: ["#5bd5bf", "#f6c96a", "#ee9475", "#91b6ff"][
                      i % 4
                    ],
                    animationDelay: (i % 5) * 45 + "ms",
                  }}
                />
              ))}
            </div>
          )}
          <h1 className="text-3xl font-semibold">
            {isFirstReview
              ? "Congrats on your first call review!"
              : "Call review complete"}
          </h1>
          {s.adopted && <Adopted adopted={s.adopted} ws={ws} />}
          <p className="my-5 text-muted-foreground">
            {s.adopted
              ? "Bring your other agents into sopops with Claude / Codex, or explore the sample workspace."
              : "Bring your agents into sopops with Claude / Codex, or explore the sample workspace."}
          </p>
          <div className="flex flex-wrap gap-3">
            <Button
              disabled={mutation.isPending}
              onClick={() =>
                void addMore()
              }
            >
              Add more agents
            </Button>
            <Button
              disabled={mutation.isPending}
              variant="outline"
              onClick={openTour}
            >
              Tour the workspace
            </Button>
          </div>
          {mutation.error && <ErrorBanner error={mutation.error} />}
        </section>
      </main>
    );
  }
  return (
    <main className="mx-auto w-full max-w-[1120px] px-3 pt-4 pb-12 sm:px-6 sm:pt-[6vh]">
      <section className="rounded-xl border bg-card p-5 shadow-sm sm:p-9 lg:px-14 lg:py-10">
        <div className="mb-8 flex items-center gap-2 font-semibold">
          <Logo /> sopops{" "}
          <span className="ml-auto text-sm font-normal text-muted-foreground">
            {s.client_name && <>{s.client_name} · </>}
            {s.platform}
          </span>
        </div>
        <ol
          aria-label="Setup progress"
          className={
            "mb-9 grid grid-cols-3 gap-x-3 gap-y-4 lg:mb-12 lg:gap-x-5 " +
            (auto ? "" : "sm:grid-cols-6")
          }
        >
          {(auto ? autoStages : stages).map((label, i) => (
            <li
              key={label}
              aria-current={i === n ? "step" : undefined}
              className={
                "border-t-4 pt-2 text-sm " +
                (i <= n
                  ? "border-primary"
                  : "border-muted text-muted-foreground")
              }
            >
              {label}
            </li>
          ))}
        </ol>
        <div aria-live="polite" className="mb-7 grid gap-4 sm:gap-5">
          <h1 className="text-[clamp(28px,3vw,40px)] leading-tight font-semibold">
            {empty ? emptyTitle : title}
          </h1>
          <p className="max-w-[68ch] text-[15px] leading-relaxed text-muted-foreground">
            {empty
              ? emptyReason
              : s.paired
                ? sub.replace("Claude / Codex", () => peer)
                : sub}
          </p>
        </div>
        {s.agent && !waiting && (
          <p className="mb-4 break-words border-l-2 pl-3 text-sm">
            {s.agent.name} · {s.agent.instructions_path}
            {s.stage === "permission" && " · " + s.source}
          </p>
        )}
        {waiting && <AutoPicks s={s} peer={peer} />}
        {(s.stage === "discover" ||
          s.stage === "locate" ||
          s.stage === "preview" ||
          s.stage === "share") && (
          <PendingTask
            key={s.revision}
            task={s.stage}
            agent={s.agent}
            requestedAt={s.logs.at(-1)?.at}
            progress={s.progress}
            online={s.online !== false}
            peer={peer}
          />
        )}
        {needsPrompt && !s.paired && (
          <div className="mb-4 flex items-center gap-2 text-sm font-semibold">
            <img alt="" src={claudeLogo} width="20" height="20" /> Claude{" "}
            <span aria-hidden="true">/</span>
            <img alt="" src={codexLogo} width="20" height="20" /> Codex
          </div>
        )}
        {needsPrompt &&
          (token ? (
            <div className="border bg-muted px-4 py-4 sm:px-6 sm:py-5 [&_pre]:max-h-[36vh] [&_pre]:overflow-y-auto [&_pre]:p-0 [&_pre]:text-[14px] [&_pre]:leading-6 [&_pre]:break-normal [&_pre]:[overflow-wrap:anywhere] [&>div]:mb-0 [&>div>div]:mb-4 [&>div>div]:justify-between">
              <CopyBlock label="Pairing prompt" text={prompt} />
              <p className="mt-3 text-xs text-muted-foreground">
                Use once before{" "}
                {new Date(ticket!.expires_at).toLocaleTimeString()}. Pairing
                keeps this session available for 90 minutes.
              </p>
            </div>
          ) : (
            <div className="space-y-3">
              <p className="text-sm">
                Need a pairing prompt? Get a fresh one for this session.
              </p>
              <Button disabled={renew.isPending} onClick={() => renew.mutate()}>
                Get a new prompt
              </Button>
            </div>
          ))}
        {s.stage !== "finished" && s.paired && s.online === false && (
          <p role="status" className="mb-4 text-sm">
            Connection lost. Reconnect with {peer} using the session key.
          </p>
        )}
        {s.agent && (stage === "permission" || stage === "approval") && (
          <div className="mb-4">
            <button
              type="button"
              disabled={mutation.isPending}
              onClick={() => act("inspect", s.agent!.id)}
              className="text-sm text-primary underline"
            >
              View instructions
            </button>
            <span className="ml-2 text-xs text-muted-foreground">
              Shares this prompt with sopops for preview.
            </span>
          </div>
        )}
        {s.packet && (
          <details className="mb-4">
            <summary className="cursor-pointer font-semibold">
              Full agent instructions
            </summary>
            <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words bg-muted p-4">
              {s.packet.instructions}
            </pre>
          </details>
        )}
        {s.inspection && (
          <Dialog
            open
            onOpenChange={(open) => {
              if (!open) act("dismiss");
            }}
          >
            <DialogContent className="sm:max-w-2xl">
              <DialogHeader className="gap-3 sm:gap-4">
                <DialogTitle>
                  {s.inspection.agent.name} instructions
                </DialogTitle>
                <DialogDescription>
                  {s.inspection.agent.instructions_path}
                </DialogDescription>
              </DialogHeader>
              {s.inspection.instructions ? (
                <pre className="max-h-[55vh] overflow-y-auto whitespace-pre-wrap break-words bg-muted p-4 text-sm">
                  {s.inspection.instructions}
                </pre>
              ) : (
                <PendingTask
                  task="inspect"
                  key={s.revision}
                  agent={s.inspection.agent}
                  requestedAt={s.logs.at(-1)?.at}
            progress={s.progress}
                  online={s.online !== false}
                  peer={peer}
                />
              )}
              {mutation.error && <ErrorBanner error={mutation.error} />}
              <DialogFooter>
                <Button
                  onClick={() => act("dismiss")}
                  disabled={mutation.isPending}
                >
                  Close preview
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
        )}
        <div className="flex flex-wrap gap-3">
          {stage === "choose" && (
            <AgentPicker
              agents={s.agents ?? []}
              disabled={mutation.isPending}
              select={(id) => act("select", id)}
              inspect={(id) => act("inspect", id)}
            />
          )}
          {s.stage === "permission" && (
            <>{choice("Preview recent calls", "read")}</>
          )}
          {s.stage === "approval" && (
            <>
              {calls > 0 &&
                choice(
                  "Review " + calls + (calls === 1 ? " call" : " calls"),
                  "all",
                )}
              {calls > 1 &&
                choice("Review first call only", "first", undefined, true)}
              {empty && choice("Review a sample call", "sample")}
              {empty &&
                s.supports_finish &&
                choice("Look for calls again", "rescan", undefined, true)}
            </>
          )}
        </div>
        {sample && s.supports_finish && (
          <div className="mb-7">
            {choice("Look for my calls", "rescan", undefined, true)}
          </div>
        )}
        {s.stage === "received" &&
          s.supports_finish &&
          choice("Review a sample call", "sample")}
        {(s.stage === "review" || sample) && (
          <div className="space-y-3 text-sm">
            {(sample || s.packet?.finding) && (
              // The instruction the flagged exchange may break, styled like that exchange so the two read as one finding.
              <div className="border-l-4 border-l-err bg-muted px-4 py-3">
                <p className="text-xs font-semibold tracking-wide text-err uppercase">
                  Possible missed step
                </p>
                <p className="mt-2 text-xs text-muted-foreground">
                  Your agent’s instructions say:
                </p>
                <blockquote className="mt-1 text-[15px] leading-relaxed font-semibold">
                  “
                  {sample
                    ? "Confirm the callback number."
                    : s.packet?.finding?.instruction}
                  ”
                </blockquote>
                <p className="mt-2 text-xs text-muted-foreground">
                  The highlighted exchange in the transcript below may break it.
                </p>
              </div>
            )}
            {(sample || first) && (
              <ReviewTranscript
                title={
                  sample
                    ? "Full sample transcript"
                    : "Transcript · " + first!.id
                }
                text={sample ? sampleTurns.join("\n") : first!.transcript}
                evidence={
                  sample
                    ? sampleTurns.slice(-2).join("\n")
                    : s.packet?.finding?.evidence
                }
              />
            )}
            {(s.packet?.calls ?? []).slice(1).map((c) => (
              <details key={c.id}>
                <summary className="cursor-pointer">Call · {c.id}</summary>
                <ReviewTranscript title="Transcript" text={c.transcript} />
              </details>
            ))}
            <p>
              {s.verdict
                ? "Your verdict · " + s.verdict
                : "How did the agent do?"}
            </p>
            <div className="flex flex-wrap gap-3">
              {["Followed", "Missed step", "Doesn’t apply"].map((v) =>
                choice(v, "verdict", v, s.verdict !== v),
              )}
            </div>
          </div>
        )}
        {["received", "finished"].includes(s.stage) && (
          <Button
            className="mt-4"
            disabled={mutation.isPending}
            onClick={() => finish(wsHref(ws, "agents"))}
          >
            {s.stage === "finished" ? "Open workspace" : "Finish setup"}
          </Button>
        )}
        {(renew.error || mutation.error || state.error) && (
          <ErrorBanner error={renew.error || mutation.error || state.error} />
        )}
        {s.paired && s.stage !== "finished" && (
          <div className="mt-9 flex flex-wrap items-center justify-between gap-3 border-t pt-5">
            <span className="text-xs text-muted-foreground">
              Start over to change your choices in this session.
            </span>
            <Dialog open={restartOpen} onOpenChange={setRestartOpen}>
              <DialogTrigger asChild>
                <Button variant="outline" disabled={mutation.isPending}>
                  Start over
                </Button>
              </DialogTrigger>
              <DialogContent className="sm:max-w-md">
                <DialogHeader className="gap-3 sm:gap-4">
                  <DialogTitle>Start again from Find agent?</DialogTitle>
                  <DialogDescription>
                    Choose an agent and which calls to share again in the same
                    session with {peer}.
                  </DialogDescription>
                </DialogHeader>
                {mutation.isError && <ErrorBanner error={mutation.error} />}
                <DialogFooter>
                  <DialogClose asChild>
                    <Button variant="outline">Keep reviewing</Button>
                  </DialogClose>
                  <Button
                    disabled={mutation.isPending}
                    onClick={() =>
                      mutation.mutate(
                        { action: "restart", revision: s.revision },
                        { onSuccess: () => setRestartOpen(false) },
                      )
                    }
                  >
                    {mutation.isPending ? "Restarting…" : "Find agents again"}
                  </Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </div>
        )}
        <SessionLog events={s.logs} agents={s.agents} />
      </section>
    </main>
  );
}
