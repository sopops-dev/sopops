// The Results overview's parts: the three headline cells, the procedures table and the collapsible sections under it
// (what stands out, sessions over time, what went wrong, agents, where the grade comes from, additional stats).
import { ArrowDownToLine, Award, Ban, ChevronRight, CircleCheck, Flag, Gauge, Goal, ListChecks, ListTodo, Sparkles, TriangleAlert, type LucideIcon } from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import type { AgentRow, Callout, GradeSummary, InsightFilters, OverviewResponse, Problem, ScoreboardRow, SessionFilters, Trend } from "@/lib/api";
import { type Scope, drillHref, insightsHref, ruleName, sessionsHref } from "@/lib/insights";
import { cn } from "@/lib/utils";
import { useWs } from "@/lib/workspace";
import { RuleText } from "../bits";
import { HrefLink, useGo } from "../href-link";
import { Help, Skel } from "./kit";

// --- numbers and words -----------------------------------------------------------------------------------------------

const n = (x: number) => x.toLocaleString("en-US");
const pct = (a: number, b: number) => (b ? Math.round((100 * a) / b) : 0);
/** A share with one decimal under 10%, so a small one doesn't read as 0. */
const pct1 = (a: number, b: number) => {
  if (!b || !a) return "0%";
  const v = (100 * a) / b;
  return `${v < 10 ? v.toFixed(1) : Math.round(v)}%`;
};

/** The grading scale (sopops_server.grading.SCALE). */
const SCALE: [number, string][] = [[100, "A+"], [93, "A"], [90, "A−"], [87, "B+"], [83, "B"], [80, "B−"], [77, "C+"], [73, "C"], [70, "C−"], [67, "D+"], [63, "D"], [60, "D−"], [0, "F"]];
export const gradeLetter = (s: number) => SCALE.find(([floor]) => s >= floor)?.[1] ?? "F";
/** Red (F, hue 28) through amber to green (A, hue 150), placed by score between 55 and 95. */
const gradeHue = (s: number) => 28 + 122 * Math.min(1, Math.max(0, (s - 55) / 40));
const gradeColor = (s: number) => `oklch(var(--grade-l) var(--grade-c) ${gradeHue(s)})`;
const BANDS = ["A", "B", "C", "D", "F"] as const;
const BAND_HUES = [150, 118, 88, 58, 28];

/** How the page names the selected window and the one before it. */
export type Period = { before: string; now: string; was: string; fresh: string };
export function periodWords(f: InsightFilters): Period {
  const w = f.start ? "custom" : (f.window ?? "7d");
  if (w === "7d") return { before: "the week before", now: "This week", was: "Week before", fresh: "new this week" };
  if (w === "24h") return { before: "the day before", now: "Last 24 hours", was: "Day before", fresh: "new today" };
  return { before: "the period before", now: "This period", was: "Period before", fresh: "new this period" };
}

/** "▲ 7 pts vs the week before", green when that direction is good. */
function Change({ now, was, unit = " pts", goodUp = true, before }: { now: number | null | undefined; was: number | null | undefined; unit?: string; goodUp?: boolean; before: string }) {
  if (now == null || was == null) return <span className="text-muted-foreground">No earlier data</span>;
  const d = Math.round((now - was) * 10) / 10;
  if (!d) return <span className="text-muted-foreground">Same as {before}</span>;
  const good = goodUp ? d > 0 : d < 0;
  return (
    <>
      <span className={good ? "text-ok" : "text-err"}>
        {d > 0 ? "▲" : "▼"} {Math.abs(d)}
        {unit}
      </span>{" "}
      <span className="text-muted-foreground">vs {before}</span>
    </>
  );
}

/** "Order flow (with upsell)" → name and variant, shown on two lines. */
function splitName(name: string): [string, string | null] {
  const paren = /^(.*\S)\s*\((.+)\)$/.exec(name);
  if (paren) return [paren[1], paren[2]];
  const dot = name.split(" · ");
  return dot.length > 1 ? [dot[0], dot.slice(1).join(" · ")] : [name, null];
}

/** A column head with its definition behind a ? mark. */
function H({ label, tip }: { label: string; tip: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5">
      {label} <Help text={tip} />
    </span>
  );
}

const th = "text-muted-foreground border-b px-3.5 py-2.5 text-left text-xs font-normal whitespace-nowrap";
const td = "border-b px-3.5 py-3 align-middle";
const rate = "font-grotesk text-[18px] leading-5 font-semibold tracking-[-0.01em] tabular-nums";
const sub = "block text-xs leading-4";

// --- headline cells --------------------------------------------------------------------------------------------------

