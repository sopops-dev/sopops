import { useState } from "react";
import { Button } from "../ui/button";
import { Input } from "../ui/input";

export type Candidate = { id: string; name: string; instructions_path: string };
const pageSize = 8;

export function AgentPicker({
  agents,
  disabled,
  select,
  inspect,
}: {
  agents: Candidate[];
  disabled: boolean;
  inspect: (id: string) => void;
  select: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const q = query.trim().toLowerCase();
  const matches = agents.filter((a) =>
    [a.name, a.id, a.instructions_path].some((v) =>
      v.toLowerCase().includes(q),
    ),
  );
  const last = Math.max(0, Math.ceil(matches.length / pageSize) - 1);
  const offset = Math.min(page, last) * pageSize;
  return (
    <div className="w-full space-y-4">
      <Input
        type="search"
        aria-label="Search agents"
        placeholder="Search by agent name, ID, or file"
        className="max-w-md"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setPage(0);
        }}
      />
      {matches.length ? (
        <table className="w-full table-fixed text-left text-sm">
          <thead className="text-muted-foreground">
            <tr className="border-b">
              <th scope="col" className="py-2">
                Agent
              </th>
              <th scope="col" className="hidden sm:table-cell">
                Instructions
              </th>
              <th scope="col" className="w-24">
                <span className="sr-only">Action</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {matches.slice(offset, offset + pageSize).map((a) => (
              <tr key={a.id} className="border-b">
                <td className="break-words py-3 pr-3">
                  <strong>{a.name}</strong>
                  <button
                    type="button"
                    disabled={disabled}
                    aria-label={"View instructions for " + a.name}
                    className="block cursor-pointer text-sm text-primary underline underline-offset-2"
                    onClick={() => inspect(a.id)}
                  >
                    View instructions
                  </button>
                  {a.id !== a.name && (
                    <div className="text-xs text-muted-foreground">{a.id}</div>
                  )}
                  <div className="text-xs text-muted-foreground sm:hidden">
                    {a.instructions_path}
                  </div>
                </td>
                <td className="hidden break-words pr-3 sm:table-cell">
                  {a.instructions_path}
                </td>
                <td className="text-right">
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={disabled}
                    aria-label={"Select " + a.name}
                    onClick={() => select(a.id)}
                  >
                    Select
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p role="status">No matching agents. Try another name or ID.</p>
      )}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p aria-live="polite" className="text-sm text-muted-foreground">
          {matches.length
            ? offset +
              1 +
              " to " +
              Math.min(offset + pageSize, matches.length) +
              " of " +
              matches.length
            : "0"}{" "}
          {matches.length === 1 ? "agent" : "agents"}
        </p>
        {matches.length > pageSize && (
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={!offset}
              onClick={() => setPage(offset / pageSize - 1)}
            >
              Previous
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={offset / pageSize === last}
              onClick={() => setPage(offset / pageSize + 1)}
            >
              Next
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}
