import { LocalTranscript } from "./local-transcript";
import { useQueries } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ArrowRight, Check, Copy, Plus } from "lucide-react";
import { useWs, wsHref, settingsHref } from "@/lib/workspace";
import {
  agents,
  agentName,
  allocation,
  checks,
  recordings,
  readCall,
  ruleFor,
  type Batch,
  type Platform,
} from "@/lib/first-review";
import { PlatformIcon } from "../brand-icon";
import { CopyBlock, Sub, Panel, Tag } from "../bits";
import { StepShell } from "../setup";
import { Button } from "../ui/button";
import { HrefLink, useGo } from "../href-link";
import { Input } from "../ui/input";

const platforms: Record<Platform, string> = {
  livekit: "LiveKit Cloud",
  elevenlabs: "ElevenLabs",
  vapi: "Vapi",
};
const verdicts = [
  "Missed step",
  "Acceptable exception",
  "Wrong instruction",
  "Checker got it wrong",
];
type Step = "platform" | "connect" | "select" | "check" | "review";
type State = {
  stage: Step;
  platform: Platform;
  selected: string[];
  limit: number;
  rules: Record<string, string>;
  batches: Batch[];
  verdicts: Record<string, string>;
  connections: Platform[];
};
const initial: State = {
  stage: "platform",
  platform: "livekit",
  selected: [],
  limit: 50,
  rules: {},
  batches: [],
  verdicts: {},
  connections: [],
};
const tile =
  "w-full text-left border p-4 bg-card hover:bg-accent/40 transition-colors focus-visible:outline-2";
const row = "flex flex-wrap items-center gap-3";
const muted = "text-sm text-muted-foreground";

