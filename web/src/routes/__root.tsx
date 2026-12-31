import type { QueryClient } from "@tanstack/react-query";
import { Outlet, createRootRouteWithContext, useLocation, useParams } from "@tanstack/react-router";
import { AuthGate } from "@/components/account";
import { LoadingFrame, TopBar } from "@/components/layout";
import { DemoBand, DemoWorkspaceBand } from "@/components/demo-band";
import { SupportBanner } from "@/components/support";
import { Tour } from "@/components/tour";
import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { DEMO } from "@/lib/demo";
import { appHref } from "@/lib/paths";
import { maybeSignedIn } from "@/lib/prefetch";

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: Root,
  notFoundComponent: () => (
    <main className="px-8 py-6">
      <h1 className="text-2xl font-semibold">Not found</h1>
      <p className="text-muted-foreground">
        There's no page here. <a href={appHref("/")}>Go home</a>.
      </p>
    </main>
  ),
});

/** Every page: behind the sign-in gate (when sign-in is on), with the top bar except on the sign-in, sign-up, invite, join and setup pages. */
function Root() {
  const { pathname } = useLocation();
  const { ws } = useParams({ strict: false }) as { ws?: string };
  const bare = ["/sign-in", "/sign-up", "/invite", "/join", "/welcome"].includes(pathname) || /^\/w\/[^/]+\/(?:setup|first-review)\/?$/.test(pathname);
  return (
    <TooltipProvider>
      <AuthGate pending={ws && !bare && maybeSignedIn() ? <LoadingFrame ws={ws} /> : undefined}>
        {(auth) => (
          <>
            {DEMO ? (!pathname.endsWith("/first-review") && <DemoBand />) : <DemoWorkspaceBand auth={auth} />}
            <SupportBanner auth={auth} />
            {!bare && <TopBar auth={auth} />}
            <Outlet />
          </>
        )}
      </AuthGate>
      <Toaster position="bottom-center" richColors={false} closeButton />
      <Tour />
    </TooltipProvider>
  );
}
