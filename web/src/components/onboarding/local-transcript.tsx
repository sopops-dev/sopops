import { useState } from "react";
import { Panel } from "../bits";
import { Button } from "../ui/button";
import { Textarea } from "../ui/textarea";

function transcriptText(raw: string, json: boolean) {
  if (!json) return raw.trim();
  const data = JSON.parse(raw);
  const turns = Array.isArray(data)
    ? data
    : (data.items ?? data.turns ?? data.chat_history?.items);
  if (!Array.isArray(turns))
    throw new Error("Choose a transcript with a list of turns or messages.");
  return turns
    .flatMap((turn) => {
      const text = turn.text ?? turn.content;
      const parts = Array.isArray(text)
        ? text
            .map((part) => (typeof part === "string" ? part : part?.text))
            .filter(Boolean)
            .join(" ")
        : text;
      return typeof parts === "string" && parts.trim()
        ? [String(turn.role ?? "Speaker") + " · " + parts.trim()]
        : [];
    })
    .join("\n");
}

export function LocalTranscript({ sample }: { sample: () => void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [check, setCheck] = useState("");
  const [opened, setOpened] = useState(false);
  const [verdict, setVerdict] = useState("");
  return (
    <Panel title="No recent calls">
      <div className="space-y-4">
        <p>
          When a project has no calls in the last seven days, you can try a sample or open an exported transcript here.
        </p>
        <Button type="button" onClick={sample}>Explore a sample review</Button>
        <div className="space-y-3 border-t pt-4">
          <label className="block font-semibold">
            Upload a transcript
            <input
              type="file"
              accept=".txt,.json,text/plain,application/json"
              className="mt-2 block w-full text-sm"
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (!file) return;
                setOpened(false);
                setVerdict("");
                setText("");
                setError("");
                try {
                  const result = transcriptText(
                    await file.text(),
                    file.name.toLowerCase().endsWith(".json"),
                  );
                  if (!result)
                    throw new Error("This file has no transcript turns.");
                  setText(result);
                } catch (err) {
                  setError(
                    err instanceof Error
                      ? err.message
                      : "Could not read this file.",
                  );
                }
              }}
            />
          </label>
          <p className="text-sm text-muted-foreground">
            TXT or JSON. The file stays in this tab for manual review.
          </p>
          {error && <p role="alert">{error}</p>}
          {text && (
            <>
              <label className="block">
                Which instruction are you checking?
                <Textarea
                  value={check}
                  onChange={(e) => {
                    setCheck(e.target.value);
                    setOpened(false);
                    setVerdict("");
                  }}
                />
              </label>
              <Button type="button" disabled={!check.trim()} onClick={() => setOpened(true)}>
                Open transcript
              </Button>
            </>
          )}
          {opened && (
            <>
              <h3 className="font-semibold">{check}</h3>
              <pre className="max-h-80 overflow-y-auto whitespace-pre-wrap border bg-muted p-3 text-sm">
                {text}
              </pre>
              <div className="flex flex-wrap gap-2">
                {["Followed", "Missed step", "Doesn’t apply"].map((v) => (
                  <Button type="button"
                    key={v}
                    size="sm"
                    variant={v === verdict ? "default" : "outline"}
                    onClick={() => setVerdict(v)}
                  >
                    {v}
                  </Button>
                ))}
              </div>
            </>
          )}
        </div>
      </div>
    </Panel>
  );
}
