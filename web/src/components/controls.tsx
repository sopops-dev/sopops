import { ControlRecovery } from "./nudges";
import { type Counts, useNudges } from "@/lib/nudges";
import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Workflow, X } from "lucide-react";
import { q } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useWs, wsHref } from "@/lib/workspace";
import { controls, type Control, type Group, type Leaf, type Condition, type Rule } from "@/lib/controls";
import { watches, type Watch } from "@/lib/watches";
import { ConfirmButton, ErrorBanner, PageTitle, Sub, Note, Tag, Segmented } from "./bits";
import { HrefLink } from "./href-link";
import { Page } from "./item-shell";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "./ui/dialog";
import { Input } from "./ui/input";
import { Textarea } from "./ui/textarea";

const key = (ws: string) => ["ws", ws, "controls"];
const field = "grid min-w-0 gap-1.5 text-sm font-medium";
const select = "bg-background h-9 w-full min-w-0 rounded-md border px-2 text-sm font-normal";
const initialValue = { true: true, false: false, string: "", number: 0 };
const kinds = {
  violated: "SOP rule violated",
  skipped: "Step skipped",
  watch: "Pattern Watch matched",
  tool_result: "Tool result",
};
const blank = (type: Leaf["type"] = "skipped"): Leaf => {
  if (type === "watch") return { type, watch_id: "" };
  if (type === "tool_result") return { type, tool: "", field: "", value: false };
  return { type, procedure_id: "", rule_id: "" };
};
const group = (): Group => ({ type: "all", conditions: [blank()] });
type Options = {
  rules: Rule[];
  watches: Watch[];
  procedures: Map<string, string>;
};
const count = (c: Condition): number =>
  "conditions" in c ? 1 + c.conditions.reduce((n, child) => n + count(child), 0) : 1;
const describe = (c: Condition, options: Options): string => {
  if ("conditions" in c) {
    const parts = c.conditions.map((child) => describe(child, options));
    return parts.length === 1 ? parts[0] : "(" + parts.join(c.type === "all" ? " and " : " or ") + ")";
  }
  if (c.type === "tool_result") return c.tool + " → " + c.field + " = " + JSON.stringify(c.value);
  if (c.type === "watch") {
    const w = options.watches.find((w) => w.id === c.watch_id);
    return w
      ? "Watch “" +
          w.title +
          "” matched" +
          (w.agent_id ? " for " + w.agent_id : "") +
          (w.active ? "" : " (paused)")
      : "Unavailable watch";
  }
  const rule = options.rules.find((r) => r.procedure_id === c.procedure_id && r.rule_id === c.rule_id);
  return (
    kinds[c.type] +
    " · " +
    (options.procedures.get(c.procedure_id) || c.procedure_id) +
    " · " +
    (rule?.text || c.rule_id)
  );
};

