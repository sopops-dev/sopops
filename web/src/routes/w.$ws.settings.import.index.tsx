import { createFileRoute } from "@tanstack/react-router";
import {
  ImportStart,
  ImportReviewedAgents,
} from "@/components/onboarding/start";

/** Bringing agents in, inside settings so the rail stays put when you click it there. */
export const Route = createFileRoute("/w/$ws/settings/import/")({
  validateSearch: (s: Record<string, unknown>): { fromReview?: boolean } => ({
    fromReview:
      s.fromReview === true || s.fromReview === "1" || s.fromReview === 1
        ? true
        : undefined,
  }),
  component: Screen,
});
function Screen() {
  return Route.useSearch().fromReview ? (
    <ImportReviewedAgents />
  ) : (
    <ImportStart />
  );
}
