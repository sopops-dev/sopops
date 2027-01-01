import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { ArrowRight, Plug } from "lucide-react";
import { Panel, Tag } from "@/components/bits";
import { Page } from "@/components/item-shell";
import { SectionHead } from "@/components/settings";
import { HrefLink, useGo } from "@/components/href-link";
import { Button } from "@/components/ui/button";
import { call, sdk } from "@/lib/api";
import { useSessionStream } from "@/lib/live";
import { useNeedsReview } from "@/lib/needs-review";
import { useWs, wsHref } from "@/lib/workspace";

export const Route = createFileRoute("/w/$ws/inbox")({ component: InboxPage });

function InboxPage() {
  const { ws, cfg, promptSource } = useWs();
  const go = useGo();
  const needsReview = useNeedsReview(ws);
  useSessionStream(ws);

  const sessions = useQuery({
    queryKey: ["ws", ws, "sessions", "inbox-summary"],
    queryFn: () => call(sdk.listSessions({ path: { workspace: ws }, query: { limit: 5 } })),
  });
  const count = sessions.data?.items.length ?? 0;

  return (
    <Page wide>
      <SectionHead
        title="Inbox"
        aside={
          <div className="flex items-center gap-2">
            {promptSource && <Tag>{promptSource.replace(/_/g, " ")}</Tag>}
            <Button size="sm" variant="outline" onClick={() => go(wsHref(ws, "connect"))}>
              <Plug className="mr-1.5 size-3.5" /> Connect agent
            </Button>
          </div>
        }
      >
        Top issues found across your sessions.
      </SectionHead>

      <div className="grid gap-4 sm:grid-cols-3">
        <Panel title="Recent sessions">
          <div className="text-2xl font-semibold tabular-nums">{count}{sessions.data?.next_cursor ? "+" : ""}</div>
          <p className="text-muted-foreground mt-1 text-xs">
            <HrefLink href={wsHref(ws, "sessions")}>View Sessions →</HrefLink>
          </p>
        </Panel>
        <Panel title="Needs review">
          <div className="text-2xl font-semibold tabular-nums">{needsReview ?? 0}</div>
          <p className="text-muted-foreground mt-1 text-xs">
            <HrefLink href={wsHref(ws, "patterns")}>View Patterns →</HrefLink>
          </p>
        </Panel>
        <Panel title="Agents tracked">
          <div className="text-2xl font-semibold tabular-nums">{cfg.agents.length}</div>
          <p className="text-muted-foreground mt-1 text-xs">
            {cfg.agents.length ? "Checked automatically as sessions arrive." : "Connect an agent to start checking."}
          </p>
        </Panel>
      </div>

      {count === 0 ? (
        <Panel className="mt-4" title="Waiting for your first session">
          <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
            <p className="text-muted-foreground">
              Once sessions arrive from OpenTelemetry or your connected platform, your top issues appear right here.
            </p>
            <Button size="sm" onClick={() => go(wsHref(ws, "connect"))}>
              Open Connect <ArrowRight className="ml-1 size-3.5" />
            </Button>
          </div>
        </Panel>
      ) : (
        <Panel className="mt-4" title="Review queue">
          <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
            <p className="text-muted-foreground">
              {needsReview ? `${needsReview} pattern${needsReview === 1 ? "" : "s"} waiting for review.` : "No open issues waiting right now."}
            </p>
            <Button size="sm" onClick={() => go(wsHref(ws, "patterns"))}>
              Open Patterns <ArrowRight className="ml-1 size-3.5" />
            </Button>
          </div>
        </Panel>
      )}
    </Page>
  );
}
