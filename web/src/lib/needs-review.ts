// What waits for a verdict, for the rail's count and the pages that list it. Apart from those pages' components, so the
// frame every page loads doesn't bring them along.
import { queryOptions, useQuery } from "@tanstack/react-query";
import { call, sdk } from "./api";
import { DEMO } from "./demo";
import { rq } from "./review";

export const sopSummaryQuery = (ws: string) =>
  queryOptions({
    queryKey: ["ws", ws, "sop-review", "summary"],
    enabled: !DEMO,
    queryFn: () => call(sdk.sopReviewSummary({ path: { workspace: ws } })),
    staleTime: 30_000,
    retry: false,
    refetchInterval: (q) => (q.state.data?.pending ? 30_000 : false),
  });

export const useSopSummary = (ws: string) => useQuery(sopSummaryQuery(ws));

export function useNeedsReview(ws: string) {
  const sop = useSopSummary(ws);
  const res = useQuery({ ...rq.reviewCount(ws), enabled: DEMO || sop.isError || sop.data?.enabled === false, retry: false });
  if (sop.data?.enabled) return sop.data.counts.review;
  return res.data ? (res.data.total ?? res.data.items.length) : null;
}
