import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { call, sdk, ApiError } from "@/lib/api";
import type { SopBehavior, SopReviewRow } from "@/client/types.gen";
import { DEMO } from "@/lib/demo";
import { plural, when } from "@/lib/kinds";
import { type Verdict, VERDICT } from "@/lib/review";
import { useWs, wsHref } from "@/lib/workspace";
import { HrefLink } from "./href-link";
import { Note, Tag } from "./bits";
import { VerdictPicker, typing } from "./review";
import { Button } from "./ui/button";

export function useSopSummary(ws: string) {
  return useQuery({
    queryKey: ["ws", ws, "sop-review", "summary"],
    enabled: !DEMO,
    queryFn: () => call(sdk.sopReviewSummary({ path: { workspace: ws } })),
    staleTime: 30_000,
    retry: false,
    refetchInterval: (q) => (q.state.data?.pending ? 30_000 : false),
  });
}

const statusNames: Record<string, string> = {
  needs_review: "Needs review",
  regressed: "Back after a fix",
  quiet: "Quiet",
  low_volume: "Low volume",
  open: "Open",
  fixing: "Fixing",
  fixed: "Fixed",
  closed: "Reviewed",
};

let latestUndo: (() => void) | undefined;

function Behavior({
  ws,
  procedure,
  item,
  expanded,
  toggle,
}: {
  ws: string;
  procedure: string;
  item: SopBehavior;
  expanded: boolean;
  toggle: () => void;
}) {
  const qc = useQueryClient();
  const keys = useRef<((key: string) => boolean) | null>(null),
    note = useRef<HTMLTextAreaElement | null>(null);
  const [waiting, setWaiting] = useState(false);
  const undoRef = useRef<(() => void) | undefined>(undefined);
  useEffect(() => {
    if (!expanded || waiting) return;
    const keydown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || typing(e.target)) return;
      if (e.key === "n") note.current?.focus();
      else if (!keys.current?.(e.key)) return;
      e.preventDefault();
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [expanded, waiting]);
  function decide(verdict: Verdict, text: string) {
    if (waiting) return;
    setWaiting(true);
    const body = {
      request_id: crypto.randomUUID(),
      versions: Object.fromEntries(item.sources.map((s) => [s.id, s.version])),
      scope_version: item.scope_version,
      verdict,
      note: text || null,
    };
    let started = false;
    const refresh = () => qc.invalidateQueries({ queryKey: ["ws", ws] });
    const send = async () => {
      if (started) return;
      started = true;
      if (latestUndo === undoRef.current) latestUndo = undefined;
      undoRef.current = undefined;
      window.removeEventListener("pagehide", send);
      try {
        await call(sdk.saveSopVerdict({ path: { workspace: ws, procedure, card: item.id }, body, keepalive: true }));
        await refresh();
        toast.success(VERDICT[verdict].label + " · " + plural(item.sources.length, "source pattern", "source patterns"));
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          await refresh();
          toast.error("This group changed. Review its updated sources before deciding.");
        } else
          toast.error("Couldn’t confirm the verdict.", {
            action: {
              label: "Retry",
              onClick: () => {
                started = false;
                void send();
              },
            },
          });
      } finally {
        setWaiting(false);
      }
    };
    const timer = window.setTimeout(() => void send(), 6000);
    window.addEventListener("pagehide", send);
    const undo = () => {
      if (started) return;
      window.clearTimeout(timer);
      window.removeEventListener("pagehide", send);
      if (latestUndo === undo) latestUndo = undefined;
      undoRef.current = undefined;
      setWaiting(false);
    };
    undoRef.current = undo;
    latestUndo = undo;
    toast(VERDICT[verdict].label, { duration: 6000, description: "Applies to this SOP only.", action: { label: "Undo", onClick: undo } });
  }
  return (
    <div className="border-t">
      <button
        type="button"
        data-sop-nav
        aria-expanded={expanded}
        onClick={toggle}
        className="flex w-full items-center gap-3 py-3 text-left text-sm"
      >
        <span
          className={
            "size-2 shrink-0 rounded-full " +
            (item.state === "regressed" ? "bg-err" : item.state === "needs_review" ? "bg-warn" : "bg-muted-foreground")
          }
        />
        <span className="min-w-0 flex-1 font-medium">{item.name}</span>
        <Note>{plural(item.calls, "call", "calls")}</Note>
        <ChevronRight className={"size-4 shrink-0 " + (expanded ? "rotate-90" : "")} />
      </button>
      {expanded && (
        <div className="grid gap-3 pb-4 text-sm">
          <div>
            <Tag>{statusNames[item.state] ?? item.state}</Tag>
          </div>
          {item.description && <p>{item.description}</p>}
          {item.rule_text && (
            <div>
              <Note>SOP says</Note>
              <p className="border-k-procedure/50 border-l-2 pl-2">{item.rule_text}</p>
            </div>
          )}
          <details>
            <summary className="cursor-pointer font-medium">Source patterns ({item.sources.length})</summary>
            <ul className="mt-2 grid gap-1">
              {item.sources.map((s) => (
                <li key={s.id}>
                  <HrefLink href={wsHref(ws, "patterns", s.id)}>{s.name}</HrefLink>
                </li>
              ))}
            </ul>
          </details>
          {item.example && <HrefLink href={wsHref(ws, "sessions", item.example)}>Inspect example call</HrefLink>}
          <div className="grid gap-2 border-t pt-3">
            <Note>Applies to {plural(item.sources.length, "source pattern", "source patterns")} in this SOP.</Note>
            {waiting ? (
              <div role="status">
                Verdict pending{" "}
                {undoRef.current && (
                  <Button size="xs" variant="ghost" onClick={() => undoRef.current?.()}>
                    Undo
                  </Button>
                )}
              </div>
            ) : (
              <VerdictPicker onPick={decide} noteRef={note} keysRef={keys} />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function SopReviewList({ items, pending }: { items: SopReviewRow[]; pending: number }) {
  const { ws } = useWs();
  const [opened, setOpened] = useState<string | null>(null),
    [active, setActive] = useState("");
  const open = opened ?? items[0]?.procedure;
  const container = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const move = (e: KeyboardEvent) => {
      if (e.metaKey || e.altKey || e.ctrlKey || typing(e.target)) return;
      if (e.key === "u" && latestUndo) {
        latestUndo();
        e.preventDefault();
        return;
      }
      if (!["j", "k", "ArrowDown", "ArrowUp"].includes(e.key)) return;
      const nodes = Array.from(container.current?.querySelectorAll<HTMLButtonElement>("[data-sop-nav]") ?? []);
      if (!nodes.length) return;
      const i = nodes.indexOf(document.activeElement as HTMLButtonElement);
      nodes[Math.min(nodes.length - 1, Math.max(0, i + (e.key === "j" || e.key === "ArrowDown" ? 1 : -1)))].focus();
      e.preventDefault();
    };
    window.addEventListener("keydown", move);
    return () => window.removeEventListener("keydown", move);
  }, []);
  return (
    <div ref={container} className="grid gap-3">
      {pending > 0 && (
        <p className="text-muted-foreground text-sm">
          Grouping in progress · {plural(pending, "source pattern", "source patterns")} pending.{" "}
          <HrefLink href={wsHref(ws, "patterns") + "?view=individual"}>View individual patterns</HrefLink>
        </p>
      )}
      {!pending && !items.length && (
        <p className="bg-card text-muted-foreground rounded-lg border p-6 text-center">No SOPs in this view.</p>
      )}
      {items.map((r) => (
        <article key={r.procedure} className={"bg-card rounded-lg border " + (r.procedure === open ? "border-foreground" : "")}>
          <Button
            data-sop-nav
            variant="ghost"
            aria-expanded={r.procedure === open}
            onClick={() => {
              setOpened(open === r.procedure ? "" : r.procedure);
              setActive("");
            }}
            className="h-auto w-full justify-start gap-3 whitespace-normal px-4 py-3 text-left"
          >
            <ChevronRight className={open === r.procedure ? "rotate-90" : ""} />
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-semibold normal-case">{r.name}</span>
              <span className="text-muted-foreground block text-xs font-normal normal-case">
                {plural(r.behaviors.length, "flagged behavior", "flagged behaviors")}
                {r.last_seen && " · Last seen " + when(r.last_seen)}
              </span>
            </span>
            <span className="text-xs tabular-nums">{plural(r.calls, "call", "calls")}</span>
          </Button>
          {open === r.procedure && (
            <div className="px-4 pb-2">
              {r.behaviors.map((i) => (
                <Behavior
                  key={i.id}
                  ws={ws}
                  procedure={r.procedure}
                  item={i}
                  expanded={active === i.id}
                  toggle={() => setActive(active === i.id ? "" : i.id)}
                />
              ))}
            </div>
          )}
        </article>
      ))}
    </div>
  );
}
