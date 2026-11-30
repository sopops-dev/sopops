import { useRef } from "react";
import { Highlighted } from "../checks";
import { Panel } from "../bits";

const speakers =
  /^(\s*(?:caller|user|customer|agent|assistant|tool|system)\s*(?:·|:|—)\s*)/i;

export function ReviewTranscript({
  text,
  evidence,
  title,
}: {
  text: string;
  evidence?: string;
  title: string;
}) {
  const firstMatch = useRef<HTMLLIElement>(null);
  const start = evidence ? text.indexOf(evidence) : -1;
  const end = start < 0 ? -1 : start + evidence!.length;
  let offset = 0;
  let found = false;
  return (
    <Panel title={title}>
      {start >= 0 && (
        <button
          type="button"
          className="mb-2 text-sm text-primary underline"
          onClick={() => {
            firstMatch.current?.scrollIntoView({ block: "center" });
            firstMatch.current?.focus({ preventScroll: true });
          }}
        >
          Jump to flagged exchange
        </button>
      )}
      <ol className="max-h-[55vh] overflow-y-auto" aria-label={title}>
        {text.split("\n").map((line, index) => {
          const prefix = speakers.exec(line)?.[0] ?? "";
          const body = line.slice(prefix.length);
          const speaker = prefix.trim().replace(/\s*[·:—]$/, "");
          const bodyStart = offset + prefix.length;
          const left = Math.max(start, bodyStart) - bodyStart;
          const right = Math.min(end, offset + line.length) - bodyStart;
          const marked = start >= 0 && left < right;
          const first = marked && !found;
          if (marked) found = true;
          offset += line.length + 1;
          return (
            <li
              key={index}
              ref={first ? firstMatch : undefined}
              tabIndex={first ? -1 : undefined}
              className={
                "grid grid-cols-[4.5rem_minmax(0,1fr)] gap-3 border-b border-l-2 py-2 pl-2 last:border-b-0 " +
                (marked ? "border-l-err bg-muted" : "border-l-transparent")
              }
            >
              <span
                className={
                  "text-sm font-semibold capitalize " +
                  (/^(agent|assistant)$/i.test(speaker) ? "text-primary" : "")
                }
              >
                {speaker}
              </span>
              <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">
                {marked ? (
                  <>
                    {body.slice(0, left)}
                    <Highlighted
                      text={body.slice(left, right)}
                      quotes={[body.slice(left, right)]}
                      strong
                    />
                    {body.slice(right)}
                  </>
                ) : (
                  body
                )}
                {first && (
                  <span className="mt-1 block w-fit bg-err-soft px-1 text-xs text-err">
                    Possible missed step
                  </span>
                )}
              </span>
            </li>
          );
        })}
      </ol>
    </Panel>
  );
}
