import type { Grade, GradeSummary } from "@/lib/api";
import { sessionsHref, type Scope } from "@/lib/insights";
import { useWs } from "@/lib/workspace";
import { HrefLink } from "./href-link";

export const numberGrade = (value?: number | null) => value == null ? "—" : value.toLocaleString(undefined, { maximumFractionDigits: 2 });

export function GradeMark({ grade }: { grade?: Grade | null }) {
  return <span className="whitespace-nowrap font-medium tabular-nums" title={grade?.ungraded_reason ?? undefined}>
    {grade == null ? "Pending" : grade.score == null ? "Ungraded" : `${numberGrade(grade.score)} (${grade.letter})`}
  </span>;
}

export function GradeMetrics({ data, title, procedure, scope, previous }: {
  data: GradeSummary; title: string; procedure?: string; scope?: Scope; previous?: GradeSummary | null;
}) {
  const { ws } = useWs();
  const share = (n: number, total: number) => `${total ? Math.round(100 * n / total) + "%" : "—"} (${n}/${total})`;
  const metrics = [
    ...(procedure ? [["Procedure grade", numberGrade(data.procedure_average), `${data.procedure_n} graded procedures`]] : []),
    [procedure ? "Call grade when this procedure ran" : title, numberGrade(data.average), `${data.graded} graded calls`],
    ["Graded coverage", share(data.graded, data.total), `${data.pending} pending · ${data.total - data.pending - data.graded} ungraded`],
    ["All goals reached", share(data.all_goals, data.graded), "Of graded calls"],
    ["Capped calls", String(data.capped), "Score lowered by a cap"],
  ];
  return <section className="my-4 rounded-lg border p-4">
    <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{metrics.map(([label, value, detail]) =>
      <div key={label}><dt className="text-sm text-muted-foreground">{label}</dt><dd className="font-semibold tabular-nums">{value}</dd>
        <dd className="text-xs text-muted-foreground">{detail}</dd></div>)}</dl>
    {previous && <p className="mt-3 text-sm">Prior average call grade {numberGrade(previous.average)} ({previous.graded} graded calls)</p>}
    {!!data.cap_reasons.length && scope && <div className="mt-4 text-sm"><b>Most frequent cap reasons</b><ul>
      {data.cap_reasons.map(r => <li key={r.procedure_id + "/" + r.rule_id}>
        <HrefLink href={sessionsHref(ws, { procedure: r.procedure_id, rule: r.rule_id, grade: "capped", suppressed: undefined,
          since: scope.start, through: scope.end, until: undefined }, scope)}>
          {r.reason} · {r.text} ({r.calls} {r.calls === 1 ? "call" : "calls"})
        </HrefLink></li>)}
    </ul></div>}
  </section>;
}
