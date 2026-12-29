import { useLocation } from "@tanstack/react-router";
import { X } from "lucide-react";
import { useState } from "react";
import { FLOWS, STEP_TITLE, setupHref, setupProgress, stepNumber } from "@/lib/setup";
import { wsHref } from "@/lib/workspace";
import { useGo } from "./href-link";
import { Button } from "./ui/button";

/** While setup is under way in this browser: which step is next, and a way back to it (or out of it). */
export function SetupBar({ ws }: { ws: string }) {
  const go = useGo();
  const { pathname } = useLocation();
  const [, closed] = useState(0);
  const at = setupProgress.get(ws);
  if (!at || pathname === wsHref(ws) || pathname === `${wsHref(ws)}/`) return null;
  return (
    <div className="bg-brand-soft mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg px-4 py-2 text-sm">
      <span className="font-medium">
        {/* After the call review the home checklist ("1 of 7 done") is the one count; this flow names its step only. */}
        {at.flow === "review" ? "Setup" : `Setup, step ${stepNumber(at.flow, at.step)} of ${FLOWS[at.flow].length}`}: {STEP_TITLE[at.step]}
      </span>
      <span className="flex-1" />
      <Button size="sm" variant="outline" className="h-7" onClick={() => void go(setupHref(ws, at.step, at.flow))}>
        Back to setup
      </Button>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label="Stop showing setup"
        onClick={() => {
          setupProgress.clear(ws);
          closed((n) => n + 1);
        }}
      >
        <X />
      </Button>
    </div>
  );
}
