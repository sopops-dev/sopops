// A workspace's data, asked for as soon as the router knows which workspace it is, instead of after the sign-in check
// answers and the page's code has loaded and rendered: each of those steps is a round trip.
import type { QueryClient } from "@tanstack/react-query";
import { CSRF_COOKIE, q } from "./api";
import { firstSessionQuery } from "./connected";
import { sopSummaryQuery } from "./needs-review";

/** The server sets this cookie at sign-in. Without it the requests would only answer 401, so they wait for the gate. */
export const maybeSignedIn = () => document.cookie.split("; ").some((c) => c.startsWith(`${CSRF_COOKIE}=`));

/** Starts what every workspace page waits for, and doesn't wait for it. What's cached is left to the pages to refresh. */
export function prefetchWorkspace(qc: QueryClient, ws: string) {
  if (!maybeSignedIn()) return;
  const quiet = (p: Promise<unknown>) => void p.catch(() => {}); // the page asks again and shows the error
  quiet(qc.ensureQueryData(q.auth())); // first in line: the page waits for it before it shows anything of the team's
  quiet(qc.ensureQueryData(q.config(ws)));
  quiet(qc.ensureQueryData(q.draft(ws)));
  quiet(qc.ensureQueryData(q.releases(ws)));
  quiet(qc.ensureQueryData(q.features())); // Patterns has a row of tabs only where the server has watches
  // Home shows nothing until it has these two, and the queues wait on the third.
  quiet(qc.ensureQueryData(q.ai(ws)));
  quiet(qc.ensureQueryData(firstSessionQuery(ws)));
  quiet(qc.ensureQueryData(sopSummaryQuery(ws)));
}
