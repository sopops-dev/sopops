import { Navigate, createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { client } from "@/client/client.gen";
import { call } from "@/lib/api";
import { GetSetUp, useChecklist } from "@/components/checklist";
import { HomeView } from "@/components/home";
import { EmptyWorkspace } from "@/components/views";
import { useAuth } from "@/lib/auth";
import { useWs } from "@/lib/workspace";
import { SkeletonRows } from "@/components/ui/skeleton";

export const Route = createFileRoute("/w/$ws/")({ component: WorkspaceHome });

/**
 * A team's home. A new one first asks which platforms the team uses (if nobody has said), then shows "Get set up"
 * until that's done or hidden. After that it shows what needs you, or says how to start when there's nothing yet.
 */
function WorkspaceHome() {
  const { ws, cfg, uiMode, promptSource } = useWs();
  const auth = useAuth().data;
  const { show, items } = useChecklist();
  const [, hidden] = useState(0);
  const empty = !cfg.agents.length && !cfg.instructions.length && !cfg.procedures.length;
  const connected = !empty || promptSource !== null;
  const admin = !!auth?.required && auth.org?.workspace === ws && (auth.org.role === "owner" || auth.org.role === "admin");

  if (uiMode === "qa" || uiMode === "studio") {
    if (!connected) return <Navigate to="/w/$ws/connect" params={{ ws }} replace />;
    return <Navigate to="/w/$ws/inbox" params={{ ws }} replace />;
  }

  // Classic mode: preserve the existing home & onboarding sequence verbatim.
  const review = useQuery({
    queryKey: ["ws", ws, "guided"],
    enabled: empty && admin,
    queryFn: () => call<{ first_review_done: boolean }>(client.get({ url: `/v1/workspaces/${encodeURIComponent(ws)}/guided` }) as never),
  });
  if (empty && admin && !review.data && !review.error) return <SkeletonRows className="py-6" />;
  if (empty && admin && review.data && !review.data.first_review_done) return <Navigate to="/w/$ws/first-review" params={{ ws }} replace />;
  if (empty && auth?.platforms && auth.platforms.selected === null) return <Navigate to="/w/$ws/setup" params={{ ws }} search={{ step: "platforms", flow: "solo" }} replace />;
  if (!items) return <SkeletonRows className="py-6" />;
  if (show) return <GetSetUp items={items} empty={empty} onHide={() => hidden((n) => n + 1)} />;
  if (empty) return <EmptyWorkspace />;
  return <HomeView />;
}
