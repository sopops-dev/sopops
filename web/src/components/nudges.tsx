import { useQuery } from "@tanstack/react-query";
import { Fragment, type ReactNode } from "react";
import { MessageSquareDashed } from "lucide-react";
import { type SessionDetail } from "@/lib/api";
import { ruleName } from "@/lib/insights";
import { RULE_STATUS } from "@/lib/review";
import { controls } from "@/lib/controls";
import { when, plural } from "@/lib/kinds";
import {
  type Counts,
  type Nudge,
  type Filters,
  type Outcome,
  labels,
  outcomes,
  descriptions,
  nudgeHref,
  useNudges,
  recoveryRate,
} from "@/lib/nudges";
import { useWs, wsHref } from "@/lib/workspace";
import { ErrorBanner, Note, PageTitle, Sub, Tag } from "./bits";
import { HrefLink, useGo } from "./href-link";
import { Page } from "./item-shell";
import { Button } from "./ui/button";

function OutcomeLabel({ value }: { value: Outcome }) {
  return (
    <Tag
      className={
        value === "recovered"
          ? "border-transparent bg-primary text-primary-foreground"
          : value === "unresolved"
            ? "bg-err-soft text-err"
            : ""
      }
    >
      {labels[value]}
    </Tag>
  );
}

function Delivery({ event }: { event: Nudge }) {
  return (
    <span className="text-muted-foreground text-xs">
      {event.applied_at ? "Added to model context" : event.received_at ? "Received by SDK" : "Receipt unconfirmed"}
    </span>
  );
}

function Timing({ event }: { event: Nudge }) {
  const time = (iso: string | null) => {
    if (!iso) return "Unconfirmed";
    const ms = Date.parse(iso) - Date.parse(event.created_at);
    return (
      <time dateTime={iso} title={iso}>
        {new Date(iso).toISOString().slice(11, 23)}
        {iso !== event.created_at && ms >= 0 ? (
          <>
            {" "}
            <span className="whitespace-nowrap">(+{ms} ms)</span>
          </>
        ) : null}
      </time>
    );
  };
  return (
    <details className="text-xs">
      <summary className="cursor-pointer text-muted-foreground hover:text-foreground">Technical details</summary>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 tabular-nums">
        <dt>Triggered (UTC)</dt>
        <dd>{time(event.created_at)}</dd>
        <dt>Received by SDK</dt>
        <dd>{time(event.received_at)}</dd>
        <dt>In model context</dt>
        <dd>{time(event.applied_at)}</dd>
        <dt>Source sequence</dt>
        <dd>{event.source_seq}</dd>
        {event.procedure_id && (
          <>
            <dt>Procedure</dt>
            <dd>{event.procedure_id}</dd>
          </>
        )}
        {event.rule_id && (
          <>
            <dt>Rule</dt>
            <dd>{event.rule_id}</dd>
          </>
        )}
        <dt>Control ID</dt>
        <dd className="font-mono">{event.control_id}</dd>
        <dt>Nudge ID</dt>
        <dd className="font-mono">{event.id}</dd>
      </dl>
    </details>
  );
}

function Event({ event, checks }: { event: Nudge; checks: SessionDetail["checks"] }) {
  const rule =
    event.rule_count === 1 && (event.outcome === "recovered" || event.outcome === "unresolved")
      ? checks.find((c) => c.procedure_id === event.procedure_id)?.rules.find((r) => r.rule_id === event.rule_id)
      : undefined;
  const { ws } = useWs();
  return (
    <li className="my-2 grid gap-1.5 border-l-2 border-primary bg-brand-soft p-3 text-sm wrap-anywhere">
      <div className="flex flex-wrap items-center gap-2">
        <MessageSquareDashed className="size-4 text-primary" aria-hidden />
        <span className="font-semibold">Private nudge</span>
        <OutcomeLabel value={event.outcome} />
        <Delivery event={event} />
      </div>
      <p>
        <HrefLink href={nudgeHref(ws, { control_id: event.control_id })}>{event.title}</HrefLink> · {event.trigger}
      </p>
      <p className="whitespace-pre-wrap">{event.text}</p>
      <p className="text-xs">
        {rule ? (
          <>
            {ruleName(rule.kind, rule.index)} · {rule.text} ·{" "}
            <span className="font-semibold capitalize">{RULE_STATUS[rule.correction?.status ?? rule.status].label}</span>
            {rule.suppressed && !rule.correction && " (dismissed by a reviewer)"}
          </>
        ) : (
          descriptions[event.outcome]
        )}
      </p>
      <Timing event={event} />
    </li>
  );
}

