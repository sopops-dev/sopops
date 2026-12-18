import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, Eye, Plus } from "lucide-react";
import { useWs, wsHref } from "@/lib/workspace";
import { when } from "@/lib/kinds";
import { watches, type Watch } from "@/lib/watches";
import { ErrorBanner, Note, PageTitle, Sub } from "./bits";
import { HrefLink, useGo } from "./href-link";
import { Page } from "./item-shell";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Textarea } from "./ui/textarea";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "./ui/dialog";

const watchHref = (ws: string, id?: string) =>
  wsHref(ws, "patterns") +
  "?view=watches" +
  (id ? "&watch=" + encodeURIComponent(id) : "");
const keys = (ws: string) => ["ws", ws, "pattern-watches"];

export function PatternNav({ watching = false }: { watching?: boolean }) {
  const { ws } = useWs();
  const item = (active: boolean) =>
    "px-3 py-2 text-sm font-medium " +
    (active
      ? "text-foreground border-b-2 border-primary"
      : "text-muted-foreground");
  return (
    <nav aria-label="Patterns" className="mb-5 flex border-b">
      <HrefLink
        href={wsHref(ws, "patterns")}
        aria-current={!watching ? "page" : undefined}
        className={item(!watching)}
      >
        Discovered
      </HrefLink>
      <HrefLink
        href={watchHref(ws)}
        aria-current={watching ? "page" : undefined}
        className={item(watching)}
      >
        Watches
      </HrefLink>
    </nav>
  );
}

export function CreateWatch() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <Plus />
        Create watch
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        {open && <WatchForm close={() => setOpen(false)} />}
      </Dialog>
    </>
  );
}

