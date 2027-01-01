import { useQuery } from "@tanstack/react-query";
import { Outlet, createFileRoute, useLocation } from "@tanstack/react-router";
import { Suspense, lazy, useEffect, useMemo } from "react";
import { ErrorBanner } from "@/components/bits";
import { LoadingPage, Rail } from "@/components/layout";
import { Notices } from "@/components/notices";
import { SetupBar } from "@/components/setup-bar";
import { q } from "@/lib/api";
import { rememberPage } from "@/lib/last-page";
import { prefetchWorkspace } from "@/lib/prefetch";
import { prefs } from "@/lib/prefs";
import { railCols, useRailCollapsed } from "@/lib/rail";
import { cn } from "@/lib/utils";
import { WsContext, makeWs } from "@/lib/workspace";
import { SkeletonRows } from "@/components/ui/skeleton";

const ConvertView = lazy(() => import("@/components/views").then((m) => ({ default: m.ConvertView })));

export const Route = createFileRoute("/w/$ws")({
  loader: ({ context, params }) => prefetchWorkspace(context.queryClient, params.ws),
  component: WorkspaceLayout,
});

/** Loads the workspace (config, unpublished changes, releases) for every page under it. */
function WorkspaceLayout() {
  const { ws } = Route.useParams();
  const { pathname, searchStr } = useLocation();
  const config = useQuery(q.config(ws));
  const draft = useQuery(q.draft(ws));
  const releases = useQuery(q.releases(ws));
  const collapsed = useRailCollapsed();
  useEffect(() => prefs.set("ws", ws), [ws]);
  useEffect(() => rememberPage(ws, pathname, searchStr), [ws, pathname, searchStr]);
  const value = useMemo(
    () => (config.data && draft.data && releases.data ? makeWs(ws, config.data.cfg, draft.data, releases.data, config.data.legacy) : null),
    [ws, config.data, draft.data, releases.data],
  );
  const error = config.error ?? draft.error ?? releases.error;
  if (error && !value)
    return (
      <main className="px-8 py-6">
        <ErrorBanner error={error} />
      </main>
    );
  if (!value)
    return /^\/w\/[^/]+\/(?:setup|first-review|connect|settings)(\/|$)/.test(pathname) ? <main className="px-8 py-6"><SkeletonRows /></main> : <LoadingPage ws={ws} />;
  // A workspace stored in an older sop format can only be converted (or its releases looked at).
  const convert = value.legacy && !pathname.includes("/releases");
  // Setup, first-review and 1-screen connect are full-bleed pages without the workspace rail.
  if (!convert && /^\/w\/[^/]+\/(?:setup|first-review|connect)\/?$/.test(pathname))
    return (
      <WsContext.Provider value={value}>
        <Outlet />
      </WsContext.Provider>
    );
  // Settings brings its own side menu; the notices sit above it as they do above the rail
  if (!convert && /^\/w\/[^/]+\/settings(\/|$)/.test(pathname))
    return (
      <WsContext.Provider value={value}>
        <Notices ws={ws} />
        <Outlet />
      </WsContext.Provider>
    );
  return (
    <WsContext.Provider value={value}>
      <Notices ws={ws} />
      <div className={cn("grid min-h-[calc(100vh-57px-var(--band-h))] grid-cols-1", railCols(collapsed))}>
        <Rail />
        <main className="min-w-0 px-4 pt-5 pb-10 md:px-8 md:pt-6">
          {value.uiMode === "classic" && <SetupBar ws={ws} />}
          {convert ? <Suspense fallback={<SkeletonRows />}><ConvertView /></Suspense> : <Outlet />}
        </main>
      </div>
    </WsContext.Provider>
  );
}
