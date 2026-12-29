// The publish dialog's contents, loaded when it opens: the diffs bring in most of the change pages.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { call, refresh, sdk } from "@/lib/api";
import { author } from "@/lib/author";
import { plural } from "@/lib/kinds";
import { useWs, wsHref } from "@/lib/workspace";
import { Banner, ErrorBanner, IssueList, Note } from "./bits";
import { HrefLink, useGo } from "./href-link";
import { UnsavedBanner } from "./publish";
import { Button } from "./ui/button";
import { DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { ChangedAgent, ChangedItem } from "./views";

export default function PublishBody({ onDone }: { onDone: () => void }) {
  const { ws, draft: d, releases } = useWs();
  const qc = useQueryClient();
  const go = useGo();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const changed = d.agents.filter((a) => a.status !== "unchanged");
  const errors = d.issues.filter((i) => i.severity === "error");
  const next = Math.max(0, ...releases.map((r) => r.number)) + 1;
  const blocked = busy || errors.length > 0 || d.items.length === 0;

  const publish = async () => {
    setBusy(true);
    try {
      const r = await call(sdk.createRelease({ path: { workspace: ws }, body: { author: author(), note: note.trim() || null } }));
      toast.success(r.created ? `Published release #${r.release.number}. Agents get it on their next session.` : "Nothing new to publish.");
      await refresh(qc, ws);
      onDone();
      go(wsHref(ws, "releases", r.release.number));
    } catch (e) {
      setError(e);
      setBusy(false);
    }
  };

  return (
    <>
      <DialogHeader>
        <DialogTitle>{d.items.length ? "Publish these changes?" : "Nothing to publish"}</DialogTitle>
        <DialogDescription>
          {d.items.length
            ? `${plural(d.items.length, "saved draft change", "saved draft changes")}${changed.length ? `, changing ${plural(changed.length, "agent's instructions", "agents' instructions")}` : ", no agent's instructions change"}. ${d.release ? `Agents are on release #${d.release} until you publish.` : "Nothing is live yet."}`
            : "There are no saved draft changes since the live release."}
        </DialogDescription>
      </DialogHeader>
      <div className="-mx-1 max-h-[60vh] overflow-y-auto px-1">
        <UnsavedBanner />
        {errors.length > 0 && (
          <Banner tone="err">
            Fix these before publishing:
            <IssueList issues={errors} />
          </Banner>
        )}
        {d.items.length > 0 && (
          <>
            <h3 className="mb-2 text-sm font-semibold">What was edited</h3>
            {d.items.map((i) => (
              <ChangedItem key={`${i.kind}:${i.id}`} i={i} open={d.items.length === 1} />
            ))}
            <h3 className="mt-4 mb-2 text-sm font-semibold">{changed.length ? "How agents' instructions change" : "No agent's instructions change"}</h3>
            {changed.length ? changed.map((a) => <ChangedAgent key={a.agent} a={a} open={changed.length === 1} />) : <Note>The saved edits don't change what any agent is told.</Note>}
          </>
        )}
        {error != null && <ErrorBanner error={error} lead="It can't be published yet:" />}
      </div>
      <DialogFooter className="flex-wrap items-center gap-2 sm:justify-start">
        {d.items.length > 0 && (
          <Input
            className="w-72 max-w-full"
            placeholder="Release note, e.g. holiday hours"
            aria-label="Release note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && !blocked && publish()}
          />
        )}
        <HrefLink href={wsHref(ws, "changes")} className="text-sm" onClick={onDone}>
          Open the full Changes page
        </HrefLink>
        <span className="flex-1" />
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        {d.items.length > 0 && (
          <Button disabled={blocked} onClick={publish}>
            Publish release #{next}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}
