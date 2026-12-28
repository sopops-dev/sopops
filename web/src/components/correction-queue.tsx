import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { CorrectionCard } from "@/client/types.gen";
import { call, sdk } from "@/lib/api";
import { plural, when } from "@/lib/kinds";
import { useWs, wsHref } from "@/lib/workspace";
import { SkeletonRows } from "./ui/skeleton";
import { ErrorBanner, PageTitle, Sub } from "./bits";
import { HrefLink } from "./href-link";
import { CreateWatch, PatternNav } from "./pattern-watches";
import { Page } from "./item-shell";
import { Button } from "./ui/button";

export const cardQuery = (ws: string) => ({
  queryKey: ["ws", ws, "review-cards"],
  queryFn: () => call(sdk.listReviewCards({ path: { workspace: ws } })),
  staleTime: 60_000,
});

const tabs = ["Needs review", "Low volume", "Addressed", "Quiet"] as const;
type Tab = typeof tabs[number];
export const needsReview = (c: CorrectionCard) => c.state === "review" || c.state === "reopened";
function tabOf(c: CorrectionCard): Tab {
  if (needsReview(c)) return "Needs review";
  if (c.state === "addressed") return "Addressed";
  return c.state === "quiet" ? "Quiet" : "Low volume";
}

function Card({ card, ws }: { card: CorrectionCard; ws: string }) {
  const qc = useQueryClient();
  const [note, setNote] = useState("");
  const save = useMutation({
    mutationFn: (id: string) => call(sdk.recordCardFix({ path: { workspace: ws, card_id: card.id },
      body: { id, pattern_ids: card.patterns.map(p => p.id), previous_fix: card.fixes[0]?.id ?? null, note: note.trim() } })),
    onSuccess: () => { setNote(""); return qc.invalidateQueries({ queryKey: cardQuery(ws).queryKey }); },
  });
  return <details className="bg-card rounded-lg border p-4" id={card.id} open={window.location.hash === "#" + card.id || undefined}>
    <summary className="cursor-pointer font-medium">
      {card.correction} <span className="text-muted-foreground ml-2 text-sm font-normal">{plural(card.sessions, "affected call", "affected calls")}</span>
    </summary>
    <div className="mt-3 space-y-3 text-sm">
      <p>{card.conditions}</p>
      {card.last_seen && <p className="text-muted-foreground">Last seen {when(card.last_seen)}{card.state === "reopened" && ", recurred after the recorded fix"}</p>}
      <ul className="space-y-2">{card.patterns.map(p => <li key={p.id}>
        <HrefLink href={wsHref(ws, "patterns", p.id)}>{p.name}</HrefLink>
        <span className="text-muted-foreground block">{p.procedure}, {p.rule}{p.status === "retired" && ", retired"}</span>
        {p.suggestions.map(s => <HrefLink className="mr-2" key={s.id} href={wsHref(ws, "suggestions", s.id)}>Fix, {s.status}</HrefLink>)}
      </li>)}</ul>
      {card.fixes.map(f => <p key={f.id}><strong>{when(f.at)}{f.reviewer && ", " + f.reviewer}</strong><br/>{f.note}<span className="text-muted-foreground block">Recorded for {f.sources.map(s => s.procedure + " / " + s.rule).join(", ")}</span></p>)}
      {card.state !== "addressed" && card.patterns.length > 0 && <form onSubmit={e => { e.preventDefault(); save.mutate(crypto.randomUUID()); }}>
        <label className="block">What did you change?
          <textarea className="mt-1 block w-full rounded-md border p-2" value={note} maxLength={4000} onChange={e => setNote(e.target.value)} />
        </label>
        <Button className="mt-2" disabled={!note.trim() || save.isPending}>Record fix</Button>
      </form>}
      {save.error && <ErrorBanner error={save.error}/>}
    </div>
  </details>;
}

export function CorrectionQueueView({ hostedWatches = false }: { hostedWatches?: boolean }) {
  const { ws } = useWs();
  const qc = useQueryClient();
  const res = useQuery({ ...cardQuery(ws), refetchInterval: q => q.state.data?.pending ? 15_000 : false });
  const [tab, setTab] = useState<Tab>("Needs review");
  const [search, setSearch] = useState("");
  const group = useMutation({
    mutationFn: () => call(sdk.groupReviewCards({ path: { workspace: ws } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: cardQuery(ws).queryKey }),
  });
  const cards = res.data?.items ?? [];
  const needle = search.trim().toLowerCase();
  const matches = cards.filter(c => tabOf(c) === tab && [c.correction, c.conditions, ...c.patterns.flatMap(p => [p.procedure, p.name])].some(s => s.toLowerCase().includes(needle)));
  return <Page wide>
    <PageTitle aside={hostedWatches ? <div className="ml-auto"><CreateWatch/></div> : <HrefLink href={wsHref(ws, "patterns")}>Back to Patterns</HrefLink>}>Grouped queue</PageTitle>
    {hostedWatches && <PatternNav/>}
    <Sub>Review recurring corrections across rules and flows. Each call counts once per correction.</Sub>
    <div className="my-4 flex flex-wrap gap-2">
      {tabs.map(t => <Button key={t} aria-pressed={t === tab} variant={t === tab ? "secondary" : "outline"} onClick={() => setTab(t)}>{t} ({cards.filter(c => tabOf(c) === t).length})</Button>)}
    </div>
    <input className="mb-3 w-full rounded-md border px-3 py-2" aria-label="Find a correction or flow" placeholder="Find a correction or flow" value={search} onChange={e => setSearch(e.target.value)}/>
    {tab === "Low volume" && <Sub>Corrections with evidence from fewer than five distinct calls.</Sub>}
    {tab === "Quiet" && <Sub>At least ten measurable calls in each affected flow since the last occurrence.</Sub>}
    {Boolean(res.data?.pending) && <div className="mb-3 flex items-center gap-2 text-sm">{plural(res.data!.pending, "source pattern", "source patterns")} awaiting grouping.
      <Button variant="outline" size="sm" disabled={group.isPending} onClick={() => group.mutate()}>{group.isPending ? "Grouping" : "Group now"}</Button></div>}
    {group.isSuccess && Boolean(res.data?.pending) && <Sub>Grouping requested. New corrections appear here as each batch finishes.</Sub>}
    {group.error && <ErrorBanner error={group.error}/>}
    {res.isPending && <SkeletonRows />}
    {res.error && <ErrorBanner error={res.error}/>}
    {res.isSuccess && !matches.length && <p className="text-muted-foreground">No corrections in this view.</p>}
    <div className="space-y-2">{matches.map(c => <Card key={c.id} ws={ws} card={c}/>)}</div>
  </Page>;
}
