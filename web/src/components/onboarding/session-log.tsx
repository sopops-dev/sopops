import { fmtTime } from "@/lib/format";
export type SessionEvent = {
  at: string;
  by: string;
  event: string;
  value?: string;
  count?: number;
};
const quantity = (n: number | undefined, noun: string) =>
  n == null ? "" : n + " " + noun + (n === 1 ? "" : "s");
function describe(
  e: SessionEvent,
  agentName?: string,
): [string, string, string] {
  const peer = ["coding agent", "Claude / Codex"].includes(e.by)
    ? "Coding agent"
    : e.by;
  const saved: Record<string, string> = {
    "discover.cached": "Agent list",
    "inspect.cached": "Agent instructions",
    "locate.cached": "Transcript source",
    "preview.cached": "Call list",
    "share.cached": "Approved selection",
  };
  if (saved[e.event]) return ["sopops", "Reused session data", saved[e.event]];
  switch (e.event) {
    case "start":
      return ["sopops", "Opened onboarding", "Ready to pair"];
    case "connected":
      return [peer, "Connected", "Searching for agents"];
    case "discover.completed":
      return [
        peer,
        "Searched for agents",
        quantity(e.count, "agent") + " found",
      ];
    case "inspect":
      return ["You", "Requested instructions", "Preview only"];
    case "inspect.completed":
      return [peer, "Returned instructions", "Preview ready"];
    case "dismiss":
      return ["You", "Closed instructions", "Returned to setup"];
    case "select":
      return [
        "You",
        "Selected an agent",
        agentName ?? e.value ?? "Agent selected",
      ];
    case "locate.completed":
      return [peer, "Checked transcript storage", e.value ?? "Search complete"];
    case "read":
      return ["You", "Allowed a local preview", "Past 7 days, up to 50 calls"];
    case "skip":
      return ["You", "Chose instructions only", "Call access skipped"];
    case "preview.completed":
      return [
        peer,
        "Prepared the preview",
        quantity(e.count, "call") + " available",
      ];
    case "all":
    case "first":
    case "instructions":
      return [
        "You",
        "Approved sharing",
        e.count
          ? quantity(e.count, "call") + " and instructions"
          : "Instructions only",
      ];
    case "share.completed":
      return [
        peer,
        "Sent to sopops",
        e.count
          ? quantity(e.count, "call") + " and instructions"
          : "Instructions only",
      ];
    case "restart":
      return ["You", "Started over", "Setup choices reset"];
    case "sample":
      return ["You", "Opened a sample", "Sample review ready"];
    case "verdict":
      return ["You", "Recorded a verdict", e.value ?? "Verdict saved"];
    default:
      return [e.by === "coding agent" ? peer : e.by, e.event, e.value ?? "-"];
  }
}
export function SessionLog({
  events,
  agents,
}: {
  events: SessionEvent[];
  agents?: { id: string; name: string }[];
}) {
  return (
    <details className="mt-5 text-sm">
      <summary className="cursor-pointer font-semibold">Logs</summary>
      <div
        className="mt-3 max-h-80 overflow-y-auto border"
        role="region"
        aria-label="Session history"
        tabIndex={0}
      >
        <div
          aria-hidden="true"
          className="sticky top-0 hidden grid-cols-[6rem_9rem_1fr_1fr] gap-3 border-b bg-muted px-4 py-2 text-xs text-muted-foreground sm:grid"
        >
          <span>Time</span>
          <span>Who</span>
          <span>Action</span>
          <span>Result</span>
        </div>
        <ol className="divide-y">
          {events.map((e, i) => {
            const [actor, action, result] = describe(
              e,
              e.event === "select"
                ? agents?.find((a) => a.id === e.value)?.name
                : undefined,
            );
            return (
              <li
                key={i}
                className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 px-4 py-3 sm:grid-cols-[6rem_9rem_1fr_1fr] sm:items-baseline"
              >
                <time
                  dateTime={e.at}
                  className="text-xs tabular-nums text-muted-foreground"
                >
                  {fmtTime(e.at)}
                </time>
                <span className="text-sm font-semibold">{actor}</span>
                <span className="col-span-2 sm:col-span-1" title={e.event}>
                  {action}
                </span>
                <span className="col-span-2 break-words text-muted-foreground sm:col-span-1">
                  <span className="sm:hidden">Result, </span>
                  {result}
                </span>
              </li>
            );
          })}
        </ol>
      </div>
      <details className="mt-2 text-xs">
        <summary className="cursor-pointer text-muted-foreground">
          Event details
        </summary>
        <pre className="mt-2 max-h-48 overflow-auto bg-muted p-3">
          {events.map((e) => JSON.stringify(e)).join("\n")}
        </pre>
      </details>
    </details>
  );
}
