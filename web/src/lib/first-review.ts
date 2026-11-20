// Files from the final seven days of the Harbor Lane recording, newest first per agent.
import catalog from "./onboarding-recordings.json";
import { appHref } from "./paths";

export const agents = Object.keys(catalog).sort();
export const recordings: Record<string, string[]> = catalog;
export const agentName = (id: string) =>
  id
    .split("-")
    .map((word) => word[0].toUpperCase() + word.slice(1))
    .join(" ");
export const checks = [
  {
    id: "8b16f2e70ad8",
    procedure: "delivery-orders",
    text: "Check the address is inside the delivery zone",
    suggestion:
      "After the caller gives a delivery address, call check_delivery_zone. Confirm delivery only after the tool returns an in-zone result.",
  },
  {
    id: "d5d85516ef23",
    procedure: "delivery-orders",
    text: "Read back the order and the total",
    suggestion:
      "Before placing a delivery order, read the items and total aloud and wait for the caller to confirm.",
  },
  {
    id: "e09a4490b368",
    procedure: "allergen-check",
    text: 'Never say an item is "allergen-free" or "safe"',
    suggestion:
      "Tell the caller what the allergen lookup returned. If they need a safety guarantee, offer to connect them with staff.",
  },
];
export type Platform = "livekit" | "elevenlabs" | "vapi";
export type Batch = {
  platform: Platform;
  agent: string;
  count: number;
  rule: string;
};
export type Call = {
  id: string;
  agent_id: string;
  turns: { role: string; text: string }[];
  checks: {
    procedure_id: string;
    applicable: boolean;
    rules: {
      rule_id: string;
      status: string;
      finding: boolean;
      reason: string;
      evidence: { turn: number; quote: string }[];
    }[];
  }[];
};
export async function readCall(file: string): Promise<Call> {
  const response = await fetch(appHref("/demo-data/" + file));
  if (!response.ok) throw new Error("Could not load the recorded call.");
  return (await response.json()).data;
}
export function allocation(selected: string[], limit: number) {
  const counts: Record<string, number> = Object.fromEntries(
    selected.map((id) => [id, 0]),
  );
  let left = limit;
  while (left > 0) {
    const available = selected.filter(
      (id) => counts[id] < recordings[id].length,
    );
    if (!available.length) break;
    for (const id of available) {
      counts[id]++;
      if (--left === 0) break;
    }
  }
  return counts;
}
export function ruleFor(call: Call, rule: string) {
  return call.checks
    .filter((check) => check.applicable)
    .flatMap((check) => check.rules)
    .find(
      (candidate) =>
        candidate.rule_id === rule &&
        !["not_applicable", "na", "not_triggered"].includes(candidate.status),
    );
}
