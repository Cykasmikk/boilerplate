// Pure reducer that folds typed run events into what the chat shows while a
// run is in flight. Keeping it pure makes streaming behaviour easy to test.
import type { RunEvent } from "@agentic/api-client";

export interface LiveToolCall {
  id: string;
  name: string;
  arguments: Record<string, unknown>;
  status: "running" | "awaiting_approval" | "completed" | "failed" | "rejected";
  result?: string;
  approvalId?: string;
}

export interface Citation {
  document_id: string;
  title: string;
  quote: string;
}

export interface LiveRun {
  runId: string;
  status: "running" | "awaiting_approval" | "completed" | "failed" | "cancelled";
  /** Assistant text streamed so far. */
  text: string;
  toolCalls: LiveToolCall[];
  citations: Citation[];
  error?: string;
}

export function initialRun(runId: string): LiveRun {
  return { runId, status: "running", text: "", toolCalls: [], citations: [] };
}

function upsertTool(calls: LiveToolCall[], id: string, patch: Partial<LiveToolCall>) {
  const existing = calls.find((call) => call.id === id);
  if (existing) return calls.map((call) => (call.id === id ? { ...call, ...patch } : call));
  return [
    ...calls,
    { id, name: "", arguments: {}, status: "running", ...patch } satisfies LiveToolCall,
  ];
}

function citationsOf(output: unknown): Citation[] {
  if (typeof output !== "object" || output === null || !("citations" in output)) return [];
  const { citations } = output;
  return Array.isArray(citations) ? (citations as Citation[]) : [];
}

export function reduceRun(state: LiveRun, event: RunEvent): LiveRun {
  switch (event.type) {
    case "run.started":
      return { ...state, status: "running" };
    case "message.delta":
      return { ...state, text: state.text + event.delta };
    case "message.completed":
      // The authoritative text replaces whatever was streamed.
      return { ...state, text: event.content };
    case "tool_call.started":
      return {
        ...state,
        // Text streamed before a tool call was a preamble, not the answer.
        text: "",
        toolCalls: upsertTool(state.toolCalls, event.tool_call_id, {
          name: event.name,
          arguments: event.arguments,
          status: "running",
        }),
      };
    case "tool_call.completed":
      return {
        ...state,
        toolCalls: upsertTool(state.toolCalls, event.tool_call_id, {
          name: event.name,
          status: event.status === "completed" ? "completed" : (event.status as "failed"),
          result: event.result,
        }),
      };
    case "approval.required":
      return {
        ...state,
        status: "awaiting_approval",
        toolCalls: upsertTool(state.toolCalls, event.tool_call_id, {
          name: event.name,
          arguments: event.arguments,
          status: "awaiting_approval",
          approvalId: event.approval_id,
        }),
      };
    case "approval.resolved":
      return {
        ...state,
        status: "running",
        toolCalls: upsertTool(state.toolCalls, event.tool_call_id, {
          status: event.status === "approved" ? "running" : "rejected",
        }),
      };
    case "run.completed":
      return { ...state, status: "completed", citations: citationsOf(event.output) };
    case "run.failed":
      return { ...state, status: "failed", error: event.message };
    case "run.cancelled":
      return { ...state, status: "cancelled" };
    default:
      return state;
  }
}
