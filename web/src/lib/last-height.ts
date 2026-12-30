// How tall a part of the page was the last time it loaded in this browser, so its space can be held while it loads
// again and nothing below it moves. Only a number is kept, never what was in it, so it's safe to use before the server
// has said who this is.
import { useLayoutEffect, useRef } from "react";
import { prefs } from "./prefs";

/** The height it had last time, in pixels; 0 when it wasn't there or this browser hasn't seen it. */
export const lastHeight = (key: string) => Number(prefs.get(`height.${key}`)) || 0;

export const forgetHeight = (key: string) => prefs.remove(`height.${key}`);

/** Goes on the loaded part: keeps its height for the next load. Pass false while it isn't what the next load will show. */
export function useKeepHeight<T extends HTMLElement>(key: string, keep = true) {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const h = ref.current?.offsetHeight; // 0 where it's hidden, as the rail is on a phone
    if (keep && h && h !== lastHeight(key)) prefs.set(`height.${key}`, String(h));
  });
  return ref;
}
