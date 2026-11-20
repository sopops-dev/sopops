import { createFileRoute } from "@tanstack/react-router";
import { FirstReview } from "@/components/onboarding/first-review";
import { LiveFirstReview } from "@/components/onboarding/live-first-review";
import { DEMO } from "@/lib/demo";

export const Route = createFileRoute("/w/$ws/first-review")({
  validateSearch: (s: Record<string, unknown>): { import?: string } => ({
    import: typeof s.import === "string" ? s.import : undefined,
  }),
  component: Screen,
});
function Screen() {
  const search = Route.useSearch();
  return DEMO ? <FirstReview /> : <LiveFirstReview importId={search.import} />;
}
