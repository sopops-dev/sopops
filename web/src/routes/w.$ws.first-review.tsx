import { createFileRoute, notFound } from "@tanstack/react-router";
import { FirstReview } from "@/components/onboarding/first-review";
import { DEMO } from "@/lib/demo";

export const Route = createFileRoute("/w/$ws/first-review")({
  beforeLoad: () => {
    if (!DEMO) throw notFound();
  },
  component: FirstReview,
});