export function Headline({ d, scope, period }: { d?: OverviewResponse; scope?: Scope; period: Period }) {
  const { ws } = useWs();
  const cell = "flex min-w-0 flex-col px-6 pt-5 pb-[22px]";
  const lab = "text-muted-foreground flex items-center gap-1.5";
  const val = "font-grotesk mt-4 text-[40px] leading-[48px] font-semibold tracking-[-0.03em] tabular-nums";
  const foot = "text-muted-foreground mt-auto pt-3";
  const grid = "bg-card mb-6 grid grid-cols-1 border md:grid-cols-[1fr_1.25fr_1fr] [&>*+*]:border-t md:[&>*+*]:border-t-0 md:[&>*+*]:border-l";
  if (!d || !scope)
    return (
      <section className={grid} aria-busy data-tour="kpis">
        {[0, 1, 2].map((i) => (
          <div key={i} className={cn(cell, "gap-3")}>
            <Skel className="h-4 w-1/2" />
            <Skel className="h-12 w-2/3" />
            <Skel className="h-4 w-3/4" />
          </div>
        ))}
      </section>
    );
  const c = d.tiles.current;
  const p = d.tiles.prior;
  const hasPrior = p.sessions_checked > 0;
  const g = c.grading;
  const pg = p.grading;
  const avg = g?.average ?? null;
  const letter = avg != null ? gradeLetter(avg) : null;
  const band = letter ? BANDS.indexOf(letter[0] as (typeof BANDS)[number]) : -1;
  const pin = avg != null ? Math.min(100, Math.max(0, ((100 - avg) / 50) * 100)) : 0;
  const round1 = (v: number | null | undefined) => (v == null ? null : Math.round(v * 10) / 10);
  const moved = c.sessions_checked - p.sessions_checked;
  return (
    <section className={grid} aria-label="Headline numbers" data-tour="kpis">
      <HrefLink href={sessionsHref(ws, { eligible: true }, scope)} className={cn(cell, "text-foreground hover:bg-[var(--band)] hover:no-underline")}>
        <span className={lab}>
          <ListChecks className="size-4" strokeWidth={1.75} /> Sessions checked{" "}
          <Help text="Sessions checked against at least one procedure in this period. Sessions where no procedure applied aren't counted." />
        </span>
        <span className={val}>{n(c.sessions_checked)}</span>
        <span className="text-muted-foreground mt-1">
          {n(c.followed)} fully followed · {n(c.need_attention)} with a deviation
        </span>
        <span className={foot}>
          {!hasPrior ? "No earlier data" : moved === 0 ? `Same as ${period.before}` : `${moved > 0 ? "Up" : "Down"} from ${n(p.sessions_checked)} ${period.before}`}
        </span>
      </HrefLink>
      <div className={cell}>
        <span className={lab}>
          <Award className="size-4" strokeWidth={1.75} style={avg != null ? { color: gradeColor(avg) } : undefined} /> Average grade{" "}
          <Help
            text={
              <>
                <b>How it's scored.</b> Every procedure that runs in a session is scored out of 100: <b>60</b> for reaching its goal and <b>40</b> for following its steps. Breaking a
                forbidden rule or skipping a required step caps that score at <b>C+</b>. A session's grade is the average of its procedures; this is the average across{" "}
                {n(g?.graded ?? 0)} graded sessions. Full breakdown under “Where the grade comes from”.
              </>
            }
          />
        </span>
        {avg != null && letter ? (
          <>
            <div className="mt-1 flex items-baseline gap-3.5">
              <span className="font-grotesk text-[64px] leading-[64px] font-medium tracking-[-0.04em] max-[520px]:text-[60px] max-[520px]:leading-[60px]" style={{ color: gradeColor(avg) }}>
                {letter}
              </span>
              <span className="font-grotesk text-[36px] leading-10 font-light tracking-[-0.02em] tabular-nums">
                {avg.toFixed(1)}
                <span className="text-muted-foreground text-[18px]">/100</span>
              </span>
            </div>
            <div className="relative mt-3.5 grid max-w-[280px] grid-cols-5 gap-0.5" aria-hidden>
              {BAND_HUES.map((h, i) => (
                <i key={h} className="block h-1.5" style={{ background: `oklch(var(--grade-l) var(--grade-c) ${h})`, opacity: i === band ? 1 : 0.35 }} />
              ))}
              <span className="bg-foreground absolute -top-1 h-3.5 w-0.5" style={{ left: `calc(${pin}% - 1px)` }} />
            </div>
            <div className="text-muted-foreground mt-1 grid max-w-[280px] grid-cols-5 text-[11px] leading-3" aria-hidden>
              {BANDS.map((l, i) => (
                <b key={l} className={i === band ? "text-foreground font-semibold" : "font-normal"}>
                  {l}
                </b>
              ))}
            </div>
            <span className={foot}>{hasPrior ? <Change now={round1(avg)} was={round1(pg?.average)} before={period.before} /> : "No earlier data"}</span>
          </>
        ) : (
          <>
            <span className={cn(val, "text-muted-foreground")}>—</span>
            <span className={foot}>No graded sessions in this period</span>
          </>
        )}
      </div>
      <div className={cell}>
        <span className={lab}>
          <Goal className="text-ok size-4" strokeWidth={1.75} /> Goal reached{" "}
          <Help text="How often the procedure's goal was reached (the order placed, the table booked, the party added to the waitlist), out of every time a procedure ran with a known outcome." />
        </span>
        <span className={val}>
          {c.goal_rate ?? "—"}
          {c.goal_rate != null && <small className="font-grotesk text-muted-foreground ml-1 text-[24px] leading-none font-light tracking-[-0.01em]">%</small>}
        </span>
        <span className="text-muted-foreground mt-1">of {n(c.goal_n)} procedure runs</span>
        <span className={foot}>{hasPrior ? <Change now={c.goal_rate} was={p.goal_rate} before={period.before} /> : "No earlier data"}</span>
      </div>
    </section>
  );
}

// --- shared row cells ------------------------------------------------------------------------------------------------

function TooFew({ judged }: { judged?: number }) {
  return (
    <>
      <span className="text-muted-foreground text-xs whitespace-nowrap">Too few to tell</span>
      {judged != null && <span className={cn(sub, "text-muted-foreground")}>{judged} judged</span>}
    </>
  );
}

function GoalBar({ rate: r, of, unit }: { rate: number | null; of: number; unit: string }) {
  if (r == null) return <span className="text-muted-foreground">—</span>;
  return (
    <div className="flex items-center gap-2.5 whitespace-nowrap">
      <div className="flex h-2.5 w-[120px] shrink-0" title={`Reached in ${r}% of ${n(of)} ${unit}`} role="img" aria-label={`Goal reached in ${r}% of ${n(of)} ${unit}`}>
        <i className="block h-full" style={{ width: `${r}%`, background: "var(--o-followed)" }} />
        <i className="block h-full" style={{ width: `${100 - r}%`, background: "var(--o-deviated)" }} />
      </div>
      <span className="tabular-nums">{r}%</span>
    </div>
  );
}

