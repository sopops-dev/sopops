import { BarChart, Bar, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Scope } from "@/lib/insights";
import type { InsightFilters } from "@/lib/api";
import {
  outcomes,
  labels,
  descriptions,
  nudgeHref,
  recoveryRate,
  useControlsEnabled,
  useNudges,
} from "@/lib/nudges";
import { useWs } from "@/lib/workspace";
import { HrefLink } from "../href-link";
import { AXIS, ChartTip, Legend, WidgetCard } from "./kit";

const colors = {
  recovered: "var(--o-followed)",
  unresolved: "var(--o-deviated)",
  pending: "var(--o-partial)",
  unknown: "var(--o-none)",
};
const dates = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

export function Recovery({ filters, period }: { filters: InsightFilters; period: Scope }) {
  const enabled = useControlsEnabled();
  const { ws } = useWs();
  const scope = {
    started_after: period.start,
    started_before: period.end,
    procedure: filters.procedure,
    agent_id: filters.agent,
    release_ids: filters.release?.join(","),
    channel: filters.channel,
  };
  const report = useNudges({ ...scope, limit: 1 });
  if (!enabled) return null;
  const data = report.data;
  const summary = data?.summary;
  const rate = summary && recoveryRate(summary);
  const activity = new Map(data?.daily.map((row) => [row.date, row]));
  const first = Date.parse(period.start.slice(0, 10));
  const last = Date.parse(period.end.slice(0, 10));
  const day = 86_400_000;
  const rows = Array.from({ length: (last - first) / day + 1 }, (_, i) => {
    const key = new Date(first + i * day).toISOString().slice(0, 10);
    return { date: key, recovered: 0, unresolved: 0, pending: 0, unknown: 0, nudges: 0, ...activity.get(key) };
  });
  return (
    <WidgetCard
      className="mt-7"
      title="Recovery after nudges"
      subtitle="By session start date (UTC)"
      action={
        <HrefLink className="text-sm" href={nudgeHref(ws, scope)}>
          View sessions
        </HrefLink>
      }
      loading={report.isPending}
      error={report.error}
      onRetry={() => void report.refetch()}
      empty={!summary?.nudges}
      emptyMessage="No nudges in this period."
    >
      {summary && (
        <>
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <span className="font-grotesk text-2xl font-medium tabular-nums">
              {rate ? rate + " recovered" : "No measured outcomes"}
            </span>
            <span className="text-sm text-muted-foreground">
              {summary.recovered} of {summary.recovered + summary.unresolved} measured nudges
            </span>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Recovery means every triggered SOP rule passed the final check. A step completed late counts. Only recovered and unresolved nudges
            count toward the rate.
          </p>
          <div className="my-4 flex flex-wrap gap-x-5 gap-y-2 text-sm tabular-nums">
            <HrefLink href={nudgeHref(ws, scope)}>{summary.nudges} total</HrefLink>
            {outcomes.map((o) => (
              <HrefLink key={o} href={nudgeHref(ws, { ...scope, outcome: o })}>
                {summary[o]} {labels[o].toLowerCase()}
              </HrefLink>
            ))}
          </div>
          <Legend items={outcomes.map((o) => ({ label: labels[o], color: colors[o], tip: descriptions[o] }))} />
          <div className="mt-2 h-44">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
                <CartesianGrid vertical={false} stroke="var(--grid)" />
                <XAxis {...AXIS} dataKey="date" tickFormatter={(x) => dates.format(new Date(x))} minTickGap={20} />
                <YAxis {...AXIS} allowDecimals={false} width={36} />
                <Tooltip
                  cursor={{ fill: "var(--muted)" }}
                  content={(p) => (
                    <ChartTip
                      {...p}
                      head={(x) => dates.format(new Date(x))}
                      footer={(x) => {
                        const d = activity.get(x);
                        const r = d && recoveryRate(d);
                        return r ? r + " recovered" : "No measured outcomes";
                      }}
                    />
                  )}
                />
                {outcomes.map((o) => (
                  <Bar
                    key={o}
                    dataKey={o}
                    name={labels[o]}
                    fill={colors[o]}
                    stackId="recovery"
                    maxBarSize={36}
                    isAnimationActive={false}
                  />
                ))}
              </BarChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
    </WidgetCard>
  );
}
