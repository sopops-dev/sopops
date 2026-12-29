import { useQuery } from "@tanstack/react-query";
import { client } from "@/client/client.gen";
import { call, q } from "./api";
import { useWs, wsHref } from "./workspace";

export const outcomes = ["recovered", "unresolved", "pending", "unknown"] as const;
export type Outcome = (typeof outcomes)[number];
export const labels: Record<Outcome, string> = {
  recovered: "Recovered",
  unresolved: "Unresolved",
  pending: "Pending",
  unknown: "Unknown",
};
export const descriptions: Record<Outcome, string> = {
  recovered: "Every triggered SOP rule passed the final check. A step completed late counts.",
  unresolved: "The final check found a triggered rule still skipped or violated.",
  pending: "The final check is still running, or analysis is paused.",
  unknown: "No comparable final rule result is available.",
};
export type Counts = Record<Outcome, number> & { nudges: number };
export interface Nudge {
  id: string;
  control_id: string;
  title: string;
  text: string;
  session_id: string;
  agent_id: string | null;
  created_at: string;
  source_seq: number;
  turn_index: number | null;
  procedure_id: string | null;
  rule_id: string | null;
  rule_count: number;
  outcome: Outcome;
  received_at: string | null;
  applied_at: string | null;
  trigger: string;
}
type Report = {
  items: Nudge[];
  total: number;
  summary: Counts;
  by_control: (Counts & { control_id: string })[];
  daily: (Counts & { date: string })[];
};
export type Filters = {
  control_id?: string;
  outcome?: Outcome;
  days?: number;
  agent_id?: string;
  started_after?: string;
  started_before?: string;
  procedure?: string;
  release_ids?: string;
  channel?: "voice" | "text";
  offset?: number;
};
type Query = Filters & { session_id?: string; limit: number };
export function nudgeHref(ws: string, filters: Filters = {}) {
  const params = new URLSearchParams({ view: "nudges" });
  for (const [key, val] of Object.entries(filters)) if (val != null) params.set(key, String(val));
  return wsHref(ws, "sessions") + "?" + params.toString();
}
export function useControlsEnabled() {
  return useQuery(q.features()).data?.features.includes("controls") ?? false;
}
export function useNudges(query: Query, enabled = true) {
  const { ws } = useWs();
  const hosted = useControlsEnabled();
  return useQuery({
    queryKey: ["ws", ws, "nudges", query],
    queryFn: () =>
      call(client.get<{ 200: Report }>({ url: "/v1/workspaces/" + encodeURIComponent(ws) + "/nudges", query })),
    enabled: hosted && enabled,
    refetchInterval: query.session_id ? 10000 : 60000,
  });
}
export function recoveryRate(c: Counts) {
  const measured = c.recovered + c.unresolved;
  return measured ? Math.round((100 * c.recovered) / measured) + "%" : null;
}
