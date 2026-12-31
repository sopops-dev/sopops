import { client } from "@/client/client.gen";
import { call } from "./api";

export type Group = { type: "all" | "any"; conditions: Condition[] };
export type Leaf =
  | { type: "watch"; watch_id: string }
  | { type: "violated" | "skipped"; procedure_id: string; rule_id: string }
  | {
      type: "tool_result";
      tool: string;
      field: string;
      value: string | number | boolean;
    };
export type Condition = Group | Leaf;
export type Rule = {
  procedure_id: string;
  rule_id: string;
  text: string;
  kind: "never" | "step";
};
export interface ControlInput {
  title: string;
  agent_id: string | null;
  active: boolean;
  condition: Condition;
  remediation: { type: "nudge"; text: string };
}
export interface Control extends ControlInput {
  id: string;
}

const path = (ws: string, id?: string) =>
  "/v1/workspaces/" + encodeURIComponent(ws) + "/controls" + (id ? "/" + encodeURIComponent(id) : "");
const headers = { "Content-Type": "application/json" };
export const controls = {
  list: (ws: string) => call(client.get<{ 200: { items: Control[] } }>({ url: path(ws) })),
  rules: (ws: string, agent?: string) =>
    call(
      client.get<{ 200: { items: Rule[] } }>({
        url: path(ws, "rules"),
        query: agent ? { agent_id: agent } : undefined,
      }),
    ),
  create: (ws: string, body: ControlInput) =>
    call(client.post<{ 201: Control }>({ url: path(ws), headers, body })),
  setActive: (ws: string, id: string, active: boolean) =>
    call(
      client.patch<{ 200: Control }>({
        url: path(ws, id),
        headers,
        body: { active },
      }),
    ),
  remove: (ws: string, id: string) => call(client.delete<{ 204: void }>({ url: path(ws, id) })),
};
