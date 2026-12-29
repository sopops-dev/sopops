// Insights overview (Results): three headline cells, the procedures table, and collapsible sections for what stands
// out, the trend, what went wrong, agents, the grade and the rest of the numbers. The KPI tiles, callouts and agents
// table below are also used by a procedure's page.
import { useQuery } from "@tanstack/react-query";
import { Ban, CheckCircle2, ChevronRight, Flag, Goal, ListChecks, TriangleAlert } from "lucide-react";
import { useState } from "react";
import type { AgentRow, Callout, InsightFilters, SessionFilters, Tiles as TilesT } from "@/lib/api";
import { q } from "@/lib/api";
import { CHECK_DEF, type Scope, bucketHref, drillHref, fmtDuration, fmtPct, ruleName, sessionsHref, windowPhrase } from "@/lib/insights";
import { cn } from "@/lib/utils";
import { useWs } from "@/lib/workspace";
import { fmtNum } from "@/lib/format";
import { RuleText } from "../bits";
import { HrefLink, useGo } from "../href-link";
import { DeltaMark, HeaderHint, Hint, Kpi, KpiGrid, OutcomeBar, RateN, TipBody, WidgetCard } from "./kit";
import {
  AgentsSection,
  CalloutsTable,
  GradeSection,
  Headline,
  ProblemsSection,
  ProceduresTable,
  Section,
  StatsSection,
  TrendSection,
  gradeLetter,
  periodWords,
  problemsPeek,
  trendPeek,
} from "./overview-sections";
import { Recovery } from "./recovery";
import { AsOf, InsightsShell } from "./scope";

export const scopeOf = (f: { start: string; end: string; agent?: string | null; releases?: number[]; channel?: string | null; test?: string | null }): Scope => ({
  start: f.start,
  end: f.end,
  agent: f.agent,
  releases: f.releases,
  channel: f.channel,
  test: f.test,
});

/** Insights queries refetch every minute, so a preset window keeps ending at "now" in a tab left open. */
export const LIVE = { refetchInterval: 60_000 } as const;

// --- tiles ---------------------------------------------------------------------------------------------------------

export function TilesRow({ tiles, scope, procedure, loading }: { tiles?: TilesT; scope?: Scope; procedure?: string; loading?: boolean }) {
  const { ws } = useWs();
  if (loading || !tiles || !scope) return <KpiGrid loading narrow />;
  const c = tiles.current;
  const p = tiles.prior;
  const hasPrior = p.sessions_checked > 0;
  const link = (f: SessionFilters) => sessionsHref(ws, procedure ? { procedure, ...f } : f, scope);
  const outcome = (r: "followed" | "deviated"): SessionFilters => (procedure ? { procedure_result: r } : { result: r });
  const was = (v: string) => (hasPrior ? v : null);
  const n = (x: number) => fmtNum(x);
  return (
    <KpiGrid narrow note={hasPrior ? null : "No earlier data to compare with: the same length of time just before has no checked sessions."}>
      <Kpi
        label="Sessions checked"
        icon={ListChecks}
        value={n(c.sessions_checked)}
        delta={{ value: tiles.delta_pct.sessions_checked, unit: "%" }}
        prior={was(n(p.sessions_checked))}
        sub={`${c.excluded} excluded, ${c.in_progress} still running, ${c.failed} failed`}
        href={link({ eligible: true })}
        help="Sessions judged against at least one procedure in this time range. Excluded, still running and failed sessions are counted under the number and never rated."
      />
      <Kpi
        label="Followed end to end"
        icon={CheckCircle2}
        value={fmtPct(c.followed_pct)}
        delta={{ value: tiles.delta_points.followed_pct, unit: "pts", good: "up" }}
        prior={was(fmtPct(p.followed_pct))}
        sub={`${n(c.followed)} of ${n(c.sessions_checked)} sessions`}
        href={link(outcome("followed"))}
        help="Sessions where every procedure check came out followed: every applicable step completed, any required sequence respected, and no forbidden rule broken."
      />
      <Kpi
        label="Deviated"
        icon={TriangleAlert}
        value={fmtPct(c.need_attention_pct)}
        delta={{ value: tiles.delta_points.need_attention_pct, unit: "pts", good: "down" }}
        prior={was(fmtPct(p.need_attention_pct))}
        sub={`${n(c.need_attention)} of ${n(c.sessions_checked)} sessions`}
        href={link(outcome("deviated"))}
        help="Sessions where at least one procedure check deviated: a step skipped or a forbidden rule broken. These are the sessions to read first."
      />
      <Kpi
        label="Pass rate"
        icon={Flag}
        value={fmtPct(c.pass_rate)}
        delta={{ value: tiles.delta_points.pass_rate, unit: "pts", good: "up" }}
        prior={was(fmtPct(p.pass_rate))}
        sub={`of ${n(c.measurable_checks)} checks, single rules pass ${fmtPct(c.rule_pass_rate)} of ${n(c.rule_n)}${c.suppressed ? `, ${n(c.suppressed)} suppressed` : ""}`}
        help={`Followed checks out of measurable checks. ${CHECK_DEF} The second line counts single step and forbidden rule results instead; warning signs never count.`}
      />
      <Kpi
        label="Forbidden rules broken"
        icon={Ban}
        value={n(c.never_violations)}
        delta={{ value: tiles.delta_pct.never_violations, unit: "%", good: "down" }}
        prior={was(n(p.never_violations))}
        sub={`in ${n(c.never_sessions)} sessions`}
        href={link({ rule_status: ["violated"] })}
        help="Times an agent broke a forbidden rule. One session can break several."
      />
      <Kpi
        label="Goal reached"
        icon={Goal}
        value={fmtPct(c.goal_rate)}
        delta={{ value: tiles.delta_points.goal_rate, unit: "pts", good: "up" }}
        prior={was(fmtPct(p.goal_rate))}
        sub={`of ${n(c.goal_n)} checks`}
        help="Checks where the session reached the procedure's goal, out of the measurable checks judged on a goal."
      />
    </KpiGrid>
  );
}