export function FirstReview() {
  const { ws } = useWs();
  const go = useGo();
  const key = "sopops.first-review.preview.v1." + ws;
  const [s, set] = useState<State>(() => {
    try {
      const saved: State =
        JSON.parse(localStorage.getItem(key) || "null") ?? initial;
      return new URLSearchParams(location.search).has("add")
        ? { ...saved, stage: "platform", selected: [] }
        : saved;
    } catch {
      return initial;
    }
  });
  const [empty, setEmpty] = useState(false);
  const [alternate, setAlternate] = useState(false);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(s));
      localStorage.setItem("sopops.demo.toured", "1");
    } catch {
      /* Preview can run without persistence. */
    }
    const url = new URL(location.href);
    if (url.searchParams.has("add")) {
      url.searchParams.delete("add");
      history.replaceState(
        history.state,
        "",
        url.pathname + url.search + url.hash,
      );
    }
  }, [key, s]);
  const update = (patch: Partial<State>) =>
    set((prev) => ({ ...prev, ...patch }));
  const counts = allocation(s.selected, Math.max(0, Math.floor(s.limit)));
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const pickPlatform = (platform: Platform) => {
    setEmpty(false);
    setAlternate(false);
    setCopied(false);
    update({
      platform,
      selected: platform === s.platform ? s.selected : [],
    });
  };
  const connected = () =>
    update({
      stage: "select",
      connections: [...new Set([...s.connections, s.platform])],
    });
  const add = () => {
    setEmpty(false);
    setAlternate(false);
    update({ stage: "platform", selected: [], limit: 50 });
  };
  const begin = () => {
    const batch = s.selected.map((agent) => ({
      agent,
      platform: s.platform,
      count: counts[agent],
      rule: s.rules[agent] || checks[0].id,
    }));
    update({
      batches: [
        ...s.batches.filter(
          (old) =>
            !batch.some(
              (next) =>
                next.platform === old.platform && next.agent === old.agent,
            ),
        ),
        ...batch,
      ],
      stage: "review",
    });
  };
  const prompt = `Find the current instructions for one ${platforms[s.platform]} agent in this project and list its available transcripts from the past seven days. Preview the agent, instruction source, call count (up to 50), and destination workspace ${ws}. Ask me to confirm before sending anything. Leave my production instructions in place.`;
  const titles = {
    platform: "Review calls from one agent",
    connect: `Bring in calls from ${platforms[s.platform]}`,
    select: "Which agents do you want to review?",
    check: "What should the agent get right?",
    review: "Your call reviews",
  };
  const stages: Step[] = ["platform", "connect", "select", "check", "review"];
  const index = stages.indexOf(s.stage);
  const back = () => {
    if (s.stage === "connect" && empty) return setEmpty(false);
    if (s.stage === "review" && !s.selected.length) {
      const last = s.batches.at(-1);
      if (last)
        return update({
          stage: "check",
          platform: last.platform,
          selected: [last.agent],
          limit: last.count,
          rules: { ...s.rules, [last.agent]: last.rule },
        });
    }
    update({ stage: stages[index - 1] });
  };
  const next = () => {
    if (s.stage === "connect") return connected();
    if (s.stage === "check") return begin();
    if (s.stage === "review") {
      void go(wsHref(ws, "agents"));
      return;
    }
    update({ stage: stages[index + 1] });
  };
  const nextLabel = {
    platform: "Next",
    connect: empty ? "Next with sample calls" : "Next",
    select: "Next",
    check: "Review " + total + " calls",
    review: "Finish setup",
  };
  return (
    <StepShell
      title={titles[s.stage]}
      position={index + 1}
      total={stages.length}
      exit={<Tag>Local preview</Tag>}
      back={index ? back : undefined}
      primary={{
        label: nextLabel[s.stage],
        run: next,
        disabled:
          s.stage === "select" &&
          (!total || s.selected.some((id) => !counts[id])),
      }}
    >
      <div className="space-y-4">
        {s.stage === "platform" && (
          <>
            <Sub>
              Choose where your agent runs. Start with the prompt it uses today.
            </Sub>
            <div className="grid gap-3 sm:grid-cols-3">
              {(Object.keys(platforms) as Platform[]).map((p) => (
                <button
                  type="button"
                  key={p}
                  aria-pressed={p === s.platform}
                  className={
                    tile +
                    (p === s.platform ? " border-primary bg-brand-soft" : "")
                  }
                  onClick={() => pickPlatform(p)}
                >
                  <PlatformIcon platform={p} size={26} />
                  <b className="mt-4 block">{platforms[p]}</b>
                  {p === s.platform && (
                    <Check className="mt-2 size-4 text-primary" />
                  )}
                </button>
              ))}
            </div>
            {s.batches.length > 0 && (
              <Button
                type="button"
                variant="outline"
                onClick={() => update({ stage: "review" })}
              >
                Back to my reviews
              </Button>
            )}
          </>
        )}
        {s.stage === "connect" && empty && (
          <LocalTranscript sample={connected} />
        )}
        {s.stage === "connect" && !empty && (
          <Panel
            title={
              alternate ? "Use Claude Code or Codex" : platforms[s.platform]
            }
          >
            <div className="space-y-4">
              <p>
                {alternate
                  ? "Preview the instructions and calls your coding agent would send."
                  : s.platform === "livekit"
                    ? "An admin signs in locally and selects recent transcripts. Your LiveKit credential stays on your machine."
                    : "Connect a provider API key to select an agent and preview its recent calls."}
              </p>
              {alternate && (
                <>
                  <pre className="whitespace-pre-wrap border bg-muted p-3 text-sm">
                    {prompt}
                  </pre>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={async () => {
                      await navigator.clipboard.writeText(prompt);
                      setCopied(true);
                    }}
                  >
                    <Copy />
                    {copied ? "Copied" : "Copy prompt"}
                  </Button>
                </>
              )}
              <p className={muted}>
                This preview uses Harbor Lane recordings for all three paths.
              </p>
              <div className={row}>
                <Button
                  type="button"
                  variant="link"
                  onClick={() => setAlternate(!alternate)}
                >
                  {alternate
                    ? "Use platform connection"
                    : "Use Claude Code or Codex"}
                </Button>
              </div>
              {s.platform === "livekit" && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setEmpty(true)}
                >
                  Preview a project with no recent calls
                </Button>
              )}
            </div>
          </Panel>
        )}
        {s.stage === "select" && (
          <>
            <Sub>
              {platforms[s.platform]} · Harbor Lane · Last seven days of the
              sample recording
            </Sub>
            <div className="divide-y border">
              {agents.map((agent) => {
                const added = s.batches.some(
                  (b) => b.agent === agent && b.platform === s.platform,
                );
                return (
                  <label
                    key={agent}
                    className="flex items-center gap-3 bg-card px-4 py-3"
                  >
                    <input
                      type="checkbox"
                      disabled={added && !s.selected.includes(agent)}
                      checked={s.selected.includes(agent) || added}
                      onChange={(e) =>
                        update({
                          selected: e.target.checked
                            ? [...s.selected, agent]
                            : s.selected.filter((id) => id !== agent),
                        })
                      }
                    />
                    <span className="flex-1 font-medium">
                      {agentName(agent)}
                    </span>
                    <span className={muted}>
                      {added
                        ? "Already added"
                        : recordings[agent].length + " calls"}
                    </span>
                  </label>
                );
              })}
            </div>
            <label className={row}>
              Total calls to import{" "}
              <Input
                type="number"
                min={1}
                value={s.limit || ""}
                className="w-24"
                onChange={(e) =>
                  update({
                    limit: Math.max(0, Math.floor(Number(e.target.value))),
                  })
                }
              />
            </label>
            {s.selected.length > 0 && (
              <p className={muted}>
                {s.selected
                  .map((id) => agentName(id) + " · " + counts[id])
                  .join(" / ")}
              </p>
            )}
          </>
        )}
        {s.stage === "check" && (
          <>
            <Sub>
              Choose the instruction you want to check in these recorded calls.
            </Sub>
            {s.selected.map((agent) => (
              <Panel key={agent} title={agentName(agent)}>
                <div className="grid gap-2">
                  {checks.map((c) => (
                    <label
                      key={c.id}
                      className="flex cursor-pointer items-start gap-3 border bg-card p-3"
                    >
                      <input
                        className="mt-1"
                        type="radio"
                        name={agent}
                        checked={(s.rules[agent] || checks[0].id) === c.id}
                        onChange={() =>
                          update({ rules: { ...s.rules, [agent]: c.id } })
                        }
                      />
                      {c.text}
                    </label>
                  ))}
                </div>
              </Panel>
            ))}
          </>
        )}
        {s.stage === "review" && (
          <>
            <div className={row}>
              <Button type="button" variant="outline" onClick={add}>
                <Plus />
                Add another agent
              </Button>
              <HrefLink href={wsHref(ws, "agents")}>Agents</HrefLink>
            </div>
            {s.batches.map((b) => (
              <ReviewBatch
                key={b.platform + b.agent}
                batch={b}
                verdictsByCall={s.verdicts}
                onVerdict={(id, v) =>
                  set((prev) => ({
                    ...prev,
                    verdicts: { ...prev.verdicts, [id]: v },
                  }))
                }
              />
            ))}
          </>
        )}
      </div>
    </StepShell>
  );
}