function Deviated({ now, was, priorSessions, minN, period }: { now: number | null; was: number | null; priorSessions: number; minN: number; period: Period }) {
  const compare = priorSessions >= minN && was != null && now != null;
  const dd = compare ? now - was : null;
  return (
    <>
      <span className={rate}>{now == null ? "—" : `${now}%`}</span>
      {dd == null ? (
        <span className={cn(sub, "text-muted-foreground")}>{priorSessions >= minN ? "" : period.fresh}</span>
      ) : (
        <span className={cn(sub, dd <= 0 ? "text-ok" : "text-err")}>
          {dd > 0 ? "▲ " : dd < 0 ? "▼ " : ""}
          {dd === 0 ? "no change" : `${Math.abs(dd)} pts`}
        </span>
      )}
    </>
  );
}

function Forbidden({ sessions, of }: { sessions: number; of: number }) {
  if (!sessions) return <span className="text-muted-foreground">0%</span>;
  return (
    <>
      <span className={rate}>{pct1(sessions, of)}</span>
      <span className={cn(sub, "text-muted-foreground")}>
        {n(sessions)} of {n(of)}
      </span>
    </>
  );
}

function MissedRule({ kind, index, text, fails, of, href }: { kind: string | null | undefined; index: number | null | undefined; text: string | null | undefined; fails: number; of: number; href: string }) {
  return (
    <HrefLink href={href} className="text-foreground block max-w-[360px] hover:no-underline" onClick={(e) => e.stopPropagation()}>
      <span className="line-clamp-2">
        <RuleText text={text} />
      </span>
      <span className="text-muted-foreground block text-xs">
        {ruleName(kind, index)} · missed {pct(fails, of)}% ({n(fails)} of {n(of)})
      </span>
    </HrefLink>
  );
}

// --- procedures --------------------------------------------------------------------------------------------------------

