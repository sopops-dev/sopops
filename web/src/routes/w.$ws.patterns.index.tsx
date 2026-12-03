import { createFileRoute } from "@tanstack/react-router";
import { type PatternsSearch, PatternsView } from "@/components/review";
import { VERDICTS } from "@/lib/review";

import { CorrectionQueueView } from "@/components/correction-queue";
import { DEMO } from "@/lib/demo";

const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
const TABS = ["review", "open", "fixing", "fixed", "all", "ignored"] as const;
const VERDICT_FILTERS = ["none", "has", "any", ...VERDICTS] as const;

export const Route = createFileRoute("/w/$ws/patterns/")({
  validateSearch: (s: Record<string, unknown>): PatternsSearch & { view?: "grouped" } => ({
    view: s.view === "grouped" ? "grouped" : undefined,
    tab: TABS.find((t) => t === s.tab),
    procedure: str(s.procedure),
    theme: str(s.theme),
    verdict: VERDICT_FILTERS.find((v) => v === s.verdict),
  }),
  component: Patterns,
});

function Patterns() {
  const search = Route.useSearch();
  const navigate = Route.useNavigate();
  if (!DEMO && search.view === "grouped") return <CorrectionQueueView/>;
  return <PatternsView search={search} onSearch={(s) => navigate({ search: s, replace: true })} />;
}