function ReviewBatch({
  batch,
  verdictsByCall,
  onVerdict,
}: {
  batch: Batch;
  verdictsByCall: Record<string, string>;
  onVerdict: (id: string, v: string) => void;
}) {
  const { ws } = useWs();
  const results = useQueries({
    queries: recordings[batch.agent].slice(0, batch.count).map((file) => ({
      queryKey: ["onboarding-recording", file],
      queryFn: () => readCall(file),
      staleTime: Infinity,
    })),
  });
  const loaded = results.flatMap((r) => (r.data ? [r.data] : []));
  const applicable = loaded.filter((call) => ruleFor(call, batch.rule));
  const flagged = applicable.filter(
    (call) => ruleFor(call, batch.rule)?.finding,
  );
  const [selected, select] = useState<string>();
  const call = applicable.find((c) => c.id === selected);
  const rule = call && ruleFor(call, batch.rule);
  const check = checks.find((c) => c.id === batch.rule)!;
  const verdictKey = batch.platform + "/" + call?.id + "/" + batch.rule;
  return (
    <Panel title={agentName(batch.agent)}>
      <div className="space-y-4">
        <p className={muted}>
          {platforms[batch.platform]} · {loaded.length} of {batch.count}{" "}
          recorded reviews loaded
        </p>
        <p className="text-lg font-medium">{check.text}</p>
        <p aria-live="polite">
          {flagged.length} flagged · {applicable.length} applicable calls
        </p>
        {results.some((r) => r.isError) && (
          <Button
            type="button"
            variant="outline"
            onClick={() =>
              results.filter((r) => r.isError).forEach((r) => void r.refetch())
            }
          >
            Retry failed calls
          </Button>
        )}
        {!applicable.length && loaded.length === batch.count && (
          <p className={muted}>
            This instruction didn’t apply to any calls in this batch.
          </p>
        )}
        {applicable.length > 0 && !call && (
          <Button
            type="button"
            onClick={() => select((flagged[0] || applicable[0]).id)}
          >
            Open first review <ArrowRight />
          </Button>
        )}
        {call && rule && (
          <div className="space-y-3 border-t pt-4">
            <div className={row}>
              <Tag>{rule.finding ? "Possible missed step" : "Followed"}</Tag>
              <HrefLink
                href={
                  wsHref(ws, "sessions", call.id) +
                  "?procedure=" +
                  check.procedure +
                  "&rule=" +
                  check.id
                }
              >
                Open full call ↗
              </HrefLink>
            </div>
            <p>{rule.reason}</p>
            <blockquote className="border-l-2 border-primary bg-muted p-3 text-sm">
              {rule.evidence.length
                ? rule.evidence.map((e, i) => <p key={i}>{e.quote}</p>)
                : call.turns.slice(-2).map((t, i) => (
                    <p key={i}>
                      <b>{t.role}</b> · {t.text}
                    </p>
                  ))}
            </blockquote>
            {rule.finding && (
              <>
                <p className="font-semibold">Would you flag this?</p>
                <div className={row}>
                  {verdicts.map((v) => (
                    <Button
                      type="button"
                      key={v}
                      variant={
                        verdictsByCall[verdictKey] === v ? "default" : "outline"
                      }
                      size="sm"
                      onClick={() => onVerdict(verdictKey, v)}
                    >
                      {verdictsByCall[verdictKey] === v && <Check />}
                      {v}
                    </Button>
                  ))}
                </div>
              </>
            )}
            {verdictsByCall[verdictKey] === "Missed step" && (
              <div className="space-y-3 border-t pt-3">
                <CopyBlock
                  label="Suggested edit to try"
                  text={check.suggestion}
                  rows={3}
                />
                <HrefLink href={settingsHref(ws, "import")}>
                  Manage instructions in sopops →
                </HrefLink>
              </div>
            )}
            {applicable.length > 1 && (
              <div>
                <Button
                  type="button"
                  variant="link"
                  onClick={() =>
                    select(
                      applicable[
                        (applicable.indexOf(call) + 1) % applicable.length
                      ].id,
                    )
                  }
                >
                  Review another call →
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
    </Panel>
  );
}