function ConditionField({ leaf, options, change }: { leaf: Leaf; options: Options; change: (v: Leaf) => void }) {
  const { ws } = useWs();
  if (leaf.type === "watch")
    return (
      <>
        <select
          className={select}
          aria-label="Pattern Watch"
          required
          value={leaf.watch_id}
          onChange={(e) => change({ ...leaf, watch_id: e.target.value })}
        >
          <option value="">Choose an active watch</option>
          {options.watches.map((w) => (
            <option key={w.id} value={w.id}>
              {w.title}
              {w.agent_id ? " · " + w.agent_id : ""}
            </option>
          ))}
        </select>
        {!options.watches.length && (
          <HrefLink className="text-sm underline" href={wsHref(ws, "patterns") + "?view=watches"}>
            Manage Pattern Watches
          </HrefLink>
        )}
      </>
    );
  if (leaf.type === "tool_result")
    return (
      <div className="grid gap-2 sm:grid-cols-2">
        <label className={field}>
          Tool
          <Input
            required
            maxLength={256}
            pattern=".*\S.*"
            placeholder="check_delivery_zone"
            value={leaf.tool}
            onChange={(e) => change({ ...leaf, tool: e.target.value })}
          />
        </label>
        <label className={field}>
          Result field
          <Input
            required
            maxLength={256}
            pattern=".*\S.*"
            placeholder="in_zone"
            value={leaf.field}
            onChange={(e) => change({ ...leaf, field: e.target.value })}
          />
        </label>
        <label className={field}>
          Equals
          <select
            className={select}
            value={typeof leaf.value === "boolean" ? String(leaf.value) : typeof leaf.value}
            onChange={(e) =>
              change({
                ...leaf,
                value: initialValue[e.target.value as keyof typeof initialValue],
              })
            }
          >
            <option value="false">False</option>
            <option value="true">True</option>
            <option value="string">Text</option>
            <option value="number">Number</option>
          </select>
        </label>
        {(typeof leaf.value === "string" || typeof leaf.value === "number") && (
          <label className={field}>
            Value
            <Input
              required
              type={typeof leaf.value === "number" ? "number" : "text"}
              step="any"
              value={leaf.value}
              onChange={(e) =>
                change({
                  ...leaf,
                  value: typeof leaf.value === "number" ? Number(e.target.value) : e.target.value,
                })
              }
            />
          </label>
        )}
      </div>
    );
  const rules = options.rules.filter((r) => r.kind === (leaf.type === "skipped" ? "step" : "never"));
  return (
    <>
      <select
        aria-label="Procedure"
        required
        className={select}
        value={leaf.procedure_id}
        onChange={(e) => change({ ...leaf, procedure_id: e.target.value, rule_id: "" })}
      >
        <option value="">{rules.length ? "Choose a procedure" : "No matching rules in the live release"}</option>
        {[...new Set(rules.map((r) => r.procedure_id))].map((id) => (
          <option key={id} value={id}>
            {options.procedures.get(id) || id}
          </option>
        ))}
      </select>
      {leaf.procedure_id && (
        <select
          required
          aria-label="Rule"
          className={select}
          value={leaf.rule_id}
          onChange={(e) => change({ ...leaf, rule_id: e.target.value })}
        >
          <option value="">Choose a rule</option>
          {rules
            .filter((r) => r.procedure_id === leaf.procedure_id)
            .map((r) => (
              <option key={r.rule_id} value={r.rule_id}>
                {r.text}
              </option>
            ))}
        </select>
      )}
    </>
  );
}

function GroupEditor({
  value,
  change,
  options,
  room,
  depth = 1,
  remove,
}: {
  value: Group;
  change: (v: Group) => void;
  options: Options;
  room: number;
  depth?: number;
  remove?: () => void;
}) {
  const children = value.conditions;
  const add = (child: Condition) => change({ ...value, conditions: [...children, child] });
  return (
    <fieldset className="grid min-w-0 gap-3 border-l-2 pl-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span>Match</span>
        <Segmented<Group["type"]>
          small
          label="Match conditions"
          value={value.type}
          options={[
            ["all", "All"],
            ["any", "Any"],
          ]}
          onChange={(type) => change({ ...value, type })}
        />
        {remove && (
          <Button
            variant="ghost"
            type="button"
            size="icon-sm"
            aria-label="Remove group"
            className="ml-auto"
            onClick={remove}
          >
            <X />
          </Button>
        )}
      </div>
      {children.map((child, index) => {
        const update = (next: Condition) =>
          change({
            ...value,
            conditions: children.map((c, i) => (i === index ? next : c)),
          });
        const drop =
          children.length > 1
            ? () =>
                change({
                  ...value,
                  conditions: children.filter((_, i) => i !== index),
                })
            : undefined;
        return "conditions" in child ? (
          <GroupEditor
            key={index}
            value={child}
            change={update}
            options={options}
            room={room}
            depth={depth + 1}
            remove={drop ?? (() => update(blank()))}
          />
        ) : (
          <div key={index} className="bg-muted/40 grid min-w-0 gap-2 rounded-md border p-3">
            <div className="flex items-center gap-1">
              <select
                aria-label="Condition type"
                className={select}
                value={child.type}
                onChange={(e) => update(blank(e.target.value as Leaf["type"]))}
              >
                {Object.entries(kinds).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
              {drop && (
                <Button type="button" variant="ghost" size="icon-sm" aria-label="Remove condition" onClick={drop}>
                  <X />
                </Button>
              )}
            </div>
            <ConditionField leaf={child} change={update} options={options} />
          </div>
        );
      })}
      {room > 0 && children.length < 10 && (
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" size="xs" onClick={() => add(blank())}>
            <Plus />
            Condition
          </Button>
          {depth < 3 && room >= 2 && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => add({ ...group(), type: value.type === "all" ? "any" : "all" })}
            >
              <Plus />
              Group
            </Button>
          )}
        </div>
      )}
    </fieldset>
  );
}

