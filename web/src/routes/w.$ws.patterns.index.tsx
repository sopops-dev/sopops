import { createFileRoute } from "@tanstack/react-router";
import { type PatternsSearch, PatternsView } from "@/components/review";
import { useQuery } from "@tanstack/react-query";
import { q } from "@/lib/api";
import { WatchesView } from "@/components/pattern-watches";
import { VERDICTS } from "@/lib/review";

import { CorrectionQueueView } from "@/components/correction-queue";
import { DEMO } from "@/lib/demo";

const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
const TABS = ["review", "open", "fixing", "fixed", "all", "ignored"] as const;
const VERDICT_FILTERS = ["none", "has", "any", ...VERDICTS] as const;

export const Route = createFileRoute("/w/$ws/patterns/")({
  validateSearch: (
    s: Record<string, unknown>,
  ): PatternsSearch & {
    watch?: string;
    view?: "grouped" | "individual" | "watches";
  } => ({
    watch: str(s.watch),
    view:
      s.view === "watches" || s.view === "grouped" || s.view === "individual"
        ? s.view
        : undefined,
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
  const hostedWatches =
    useQuery(q.features()).data?.features.includes("pattern_watches") ?? false;
  if (hostedWatches && search.view === "watches")
    return <WatchesView id={search.watch} />;
  if (!DEMO && search.view === "grouped") return <CorrectionQueueView hostedWatches={hostedWatches} />;
  return (
    <PatternsView
      hostedWatches={hostedWatches}
      individual={search.view === "individual"}
      search={search}
      onSearch={(s) =>
        navigate({ search: { ...s, view: search.view }, replace: true })
      }
    />
  );
}
