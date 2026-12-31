// Whether a team's calls reach sopops, from what's really there.
import { queryOptions, useQuery } from "@tanstack/react-query";
import { allRows, call, sdk } from "./api";

const captureQuery = (ws: string) => queryOptions({ queryKey: ["ws", ws, "runtime", "capture"], queryFn: () => call(sdk.getCapture({ path: { workspace: ws } })) });
const platformsQuery = (ws: string) => queryOptions({ queryKey: ["ws", ws, "runtime", "platforms"], queryFn: () => allRows((query) => sdk.listPlatforms({ path: { workspace: ws }, query })) });
export const firstSessionQuery = (ws: string) =>
  queryOptions({ queryKey: ["ws", ws, "sessions", "first"], queryFn: () => call(sdk.listSessions({ path: { workspace: ws }, query: { limit: 1 } })) });

/** Whether calls can reach sopops: a platform connected or a webhook secret made, or a session already in. */
export function useCallsConnected(ws: string): boolean {
  const capture = useQuery(captureQuery(ws));
  const creds = useQuery(platformsQuery(ws));
  const sessions = useFirstSession(ws);
  const c = capture.data;
  return Boolean(
    c?.livekit.connected || c?.elevenlabs.post_call_secret.set || c?.elevenlabs.last_post_call_at || creds.data?.some((p) => p.webhook_secret.set) || sessions,
  );
}

export function useFirstSession(ws: string): boolean | undefined {
  const q = useQuery(firstSessionQuery(ws));
  return q.data ? q.data.items.length > 0 : undefined;
}