function ControlForm({ catalog, close }: { catalog: Options; close: () => void }) {
  const { ws, cfg } = useWs();
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [agent, setAgent] = useState("");
  const [text, setText] = useState("");
  const [condition, setCondition] = useState(group);
  const rules = useQuery({
    queryKey: [...key(ws), "rules", agent],
    queryFn: () => controls.rules(ws, agent),
  });
  const options = {
    ...catalog,
    rules: rules.data?.items ?? [],
    watches: catalog.watches.filter((w) => w.active && (!w.agent_id || !agent || agent === w.agent_id)),
  };
  const create = useMutation({
    mutationFn: () =>
      controls.create(ws, {
        title: title.trim(),
        agent_id: agent || null,
        condition,
        active: false,
        remediation: { type: "nudge", text: text.trim() },
      }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: key(ws), exact: true });
      close();
    },
  });
  return (
    <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-xl">
      <DialogHeader>
        <DialogTitle>Create control</DialogTitle>
        <DialogDescription>Save a paused control, then review it before enabling live nudges.</DialogDescription>
      </DialogHeader>
      <form
        className="grid min-w-0 gap-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (title.trim() && text.trim()) create.mutate();
        }}
      >
        <label className={field}>
          Control name
          <Input
            autoFocus
            required
            maxLength={160}
            placeholder="Recover a cancellation request"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label className={field}>
          Agent
          <select className={select} value={agent} onChange={(e) => setAgent(e.target.value)}>
            <option value="">All LiveKit agents</option>
            {cfg.agents
              .filter((a) => a.platform === "livekit")
              .map((a) => (
                <option key={a.id} value={a.id}>
                  {a.id}
                </option>
              ))}
          </select>
        </label>
        {rules.error && <ErrorBanner error={rules.error} lead="Couldn’t load released rules." />}
        <GroupEditor value={condition} change={setCondition} options={options} room={12 - count(condition)} />
        <label className={field}>
          Nudge the agent
          <Textarea
            required
            maxLength={500}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Explain cancellation options and check eligibility before promising a refund."
          />
        </label>
        {create.error && <ErrorBanner error={create.error} />}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={close}>
            Cancel
          </Button>
          <Button disabled={create.isPending || !title.trim() || !text.trim()}>
            {create.isPending ? "Saving…" : "Save control"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

function Card({
  item,
  manager,
  catalog,
  recovery,
}: {
  item: Control;
  manager: boolean;
  catalog: Options;
  recovery?: Counts | null;
}) {
  const { ws } = useWs();
  const qc = useQueryClient();
  const update = useMutation({
    mutationFn: async (action: "toggle" | "remove") => {
      if (action === "toggle") await controls.setActive(ws, item.id, !item.active);
      else await controls.remove(ws, item.id);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: key(ws), exact: true }),
  });
  return (
    <article className="grid gap-3 border-b p-4 text-sm last:border-b-0">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-medium wrap-anywhere">{item.title}</h2>
        <Tag tone={item.active ? "live" : undefined}>{item.active ? "Active" : "Paused"}</Tag>
        <span className="text-muted-foreground">{item.agent_id || "All LiveKit agents"}</span>
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 wrap-anywhere">
        <dt className="text-muted-foreground">When</dt>
        <dd>{describe(item.condition, catalog)}</dd>
        <dt className="text-muted-foreground">Nudge</dt>
        <dd>{item.remediation.text}</dd>
      </dl>
      {recovery !== undefined && <ControlRecovery id={item.id} counts={recovery ?? undefined} />}
      {manager && (
        <div className="flex gap-2">
          <Button variant="outline" size="sm" disabled={update.isPending} onClick={() => update.mutate("toggle")}>
            {item.active ? "Pause" : "Enable"}
          </Button>
          {!item.active && (
            <ConfirmButton
              variant="ghost"
              size="sm"
              confirm="Confirm deletion"
              disabled={update.isPending}
              onConfirm={() => update.mutate("remove")}
            >
              Delete
            </ConfirmButton>
          )}
        </div>
      )}
      {update.error && <ErrorBanner error={update.error} />}
    </article>
  );
}

