import { createFileRoute } from "@tanstack/react-router";
import { type PatternsSearch, PatternsView } from "@/components/review";
import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { q } from "@/lib/api";
import { prefs } from "@/lib/prefs";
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
  const features = useQuery(q.features());
  const watches = features.data?.features.includes("pattern_watches");
  // Until the server has said, what it said last time, so the tabs don't push the page down when they come.
  const hostedWatches = watches ?? (features.isPending && prefs.get("patterns.watches") === "1");
  useEffect(() => {
    if (watches !== undefined) prefs.set("patterns.watches", watches ? "1" : "0");
  }, [watches]);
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