// --- callouts --------------------------------------------------------------------------------------------------------

export function Callouts({ callouts, scope, title = "What stands out" }: { callouts: Callout[]; scope: Scope; title?: string }) {
  const { ws } = useWs();
  if (!callouts.length) return null;
  return (
    <WidgetCard
      title={title}
      subtitle="Changes big enough to flag, found with fixed thresholds on the numbers on this page."
      help="Four things get flagged: a step or forbidden rule that fails often, a release that moved the pass rate, a warning sign that pulls the pass rate down, and a pattern of findings that at least doubled since the period before."
      flush
    >
      <ul className="divide-y">
        {callouts.map((c) => (
          <li key={c.id} className="hover:bg-muted relative flex items-start gap-3 px-4 py-3">
            {c.tone === "good" ? <CheckCircle2 className="text-ok mt-0.5 size-4 shrink-0" /> : <TriangleAlert className="text-warn mt-0.5 size-4 shrink-0" />}
            <div className="min-w-0 flex-1">
              <HrefLink href={drillHref(ws, c.drill, scope)} className="text-foreground text-sm font-semibold after:absolute after:inset-0 hover:no-underline">
                {c.title}
              </HrefLink>
              <div className="text-muted-foreground mt-0.5 text-sm">{c.body}</div>
            </div>
            <ChevronRight className="text-muted-foreground mt-0.5 size-4 shrink-0" />
          </li>
        ))}
      </ul>
    </WidgetCard>
  );
}

const th = "text-muted-foreground border-b px-3 py-2 text-left text-xs font-medium whitespace-nowrap";
const td = "border-b px-3 py-2 align-middle";

// --- agents ------------------------------------------------------------------------------------------------------------