export function ProceduresTable({ rows, filters, minN, period }: { rows: ScoreboardRow[]; filters: InsightFilters; minN: number; period: Period }) {
  const { ws } = useWs();
  const go = useGo();
  const sorted = useMemo(() => [...rows].sort((a, b) => b.sessions - a.sessions || a.procedure_name.localeCompare(b.procedure_name)), [rows]);
  const page = (pid: string) => insightsHref(ws, ["results", "procedures", pid], { ...filters, procedure: undefined });
  return (
    <section className="bg-card mb-6 border" aria-labelledby="procedures-h">
      <div className="flex items-center justify-between gap-3 border-b px-5 py-3.5">
        <h2 id="procedures-h" className="font-grotesk text-[20px] leading-6 font-medium tracking-[-0.01em]">
          Procedures
        </h2>
      </div>
      {!sorted.length ? (
        <div role="status" className="text-muted-foreground px-5 py-8 text-center text-sm">
          <div className="text-foreground font-semibold">No sessions were checked in this time range</div>
          Each session is checked against the procedures that apply to it after it ends. Pick a longer time range or clear a filter.
        </div>
      ) : (
        <div className="relative overflow-x-auto">
          <table className="w-full min-w-[960px] border-collapse text-sm">
            <thead>
              <tr>
                <th className={th}><H label="Procedure" tip="Each procedure, with what it's for. Select a row to see every step and rule." /></th>
                <th className={cn(th, "text-right")}><H label="Sessions" tip="Sessions this procedure applied to in this period." /></th>
                <th className={th}><H label="Goal reached" tip="Share of sessions where the procedure's goal was reached: the order placed, the table booked, the party added. Green reached, red not." /></th>
                <th className={cn(th, "text-right")}><H label="Deviated" tip={`Share of sessions where the agent skipped a step or broke a forbidden rule in this procedure. Lower is better; the arrow compares with ${period.before}.`} /></th>
                <th className={th}><H label="Most missed rule" tip={`The step or forbidden rule that fails most often here, among rules judged at least ${minN} times.`} /></th>
                <th className={cn(th, "text-right")}><H label="Forbidden rule broken" tip="Share of sessions where the agent broke at least one of this procedure's forbidden rules, with the session count under it." /></th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((r) => {
                const thin = r.measurable < minN;
                const top = r.top_failing_rules[0];
                const [name, variant] = splitName(r.procedure_name);
                return (
                  <tr key={r.procedure_id} className="cursor-pointer hover:bg-[var(--band)] [&:last-child>td]:border-b-0" onClick={() => go(page(r.procedure_id))}>
                    <td className={td}>
                      <HrefLink href={page(r.procedure_id)} className="text-foreground font-medium whitespace-nowrap hover:no-underline" onClick={(e) => e.stopPropagation()}>
                        {name}
                      </HrefLink>
                      {variant && <span className="text-muted-foreground block text-xs leading-4">{variant}</span>}
                    </td>
                    <td className={cn(td, "text-right tabular-nums")}>{n(r.sessions)}</td>
                    <td className={td}>{thin ? <TooFew /> : <GoalBar rate={r.goal_rate} of={r.goal_n} unit="sessions" />}</td>
                    <td className={cn(td, "text-right tabular-nums")}>
                      {thin ? <TooFew judged={r.measurable} /> : <Deviated now={r.need_attention_pct} was={r.prior_need_attention_pct} priorSessions={r.prior_sessions} minN={minN} period={period} />}
                    </td>
                    <td className={td}>
                      {top ? (
                        <MissedRule kind={top.kind} index={top.index} text={top.text} fails={top.fails} of={top.n}
                          href={insightsHref(ws, ["results", "procedures", r.procedure_id, "rules", top.rule_id], { ...filters, procedure: undefined })} />
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className={cn(td, "text-right tabular-nums")}>
                      <Forbidden sessions={r.never_sessions} of={r.sessions} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// --- collapsible sections ----------------------------------------------------------------------------------------------

export function Section({ title, peek, badge, open, onToggle, flush, children }: { title: string; peek: ReactNode; badge: ReactNode; open: boolean; onToggle: (open: boolean) => void; flush?: boolean; children: ReactNode }) {
  return (
    <details className="group border-t first:border-t-0" open={open} onToggle={(e) => onToggle(e.currentTarget.open)}>
      <summary className="grid cursor-pointer list-none grid-cols-[20px_minmax(0,1fr)_auto] items-center gap-3 px-5 py-4 hover:bg-[var(--band)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--brand)] group-open:border-b [&::-webkit-details-marker]:hidden">
        <ChevronRight className="size-4 justify-self-center transition-transform group-open:rotate-90 motion-reduce:transition-none" aria-hidden />
        <span className="min-w-0">
          <span className="font-grotesk block text-[17px] leading-6 font-medium tracking-[-0.01em]">{title}</span>
          <span className="text-muted-foreground block truncate text-xs leading-4 max-[520px]:whitespace-normal">{peek}</span>
        </span>
        <span className="text-muted-foreground whitespace-nowrap">{badge}</span>
      </summary>
      {open && <div className={flush ? "" : "p-5"}>{children}</div>}
    </details>
  );
}

// what stands out

const PAGE = 8;

export function CalloutsTable({ callouts, scope, period }: { callouts: Callout[]; scope: Scope; period: Period }) {
  const { ws } = useWs();
  const go = useGo();
  const [page, setPage] = useState(0);
  const pages = Math.max(1, Math.ceil(callouts.length / PAGE));
  const cur = Math.min(page, pages - 1);
  const shown = callouts.slice(cur * PAGE, cur * PAGE + PAGE);
  if (!callouts.length) return <p className="text-muted-foreground px-5 py-6">Nothing big enough to flag in this period.</p>;
  const count = (v: number | null | undefined, of: number | null | undefined, unit: string | null | undefined) =>
    v == null ? <span className="text-muted-foreground">—</span> : of != null ? `${n(v)} of ${n(of)} ${unit ?? ""}`.trim() : `${n(v)} ${unit ?? ""}`.trim();
  return (
    <>
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[860px] border-collapse text-sm">
          <thead>
            <tr>
              <th className={cn(th, "w-9 pr-0")}><span className="sr-only">Tone</span></th>
              <th className={th}>What changed</th>
              <th className={th}>Procedure</th>
              <th className={cn(th, "text-right")}>{period.now}</th>
              <th className={cn(th, "text-right")}>{period.was}</th>
              <th className={th}><span className="sr-only">Sessions</span></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((c) => {
              const href = drillHref(ws, c.drill, scope);
              const [name, variant] = splitName(c.procedure_name);
              return (
                <tr key={c.id} className="cursor-pointer align-top hover:bg-[var(--band)] [&:last-child>td]:border-b-0" onClick={() => go(href)}>
                  <td className={cn(td, "w-9 pr-0 align-top")}>
                    <Sparkles className={cn("mt-0.5 size-4", c.tone === "good" ? "text-ok" : "text-warn")} strokeWidth={1.75} aria-label={c.tone === "good" ? "Good news" : "Needs a look"} />
                  </td>
                  <td className={cn(td, "align-top")}>
                    <div className="font-medium">{c.headline ?? c.title}</div>
                    <div className="text-muted-foreground text-xs leading-[18px]">
                      {c.kind === "hot_rule" && c.detail ? (
                        <>
                          “<RuleText text={c.detail} />”
                        </>
                      ) : (
                        (c.detail ?? c.body)
                      )}
                    </div>
                  </td>
                  <td className={cn(td, "text-muted-foreground align-top whitespace-nowrap")}>{variant ? `${name} · ${variant}` : name}</td>
                  <td className={cn(td, "text-right align-top whitespace-nowrap tabular-nums")}>{count(c.now, c.now_of, c.unit)}</td>
                  <td className={cn(td, "text-right align-top whitespace-nowrap tabular-nums")}>{c.kind === "hot_rule" ? count(null, null, null) : count(c.before, c.before_of, c.unit)}</td>
                  <td className={cn(td, "text-right align-top")}>
                    <HrefLink href={href} className="whitespace-nowrap underline underline-offset-[3px]" onClick={(e) => e.stopPropagation()}>
                      Open sessions
                    </HrefLink>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="text-muted-foreground flex flex-wrap items-center justify-between gap-3 border-t px-5 py-2.5">
          <span>
            {cur * PAGE + 1}–{Math.min(callouts.length, cur * PAGE + PAGE)} of {callouts.length}
          </span>
          <span className="flex flex-wrap gap-1">
            <PageBtn label="‹" aria="Previous page" disabled={cur === 0} onClick={() => setPage(cur - 1)} />
            {Array.from({ length: pages }, (_, i) => (
              <PageBtn key={i} label={String(i + 1)} current={i === cur} onClick={() => setPage(i)} />
            ))}
            <PageBtn label="›" aria="Next page" disabled={cur === pages - 1} onClick={() => setPage(cur + 1)} />
          </span>
        </div>
      )}
    </>
  );
}

function PageBtn({ label, aria, current, disabled, onClick }: { label: string; aria?: string; current?: boolean; disabled?: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-label={aria}
      aria-current={current ? "page" : undefined}
      disabled={disabled}
      onClick={onClick}
      className={cn("border-input bg-card text-foreground h-7 min-w-7 cursor-pointer border px-2 disabled:cursor-default disabled:opacity-40", current && "bg-brand-soft font-semibold")}
    >
      {label}
    </button>
  );
}

// sessions over time

const dayLabel = (iso: string) => new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });

/** The trend's last bucket when the window ends partway through it. */
function partialBucket(trend: Trend) {
  const last = trend.buckets.at(-1);
  if (!last) return null;
  const step = (trend.bucket === "day" ? 1 : 7) * 86_400_000;
  const span = Date.parse(last.end) - Date.parse(last.start);
  return span < step - 60_000 ? { start: last.start, span } : null;
}

export function trendPeek(trend: Trend) {
  const total = (b: Trend["buckets"][number]) => b.followed + b.partial + b.deviated + b.not_measurable;
  const busiest = [...trend.buckets].sort((a, b) => total(b) - total(a))[0];
  if (!busiest || !total(busiest)) return "No sessions in this period";
  const unit = trend.bucket === "day" ? "day" : "week of";
  const graded = trend.buckets.filter((b) => b.average_grade != null);
  const avg = graded.length ? graded.reduce((s, b) => s + (b.average_grade ?? 0) * b.graded_calls, 0) / Math.max(1, graded.reduce((s, b) => s + b.graded_calls, 0)) : null;
  let grade = "";
  if (busiest.average_grade != null && avg != null) {
    const g = busiest.average_grade;
    const label = `${gradeLetter(g)} ${Math.round(g)}`;
    grade = g < avg - 0.5 ? ` Grade dipped to ${label} that ${trend.bucket}.` : g > avg + 0.5 ? ` Grade rose to ${label} that ${trend.bucket}.` : ` Grade held at ${label} that ${trend.bucket}.`;
  }
  return `Busiest ${unit} ${dayLabel(busiest.start)} (${n(total(busiest))} sessions).${grade}`;
}

const OUTCOME_KEYS = [
  ["followed", "Followed", "var(--o-followed)"],
  ["partial", "Partly followed", "var(--o-partial)"],
  ["deviated", "Deviated", "var(--o-deviated)"],
  ["not_measurable", "Couldn't be judged", "var(--o-none)"],
] as const;

function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(880);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(280, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

export function TrendSection({ trend, bucketHref }: { trend: Trend; bucketHref: (b: { start: string; end: string }) => string }) {
  const go = useGo();
  const [ref, W] = useWidth<HTMLDivElement>();
  const partial = partialBucket(trend);
  const rows = trend.buckets.map((b) => ({ ...b, x: dayLabel(b.start) + (partial && b.start === partial.start ? "*" : "") }));
  const H = 220, L = 40, B = 24, T = 8, gH = 70, gap = 28;
  const max = Math.max(1, ...rows.map((r) => r.followed + r.partial + r.deviated + r.not_measurable));
  const stepV = max <= 10 ? 2 : max <= 50 ? 10 : max <= 200 ? 50 : max <= 1000 ? 200 : Math.pow(10, Math.floor(Math.log10(max))) ;
  const top = Math.ceil(max / stepV) * stepV;
  const bw = (W - L) / Math.max(1, rows.length);
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const grades = rows.map((r) => r.average_grade).filter((v): v is number => v != null);
  const gLo = grades.length ? Math.min(70, Math.floor(Math.min(...grades) / 5) * 5) : 70;
  const gHi = grades.length ? Math.max(95, Math.ceil(Math.max(...grades) / 5) * 5) : 95;
  const gy0 = H + gap;
  const gy = (v: number) => gy0 + gH * (1 - (v - gLo) / (gHi - gLo));
  const pts = rows.map((r, i) => (r.average_grade != null ? { x: L + i * bw + bw / 2, y: gy(r.average_grade), g: r.average_grade } : null));
  const every = bw < 52 ? Math.ceil(52 / bw) : 1;
  const ticks: number[] = [];
  for (let v = 0; v <= top; v += stepV) ticks.push(v);
  const hours = partial ? partial.span / 3_600_000 : 0;
  return (
    <div>
      <div className="text-muted-foreground mb-3 flex flex-wrap gap-x-3.5 gap-y-1 text-xs">
        {OUTCOME_KEYS.map(([k, label, color]) => (
          <span key={k} className="inline-flex items-center gap-1.5">
            <i className="inline-block size-2.5" style={{ background: color }} />
            {label}
          </span>
        ))}
      </div>
      <p className="text-muted-foreground mb-2">Sessions per {trend.bucket}, by their worst result. Below: average grade per {trend.bucket}. Select a bar to open its sessions.</p>
      <div ref={ref} className="w-full">
        <svg width={W} height={H + gap + gH + 20} viewBox={`0 0 ${W} ${H + gap + gH + 20}`} role="img" aria-label={`Sessions per ${trend.bucket} by result, and average grade per ${trend.bucket}`} className="block overflow-visible font-mono text-[11px]">
          {ticks.map((v) => (
            <g key={v}>
              <line x1={L} x2={W} y1={y(v)} y2={y(v)} stroke="var(--line)" />
              <text x={L - 8} y={y(v) + 4} textAnchor="end" fill="var(--muted-ink)">{v}</text>
            </g>
          ))}
          {rows.map((r, i) => {
            const x = L + i * bw + bw * 0.2;
            const w = bw * 0.6;
            let acc = 0;
            return (
              <g key={r.start} className="cursor-pointer" onClick={() => go(bucketHref(r))}>
                <rect x={L + i * bw} y={T} width={bw} height={H - T - B} fill="transparent" />
                {OUTCOME_KEYS.map(([k, label, color]) => {
                  const v = r[k];
                  const el = v ? (
                    <rect key={k} x={x} y={y(acc + v)} width={w} height={y(acc) - y(acc + v)} fill={color}>
                      <title>{`${r.x}: ${n(v)} ${label.toLowerCase()}`}</title>
                    </rect>
                  ) : null;
                  acc += v;
                  return el;
                })}
                {i % every === 0 && (
                  <text x={x + w / 2} y={H - 6} textAnchor="middle" fill="var(--muted-ink)">{r.x}</text>
                )}
              </g>
            );
          })}
          <text x={L - 8} y={gy(gHi) + 4} textAnchor="end" fill="var(--muted-ink)">{gHi}</text>
          <text x={L - 8} y={gy(gLo) + 4} textAnchor="end" fill="var(--muted-ink)">{gLo}</text>
          <line x1={L} x2={W} y1={gy(gLo)} y2={gy(gLo)} stroke="var(--line)" />
          <polyline fill="none" stroke="var(--ink)" strokeWidth={1.5} points={pts.filter((p) => p != null).map((p) => `${p.x},${p.y}`).join(" ")} />
          {pts.map((p, i) =>
            p ? (
              <g key={i}>
                <circle cx={p.x} cy={p.y} r={3.5} fill={gradeColor(p.g)} />
                {i % every === 0 && (
                  <text x={p.x} y={p.y - 8} textAnchor="middle" fill="var(--ink)">{`${gradeLetter(p.g)} ${Math.round(p.g)}`}</text>
                )}
              </g>
            ) : null,
          )}
        </svg>
      </div>
      {partial && (
        <p className="text-muted-foreground mt-2 text-xs">
          * {dayLabel(partial.start)} (UTC) has only its first {hours < 2 ? `${Math.round(hours * 60)} minutes` : `${Math.round(hours)} hours`}.
        </p>
      )}
    </div>
  );
}

// what went wrong

const PROBLEM: Record<Problem["type"], { label: string; tip: string; color: string; peek: string }> = {
  not_reached: { label: "Ended before a step", tip: "The session ended before the agent reached a step. Counts as partly followed.", color: "var(--o-partial)", peek: "sessions ending before a step" },
  skipped: { label: "Step skipped", tip: "A step the agent should have done, it didn't.", color: "var(--o-deviated)", peek: "skipped steps" },
  out_of_order: { label: "Step out of order", tip: "The agent did the step, but not in the order the procedure requires.", color: "var(--o-partial)", peek: "steps out of order" },
  never: { label: "Forbidden rule broken", tip: "The agent did something the procedure forbids.", color: "var(--o-deviated)", peek: "forbidden rules broken" },
  unheeded: { label: "Warning sign missed", tip: "The caller showed a warning sign and the agent didn't respond to it.", color: "var(--o-none)", peek: "warning signs missed" },
};

export const sortProblems = (problems: Problem[]) => [...problems].sort((a, b) => b.checks - a.checks);
export const problemsPeek = (problems: Problem[]) => {
  const top = sortProblems(problems)[0];
  return top && top.checks ? `Most common: ${PROBLEM[top.type].peek} (${top.pct ?? 0}% of runs)` : "Nothing went wrong in this period";
};

export function ProblemsSection({ problems, problemHref }: { problems: Problem[]; problemHref: (p: Problem) => string }) {
  const sorted = sortProblems(problems);
  const max = Math.max(1, ...sorted.map((p) => p.checks));
  const of = problems[0]?.of ?? 0;
  return (
    <>
      <p className="text-muted-foreground mb-4">Out of {n(of)} procedure runs. One run can have more than one problem.</p>
      <div className="grid max-w-[760px] gap-3.5">
        {sorted.map((p) => (
          <div key={p.type} className="grid grid-cols-[minmax(0,1fr)_64px] items-center gap-x-4 gap-y-1.5 md:grid-cols-[200px_minmax(0,1fr)_120px]">
            <span className="inline-flex items-center gap-1.5">
              {p.checks ? <HrefLink href={problemHref(p)} className="text-foreground">{PROBLEM[p.type].label}</HrefLink> : PROBLEM[p.type].label} <Help text={PROBLEM[p.type].tip} />
            </span>
            <span className="col-span-2 row-start-2 h-3.5 bg-[var(--tone)] md:col-span-1 md:row-start-auto">
              <i className="block h-full" style={{ width: `${(100 * p.checks) / max}%`, background: PROBLEM[p.type].color }} />
            </span>
            <span className="text-right tabular-nums md:row-start-auto">
              {p.checks ? (
                <>
                  {n(p.checks)} <span className="text-muted-foreground">· {p.pct ?? 0}%</span>
                </>
              ) : (
                <span className="text-muted-foreground">0</span>
              )}
            </span>
          </div>
        ))}
      </div>
    </>
  );
}

// agents

const AGENTS_SHOWN = 8;

export function AgentsSection({ agents, scope, procedure, minN, period }: { agents: AgentRow[]; scope: Scope; procedure?: string; minN: number; period: Period }) {
  const { ws } = useWs();
  const go = useGo();
  const [all, setAll] = useState(false);
  const sorted = useMemo(() => [...agents].sort((a, b) => b.sessions - a.sessions || String(a.agent).localeCompare(String(b.agent))), [agents]);
  const shown = all ? sorted : sorted.slice(0, AGENTS_SHOWN);
  if (!agents.length) return <p className="text-muted-foreground px-5 py-6">No sessions were checked in this time range.</p>;
  const sessions = (a: AgentRow, f: SessionFilters = {}) => sessionsHref(ws, { ...(a.agent ? { agent: a.agent } : {}), ...(procedure ? { procedure } : {}), eligible: true, ...f }, scope);
  return (
    <>
      <div className="relative overflow-x-auto">
        <table className="w-full min-w-[960px] border-collapse text-sm">
          <thead>
            <tr>
              <th className={th}><H label="Agent" tip="Each agent that handled sessions in this period. Select a row to see its sessions." /></th>
              <th className={cn(th, "text-right")}><H label="Sessions" tip="Sessions this agent handled in this period." /></th>
              <th className={th}><H label="Goal reached" tip="Share of procedure runs where the goal was reached. Green reached, red not." /></th>
              <th className={cn(th, "text-right")}><H label="Deviated" tip={`Share of sessions where the agent skipped a step or broke a forbidden rule. Lower is better; the arrow compares with ${period.before}.`} /></th>
              <th className={th}><H label="Most missed rule" tip="The step or forbidden rule this agent fails most often." /></th>
              <th className={cn(th, "text-right")}><H label="Forbidden rule broken" tip="Share of sessions where the agent broke at least one forbidden rule, with the session count under it." /></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((a) => {
              const gap = a.top_gap;
              return (
                <tr key={a.agent ?? "none"} className="cursor-pointer hover:bg-[var(--band)] [&:last-child>td]:border-b-0" onClick={() => go(sessions(a))}>
                  <td className={cn(td, "whitespace-nowrap")}>{a.agent ?? <span className="text-muted-foreground">Unknown agent</span>}</td>
                  <td className={cn(td, "text-right tabular-nums")}>{n(a.sessions)}</td>
                  <td className={td}>{a.thin ? <TooFew /> : <GoalBar rate={a.goal_rate} of={a.goal_n} unit="runs" />}</td>
                  <td className={cn(td, "text-right tabular-nums")}>
                    {a.thin ? <TooFew judged={a.measurable} /> : <Deviated now={a.need_attention_pct} was={a.prior_need_attention_pct} priorSessions={a.prior_sessions} minN={minN} period={period} />}
                  </td>
                  <td className={td}>
                    {gap ? (
                      <MissedRule kind={gap.kind} index={gap.index} text={gap.text} fails={gap.fails} of={gap.n}
                        href={sessions(a, { procedure: gap.procedure_id, rule: gap.rule_id, rule_status: gap.kind === "never" ? ["violated"] : ["skipped", "out_of_order"] })} />
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </td>
                  <td className={cn(td, "text-right tabular-nums")}>
                    <Forbidden sessions={a.never_sessions} of={a.sessions} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {sorted.length > AGENTS_SHOWN && (
        <div className="border-t px-5 py-3">
          <button type="button" className="text-primary cursor-pointer underline underline-offset-[3px]" onClick={() => setAll((v) => !v)}>
            {all ? `Show the top ${AGENTS_SHOWN}` : `Show all ${sorted.length} agents`}
          </button>
        </div>
      )}
    </>
  );
}

// stat cells

function Stat({ icon: Icon, tone, color, label, tip, value, unit, className, children }: { icon: LucideIcon; tone?: "ok" | "err"; color?: string; label: string; tip: ReactNode; value: ReactNode; unit?: ReactNode; className?: string; children: ReactNode }) {
  return (
    <div className={cn("bg-card min-w-0 px-4 py-3.5", className)}>
      <span className="text-muted-foreground flex items-center gap-1.5">
        <Icon className={cn("size-4 shrink-0", tone === "ok" && "text-ok", tone === "err" && "text-err")} style={color ? { color } : undefined} strokeWidth={1.75} />
        <span className="min-w-0">{label}</span> <Help text={tip} />
      </span>
      <div className="font-grotesk mt-2 text-[26px] leading-8 font-semibold tracking-[-0.02em] tabular-nums">
        {value}
        {unit && <small className="font-grotesk text-muted-foreground ml-1 text-[15px] leading-none font-light tracking-normal">{unit}</small>}
      </div>
      <div className="text-muted-foreground mt-1 text-xs leading-4">{children}</div>
    </div>
  );
}

export function GradeSection({ g, prior, scope, period }: { g: GradeSummary; prior?: GradeSummary | null; scope: Scope; period: Period }) {
  const { ws } = useWs();
  const avg = g.average;
  const ungraded = g.total - g.graded - g.pending;
  return (
    <>
      <div className="bg-border grid grid-cols-1 gap-px border sm:grid-cols-2 xl:grid-cols-4">
        <Stat icon={Award} color={avg != null ? gradeColor(avg) : undefined} label="Average grade" tip="The average score across every graded session, out of 100." value={avg != null ? avg.toFixed(1) : "—"} unit={avg != null ? gradeLetter(avg) : undefined}>
          {n(g.graded)} graded sessions
          <br />
          {prior?.average != null ? `${period.was}: ${prior.average.toFixed(1)} (${n(prior.graded)} sessions)` : "No earlier data"}
        </Stat>
        <Stat icon={Gauge} label="Graded" tip="Share of sessions in this period that have a grade. A session goes ungraded when no procedure applied, or a judgment is missing; pending ones are still being graded." value={pct(g.graded, g.total)} unit="%">
          {n(g.graded)} of {n(g.total)} sessions
          <br />
          {n(Math.max(0, ungraded))} ungraded · {n(g.pending)} pending
        </Stat>
        <Stat icon={Goal} tone="ok" label="Every goal reached" tip="Graded sessions where every procedure reached its goal, so each earned its full 60 goal points." value={pct(g.all_goals, g.graded)} unit="%">
          {n(g.all_goals)} of {n(g.graded)} graded sessions
          <br />
          {prior?.graded ? `${period.was}: ${pct(prior.all_goals, prior.graded)}%` : "No earlier data"}
        </Stat>
        <Stat icon={ArrowDownToLine} tone="err" label="Capped at C+" tip="Sessions that would have scored higher but broke a forbidden rule or skipped a required step, so their grade was held at C+." value={pct1(g.capped, g.graded).replace("%", "")} unit="%">
          {n(g.capped)} of {n(g.graded)} graded sessions
          <br />
          {prior?.graded ? `${period.was}: ${pct1(prior.capped, prior.graded)}` : "No earlier data"}
        </Stat>
      </div>
      <div className="mt-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 bg-[var(--band)] px-4 py-3.5">
        <b className="font-semibold whitespace-nowrap">60 pts</b>
        <span>Goal reached. All or nothing per procedure.</span>
        <b className="font-semibold whitespace-nowrap">40 pts</b>
        <span>Steps followed, split evenly across steps. A step done out of order earns ¾ when order matters.</span>
        <b className="font-semibold whitespace-nowrap">Cap C+</b>
        <span>Any forbidden rule broken or required step skipped holds the procedure at C+, whatever it earned.</span>
        <b className="font-semibold whitespace-nowrap">Session</b>
        <span>The average of its procedures' scores. Letters: A 93+, A− 90, B+ 87, B 83, B− 80, C+ 77, C 73, C− 70, D 60–69, F under 60.</span>
      </div>
      {g.cap_reasons.length > 0 && (
        <>
          <p className="mt-5 font-medium">What capped grades most often</p>
          <ul className="mt-4">
            {g.cap_reasons.slice(0, 5).map((r) => (
              <li key={`${r.procedure_id}/${r.rule_id}`} className="grid grid-cols-[minmax(0,1fr)_auto] gap-4 border-t py-2">
                <span className="truncate">
                  <span className="text-muted-foreground mr-2 text-xs">{r.reason}</span>
                  <RuleText text={r.text} />
                </span>
                <HrefLink
                  href={sessionsHref(ws, { procedure: r.procedure_id, rule: r.rule_id, grade: "capped", suppressed: undefined, since: scope.start, through: scope.end, until: undefined }, scope)}
                  className="whitespace-nowrap underline underline-offset-[3px] tabular-nums"
                >
                  {n(r.calls)} {r.calls === 1 ? "session" : "sessions"}
                </HrefLink>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

export function StatsSection({ d, period }: { d: OverviewResponse; period: Period }) {
  const c = d.tiles.current;
  const p = d.tiles.prior;
  const hasPrior = p.sessions_checked > 0;
  const was = <T,>(v: T) => (hasPrior ? v : null);
  const runsFollowed = d.scoreboard.reduce((s, r) => s + r.followed, 0);
  const share1 = (a: number, b: number) => (b ? Math.round((1000 * a) / b) / 10 : null);
  return (
    <div className="bg-border grid grid-cols-1 gap-px border sm:grid-cols-2 xl:grid-cols-5">
      <Stat icon={CircleCheck} tone="ok" label="Sessions fully followed" tip="Sessions where every procedure that applied was followed: every step done, in order, no forbidden rule broken." value={c.followed_pct ?? "—"} unit="%">
        {n(c.followed)} of {n(c.sessions_checked)} sessions
        <br />
        <Change now={c.followed_pct} was={was(p.followed_pct)} before={period.before} />
      </Stat>
      <Stat icon={TriangleAlert} tone="err" label="Sessions with a deviation" tip="Sessions where at least one step was skipped or a forbidden rule was broken. Read these first." value={c.need_attention_pct ?? "—"} unit="%">
        {n(c.need_attention)} of {n(c.sessions_checked)} sessions
        <br />
        <Change now={c.need_attention_pct} was={was(p.need_attention_pct)} goodUp={false} before={period.before} />
      </Stat>
      <Stat
        icon={Flag}
        label="Procedure runs fully followed"
        tip="Each time a procedure applies to a session counts as one run, so a session with two procedures counts twice. This is the share of runs where the agent did every step, in order, and broke no forbidden rule. (Was “Pass rate”.)"
        value={c.pass_rate ?? "—"}
        unit="%"
      >
        {n(runsFollowed)} of {n(c.measurable_checks)} runs
        <br />
        <Change now={c.pass_rate} was={was(p.pass_rate)} before={period.before} />
      </Stat>
      <Stat
        icon={ListTodo}
        tone="ok"
        label="Rules kept"
        tip="Every step and forbidden rule is judged separately in each session. This is the share of those individual judgements that passed, so it stays high even when most sessions miss one thing."
        value={c.rule_pass_rate ?? "—"}
        unit="%"
      >
        {n(c.rule_passes)} of {n(c.rule_n)} rule checks
        <br />
        <Change now={c.rule_pass_rate} was={was(p.rule_pass_rate)} before={period.before} />
      </Stat>
      <Stat className="sm:col-span-2 xl:col-span-1" icon={Ban} tone="err" label="Forbidden rule broken" tip="Share of sessions where the agent did something a procedure forbids at least once, like quoting a wait time it can't see." value={pct1(c.never_sessions, c.sessions_checked).replace("%", "")} unit="%">
          {n(c.never_sessions)} of {n(c.sessions_checked)} sessions ({n(c.never_violations)} times)
          <br />
          <Change now={share1(c.never_sessions, c.sessions_checked)} was={was(share1(p.never_sessions, p.sessions_checked))} goodUp={false} before={period.before} />
      </Stat>
    </div>
  );
}
