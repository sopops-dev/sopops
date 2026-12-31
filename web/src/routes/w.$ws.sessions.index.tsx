import { createFileRoute } from "@tanstack/react-router";
import { NudgeSessions } from "@/components/nudges";
import { type Filters, outcomes, useControlsEnabled } from "@/lib/nudges";
import { SessionsView } from "@/components/sessions";
import type { SessionFilters } from "@/lib/api";
import { nums } from "@/lib/insights";

const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
const oneOf = <T extends string>(v: unknown, options: readonly T[]) => (options.includes(v as T) ? (v as T) : undefined);
const RESULTS = ["deviated", "partial", "followed", "not_measurable"] as const;
const RULE_STATUSES = ["done", "out_of_order", "skipped", "not_reached", "not_applicable", "violated", "ok", "present", "unheeded", "absent"] as const;

export const Route = createFileRoute("/w/$ws/sessions/")({
  validateSearch: (s: Record<string, unknown>): SessionFilters & Filters & {view?: "nudges"} => {
    if (s.view === "nudges") {
      const offset = Number(s.offset);
      return {
        view: "nudges",
        control_id: str(s.control_id),
        agent_id: str(s.agent_id),
        procedure: str(s.procedure),
        channel: oneOf(s.channel, ["voice", "text"] as const),
        release_ids: typeof s.release_ids === "number" ? String(s.release_ids) : str(s.release_ids),
        started_after: str(s.started_after),
        started_before: str(s.started_before),
        outcome: oneOf(s.outcome, outcomes),
        days: [1, 7, 30, 90, 365].includes(Number(s.days)) ? Number(s.days) : 30,
        offset: Number.isSafeInteger(offset) && offset >= 0 ? offset : 0,
      };
    }
    const statuses = (Array.isArray(s.rule_status) ? s.rule_status : s.rule_status != null ? [s.rule_status] : [])
      .map((v) => oneOf(v, RULE_STATUSES))
      .filter((v): v is (typeof RULE_STATUSES)[number] => !!v);
    const release = Number(s.release);
    return {
      grade: oneOf(s.grade, ["capped", "ungraded", "pending"] as const),
      releases: nums(s.releases), test: str(s.test), through: str(s.through),
      agent: str(s.agent),
      channel: oneOf(s.channel, ["voice", "text"] as const),
      status: oneOf(s.status, ["open", "received", "routed", "checked", "excluded", "incomplete", "failed"] as const),
      result: oneOf(s.result, RESULTS),
      since: str(s.since),
      until: str(s.until),
      release: s.release != null && Number.isInteger(release) ? release : undefined,
      procedure: str(s.procedure),
      procedure_result: oneOf(s.procedure_result, RESULTS),
      rule: str(s.rule) ?? (typeof s.rule === "number" ? String(s.rule) : undefined),
      rule_status: statuses.length ? statuses : undefined,
      pattern: str(s.pattern),
      theme: str(s.theme),
      finding: typeof s.finding === "boolean" ? s.finding : undefined,
      eligible: typeof s.eligible === "boolean" ? s.eligible : undefined,
      suppressed: typeof s.suppressed === "boolean" ? s.suppressed : undefined,
    };
  },
  component: Sessions,
});

function Sessions() {
  const { view, ...filters } = Route.useSearch();
  const enabled = useControlsEnabled();
  const navigate = Route.useNavigate();
  if (enabled && view === "nudges") return <NudgeSessions filters={filters} />;
  return <SessionsView filters={filters} onFilters={(search) => navigate({ search, replace: true })} />;
}