export function ControlsView() {
  const { ws, cfg } = useWs();
  const features = useQuery(q.features());
  const enabled = features.data?.features.includes("controls") ?? false;
  const auth = useAuth().data;
  const manager =
    !!auth && (!auth.required || (auth.org?.workspace === ws && ["owner", "admin"].includes(auth.org.role)));
  const [open, setOpen] = useState(false);
  const list = useQuery({
    queryKey: key(ws),
    queryFn: () => controls.list(ws),
    enabled,
  });
  const report = useNudges({ days: 30, limit: 1 });
  const watchList = useQuery({
    queryKey: ["ws", ws, "pattern-watches"],
    queryFn: () => watches.list(ws),
    enabled: enabled && features.data?.features.includes("pattern_watches"),
  });
  const rules = useQuery({
    queryKey: [...key(ws), "rules", ""],
    queryFn: () => controls.rules(ws),
    enabled,
  });
  const catalog = {
    rules: rules.data?.items ?? [],
    watches: watchList.data?.items ?? [],
    procedures: new Map(cfg.procedures.map((p) => [p.id, p.name])),
  };
  if (features.error) return <ErrorBanner error={features.error} />;
  if (!enabled)
    return (
      <Page>
        <Note>{features.isPending ? "Loading…" : "Controls are unavailable in this workspace."}</Note>
      </Page>
    );
  return (
    <Page wide>
      <PageTitle
        aside={
          manager && (
            <div className="ml-auto">
              <Button size="sm" onClick={() => setOpen(true)}>
                <Plus />
                Create control
              </Button>
            </div>
          )
        }
      >
        Controls
      </PageTitle>
      <Sub>
        Give LiveKit agents private guidance when a call meets your conditions. In the Python SDK, pass{" "}
        <code>nudges=True</code> to <code>attach</code> to stream calls and apply nudges on the next model request.
      </Sub>
      {list.isPending && <Note>Loading controls…</Note>}
      {list.error && <ErrorBanner error={list.error} />}
      {report.error && <ErrorBanner error={report.error} lead="Couldn’t load recovery outcomes." />}
      {watchList.error && <ErrorBanner error={watchList.error} lead="Couldn’t load Pattern Watches." />}
      {rules.error && <ErrorBanner error={rules.error} lead="Couldn’t load released rules." />}
      {list.data?.items.length === 0 && (
        <div className="rounded-lg border border-dashed p-8 text-center">
          <Workflow className="text-muted-foreground mx-auto mb-2 size-5" />
          <h2 className="font-medium">No controls yet</h2>
          <p className="text-muted-foreground mt-1 text-sm">
            {manager
              ? "Combine skipped steps, SOP violations, Pattern Watches and tool results to trigger a nudge."
              : "A workspace admin can create the first control."}
          </p>
        </div>
      )}
      {!!list.data?.items.length && (
        <div className="rounded-lg border">
          {list.data.items.map((item) => (
            <Card
              key={item.id}
              item={item}
              manager={manager}
              catalog={catalog}
              recovery={
                report.data ? (report.data.by_control.find((c) => c.control_id === item.id) ?? null) : undefined
              }
            />
          ))}
        </div>
      )}
      {manager && (
        <Dialog open={open} onOpenChange={setOpen}>
          {open && <ControlForm key={ws} catalog={catalog} close={() => setOpen(false)} />}
        </Dialog>
      )}
    </Page>
  );
}