// Only use the server's reconciled transcript index. A streamed sequence
// number can point at a different message after the final upload.
export function Transcript({ session, children }: { session: SessionDetail; children: ReactNode[] }) {
  const events = useNudges({ session_id: session.id, limit: 200 }, session.platform === "livekit");
  const byTurn = new Map<number, Nudge[]>();
  for (const e of [...(events.data?.items ?? [])].reverse()) {
    const index = e.turn_index != null && e.turn_index >= 0 && e.turn_index < children.length ? e.turn_index : -1;
    const group = byTurn.get(index) ?? [];
    group.push(e);
    byTurn.set(index, group);
  }
  const items = (index: number) =>
    byTurn.get(index)?.map((event) => <Event key={event.id} event={event} checks={session.checks} />);
  return (
    <>
      {events.error && <ErrorBanner error={events.error} lead="Couldn’t load nudges." />}
      {!children.length && <Note>No turns.</Note>}
      <ol>
        {children.map((turn, i) => (
          <Fragment key={i}>
            {turn}
            {items(i)}
          </Fragment>
        ))}
      </ol>
      {byTurn.has(-1) && (
        <>
          <Note>Nudges without a matching turn</Note>
          <ol>{items(-1)}</ol>
        </>
      )}
      {events.data && events.data.total > events.data.items.length && (
        <Note>Showing the latest {events.data.items.length} nudges.</Note>
      )}
    </>
  );
}

export function ControlRecovery({ id, counts }: { id: string; counts?: Counts }) {
  const { ws } = useWs();
  const rate = counts && recoveryRate(counts);
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm tabular-nums">
      <HrefLink href={nudgeHref(ws, { control_id: id })}>
        {plural(counts?.nudges ?? 0, "nudge", "nudges")} in 30 days
      </HrefLink>
      {counts && counts.nudges > 0 && (
        <>
          <span className="font-medium">{rate ? rate + " recovered" : "No measured outcomes"}</span>
          {outcomes.map((outcome) => (
            <HrefLink
              key={outcome}
              href={nudgeHref(ws, { control_id: id, outcome })}
              className="text-muted-foreground hover:text-primary"
            >
              {counts[outcome]} {labels[outcome].toLowerCase()}
            </HrefLink>
          ))}
        </>
      )}
    </div>
  );
}

