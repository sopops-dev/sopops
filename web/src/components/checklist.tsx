// A new team's home: one "Get set up" card of what's left, each ticked from what's really there, each linking to where
// it's done. Hidden once everything's done, or when someone hides it.
import { useQuery } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { ArrowRight, Check, X } from "lucide-react";
import { useEffect, useReducer, useState } from "react";
import { BlocksExample } from "./onboarding/blocks-diagram";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { call, q, sdk } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useCallsConnected, useFirstSession } from "@/lib/connected";
import { forgetHeight, lastHeight, useKeepHeight } from "@/lib/last-height";
import { primaryPlatformLabel, usePlatforms } from "@/lib/platforms";
import { checklist, setupHref, setupProgress, STEP_TITLE } from "@/lib/setup";
import { cn } from "@/lib/utils";
import { settingsHref, useWs, wsHref } from "@/lib/workspace";
import { HrefLink } from "./href-link";
import { otelSettingsHref } from "./otel-capture";
import { Button } from "./ui/button";
import { Skeleton } from "./ui/skeleton";

type Item = { key: string; title: string; text: string; href: string; done: boolean; explain?: boolean };

/** The items, ticked from real data; null while any of it is loading. */
function useItems(): Item[] | null {
  const { ws, cfg, releases } = useWs();
  const auth = useAuth().data;
  const plats = usePlatforms();
  const connected = useCallsConnected(ws);
  const session = useFirstSession(ws);
  const ai = useQuery(q.ai(ws));
  const [, seen] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    window.addEventListener(BLOCKS_SEEN, seen);
    return () => window.removeEventListener(BLOCKS_SEEN, seen);
  }, []);
  const manager = auth?.org?.role === "owner" || auth?.org?.role === "admin";
  const members = useQuery({ queryKey: ["org", "members", "first-two"], queryFn: () => call(sdk.listMembers({ query: { limit: 2 } })), enabled: Boolean(auth?.required && auth.org) });
  const link = useQuery({ queryKey: ["org", "join-link"], queryFn: () => call(sdk.getJoinLink()), enabled: Boolean(auth?.required && manager) });
  if (session === undefined || !ai.data) return null;
  const connectTitle =
    plats.primary === "otel"
      ? "Connect calls via OpenTelemetry"
      : plats.primary
        ? `Connect calls from ${primaryPlatformLabel(plats.primary)}`
        : "Connect your calls";
  const connectHref = plats.primary === "otel" ? otelSettingsHref(ws) : `${settingsHref(ws, "platforms")}?from=qa`;
  const items: Item[] = [
    { key: "blocks", title: "Learn how blocks work", text: "How sopops shares instructions across your agents.", href: "#", done: checklist.blocksSeen(ws), explain: true },
    { key: "models", title: "Connect your AI models", text: "sopops uses them to check every call.", href: settingsHref(ws, "checks"), done: ai.data.ready },
    { key: "agents", title: "Import your agents", text: "Bring in the instructions they run today.", href: settingsHref(ws, "import"), done: cfg.agents.length > 0 },
    { key: "publish", title: "Publish your first release", text: "Agents get their instructions from it.", href: wsHref(ws, "changes"), done: releases.length > 0 },
    {
      key: "connect",
      title: connectTitle,
      text: "So each call comes back to be checked.",
      href: connectHref,
      done: connected,
    },
    { key: "session", title: "See your first session", text: "A call or chat, checked against your procedures.", href: wsHref(ws, "sessions"), done: session },
  ];
  if (auth?.required && auth.org)
    items.push({
      key: "team",
      title: "Bring in your team",
      text: "Share a join link from Members.",
      href: `${settingsHref(ws, "members")}?from=qa`,
      done: (members.data?.length ?? 1) > 1 || Boolean(link.data),
    });
  return items;
}

/** Whether a team's home shows the card: it's new (no session yet, or setup started in this browser), not all done, not hidden. */
export function useChecklist(): { show: boolean; items: Item[] | null } {
  const { ws } = useWs();
  const items = useItems();
  if (!items || checklist.hidden(ws)) return { show: false, items };
  const all = items.every((i) => i.done);
  const fresh = !items.find((i) => i.key === "session")?.done || setupProgress.started(ws);
  return { show: !all && fresh, items };
}

// Tells every checklist (home and the rail) that the blocks explainer was ticked: it lives in prefs, not in a query.
const BLOCKS_SEEN = "sopops:blocks-seen";