export function AgentsTable({ agents, scope, procedure, minN, agentMinN, loading, error }: { agents: AgentRow[]; scope?: Scope; procedure?: string; minN: number; agentMinN: number; loading?: boolean; error?: unknown }) {
  const { ws } = useWs();
  const go = useGo();
  return (
    <WidgetCard
      title="Agents"
      subtitle="Pass rate per agent, with the rule each one fails most. Agents with the most checks come first; select one to open its sessions."
      help={`The change in pass rate shows only when an agent has at least ${minN} checks now and in the period before. Biggest gap is the rule an agent fails most often, among rules it was judged on at least ${agentMinN} times.`}
      loading={loading}
      error={error}
      empty={!agents.length}
      emptyMessage="No sessions were checked in this time range."
      flush
    >
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[640px] border-collapse text-sm">
          <thead>
            <tr>
              <th className={th}><HeaderHint label="Agent" tip="The agent that ran the sessions, and how many it ran." /></th>
              <th className={cn(th, "text-right")}><HeaderHint label="Checks" tip={`${CHECK_DEF} Only measurable checks count here.`} /></th>
              <th className={th}><HeaderHint label="Results" tip="How this agent's measurable checks came out: followed, partial or deviated. Hover a bar for the counts." /></th>
              <th className={cn(th, "text-right")}><HeaderHint label="Pass rate" tip={`Followed checks out of measurable checks. Under it, the change in percentage points from the period before (shown at ${minN} or more checks in both).`} /></th>
              <th className={th}><HeaderHint label="Biggest gap" tip={`The rule this agent fails most often, with its fail rate, among rules judged at least ${agentMinN} times. Select it to open those sessions.`} /></th>
              <th className={cn(th, "text-right")}>
                <HeaderHint label="Median length" tip="Half of this agent's sessions ran shorter than this, and half ran longer." />
              </th>
            </tr>
          </thead>
          <tbody>
            {agents.map((a) => (
              <tr key={a.agent ?? "none"} className={cn("hover:bg-muted", a.agent && "cursor-pointer")} onClick={() => a.agent && go(sessionsHref(ws, { agent: a.agent, ...(procedure ? { procedure } : {}), eligible: true }, scope))}>
                <td className={td}>
                  {a.agent ? (
                    <HrefLink href={sessionsHref(ws, { agent: a.agent, ...(procedure ? { procedure } : {}), eligible: true }, scope)} className="text-foreground font-semibold" onClick={(e) => e.stopPropagation()}>
                      {a.agent}
                    </HrefLink>
                  ) : (
                    <span className="text-muted-foreground">Unknown agent</span>
                  )}
                  <div className="text-muted-foreground text-xs">{a.sessions} sessions</div>
                </td>
                <td className={cn(td, "text-right tabular-nums")}>{a.measurable}</td>
                <td className={td}>
                  <OutcomeBar followed={a.followed} partial={a.partial} deviated={a.deviated} className="w-20" />
                </td>
                <td className={cn(td, "text-right")}>
                  <RateN rate={a.pass_rate} n={a.measurable} thin={a.thin} />
                  <div className="text-xs">
                    {a.delta_points != null ? <DeltaMark delta={{ value: a.delta_points, unit: "pts", good: "up" }} /> : <span className="text-muted-foreground">-</span>}
                  </div>
                </td>
                <td className={cn(td, "max-w-[260px] text-sm")}>
                  {a.top_gap ? (
                    <Hint tip={<TipBody head={`Failed ${a.top_gap.fails} of ${a.top_gap.n}`}><RuleText text={a.top_gap.text} /></TipBody>} focusable={false}>
                      <HrefLink
                        onClick={(e) => e.stopPropagation()}
                        href={sessionsHref(ws, { agent: a.agent ?? undefined, procedure: a.top_gap.procedure_id, rule: a.top_gap.rule_id, rule_status: a.top_gap.kind === "never" ? ["violated"] : ["skipped", "out_of_order"] }, scope)}
                        className={cn("font-semibold", a.top_gap.tone === "bad" ? "text-err" : a.top_gap.tone === "warn" ? "text-warn" : "text-foreground")}
                      >
                        {ruleName(a.top_gap.kind, a.top_gap.index)} fails {fmtPct(a.top_gap.fail_rate)}
                      </HrefLink>{" "}
                      <span className="text-muted-foreground text-xs">of {a.top_gap.n}</span>
                    </Hint>
                  ) : (
                    <span className="text-muted-foreground text-xs">none</span>
                  )}
                </td>
                <td className={cn(td, "text-right tabular-nums")}>{fmtDuration(a.median_duration_s)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </WidgetCard>
  );
}

// --- the page ------------------------------------------------------------------------------------------------------------

const SECTIONS = ["callouts", "trend", "problems", "agents", "grade", "stats"] as const;
type SectionId = (typeof SECTIONS)[number];

export function OverviewView({ filters, onFilters }: { filters: InsightFilters; onFilters: (f: InsightFilters) => void }) {
  const { ws } = useWs();
  const res = useQuery({ ...q.insightsOverview(ws, filters), ...LIVE });
  const d = res.data;
  const scope = d ? scopeOf(d.filters) : undefined;
  const period = periodWords(filters);
  const [open, setOpen] = useState<Record<SectionId, boolean>>(() => Object.fromEntries(SECTIONS.map((k) => [k, false])) as Record<SectionId, boolean>);
  const allOpen = SECTIONS.every((k) => open[k]);
  const toggle = (k: SectionId) => (v: boolean) => setOpen((o) => (o[k] === v ? o : { ...o, [k]: v }));
  const minN = d?.thresholds.min_n ?? 10;
  const g = d?.tiles.current.grading;
  const busiest = d ? [...d.agents].sort((a, b) => b.sessions - a.sessions)[0] : undefined;
  return (
    <InsightsShell
      view="overview"
      title="Results"
      subtitle={<>How sessions went against your procedures over {windowPhrase(filters)}.</>}
      filters={filters}
      onFilters={onFilters}
      status={<AsOf at={res.dataUpdatedAt} fetching={res.isFetching} onRefresh={() => void res.refetch()} />}
    >
      {res.error && !d ? (
        <WidgetCard title="Results" error={res.error} onRetry={() => void res.refetch()} />
      ) : (
        <>
          <Headline d={d} scope={scope} period={period} />
          {scope && <Recovery filters={filters} period={scope} />}
          {d && scope ? (
            <>
              <ProceduresTable rows={d.scoreboard} filters={filters} minN={minN} period={period} />
              <div className="mt-10 mb-3 flex items-baseline justify-between gap-3">
                <h2 className="font-grotesk text-[20px] leading-6 font-medium tracking-[-0.01em]">More detail</h2>
                <button type="button" className="text-primary cursor-pointer underline underline-offset-[3px]" onClick={() => setOpen(Object.fromEntries(SECTIONS.map((k) => [k, !allOpen])) as Record<SectionId, boolean>)}>
                  {allOpen ? "Close all" : "Open all"}
                </button>
              </div>
              <div className="bg-card border">
                <Section title="What stands out" peek={d.callouts[0]?.title ?? "Nothing big enough to flag"} badge={`${d.callouts.length} flagged`} open={open.callouts} onToggle={toggle("callouts")} flush>
                  <CalloutsTable callouts={d.callouts} scope={scope} period={period} />
                </Section>
                <Section title="Sessions over time" peek={trendPeek(d.trend)} badge={`${d.trend.buckets.length} ${d.trend.bucket === "day" ? "days" : "weeks"}`} open={open.trend} onToggle={toggle("trend")}>
                  <TrendSection trend={d.trend} bucketHref={(b) => bucketHref(ws, b, scope, { eligible: true })} />
                </Section>
                <Section title="What went wrong" peek={problemsPeek(d.problems)} badge={`${d.problems.length} kinds`} open={open.problems} onToggle={toggle("problems")}>
                  <ProblemsSection problems={d.problems} problemHref={(p) => sessionsHref(ws, { rule_status: p.statuses as SessionFilters["rule_status"], eligible: true }, scope)} />
                </Section>
                <Section
                  title="Agents"
                  peek={busiest ? `Busiest: ${busiest.agent ?? "unknown agent"}, ${fmtNum(busiest.sessions)} sessions${busiest.goal_rate != null ? `, goal reached ${busiest.goal_rate}%` : ""}` : "No agents in this period"}
                  badge={`${d.agents.length} ${d.agents.length === 1 ? "agent" : "agents"}`}
                  open={open.agents}
                  onToggle={toggle("agents")}
                  flush
                >
                  <AgentsSection agents={d.agents} scope={scope} procedure={filters.procedure} minN={minN} period={period} />
                </Section>
                <Section
                  title="Where the grade comes from"
                  peek={g?.average != null ? `How the ${gradeLetter(g.average)} ${Math.round(g.average)} is built: 60 for the goal, 40 for the steps, capped at C+` : "60 for the goal, 40 for the steps, capped at C+"}
                  badge="4 numbers"
                  open={open.grade}
                  onToggle={toggle("grade")}
                >
                  {g ? <GradeSection g={g} prior={d.tiles.prior.grading} scope={scope} period={period} /> : <p className="text-muted-foreground">No graded sessions in this period.</p>}
                </Section>
                <Section title="Additional stats" peek="Followed end to end, deviations, procedure runs, rules kept and forbidden rules" badge="5 numbers" open={open.stats} onToggle={toggle("stats")}>
                  <StatsSection d={d} period={period} />
                </Section>
              </div>
            </>
          ) : (
            <WidgetCard title="Procedures" loading />
          )}
        </>
      )}
    </InsightsShell>
  );
}
