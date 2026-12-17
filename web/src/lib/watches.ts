import { client } from "@/client/client.gen";
import { call } from "./api";

export interface WatchInput {
  title: string;
  description: string;
  agent_id: string | null;
  procedure_id: string | null;
}

export interface Watch extends WatchInput {
  id: string;
  created_at: string;
  active: boolean;
  checked_count: number;
  match_count: number;
  window_days: number;
}

interface WatchDetail extends Watch {
  matches: {
    session_id: string;
    started_at: string;
    agent_id: string | null;
    evidence: { turn: number; quote: string }[];
    quote: string;
    turn_index: number | null;
  }[];
  matching_patterns: { id: string; title: string }[];
  related_patterns: { id: string; title: string }[];
}

const path = (ws: string, id?: string) =>
  "/v1/workspaces/" +
  encodeURIComponent(ws) +
  "/watches" +
  (id ? "/" + encodeURIComponent(id) : "");
export const watches = {
  suggestTitle: (ws: string, description: string) =>
    call(
      client.post<{ 200: { title: string } }>({
        url: path(ws) + "/suggest-title",
        body: { description },
        headers: { "Content-Type": "application/json" },
      }),
    ),
  list: (ws: string) =>
    call<{ items: Watch[] }>(
      client.get<{ 200: { items: Watch[] } }>({ url: path(ws) }),
    ),
  create: (ws: string, body: WatchInput) =>
    call<Watch>(
      client.post<{ 201: Watch }>({
        url: path(ws),
        body,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  get: (ws: string, id: string, offset: number) =>
    call<WatchDetail>(
      client.get<{ 200: WatchDetail }>({
        url: path(ws, id),
        query: { offset, limit: 50 },
      }),
    ),
  setActive: (ws: string, id: string, active: boolean) =>
    call<Watch>(
      client.patch<{ 200: Watch }>({
        url: path(ws, id),
        body: { active },
        headers: { "Content-Type": "application/json" },
      }),
    ),
};
