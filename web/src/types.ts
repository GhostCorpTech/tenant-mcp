export type Locale = "en" | "ru";
export type Row = { id: number; updated_at?: string; [field: string]: unknown };
export type Table = "companies" | "contacts" | "deals" | "tasks" | "notes";
export type State = Record<Table, Row[]>;
export type Side = "left" | "right";

export interface Config {
  version: string;
  model: string;
  max_request_chars: number;
  max_steps: number;
  key_daily_runs: number;
}

export interface Session {
  expires_at: string;
  locale: Locale;
  remaining: number;
  state: State;
}

export interface Change {
  table: Table;
  id: number;
  action: "created" | "updated" | "deleted";
  record: Row;
  fields?: Record<string, unknown>;
  about?: string | null;
}

export interface Report {
  outcome: "done" | "cannot_do" | "needs_clarification" | null;
  message: string;
  error: string | null;
  diagnostic_id: string | null;
  out_of_steps: boolean;
  tool_calls: number;
  seconds: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
  models: string[];
  changes?: Change[];
}

export type StreamEvent = { side?: Side } & (
  | { type: "thinking"; step: number }
  | { type: "text"; text: string }
  | { type: "tool_call"; name: string; arguments: Record<string, unknown> }
  | { type: "tool_result"; name: string; error: boolean; text: string; ms: number }
  | { type: "question"; id: string; message: string }
  | { type: "answer"; allowed: boolean }
  | { type: "finished" }
  | ({ type: "done" } & Report)
  | { type: "limits"; remaining: number }
  | { type: "failed"; error: string }
);

export type Step =
  | {
      kind: "tool";
      name: string;
      arguments: Record<string, unknown>;
      result?: { error: boolean; text: string; ms: number };
    }
  | { kind: "question"; id: string; message: string; allowed?: boolean };

export interface Run {
  request: string;
  readOnly: boolean;
  toolset: "task" | "api";
  steps: Step[];
  thinking: number;
  report?: Report;
  failure?: string;
}

export interface AuditEntry {
  id: number;
  at: string;
  tool: string;
  outcome: string;
  details: { ids?: Record<string, unknown>; fields?: string[] };
  trace_id: string | null;
  duration_ms: number;
}

export interface Reach {
  tool: string;
  answers: Record<"foreign" | "missing", { id: number; text: string; error: boolean }>;
  exists: number;
  with_filter_only: number;
  with_rls_only: number;
}