const size = 20;
const select = "h-9 w-full max-w-64 rounded-md border bg-background px-2 text-sm";
export function NudgeSessions({ filters }: { filters: Filters }) {
  const { ws, cfg } = useWs();
  const go = useGo();
  const list = useQuery({ queryKey: ["ws", ws, "controls"], queryFn: () => controls.list(ws) });
  const res = useNudges({ ...filters, limit: size });
  const offset = filters.offset ?? 0;
  const change = (patch: Filters) => go(nudgeHref(ws, { ...filters, offset: undefined, ...patch }));
  return (
    <Page wide>
      <PageTitle
        aside={
          <HrefLink className="ml-auto text-sm" href={wsHref(ws, "sessions")}>
            All sessions
          </HrefLink>
        }
      >
        Sessions with nudges
      </PageTitle>
      <Sub>
        Each row links one nudge to its session. Recovery means the final check found no deviation on the same
        rule. A delivery receipt alone cannot establish recovery.
      </Sub>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select
          className={select}
          aria-label="Control"
          value={filters.control_id ?? ""}
          onChange={(e) => change({ control_id: e.target.value || undefined })}
        >
          <option value="">All controls</option>
          {filters.control_id && !list.data?.items.some((c) => c.id === filters.control_id) && (
            <option value={filters.control_id}>{res.data?.items[0]?.title || "Selected control"}</option>
          )}
          {list.data?.items.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title}
            </option>
          ))}
        </select>
        <select
          className={select}
          aria-label="Nudge outcome"
          value={filters.outcome ?? ""}
          onChange={(e) => change({ outcome: (e.target.value || undefined) as Outcome | undefined })}
        >
          <option value="">All outcomes</option>
          {outcomes.map((o) => (
            <option key={o} value={o}>
              {labels[o]}
            </option>
          ))}
        </select>
        <select
          className={select}
          aria-label="Agent"
          value={filters.agent_id ?? ""}
          onChange={(e) => change({ agent_id: e.target.value || undefined })}
        >
          <option value="">All agents</option>
          {[...new Set([...cfg.agents.map((a) => a.id), ...(filters.agent_id ? [filters.agent_id] : [])])].map(
            (a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ),
          )}
        </select>
        <select
          className={select}
          aria-label="Nudge period"
          value={filters.started_after ? "results" : filters.days ?? 30}
          onChange={(e) => change({ days: Number(e.target.value), started_after: undefined, started_before: undefined })}
        >
          {filters.started_after && <option value="results">Results date range</option>}
          {[1, 7, 30, 90, 365].map((n) => (
            <option key={n} value={n}>
              {n === 1 ? "Today (UTC)" : "Last " + n + " days (UTC)"}
            </option>
          ))}
        </select>
      </div>
      {(filters.started_after || filters.procedure || filters.channel || filters.release_ids) && (
        <div className="mb-4 flex flex-wrap gap-3 text-sm">
          {filters.started_after && filters.started_before && <span>{when(filters.started_after)} – {when(filters.started_before)}</span>}
          {filters.procedure && <span>Procedure · {filters.procedure}</span>}
          {filters.channel && <span>Channel · {filters.channel}</span>}
          {filters.release_ids && <span>Releases · {filters.release_ids}</span>}
          <HrefLink href={nudgeHref(ws)}>Clear filters</HrefLink>
        </div>
      )}
      {list.error && <ErrorBanner error={list.error} />}
      {res.error && <ErrorBanner error={res.error} />}
      {res.isPending && <Note>Loading nudges…</Note>}
      {res.data && (
        <>
          {!res.data.items.length ? (
            <Note>No nudges match these filters.</Note>
          ) : (
            <ul className="divide-y border">
              {res.data.items.map((e) => (
                <li
                  key={e.id}
                  className="grid items-start gap-2 p-4 text-sm wrap-anywhere md:grid-cols-[12rem_minmax(0,1fr)_11rem]"
                >
                  <div>
                    <HrefLink
                      className="font-medium"
                      href={
                        wsHref(ws, "sessions", e.session_id) +
                        (e.turn_index == null ? "" : "?turn=" + e.turn_index)
                      }
                    >
                      {e.agent_id || "View session"} ↗
                    </HrefLink>
                    <p className="text-xs text-muted-foreground">{when(e.created_at)}</p>
                  </div>
                  <div>
                    <p className="font-medium">
                      {e.title} · {e.trigger}
                    </p>
                    <p className="text-muted-foreground">{e.text}</p>
                  </div>
                  <div className="flex flex-wrap items-start gap-1 md:flex-col">
                    <OutcomeLabel value={e.outcome} />
                    <Delivery event={e} />
                  </div>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <span className="mr-auto text-muted-foreground">{plural(res.data.total, "nudge", "nudges")}</span>
            {(offset > 0 || res.data.total > size) && (
              <>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!offset}
                  onClick={() => change({ offset: Math.max(0, offset - size) })}
                >
                  Previous
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={offset + size >= res.data.total}
                  onClick={() => change({ offset: offset + size })}
                >
                  Next
                </Button>
              </>
            )}
          </div>
        </>
      )}
    </Page>
  );
}