/** A checklist row: a link, or for "How blocks work" a button that opens its explainer. */
function ItemLink({ item, className, children }: { item: Item; className: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  if (!item.explain)
    return (
      <HrefLink href={item.href} className={className}>
        {children}
      </HrefLink>
    );
  return (
    <>
      <button type="button" className={className} onClick={() => setOpen(true)}>
        {children}
      </button>
      <BlocksExplainer open={open} onOpenChange={setOpen} />
    </>
  );
}

/** How blocks work. Only "Makes sense!" ticks it off; closing it another way leaves it for later. */
function BlocksExplainer({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { ws } = useWs();
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] overflow-y-auto sm:max-w-[min(1400px,calc(100%-4rem))] sm:p-8">
        <DialogHeader>
          <DialogTitle>How sopops builds an agent's instructions</DialogTitle>
          <DialogDescription>
            Most teams run several agents that are alike in some ways and different in others: one for each restaurant, customer or task. sopops splits their
            instructions into blocks. Write a block once and every agent that uses it gets it. Change it once and all of those agents change together. Whatever is
            unique to one agent stays with that agent.
          </DialogDescription>
        </DialogHeader>
        <BlocksExample />
        <DialogFooter>
          <Button
            onClick={() => {
              checklist.seeBlocks(ws);
              window.dispatchEvent(new Event(BLOCKS_SEEN));
              onOpenChange(false);
            }}
          >
            Makes sense!
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function GetSetUp({ items, empty, onHide }: { items: Item[]; empty: boolean; onHide: () => void }) {
  const { ws, href } = useWs();
  const auth = useAuth().data;
  const done = items.filter((i) => i.done).length;
  const resume = setupProgress.get(ws);
  return (
    <div className="py-4">
      <h1 className="mb-1 text-2xl font-semibold">{auth?.org?.name ? `Welcome to ${auth.org.name}` : "Welcome"}</h1>
      <p className="text-muted-foreground mb-5">
        {done} of {items.length} done.
        {resume && (
          <>
            {" "}
            <HrefLink href={setupHref(ws, resume.step, resume.flow)}>Go back to setup: {STEP_TITLE[resume.step].replace(/^./, (c) => c.toLowerCase())}</HrefLink>
          </>
        )}
      </p>
      <section className="bg-card rounded-xl border">
        <div className="flex items-center gap-2 border-b px-4 py-3">
          <h2 className="flex-1 text-base font-semibold">Get set up</h2>
          <Button
            size="sm"
            variant="ghost"
            className="text-muted-foreground"
            onClick={() => {
              checklist.hide(ws);
              onHide();
            }}
          >
            Hide
          </Button>
        </div>
        <ol className="divide-y">
          {items.map((i, n) => (
            <li key={i.key}>
              <ItemLink item={i} className="text-foreground flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-muted hover:no-underline">
                <span
                  className={cn(
                    "flex size-7 shrink-0 items-center justify-center rounded-full border text-sm font-semibold",
                    i.done ? "border-primary bg-primary text-primary-foreground" : "text-muted-foreground",
                  )}
                  aria-label={i.done ? "Done" : `Step ${n + 1}`}
                >
                  {i.done ? <Check className="size-4" /> : n + 1}
                </span>
                <span className="min-w-0 flex-1">
                  <span className={cn("block font-medium", i.done && "text-muted-foreground line-through decoration-1")}>{i.title}</span>
                  {!i.done && <span className="text-muted-foreground block text-sm">{i.text}</span>}
                </span>
                {!i.done && <ArrowRight className="text-muted-foreground size-4 shrink-0" />}
              </ItemLink>
            </li>
          ))}
        </ol>
      </section>
      <p className="text-muted-foreground mt-4 text-sm">
        {empty ? (
          <>
            Or start from nothing: a <HrefLink href={href("agent", "new")}>new agent</HrefLink>, <HrefLink href={href("instruction", "new")}>shared instruction</HrefLink> or{" "}
            <HrefLink href={href("procedure", "new")}>procedure</HrefLink>.
          </>
        ) : (
          <HrefLink href={wsHref(ws, "results")}>Go to Results</HrefLink>
        )}
      </p>
    </div>
  );
}

const railCard = (ws: string) => `rail.${ws}.setup`;

/** The rail card's space until it's known whether it shows, for a browser that showed it last time. */
export function RailSetUpSpace({ ws }: { ws: string }) {
  const { pathname } = useLocation();
  const height = lastHeight(railCard(ws));
  if (!height || pathname === wsHref(ws) || pathname === `${wsHref(ws)}/` || checklist.railClosed(ws)) return null;
  return <Skeleton aria-hidden className="mb-[18px] rounded-lg" style={{ height }} />;
}

/** At the top of the side rail while the home's card would show: how far along, and a way back to it. Closes per team. */
export function RailSetUp() {
  const { ws } = useWs();
  const { pathname } = useLocation();
  const [, closed] = useState(0);
  const { show, items } = useChecklist();
  const home = pathname === wsHref(ws) || pathname === `${wsHref(ws)}/`;
  const failed = useQuery(q.ai(ws)).isError; // then the items never come
  const card = useKeepHeight<HTMLDivElement>(railCard(ws));
  useEffect(() => {
    if (items && !show) forgetHeight(railCard(ws));
  }, [ws, items, show]);
  if (!items) return failed ? null : <RailSetUpSpace ws={ws} />;
  if (!show || home || checklist.railClosed(ws)) return null;
  const done = items.filter((i) => i.done).length;
  return (
    <div ref={card} className="bg-brand-soft hover:bg-brand-soft/80 relative mb-[18px] rounded-lg">
      <HrefLink href={wsHref(ws)} className="text-foreground block px-2 py-2 pr-8 hover:no-underline">
        <span className="block text-sm font-medium">Finish setting up</span>
        <span className="text-muted-foreground block text-sm tabular-nums">
          {done} of {items.length} done
        </span>
        <span className="bg-background mt-2 block h-1 overflow-hidden rounded-full" aria-hidden>
          <span className="bg-primary block h-full rounded-full" style={{ width: `${(done / items.length) * 100}%` }} />
        </span>
      </HrefLink>
      <Button
        size="icon-xs"
        variant="ghost"
        className="text-muted-foreground absolute top-1 right-1"
        aria-label="Close"
        title="Close. Your team's home still shows the steps."
        onClick={() => {
          checklist.closeRail(ws);
          closed((n) => n + 1);
        }}
      >
        <X />
      </Button>
    </div>
  );
}