function WatchForm({ close }: { close: () => void }) {
  const { ws, cfg } = useWs();
  const go = useGo();
  const qc = useQueryClient();
  const [description, describe] = useState("");
  const [customTitle, rename] = useState<string | null>(null);
  const [agent, setAgent] = useState("");
  const [procedure, setProcedure] = useState("");
  const [requestedDescription, requestSuggestion] = useState("");
  const suggestion = useQuery({
    queryKey: ["watch-title", ws, requestedDescription],
    queryFn: () => watches.suggestTitle(ws, requestedDescription),
    enabled:
      Boolean(requestedDescription) &&
      requestedDescription === description.trim() &&
      customTitle === null,
    staleTime: Infinity,
    retry: false,
  });
  const fallbackTitle = description
    .trim()
    .split(/[.!?\n]/)[0]
    .split(/\s+/)
    .slice(0, 8)
    .join(" ")
    .slice(0, 100);
  const suggestedTitle =
    requestedDescription === description.trim()
      ? suggestion.data?.title
      : undefined;
  const title = customTitle ?? suggestedTitle ?? fallbackTitle;
  const create = useMutation({
    mutationFn: () =>
      watches.create(ws, {
        title: title.trim(),
        description: description.trim(),
        agent_id: agent || null,
        procedure_id: procedure || null,
      }),
    onSuccess: async (watch) => {
      await qc.invalidateQueries({ queryKey: keys(ws) });
      close();
      await go(watchHref(ws, watch.id));
    },
  });
  const field = "grid gap-1.5 text-sm font-medium";
  const select =
    "bg-background h-9 min-w-0 w-full rounded-md border px-2 font-normal";
  return (
    <DialogContent>
      <DialogHeader>
        <DialogTitle>Create watch</DialogTitle>
        <DialogDescription>
          Check the past 14 days of calls and keep watching new calls.
        </DialogDescription>
      </DialogHeader>
      <form
        className="grid gap-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (title.trim() && description.trim()) create.mutate();
        }}
      >
        <label className={field}>
          What should we look for?
          <Textarea
            autoFocus
            required
            maxLength={2000}
            value={description}
            onChange={(e) => describe(e.target.value)}
            onBlur={() => {
              if (customTitle === null) requestSuggestion(description.trim());
            }}
            placeholder="The caller corrects a quantity, but the order keeps the original number."
          />
        </label>
        <label className={field}>
          Watch name
          <Input
            required
            maxLength={160}
            value={title}
            onChange={(e) => rename(e.target.value)}
          />
        </label>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className={field}>
            Agent
            <select
              className={select}
              value={agent}
              onChange={(e) => setAgent(e.target.value)}
            >
              <option value="">All agents</option>
              {cfg.agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.id}
                </option>
              ))}
            </select>
          </label>
          <label className={field}>
            Procedure
            <select
              className={select}
              value={procedure}
              onChange={(e) => setProcedure(e.target.value)}
            >
              <option value="">All procedures</option>
              {cfg.procedures.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name || p.id}
                </option>
              ))}
            </select>
          </label>
        </div>
        {create.error && <ErrorBanner error={create.error} />}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button
            disabled={!title.trim() || !description.trim() || create.isPending}
          >
            {create.isPending ? "Creating…" : "Create watch"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

function Scope({ watch }: { watch: Watch }) {
  const { cfg } = useWs();
  return (
    <>
      {watch.agent_id || "All agents"} ·{" "}
      {cfg.procedures.find((p) => p.id === watch.procedure_id)?.name ||
        watch.procedure_id ||
        "All procedures"}
    </>
  );
}

export function WatchesView({ id }: { id?: string }) {
  const { ws } = useWs();
  const list = useQuery({
    queryKey: keys(ws),
    queryFn: () => watches.list(ws),
    enabled: !id,
    refetchInterval: 30000,
  });
  return (
    <Page wide>
      <PageTitle
        aside={
          <div className="ml-auto">
            <CreateWatch />
          </div>
        }
      >
        Patterns
      </PageTitle>
      <PatternNav watching />
      {id ? (
        <WatchEvidence key={id} id={id} />
      ) : (
        <>
          <h2 className="t-lead">Pattern watches</h2>
          <Sub>
            {list.data?.items.length
              ? `Matches and calls checked in the last ${list.data.items[0].window_days} days.`
              : "Track behaviors your team wants to measure across calls."}
          </Sub>
          {list.isPending && <Note>Loading watches…</Note>}
          {list.error && (
            <ErrorBanner error={list.error} lead="Couldn’t load watches." />
          )}
          {list.data?.items.length === 0 && (
            <div className="rounded-lg border border-dashed p-8 text-center">
              <Eye className="text-muted-foreground mx-auto mb-2 size-5" />
              <h3 className="font-medium">No watches yet</h3>
              <p className="text-muted-foreground mt-1 text-sm">
                Create a watch to track your first behavior.
              </p>
            </div>
          )}
          {Boolean(list.data?.items.length) && (
            <div className="overflow-auto rounded-lg border">
              <table className="w-full text-left text-sm">
                <thead className="bg-muted/50 text-muted-foreground">
                  <tr>
                    {["Watch", "Status", "Matches", "Calls checked"].map(
                      (h) => (
                        <th
                          key={h}
                          className="whitespace-nowrap px-4 py-3 font-medium"
                        >
                          {h}
                        </th>
                      ),
                    )}
                  </tr>
                </thead>
                <tbody>
                  {list.data?.items.map((w) => (
                    <tr key={w.id} className="border-t">
                      <td className="min-w-52 px-4 py-4">
                        <HrefLink
                          className="font-medium"
                          href={watchHref(ws, w.id)}
                        >
                          {w.title}
                        </HrefLink>
                        <div className="text-muted-foreground mt-1 text-xs">
                          <Scope watch={w} />
                        </div>
                      </td>
                      <td className="px-4">
                        <span
                          className={
                            w.active ? "text-ok" : "text-muted-foreground"
                          }
                        >
                          <span
                            aria-hidden="true"
                            className="mr-1.5 inline-block size-1.5 rounded-full bg-current"
                          />
                          {w.active ? "Active" : "Paused"}
                        </span>
                      </td>
                      <td className="px-4 tabular-nums">{w.match_count}</td>
                      <td className="px-4 tabular-nums">{w.checked_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Page>
  );
}

function WatchEvidence({ id }: { id: string }) {
  const { ws } = useWs();
  const qc = useQueryClient();
  const [offset, setOffset] = useState(0);
  const detail = useQuery({
    queryKey: [...keys(ws), id, offset],
    queryFn: () => watches.get(ws, id, offset),
    refetchInterval: 30000,
  });
  const active = useMutation({
    mutationFn: (value: boolean) => watches.setActive(ws, id, value),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys(ws) }),
  });
  const w = detail.data;
  const matchingPatterns = w?.matching_patterns ?? [];
  const patterns = matchingPatterns.length
    ? matchingPatterns
    : (w?.related_patterns ?? []);
  return (
    <>
      <HrefLink
        href={watchHref(ws)}
        className="mb-4 inline-flex items-center gap-1 text-sm"
      >
        <ArrowLeft className="size-3" />
        All watches
      </HrefLink>
      {detail.error && (
        <ErrorBanner error={detail.error} lead="Couldn’t load watch." />
      )}
      {detail.isPending && <Note>Loading watch…</Note>}
      {w && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="t-lead">{w.title}</h2>
            <Button
              size="sm"
              variant="outline"
              disabled={active.isPending}
              onClick={() => active.mutate(!w.active)}
            >
              {w.active ? "Pause watch" : "Resume watch"}
            </Button>
          </div>
          {active.error && <ErrorBanner error={active.error} />}
          <Sub>{w.description}</Sub>
          <Note>
            <Scope watch={w} /> · {w.active ? "Active" : "Paused"}
          </Note>
          <div className="bg-muted/40 my-5 rounded-lg border px-5 py-4">
            <span className="text-2xl font-semibold tabular-nums">
              {w.match_count.toLocaleString()}
            </span>{" "}
            matches in {w.checked_count.toLocaleString()} calls checked
            <div className="text-muted-foreground mt-1 text-xs">
              Last {w.window_days} days
            </div>
          </div>
          <h3 className="mb-2 font-medium">Matching calls</h3>
          {w.matches.length === 0 && (
            <Note>
              {w.checked_count
                ? "No matching calls in this period."
                : "Waiting for the first call check."}
            </Note>
          )}
          <ul className="divide-y">
            {w.matches.map((m) => (
              <li className="py-3" key={m.session_id}>
                <HrefLink
                  className="inline-flex items-center gap-1 text-sm font-medium"
                  href={
                    wsHref(ws, "sessions", m.session_id) +
                    (m.turn_index != null ? "?turn=" + m.turn_index : "")
                  }
                >
                  {m.agent_id || "Call"} · {when(m.started_at)}
                  <ChevronRight className="size-3" />
                </HrefLink>
                {m.evidence.map((e, i) => (
                  <blockquote
                    key={i}
                    className="text-muted-foreground mt-2 border-l-2 pl-3 text-sm"
                  >
                    <HrefLink
                      href={
                        wsHref(ws, "sessions", m.session_id) + "?turn=" + e.turn
                      }
                      className="text-foreground"
                    >
                      {e.quote}
                    </HrefLink>
                  </blockquote>
                ))}
              </li>
            ))}
          </ul>
          {(offset > 0 || offset + w.matches.length < w.match_count) && (
            <div className="mt-3 flex items-center gap-2">
              <Button
                variant="outline"
                disabled={!offset}
                onClick={() => setOffset(offset - 50)}
              >
                Previous
              </Button>
              <Note>
                {offset + 1}–{offset + w.matches.length} of {w.match_count}
              </Note>
              <Button
                variant="outline"
                disabled={offset + w.matches.length >= w.match_count}
                onClick={() => setOffset(offset + 50)}
              >
                Next
              </Button>
            </div>
          )}
          {Boolean(patterns.length) && (
            <>
              <h3 className="mt-5 font-medium">
                {matchingPatterns.length
                  ? "Matching discovered patterns"
                  : "Patterns on matching calls"}
              </h3>
              <ul>
                {patterns.map((p) => (
                  <li key={p.id}>
                    <HrefLink href={wsHref(ws, "patterns", p.id)}>
                      {p.title}
                    </HrefLink>
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </>
  );
}
