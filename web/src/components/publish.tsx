// Publishing: a dialog that lists every saved draft change, with its diff and how each agent's instructions change,
// names any form with edits that aren't saved yet (they aren't part of the release), and only then publishes.
import { useQuery } from "@tanstack/react-query";
import { Suspense, lazy, useMemo, useState } from "react";
import { q } from "@/lib/api";
import { useUnsaved } from "@/lib/unsaved";
import { WsContext, makeWs } from "@/lib/workspace";
import { Banner } from "./bits";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog";
import { SkeletonRows } from "./ui/skeleton";

const loadBody = () => import("./publish-body");
const PublishBody = lazy(loadBody);

/** The edits open forms haven't saved: they stay in the form and aren't published. */
export function UnsavedBanner({ lead }: { lead?: string }) {
  const unsaved = useUnsaved();
  if (!unsaved.length) return null;
  return (
    <Banner tone="warn">
      {lead ?? "Not saved yet, so not part of this release:"}{" "}
      <b>{unsaved.map((u) => u.label).join(", ")}</b>. Save it as a draft first to publish those edits too.
    </Banner>
  );
}

export function PublishDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-3xl">
        {open && (
          <Suspense fallback={<><DialogTitle className="sr-only">Publish changes</DialogTitle><SkeletonRows /></>}>
            <PublishBody onDone={() => onOpenChange(false)} />
          </Suspense>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** The top bar's button. It sits outside the workspace pages, so it loads the workspace itself (from the cache). */
export function PublishButton({ ws }: { ws: string }) {
  const [open, setOpen] = useState(false);
  const config = useQuery(q.config(ws));
  const draft = useQuery(q.draft(ws));
  const releases = useQuery(q.releases(ws));
  const unsaved = useUnsaved();
  const value = useMemo(
    () => (config.data && draft.data && releases.data ? makeWs(ws, config.data.cfg, draft.data, releases.data, config.data.legacy) : null),
    [ws, config.data, draft.data, releases.data],
  );
  const n = draft.data?.items.length ?? 0;
  return (
    <>
      <Button variant="outline" size="sm" disabled={!value} onPointerEnter={() => void loadBody().catch(() => {})} onClick={() => setOpen(true)} data-tour="publish" title={unsaved.length ? `Unsaved edits: ${unsaved.map((u) => u.label).join(", ")}` : undefined}>
        Publish<span className="max-sm:hidden"> changes</span>
        {n > 0 && (
          <span className="bg-warn text-card rounded-full px-2 text-xs font-semibold" aria-label={`${n} saved draft changes`}>
            {n}
          </span>
        )}
        {unsaved.length > 0 && <span className="bg-err size-[7px] rounded-full" aria-label="unsaved edits" />}
      </Button>
      {value && (
        <WsContext.Provider value={value}>
          <PublishDialog open={open} onOpenChange={setOpen} />
        </WsContext.Provider>
      )}
    </>
  );
}
